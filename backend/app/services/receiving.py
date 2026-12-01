"""Goods receipt, quality inspection and replacement/refund cases (FR-12, FR-13).

* A receipt records what physically arrived and puts it in QUARANTINE: it is on hand but never
  available. Only the quality inspection moves stock, accepted to USABLE and rejected to REJECTED,
  so only accepted stock reaches requisitions (through `requisitions.sync_stock`).
* The inspector must be someone other than the receiver (configurable).
* Rejected quantity opens a replacement/refund case. Replacements are received and inspected
  again. Whatever the supplier can't replace becomes a linked SHORTFALL procurement requirement.
* A PO closes only when every line is accepted in full or the gap is covered by an authorised
  exception (written-off case quantity or a short-close). The requirement is FULFILLED when all
  its POs are closed.
"""

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import Conflict, DomainError, Forbidden, NotFound
from app.core.rbac import P
from app.models import (
    OPEN_PO_STATUSES,
    CaseResolution,
    CaseStatus,
    GoodsReceipt,
    GoodsReceiptLine,
    InspectionEvidence,
    InspectionResult,
    PoStatus,
    PurchaseOrder,
    QualityInspection,
    ReceiptKind,
    ReceiptStatus,
    ReplacementCase,
    ReplacementCaseEvent,
    RequirementStatus,
    StockStatus,
    TransactionType,
    User,
    Warehouse,
)
from app.services import audit, availability, messaging, performance, procurement, storage
from app.services import settings as settings_svc
from app.services.ledger import LineSpec, post_transaction, to_qty
from app.services.notify import notify, users_with_permission

ZERO = Decimal(0)
OPEN_CASE = (
    CaseStatus.AWAITING_SUPPLIER.value,
    CaseStatus.REPLACEMENT_PENDING.value,
    CaseStatus.REFUND_PENDING.value,
)


def _now() -> datetime:
    return datetime.now(UTC)


def _reason(text: str | None, what: str) -> str:
    if not text or not text.strip():
        raise DomainError("reason_required", f"A reason is required for {what}")
    return text.strip()


def _s(d: Decimal) -> str:
    return format(d.normalize(), "f")


