from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, File, Query, UploadFile
from sqlalchemy import case, func, select

from app.api.deps import DB, IdempotencyKey, require
from app.api.routes.materials import read_upload
from app.core.errors import NotFound
from app.core.rbac import P
from app.models import (
    InventoryBalance,
    InventoryTransaction,
    InventoryTransactionLine,
    Material,
    OpeningStockEntry,
    StockStatus,
    User,
    Warehouse,
)
from app.schemas import (
    AdjustmentIn,
    BalanceOut,
    DamageIn,
    ImportReportOut,
    LedgerRow,
    MaterialBrief,
    OpeningCountIn,
    OpeningDirectIn,
    OpeningEntryIn,
    OpeningEntryOut,
    Page,
    ReasonIn,
    StockSummaryRow,
    TransferIn,
    TxnOut,
    WarehouseBrief,
)
from app.services import imports as import_svc
from app.services import inventory as inv_svc
from app.services import opening_stock as opening_svc

router = APIRouter(tags=["inventory"])

Reader = Annotated[User, Depends(require(P.INVENTORY_READ))]


# ---------------- balances ----------------
@router.get("/inventory/balances", response_model=Page[BalanceOut])
def list_balances(
    db: DB,
    _: Reader,
    material_id: int | None = None,
    warehouse_id: int | None = None,
    stock_status: StockStatus | None = None,
    include_zero: bool = False,
    limit: int = Query(100, le=1000),
    offset: int = 0,
):
    stmt = select(InventoryBalance)
    if material_id:
        stmt = stmt.where(InventoryBalance.material_id == material_id)
    if warehouse_id:
        stmt = stmt.where(InventoryBalance.warehouse_id == warehouse_id)
    if stock_status:
        stmt = stmt.where(InventoryBalance.stock_status == stock_status.value)
    if not include_zero:
        stmt = stmt.where(InventoryBalance.quantity != 0)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    items = db.scalars(
        stmt.order_by(
            InventoryBalance.material_id,
            InventoryBalance.warehouse_id,
            InventoryBalance.stock_status,
            InventoryBalance.batch_no,
        )
        .limit(limit)
        .offset(offset)
    ).all()
    return Page(items=items, total=total, limit=limit, offset=offset)


@router.get("/inventory/summary", response_model=list[StockSummaryRow])
def stock_summary(db: DB, _: Reader, warehouse_id: int | None = None, q: str | None = None):
    """Per material × warehouse, quantities by stock status (batches summed)."""

    def bucket(s: StockStatus):
        return func.coalesce(
            func.sum(
                case((InventoryBalance.stock_status == s.value, InventoryBalance.quantity), else_=0)
            ),
            0,
        )

    stmt = (
        select(
            Material,
            Warehouse,
            bucket(StockStatus.USABLE),
            bucket(StockStatus.QUARANTINE),
            bucket(StockStatus.REJECTED),
            bucket(StockStatus.DAMAGED),
        )
        .join(Material, Material.id == InventoryBalance.material_id)
        .join(Warehouse, Warehouse.id == InventoryBalance.warehouse_id)
        .group_by(Material.id, Warehouse.id)
        .having(func.sum(InventoryBalance.quantity) != 0)
        .order_by(Material.code, Warehouse.code)
    )
    if warehouse_id:
        stmt = stmt.where(InventoryBalance.warehouse_id == warehouse_id)
    if q:
        like = f"%{q.lower()}%"
        stmt = stmt.where(
            func.lower(Material.code).like(like) | func.lower(Material.name).like(like)
        )
    return [
        StockSummaryRow(
            material=MaterialBrief.model_validate(m),
            warehouse=WarehouseBrief.model_validate(w),
            usable=u,
            quarantine=qn,
            rejected=r,
            damaged=d,
        )
        for m, w, u, qn, r, d in db.execute(stmt).all()
    ]


