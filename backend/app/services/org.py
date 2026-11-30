from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import Conflict, NotFound
from app.models import Facility, User, Warehouse
from app.services import audit

F_FIELDS = ["code", "name", "address", "is_active"]
W_FIELDS = ["code", "name", "facility_id", "is_active"]


def create_facility(
    db: Session, *, actor: User, code: str, name: str, address: str | None
) -> Facility:
    code = code.strip().upper()
    if db.execute(select(Facility).where(Facility.code == code)).scalar_one_or_none():
        raise Conflict("facility_code_exists", f"Facility {code} already exists")
    f = Facility(code=code, name=name.strip(), address=address)
    db.add(f)
    db.flush()
    audit.record(
        db,
        actor=actor,
        action="facility.create",
        entity_type="facility",
        entity_id=f.id,
        after=audit.snapshot(f, F_FIELDS),
    )
    db.commit()
    return f


def update_facility(db: Session, *, actor: User, facility_id: int, **changes) -> Facility:
    f = db.get(Facility, facility_id)
    if f is None:
        raise NotFound("facility_not_found", "Facility not found")
    before = audit.snapshot(f, F_FIELDS)
    for k, v in changes.items():
        if v is not None:
            setattr(f, k, v)
    audit.record(
        db,
        actor=actor,
        action="facility.update",
        entity_type="facility",
        entity_id=f.id,
        before=before,
        after=audit.snapshot(f, F_FIELDS),
    )
    db.commit()
    return f


def create_warehouse(
    db: Session, *, actor: User, code: str, name: str, facility_id: int
) -> Warehouse:
    code = code.strip().upper()
    if db.get(Facility, facility_id) is None:
        raise NotFound("facility_not_found", "Facility not found")
    if db.execute(select(Warehouse).where(Warehouse.code == code)).scalar_one_or_none():
        raise Conflict("warehouse_code_exists", f"Warehouse {code} already exists")
    w = Warehouse(code=code, name=name.strip(), facility_id=facility_id)
    db.add(w)
    db.flush()
    audit.record(
        db,
        actor=actor,
        action="warehouse.create",
        entity_type="warehouse",
        entity_id=w.id,
        after=audit.snapshot(w, W_FIELDS),
    )
    db.commit()
    db.refresh(w)
    return w


def update_warehouse(db: Session, *, actor: User, warehouse_id: int, **changes) -> Warehouse:
    w = db.get(Warehouse, warehouse_id)
    if w is None:
        raise NotFound("warehouse_not_found", "Warehouse not found")
    before = audit.snapshot(w, W_FIELDS)
    for k, v in changes.items():
        if v is not None:
            setattr(w, k, v)
    audit.record(
        db,
        actor=actor,
        action="warehouse.update",
        entity_type="warehouse",
        entity_id=w.id,
        before=before,
        after=audit.snapshot(w, W_FIELDS),
    )
    db.commit()
    return w
