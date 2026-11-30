"""Material requisitions, reservations, shortages and material issue (FR-03, FR-04).

Quantities per requisition (all deterministic):
    remaining  = requested − issued
    reserved   = open reservation (reserved − issued − released)
    short      = remaining − reserved          → mirrored in the requisition's shortage ticket

Every function takes the material lock (availability.lock_materials) before touching rows, and
owns its unit of work (commits) unless stated otherwise.
"""

from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import Conflict, DomainError, Forbidden, NotFound
from app.core.rbac import P
from app.models import (
    OPEN_REQUISITION_STATUSES,
    PRIORITY_RANK,
    FulfilmentPreference,
    InventoryTransaction,
    Material,
    MaterialBarcode,
    MaterialRequisition,
    Priority,
    RequisitionStatus,
    ShortageStatus,
    ShortageTicket,
    StockReservation,
    StockStatus,
    TransactionType,
    User,
    Warehouse,
)
from app.services import audit, availability, procurement
from app.services import settings as settings_svc
from app.services.ledger import LineSpec, find_by_idempotency_key, post_transaction, to_qty
from app.services.notify import notify, users_with_permission

ZERO = Decimal(0)
TERMINAL = {
    RequisitionStatus.ISSUED.value,
    RequisitionStatus.CLOSED.value,
    RequisitionStatus.REJECTED.value,
    RequisitionStatus.CANCELLED.value,
}

FIELDS = [
    "status",
    "quantity_requested",
    "quantity_issued",
    "priority",
    "fulfilment_preference",
    "required_by",
]


def _now() -> datetime:
    return datetime.now(UTC)


def _reason(reason: str | None) -> str:
    if not reason or not reason.strip():
        raise DomainError("reason_required", "A reason is required for this operation")
    return reason.strip()


def _link(req: MaterialRequisition) -> str:
    return f"/requisitions/{req.id}"


# ---------------------------------------------------------------- quantities
def remaining(req: MaterialRequisition) -> Decimal:
    return req.quantity_requested - req.quantity_issued


def reserved(req: MaterialRequisition) -> Decimal:
    return req.reservation.open_quantity if req.reservation else ZERO


def short(req: MaterialRequisition) -> Decimal:
    if req.status not in OPEN_REQUISITION_STATUSES:
        return ZERO
    return max(ZERO, remaining(req) - reserved(req))


# ---------------------------------------------------------------- loading / permissions
def _load_locked(db: Session, req_id: int) -> MaterialRequisition:
    """Material lock first, then the row (see availability module docstring)."""
    req = db.get(MaterialRequisition, req_id)
    if req is None:
        raise NotFound("requisition_not_found", "Requisition not found")
    availability.lock_materials(db, [req.material_id])
    return db.execute(
        select(MaterialRequisition)
        .where(MaterialRequisition.id == req_id)
        .with_for_update(of=MaterialRequisition, key_share=True)
        .execution_options(populate_existing=True)
    ).scalar_one()


def can_view(user: User, req: MaterialRequisition) -> bool:
    perms = user.permission_codes
    return req.requested_by_id == user.id or P.REQUISITIONS_READ_ALL.value in perms


def _require_owner_or_approver(user: User, req: MaterialRequisition) -> None:
    if req.requested_by_id != user.id and P.REQUISITIONS_APPROVE.value not in user.permission_codes:
        raise Forbidden(
            "not_requester", "Only the requester or an approver can change this requisition"
        )


# ---------------------------------------------------------------- reservation engine
def _reservation(db: Session, req: MaterialRequisition) -> StockReservation:
    if req.reservation is None:
        req.reservation = StockReservation(
            requisition_id=req.id,
            material_id=req.material_id,
            warehouse_id=req.warehouse_id,
            quantity_reserved=ZERO,
            quantity_issued=ZERO,
            quantity_released=ZERO,
        )
        db.add(req.reservation)
        db.flush()
    return req.reservation


def _release(db: Session, req: MaterialRequisition, qty: Decimal) -> None:
    if qty > 0:
        _reservation(db, req).quantity_released += qty