# ---------------- ledger ----------------
@router.get("/inventory/ledger", response_model=Page[LedgerRow])
def ledger(
    db: DB,
    _: Reader,
    material_id: int | None = None,
    warehouse_id: int | None = None,
    txn_type: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    limit: int = Query(100, le=1000),
    offset: int = 0,
):
    L, T = InventoryTransactionLine, InventoryTransaction
    stmt = (
        select(L, T, User.full_name)
        .join(T, T.id == L.transaction_id)
        .join(User, User.id == T.performed_by_id)
    )
    if material_id:
        stmt = stmt.where(L.material_id == material_id)
    if warehouse_id:
        stmt = stmt.where(L.warehouse_id == warehouse_id)
    if txn_type:
        stmt = stmt.where(T.txn_type == txn_type)
    if date_from:
        stmt = stmt.where(T.performed_at >= date_from)
    if date_to:
        stmt = stmt.where(T.performed_at < date_to)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(stmt.order_by(L.id.desc()).limit(limit).offset(offset)).all()
    items = [
        LedgerRow(
            line_id=ln.id,
            txn_id=t.id,
            txn_number=t.txn_number,
            txn_type=t.txn_type,
            performed_at=t.performed_at,
            performed_by=name,
            material=MaterialBrief.model_validate(ln.material),
            warehouse=WarehouseBrief.model_validate(ln.warehouse),
            stock_status=ln.stock_status,
            batch_no=ln.batch_no,
            quantity=ln.quantity,
            balance_after=ln.balance_after,
            reference_type=t.reference_type,
            reference_id=t.reference_id,
            reason=t.reason,
        )
        for ln, t, name in rows
    ]
    return Page(items=items, total=total, limit=limit, offset=offset)


@router.get("/inventory/transactions/{txn_id}", response_model=TxnOut)
def get_transaction(db: DB, _: Reader, txn_id: int):
    txn = db.get(InventoryTransaction, txn_id)
    if txn is None:
        raise NotFound("transaction_not_found", "Inventory transaction not found")
    return txn


@router.get("/inventory/reconcile")
def reconcile(db: DB, _: Annotated[User, Depends(require(P.AUDIT_READ))]):
    mismatches = inv_svc.reconcile(db)
    return {"consistent": not mismatches, "mismatches": mismatches}


# ---------------- movements ----------------
@router.post("/inventory/transfers", response_model=TxnOut, status_code=201)
def transfer(
    db: DB,
    actor: Annotated[User, Depends(require(P.INVENTORY_TRANSFER))],
    body: TransferIn,
    idempotency_key: IdempotencyKey = None,
):
    return inv_svc.transfer(db, actor=actor, idempotency_key=idempotency_key, **body.model_dump())


@router.post("/inventory/damages", response_model=TxnOut, status_code=201)
def damage(
    db: DB,
    actor: Annotated[User, Depends(require(P.INVENTORY_DAMAGE))],
    body: DamageIn,
    idempotency_key: IdempotencyKey = None,
):
    return inv_svc.record_damage(
        db, actor=actor, idempotency_key=idempotency_key, **body.model_dump()
    )


@router.post("/inventory/adjustments", response_model=TxnOut, status_code=201)
def adjustment(
    db: DB,
    actor: Annotated[User, Depends(require(P.INVENTORY_ADJUST))],
    body: AdjustmentIn,
    idempotency_key: IdempotencyKey = None,
):
    return inv_svc.adjust(db, actor=actor, idempotency_key=idempotency_key, **body.model_dump())


@router.post("/inventory/transactions/{txn_id}/reverse", response_model=TxnOut, status_code=201)
def reverse(
    db: DB,
    actor: Annotated[User, Depends(require(P.INVENTORY_ADJUST))],
    txn_id: int,
    body: ReasonIn,
    idempotency_key: IdempotencyKey = None,
):
    return inv_svc.reverse(
        db, actor=actor, transaction_id=txn_id, reason=body.reason, idempotency_key=idempotency_key
    )


