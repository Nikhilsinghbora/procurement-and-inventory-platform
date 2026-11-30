"""Supplier quotations: AI-assisted extraction, deterministic checks, human validation (FR-08).

Trust model
* Only messages from a verified supplier identity (MATCHED / HUMAN_VERIFIED) can become
  quotations — the same identity rule as RFQ replies.
* The AI must quote, verbatim, the text each value came from. Where the source text can be read
  by the system (PDF text layer, Excel, email/WhatsApp body), every quote is checked against it:
  a value whose quote is not in the document is removed and flagged — the AI cannot introduce
  numbers that are not in the supplier's document. Scanned images can't be checked this way, so
  their values are flagged for line-by-line human checking.
* Nothing extracted is used for comparison or purchasing until a person validates it.
"""

import csv
import io
import re
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import Conflict, DomainError, NotFound
from app.core.rbac import P
from app.models import (
    CommunicationAttachment,
    Direction,
    ExtractionMethod,
    MaterialRequisition,
    ProcurementRequirement,
    QuotationDocument,
    QuotationItem,
    QuotationStatus,
    RequirementStatus,
    ResponseStatus,
    Rfq,
    RfqRecipient,
    SupplierCommunication,
    User,
)
from app.models.purchasing import Quotation
from app.services import ai, audit, performance, storage
from app.services import settings as settings_svc
from app.services.notify import notify, users_with_permission

TRUSTED_IDENTITY = ("MATCHED", "HUMAN_VERIFIED")
HEADER_FIELDS = [
    "supplier_reference",
    "quote_date",
    "valid_until",
    "currency",
    "payment_terms",
    "payment_days",
    "delivery_days",
    "delivery_date",
    "freight",
    "quality_compliance",
    "notes",
    "declined",
]
ITEM_FIELDS = [
    "material_id",
    "description",
    "specification_offered",
    "uom",
    "quantity_offered",
    "unit_price",
    "tax_percent",
    "quoted_line_total",
    "moq",
    "delivery_days",
    "complies_with_spec",
    "deviation_note",
]
DATE_FIELDS = {"quote_date", "valid_until", "delivery_date"}
INT_FIELDS = {"payment_days", "delivery_days"}
DEC_FIELDS = {
    "freight",
    "quantity_offered",
    "unit_price",
    "tax_percent",
    "quoted_line_total",
    "moq",
}
# Values that must be backed by a verbatim quote from the supplier's document.
GROUNDED_HEADER = [
    "supplier_reference",
    "quote_date",
    "valid_until",
    "payment_terms",
    "payment_days",
    "delivery_days",
    "delivery_date",
    "freight",
]
GROUNDED_ITEM = [
    "quantity_offered",
    "unit_price",
    "tax_percent",
    "line_total",
    "moq",
    "delivery_days",
]
NUMERIC_GROUNDED = {
    "payment_days",
    "delivery_days",
    "freight",
    "quantity_offered",
    "unit_price",
    "tax_percent",
    "line_total",
    "moq",
}
MAX_AI_BYTES = 15 * 1024 * 1024  # inline request limit headroom


def _now() -> datetime:
    return datetime.now(UTC)


def _link(q: Quotation) -> str:
    return f"/quotations/{q.id}"


def get(db: Session, quotation_id: int, lock: bool = False) -> Quotation:
    stmt = select(Quotation).where(Quotation.id == quotation_id)
    if lock:
        stmt = stmt.with_for_update(of=Quotation).execution_options(populate_existing=True)
    q = db.execute(stmt).scalar_one_or_none()
    if q is None:
        raise NotFound("quotation_not_found", "Quotation not found")
    return q


def _money(v: Decimal) -> Decimal:
    return v.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _dec(v: Any) -> Decimal | None:
    if v is None or v == "":
        return None
    try:
        d = Decimal(str(v).replace(",", "").strip())
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def _int(v: Any) -> int | None:
    d = _dec(v)
    return int(d) if d is not None and d == d.to_integral_value() else None


def _date(v: Any) -> date | None:
    if v is None or v == "":
        return None
    if isinstance(v, date):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def parse_payment_days(terms: str | None) -> int | None:
    """Deterministic reading of common Indian payment-term phrasing."""
    if not terms:
        return None
    t = terms.lower()
    if re.search(r"\b(advance|pre-?paid|against proforma|cash)\b", t) and not re.search(
        r"\d+\s*days", t
    ):
        return 0
    m = re.search(r"(\d{1,3})\s*(?:days?|d)\b", t)
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------- views / derived figures
def item_for_requirement(q: Quotation) -> list[QuotationItem]:
    return [i for i in q.items if i.material_id == q.requirement.material_id]


