from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Conflict, DomainError, NotFound
from app.models import BarcodeSource, Material, MaterialBarcode, User
from app.models.material import barcode_seq
from app.services import audit

MATERIAL_FIELDS = [
    "code",
    "is_critical",
    "name",
    "description",
    "category",
    "uom",
    "specifications",
    "is_active",
    "version",
]
EDITABLE = {"name", "description", "category", "uom", "specifications", "is_active", "is_critical"}


def normalise_code(code: str) -> str:
    c = (code or "").strip().upper()
    if not c:
        raise DomainError("invalid_code", "Material code is required")
    return c


def get(db: Session, material_id: int) -> Material:
    m = db.get(Material, material_id)
    if m is None:
        raise NotFound("material_not_found", "Material not found")
    return m


def get_by_code(db: Session, code: str) -> Material | None:
    return db.execute(
        select(Material).where(Material.code == normalise_code(code))
    ).scalar_one_or_none()


def create(
    db: Session,
    *,
    actor: User,
    code: str,
    name: str,
    category: str,
    uom: str,
    description: str | None = None,
    specifications: dict[str, Any] | None = None,
    barcode: str | None = None,
    generate_barcode: bool = False,
    is_critical: bool = False,
    commit: bool = True,
) -> Material:
    code = normalise_code(code)
    if get_by_code(db, code) is not None:
        raise Conflict("material_code_exists", f"Material code {code} already exists")
    m = Material(
        code=code,
        name=name.strip(),
        description=description,
        category=category.strip(),
        uom=uom.strip().upper(),
        specifications=specifications or {},
        is_critical=is_critical,
        created_by_id=actor.id,
        updated_by_id=actor.id,
    )
    db.add(m)
    db.flush()
    audit.record(
        db,
        actor=actor,
        action="material.create",
        entity_type="material",
        entity_id=m.id,
        after=audit.snapshot(m, MATERIAL_FIELDS),
    )
    if barcode:
        add_barcode(db, actor=actor, material=m, barcode=barcode, primary=True, commit=False)
    elif generate_barcode:
        add_barcode(db, actor=actor, material=m, barcode=None, primary=True, commit=False)
    if commit:
        db.commit()
        db.refresh(m)
    return m


def update(
    db: Session,
    *,
    actor: User,
    material_id: int,
    expected_version: int,
    changes: dict[str, Any],
    reason: str | None,
) -> Material:
    """Controlled change (FR-01): version check + mandatory reason + before/after audit."""
    if not reason or not reason.strip():
        raise DomainError("reason_required", "A reason is required to change the material master")
    unknown = set(changes) - EDITABLE
    if unknown:
        raise DomainError("invalid_fields", f"Fields not editable: {sorted(unknown)}")
    m = db.execute(
        select(Material).where(Material.id == material_id).with_for_update(of=Material)
    ).scalar_one_or_none()
    if m is None:
        raise NotFound("material_not_found", "Material not found")
    if m.version != expected_version:
        raise Conflict(
            "stale_version",
            "Material was changed by someone else; reload and retry",
            {"current_version": m.version},
        )
    before = audit.snapshot(m, MATERIAL_FIELDS)
    for k, v in changes.items():
        if k == "uom" and v:
            v = v.strip().upper()
        setattr(m, k, v)
    after_probe = audit.snapshot(m, MATERIAL_FIELDS)
    if after_probe == before:
        db.rollback()
        return m
    m.version += 1
    m.updated_by_id = actor.id
    db.flush()
    audit.record(
        db,
        actor=actor,
        action="material.update",
        entity_type="material",
        entity_id=m.id,
        before=before,
        after=audit.snapshot(m, MATERIAL_FIELDS),
        reason=reason.strip(),
    )
    db.commit()
    db.refresh(m)
    return m


def _generate_code(db: Session) -> str:
    n = db.execute(barcode_seq.next_value()).scalar_one()
    return f"{get_settings().barcode_prefix}{n:09d}"


def add_barcode(
    db: Session,
    *,
    actor: User,
    material: Material,
    barcode: str | None,
    symbology: str = "CODE128",
    primary: bool = False,
    commit: bool = True,
) -> MaterialBarcode:
    """Map an existing barcode (barcode given) or generate a new system barcode (barcode=None)."""
    if barcode is not None:
        barcode = barcode.strip()
        if not barcode:
            raise DomainError("invalid_barcode", "Barcode cannot be blank")
        source = BarcodeSource.MAPPED
    else:
        barcode = _generate_code(db)
        source = BarcodeSource.GENERATED
    clash = db.execute(
        select(MaterialBarcode).where(MaterialBarcode.barcode == barcode)
    ).scalar_one_or_none()
    if clash is not None:
        raise Conflict(
            "barcode_exists",
            f"Barcode {barcode} is already assigned",
            {"material_id": clash.material_id},
        )
    if primary:
        for b in material.barcodes:
            if b.is_primary and b.is_active:
                b.is_primary = False
        db.flush()
    bc = MaterialBarcode(
        material_id=material.id,
        barcode=barcode,
        symbology=symbology,
        source=source.value,
        is_primary=primary or not any(b.is_active for b in material.barcodes),
        created_by_id=actor.id,
    )
    db.add(bc)
    db.flush()
    audit.record(
        db,
        actor=actor,
        action="material.barcode.add",
        entity_type="material",
        entity_id=material.id,
        after={
            "barcode": bc.barcode,
            "source": bc.source,
            "symbology": bc.symbology,
            "is_primary": bc.is_primary,
        },
    )
    if commit:
        db.commit()
        db.refresh(material)
    return bc


def deactivate_barcode(db: Session, *, actor: User, barcode_id: int, reason: str | None) -> None:
    if not reason or not reason.strip():
        raise DomainError("reason_required", "A reason is required to retire a barcode")
    bc = db.get(MaterialBarcode, barcode_id)
    if bc is None or not bc.is_active:
        raise NotFound("barcode_not_found", "Active barcode not found")
    bc.is_active = False
    bc.is_primary = False
    audit.record(
        db,
        actor=actor,
        action="material.barcode.deactivate",
        entity_type="material",
        entity_id=bc.material_id,
        before={"barcode": bc.barcode, "is_active": True},
        after={"barcode": bc.barcode, "is_active": False},
        reason=reason.strip(),
    )
    db.commit()


def lookup_barcode(db: Session, barcode: str) -> Material:
    """FR-02: a barcode identifies an item — it never implies a quantity."""
    bc = db.execute(
        select(MaterialBarcode).where(
            MaterialBarcode.barcode == barcode.strip(), MaterialBarcode.is_active.is_(True)
        )
    ).scalar_one_or_none()
    if bc is None:
        raise NotFound("barcode_not_found", f"No active material for barcode {barcode}")
    return bc.material
