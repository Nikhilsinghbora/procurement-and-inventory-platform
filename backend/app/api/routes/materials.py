from typing import Annotated

from fastapi import APIRouter, Depends, File, Query, UploadFile
from sqlalchemy import func, or_, select
from sqlalchemy.orm import selectinload

from app.api.deps import DB, require
from app.core.errors import DomainError
from app.core.rbac import P
from app.models import AuditLog, Material, User
from app.schemas import (
    AuditOut,
    BarcodeIn,
    BarcodeOut,
    ImportReportOut,
    MaterialIn,
    MaterialOut,
    MaterialUpdate,
    Page,
    ReasonIn,
)
from app.services import imports as import_svc
from app.services import materials as material_svc

router = APIRouter(tags=["materials"])

MAX_UPLOAD_BYTES = 10 * 1024 * 1024


def read_upload(file: UploadFile) -> bytes:
    content = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise DomainError("file_too_large", "File exceeds 10 MB")
    return content


@router.get("/materials", response_model=Page[MaterialOut])
def list_materials(
    db: DB,
    _: Annotated[User, Depends(require(P.MATERIALS_READ))],
    q: str | None = None,
    category: str | None = None,
    include_inactive: bool = False,
    limit: int = Query(50, le=500),
    offset: int = 0,
):
    stmt = select(Material)
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(
            or_(func.lower(Material.code).like(like), func.lower(Material.name).like(like))
        )
    if category:
        stmt = stmt.where(Material.category == category)
    if not include_inactive:
        stmt = stmt.where(Material.is_active.is_(True))
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    items = db.scalars(
        stmt.options(selectinload(Material.barcodes))
        .order_by(Material.code)
        .limit(limit)
        .offset(offset)
    ).all()
    return Page(items=items, total=total, limit=limit, offset=offset)


@router.get("/materials/categories", response_model=list[str])
def list_categories(db: DB, _: Annotated[User, Depends(require(P.MATERIALS_READ))]):
    return db.scalars(select(Material.category).distinct().order_by(Material.category)).all()


@router.post("/materials", response_model=MaterialOut, status_code=201)
def create_material(
    db: DB, actor: Annotated[User, Depends(require(P.MATERIALS_WRITE))], body: MaterialIn
):
    return material_svc.create(db, actor=actor, **body.model_dump())


@router.get("/materials/{material_id}", response_model=MaterialOut)
def get_material(db: DB, _: Annotated[User, Depends(require(P.MATERIALS_READ))], material_id: int):
    return material_svc.get(db, material_id)


@router.patch("/materials/{material_id}", response_model=MaterialOut)
def update_material(
    db: DB,
    actor: Annotated[User, Depends(require(P.MATERIALS_WRITE))],
    material_id: int,
    body: MaterialUpdate,
):
    changes = body.model_dump(exclude_unset=True, exclude={"version", "reason"})
    return material_svc.update(
        db,
        actor=actor,
        material_id=material_id,
        expected_version=body.version,
        changes=changes,
        reason=body.reason,
    )


@router.get("/materials/{material_id}/history", response_model=list[AuditOut])
def material_history(
    db: DB, _: Annotated[User, Depends(require(P.MATERIALS_READ))], material_id: int
):
    material_svc.get(db, material_id)
    rows = db.scalars(
        select(AuditLog)
        .where(AuditLog.entity_type == "material", AuditLog.entity_id == str(material_id))
        .order_by(AuditLog.id.desc())
    ).all()
    return [
        AuditOut.model_validate(r).model_copy(
            update={"actor_name": r.actor.full_name if r.actor else None}
        )
        for r in rows
    ]


@router.post("/materials/{material_id}/barcodes", response_model=BarcodeOut, status_code=201)
def add_barcode(
    db: DB,
    actor: Annotated[User, Depends(require(P.MATERIALS_WRITE))],
    material_id: int,
    body: BarcodeIn,
):
    m = material_svc.get(db, material_id)
    return material_svc.add_barcode(
        db,
        actor=actor,
        material=m,
        barcode=body.barcode,
        symbology=body.symbology,
        primary=body.is_primary,
    )


@router.post("/barcodes/{barcode_id}/deactivate", status_code=204)
def deactivate_barcode(
    db: DB,
    actor: Annotated[User, Depends(require(P.MATERIALS_WRITE))],
    barcode_id: int,
    body: ReasonIn,
):
    material_svc.deactivate_barcode(db, actor=actor, barcode_id=barcode_id, reason=body.reason)


@router.get("/barcodes/lookup", response_model=MaterialOut)
def lookup_barcode(
    db: DB, _: Annotated[User, Depends(require(P.MATERIALS_READ))], code: str = Query(min_length=1)
):
    """Scanner lookup. Identifies the material only — quantity is always entered by a person."""
    return material_svc.lookup_barcode(db, code)


@router.post("/imports/materials", response_model=ImportReportOut)
def import_materials(
    db: DB,
    actor: Annotated[User, Depends(require(P.MATERIALS_IMPORT))],
    file: UploadFile = File(...),
    dry_run: bool = True,
):
    rows = import_svc.parse_tabular(file.filename or "", read_upload(file))
    return import_svc.import_materials(db, actor=actor, rows=rows, dry_run=dry_run).__dict__