def effective_delivery_days(q: Quotation, item: QuotationItem | None) -> int | None:
    if item is not None and item.delivery_days is not None:
        return item.delivery_days
    if q.delivery_days is not None:
        return q.delivery_days
    if q.delivery_date is not None:
        base = q.quote_date or q.created_at.date()
        return max((q.delivery_date - base).days, 0)
    return None


def requested_quantity(q: Quotation) -> Decimal:
    return q.rfq.quantity if q.rfq is not None else q.requirement.procurement_quantity


def required_by(db: Session, req: ProcurementRequirement) -> date | None:
    dates = [
        db.get(MaterialRequisition, ln.requisition_id).required_by
        for ln in req.lines
        if ln.is_active
    ]
    return min(dates) if dates else None


def evaluate(db: Session, q: Quotation) -> list[dict]:
    """Deterministic checks → flags. severity: error (blocks validation) | warning (must be
    acknowledged by the validator) | info."""
    flags: list[dict] = []

    def add(code, severity, message, field=None):
        flags.append({"code": code, "severity": severity, "message": message, "field": field})

    req = q.requirement
    mat = req.material
    today = date.today()
    if q.declined:
        add("declined", "info", "Supplier declined / cannot quote")
        return flags + list((q.extraction or {}).get("grounding_flags", []))
    items = item_for_requirement(q)
    if not q.items:
        add("no_items", "error", "No quoted items")
    elif not items:
        add(
            "no_item_for_material",
            "error",
            f"No line is mapped to the requested material {mat.code}",
            "items",
        )
    for i in items:
        f = f"items[{i.line_no}]"
        if i.unit_price is None:
            add("missing_unit_price", "error", f"Line {i.line_no}: unit price missing", f)
        if i.quantity_offered is None or i.quantity_offered <= 0:
            add("missing_quantity", "error", f"Line {i.line_no}: offered quantity missing", f)
        if i.tax_percent is None:
            add("missing_tax", "warning", f"Line {i.line_no}: tax rate not stated", f)
        if i.uom and i.uom.strip().upper() != mat.uom.upper():
            add(
                "uom_mismatch",
                "warning",
                f"Line {i.line_no}: quoted in {i.uom}, material is in {mat.uom}",
                f,
            )
        need = requested_quantity(q)
        if i.quantity_offered is not None and 0 < i.quantity_offered < need:
            add(
                "partial_offer",
                "info",
                f"Line {i.line_no}: offers {i.quantity_offered.normalize():f} of "
                f"{need.normalize():f} requested",
                f,
            )
        if i.moq is not None and i.moq > need:
            add(
                "moq_above_need",
                "warning",
                f"Line {i.line_no}: MOQ {i.moq.normalize():f} exceeds requested "
                f"{need.normalize():f}",
                f,
            )
        if i.complies_with_spec is False:
            add(
                "spec_deviation",
                "warning",
                f"Line {i.line_no}: specification deviation — {i.deviation_note or 'see quote'}",
                f,
            )
        elif i.complies_with_spec is None:
            add(
                "compliance_unknown",
                "warning" if mat.is_critical else "info",
                f"Line {i.line_no}: compliance with the requested specification not confirmed",
                f,
            )
        if (
            i.quoted_line_total is not None
            and i.unit_price is not None
            and i.quantity_offered is not None
        ):
            base = i.unit_price * i.quantity_offered
            with_tax = base * (1 + (i.tax_percent or 0) / 100)
            tol = max(Decimal("1"), base * Decimal("0.005"))
            if abs(i.quoted_line_total - base) > tol and abs(i.quoted_line_total - with_tax) > tol:
                add(
                    "arithmetic_mismatch",
                    "warning",
                    f"Line {i.line_no}: quoted total {i.quoted_line_total:f} ≠ quantity × price "
                    f"({_money(base):f}, or {_money(with_tax):f} with tax)",
                    f,
                )
        if effective_delivery_days(q, i) is None:
            add("missing_delivery", "warning", f"Line {i.line_no}: delivery time not stated", f)
    if q.valid_until is None:
        add("missing_validity", "warning", "Quotation validity not stated", "valid_until")
    else:
        if q.valid_until < today:
            add("expired", "warning", f"Validity ended on {q.valid_until}", "valid_until")
        elif q.valid_until <= today + timedelta(
            days=int(settings_svc.get(db, "quotation.expiry_warning_days"))
        ):
            add("expiring_soon", "info", f"Valid only until {q.valid_until}", "valid_until")
    if not q.payment_terms and q.payment_days is None:
        add("missing_payment_terms", "warning", "Payment terms not stated", "payment_terms")
    if not q.quality_compliance:
        add(
            "missing_quality_compliance",
            "warning" if mat.is_critical else "info",
            "Quality compliance / certification not stated"
            + (" (critical material)" if mat.is_critical else ""),
            "quality_compliance",
        )
    if q.currency and q.currency.upper() != "INR":
        add("foreign_currency", "warning", f"Quoted in {q.currency}", "currency")
    rb = required_by(db, req)
    for i in items:
        days = effective_delivery_days(q, i)
        if rb is not None and days is not None:
            eta = (q.quote_date or q.created_at.date()) + timedelta(days=days)
            if eta > rb:
                add(
                    "late_delivery",
                    "warning",
                    f"Line {i.line_no}: expected delivery {eta} is after required-by {rb}",
                    f"items[{i.line_no}]",
                )
    if q.after_confirmation:
        add(
            "after_confirmation",
            "warning",
            "Received after the purchase was confirmed — PO terms are locked and this quotation "
            "is not used for this requirement",
        )
    return flags + list((q.extraction or {}).get("grounding_flags", []))