def _lock_po(db: Session, po_id: int) -> PurchaseOrder:
    po = db.execute(
        select(PurchaseOrder)
        .where(PurchaseOrder.id == po_id)
        .with_for_update(of=PurchaseOrder)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if po is None:
        raise NotFound("po_not_found", "Purchase order not found")
    return po


def get_receipt(db: Session, grn_id: int, lock: bool = False) -> GoodsReceipt:
    stmt = select(GoodsReceipt).where(GoodsReceipt.id == grn_id)
    if lock:
        stmt = stmt.with_for_update(of=GoodsReceipt).execution_options(populate_existing=True)
    g = db.execute(stmt).scalar_one_or_none()
    if g is None:
        raise NotFound("receipt_not_found", "Goods receipt not found")
    return g


def get_case(db: Session, case_id: int, lock: bool = False) -> ReplacementCase:
    stmt = select(ReplacementCase).where(ReplacementCase.id == case_id)
    if lock:
        stmt = stmt.with_for_update(of=ReplacementCase).execution_options(populate_existing=True)
    c = db.execute(stmt).scalar_one_or_none()
    if c is None:
        raise NotFound("case_not_found", "Replacement case not found")
    return c


# ---------------------------------------------------------------- PO quantity picture
def po_lines(
    db: Session,
    po: PurchaseOrder,
    receipts: list[GoodsReceipt] | None = None,
    cases: list[ReplacementCase] | None = None,
) -> dict[int, dict]:
    """Per PO line: ordered vs received / accepted / rejected / replaced / written off.

    `receipts` (non-cancelled) and `cases` may be passed in when many POs are processed at once
    (see invoices.prefetch_po_facts); otherwise they are loaded here."""
    cur = po.current
    out: dict[int, dict] = {}
    for it in cur.items:
        out[it.line_no] = {
            "line_no": it.line_no,
            "material_id": it.material_id,
            "material_code": it.material.code,
            "uom": it.uom,
            "ordered": it.quantity,
            "unit_price": it.unit_price,
            "tax_percent": it.tax_percent,
            "received": ZERO,
            "accepted": ZERO,
            "rejected": ZERO,
            "pending_inspection": ZERO,
            "replacement_received": ZERO,
            "replacement_accepted": ZERO,
            "replacement_rejected": ZERO,
            "written_off": ZERO,
            "replacement_outstanding": ZERO,
            "open_cases": 0,
        }
    if receipts is None:
        receipts = db.scalars(
            select(GoodsReceipt).where(
                GoodsReceipt.po_id == po.id, GoodsReceipt.status != ReceiptStatus.CANCELLED.value
            )
        ).all()
    if cases is None:
        cases = db.scalars(select(ReplacementCase).where(ReplacementCase.po_id == po.id)).all()
    for g in receipts:
        repl = g.kind == ReceiptKind.REPLACEMENT.value
        for ln in g.lines:
            row = out.get(ln.po_line_no)
            if row is None:
                continue
            if repl:
                row["replacement_received"] += ln.quantity_received
            else:
                row["received"] += ln.quantity_received
            if ln.quantity_accepted is None:
                row["pending_inspection"] += ln.quantity_received
            elif repl:
                row["replacement_accepted"] += ln.quantity_accepted
                row["replacement_rejected"] += ln.quantity_rejected
            else:
                row["accepted"] += ln.quantity_accepted
                row["rejected"] += ln.quantity_rejected
    for c in cases:
        row = out.get(c.po_line_no)
        if row is None:
            continue
        row["written_off"] += c.quantity_written_off
        row["replacement_outstanding"] += c.quantity_outstanding
        if c.status in OPEN_CASE:
            row["open_cases"] += 1
    for row in out.values():
        row["accepted_total"] = row["accepted"] + row["replacement_accepted"]
        row["outstanding_receipt"] = max(row["ordered"] - row["received"], ZERO)
        short_closed = row["outstanding_receipt"] if po.short_closed_by_id else ZERO
        row["short_closed"] = short_closed
        row["complete"] = (
            row["pending_inspection"] == 0
            and row["open_cases"] == 0
            and row["accepted_total"] + row["written_off"] + short_closed >= row["ordered"]
        )
    return out


def refresh_po_status(db: Session, po: PurchaseOrder, actor: User | None) -> None:
    db.flush()
    if po.status in (PoStatus.CANCELLED.value, PoStatus.CLOSED.value):
        return
    lines = po_lines(db, po)
    any_received = any(r["received"] > 0 for r in lines.values())
    all_received = po.short_closed_by_id is not None or all(
        r["received"] >= r["ordered"] for r in lines.values()
    )
    if all(r["complete"] for r in lines.values()):
        po.status = PoStatus.CLOSED.value
        po.closed_at = _now()
        audit.record(
            db,
            actor=actor,
            action="po.closed",
            entity_type="purchase_order",
            entity_id=po.id,
            after={"number": po.number},
        )
        _maybe_fulfil_requirement(db, po, actor)
    elif all_received and any_received:
        po.status = PoStatus.RECEIVED.value
    elif any_received:
        po.status = PoStatus.PARTIALLY_RECEIVED.value
    elif po.status in (PoStatus.PARTIALLY_RECEIVED.value, PoStatus.RECEIVED.value):
        po.status = PoStatus.SENT.value if po.sent_at else PoStatus.ISSUED.value


def _maybe_fulfil_requirement(db: Session, po: PurchaseOrder, actor: User | None) -> None:
    req = po.requirement
    if req.status != RequirementStatus.ORDERED.value:
        return
    others = db.scalars(
        select(PurchaseOrder).where(
            PurchaseOrder.requirement_id == req.id,
            PurchaseOrder.id != po.id,
            PurchaseOrder.status.in_(OPEN_PO_STATUSES),
        )
    ).all()
    if others:
        return
    req.status = RequirementStatus.FULFILLED.value
    procurement.snapshot(db, req, "FULFILLED", actor, f"All purchase orders closed ({po.number})")


# ---------------------------------------------------------------- receipts
RECEIVABLE = (PoStatus.ISSUED.value, PoStatus.SENT.value, PoStatus.PARTIALLY_RECEIVED.value)


def create_receipt(
    db: Session,
    *,
    actor: User,
    po_id: int,
    warehouse_id: int,
    delivery_date: date,
    lines: list[dict],
    supplier_delivery_ref: str | None = None,
    vehicle_ref: str | None = None,
    notes: str | None = None,
    replacement_case_id: int | None = None,
    idempotency_key: str | None = None,
) -> GoodsReceipt:
    if idempotency_key:
        prior = db.scalar(
            select(GoodsReceipt).where(GoodsReceipt.idempotency_key == idempotency_key)
        )
        if prior is not None:
            if prior.received_by_id != actor.id:
                raise Conflict("idempotency_key_reused", "Idempotency-Key already used")
            return prior
    po = _lock_po(db, po_id)
    wh = db.get(Warehouse, warehouse_id)
    if wh is None or not wh.is_active:
        raise DomainError("invalid_warehouse", "Choose an active warehouse")
    if delivery_date > date.today():
        raise DomainError("invalid_date", "Delivery date cannot be in the future")
    if not lines:
        raise DomainError("no_lines", "Enter at least one received quantity")
    case = None
    if replacement_case_id is not None:
        case = get_case(db, replacement_case_id, lock=True)
        if case.po_id != po.id:
            raise DomainError("case_mismatch", "Replacement case is for another PO")
        if case.status != CaseStatus.REPLACEMENT_PENDING.value:
            raise Conflict(
                "invalid_status",
                f"{case.number} is {case.status}; record the supplier's replacement commitment "
                "first",
            )
    elif po.status not in RECEIVABLE:
        raise Conflict(
            "invalid_status",
            f"{po.number} is {po.status}; nothing more can be received against it",
        )
    picture = po_lines(db, po)
    tol = Decimal(int(settings_svc.get(db, "receipt.over_receipt_tolerance_percent")))
    seen: set[int] = set()
    built: list[GoodsReceiptLine] = []
    for ln in lines:
        line_no = int(ln["po_line_no"]) if case is None else case.po_line_no
        if line_no in seen:
            raise DomainError("duplicate_line", f"PO line {line_no} entered twice")
        seen.add(line_no)
        row = picture.get(line_no)
        if row is None:
            raise DomainError("invalid_line", f"{po.number} has no line {line_no}")
        qty = to_qty(ln["quantity"])
        if qty <= 0:
            raise DomainError("invalid_quantity", "Received quantity must be positive")
        if case is not None:
            if qty > case.quantity_outstanding:
                raise DomainError(
                    "over_receipt",
                    f"{case.number} has {_s(case.quantity_outstanding)} outstanding; "
                    f"cannot receive {_s(qty)} as replacement",
                )
        else:
            allowed = row["ordered"] * (1 + tol / 100) - row["received"]
            if qty > allowed:
                raise DomainError(
                    "over_receipt",
                    f"Line {line_no}: ordered {_s(row['ordered'])}, already received "
                    f"{_s(row['received'])}; {_s(qty)} would exceed the order",
                    {"ordered": str(row["ordered"]), "received": str(row["received"])},
                )
        built.append(
            GoodsReceiptLine(
                po_line_no=line_no,
                material_id=row["material_id"],
                batch_no=(ln.get("batch_no") or "").strip()[:80],
                quantity_received=qty,
            )
        )
    g = GoodsReceipt(
        kind=ReceiptKind.REPLACEMENT.value if case else ReceiptKind.PURCHASE.value,
        po_id=po.id,
        po_revision=po.current_revision,
        replacement_case_id=case.id if case else None,
        supplier_id=po.supplier_id,
        warehouse_id=wh.id,
        delivery_date=delivery_date,
        supplier_delivery_ref=(supplier_delivery_ref or "").strip() or None,
        vehicle_ref=(vehicle_ref or "").strip() or None,
        notes=(notes or "").strip() or None,
        status=ReceiptStatus.PENDING_INSPECTION.value,
        received_by_id=actor.id,
        idempotency_key=idempotency_key,
    )
    db.add(g)
    db.flush()
    for b in built:
        b.receipt_id = g.id
        db.add(b)
    db.flush()
    txn = post_transaction(
        db,
        txn_type=TransactionType.REPLACEMENT_RECEIPT if case else TransactionType.GOODS_RECEIPT,
        actor=actor,
        reference_type="goods_receipt",
        reference_id=g.number,
        reason=f"{po.number}" + (f" replacement for {case.number}" if case else ""),
        lines=[
            LineSpec(b.material_id, wh.id, StockStatus.QUARANTINE, b.quantity_received, b.batch_no)
            for b in built
        ],
    )
    g.receipt_txn_id = txn.id
    db.flush()
    if case is not None:
        _case_event(
            db,
            case,
            "REPLACEMENT_RECEIVED",
            actor,
            {"grn": g.number, "quantity": built[0].quantity_received},
        )
    db.refresh(g)
    refresh_po_status(db, po, actor)
    audit.record(
        db,
        actor=actor,
        action="receipt.create",
        entity_type="goods_receipt",
        entity_id=g.id,
        after={
            "number": g.number,
            "po": po.number,
            "kind": g.kind,
            "warehouse": wh.code,
            "delivery_date": delivery_date,
            "lines": [
                {"line": b.po_line_no, "batch": b.batch_no, "received": b.quantity_received}
                for b in built
            ],
        },
    )
    notify(
        db,
        users_with_permission(db, P.QUALITY_INSPECT.value),
        kind="inspection_needed",
        title=f"{g.number}: {po.supplier.code} delivery awaiting quality inspection",
        body=", ".join(
            f"{b.material.code if b.material else ''} {_s(b.quantity_received)}" for b in built
        ),
        link=f"/receipts/{g.id}",
        exclude=actor.id,
    )
    db.commit()
    db.refresh(g)
    performance.queue_refresh([g.supplier_id], f"RECEIPT:{g.number}")
    return g


def cancel_receipt(db: Session, *, actor: User, grn_id: int, reason: str | None) -> GoodsReceipt:
    """Entered in error, before inspection: stock leaves quarantine via a reversal."""
    reason = _reason(reason, "cancelling a receipt")
    g = get_receipt(db, grn_id)
    po = _lock_po(db, g.po_id)
    g = get_receipt(db, grn_id, lock=True)
    if g.status != ReceiptStatus.PENDING_INSPECTION.value:
        raise Conflict("invalid_status", f"{g.number} is {g.status}; inspected receipts stand")
    from app.models import InventoryTransaction

    original = db.get(InventoryTransaction, g.receipt_txn_id)
    post_transaction(
        db,
        txn_type=TransactionType.REVERSAL,
        actor=actor,
        reason=reason,
        reversal_of_id=original.id,
        reference_type="goods_receipt",
        reference_id=g.number,
        lines=[
            LineSpec(
                ln.material_id,
                ln.warehouse_id,
                StockStatus(ln.stock_status),
                -ln.quantity,
                ln.batch_no,
            )
            for ln in original.lines
        ],
    )
    g.status = ReceiptStatus.CANCELLED.value
    g.cancelled_by_id = actor.id
    g.cancel_reason = reason
    if g.replacement_case_id:
        _case_event(
            db,
            get_case(db, g.replacement_case_id),
            "REPLACEMENT_RECEIPT_CANCELLED",
            actor,
            {"grn": g.number},
            reason,
        )
    refresh_po_status(db, po, actor)
    audit.record(
        db,
        actor=actor,
        action="receipt.cancel",
        entity_type="goods_receipt",
        entity_id=g.id,
        reason=reason,
    )
    db.commit()
    performance.queue_refresh([g.supplier_id], f"RECEIPT_CANCELLED:{g.number}")
    db.refresh(g)
    return g


# ---------------------------------------------------------------- quality inspection
def inspect(
    db: Session,
    *,
    actor: User,
    grn_id: int,
    lines: list[dict],
    notes: str | None = None,
    checks: dict | None = None,
    files: list[tuple[str, str, bytes]] | None = None,
) -> GoodsReceipt:
    from app.services import requisitions

    g = get_receipt(db, grn_id)
    po = _lock_po(db, g.po_id)
    g = get_receipt(db, grn_id, lock=True)
    if g.status != ReceiptStatus.PENDING_INSPECTION.value:
        raise Conflict("invalid_status", f"{g.number} is {g.status}")
    if g.received_by_id == actor.id and settings_svc.get(db, "quality.inspector_must_differ"):
        raise Forbidden("same_person", "The person who received the goods cannot inspect them")
    by_id = {ln.id: ln for ln in g.lines}
    given = {int(x["line_id"]): x for x in lines}
    if set(given) != set(by_id):
        raise DomainError("incomplete_inspection", "Record a result for every received line")
    for lid, x in given.items():
        ln = by_id[lid]
        acc = to_qty(x["quantity_accepted"])
        rej = to_qty(x["quantity_rejected"])
        if acc < 0 or rej < 0 or acc + rej != ln.quantity_received:
            raise DomainError(
                "quantities_dont_balance",
                f"Line {ln.po_line_no}: accepted + rejected must equal received "
                f"({_s(ln.quantity_received)})",
            )
        if rej > 0 and not (x.get("rejection_reason") or "").strip():
            raise DomainError("reason_required", f"Line {ln.po_line_no}: give the rejection reason")
        ln.quantity_accepted = acc
        ln.quantity_rejected = rej
        ln.rejection_reason = (x.get("rejection_reason") or "").strip() or None
    total_acc = sum((ln.quantity_accepted for ln in g.lines), ZERO)
    total_rej = sum((ln.quantity_rejected for ln in g.lines), ZERO)
    result = (
        InspectionResult.ACCEPTED
        if total_rej == 0
        else InspectionResult.REJECTED
        if total_acc == 0
        else InspectionResult.PARTIALLY_ACCEPTED
    )
    specs: list[LineSpec] = []
    for ln in g.lines:
        specs.append(
            LineSpec(
                ln.material_id,
                g.warehouse_id,
                StockStatus.QUARANTINE,
                -ln.quantity_received,
                ln.batch_no,
            )
        )
        if ln.quantity_accepted > 0:
            specs.append(
                LineSpec(
                    ln.material_id,
                    g.warehouse_id,
                    StockStatus.USABLE,
                    ln.quantity_accepted,
                    ln.batch_no,
                )
            )
        if ln.quantity_rejected > 0:
            specs.append(
                LineSpec(
                    ln.material_id,
                    g.warehouse_id,
                    StockStatus.REJECTED,
                    ln.quantity_rejected,
                    ln.batch_no,
                )
            )
    txn = post_transaction(
        db,
        txn_type=TransactionType.QUALITY_RELEASE,
        actor=actor,
        reference_type="goods_receipt",
        reference_id=g.number,
        reason=f"Quality inspection of {g.number}: {result.value}",
        lines=specs,
    )
    qi = QualityInspection(
        receipt_id=g.id,
        result=result.value,
        notes=(notes or "").strip() or None,
        checks=checks or {},
        inspector_id=actor.id,
        release_txn_id=txn.id,
    )
    db.add(qi)
    db.flush()
    for filename, content_type, data in files or []:
        digest, key = storage.store(data, content_type or "application/octet-stream")
        db.add(
            InspectionEvidence(
                inspection_id=qi.id,
                filename=(filename or "evidence")[:255],
                content_type=(content_type or "application/octet-stream")[:120],
                size_bytes=len(data),
                sha256=digest,
                storage_key=key,
                uploaded_by_id=actor.id,
            )
        )
    g.status = ReceiptStatus.INSPECTED.value
    created_cases = []
    if g.kind == ReceiptKind.PURCHASE.value:
        deadline_days = int(settings_svc.get(db, "replacement.default_deadline_days"))
        for ln in g.lines:
            if ln.quantity_rejected > 0:
                c = ReplacementCase(
                    po_id=po.id,
                    po_line_no=ln.po_line_no,
                    receipt_line_id=ln.id,
                    supplier_id=po.supplier_id,
                    material_id=ln.material_id,
                    warehouse_id=g.warehouse_id,
                    batch_no=ln.batch_no,
                    quantity_rejected=ln.quantity_rejected,
                    rejection_reason=ln.rejection_reason,
                    deadline=date.today() + timedelta(days=deadline_days),
                    status=CaseStatus.AWAITING_SUPPLIER.value,
                )
                db.add(c)
                db.flush()
                _case_event(
                    db,
                    c,
                    "OPENED",
                    actor,
                    {"grn": g.number, "rejected": ln.quantity_rejected},
                    ln.rejection_reason,
                )
                created_cases.append(c)
    else:
        case = get_case(db, g.replacement_case_id, lock=True)
        ln = g.lines[0]
        case.quantity_replaced += ln.quantity_accepted
        _case_event(
            db,
            case,
            "REPLACEMENT_INSPECTED",
            actor,
            {"grn": g.number, "accepted": ln.quantity_accepted, "rejected": ln.quantity_rejected},
            ln.rejection_reason,
        )
        if case.quantity_outstanding == 0:
            case.status = CaseStatus.CLOSED.value
            case.closed_at = _now()
            case.close_note = "Fully replaced"
            _case_event(db, case, "CLOSED", actor, {"reason": "fully replaced"})
    for mid, wid in sorted({(ln.material_id, g.warehouse_id) for ln in g.lines}):
        requisitions.sync_stock(db, mid, wid, actor)
    db.flush()
    refresh_po_status(db, po, actor)
    audit.record(
        db,
        actor=actor,
        action="quality.inspect",
        entity_type="goods_receipt",
        entity_id=g.id,
        after={
            "inspection": qi.number,
            "result": result.value,
            "lines": [
                {
                    "line": ln.po_line_no,
                    "accepted": ln.quantity_accepted,
                    "rejected": ln.quantity_rejected,
                    "reason": ln.rejection_reason,
                }
                for ln in g.lines
            ],
            "cases": [c.number for c in created_cases],
        },
    )
    if created_cases:
        notify(
            db,
            users_with_permission(db, P.REPLACEMENT_MANAGE.value),
            kind="quality_rejection",
            title=f"{g.number}: quality rejected {_s(total_rej)} from {po.supplier.code}",
            body="Replacement/refund case(s) "
            + ", ".join(c.number for c in created_cases)
            + " opened — record the supplier's commitment.",
            link=f"/replacements/{created_cases[0].id}",
        )
    notify(
        db,
        [g.received_by_id],
        kind="inspection_done",
        title=f"{g.number} inspected: {result.value.replace('_', ' ').lower()}",
        link=f"/receipts/{g.id}",
        exclude=actor.id,
    )
    db.commit()
    db.refresh(g)
    performance.queue_refresh([g.supplier_id], f"INSPECTION:{g.number}")
    return g


# ---------------------------------------------------------------- replacement cases
def _case_event(db, case, event, actor, data=None, note=None):
    db.add(
        ReplacementCaseEvent(
            case_id=case.id,
            event=event,
            data=audit._jsonable(data or {}),
            note=note,
            actor_id=actor.id if actor else None,
        )
    )


def record_commitment(
    db: Session,
    *,
    actor: User,
    case_id: int,
    resolution: str,
    supplier_commitment: str | None,
    quantity_promised: Decimal | None = None,
    deadline: date | None = None,
) -> ReplacementCase:
    case = get_case(db, case_id, lock=True)
    if case.status not in OPEN_CASE:
        raise Conflict("invalid_status", f"{case.number} is {case.status}")
    commitment = _reason(supplier_commitment, "the supplier commitment")
    res = CaseResolution(resolution).value
    if case.quantity_replaced > 0 and res == CaseResolution.REFUND.value:
        raise DomainError(
            "invalid_resolution", "Replacement already received; close the case instead"
        )
    if res == CaseResolution.REPLACEMENT.value:
        if quantity_promised is None or deadline is None:
            raise DomainError(
                "commitment_incomplete", "Promised quantity and deadline are required"
            )
        qty = to_qty(quantity_promised)
        if qty <= 0 or qty > case.quantity_outstanding:
            raise DomainError(
                "invalid_quantity",
                f"Promised quantity must be between 0 and {_s(case.quantity_outstanding)}",
            )
        if deadline < date.today():
            raise DomainError("invalid_deadline", "Deadline cannot be in the past")
        case.quantity_promised = qty
        case.deadline = deadline
        case.status = CaseStatus.REPLACEMENT_PENDING.value
    else:
        case.quantity_promised = None
        case.status = CaseStatus.REFUND_PENDING.value
    case.resolution = res
    case.supplier_commitment = commitment
    case.row_version += 1
    case.last_reminder_at = None
    case.escalated_at = None
    _case_event(
        db,
        case,
        "COMMITMENT",
        actor,
        {"resolution": res, "quantity_promised": case.quantity_promised, "deadline": case.deadline},
        commitment,
    )
    audit.record(
        db,
        actor=actor,
        action="replacement.commitment",
        entity_type="replacement_case",
        entity_id=case.id,
        after={
            "resolution": res,
            "quantity_promised": case.quantity_promised,
            "deadline": case.deadline,
        },
        reason=commitment,
    )
    db.commit()
    db.refresh(case)
    return case


def extend_deadline(
    db: Session, *, actor: User, case_id: int, new_deadline: date, reason: str | None
) -> ReplacementCase:
    reason = _reason(reason, "extending a replacement deadline")
    case = get_case(db, case_id, lock=True)
    if case.status != CaseStatus.REPLACEMENT_PENDING.value:
        raise Conflict("invalid_status", f"{case.number} is {case.status}")
    if case.deadline and new_deadline <= case.deadline:
        raise DomainError("invalid_deadline", "The new deadline must be later than the current one")
    old = case.deadline
    case.deadline = new_deadline
    case.last_reminder_at = None
    case.escalated_at = None
    case.row_version += 1
    _case_event(db, case, "DEADLINE_EXTENDED", actor, {"from": old, "to": new_deadline}, reason)
    audit.record(
        db,
        actor=actor,
        action="replacement.extend",
        entity_type="replacement_case",
        entity_id=case.id,
        before={"deadline": old},
        after={"deadline": new_deadline},
        reason=reason,
    )
    db.commit()
    db.refresh(case)
    return case


def return_to_supplier(
    db: Session, *, actor: User, case_id: int, quantity: Decimal, note: str | None
) -> ReplacementCase:
    note = _reason(note, "returning goods (gate pass / vehicle / docket)")
    case = get_case(db, case_id)
    availability.lock_materials(db, [case.material_id])
    case = get_case(db, case_id, lock=True)
    qty = to_qty(quantity)
    rejected_total = case.quantity_rejected + _replacement_rejections(db, case)
    if qty <= 0 or case.quantity_returned + qty > rejected_total:
        raise DomainError(
            "invalid_quantity",
            f"Only {_s(rejected_total - case.quantity_returned)} rejected quantity can be returned",
        )
    post_transaction(
        db,
        txn_type=TransactionType.RETURN_TO_SUPPLIER,
        actor=actor,
        reference_type="replacement_case",
        reference_id=case.number,
        reason=note,
        lines=[
            LineSpec(case.material_id, case.warehouse_id, StockStatus.REJECTED, -qty, case.batch_no)
        ],
    )
    case.quantity_returned += qty
    _case_event(db, case, "RETURNED", actor, {"quantity": qty}, note)
    audit.record(
        db,
        actor=actor,
        action="replacement.return",
        entity_type="replacement_case",
        entity_id=case.id,
        after={"returned": qty},
        reason=note,
    )
    db.commit()
    db.refresh(case)
    return case


def _replacement_rejections(db: Session, case: ReplacementCase) -> Decimal:
    total = ZERO
    for g in db.scalars(
        select(GoodsReceipt).where(
            GoodsReceipt.replacement_case_id == case.id,
            GoodsReceipt.status == ReceiptStatus.INSPECTED.value,
        )
    ):
        total += sum((ln.quantity_rejected or ZERO for ln in g.lines), ZERO)
    return total


def close_case(
    db: Session, *, actor: User, case_id: int, note: str | None, create_requirement: bool = True
) -> ReplacementCase:
    """Close the case. Anything not replaced is written off: it needs a credit note (finance)
    and, unless declined with a reason, a linked SHORTFALL procurement requirement."""
    note = _reason(note, "closing a replacement case")
    case = get_case(db, case_id)
    po = _lock_po(db, case.po_id)
    case = get_case(db, case_id, lock=True)
    if case.status not in OPEN_CASE:
        raise Conflict("invalid_status", f"{case.number} is {case.status}")
    pending = db.scalar(
        select(GoodsReceipt.id).where(
            GoodsReceipt.replacement_case_id == case.id,
            GoodsReceipt.status == ReceiptStatus.PENDING_INSPECTION.value,
        )
    )
    if pending:
        raise Conflict("inspection_pending", "A replacement delivery is still awaiting inspection")
    outstanding = case.quantity_outstanding
    shortfall = None
    if outstanding > 0:
        case.quantity_written_off += outstanding
        if create_requirement:
            shortfall = procurement.create_shortfall(
                db,
                material_id=case.material_id,
                quantity=outstanding,
                parent_id=po.requirement_id,
                reason=f"{case.number}: {po.supplier.code} could not replace {_s(outstanding)} "
                f"({note})",
                actor=actor,
            )
            case.shortfall_requirement_id = shortfall.id
    case.status = CaseStatus.CLOSED.value
    case.closed_at = _now()
    case.close_note = note
    _case_event(
        db,
        case,
        "CLOSED",
        actor,
        {
            "written_off": outstanding,
            "shortfall_requirement": shortfall.number if shortfall else None,
        },
        note,
    )
    refresh_po_status(db, po, actor)
    audit.record(
        db,
        actor=actor,
        action="replacement.close",
        entity_type="replacement_case",
        entity_id=case.id,
        after={
            "written_off": outstanding,
            "shortfall_requirement": shortfall.number if shortfall else None,
        },
        reason=note,
    )
    if outstanding > 0:
        notify(
            db,
            users_with_permission(db, P.INVOICES_MANAGE.value),
            kind="credit_note_needed",
            title=f"{case.number}: {_s(outstanding)} not replaced by {case.supplier.code} — "
            "credit note due",
            body=f"{po.number} line {case.po_line_no}",
            link=f"/replacements/{case.id}",
        )
    db.commit()
    db.refresh(case)
    return case


# ---------------------------------------------------------------- PO short-close
def short_close_po(
    db: Session, *, actor: User, po_id: int, reason: str | None, create_requirement: bool = True
) -> PurchaseOrder:
    """Supplier will not deliver the rest: stop receiving, record the exception, and (unless
    declined) re-procure the undelivered quantity through a linked SHORTFALL requirement."""
    reason = _reason(reason, "closing a PO short")
    po = _lock_po(db, po_id)
    if po.status not in (
        PoStatus.PARTIALLY_RECEIVED.value,
        PoStatus.SENT.value,
        PoStatus.ISSUED.value,
    ):
        raise Conflict("invalid_status", f"{po.number} is {po.status}")
    lines = po_lines(db, po)
    if all(r["received"] == 0 for r in lines.values()):
        raise DomainError("nothing_received", "Nothing was received; cancel the PO instead")
    outstanding = {
        ln: r["outstanding_receipt"] for ln, r in lines.items() if r["outstanding_receipt"] > 0
    }
    po.short_closed_by_id = actor.id
    po.close_reason = reason
    created = []
    if create_requirement:
        for ln, qty in outstanding.items():
            req = procurement.create_shortfall(
                db,
                material_id=lines[ln]["material_id"],
                quantity=qty,
                parent_id=po.requirement_id,
                reason=f"{po.number} line {ln} closed short by {_s(qty)}: {reason}",
                actor=actor,
            )
            created.append(req.number)
    refresh_po_status(db, po, actor)
    audit.record(
        db,
        actor=actor,
        action="po.short_close",
        entity_type="purchase_order",
        entity_id=po.id,
        after={
            "outstanding": {str(k): v for k, v in outstanding.items()},
            "shortfall_requirements": created,
        },
        reason=reason,
    )
    db.commit()
    db.refresh(po)
    return po


# ---------------------------------------------------------------- reminders / escalation
def run_followups(db: Session, now: datetime | None = None) -> dict:
    """Beat task: overdue deliveries, replacement deadline reminders and escalations."""
    now = now or _now()
    today = now.date()
    out = defaultdict(list)
    interval = timedelta(hours=int(settings_svc.get(db, "delivery.overdue_reminder_hours")))
    managers = users_with_permission(db, P.PROCUREMENT_MANAGE.value)
    for po in db.scalars(
        select(PurchaseOrder).where(
            PurchaseOrder.status.in_([PoStatus.SENT.value, PoStatus.PARTIALLY_RECEIVED.value])
        )
    ):
        due = po.current.delivery_date
        if due is None or due >= today or po.short_closed_by_id:
            continue
        if po.overdue_notified_at and po.overdue_notified_at > now - interval:
            continue
        po.overdue_notified_at = now
        notify(
            db,
            managers,
            kind="delivery_overdue",
            title=f"{po.number}: delivery from {po.supplier.code} overdue since {due}",
            body="Contact the supplier or a backup supplier; contacting a supplier is not a "
            "purchase "
            "authorisation.",
            link=f"/purchase-orders/{po.id}",
        )
        out["overdue_po"].append(po.number)
    remind_days = int(settings_svc.get(db, "replacement.reminder_days_before"))
    handlers = users_with_permission(db, P.REPLACEMENT_MANAGE.value)
    for case in db.scalars(
        select(ReplacementCase).where(
            ReplacementCase.status == CaseStatus.REPLACEMENT_PENDING.value
        )
    ):
        if case.deadline is None:
            continue
        if case.deadline < today:
            if case.escalated_at is None:
                case.escalated_at = now
                notify(
                    db,
                    sorted(set(managers) | set(users_with_permission(db, P.PO_AMEND.value))),
                    kind="replacement_overdue",
                    title=f"{case.number}: replacement from {case.supplier.code} overdue "
                    f"(due {case.deadline})",
                    body=f"{_s(case.quantity_outstanding)} outstanding. Extend the deadline or "
                    "close "
                    "the case (credit note + re-procurement).",
                    link=f"/replacements/{case.id}",
                )
                out["escalated"].append(case.number)
        elif (case.deadline - today).days <= remind_days and (
            case.last_reminder_at is None or case.last_reminder_at < now - timedelta(hours=24)
        ):
            case.last_reminder_at = now
            notify(
                db,
                handlers,
                kind="replacement_due",
                title=f"{case.number}: replacement due {case.deadline}",
                body=f"{_s(case.quantity_outstanding)} outstanding from {case.supplier.code}.",
                link=f"/replacements/{case.id}",
            )
            contact = next(
                (c for c in case.supplier.contacts if c.is_active and c.email and c.is_primary),
                next((c for c in case.supplier.contacts if c.is_active and c.email), None),
            )
            if contact is not None:
                try:
                    messaging.send_email(
                        contact.email,
                        f"Reminder: replacement due {case.deadline} — {case.po.number} "
                        f"({case.number})",
                        f"Dear {case.supplier.legal_name},\n\nThis is a reminder that "
                        f"{_s(case.quantity_outstanding)} of {case.material.code} "
                        f"{case.material.name} rejected against {case.po.number} is due for "
                        f"replacement by {case.deadline}, as committed.\n\nApex Industrial "
                        "Components — Procurement",
                    )
                except messaging.SendError:
                    pass
            out["reminded"].append(case.number)
    db.commit()
    return dict(out)
