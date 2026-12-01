from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import selectinload

from app.api.deps import DB, require
from app.core.rbac import P
from app.models import (
    Rfq,
    RfqRecipient,
    Supplier,
    SupplierCommunication,
    SupplierMaterial,
    User,
)
from app.schemas import (
    CommunicationOut,
    Page,
    ReasonIn,
    SupplierContactIn,
    SupplierContactOut,
    SupplierContactUpdate,
    SupplierIn,
    SupplierMaterialIn,
    SupplierMaterialOut,
    SupplierOut,
    SupplierSuggestion,
    SupplierUpdate,
    VerifyContactIn,
)
from app.services import suppliers as svc

router = APIRouter(tags=["suppliers"])
Reader = Annotated[User, Depends(require(P.SUPPLIERS_READ))]
Writer = Annotated[User, Depends(require(P.SUPPLIERS_WRITE))]
Verifier = Annotated[User, Depends(require(P.SUPPLIERS_VERIFY))]


@router.get("/suppliers", response_model=Page[SupplierOut])
def list_suppliers(
    db: DB,
    _: Reader,
    q: str | None = None,
    status: str | None = None,
    material_id: int | None = None,
    limit: int = Query(50, le=500),
    offset: int = 0,
):
    stmt = select(Supplier)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Supplier.code.ilike(like),
                Supplier.legal_name.ilike(like),
                Supplier.trade_name.ilike(like),
                Supplier.gstin.ilike(like),
            )
        )
    if status:
        stmt = stmt.where(Supplier.status == status)
    if material_id:
        stmt = stmt.where(
            Supplier.id.in_(
                select(SupplierMaterial.supplier_id).where(
                    SupplierMaterial.material_id == material_id
                )
            )
        )
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    items = db.scalars(
        stmt.options(selectinload(Supplier.contacts), selectinload(Supplier.materials))
        .order_by(Supplier.legal_name)
        .limit(limit)
        .offset(offset)
    ).all()
    return Page(items=items, total=total, limit=limit, offset=offset)


@router.post("/suppliers", response_model=SupplierOut, status_code=201)
def create_supplier(body: SupplierIn, db: DB, user: Writer):
    return svc.create(db, actor=user, **body.model_dump())


@router.get("/suppliers/suggestions", response_model=list[SupplierSuggestion])
def suggestions(material_id: int, db: DB, _: Reader):
    return svc.suggest_for_material(db, material_id)


@router.get("/suppliers/{sid}", response_model=SupplierOut)
def get_supplier(sid: int, db: DB, _: Reader):
    return svc.get(db, sid)


@router.patch("/suppliers/{sid}", response_model=SupplierOut)
def update_supplier(sid: int, body: SupplierUpdate, db: DB, user: Writer):
    data = body.model_dump(exclude={"version", "reason"})
    return svc.update(
        db, actor=user, supplier_id=sid, version=body.version, reason=body.reason, **data
    )


@router.post("/suppliers/{sid}/contacts", response_model=SupplierContactOut, status_code=201)
def add_contact(sid: int, body: SupplierContactIn, db: DB, user: Writer):
    return svc.add_contact(db, actor=user, supplier_id=sid, **body.model_dump())


@router.patch("/suppliers/{sid}/contacts/{cid}", response_model=SupplierContactOut)
def update_contact(sid: int, cid: int, body: SupplierContactUpdate, db: DB, user: Writer):
    data = body.model_dump(exclude={"reason"})
    return svc.update_contact(
        db, actor=user, supplier_id=sid, contact_id=cid, reason=body.reason, **data
    )


@router.post("/suppliers/{sid}/contacts/{cid}/verify", response_model=SupplierContactOut)
def verify_contact(sid: int, cid: int, body: VerifyContactIn, db: DB, user: Verifier):
    return svc.verify_contact(
        db, actor=user, supplier_id=sid, contact_id=cid, method=body.method, approve=body.approve
    )


@router.post("/suppliers/{sid}/materials", response_model=SupplierMaterialOut, status_code=201)
def add_material(sid: int, body: SupplierMaterialIn, db: DB, user: Writer):
    return svc.add_material(db, actor=user, supplier_id=sid, **body.model_dump())


@router.post("/suppliers/{sid}/materials/{mid}/remove", status_code=204)
def remove_material(sid: int, mid: int, body: ReasonIn, db: DB, user: Writer):
    svc.remove_material(db, actor=user, supplier_id=sid, mapping_id=mid, reason=body.reason)


@router.get("/suppliers/{sid}/communications", response_model=list[CommunicationOut])
def supplier_comms(sid: int, db: DB, _: Reader, limit: int = Query(100, le=500)):
    return db.scalars(
        select(SupplierCommunication)
        .where(SupplierCommunication.supplier_id == sid)
        .order_by(SupplierCommunication.occurred_at.desc())
        .limit(limit)
    ).all()


@router.get("/suppliers/{sid}/rfq-history")
def rfq_history(sid: int, db: DB, _: Reader):
    rows = db.execute(
        select(Rfq.id, Rfq.number, Rfq.status, Rfq.quantity, Rfq.sent_at, RfqRecipient)
        .join(RfqRecipient, RfqRecipient.rfq_id == Rfq.id)
        .where(RfqRecipient.supplier_id == sid)
        .order_by(Rfq.id.desc())
    ).all()
    return [
        {
            "rfq_id": r[0],
            "number": r[1],
            "status": r[2],
            "quantity": str(r[3]),
            "sent_at": r[4],
            "material_code": r[5].rfq.material.code,
            "channel": r[5].channel,
            "response_status": r[5].response_status,
            "responded_at": r[5].responded_at,
        }
        for r in rows
    ]