def _refresh_flags(db: Session, q: Quotation) -> None:
    db.flush()
    db.refresh(q)
    if q.payment_days is None:
        q.payment_days = parse_payment_days(q.payment_terms)
    q.flags = evaluate(db, q)


# ---------------------------------------------------------------- creation
def _previous(db: Session, requirement_id: int, supplier_id: int) -> Quotation | None:
    return db.scalars(
        select(Quotation)
        .where(
            Quotation.requirement_id == requirement_id,
            Quotation.supplier_id == supplier_id,
            Quotation.status != QuotationStatus.REJECTED.value,
        )
        .order_by(Quotation.id.desc())
        .limit(1)
    ).first()


def _new(
    db: Session,
    *,
    actor: User | None,
    rfq: Rfq,
    supplier_id: int,
    communication: SupplierCommunication | None,
    method: str,
    status: str,
) -> Quotation:
    if not any(r.supplier_id == supplier_id for r in rfq.recipients):
        raise DomainError("supplier_not_invited", f"Supplier is not a recipient of {rfq.number}")
    req = rfq.requirement
    prev = _previous(db, req.id, supplier_id)
    q = Quotation(
        requirement_id=req.id,
        rfq_id=rfq.id,
        supplier_id=supplier_id,
        communication_id=communication.id if communication else None,
        revision_of_id=prev.id if prev else None,
        revision_no=(prev.revision_no + 1) if prev else 1,
        status=status,
        extraction_method=method,
        after_confirmation=req.status == RequirementStatus.ORDERED.value,
        created_by_id=actor.id if actor else None,
    )
    db.add(q)
    db.flush()
    if q.after_confirmation:
        notify(
            db,
            users_with_permission(db, P.PO_AMEND.value),
            kind="quote_after_confirmation",
            title=f"{q.supplier.code} sent a quotation for {req.number} after the PO was confirmed",
            body="Confirmed PO terms are locked. Any change needs a formally approved amendment.",
            link=_link(q),
        )
    return q


def extract_from_communication(
    db: Session,
    *,
    actor: User,
    communication_id: int,
    attachment_ids: list[int] | None = None,
    rfq_id: int | None = None,
) -> Quotation:
    comm = db.get(SupplierCommunication, communication_id)
    if comm is None:
        raise NotFound("communication_not_found", "Communication not found")
    if comm.direction != Direction.INBOUND.value or comm.supplier_id is None:
        raise DomainError("not_supplier_message", "Only inbound supplier messages can be read")
    if comm.identity_status not in TRUSTED_IDENTITY:
        raise DomainError(
            "unverified_source",
            "The sender's identity is not verified. Verify the message in the Supplier inbox "
            "before reading it as a quotation.",
        )
    rfq_id = rfq_id or comm.rfq_id
    if rfq_id is None:
        raise DomainError("rfq_required", "Link the message to an RFQ first")
    rfq = db.get(Rfq, rfq_id)
    if rfq is None:
        raise NotFound("rfq_not_found", "RFQ not found")
    atts = [a for a in comm.attachments if not attachment_ids or a.id in attachment_ids]
    if attachment_ids and len(atts) != len(set(attachment_ids)):
        raise DomainError("invalid_attachment", "Attachment does not belong to this message")
    if not atts and not (comm.body or "").strip():
        raise DomainError("nothing_to_read", "The message has no text or attachments")
    use_ai = ai.enabled()
    q = _new(
        db,
        actor=actor,
        rfq=rfq,
        supplier_id=comm.supplier_id,
        communication=comm,
        method=ExtractionMethod.AI.value if use_ai else ExtractionMethod.MANUAL.value,
        status=QuotationStatus.EXTRACTING.value if use_ai else QuotationStatus.NEEDS_REVIEW.value,
    )
    for a in atts:
        db.add(QuotationDocument(quotation_id=q.id, attachment_id=a.id))
    if not use_ai:
        q.extraction_error = (
            "AI extraction is not configured (GEMINI_API_KEY); enter values manually"
        )
        _default_item(db, q)
        _refresh_flags(db, q)
    audit.record(
        db,
        actor=actor,
        action="quotation.create",
        entity_type="quotation",
        entity_id=q.id,
        after={
            "number": q.number,
            "supplier": q.supplier.code,
            "rfq": rfq.number,
            "communication_id": comm.id,
            "attachments": [a.id for a in atts],
            "method": q.extraction_method,
        },
    )
    db.commit()
    if use_ai:
        from app.worker import extract_quotation

        extract_quotation.delay(q.id)
    db.refresh(q)
    return q