# ---------------- opening stock ----------------
@router.get("/opening-stock", response_model=Page[OpeningEntryOut])
def list_opening(
    db: DB,
    _: Reader,
    status: str | None = None,
    warehouse_id: int | None = None,
    limit: int = Query(100, le=1000),
    offset: int = 0,
):
    stmt = select(OpeningStockEntry)
    if status:
        stmt = stmt.where(OpeningStockEntry.status == status)
    if warehouse_id:
        stmt = stmt.where(OpeningStockEntry.warehouse_id == warehouse_id)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    items = db.scalars(stmt.order_by(OpeningStockEntry.id).limit(limit).offset(offset)).all()
    return Page(items=items, total=total, limit=limit, offset=offset)


@router.get("/opening-stock/progress")
def opening_progress(db: DB, _: Reader):
    rows = db.execute(
        select(Warehouse.code, OpeningStockEntry.status, func.count())
        .join(Warehouse, Warehouse.id == OpeningStockEntry.warehouse_id)
        .group_by(Warehouse.code, OpeningStockEntry.status)
    ).all()
    out: dict[str, dict[str, int]] = {}
    for code, status, n in rows:
        out.setdefault(code, {})[status] = n
    return out


@router.post("/opening-stock", response_model=OpeningEntryOut, status_code=201)
def create_opening(
    db: DB,
    actor: Annotated[User, Depends(require(P.INVENTORY_OPENING_COUNT))],
    body: OpeningEntryIn,
):
    return opening_svc.create_pending(db, actor=actor, **body.model_dump())


@router.post("/opening-stock/count", response_model=OpeningEntryOut, status_code=201)
def count_direct(
    db: DB,
    actor: Annotated[User, Depends(require(P.INVENTORY_OPENING_COUNT))],
    body: OpeningDirectIn,
):
    """Record a physically verified count for an item not on any import (create + verify)."""
    entry = opening_svc.create_pending(
        db,
        actor=actor,
        material_id=body.material_id,
        warehouse_id=body.warehouse_id,
        batch_no=body.batch_no,
        location=body.location,
        commit=False,
    )
    return opening_svc.verify_and_post(
        db,
        actor=actor,
        entry_id=entry.id,
        counted_quantity=body.counted_quantity,
        location=body.location,
        remarks=body.remarks,
    )


@router.post("/opening-stock/{entry_id}/verify", response_model=OpeningEntryOut)
def verify_opening(
    db: DB,
    actor: Annotated[User, Depends(require(P.INVENTORY_OPENING_COUNT))],
    entry_id: int,
    body: OpeningCountIn,
):
    return opening_svc.verify_and_post(
        db,
        actor=actor,
        entry_id=entry_id,
        counted_quantity=body.counted_quantity,
        location=body.location,
        remarks=body.remarks,
    )


@router.post("/opening-stock/{entry_id}/cancel", response_model=OpeningEntryOut)
def cancel_opening(
    db: DB,
    actor: Annotated[User, Depends(require(P.INVENTORY_OPENING_COUNT))],
    entry_id: int,
    body: ReasonIn,
):
    return opening_svc.cancel(db, actor=actor, entry_id=entry_id, reason=body.reason)


@router.post("/imports/opening-stock-reference", response_model=ImportReportOut)
def import_opening_reference(
    db: DB,
    actor: Annotated[User, Depends(require(P.MATERIALS_IMPORT))],
    file: UploadFile = File(...),
    dry_run: bool = True,
):
    """Load legacy spreadsheet quantities as REFERENCE ONLY (PENDING_VERIFICATION)."""
    rows = import_svc.parse_tabular(file.filename or "", read_upload(file))
    return import_svc.import_opening_reference(
        db, actor=actor, rows=rows, source=file.filename or "upload", dry_run=dry_run
    ).__dict__
