from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import selectinload

from app.api.deps import DB, CurrentUser, IdempotencyKey, require
from app.core.errors import Forbidden, NotFound
from app.core.rbac import P
from app.models import (
    FulfilmentPreference,
    Material,
    MaterialRequisition,
    ProcurementRequirementLine,
    RequisitionStatus,
    ShortageTicket,
    StockReservation,
    User,
    Warehouse,
)
from app.schemas import (
    AvailabilityRow,
    IssueIn,
    NoteIn,
    Page,
    ReasonIn,
    RequisitionIn,
    RequisitionModify,
    RequisitionOut,
    ShortageBrief,
    ShortageOut,
    TxnOut,
    WarehouseBrief,
)
from app.services import availability
from app.services import requisitions as svc

router = APIRouter(tags=["requisitions"])


def shortage_brief(t: ShortageTicket | None) -> ShortageBrief | None:
    if t is None:
        return None
    line = t.requirement_line if t.requirement_line and t.requirement_line.is_active else None
    return ShortageBrief(
        id=t.id,
        number=t.number,
        status=t.status,
        quantity_short=t.quantity_short,
        initial_shortage=t.initial_shortage,
        available_at_creation=t.available_at_creation,
        requirement_id=line.requirement_id if line else None,
        requirement_number=line.requirement.number if line else None,
    )


def to_out(r: MaterialRequisition) -> RequisitionOut:
    reserved = svc.reserved(r)
    remaining = svc.remaining(r)
    can_issue = r.status in ("APPROVED", "PARTIALLY_ISSUED") and reserved > 0
    if r.fulfilment_preference == FulfilmentPreference.WAIT_FOR_FULL.value:
        can_issue = can_issue and reserved >= remaining
    return RequisitionOut(
        id=r.id,
        number=r.number,
        status=r.status,
        material=r.material,
        facility=r.facility,
        warehouse=r.warehouse,
        specification=r.specification,
        quantity_requested=r.quantity_requested,
        quantity_reserved=reserved,
        quantity_issued=r.quantity_issued,
        quantity_remaining=remaining,
        quantity_short=svc.short(r),
        required_by=r.required_by,
        priority=r.priority,
        fulfilment_preference=r.fulfilment_preference,
        remarks=r.remarks,
        requested_by=r.requested_by,
        created_at=r.created_at,
        approved_at=r.approved_at,
        approval_note=r.approval_note,
        close_reason=r.close_reason,
        can_issue_now=can_issue,
        shortage=shortage_brief(r.shortage),
    )


def _visible(db, user: User, req_id: int) -> MaterialRequisition:
    r = db.get(MaterialRequisition, req_id)
    if r is None:
        raise NotFound("requisition_not_found", "Requisition not found")
    if not svc.can_view(user, r):
        raise Forbidden("not_visible", "You can only view your own requisitions")
    return r


Creator = Annotated[User, Depends(require(P.REQUISITIONS_CREATE))]
Approver = Annotated[User, Depends(require(P.REQUISITIONS_APPROVE))]
Issuer = Annotated[User, Depends(require(P.REQUISITIONS_ISSUE))]


@router.get("/requisitions", response_model=Page[RequisitionOut])
def list_requisitions(
    db: DB,
    user: CurrentUser,
    scope: str = Query("auto", pattern="^(auto|mine|all)$"),
    status: list[RequisitionStatus] = Query(default=[]),
    to_issue: bool = False,
    material_id: int | None = None,
    warehouse_id: int | None = None,
    q: str | None = None,
    limit: int = Query(50, le=500),
    offset: int = 0,
):
    perms = user.permission_codes
    if P.REQUISITIONS_READ_ALL.value not in perms and P.REQUISITIONS_CREATE.value not in perms:
        raise Forbidden("permission_denied", "Missing permission: requisitions.create")
    stmt = select(MaterialRequisition)
    if scope == "mine" or P.REQUISITIONS_READ_ALL.value not in perms:
        stmt = stmt.where(MaterialRequisition.requested_by_id == user.id)
    if status:
        stmt = stmt.where(MaterialRequisition.status.in_([s.value for s in status]))
    if to_issue:
        stmt = stmt.where(MaterialRequisition.status.in_(["APPROVED", "PARTIALLY_ISSUED"]))
    if material_id:
        stmt = stmt.where(MaterialRequisition.material_id == material_id)
    if warehouse_id:
        stmt = stmt.where(MaterialRequisition.warehouse_id == warehouse_id)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.join(Material, Material.id == MaterialRequisition.material_id).where(
            or_(
                MaterialRequisition.number.ilike(like),
                Material.code.ilike(like),
                Material.name.ilike(like),
            )
        )
    if to_issue:
        # Same rule as to_out().can_issue_now, in SQL so the page is filtered before loading.
        res = StockReservation
        open_qty = func.coalesce(
            res.quantity_reserved - res.quantity_issued - res.quantity_released, 0
        )
        remaining = MaterialRequisition.quantity_requested - MaterialRequisition.quantity_issued
        stmt = (
            stmt.outerjoin(res, res.requisition_id == MaterialRequisition.id)
            .where(open_qty > 0)
            .where(
                or_(
                    MaterialRequisition.fulfilment_preference
                    != FulfilmentPreference.WAIT_FOR_FULL.value,
                    open_qty >= remaining,
                )
            )
        )
    stmt = stmt.order_by(MaterialRequisition.id.desc())
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.scalars(
        stmt.options(
            selectinload(MaterialRequisition.shortage)
            .selectinload(ShortageTicket.requirement_line)
            .selectinload(ProcurementRequirementLine.requirement)
        )
        .limit(limit)
        .offset(offset)
    ).all()
    return Page(items=[to_out(r) for r in rows], total=total, limit=limit, offset=offset)