def _default_item(db: Session, q: Quotation) -> None:
    if not q.items:
        db.add(
            QuotationItem(
                quotation_id=q.id,
                line_no=1,
                material_id=q.requirement.material_id,
                description=q.requirement.material.name,
                uom=q.requirement.material.uom,
            )
        )
        db.flush()


def create_manual(
    db: Session,
    *,
    actor: User,
    rfq_id: int,
    supplier_id: int,
    communication_id: int | None,
    header: dict,
    items: list[dict],
) -> Quotation:
    """Manual entry (phone quote, portal, AI unavailable). Still needs validation."""
    rfq = db.get(Rfq, rfq_id)
    if rfq is None:
        raise NotFound("rfq_not_found", "RFQ not found")
    comm = None
    if communication_id is not None:
        comm = db.get(SupplierCommunication, communication_id)
        if comm is None or comm.supplier_id != supplier_id:
            raise DomainError("invalid_communication", "Message is not from this supplier")
        if comm.identity_status not in TRUSTED_IDENTITY:
            raise DomainError("unverified_source", "Verify the message before using it")
    q = _new(
        db,
        actor=actor,
        rfq=rfq,
        supplier_id=supplier_id,
        communication=comm,
        method=ExtractionMethod.MANUAL.value,
        status=QuotationStatus.NEEDS_REVIEW.value,
    )
    if comm is not None:
        for a in comm.attachments:
            db.add(QuotationDocument(quotation_id=q.id, attachment_id=a.id))
    _apply_values(q, header, items, db)
    if not items:
        _default_item(db, q)
    _refresh_flags(db, q)
    audit.record(
        db,
        actor=actor,
        action="quotation.create",
        entity_type="quotation",
        entity_id=q.id,
        after={"number": q.number, "method": "MANUAL", **_snapshot(q)},
    )
    db.commit()
    db.refresh(q)
    return q


def _coerce(field: str, v: Any) -> Any:
    if field in DATE_FIELDS:
        return _date(v)
    if field in INT_FIELDS:
        return _int(v)
    if field in DEC_FIELDS:
        return _dec(v)
    if field in ("declined", "complies_with_spec"):
        return None if v is None else bool(v)
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


def _apply_values(q: Quotation, header: dict, items: list[dict] | None, db: Session) -> None:
    for k, v in header.items():
        if k in HEADER_FIELDS:
            v = _coerce(k, v)
            if k == "currency":
                v = (v or "INR").upper()[:3]
            if k == "declined":
                v = bool(v)
            setattr(q, k, v)
    if items is None:
        return
    for old in list(q.items):
        q.items.remove(old)
    db.flush()
    for n, it in enumerate(items, start=1):
        item = QuotationItem(line_no=n)
        for k in ITEM_FIELDS:
            if k in it:
                setattr(item, k, _coerce(k, it[k]))
        q.items.append(item)
    db.flush()


def _snapshot(q: Quotation) -> dict:
    return audit._jsonable(
        {
            **{k: getattr(q, k) for k in HEADER_FIELDS},
            "items": [{k: getattr(i, k) for k in ITEM_FIELDS} for i in q.items],
        }
    )


# ---------------------------------------------------------------- AI extraction
def _n(t: str, **kw) -> dict:
    return {"type": t, "nullable": True, **kw}