def _release_all(db: Session, req: MaterialRequisition) -> None:
    _release(db, req, reserved(req))


def _refresh_shortage(
    db: Session, req: MaterialRequisition, actor: User | None, available_hint: Decimal | None = None
) -> ShortageTicket | None:
    """Keep the requisition's shortage ticket equal to its live shortage; open / resolve / cancel
    the ticket and hand new demand to procurement consolidation."""
    db.flush()
    qty_short = short(req)
    ticket = req.shortage
    if ticket is None:
        if qty_short <= 0:
            return None
        ticket = ShortageTicket(
            requisition_id=req.id,
            material_id=req.material_id,
            facility_id=req.facility_id,
            quantity_requested=req.quantity_requested,
            available_at_creation=max(ZERO, available_hint) if available_hint is not None else ZERO,
            initial_shortage=qty_short,
            quantity_short=qty_short,
            status=ShortageStatus.OPEN.value,
        )
        db.add(ticket)
        req.shortage = ticket
        db.flush()
        audit.record(
            db,
            actor=actor,
            action="shortage.created",
            entity_type="shortage_ticket",
            entity_id=ticket.id,
            after={
                "number": ticket.number,
                "requisition": req.number,
                "requested": req.quantity_requested,
                "available": ticket.available_at_creation,
                "shortage": qty_short,
            },
        )
        notify(
            db,
            [req.requested_by_id],
            kind="shortage",
            title=f"{req.number}: {req.material.code} short by {qty_short.normalize():f}",
            body=(
                f"Requested {req.quantity_requested.normalize():f} {req.material.uom}, "
                f"available {ticket.available_at_creation.normalize():f}, reserved "
                f"{reserved(req).normalize():f}, shortage {qty_short.normalize():f}. "
                "Procurement has been notified. You can take a partial issue, reduce the "
                "quantity, or wait for the full quantity."
            ),
            link=_link(req),
        )
        procurement.consolidate(db, ticket, actor)
        return ticket

    if req.status in TERMINAL:
        if ticket.status != ShortageStatus.CANCELLED.value:
            ticket.quantity_short = ZERO
            ticket.status = (
                ShortageStatus.RESOLVED.value
                if req.status == RequisitionStatus.ISSUED.value
                else ShortageStatus.CANCELLED.value
            )
        return ticket

    previous_status = ticket.status
    ticket.quantity_short = qty_short
    ticket.quantity_requested = req.quantity_requested
    if qty_short == 0 and ticket.status == ShortageStatus.OPEN.value:
        ticket.status = ShortageStatus.RESOLVED.value
    elif qty_short > 0 and ticket.status != ShortageStatus.OPEN.value:
        ticket.status = ShortageStatus.OPEN.value
    db.flush()
    if ticket.status == ShortageStatus.OPEN.value and (
        previous_status != ShortageStatus.OPEN.value
        or ticket.requirement_line is None
        or not ticket.requirement_line.is_active
    ):
        procurement.consolidate(db, ticket, actor)
    return ticket


def _allocate(db: Session, req: MaterialRequisition, actor: User | None) -> Decimal:
    """Reserve as much unreserved stock as the requisition still needs. Caller holds the lock."""
    free = availability.available(db, req.material_id, req.warehouse_id)
    need = remaining(req) - reserved(req)
    take = min(max(free, ZERO), need)
    if take > 0:
        _reservation(db, req).quantity_reserved += take
    _refresh_shortage(db, req, actor, available_hint=free)
    return take


def _open_requisitions(db: Session, material_id: int, warehouse_id: int):
    reqs = db.scalars(
        select(MaterialRequisition)
        .where(
            MaterialRequisition.material_id == material_id,
            MaterialRequisition.warehouse_id == warehouse_id,
            MaterialRequisition.status.in_(OPEN_REQUISITION_STATUSES),
        )
        .execution_options(populate_existing=True)
    ).all()
    # Allocation order: priority, then required-by date, then first come.
    return sorted(
        reqs, key=lambda r: (PRIORITY_RANK[Priority(r.priority)], r.required_by, r.created_at, r.id)
    )