@router.post("/requisitions", response_model=RequisitionOut, status_code=201)
def create_requisition(body: RequisitionIn, db: DB, user: Creator):
    r = svc.create(db, actor=user, **body.model_dump())
    return to_out(r)


@router.get("/requisitions/{req_id}", response_model=RequisitionOut)
def get_requisition(req_id: int, db: DB, user: CurrentUser):
    return to_out(_visible(db, user, req_id))


@router.post("/requisitions/{req_id}/approve", response_model=RequisitionOut)
def approve(req_id: int, body: NoteIn, db: DB, user: Approver):
    return to_out(svc.approve(db, actor=user, req_id=req_id, note=body.note))


@router.post("/requisitions/{req_id}/reject", response_model=RequisitionOut)
def reject(req_id: int, body: ReasonIn, db: DB, user: Approver):
    return to_out(svc.reject(db, actor=user, req_id=req_id, reason=body.reason))


@router.patch("/requisitions/{req_id}", response_model=RequisitionOut)
def modify(req_id: int, body: RequisitionModify, db: DB, user: CurrentUser):
    _visible(db, user, req_id)
    return to_out(svc.modify(db, actor=user, req_id=req_id, **body.model_dump()))


@router.post("/requisitions/{req_id}/cancel", response_model=RequisitionOut)
def cancel(req_id: int, body: ReasonIn, db: DB, user: CurrentUser):
    _visible(db, user, req_id)
    return to_out(svc.cancel(db, actor=user, req_id=req_id, reason=body.reason))


@router.post("/requisitions/{req_id}/close", response_model=RequisitionOut)
def close_short(req_id: int, body: ReasonIn, db: DB, user: CurrentUser):
    _visible(db, user, req_id)
    return to_out(svc.cancel(db, actor=user, req_id=req_id, reason=body.reason, close=True))


@router.post("/requisitions/{req_id}/recheck", response_model=RequisitionOut)
def recheck(req_id: int, db: DB, user: CurrentUser):
    _visible(db, user, req_id)
    return to_out(svc.recheck(db, actor=user, req_id=req_id))


@router.post("/requisitions/{req_id}/issue", response_model=TxnOut, status_code=201)
def issue(req_id: int, body: IssueIn, db: DB, user: Issuer, idem: IdempotencyKey = None):
    return svc.issue(db, actor=user, req_id=req_id, idempotency_key=idem, **body.model_dump())


@router.get("/requisitions/{req_id}/issues", response_model=list[TxnOut])
def issues(req_id: int, db: DB, user: CurrentUser):
    from app.models import InventoryTransaction

    r = _visible(db, user, req_id)
    return db.scalars(
        select(InventoryTransaction)
        .where(
            InventoryTransaction.reference_type == "material_requisition",
            InventoryTransaction.reference_id == r.number,
        )
        .order_by(InventoryTransaction.id)
    ).all()


@router.get("/materials/{material_id}/availability", response_model=list[AvailabilityRow])
def material_availability(
    material_id: int, db: DB, _: Annotated[User, Depends(require(P.INVENTORY_READ))]
):
    rows = availability.availability_by_warehouse(db, material_id)
    whs = {w.id: w for w in db.scalars(select(Warehouse))}
    return [
        AvailabilityRow(
            warehouse=WarehouseBrief.model_validate(whs[r["warehouse_id"]]),
            on_hand=r["on_hand"],
            reserved=r["reserved"],
            available=r["available"],
        )
        for r in rows
    ]


def shortage_out(t: ShortageTicket) -> ShortageOut:
    line = t.requirement_line if t.requirement_line and t.requirement_line.is_active else None
    return ShortageOut(
        id=t.id,
        number=t.number,
        status=t.status,
        material=t.material,
        requisition_id=t.requisition_id,
        requisition_number=t.requisition.number,
        facility_code=t.requisition.facility.code,
        quantity_requested=t.quantity_requested,
        available_at_creation=t.available_at_creation,
        initial_shortage=t.initial_shortage,
        quantity_short=t.quantity_short,
        requirement_id=line.requirement_id if line else None,
        requirement_number=line.requirement.number if line else None,
        created_at=t.created_at,
    )


@router.get("/shortages", response_model=Page[ShortageOut])
def list_shortages(
    db: DB,
    _: Annotated[User, Depends(require(P.PROCUREMENT_READ))],
    status: str | None = "OPEN",
    unlinked: bool = False,
    material_id: int | None = None,
    limit: int = Query(100, le=500),
    offset: int = 0,
):
    stmt = select(ShortageTicket)
    if status:
        stmt = stmt.where(ShortageTicket.status == status)
    if material_id:
        stmt = stmt.where(ShortageTicket.material_id == material_id)
    if unlinked:
        # "Linked" means an active requirement line (at most one per ticket, by a unique index).
        stmt = stmt.where(
            ~ShortageTicket.requirement_line.has(ProcurementRequirementLine.removed_at.is_(None))
        )
    # Count and page in SQL: the dashboard asks for limit=1 and must not load every ticket.
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.scalars(
        stmt.options(
            selectinload(ShortageTicket.requisition),
            selectinload(ShortageTicket.requirement_line).selectinload(
                ProcurementRequirementLine.requirement
            ),
        )
        .order_by(ShortageTicket.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return Page(items=[shortage_out(t) for t in rows], total=total, limit=limit, offset=offset)
