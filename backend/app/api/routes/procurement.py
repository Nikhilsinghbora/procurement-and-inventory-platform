from collections import defaultdict
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from app.api.deps import DB, require
from app.api.routes.requisitions import shortage_brief
from app.core.errors import NotFound
from app.core.rbac import P
from app.models import (
    MaterialRequisition,
    ProcurementRequirement,
    ProcurementRequirementLine,
    ProcurementRequirementVersion,
    Rfq,
    RfqStatus,
    ShortageStatus,
    ShortageTicket,
    User,
)
from app.schemas import (
    AdjustQtyIn,
    NoteIn,
    Page,
    ReasonIn,
    RequirementDetailOut,
    RequirementLineOut,
    RequirementOut,
    RequirementVersionOut,
)
from app.services import procurement as svc

router = APIRouter(tags=["procurement"])
Reader = Annotated[User, Depends(require(P.PROCUREMENT_READ))]
Manager = Annotated[User, Depends(require(P.PROCUREMENT_MANAGE))]


def _latest_rfq(db, req_id: int) -> Rfq | None:
    return db.scalars(
        select(Rfq)
        .where(
            Rfq.requirement_id == req_id,
            Rfq.status.in_([RfqStatus.DRAFT.value, RfqStatus.SENT.value, RfqStatus.CLOSED.value]),
        )
        .order_by(Rfq.id.desc())
        .limit(1)
    ).first()


_UNSET = object()


def to_out(db, r: ProcurementRequirement, detail: bool = False, rfq=_UNSET, waiting=_UNSET):
    """rfq / waiting may be supplied pre-batched by list endpoints (see _list_context)."""
    if rfq is _UNSET:
        rfq = _latest_rfq(db, r.id)
    if r.status == "CANCELLED":
        waiting = []
    elif waiting is _UNSET:
        waiting = svc.waiting_demand(db, r.material_id)
    data = dict(
        id=r.id,
        number=r.number,
        status=r.status,
        material=r.material,
        window_opened_at=r.window_opened_at,
        window_closes_at=r.window_closes_at,
        finalised_at=r.finalised_at,
        shortage_quantity=r.shortage_quantity,
        adjusted_quantity=r.adjusted_quantity,
        adjustment_reason=r.adjustment_reason,
        procurement_quantity=r.procurement_quantity,
        version=r.version,
        parent_requirement_id=r.parent_requirement_id,
        cancel_reason=r.cancel_reason,
        created_at=r.created_at,
        line_count=sum(1 for ln in r.lines if ln.is_active),
        waiting_demand=sum((t.quantity_short for t in waiting), 0),
        latest_rfq_id=rfq.id if rfq else None,
        latest_rfq_number=rfq.number if rfq else None,
        latest_rfq_quantity=rfq.quantity if rfq else None,
        rfq_revision_needed=bool(
            rfq
            and rfq.status == RfqStatus.SENT.value
            and r.status in ("FINALISED", "RFQ_IN_PROGRESS")
            and rfq.quantity != r.procurement_quantity
        ),
    )
    if not detail:
        return RequirementOut(**data)
    lines = []
    for ln in r.lines:
        mr = db.get(MaterialRequisition, ln.requisition_id)
        lines.append(
            RequirementLineOut(
                id=ln.id,
                requisition_id=mr.id,
                requisition_number=mr.number,
                facility_code=mr.facility.code,
                requested_by=mr.requested_by.full_name,
                required_by=mr.required_by,
                priority=mr.priority,
                shortage_number=ln.shortage.number,
                shortage_status=ln.shortage.status,
                quantity_short=ln.shortage.quantity_short if ln.is_active else 0,
                added_in_version=ln.added_in_version,
                added_at=ln.added_at,
                active=ln.is_active,
            )
        )
    return RequirementDetailOut(
        **data, lines=lines, waiting_shortages=[shortage_brief(t) for t in waiting]
    )