def sync_stock(db: Session, material_id: int, warehouse_id: int, actor: User | None) -> None:
    """Re-balance reservations after USABLE stock changed (does not commit).

    * Stock physically lost (damage, negative adjustment, reversal) below what is reserved →
      release reservations, lowest priority / latest need first; their shortage re-opens.
    * Stock added (opening count, transfer in, positive adjustment) → allocate it to open
      shortages in priority order.
    """
    availability.lock_materials(db, [material_id])
    db.flush()
    free = availability.available(db, material_id, warehouse_id)
    if free == 0:
        return
    reqs = _open_requisitions(db, material_id, warehouse_id)
    if free < 0:
        deficit = -free
        for req in reversed(reqs):
            if deficit <= 0:
                break
            give_back = min(reserved(req), deficit)
            if give_back <= 0:
                continue
            _release(db, req, give_back)
            deficit -= give_back
            audit.record(
                db,
                actor=actor,
                action="reservation.reduced_stock_loss",
                entity_type="requisition",
                entity_id=req.id,
                after={"released": give_back, "reserved_now": reserved(req)},
                reason="Usable stock fell below reserved quantity",
            )
            notify(
                db,
                [req.requested_by_id],
                kind="reservation_reduced",
                title=f"{req.number}: reservation reduced by {give_back.normalize():f}",
                body="Usable stock was reduced (damage/adjustment); the quantity is short again.",
                link=_link(req),
            )
            _refresh_shortage(db, req, actor)
        return
    for req in reqs:
        if free <= 0:
            break
        need = short(req)
        if need <= 0:
            continue
        take = min(need, free)
        _reservation(db, req).quantity_reserved += take
        free -= take
        audit.record(
            db,
            actor=actor,
            action="reservation.allocated",
            entity_type="requisition",
            entity_id=req.id,
            after={"reserved_added": take, "reserved_now": reserved(req)},
        )
        notify(
            db,
            [req.requested_by_id],
            kind="stock_reserved",
            title=f"{req.number}: {take.normalize():f} {req.material.uom} now reserved",
            link=_link(req),
        )
        _refresh_shortage(db, req, actor)


# ---------------------------------------------------------------- lifecycle
def create(
    db: Session,
    *,
    actor: User,
    warehouse_id: int,
    material_id: int,
    quantity: Decimal,
    required_by: date,
    priority: Priority = Priority.NORMAL,
    specification: str | None = None,
    remarks: str | None = None,
    fulfilment_preference: FulfilmentPreference = FulfilmentPreference.PARTIAL_ALLOWED,
) -> MaterialRequisition:
    qty = to_qty(quantity)
    if qty <= 0:
        raise DomainError("invalid_quantity", "Requested quantity must be positive")
    if required_by < date.today():
        raise DomainError("invalid_date", "Required-by date cannot be in the past")
    wh = db.get(Warehouse, warehouse_id)
    if wh is None or not wh.is_active:
        raise NotFound("warehouse_not_found", "Active warehouse not found")
    material = db.get(Material, material_id)
    if material is None or not material.is_active:
        raise NotFound("material_not_found", "Active material not found")

    availability.lock_materials(db, [material_id])
    needs_approval = bool(settings_svc.get(db, "requisition.approval_required"))
    req = MaterialRequisition(
        facility_id=wh.facility_id,
        warehouse_id=wh.id,
        material_id=material.id,
        specification=(specification or "").strip() or None,
        quantity_requested=qty,
        quantity_issued=ZERO,
        required_by=required_by,
        priority=Priority(priority).value,
        fulfilment_preference=FulfilmentPreference(fulfilment_preference).value,
        remarks=remarks,
        requested_by_id=actor.id,
        status=(
            RequisitionStatus.PENDING_APPROVAL.value
            if needs_approval
            else RequisitionStatus.APPROVED.value
        ),
    )
    if not needs_approval:
        req.approved_at = _now()
        req.approval_note = "Auto-approved: approval not required by current policy"
    db.add(req)
    db.flush()
    db.refresh(req)
    audit.record(
        db,
        actor=actor,
        action="requisition.create",
        entity_type="requisition",
        entity_id=req.id,
        after={"number": req.number, "material": material.code, **audit.snapshot(req, FIELDS)},
    )
    if needs_approval:
        notify(
            db,
            users_with_permission(db, P.REQUISITIONS_APPROVE.value),
            kind="approval_needed",
            title=f"{req.number} awaits approval",
            body=f"{material.code} × {qty.normalize():f} {material.uom}, needed by {required_by}",
            link=_link(req),
            exclude=actor.id,
        )
    else:
        _allocate(db, req, actor)
    db.commit()
    return req