EXTRACTION_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "is_quotation": {"type": "BOOLEAN"},
        "declined": {"type": "BOOLEAN"},
        "supplier_reference": _n("STRING"),
        "quote_date": _n("STRING", description="YYYY-MM-DD"),
        "valid_until": _n("STRING", description="YYYY-MM-DD"),
        "currency": _n("STRING", description="ISO 4217, e.g. INR"),
        "payment_terms": _n("STRING"),
        "payment_days": _n("INTEGER"),
        "delivery_days": _n("INTEGER"),
        "delivery_date": _n("STRING", description="YYYY-MM-DD"),
        "freight": _n("NUMBER"),
        "quality_compliance": _n("STRING"),
        "notes": _n("STRING"),
        "items": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "description": _n("STRING"),
                    "specification_offered": _n("STRING"),
                    "uom": _n("STRING"),
                    "quantity_offered": _n("NUMBER"),
                    "unit_price": _n("NUMBER"),
                    "tax_percent": _n("NUMBER"),
                    "line_total": _n("NUMBER"),
                    "moq": _n("NUMBER"),
                    "delivery_days": _n("INTEGER"),
                    "matches_requested_material": _n("BOOLEAN"),
                    "complies_with_spec": _n("BOOLEAN"),
                    "deviation_note": _n("STRING"),
                },
            },
        },
        "evidence": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {"field": {"type": "STRING"}, "quote": {"type": "STRING"}},
                "required": ["field", "quote"],
            },
        },
        "unclear": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": ["is_quotation", "declined", "items", "evidence"],
}

EXTRACTION_SYSTEM = """You extract supplier quotation data for an industrial procurement team.
Rules:
- Use ONLY information present in the supplied documents/messages. Never guess, estimate,
  convert currencies or fill in typical values. If a value is not stated, return null.
- For EVERY non-null value you return in the header fields or item numeric fields, add an
  entry to `evidence` with `field` set to its path (e.g. "valid_until", "items[0].unit_price")
  and `quote` set to the exact text copied character-for-character from the source that states
  it (keep it short: the phrase/cell containing the value).
- Dates as YYYY-MM-DD. Numbers without thousands separators. tax_percent is the GST/VAT rate.
- unit_price is the price per unit before tax. line_total is the line amount as printed.
- delivery_days: only if the supplier states a lead time in days/weeks (weeks × 7).
- matches_requested_material: whether the line is for the requested material.
- complies_with_spec: true/false only if the supplier's specification clearly matches/deviates
  from the requested specification, else null; explain deviations in deviation_note.
- declined = true if the supplier says they cannot quote/supply.
- List anything ambiguous in `unclear`."""


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", (s or "").lower())


def _numbers_in(s: str) -> list[Decimal]:
    out = []
    for m in re.finditer(r"\d[\d,]*(?:\.\d+)?", s or ""):
        d = _dec(m.group(0))
        if d is not None:
            out.append(d)
    return out


def _xlsx_text(data: bytes) -> str:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    lines = []
    for ws in wb.worksheets:
        lines.append(f"# Sheet: {ws.title}")
        for row in ws.iter_rows(values_only=True):
            cells = ["" if c is None else str(c) for c in row]
            if any(cells):
                lines.append("\t".join(cells).rstrip())
    return "\n".join(lines)


def _pdf_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        return "\n".join((p.extract_text() or "") for p in reader.pages)
    except Exception:  # noqa: BLE001 — unreadable/encrypted PDFs just can't be text-checked
        return ""


def _kind(a: CommunicationAttachment) -> str:
    name = a.filename.lower()
    ct = (a.content_type or "").lower()
    if ct == "application/pdf" or name.endswith(".pdf"):
        return "pdf"
    if ct.startswith("image/") or name.endswith((".png", ".jpg", ".jpeg", ".webp")):
        return "image"
    if name.endswith((".xlsx", ".xlsm")) or "spreadsheetml" in ct:
        return "xlsx"
    if name.endswith(".csv") or ct == "text/csv":
        return "csv"
    if ct.startswith("text/") or name.endswith(".txt"):
        return "text"
    return "unsupported"


