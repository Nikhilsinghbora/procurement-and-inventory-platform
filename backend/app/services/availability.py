"""Available-stock arithmetic and the per-material serialisation lock (FR-04).

available(material, warehouse) = USABLE on hand − open reservations.
QUARANTINE / REJECTED (replacement pending) / DAMAGED buckets are never available.

Locking rule: any operation that changes on-hand USABLE stock or reservations of a material takes
`lock_materials` FIRST (before any row lock). That serialises all availability decisions for one
material, so reservations can never over-commit stock and lock ordering cannot deadlock.
"""

from collections.abc import Iterable
from decimal import Decimal

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models import (
    OPEN_REQUISITION_STATUSES,
    InventoryBalance,
    MaterialRequisition,
    StockReservation,
    StockStatus,
)

_LOCK_NAMESPACE = 7301  # first key of pg_advisory_xact_lock(int, int)


def lock_materials(db: Session, material_ids: Iterable[int]) -> None:
    for mid in sorted(set(material_ids)):
        db.execute(
            text("SELECT pg_advisory_xact_lock(:ns, :mid)"), {"ns": _LOCK_NAMESPACE, "mid": mid}
        )


def usable_on_hand(db: Session, material_id: int, warehouse_id: int) -> Decimal:
    return db.execute(
        select(func.coalesce(func.sum(InventoryBalance.quantity), 0)).where(
            InventoryBalance.material_id == material_id,
            InventoryBalance.warehouse_id == warehouse_id,
            InventoryBalance.stock_status == StockStatus.USABLE.value,
        )
    ).scalar_one()


def reserved_open(db: Session, material_id: int, warehouse_id: int) -> Decimal:
    r = StockReservation
    return db.execute(
        select(
            func.coalesce(
                func.sum(r.quantity_reserved - r.quantity_issued - r.quantity_released), 0
            )
        ).where(r.material_id == material_id, r.warehouse_id == warehouse_id)
    ).scalar_one()


def available(db: Session, material_id: int, warehouse_id: int) -> Decimal:
    """Unreserved USABLE stock. Can be negative only transiently (after a physical loss, before
    `requisitions.sync_stock` rebalances reservations within the same transaction)."""
    return usable_on_hand(db, material_id, warehouse_id) - reserved_open(
        db, material_id, warehouse_id
    )


def availability_by_warehouse(db: Session, material_id: int) -> list[dict]:
    """Per-warehouse on-hand / reserved / available for one material."""
    on_hand = dict(
        db.execute(
            select(InventoryBalance.warehouse_id, func.sum(InventoryBalance.quantity))
            .where(
                InventoryBalance.material_id == material_id,
                InventoryBalance.stock_status == StockStatus.USABLE.value,
            )
            .group_by(InventoryBalance.warehouse_id)
        ).all()
    )
    r = StockReservation
    reserved = dict(
        db.execute(
            select(
                r.warehouse_id,
                func.sum(r.quantity_reserved - r.quantity_issued - r.quantity_released),
            )
            .join(MaterialRequisition, MaterialRequisition.id == r.requisition_id)
            .where(r.material_id == material_id)
            .where(MaterialRequisition.status.in_(OPEN_REQUISITION_STATUSES))
            .group_by(r.warehouse_id)
        ).all()
    )
    out = []
    for wid in sorted(set(on_hand) | set(reserved)):
        oh = on_hand.get(wid) or Decimal(0)
        rs = reserved.get(wid) or Decimal(0)
        out.append({"warehouse_id": wid, "on_hand": oh, "reserved": rs, "available": oh - rs})
    return out