def approve(db: Session, *, actor: User, req_id: int, note: str | None = None):
    req = _load_locked(db, req_id)
    if req.status != RequisitionStatus.PENDING_APPROVAL.value:
        raise Conflict("invalid_status", f"{req.number} is {req.status}, not pending approval")
    if req.requested_by_id == actor.id:
        raise Forbidden("self_approval", "You cannot approve your own requisition")
    req.status = RequisitionStatus.APPROVED.value
    req.approved_by_id = actor.id
    req.approved_at = _now()
    req.approval_note = note
    req.row_version += 1
    audit.record(
        db,
        actor=actor,
        action="requisition.approve",
        entity_type="requisition",
        entity_id=req.id,
        after=audit.snapshot(req, FIELDS),
        reason=note,
    )
    notify(
        db, [req.requested_by_id], kind="approved", title=f"{req.number} approved", link=_link(req)
    )
    _allocate(db, req, actor)
    db.commit()
    return req


def reject(db: Session, *, actor: User, req_id: int, reason: str | None):
    reason = _reason(reason)
    req = _load_locked(db, req_id)
    if req.status != RequisitionStatus.PENDING_APPROVAL.value:
        raise Conflict("invalid_status", f"{req.number} is {req.status}, not pending approval")
    if req.requested_by_id == actor.id:
        raise Forbidden("self_approval", "You cannot decide on your own requisition")
    req.status = RequisitionStatus.REJECTED.value
    req.closed_by_id, req.closed_at, req.close_reason = actor.id, _now(), reason
    req.row_version += 1
    audit.record(
        db,
        actor=actor,
        action="requisition.reject",
        entity_type="requisition",
        entity_id=req.id,
        after=audit.snapshot(req, FIELDS),
        reason=reason,
    )
    notify(
        db,
        [req.requested_by_id],
        kind="rejected",
        title=f"{req.number} rejected",
        body=reason,
        link=_link(req),
    )
    db.commit()
    return req


