"""Inventory ledger posting engine — the ONLY code path that changes stock balances.

Guarantees (TRD 6.3/6.6, acceptance principles 11):
* Every balance change is written as an immutable ledger line in the same DB transaction.
* Balance rows are locked in a deterministic order (SELECT ... FOR UPDATE) so concurrent postings
  serialise per stock bucket and cannot deadlock against each other.
* No bucket can go negative (checked here and by DB CHECK constraints).
* Optional idempotency key makes retried requests safe.
"""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.errors import Conflict, DomainError, NotFound
from app.models import (
    InventoryBalance,
    InventoryTransaction,
    InventoryTransactionLine,
    Material,
    StockStatus,
    TransactionType,
    User,
    Warehouse,
)
from app.services.availability import lock_materials

QUANTUM = Decimal("0.0001")


def to_qty(value: Decimal | int | str, *, field_name: str = "quantity") -> Decimal:
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise DomainError("invalid_quantity", f"{field_name} is not a valid number") from None
    if not d.is_finite():
        raise DomainError("invalid_quantity", f"{field_name} must be finite")
    q = d.quantize(QUANTUM)
    if q != d:
        raise DomainError("invalid_quantity", f"{field_name} supports at most 4 decimal places")
    return q


@dataclass(frozen=True, order=True)
class BucketKey:
    material_id: int
    warehouse_id: int
    stock_status: str
    batch_no: str = ""


@dataclass
class LineSpec:
    material_id: int
    warehouse_id: int
    stock_status: StockStatus
    quantity: Decimal  # signed: + into the bucket, - out of it
    batch_no: str = ""
    key: BucketKey = field(init=False)

    def __post_init__(self) -> None:
        self.quantity = to_qty(self.quantity)
        self.batch_no = (self.batch_no or "").strip()
        self.key = BucketKey(
            self.material_id, self.warehouse_id, StockStatus(self.stock_status).value, self.batch_no
        )


class InsufficientStock(Conflict):
    pass


def _lock_bucket(db: Session, key: BucketKey) -> InventoryBalance:
    db.execute(
        pg_insert(InventoryBalance)
        .values(
            material_id=key.material_id,
            warehouse_id=key.warehouse_id,
            stock_status=key.stock_status,
            batch_no=key.batch_no,
            quantity=Decimal(0),
        )
        .on_conflict_do_nothing(
            index_elements=["material_id", "warehouse_id", "stock_status", "batch_no"]
        )
    )
    return db.execute(
        select(InventoryBalance)
        .where(
            InventoryBalance.material_id == key.material_id,
            InventoryBalance.warehouse_id == key.warehouse_id,
            InventoryBalance.stock_status == key.stock_status,
            InventoryBalance.batch_no == key.batch_no,
        )
        .with_for_update(of=InventoryBalance)
        .execution_options(populate_existing=True)
    ).scalar_one()


def find_by_idempotency_key(db: Session, key: str) -> InventoryTransaction | None:
    return db.execute(
        select(InventoryTransaction).where(InventoryTransaction.idempotency_key == key)
    ).scalar_one_or_none()


def post_transaction(
    db: Session,
    *,
    txn_type: TransactionType,
    lines: list[LineSpec],
    actor: User,
    reference_type: str | None = None,
    reference_id: str | None = None,
    reason: str | None = None,
    idempotency_key: str | None = None,
    reversal_of_id: int | None = None,
) -> InventoryTransaction:
    """Post a movement. Flushes but does NOT commit — the caller owns the unit of work so the
    movement commits atomically with any related document change and audit entry."""
    if not lines:
        raise DomainError("empty_transaction", "A transaction needs at least one line")
    for ln in lines:
        if ln.quantity == 0:
            raise DomainError("invalid_quantity", "Line quantity must be non-zero")

    material_ids = {ln.material_id for ln in lines}
    # Serialise with reservation decisions for these materials (see services/availability.py).
    lock_materials(db, material_ids)
    warehouse_ids = {ln.warehouse_id for ln in lines}
    materials = {m.id: m for m in db.scalars(select(Material).where(Material.id.in_(material_ids)))}
    warehouses = {
        w.id: w for w in db.scalars(select(Warehouse).where(Warehouse.id.in_(warehouse_ids)))
    }
    for mid in material_ids:
        if mid not in materials:
            raise NotFound("material_not_found", f"Material {mid} not found")
        # Inactive materials may still be drawn down / corrected, but not stocked up.
        if (
            not materials[mid].is_active
            and any(ln.quantity > 0 and ln.material_id == mid for ln in lines)
            and txn_type != TransactionType.REVERSAL
        ):
            raise DomainError("material_inactive", f"Material {materials[mid].code} is inactive")
    for wid in warehouse_ids:
        if wid not in warehouses:
            raise NotFound("warehouse_not_found", f"Warehouse {wid} not found")
        if not warehouses[wid].is_active and txn_type != TransactionType.REVERSAL:
            raise DomainError("warehouse_inactive", f"Warehouse {warehouses[wid].code} is inactive")

    # Lock every affected bucket in a canonical order.
    balances = {key: _lock_bucket(db, key) for key in sorted({ln.key for ln in lines})}

    txn = InventoryTransaction(
        txn_type=txn_type.value,
        reference_type=reference_type,
        reference_id=reference_id,
        reason=reason,
        performed_by_id=actor.id,
        idempotency_key=idempotency_key,
        reversal_of_id=reversal_of_id,
    )
    db.add(txn)
    db.flush()

    for ln in lines:
        bal = balances[ln.key]
        new_qty = bal.quantity + ln.quantity
        if new_qty < 0:
            m, w = materials[ln.material_id], warehouses[ln.warehouse_id]
            raise InsufficientStock(
                "insufficient_stock",
                f"Insufficient {ln.key.stock_status} stock of {m.code} in {w.code}",
                {
                    "material_code": m.code,
                    "warehouse_code": w.code,
                    "stock_status": ln.key.stock_status,
                    "batch_no": ln.batch_no,
                    "on_hand": str(bal.quantity),
                    "requested": str(-ln.quantity),
                },
            )
        bal.quantity = new_qty
        db.add(
            InventoryTransactionLine(
                transaction_id=txn.id,
                material_id=ln.material_id,
                warehouse_id=ln.warehouse_id,
                stock_status=ln.key.stock_status,
                batch_no=ln.batch_no,
                quantity=ln.quantity,
                balance_after=new_qty,
            )
        )
    db.flush()
    db.refresh(txn)
    return txn
