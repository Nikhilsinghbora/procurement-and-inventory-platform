"""FR-01 opening inventory onboarding.

Business rule: unverified spreadsheet quantities must never automatically become confirmed opening
inventory. A reference quantity is only shown to the counter for comparison; the posted figure is
always the `counted_quantity` a verifying employee enters after a physical count.
"""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import Conflict, DomainError, NotFound
from app.models import (
    Material,
    OpeningStockEntry,
    OpeningStockStatus,
    StockStatus,
    TransactionType,
    User,
    Warehouse,
)
from app.services import audit
from app.services.ledger import LineSpec, post_transaction, to_qty

_FIELDS = [
    "material_id",
    "warehouse_id",
    "batch_no",
    "location",
    "reference_quantity",
    "reference_source",
    "counted_quantity",
    "status",
    "verified_by_id",
    "verified_at",
    "transaction_id",
    "remarks",
]


def _active_entry(db: Session, material_id: int, warehouse_id: int, batch_no: str):
    return db.execute(
        select(OpeningStockEntry).where(
            OpeningStockEntry.material_id == material_id,
            OpeningStockEntry.warehouse_id == warehouse_id,
            OpeningStockEntry.batch_no == batch_no,
            OpeningStockEntry.status != OpeningStockStatus.CANCELLED,
        )
    ).scalar_one_or_none()


def create_pending(
    db: Session,
    *,
    actor: User,
    material_id: int,
    warehouse_id: int,
    batch_no: str = "",
    location: str | None = None,
    reference_quantity: Decimal | None = None,
    reference_source: str | None = None,
    commit: bool = True,
) -> OpeningStockEntry:
    batch_no = (batch_no or "").strip()
    if db.get(Material, material_id) is None:
        raise NotFound("material_not_found", "Material not found")
    if db.get(Warehouse, warehouse_id) is None:
        raise NotFound("warehouse_not_found", "Warehouse not found")
    if _active_entry(db, material_id, warehouse_id, batch_no) is not None:
        raise Conflict(
            "opening_entry_exists",
            "An opening-stock entry already exists for this material/warehouse/batch",
        )
    ref = (
        to_qty(reference_quantity, field_name="reference_quantity")
        if reference_quantity is not None
        else None
    )
    if ref is not None and ref < 0:
        raise DomainError("invalid_quantity", "reference_quantity cannot be negative")
    entry = OpeningStockEntry(
        material_id=material_id,
        warehouse_id=warehouse_id,
        batch_no=batch_no,
        location=location,
        reference_quantity=ref,
        reference_source=reference_source,
        status=OpeningStockStatus.PENDING_VERIFICATION,
        created_by_id=actor.id,
    )
    db.add(entry)
    db.flush()
    audit.record(
        db,
        actor=actor,
        action="opening_stock.create",
        entity_type="opening_stock_entry",
        entity_id=entry.id,
        after=audit.snapshot(entry, _FIELDS),
    )
    if commit:
        db.commit()
    return entry


def verify_and_post(
    db: Session,
    *,
    actor: User,
    entry_id: int,
    counted_quantity: Decimal,
    location: str | None = None,
    remarks: str | None = None,
) -> OpeningStockEntry:
    entry = db.execute(
        select(OpeningStockEntry)
        .where(OpeningStockEntry.id == entry_id)
        .with_for_update(of=OpeningStockEntry)
    ).scalar_one_or_none()
    if entry is None:
        raise NotFound("opening_entry_not_found", "Opening-stock entry not found")
    if entry.status != OpeningStockStatus.PENDING_VERIFICATION:
        raise Conflict("opening_entry_not_pending", f"Entry is already {entry.status}")
    counted = to_qty(counted_quantity, field_name="counted_quantity")
    if counted < 0:
        raise DomainError("invalid_quantity", "counted_quantity cannot be negative")

    before = audit.snapshot(entry, _FIELDS)
    entry.counted_quantity = counted
    entry.location = location or entry.location
    entry.remarks = remarks
    entry.verified_by_id = actor.id
    entry.verified_at = datetime.now(UTC)
    entry.status = OpeningStockStatus.POSTED
    entry.row_version += 1

    if counted > 0:
        txn = post_transaction(
            db,
            txn_type=TransactionType.OPENING_BALANCE,
            actor=actor,
            reference_type="opening_stock_entry",
            reference_id=str(entry.id),
            reason="Physically verified opening stock",
            lines=[
                LineSpec(
                    entry.material_id,
                    entry.warehouse_id,
                    StockStatus.USABLE,
                    counted,
                    entry.batch_no,
                )
            ],
        )
        entry.transaction_id = txn.id
        from app.services import requisitions

        # New stock is allocated to any open shortages for this material/warehouse.
        requisitions.sync_stock(db, entry.material_id, entry.warehouse_id, actor)
    db.flush()

    after = audit.snapshot(entry, _FIELDS)
    if entry.reference_quantity is not None:
        after["variance_vs_reference"] = str(counted - entry.reference_quantity)
    audit.record(
        db,
        actor=actor,
        action="opening_stock.verify_and_post",
        entity_type="opening_stock_entry",
        entity_id=entry.id,
        before=before,
        after=after,
    )
    db.commit()
    return entry


def cancel(db: Session, *, actor: User, entry_id: int, reason: str | None) -> OpeningStockEntry:
    if not reason or not reason.strip():
        raise DomainError("reason_required", "A reason is required to cancel an entry")
    entry = db.execute(
        select(OpeningStockEntry)
        .where(OpeningStockEntry.id == entry_id)
        .with_for_update(of=OpeningStockEntry)
    ).scalar_one_or_none()
    if entry is None:
        raise NotFound("opening_entry_not_found", "Opening-stock entry not found")
    if entry.status != OpeningStockStatus.PENDING_VERIFICATION:
        raise Conflict(
            "opening_entry_not_pending",
            "Only pending entries can be cancelled; correct posted stock with an adjustment",
        )
    before = audit.snapshot(entry, _FIELDS)
    entry.status = OpeningStockStatus.CANCELLED
    entry.row_version += 1
    audit.record(
        db,
        actor=actor,
        action="opening_stock.cancel",
        entity_type="opening_stock_entry",
        entity_id=entry.id,
        before=before,
        after=audit.snapshot(entry, _FIELDS),
        reason=reason,
    )
    db.commit()
    return entry