def modify(
    db: Session,
    *,
    actor: User,
    req_id: int,
    reason: str | None,
    quantity: Decimal | None = None,
    fulfilment_preference: FulfilmentPreference | None = None,
    required_by: date | None = None,
    priority: Priority | None = None,
):
    """Requester (or approver) amends an open requisition. After approval the quantity may only
    be reduced — more material needs a new requisition (and, by policy, a new approval)."""
    reason = _reason(reason)
    req = _load_locked(db, req_id)
    _require_owner_or_approver(actor, req)
    if req.status in TERMINAL:
        raise Conflict("invalid_status", f"{req.number} is {req.status}")
    before = audit.snapshot(req, FIELDS)
    if fulfilment_preference is not None:
        req.fulfilment_preference = FulfilmentPreference(fulfilment_preference).value
    if priority is not None:
        req.priority = Priority(priority).value
    if required_by is not None:
        if required_by < date.today():
            raise DomainError("invalid_date", "Required-by date cannot be in the past")
        req.required_by = required_by
    if quantity is not None:
        qty = to_qty(quantity)
        if qty <= 0:
            raise DomainError("invalid_quantity", "Quantity must be positive; cancel instead")
        if qty < req.quantity_issued:
            raise DomainError(
                "below_issued",
                f"{req.quantity_issued.normalize():f} has already been issued",
            )
        if req.status != RequisitionStatus.PENDING_APPROVAL.value and qty > req.quantity_requested:
            raise DomainError(
                "quantity_increase_not_allowed",
                "An approved requisition can only be reduced; raise a new requisition for more",
            )
        req.quantity_requested = qty
        excess = reserved(req) - remaining(req)
        if excess > 0:
            _release(db, req, excess)
        if req.quantity_requested == req.quantity_issued and req.quantity_issued > 0:
            req.status = RequisitionStatus.ISSUED.value
    req.row_version += 1
    audit.record(
        db,
        actor=actor,
        action="requisition.modify",
        entity_type="requisition",
        entity_id=req.id,
        before=before,
        after=audit.snapshot(req, FIELDS),
        reason=reason,
    )
    if req.status in OPEN_REQUISITION_STATUSES:
        _allocate(db, req, actor)
    else:
        _refresh_shortage(db, req, actor)
    # Released stock may cover someone else's shortage.
    sync_stock(db, req.material_id, req.warehouse_id, actor)
    db.commit()
    return req


def cancel(db: Session, *, actor: User, req_id: int, reason: str | None, close: bool = False):
    """cancel: nothing issued yet. close (close short): stop issuing the remainder."""
    reason = _reason(reason)
    req = _load_locked(db, req_id)
    _require_owner_or_approver(actor, req)
    if req.status in TERMINAL:
        raise Conflict("invalid_status", f"{req.number} is already {req.status}")
    if close:
        if req.quantity_issued == 0:
            raise DomainError(
                "nothing_issued", "Nothing issued yet — cancel the requisition instead"
            )
        req.status = RequisitionStatus.CLOSED.value
    else:
        if req.quantity_issued > 0:
            raise DomainError("already_issued", "Material was issued — close the remainder instead")
        req.status = RequisitionStatus.CANCELLED.value
    _release_all(db, req)
    req.closed_by_id, req.closed_at, req.close_reason = actor.id, _now(), reason
    req.row_version += 1
    audit.record(
        db,
        actor=actor,
        action="requisition.close" if close else "requisition.cancel",
        entity_type="requisition",
        entity_id=req.id,
        after=audit.snapshot(req, FIELDS),
        reason=reason,
    )
    _refresh_shortage(db, req, actor)
    sync_stock(db, req.material_id, req.warehouse_id, actor)
    db.commit()
    return req


def recheck(db: Session, *, actor: User, req_id: int) -> MaterialRequisition:
    req = _load_locked(db, req_id)
    if req.status in OPEN_REQUISITION_STATUSES:
        _allocate(db, req, actor)
    db.commit()
    return req


