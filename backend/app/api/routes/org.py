from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import select

from app.api.deps import DB, require
from app.core.rbac import P
from app.models import Facility, User, Warehouse
from app.schemas import (
    FacilityIn,
    FacilityOut,
    FacilityUpdate,
    WarehouseIn,
    WarehouseOut,
    WarehouseUpdate,
)
from app.services import org as org_svc

router = APIRouter(tags=["facilities & warehouses"])


@router.get("/facilities", response_model=list[FacilityOut])
def list_facilities(db: DB, _: Annotated[User, Depends(require(P.ORG_READ))]):
    return db.scalars(select(Facility).order_by(Facility.code)).all()


@router.post("/facilities", response_model=FacilityOut, status_code=201)
def create_facility(
    db: DB, actor: Annotated[User, Depends(require(P.ORG_MANAGE))], body: FacilityIn
):
    return org_svc.create_facility(db, actor=actor, **body.model_dump())


@router.patch("/facilities/{facility_id}", response_model=FacilityOut)
def update_facility(
    db: DB,
    actor: Annotated[User, Depends(require(P.ORG_MANAGE))],
    facility_id: int,
    body: FacilityUpdate,
):
    return org_svc.update_facility(
        db, actor=actor, facility_id=facility_id, **body.model_dump(exclude_unset=True)
    )


@router.get("/warehouses", response_model=list[WarehouseOut])
def list_warehouses(
    db: DB,
    _: Annotated[User, Depends(require(P.ORG_READ))],
    facility_id: int | None = None,
    include_inactive: bool = False,
):
    stmt = select(Warehouse).order_by(Warehouse.code)
    if facility_id:
        stmt = stmt.where(Warehouse.facility_id == facility_id)
    if not include_inactive:
        stmt = stmt.where(Warehouse.is_active.is_(True))
    return db.scalars(stmt).all()


@router.post("/warehouses", response_model=WarehouseOut, status_code=201)
def create_warehouse(
    db: DB, actor: Annotated[User, Depends(require(P.ORG_MANAGE))], body: WarehouseIn
):
    return org_svc.create_warehouse(db, actor=actor, **body.model_dump())


@router.patch("/warehouses/{warehouse_id}", response_model=WarehouseOut)
def update_warehouse(
    db: DB,
    actor: Annotated[User, Depends(require(P.ORG_MANAGE))],
    warehouse_id: int,
    body: WarehouseUpdate,
):
    return org_svc.update_warehouse(
        db, actor=actor, warehouse_id=warehouse_id, **body.model_dump(exclude_unset=True)
    )
