"""Supplier invoices: three-way match, partial approval, credit notes, payments (FR-14).

Three-way match, per PO line: the PO (current locked revision: quantity, price, tax), the goods
receipt and quality inspection (received / accepted / rejected / pending), and the supplier invoice.

Payable quantity is allocated across all of a PO's invoices in the order they were recorded:
    payable = min(invoiced, accepted quantity not yet claimed by earlier invoices)
Accepted quantity includes accepted replacements, but never more than the ordered quantity in
total. So a second invoice for replacement goods finds nothing left to pay: no duplicate
payment. Price and tax are paid at the lower of PO and invoice.

Finance approves the undisputed (payable) portion and the rest is held. When a dispute is
resolved (a replacement accepted, a credit note verified), the held amount can be approved later.
Payment status is tracked separately from procurement/receipt status.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.errors import Conflict, DomainError, Forbidden, NotFound
from app.core.rbac import P
from app.models import (
    CaseResolution,
    CaseStatus,
    CreditNote,
    CreditNoteStatus,
    GoodsReceipt,
    InvoiceApproval,
    InvoicePayment,
    InvoiceStatus,
    PaymentStatus,
    PoStatus,
    PurchaseOrder,
    PurchaseOrderRevision,
    ReceiptStatus,
    ReplacementCase,
    SupplierInvoice,
    SupplierInvoiceLine,
    User,
)
from app.services import audit, receiving, storage
from app.services import settings as settings_svc
from app.services.ledger import to_qty
from app.services.notify import notify, users_with_permission

ZERO = Decimal(0)
CENT = Decimal("0.01")
ROUNDING = Decimal("1.00")  # ₹1 tolerance for printed totals


def _now() -> datetime:
    return datetime.now(UTC)


def _m(v: Decimal) -> Decimal:
    return v.quantize(CENT, rounding=ROUND_HALF_UP)


def _s(v: Decimal) -> str:
    return format(v.normalize(), "f")


def _amt(qty: Decimal, price: Decimal, tax: Decimal) -> Decimal:
    return qty * price * (1 + tax / 100)


def get(db: Session, invoice_id: int, lock: bool = False) -> SupplierInvoice:
    stmt = select(SupplierInvoice).where(SupplierInvoice.id == invoice_id)
    if lock:
        stmt = stmt.with_for_update(of=SupplierInvoice).execution_options(populate_existing=True)
    inv = db.execute(stmt).scalar_one_or_none()
    if inv is None:
        raise NotFound("invoice_not_found", "Invoice not found")
    return inv


# ---------------------------------------------------------------- recording
def record(
    db: Session,
    *,
    actor: User,
    po_id: int,
    supplier_invoice_no: str,
    invoice_date: date,
    lines: list[dict],
    stated_total: Decimal,
    freight: Decimal = ZERO,
    notes: str | None = None,
    file: tuple[str, str, bytes] | None = None,
) -> SupplierInvoice:
    po = db.get(PurchaseOrder, po_id)
    if po is None:
        raise NotFound("po_not_found", "Purchase order not found")
    if po.status in (PoStatus.CANCELLED.value, PoStatus.ISSUED.value):
        raise Conflict("invalid_status", f"{po.number} is {po.status}; it cannot be invoiced")
    no = (supplier_invoice_no or "").strip()
    if not no:
        raise DomainError("invoice_no_required", "Supplier invoice number is required")
    dup = db.scalar(
        select(SupplierInvoice).where(
            SupplierInvoice.supplier_id == po.supplier_id,
            func.lower(SupplierInvoice.supplier_invoice_no) == no.lower(),
        )
    )
    if dup is not None:
        raise Conflict(
            "duplicate_invoice",
            f"{po.supplier.code} invoice {no} is already recorded as {dup.number}",
        )
    if invoice_date > date.today():
        raise DomainError("invalid_date", "Invoice date cannot be in the future")
    po_line_nos = {i.line_no for i in po.current.items}
    seen = set()
    built = []
    for ln in lines:
        n = int(ln["po_line_no"])
        if n not in po_line_nos:
            raise DomainError("invalid_line", f"{po.number} has no line {n}")
        if n in seen:
            raise DomainError("duplicate_line", f"PO line {n} entered twice")
        seen.add(n)
        qty = to_qty(ln["quantity"])
        if qty <= 0:
            raise DomainError("invalid_quantity", "Invoiced quantity must be positive")
        built.append(
            SupplierInvoiceLine(
                po_line_no=n,
                quantity=qty,
                unit_price=Decimal(str(ln["unit_price"])),
                tax_percent=Decimal(str(ln.get("tax_percent") or 0)),
            )
        )
    if not built:
        raise DomainError("no_lines", "Enter at least one invoiced line")
    inv = SupplierInvoice(
        supplier_id=po.supplier_id,
        po_id=po.id,
        supplier_invoice_no=no,
        invoice_date=invoice_date,
        currency=po.current.currency,
        freight=_m(Decimal(str(freight or 0))),
        stated_total=_m(Decimal(str(stated_total))),
        status=InvoiceStatus.RECEIVED.value,
        notes=(notes or "").strip() or None,
        recorded_by_id=actor.id,
    )
    if file is not None:
        name, ctype, data = file
        digest, key = storage.store(data, ctype or "application/octet-stream")
        inv.attachment_key, inv.attachment_name, inv.attachment_sha256 = key, name[:255], digest
    db.add(inv)
    db.flush()
    for b in built:
        b.invoice_id = inv.id
        db.add(b)
    db.flush()
    db.refresh(inv)
    rec = reconcile(db, inv)
    audit.record(
        db,
        actor=actor,
        action="invoice.record",
        entity_type="supplier_invoice",
        entity_id=inv.id,
        after={
            "number": inv.number,
            "supplier_invoice_no": no,
            "po": po.number,
            "stated_total": inv.stated_total,
            "payable": rec["payable_total"],
            "disputed": rec["disputed_total"],
        },
    )
    if rec["disputed_total"] > 0 or rec["flags"]:
        notify(
            db,
            sorted(
                set(users_with_permission(db, P.INVOICES_APPROVE.value))
                | set(users_with_permission(db, P.PROCUREMENT_MANAGE.value))
            ),
            kind="invoice_discrepancy",
            title=f"{inv.number} ({po.supplier.code} {no}): ₹{rec['disputed_total']:,.2f} disputed",
            body="; ".join(f["message"] for f in rec["flags"][:3]),
            link=f"/invoices/{inv.id}",
            exclude=actor.id,
        )
    db.commit()
    db.refresh(inv)
    return inv


# ---------------------------------------------------------------- three-way match
@dataclass
class PoFacts:
    """Rows reconcile_po() needs, loaded for many POs in a handful of queries."""

    receipts: dict[int, list[GoodsReceipt]] = field(default_factory=lambda: defaultdict(list))
    cases: dict[int, list[ReplacementCase]] = field(default_factory=lambda: defaultdict(list))
    invoices: dict[int, list[SupplierInvoice]] = field(default_factory=lambda: defaultdict(list))
    credit_notes: dict[int, list[CreditNote]] = field(default_factory=lambda: defaultdict(list))
    tolerance: Decimal | None = None


def prefetch_po_facts(db: Session, po_ids) -> PoFacts:
    """Batch-load everything reconcile_po() reads for these POs (list pages, finance report)."""
    ids = sorted(set(po_ids))
    f = PoFacts(tolerance=Decimal(int(settings_svc.get(db, "invoice.price_tolerance_percent"))))
    if not ids:
        return f
    # Current revision + items are read through po.current.
    db.scalars(
        select(PurchaseOrder)
        .where(PurchaseOrder.id.in_(ids))
        .options(selectinload(PurchaseOrder.revisions).selectinload(PurchaseOrderRevision.items))
    ).all()
    for g in db.scalars(
        select(GoodsReceipt)
        .where(GoodsReceipt.po_id.in_(ids), GoodsReceipt.status != ReceiptStatus.CANCELLED.value)
        .options(selectinload(GoodsReceipt.lines))
        .order_by(GoodsReceipt.id)
    ):
        f.receipts[g.po_id].append(g)
    for c in db.scalars(
        select(ReplacementCase).where(ReplacementCase.po_id.in_(ids)).order_by(ReplacementCase.id)
    ):
        f.cases[c.po_id].append(c)
    for inv in db.scalars(
        select(SupplierInvoice)
        .where(
            SupplierInvoice.po_id.in_(ids),
            SupplierInvoice.status != InvoiceStatus.REJECTED.value,
        )
        .options(selectinload(SupplierInvoice.lines))
        .order_by(SupplierInvoice.id)
    ):
        f.invoices[inv.po_id].append(inv)
    inv_ids = [i.id for lst in f.invoices.values() for i in lst]
    if inv_ids:
        for cn in db.scalars(
            select(CreditNote).where(
                CreditNote.invoice_id.in_(inv_ids),
                CreditNote.status == CreditNoteStatus.VERIFIED.value,
            )
        ):
            f.credit_notes[cn.invoice_id].append(cn)
    return f


def reconcile_many(db: Session, pos) -> dict[int, dict]:
    """reconcile_po() for several POs, keyed by invoice id, with batched loading."""
    pos = list({po.id: po for po in pos}.values())
    facts = prefetch_po_facts(db, [po.id for po in pos])
    out: dict[int, dict] = {}
    for po in pos:
        out.update(reconcile_po(db, po, facts))
    return out


def _po_invoices(db: Session, po_id: int) -> list[SupplierInvoice]:
    return list(
        db.scalars(
            select(SupplierInvoice)
            .where(
                SupplierInvoice.po_id == po_id,
                SupplierInvoice.status != InvoiceStatus.REJECTED.value,
            )
            .order_by(SupplierInvoice.id)
        )
    )


def _refund_eligible(
    db: Session, po_id: int, cases: list[ReplacementCase] | None = None
) -> dict[int, Decimal]:
    """Rejected quantity the supplier will not replace (refund cases + written-off), per line:
    the quantity a credit note may be requested for."""
    out: dict[int, Decimal] = {}
    if cases is None:
        cases = db.scalars(select(ReplacementCase).where(ReplacementCase.po_id == po_id)).all()
    for c in cases:
        q = c.quantity_written_off
        if c.resolution == CaseResolution.REFUND.value and c.status != CaseStatus.CLOSED.value:
            q += c.quantity_outstanding
        out[c.po_line_no] = out.get(c.po_line_no, ZERO) + q
    return out


def reconcile_po(db: Session, po: PurchaseOrder, facts: PoFacts | None = None) -> dict[int, dict]:
    """Reconciliation statement for every (non-rejected) invoice of a PO, keyed by invoice id.

    `facts` (from prefetch_po_facts) supplies pre-loaded rows; without it they are queried."""
    if facts is not None:
        cases = facts.cases.get(po.id, [])
        picture = receiving.po_lines(db, po, receipts=facts.receipts.get(po.id, []), cases=cases)
        tol = facts.tolerance
        po_invoices = facts.invoices.get(po.id, [])
    else:
        cases = None
        picture = receiving.po_lines(db, po)
        tol = Decimal(int(settings_svc.get(db, "invoice.price_tolerance_percent")))
        po_invoices = _po_invoices(db, po.id)
    # accepted quantity still available to be paid, per line (capped at ordered)
    remaining = {ln: min(r["accepted_total"], r["ordered"]) for ln, r in picture.items()}
    claimed_invoiced = {ln: ZERO for ln in picture}  # invoiced qty on earlier invoices
    freight_left = po.current.freight
    refundable = _refund_eligible(db, po.id, cases)
    results: dict[int, dict] = {}
    for inv in po_invoices:
        lines = []
        flags = []
        inv_total = ZERO
        pay_total = ZERO
        for il in inv.lines:
            r = picture[il.po_line_no]
            po_price, po_tax = r["unit_price"], r["tax_percent"]
            payable_qty = min(il.quantity, max(remaining[il.po_line_no], ZERO))
            remaining[il.po_line_no] -= payable_qty
            within = il.unit_price <= po_price * (1 + tol / 100)
            pay_price = il.unit_price if within else po_price
            pay_tax = min(il.tax_percent, po_tax)
            invoiced_amt = _amt(il.quantity, il.unit_price, il.tax_percent)
            payable_amt = _amt(payable_qty, pay_price, pay_tax)
            excess = il.quantity - payable_qty
            # explain the quantity gap
            disputes = []
            if excess > 0:
                left = excess
                before = claimed_invoiced[il.po_line_no]
                over_order = max(before + il.quantity - r["ordered"], ZERO)
                for reason, cap in (
                    ("EXCEEDS_ORDER", over_order),
                    ("PENDING_INSPECTION", r["pending_inspection"]),
                    ("NOT_RECEIVED", max(r["ordered"] - r["received"] - r["short_closed"], ZERO)),
                    (
                        "REJECTED",
                        max(
                            r["rejected"] + r["replacement_rejected"] - r["replacement_accepted"],
                            ZERO,
                        ),
                    ),
                ):
                    q = min(left, cap)
                    if q > 0:
                        disputes.append(
                            {
                                "reason": reason,
                                "quantity": q,
                                "amount": _m(_amt(q, il.unit_price, il.tax_percent)),
                            }
                        )
                        left -= q
                if left > 0:
                    disputes.append(
                        {
                            "reason": "ALREADY_INVOICED",
                            "quantity": left,
                            "amount": _m(_amt(left, il.unit_price, il.tax_percent)),
                        }
                    )
            if payable_qty > 0 and pay_price < il.unit_price:
                disputes.append(
                    {
                        "reason": "PRICE_ABOVE_PO",
                        "quantity": payable_qty,
                        "amount": _m(_amt(payable_qty, il.unit_price - pay_price, il.tax_percent)),
                    }
                )
            if payable_qty > 0 and pay_tax < il.tax_percent:
                disputes.append(
                    {
                        "reason": "TAX_ABOVE_PO",
                        "quantity": payable_qty,
                        "amount": _m(payable_qty * pay_price * (il.tax_percent - pay_tax) / 100),
                    }
                )
            if il.tax_percent < po_tax:
                flags.append(
                    {
                        "code": "tax_below_po",
                        "message": f"Line {il.po_line_no}: invoice GST {_s(il.tax_percent)}% vs "
                        f"PO {_s(po_tax)}% — check with the supplier",
                    }
                )
            for d in disputes:
                flags.append(
                    {
                        "code": d["reason"].lower(),
                        "message": f"Line {il.po_line_no}: {d['reason'].replace('_', ' ').lower()} "
                        f"— {_s(d['quantity'])} {r['uom']}, ₹{d['amount']:,.2f}",
                    }
                )
            claimed_invoiced[il.po_line_no] += il.quantity
            inv_total += invoiced_amt
            pay_total += payable_amt
            lines.append(
                {
                    "po_line_no": il.po_line_no,
                    "material_code": r["material_code"],
                    "uom": r["uom"],
                    "ordered": r["ordered"],
                    "po_unit_price": po_price,
                    "po_tax_percent": po_tax,
                    "received": r["received"],
                    "accepted": r["accepted"],
                    "replacement_accepted": r["replacement_accepted"],
                    "rejected": r["rejected"],
                    "pending_inspection": r["pending_inspection"],
                    "replacement_outstanding": r["replacement_outstanding"],
                    "written_off": r["written_off"],
                    "invoiced_quantity": il.quantity,
                    "invoiced_unit_price": il.unit_price,
                    "invoiced_tax_percent": il.tax_percent,
                    "invoiced_amount": _m(invoiced_amt),
                    "payable_quantity": payable_qty,
                    "payable_unit_price": pay_price,
                    "payable_tax_percent": pay_tax,
                    "payable_amount": _m(payable_amt),
                    "accepted_value_pre_tax": _m(payable_qty * pay_price),
                    "discrepancy_pre_tax": _m(
                        il.quantity * il.unit_price - payable_qty * pay_price
                    ),
                    "disputes": disputes,
                    "credit_note_eligible_quantity": refundable.get(il.po_line_no, ZERO),
                }
            )
        pay_freight = min(inv.freight, max(freight_left, ZERO))
        freight_left -= pay_freight
        if inv.freight > pay_freight:
            flags.append(
                {
                    "code": "freight_above_po",
                    "message": f"Freight ₹{inv.freight:,.2f} invoiced, ₹{pay_freight:,.2f} agreed "
                    "on the PO",
                }
            )
        computed = _m(inv_total + inv.freight)
        if abs(computed - inv.stated_total) > ROUNDING:
            flags.append(
                {
                    "code": "total_mismatch",
                    "message": f"Printed total ₹{inv.stated_total:,.2f} ≠ lines + freight "
                    f"₹{computed:,.2f}",
                }
            )
        payable = _m(pay_total + pay_freight)
        verified_cns = (
            facts.credit_notes.get(inv.id, [])
            if facts is not None
            else db.scalars(
                select(CreditNote).where(
                    CreditNote.invoice_id == inv.id,
                    CreditNote.status == CreditNoteStatus.VERIFIED.value,
                )
            )
        )
        cn_verified = sum((cn.amount_received or ZERO for cn in verified_cns), ZERO)
        disputed = max(computed - payable, ZERO)
        results[inv.id] = {
            "invoice_id": inv.id,
            "invoice_number": inv.number,
            "lines": lines,
            "invoiced_total": computed,
            "stated_total": inv.stated_total,
            "freight_invoiced": inv.freight,
            "freight_payable": pay_freight,
            "payable_total": payable,
            "disputed_total": _m(disputed),
            "credit_notes_verified": _m(cn_verified),
            "disputed_unresolved": _m(max(disputed - cn_verified, ZERO)),
            "approved_amount": inv.approved_amount,
            "approvable_now": _m(max(payable - inv.approved_amount, ZERO)),
            "flags": flags,
            "procurement_status": po.status,
        }
    return results


def reconcile(db: Session, inv: SupplierInvoice) -> dict:
    return reconcile_po(db, inv.po)[inv.id]


# ---------------------------------------------------------------- approval / payment
def _lock_po_invoices(db: Session, inv: SupplierInvoice) -> None:
    db.execute(
        select(PurchaseOrder.id).where(PurchaseOrder.id == inv.po_id).with_for_update()
    ).all()


def approve(db: Session, *, actor: User, invoice_id: int, note: str | None) -> SupplierInvoice:
    inv = get(db, invoice_id)
    _lock_po_invoices(db, inv)
    inv = get(db, invoice_id, lock=True)
    if inv.status == InvoiceStatus.REJECTED.value:
        raise Conflict("invalid_status", f"{inv.number} is rejected")
    if inv.recorded_by_id == actor.id and settings_svc.get(db, "invoice.four_eyes_required"):
        raise Forbidden("self_approval", "The person who recorded the invoice cannot approve it")
    rec = reconcile(db, inv)
    increment = rec["approvable_now"]
    if increment <= 0:
        raise DomainError(
            "nothing_to_approve",
            "No undisputed amount is waiting; resolve the disputed items first",
            {"disputed": str(rec["disputed_total"])},
        )
    inv.approved_amount = rec["payable_total"]
    remaining = rec["disputed_unresolved"]
    inv.status = (
        InvoiceStatus.APPROVED.value
        if remaining <= ROUNDING
        else InvoiceStatus.PARTIALLY_APPROVED.value
    )
    inv.row_version += 1
    db.add(
        InvoiceApproval(
            invoice_id=inv.id,
            amount=increment,
            held_amount=rec["disputed_total"],
            reconciliation=audit._jsonable(rec),
            note=(note or "").strip() or None,
            approved_by_id=actor.id,
        )
    )
    audit.record(
        db,
        actor=actor,
        action="invoice.approve",
        entity_type="supplier_invoice",
        entity_id=inv.id,
        after={
            "approved_increment": increment,
            "approved_total": inv.approved_amount,
            "held": rec["disputed_total"],
            "status": inv.status,
        },
        reason=note,
    )
    db.commit()
    db.refresh(inv)
    return inv


def reject(db: Session, *, actor: User, invoice_id: int, reason: str | None) -> SupplierInvoice:
    if not reason or not reason.strip():
        raise DomainError("reason_required", "A reason is required to reject an invoice")
    inv = get(db, invoice_id, lock=True)
    if inv.approved_amount > 0:
        raise Conflict("already_approved", "Part of this invoice is approved; it can't be rejected")
    inv.status = InvoiceStatus.REJECTED.value
    inv.rejected_reason = reason.strip()
    audit.record(
        db,
        actor=actor,
        action="invoice.reject",
        entity_type="supplier_invoice",
        entity_id=inv.id,
        reason=reason.strip(),
    )
    db.commit()
    db.refresh(inv)
    return inv


def record_payment(
    db: Session, *, actor: User, invoice_id: int, amount: Decimal, paid_on: date, reference: str
) -> SupplierInvoice:
    inv = get(db, invoice_id, lock=True)
    amount = _m(Decimal(str(amount)))
    if not (reference or "").strip():
        raise DomainError("reference_required", "Payment reference is required")
    if amount <= 0 or inv.paid_amount + amount > inv.approved_amount:
        raise DomainError(
            "exceeds_approved",
            f"Only ₹{inv.approved_amount - inv.paid_amount:,.2f} is approved and unpaid",
        )
    if paid_on > date.today():
        raise DomainError("invalid_date", "Payment date cannot be in the future")
    db.add(
        InvoicePayment(
            invoice_id=inv.id,
            amount=amount,
            paid_on=paid_on,
            reference=reference.strip()[:100],
            recorded_by_id=actor.id,
        )
    )
    inv.paid_amount += amount
    inv.payment_status = (
        PaymentStatus.PAID.value
        if inv.paid_amount >= inv.approved_amount and inv.status == InvoiceStatus.APPROVED.value
        else PaymentStatus.PARTIALLY_PAID.value
    )
    audit.record(
        db,
        actor=actor,
        action="invoice.payment",
        entity_type="supplier_invoice",
        entity_id=inv.id,
        after={"amount": amount, "paid_total": inv.paid_amount, "reference": reference.strip()},
    )
    db.commit()
    db.refresh(inv)
    return inv


# ---------------------------------------------------------------- credit notes
def request_credit_note(
    db: Session,
    *,
    actor: User,
    invoice_id: int,
    po_line_no: int,
    quantity: Decimal,
    reason: str | None,
) -> CreditNote:
    if not reason or not reason.strip():
        raise DomainError("reason_required", "A reason is required")
    inv = get(db, invoice_id)
    _lock_po_invoices(db, inv)
    il = next((x for x in inv.lines if x.po_line_no == po_line_no), None)
    if il is None:
        raise DomainError("invalid_line", f"{inv.number} has no line {po_line_no}")
    qty = to_qty(quantity)
    eligible = _refund_eligible(db, inv.po_id).get(po_line_no, ZERO)
    already = db.scalar(
        select(func.coalesce(func.sum(CreditNote.quantity), 0)).where(
            CreditNote.po_id == inv.po_id,
            CreditNote.po_line_no == po_line_no,
            CreditNote.status != CreditNoteStatus.CANCELLED.value,
        )
    )
    if qty <= 0 or qty + already > eligible:
        raise DomainError(
            "not_credit_note_eligible",
            f"Line {po_line_no}: credit notes are for rejected quantity the supplier will not "
            f"replace (refund or written off). Eligible: {_s(eligible - already)}. If a "
            "replacement is pending, wait for it or close the replacement case first.",
        )
    case = db.scalar(
        select(ReplacementCase)
        .where(ReplacementCase.po_id == inv.po_id, ReplacementCase.po_line_no == po_line_no)
        .order_by(ReplacementCase.id.desc())
    )
    cn = CreditNote(
        supplier_id=inv.supplier_id,
        po_id=inv.po_id,
        invoice_id=inv.id,
        replacement_case_id=case.id if case else None,
        po_line_no=po_line_no,
        quantity=qty,
        unit_price=il.unit_price,
        tax_percent=il.tax_percent,
        amount_requested=_m(_amt(qty, il.unit_price, il.tax_percent)),
        reason=reason.strip(),
        status=CreditNoteStatus.REQUESTED.value,
        requested_by_id=actor.id,
    )
    db.add(cn)
    db.flush()
    audit.record(
        db,
        actor=actor,
        action="credit_note.request",
        entity_type="credit_note",
        entity_id=cn.id,
        after={
            "number": cn.number,
            "invoice": inv.number,
            "po": inv.po.number,
            "quantity": qty,
            "amount": cn.amount_requested,
        },
        reason=reason.strip(),
    )
    _email_credit_note_request(db, inv, cn)
    db.commit()
    db.refresh(cn)
    return cn


def _email_credit_note_request(db: Session, inv: SupplierInvoice, cn: CreditNote) -> None:
    from app.services import messaging

    contacts = [c for c in inv.supplier.contacts if c.is_active and c.email]
    contact = next((c for c in contacts if c.is_primary), contacts[0] if contacts else None)
    if contact is None:
        return
    body = (
        f"Dear {inv.supplier.legal_name},\n\nPlease issue a credit note against your invoice "
        f"{inv.supplier_invoice_no} ({inv.po.number}, line {cn.po_line_no}) for "
        f"{_s(cn.quantity)} units rejected at quality inspection and not replaced: "
        f"₹{cn.amount_requested:,.2f} incl. GST ({cn.number}).\n\nReason: {cn.reason}\n\n"
        "Apex Industrial Components — Accounts"
    )
    try:
        messaging.send_email(
            contact.email, f"Credit note request {cn.number} — {inv.po.number}", body
        )
    except messaging.SendError:
        pass


def record_credit_note(
    db: Session,
    *,
    actor: User,
    credit_note_id: int,
    supplier_credit_note_no: str,
    credit_note_date: date,
    amount: Decimal,
) -> CreditNote:
    cn = db.execute(
        select(CreditNote).where(CreditNote.id == credit_note_id).with_for_update(of=CreditNote)
    ).scalar_one_or_none()
    if cn is None:
        raise NotFound("credit_note_not_found", "Credit note not found")
    if cn.status not in (CreditNoteStatus.REQUESTED.value, CreditNoteStatus.RECEIVED.value):
        raise Conflict("invalid_status", f"{cn.number} is {cn.status}")
    no = (supplier_credit_note_no or "").strip()
    if not no:
        raise DomainError("number_required", "Supplier credit note number is required")
    amount = _m(Decimal(str(amount)))
    cn.supplier_credit_note_no = no
    cn.credit_note_date = credit_note_date
    cn.amount_received = amount
    cn.recorded_by_id = actor.id
    cn.recorded_at = _now()
    cn.status = (
        CreditNoteStatus.VERIFIED.value
        if abs(amount - cn.amount_requested) <= ROUNDING
        else CreditNoteStatus.RECEIVED.value
    )
    inv = get(db, cn.invoice_id, lock=True)
    db.flush()
    if (
        cn.status == CreditNoteStatus.VERIFIED.value
        and inv.status == InvoiceStatus.PARTIALLY_APPROVED.value
    ):
        rec = reconcile(db, inv)
        if rec["disputed_unresolved"] <= ROUNDING and rec["approvable_now"] <= 0:
            inv.status = InvoiceStatus.APPROVED.value
            if inv.paid_amount >= inv.approved_amount and inv.paid_amount > 0:
                inv.payment_status = PaymentStatus.PAID.value
    audit.record(
        db,
        actor=actor,
        action="credit_note.record",
        entity_type="credit_note",
        entity_id=cn.id,
        after={
            "supplier_no": no,
            "amount": amount,
            "requested": cn.amount_requested,
            "status": cn.status,
        },
    )
    if cn.status != CreditNoteStatus.VERIFIED.value:
        notify(
            db,
            users_with_permission(db, P.INVOICES_APPROVE.value),
            kind="credit_note_mismatch",
            title=f"{cn.number}: supplier credited ₹{amount:,.2f}, "
            f"requested ₹{cn.amount_requested:,.2f}",
            link=f"/invoices/{cn.invoice_id}",
            exclude=actor.id,
        )
    db.commit()
    db.refresh(cn)
    return cn