# ---------------------------------------------------------------- material issue
def issue(
    db: Session,
    *,
    actor: User,
    req_id: int,
    quantity: Decimal,
    batch_no: str = "",
    scanned_barcode: str | None = None,
    remarks: str | None = None,
    idempotency_key: str | None = None,
) -> InventoryTransaction:
    """Warehouse issues material against an approved requisition (FR-03). The issue can only
    consume the requisition's own reservation, so it can never take stock promised to another
    request. The barcode scan identifies the material; the quantity is what the employee counted."""
    if idempotency_key and (existing := find_by_idempotency_key(db, idempotency_key)):
        if (
            existing.performed_by_id != actor.id
            or existing.txn_type != TransactionType.MATERIAL_ISSUE
        ):
            raise Conflict(
                "idempotency_key_reused", "Idempotency-Key already used for another request"
            )
        return existing
    qty = to_qty(quantity)
    if qty <= 0:
        raise DomainError("invalid_quantity", "Issue quantity must be positive")
    req = _load_locked(db, req_id)
    if req.status not in OPEN_REQUISITION_STATUSES:
        raise Conflict("invalid_status", f"{req.number} is {req.status}; nothing can be issued")

    verification = "manual selection"
    if scanned_barcode:
        bc = db.execute(
            select(MaterialBarcode).where(
                MaterialBarcode.barcode == scanned_barcode.strip(), MaterialBarcode.is_active
            )
        ).scalar_one_or_none()
        if bc is None:
            raise NotFound("barcode_not_found", "Scanned barcode is not registered")
        if bc.material_id != req.material_id:
            raise DomainError(
                "scanned_material_mismatch",
                f"Scanned barcode belongs to another material, not {req.material.code}",
            )
        verification = f"barcode {bc.barcode}"

    open_reserved = reserved(req)
    if qty > open_reserved:
        raise Conflict(
            "exceeds_reserved",
            f"Only {open_reserved.normalize():f} {req.material.uom} is reserved for {req.number}",
            {"reserved": str(open_reserved), "requested_issue": str(qty)},
        )
    if (
        req.fulfilment_preference == FulfilmentPreference.WAIT_FOR_FULL.value
        and open_reserved < remaining(req)
    ):
        raise Conflict(
            "waiting_for_full_quantity",
            "The requester asked to wait until the full quantity is available",
        )

    res = _reservation(db, req)
    res.quantity_issued += qty  # consume reservation first: available stock stays unchanged
    req.quantity_issued += qty
    txn = post_transaction(
        db,
        txn_type=TransactionType.MATERIAL_ISSUE,
        actor=actor,
        lines=[LineSpec(req.material_id, req.warehouse_id, StockStatus.USABLE, -qty, batch_no)],
        reference_type="material_requisition",
        reference_id=req.number,
        reason=remarks,
        idempotency_key=idempotency_key,
    )
    req.status = (
        RequisitionStatus.ISSUED.value
        if req.quantity_issued == req.quantity_requested
        else RequisitionStatus.PARTIALLY_ISSUED.value
    )
    req.row_version += 1
    audit.record(
        db,
        actor=actor,
        action="requisition.issue",
        entity_type="requisition",
        entity_id=req.id,
        after={
            "txn_number": txn.txn_number,
            "quantity": qty,
            "batch_no": batch_no,
            "material_verified_by": verification,
            **audit.snapshot(req, FIELDS),
        },
        reason=remarks,
    )
    partial = req.status == RequisitionStatus.PARTIALLY_ISSUED.value
    notify(
        db,
        [req.requested_by_id],
        kind="partial_issue" if partial else "issued",
        title=(
            f"{req.number}: {qty.normalize():f} {req.material.uom} issued"
            + (f", {remaining(req).normalize():f} still pending" if partial else " (complete)")
        ),
        link=_link(req),
    )
    _refresh_shortage(db, req, actor)
    db.commit()
    db.refresh(txn)
    return txn


def on_issue_reversed(db: Session, original: InventoryTransaction, actor: User) -> None:
    """Called inside inventory.reverse BEFORE the ledger reversal is posted: returned material is
    re-reserved for the same requisition (or released if the requisition is closed)."""
    req = db.execute(
        select(MaterialRequisition).where(MaterialRequisition.number == original.reference_id)
    ).scalar_one_or_none()
    if req is None:
        return
    req = _load_locked(db, req.id)
    qty = -sum((ln.quantity for ln in original.lines), ZERO)
    res = _reservation(db, req)
    res.quantity_issued -= qty
    req.quantity_issued -= qty
    if req.status in (RequisitionStatus.CLOSED.value, RequisitionStatus.CANCELLED.value):
        res.quantity_released += qty
    else:
        req.status = (
            RequisitionStatus.APPROVED.value
            if req.quantity_issued == 0
            else RequisitionStatus.PARTIALLY_ISSUED.value
        )
    req.row_version += 1
    audit.record(
        db,
        actor=actor,
        action="requisition.issue_reversed",
        entity_type="requisition",
        entity_id=req.id,
        after={"reversed_txn": original.txn_number, "quantity": qty, **audit.snapshot(req, FIELDS)},
    )
    _refresh_shortage(db, req, actor)