def build_sources(q: Quotation, comm: SupplierCommunication | None):
    """→ (parts for the model, list of verifiable texts, unverifiable source names, skipped)."""
    parts: list[dict] = []
    texts: list[str] = []
    unverifiable: list[str] = []
    skipped: list[str] = []
    budget = MAX_AI_BYTES
    if comm is not None and ((comm.body or "").strip() or comm.subject):
        msg = f"Subject: {comm.subject or ''}\n{comm.body or ''}"
        parts.append(ai.text_part(f"=== Supplier message ({comm.channel}) ===\n{msg}"))
        texts.append(msg)
    for d in q.documents:
        a = d.attachment
        kind = _kind(a)
        if kind == "unsupported":
            skipped.append(a.filename)
            continue
        data = storage.load(a.storage_key)
        if kind in ("pdf", "image"):
            if len(data) > budget:
                skipped.append(f"{a.filename} (too large for AI reading)")
                continue
            budget -= len(data)
            mime = "application/pdf" if kind == "pdf" else (a.content_type or "image/png")
            parts.append(ai.text_part(f"=== Attachment: {a.filename} ==="))
            parts.append(ai.file_part(mime, data))
            txt = _pdf_text(data) if kind == "pdf" else ""
            if len(_norm(txt)) >= 40:
                texts.append(txt)
            else:
                unverifiable.append(a.filename)
        else:
            if kind == "xlsx":
                try:
                    txt = _xlsx_text(data)
                except Exception:  # noqa: BLE001
                    skipped.append(f"{a.filename} (unreadable spreadsheet)")
                    continue
            elif kind == "csv":
                rows = csv.reader(io.StringIO(data.decode("utf-8", "replace")))
                txt = "\n".join("\t".join(r) for r in rows)
            else:
                txt = data.decode("utf-8", "replace")
            parts.append(ai.text_part(f"=== Attachment: {a.filename} ===\n{txt[:200_000]}"))
            texts.append(txt)
    return parts, texts, unverifiable, skipped


def _context(db: Session, q: Quotation) -> str:
    req = q.requirement
    m = req.material
    spec = "; ".join(f"{k}: {v}" for k, v in (m.specifications or {}).items())
    rfq = q.rfq
    lines = [
        "Requested by Apex Industrial Components (buyer):",
        f"- RFQ: {rfq.number if rfq else '-'}",
        f"- Material: {m.code} — {m.name}",
        f"- Unit of measure: {m.uom}",
        f"- Quantity requested: {requested_quantity(q).normalize():f}",
        f"- Specification: {(rfq.specification if rfq and rfq.specification else spec) or '-'}",
        f"- Required by: {required_by(db, req) or '-'}",
        f"- Supplier: {q.supplier.legal_name}",
        "Extract the supplier's quotation from the material below.",
    ]
    return "\n".join(lines)


def ground(raw: dict, texts: list[str], unverifiable: list[str]) -> tuple[dict, list[dict]]:
    """Check every AI value against the source text. Returns (cleaned values, flags)."""
    flags: list[dict] = []
    corpus = _norm("\n".join(texts))
    can_verify = bool(corpus)
    evidence: dict[str, str] = {}
    for e in raw.get("evidence") or []:
        if isinstance(e, dict) and e.get("field") and e.get("quote"):
            evidence.setdefault(str(e["field"]).replace(" ", ""), str(e["quote"]))
    cleaned = dict(raw)
    cleaned["items"] = [dict(i) for i in (raw.get("items") or []) if isinstance(i, dict)]

    def check(path: str, holder: dict, key: str):
        val = holder.get(key)
        if val is None or val == "":
            return
        quote = evidence.get(path)
        if quote is None or (can_verify and _norm(quote) not in corpus):
            if can_verify and not unverifiable:
                holder[key] = None
                flags.append(
                    {
                        "code": "ai_value_removed",
                        "severity": "warning",
                        "field": path,
                        "message": f"AI value for {path} ({val}) was not found in the supplier's "
                        "document and was removed — enter it from the original if present",
                    }
                )
                return
            flags.append(
                {
                    "code": "ai_value_unverified",
                    "severity": "warning",
                    "field": path,
                    "message": f"Check {path} = {val} against the original document",
                }
            )
            return
        if key in NUMERIC_GROUNDED:
            target = _dec(val)
            nums = _numbers_in(quote)
            if target is not None and not any(abs(n - target) < Decimal("0.005") for n in nums):
                flags.append(
                    {
                        "code": "ai_value_interpreted",
                        "severity": "warning",
                        "field": path,
                        "message": f"{path} = {val} was interpreted from “{quote[:80]}” — confirm",
                    }
                )

    for k in GROUNDED_HEADER:
        check(k, cleaned, k)
    for idx, it in enumerate(cleaned["items"]):
        for k in GROUNDED_ITEM:
            check(f"items[{idx}].{k}", it, k)
    for name in unverifiable:
        flags.append(
            {
                "code": "source_not_text_checkable",
                "severity": "warning",
                "field": None,
                "message": f"{name} is a scan/image: values could not be checked automatically — "
                "compare every value with the original",
            }
        )
    for u in raw.get("unclear") or []:
        flags.append(
            {"code": "ai_unclear", "severity": "info", "field": None, "message": str(u)[:300]}
        )
    return cleaned, flags