@router.get("/requirements", response_model=Page[RequirementOut])
def list_requirements(
    db: DB,
    _: Reader,
    status: list[str] = Query(default=[]),
    material_id: int | None = None,
    limit: int = Query(50, le=500),
    offset: int = 0,
):
    stmt = select(ProcurementRequirement)
    if status:
        stmt = stmt.where(ProcurementRequirement.status.in_(status))
    if material_id:
        stmt = stmt.where(ProcurementRequirement.material_id == material_id)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.scalars(
        stmt.options(
            selectinload(ProcurementRequirement.lines).selectinload(
                ProcurementRequirementLine.shortage
            )
        )
        .order_by(ProcurementRequirement.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    rfqs, waiting = _list_context(db, rows)
    return Page(
        items=[to_out(db, r, rfq=rfqs.get(r.id), waiting=waiting[r.material_id]) for r in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


def _list_context(db, rows) -> tuple[dict[int, Rfq], dict[int, list]]:
    """Latest RFQ per requirement and waiting (unlinked open) demand per material, for a whole
    page in two queries — same rules as _latest_rfq() and svc.waiting_demand()."""
    latest: dict[int, Rfq] = {}
    waiting: dict[int, list] = defaultdict(list)
    if not rows:
        return latest, waiting
    for rfq in db.scalars(
        select(Rfq)
        .where(
            Rfq.requirement_id.in_([r.id for r in rows]),
            Rfq.status.in_([RfqStatus.DRAFT.value, RfqStatus.SENT.value, RfqStatus.CLOSED.value]),
        )
        .order_by(Rfq.id.desc())
    ):
        latest.setdefault(rfq.requirement_id, rfq)
    for t in db.scalars(
        select(ShortageTicket)
        .where(
            ShortageTicket.material_id.in_({r.material_id for r in rows}),
            ShortageTicket.status == ShortageStatus.OPEN.value,
        )
        .order_by(ShortageTicket.id)
    ):
        if t.requirement_line is None or not t.requirement_line.is_active:
            waiting[t.material_id].append(t)
    return latest, waiting


def _get(db, rid: int) -> ProcurementRequirement:
    r = db.get(ProcurementRequirement, rid)
    if r is None:
        raise NotFound("requirement_not_found", "Procurement requirement not found")
    return r


@router.get("/requirements/{rid}", response_model=RequirementDetailOut)
def get_requirement(rid: int, db: DB, _: Reader):
    return to_out(db, _get(db, rid), detail=True)


@router.get("/requirements/{rid}/versions", response_model=list[RequirementVersionOut])
def versions(rid: int, db: DB, _: Reader):
    _get(db, rid)
    return db.scalars(
        select(ProcurementRequirementVersion)
        .where(ProcurementRequirementVersion.requirement_id == rid)
        .order_by(ProcurementRequirementVersion.version.desc())
    ).all()


@router.post("/requirements/{rid}/finalise", response_model=RequirementDetailOut)
def finalise(rid: int, body: NoteIn, db: DB, user: Manager):
    return to_out(db, svc.finalise(db, actor=user, requirement_id=rid, reason=body.note), True)


@router.post("/requirements/{rid}/reopen", response_model=RequirementDetailOut)
def reopen(rid: int, body: ReasonIn, db: DB, user: Manager):
    return to_out(db, svc.reopen(db, actor=user, requirement_id=rid, reason=body.reason), True)


@router.post("/requirements/{rid}/adjust", response_model=RequirementDetailOut)
def adjust(rid: int, body: AdjustQtyIn, db: DB, user: Manager):
    r = svc.adjust_quantity(
        db, actor=user, requirement_id=rid, quantity=body.quantity, reason=body.reason
    )
    return to_out(db, r, True)


@router.post("/requirements/{rid}/cancel", response_model=RequirementDetailOut)
def cancel(rid: int, body: ReasonIn, db: DB, user: Manager):
    return to_out(db, svc.cancel(db, actor=user, requirement_id=rid, reason=body.reason), True)


@router.post("/requirements/close-expired-windows")
def close_expired(db: DB, _: Manager):
    """Same job Celery beat runs every minute; exposed for operations/testing."""
    return {"finalised": svc.close_expired_windows(db)}
