"""Consolidated procurement requirements (FR-05).

* One unconfirmed requirement per material at a time (partial unique index) → no duplicate
  procurement for the same demand.
* A new requirement opens a demand-collection window (configurable, default 180 min). Shortages
  for the same material arriving inside the window join it automatically.
* After the window: new demand is NOT silently added. Procurement is notified and may reopen the
  requirement (until purchase confirmation); every change is snapshotted as a version.
* After purchase confirmation (status ORDERED, Phase 3) new demand starts a separate requirement
  linked to the confirmed one.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import Conflict, DomainError, NotFound
from app.core.rbac import P
from app.models import (
    UNCONFIRMED_REQUIREMENT_STATUSES,
    ProcurementRequirement,
    ProcurementRequirementLine,
    ProcurementRequirementVersion,
    RequirementKind,
    RequirementStatus,
    ShortageStatus,
    ShortageTicket,
    User,
)
from app.services import audit, availability
from app.services import settings as settings_svc
from app.services.ledger import to_qty
from app.services.notify import notify, users_with_permission


def _now() -> datetime:
    return datetime.now(UTC)


def _link(r: ProcurementRequirement) -> str:
    return f"/procurement/requirements/{r.id}"


def active_requirement(db: Session, material_id: int, *, lock: bool = False):
    stmt = select(ProcurementRequirement).where(
        ProcurementRequirement.material_id == material_id,
        ProcurementRequirement.status.in_(UNCONFIRMED_REQUIREMENT_STATUSES),
        ProcurementRequirement.kind == RequirementKind.DEMAND.value,
    )
    if lock:
        stmt = stmt.with_for_update(of=ProcurementRequirement).execution_options(
            populate_existing=True
        )
    return db.execute(stmt).scalar_one_or_none()


def snapshot(db: Session, req: ProcurementRequirement, event: str, actor: User | None, reason=None):
    """Record an immutable version of the requirement as it stands now."""
    db.flush()
    db.refresh(req)
    data = {
        "status": req.status,
        "window_closes_at": req.window_closes_at,
        "shortage_quantity": req.shortage_quantity,
        "adjusted_quantity": req.adjusted_quantity,
        "procurement_quantity": req.procurement_quantity,
        "lines": [
            {
                "shortage": ln.shortage.number,
                "requisition_id": ln.requisition_id,
                "quantity_short": ln.shortage.quantity_short,
                "shortage_status": ln.shortage.status,
            }
            for ln in req.lines
            if ln.is_active
        ],
    }
    req.version += 1
    db.add(
        ProcurementRequirementVersion(
            requirement_id=req.id,
            version=req.version,
            event=event,
            snapshot=audit._jsonable(data),
            reason=reason,
            created_by_id=actor.id if actor else None,
        )
    )
    audit.record(
        db,
        actor=actor,
        action=f"requirement.{event.lower()}",
        entity_type="procurement_requirement",
        entity_id=req.id,
        after={"number": req.number, "version": req.version, **data},
        reason=reason,
    )


def _add_line(db: Session, req: ProcurementRequirement, ticket: ShortageTicket) -> None:
    line = ProcurementRequirementLine(
        requirement_id=req.id,
        shortage_ticket_id=ticket.id,
        requisition_id=ticket.requisition_id,
        added_in_version=req.version + 1,
    )
    db.add(line)
    ticket.requirement_line = line
    db.flush()


def _unlinked_open_tickets(db: Session, material_id: int) -> list[ShortageTicket]:
    tickets = db.scalars(
        select(ShortageTicket)
        .where(
            ShortageTicket.material_id == material_id,
            ShortageTicket.status == ShortageStatus.OPEN.value,
        )
        .order_by(ShortageTicket.id)
    ).all()
    return [t for t in tickets if t.requirement_line is None or not t.requirement_line.is_active]


def _finalise(db: Session, req: ProcurementRequirement, actor: User | None, reason: str) -> None:
    from app.services import rfqs  # local import: rfqs depends on this module

    db.flush()
    db.refresh(req)
    req.finalised_at = _now()
    req.finalised_by_id = actor.id if actor else None
    if req.shortage_quantity == 0 and req.adjusted_quantity is None:
        req.status = RequirementStatus.CANCELLED.value
        req.cancel_reason = "All linked shortages were covered from stock before finalisation"
        for ln in req.lines:
            if ln.is_active:
                ln.removed_at = _now()
        snapshot(db, req, "AUTO_CANCELLED", actor, req.cancel_reason)
        return
    req.status = (
        RequirementStatus.RFQ_IN_PROGRESS.value
        if rfqs.open_rfqs(db, req.id)
        else RequirementStatus.FINALISED.value
    )
    snapshot(db, req, "FINALISED", actor, reason)
    notify(
        db,
        users_with_permission(db, P.PROCUREMENT_MANAGE.value),
        kind="requirement_finalised",
        title=f"{req.number} finalised: {req.material.code} × "
        f"{req.procurement_quantity.normalize():f} {req.material.uom}",
        body="Ready for RFQ."
        if req.status == RequirementStatus.FINALISED.value
        else "RFQs already exist — check whether a revised RFQ is needed.",
        link=_link(req),
    )


def _close_window_if_due(db: Session, req: ProcurementRequirement, now: datetime | None = None):
    if req.status == RequirementStatus.COLLECTING.value and req.window_closes_at <= (now or _now()):
        _finalise(db, req, None, "Demand collection window closed")


def consolidate(db: Session, ticket: ShortageTicket, actor: User | None) -> None:
    """Route an OPEN shortage into procurement (does not commit; caller holds the material lock)."""
    if ticket.status != ShortageStatus.OPEN.value:
        return
    if ticket.requirement_line is not None and ticket.requirement_line.is_active:
        return
    req = active_requirement(db, ticket.material_id, lock=True)
    if req is not None:
        _close_window_if_due(db, req)
    if req is not None and req.status == RequirementStatus.COLLECTING.value:
        _add_line(db, req, ticket)
        snapshot(db, req, "DEMAND_ADDED", actor, f"Shortage {ticket.number} joined")
        return
    if req is not None:
        # Window closed but purchase not confirmed: do not change the requirement silently.
        notify(
            db,
            users_with_permission(db, P.PROCUREMENT_MANAGE.value),
            kind="demand_after_window",
            title=f"New demand for {ticket.material.code} after {req.number} was finalised",
            body=f"Shortage {ticket.number} ({ticket.quantity_short.normalize():f}) is waiting. "
            f"Reopen {req.number} to include it.",
            link=_link(req),
        )
        return

    parent = db.execute(
        select(ProcurementRequirement.id)
        .where(
            ProcurementRequirement.material_id == ticket.material_id,
            ProcurementRequirement.status == RequirementStatus.ORDERED.value,
        )
        .order_by(ProcurementRequirement.id.desc())
        .limit(1)
    ).scalar_one_or_none()
    minutes = int(settings_svc.get(db, "demand.collection_window_minutes"))
    now = _now()
    req = ProcurementRequirement(
        material_id=ticket.material_id,
        status=RequirementStatus.COLLECTING.value,
        window_opened_at=now,
        window_closes_at=now + timedelta(minutes=minutes),
        parent_requirement_id=parent,
        created_by_id=actor.id if actor else None,
        version=0,
    )
    db.add(req)
    db.flush()
    _add_line(db, req, ticket)
    snapshot(db, req, "CREATED", actor, f"Shortage {ticket.number}")
    notify(
        db,
        users_with_permission(db, P.PROCUREMENT_MANAGE.value),
        kind="requirement_created",
        title=f"{req.number}: collecting demand for {ticket.material.code}",
        body=f"Collection window closes at {req.window_closes_at:%d %b %H:%M} UTC.",
        link=_link(req),
    )


# ---------------------------------------------------------------- user actions
def _no_pending_proposal(db: Session, req: ProcurementRequirement) -> None:
    from app.services import purchasing  # local import: purchasing depends on this module

    purchasing.assert_no_pending_proposal(db, req)


def _load_locked(db: Session, requirement_id: int) -> ProcurementRequirement:
    req = db.get(ProcurementRequirement, requirement_id)
    if req is None:
        raise NotFound("requirement_not_found", "Procurement requirement not found")
    availability.lock_materials(db, [req.material_id])
    return db.execute(
        select(ProcurementRequirement)
        .where(ProcurementRequirement.id == requirement_id)
        .with_for_update(of=ProcurementRequirement)
        .execution_options(populate_existing=True)
    ).scalar_one()


def finalise(db: Session, *, actor: User, requirement_id: int, reason: str | None = None):
    req = _load_locked(db, requirement_id)
    if req.status != RequirementStatus.COLLECTING.value:
        raise Conflict("invalid_status", f"{req.number} is {req.status}, not collecting")
    _finalise(db, req, actor, reason or "Finalised manually before the window closed")
    db.commit()
    return req


def reopen(db: Session, *, actor: User, requirement_id: int, reason: str | None):
    """Reopen after the window (before purchase confirmation): pull in waiting demand, recompute,
    and start a new collection window. RFQs already sent are kept; the UI flags when a revised
    RFQ is needed because the quantity changed."""
    if not reason or not reason.strip():
        raise DomainError("reason_required", "A reason is required to reopen a requirement")
    req = _load_locked(db, requirement_id)
    _no_pending_proposal(db, req)
    if req.kind == RequirementKind.SHORTFALL.value:
        raise Conflict(
            "shortfall_not_reopenable",
            f"{req.number} re-procures a supplier shortfall; adjust its quantity instead",
        )
    if req.status not in (
        RequirementStatus.FINALISED.value,
        RequirementStatus.RFQ_IN_PROGRESS.value,
    ):
        raise Conflict(
            "invalid_status",
            f"{req.number} is {req.status}; only finalised requirements before purchase "
            "confirmation can be reopened",
        )
    added = []
    for t in _unlinked_open_tickets(db, req.material_id):
        _add_line(db, req, t)
        added.append(t.number)
    minutes = int(settings_svc.get(db, "demand.collection_window_minutes"))
    req.status = RequirementStatus.COLLECTING.value
    req.window_closes_at = _now() + timedelta(minutes=minutes)
    req.finalised_at = None
    req.finalised_by_id = None
    snapshot(
        db,
        req,
        "REOPENED",
        actor,
        reason.strip() + (f" (added {', '.join(added)})" if added else ""),
    )
    db.commit()
    return req


def adjust_quantity(
    db: Session, *, actor: User, requirement_id: int, quantity: Decimal | None, reason: str | None
):
    """FR-04: an authorised employee may adjust the recommended procurement quantity (e.g. MOQ,
    pack size). None restores the calculated shortage."""
    if not reason or not reason.strip():
        raise DomainError("reason_required", "A reason is required to adjust the quantity")
    req = _load_locked(db, requirement_id)
    _no_pending_proposal(db, req)
    if req.status not in UNCONFIRMED_REQUIREMENT_STATUSES:
        raise Conflict("invalid_status", f"{req.number} is {req.status}")
    if quantity is not None:
        quantity = to_qty(quantity)
        if quantity < 0:
            raise DomainError("invalid_quantity", "Quantity cannot be negative")
    req.adjusted_quantity = quantity
    req.adjustment_reason = reason.strip() if quantity is not None else None
    snapshot(db, req, "ADJUSTED", actor, reason.strip())
    db.commit()
    return req


def cancel(db: Session, *, actor: User, requirement_id: int, reason: str | None):
    from app.services import rfqs

    if not reason or not reason.strip():
        raise DomainError("reason_required", "A reason is required to cancel a requirement")
    req = _load_locked(db, requirement_id)
    _no_pending_proposal(db, req)
    if req.status not in UNCONFIRMED_REQUIREMENT_STATUSES:
        raise Conflict("invalid_status", f"{req.number} is {req.status}")
    req.status = RequirementStatus.CANCELLED.value
    req.cancel_reason = reason.strip()
    for ln in req.lines:
        if ln.is_active:
            ln.removed_at = _now()
    rfqs.cancel_open_for_requirement(db, req.id, actor, reason.strip())
    snapshot(db, req, "CANCELLED", actor, reason.strip())
    db.commit()
    return req


def close_expired_windows(db: Session, now: datetime | None = None) -> list[str]:
    """Periodic task (Celery beat) — also applied lazily whenever new demand arrives."""
    now = now or _now()
    ids = db.scalars(
        select(ProcurementRequirement.id).where(
            ProcurementRequirement.status == RequirementStatus.COLLECTING.value,
            ProcurementRequirement.window_closes_at <= now,
        )
    ).all()
    done = []
    for rid in ids:
        req = _load_locked(db, rid)
        if req.status == RequirementStatus.COLLECTING.value and req.window_closes_at <= now:
            _finalise(db, req, None, "Demand collection window closed")
            done.append(req.number)
        db.commit()
    return done


def waiting_demand(db: Session, material_id: int) -> list[ShortageTicket]:
    return _unlinked_open_tickets(db, material_id)


def create_shortfall(
    db: Session, *, material_id: int, quantity: Decimal, parent_id: int, reason: str, actor: User
) -> ProcurementRequirement:
    """FR-13: a linked requirement for quantity a supplier could not replace/deliver. It carries
    no shortage lines (the original demand stays linked to the parent), starts FINALISED and is
    kept out of demand consolidation, so it can't double-count."""
    now = _now()
    req = ProcurementRequirement(
        material_id=material_id,
        status=RequirementStatus.FINALISED.value,
        kind=RequirementKind.SHORTFALL.value,
        window_opened_at=now,
        window_closes_at=now,
        finalised_at=now,
        finalised_by_id=actor.id,
        adjusted_quantity=to_qty(quantity),
        adjustment_reason=reason,
        parent_requirement_id=parent_id,
        created_by_id=actor.id,
        version=0,
    )
    db.add(req)
    db.flush()
    snapshot(db, req, "CREATED", actor, reason)
    notify(
        db,
        users_with_permission(db, P.PROCUREMENT_MANAGE.value),
        kind="shortfall_requirement",
        title=f"{req.number}: re-procure {quantity.normalize():f} {req.material.uom} of "
        f"{req.material.code}",
        body=reason,
        link=_link(req),
    )
    return req