def run_extraction(db: Session, quotation_id: int) -> None:
    """Background task body. Idempotent: only acts on EXTRACTING quotations."""
    q = get(db, quotation_id, lock=True)
    if q.status != QuotationStatus.EXTRACTING.value:
        return
    comm = db.get(SupplierCommunication, q.communication_id) if q.communication_id else None
    try:
        parts, texts, unverifiable, skipped = build_sources(q, comm)
        if not parts:
            raise ai.AIError("No readable content (unsupported attachment types)")
        raw = ai.generate_json(
            system=EXTRACTION_SYSTEM,
            parts=[ai.text_part(_context(db, q)), *parts],
            schema=EXTRACTION_SCHEMA,
        )
        cleaned, gflags = ground(raw, texts, unverifiable)
        for s in skipped:
            gflags.append(
                {
                    "code": "attachment_skipped",
                    "severity": "warning",
                    "field": None,
                    "message": f"{s} could not be read by AI — check it manually",
                }
            )
        header = {k: cleaned.get(k) for k in HEADER_FIELDS if k in cleaned}
        items = []
        only_one = len(cleaned["items"]) == 1
        for it in cleaned["items"]:
            matches = it.get("matches_requested_material")
            items.append(
                {
                    "material_id": q.requirement.material_id
                    if (matches or (matches is None and only_one))
                    else None,
                    "description": it.get("description"),
                    "specification_offered": it.get("specification_offered"),
                    "uom": it.get("uom"),
                    "quantity_offered": it.get("quantity_offered"),
                    "unit_price": it.get("unit_price"),
                    "tax_percent": it.get("tax_percent"),
                    "quoted_line_total": it.get("line_total"),
                    "moq": it.get("moq"),
                    "delivery_days": it.get("delivery_days"),
                    "complies_with_spec": it.get("complies_with_spec"),
                    "deviation_note": it.get("deviation_note"),
                }
            )
        if raw.get("is_quotation") is False and not raw.get("declined"):
            gflags.append(
                {
                    "code": "not_a_quotation",
                    "severity": "warning",
                    "field": None,
                    "message": "AI did not find a quotation in this message",
                }
            )
        _apply_values(q, header, items, db)
        q.extraction = audit._jsonable({"raw": raw, "grounding_flags": gflags})
        q.extraction_model = ai.model_name()
        q.extraction_error = None
        if not q.items:
            _default_item(db, q)
    except (ai.AIError, ai.AIUnavailable, OSError) as e:
        q.extraction_error = str(e)[:500]
        q.extraction_method = ExtractionMethod.MANUAL.value
        _default_item(db, q)
    q.status = QuotationStatus.NEEDS_REVIEW.value
    _refresh_flags(db, q)
    audit.record(
        db,
        actor=None,
        action="quotation.extracted",
        entity_type="quotation",
        entity_id=q.id,
        after={
            "number": q.number,
            "model": q.extraction_model,
            "error": q.extraction_error,
            **_snapshot(q),
        },
    )
    notify(
        db,
        [q.created_by_id],
        kind="quotation_ready",
        title=f"{q.number} from {q.supplier.code} is ready for review",
        body=q.extraction_error
        or f"{sum(1 for f in q.flags if f['severity'] != 'info')} item(s) need attention",
        link=_link(q),
    )
    db.commit()


def retry_extraction(db: Session, *, actor: User, quotation_id: int) -> Quotation:
    q = get(db, quotation_id, lock=True)
    if q.status != QuotationStatus.NEEDS_REVIEW.value:
        raise Conflict("invalid_status", f"{q.number} is {q.status}")
    if not ai.enabled():
        raise DomainError("ai_unavailable", "AI extraction is not configured")
    if not q.documents and q.communication_id is None:
        raise DomainError("nothing_to_read", "No source documents linked")
    q.status = QuotationStatus.EXTRACTING.value
    q.extraction_method = ExtractionMethod.AI.value
    q.row_version += 1
    audit.record(
        db, actor=actor, action="quotation.re_extract", entity_type="quotation", entity_id=q.id
    )
    db.commit()
    from app.worker import extract_quotation

    extract_quotation.delay(q.id)
    db.refresh(q)
    return q


# ---------------------------------------------------------------- review
def update(
    db: Session,
    *,
    actor: User,
    quotation_id: int,
    row_version: int,
    header: dict,
    items: list[dict] | None,
    reason: str | None = None,
) -> Quotation:
    q = get(db, quotation_id, lock=True)
    if q.status != QuotationStatus.NEEDS_REVIEW.value:
        raise Conflict(
            "invalid_status",
            f"{q.number} is {q.status}; validated quotations are not edited — record a revision",
        )
    if q.row_version != row_version:
        raise Conflict(
            "stale_version",
            "Quotation was changed by someone else; reload and retry",
            {"current_version": q.row_version},
        )
    for it in items or []:
        mid = it.get("material_id")
        if mid is not None and mid != q.requirement.material_id:
            raise DomainError(
                "invalid_material", "Lines can only be mapped to the requirement's material"
            )
    before = _snapshot(q)
    _apply_values(q, header, items, db)
    _refresh_flags(db, q)
    after = _snapshot(q)
    if after != before:
        q.row_version += 1
        audit.record(
            db,
            actor=actor,
            action="quotation.update",
            entity_type="quotation",
            entity_id=q.id,
            before=before,
            after=after,
            reason=reason,
        )
    db.commit()
    db.refresh(q)
    return q


def validate(
    db: Session, *, actor: User, quotation_id: int, note: str | None, acknowledge_warnings: bool
) -> Quotation:
    q = get(db, quotation_id, lock=True)
    if q.status != QuotationStatus.NEEDS_REVIEW.value:
        raise Conflict("invalid_status", f"{q.number} is {q.status}")
    _refresh_flags(db, q)
    errors = [f for f in q.flags if f["severity"] == "error"]
    if errors:
        raise DomainError(
            "quotation_incomplete",
            "Fix the blocking issues before validating",
            {"flags": errors},
        )
    warnings = [f for f in q.flags if f["severity"] == "warning"]
    if warnings and not acknowledge_warnings:
        raise DomainError(
            "warnings_not_acknowledged",
            "Review and acknowledge the warnings before validating",
            {"flags": warnings},
        )
    superseded = db.scalars(
        select(Quotation).where(
            Quotation.requirement_id == q.requirement_id,
            Quotation.supplier_id == q.supplier_id,
            Quotation.status == QuotationStatus.VALIDATED.value,
            Quotation.id != q.id,
        )
    ).all()
    for old in superseded:
        old.status = QuotationStatus.SUPERSEDED.value
    q.status = QuotationStatus.VALIDATED.value
    q.validated_by_id = actor.id
    q.validated_at = _now()
    q.validation_note = (note or "").strip() or None
    q.row_version += 1
    if q.rfq_id:
        r = db.execute(
            select(RfqRecipient).where(
                RfqRecipient.rfq_id == q.rfq_id, RfqRecipient.supplier_id == q.supplier_id
            )
        ).scalar_one_or_none()
        if r is not None and r.response_status in (
            ResponseStatus.AWAITING.value,
            ResponseStatus.NO_RESPONSE.value,
        ):
            r.response_status = (
                ResponseStatus.DECLINED.value if q.declined else ResponseStatus.RESPONDED.value
            )
            r.responded_at = r.responded_at or _now()
    audit.record(
        db,
        actor=actor,
        action="quotation.validate",
        entity_type="quotation",
        entity_id=q.id,
        after={
            "number": q.number,
            "acknowledged_warnings": [f["code"] for f in warnings],
            "superseded": [o.number for o in superseded],
            **_snapshot(q),
        },
        reason=q.validation_note,
    )
    db.commit()
    db.refresh(q)
    performance.queue_refresh(
        [q.supplier_id, *(o.supplier_id for o in superseded)], f"QUOTATION:{q.number}"
    )
    return q


def reject(db: Session, *, actor: User, quotation_id: int, reason: str | None) -> Quotation:
    if not reason or not reason.strip():
        raise DomainError("reason_required", "A reason is required to reject a quotation")
    q = get(db, quotation_id, lock=True)
    if q.status not in (QuotationStatus.NEEDS_REVIEW.value, QuotationStatus.VALIDATED.value):
        raise Conflict("invalid_status", f"{q.number} is {q.status}")
    q.status = QuotationStatus.REJECTED.value
    q.rejected_reason = reason.strip()
    q.row_version += 1
    audit.record(
        db,
        actor=actor,
        action="quotation.reject",
        entity_type="quotation",
        entity_id=q.id,
        after={"number": q.number, "status": q.status},
        reason=reason.strip(),
    )
    db.commit()
    db.refresh(q)
    return q


def current_validated(db: Session, requirement_id: int) -> list[Quotation]:
    """Latest validated quotation per supplier, usable for this requirement."""
    return list(
        db.scalars(
            select(Quotation)
            .where(
                Quotation.requirement_id == requirement_id,
                Quotation.status == QuotationStatus.VALIDATED.value,
                Quotation.after_confirmation.is_(False),
            )
            .order_by(Quotation.supplier_id, Quotation.id.desc())
        )
    )
