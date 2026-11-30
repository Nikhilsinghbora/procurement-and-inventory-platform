"""Inventory operations built on the ledger engine.

Material issue lives in services/requisitions.py (every issue traces to a requisition, FR-03);
goods receipt will live with PO/QC (Phase 4). After any movement, reservations are re-balanced
(`requisitions.sync_stock`) so reserved stock never exceeds usable stock and new stock is
allocated to open shortages.
"""

from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import Conflict, DomainError, NotFound
from app.models import (
    InventoryBalance,
    InventoryTransaction,
    InventoryTransactionLine,
    StockStatus,
    TransactionType,
    User,
)
from app.services import audit, availability
from app.services.ledger import (
    InsufficientStock,
    LineSpec,
    find_by_idempotency_key,
    post_transaction,
    to_qty,
)


def _require_reason(reason: str | None) -> str:
    if not reason or not reason.strip():
        raise DomainError("reason_required", "A reason is required for this operation")
    return reason.strip()


def _idempotent_replay(
    db: Session, key: str | None, actor: User, txn_type: TransactionType
) -> InventoryTransaction | None:
    if not key:
        return None
    existing = find_by_idempotency_key(db, key)
    if existing is None:
        return None
    if existing.performed_by_id != actor.id or existing.txn_type != txn_type.value:
        raise Conflict("idempotency_key_reused", "Idempotency-Key already used for another request")
    return existing


def _sync(db: Session, txn: InventoryTransaction, actor: User) -> None:
    from app.services import requisitions

    for mid, wid in sorted({(ln.material_id, ln.warehouse_id) for ln in txn.lines}):
        requisitions.sync_stock(db, mid, wid, actor)


def _txn_audit(db: Session, actor: User, txn: InventoryTransaction, reason: str | None) -> None:
    audit.record(
        db,
        actor=actor,
        action=f"inventory.{txn.txn_type.lower()}",
        entity_type="inventory_transaction",
        entity_id=txn.id,
        after={
            "txn_number": txn.txn_number,
            "txn_type": txn.txn_type,
            "reference_type": txn.reference_type,
            "reference_id": txn.reference_id,
            "lines": [
                {
                    "material_id": ln.material_id,
                    "warehouse_id": ln.warehouse_id,
                    "stock_status": ln.stock_status,
                    "batch_no": ln.batch_no,
                    "quantity": ln.quantity,
                    "balance_after": ln.balance_after,
                }
                for ln in txn.lines
            ],
        },
        reason=reason,
    )


def transfer(
    db: Session,
    *,
    actor: User,
    material_id: int,
    from_warehouse_id: int,
    to_warehouse_id: int,
    quantity: Decimal,
    batch_no: str = "",
    reason: str | None = None,
    idempotency_key: str | None = None,
) -> InventoryTransaction:
    if replay := _idempotent_replay(db, idempotency_key, actor, TransactionType.TRANSFER):
        return replay
    qty = to_qty(quantity)
    if qty <= 0:
        raise DomainError("invalid_quantity", "Transfer quantity must be positive")
    if from_warehouse_id == to_warehouse_id:
        raise DomainError("same_warehouse", "Source and destination warehouse must differ")
    availability.lock_materials(db, [material_id])
    on_hand = availability.usable_on_hand(db, material_id, from_warehouse_id)
    held = availability.reserved_open(db, material_id, from_warehouse_id)
    if qty > on_hand - held:
        raise InsufficientStock(
            "insufficient_stock",
            "Not enough unreserved usable stock to transfer (reserved stock belongs to "
            "requisitions)",
            {
                "on_hand": str(on_hand),
                "reserved": str(held),
                "available": str(max(on_hand - held, 0)),
                "requested": str(qty),
            },
        )
    txn = post_transaction(
        db,
        txn_type=TransactionType.TRANSFER,
        actor=actor,
        reason=reason,
        idempotency_key=idempotency_key,
        lines=[
            LineSpec(material_id, from_warehouse_id, StockStatus.USABLE, -qty, batch_no),
            LineSpec(material_id, to_warehouse_id, StockStatus.USABLE, qty, batch_no),
        ],
    )
    _txn_audit(db, actor, txn, reason)
    _sync(db, txn, actor)
    db.commit()
    return txn


def record_damage(
    db: Session,
    *,
    actor: User,
    material_id: int,
    warehouse_id: int,
    quantity: Decimal,
    batch_no: str = "",
    reason: str | None,
    idempotency_key: str | None = None,
) -> InventoryTransaction:
    if replay := _idempotent_replay(db, idempotency_key, actor, TransactionType.DAMAGE):
        return replay
    reason = _require_reason(reason)
    qty = to_qty(quantity)
    if qty <= 0:
        raise DomainError("invalid_quantity", "Damaged quantity must be positive")
    txn = post_transaction(
        db,
        txn_type=TransactionType.DAMAGE,
        actor=actor,
        reason=reason,
        idempotency_key=idempotency_key,
        lines=[
            LineSpec(material_id, warehouse_id, StockStatus.USABLE, -qty, batch_no),
            LineSpec(material_id, warehouse_id, StockStatus.DAMAGED, qty, batch_no),
        ],
    )
    _txn_audit(db, actor, txn, reason)
    _sync(db, txn, actor)
    db.commit()
    return txn


def adjust(
    db: Session,
    *,
    actor: User,
    material_id: int,
    warehouse_id: int,
    stock_status: StockStatus,
    quantity_delta: Decimal,
    batch_no: str = "",
    reason: str | None,
    idempotency_key: str | None = None,
) -> InventoryTransaction:
    if replay := _idempotent_replay(db, idempotency_key, actor, TransactionType.ADJUSTMENT):
        return replay
    reason = _require_reason(reason)
    txn = post_transaction(
        db,
        txn_type=TransactionType.ADJUSTMENT,
        actor=actor,
        reason=reason,
        idempotency_key=idempotency_key,
        lines=[LineSpec(material_id, warehouse_id, stock_status, quantity_delta, batch_no)],
    )
    _txn_audit(db, actor, txn, reason)
    _sync(db, txn, actor)
    db.commit()
    return txn


NON_REVERSIBLE = {
    TransactionType.REVERSAL.value,
    TransactionType.OPENING_BALANCE.value,
    # Receipt-driven movements are corrected through their documents (cancel receipt, cases).
    TransactionType.GOODS_RECEIPT.value,
    TransactionType.REPLACEMENT_RECEIPT.value,
    TransactionType.QUALITY_RELEASE.value,
    TransactionType.RETURN_TO_SUPPLIER.value,
}


def reverse(
    db: Session,
    *,
    actor: User,
    transaction_id: int,
    reason: str | None,
    idempotency_key: str | None = None,
) -> InventoryTransaction:
    if replay := _idempotent_replay(db, idempotency_key, actor, TransactionType.REVERSAL):
        return replay
    reason = _require_reason(reason)
    original = db.execute(
        select(InventoryTransaction)
        .where(InventoryTransaction.id == transaction_id)
        .with_for_update(of=InventoryTransaction)
    ).scalar_one_or_none()
    if original is None:
        raise NotFound("transaction_not_found", "Inventory transaction not found")
    if original.txn_type in NON_REVERSIBLE:
        raise DomainError(
            "not_reversible",
            f"{original.txn_type} transactions cannot be reversed; post an adjustment instead",
        )
    already = db.execute(
        select(InventoryTransaction.id).where(InventoryTransaction.reversal_of_id == original.id)
    ).scalar_one_or_none()
    if already is not None:
        raise Conflict("already_reversed", f"{original.txn_number} has already been reversed")
    availability.lock_materials(db, [ln.material_id for ln in original.lines])
    if original.reference_type == "material_requisition":
        from app.services import requisitions

        requisitions.on_issue_reversed(db, original, actor)

    txn = post_transaction(
        db,
        txn_type=TransactionType.REVERSAL,
        actor=actor,
        reason=reason,
        idempotency_key=idempotency_key,
        reversal_of_id=original.id,
        reference_type="inventory_transaction",
        reference_id=original.txn_number,
        lines=[
            LineSpec(
                ln.material_id,
                ln.warehouse_id,
                StockStatus(ln.stock_status),
                -ln.quantity,
                ln.batch_no,
            )
            for ln in original.lines
        ],
    )
    _txn_audit(db, actor, txn, reason)
    _sync(db, txn, actor)
    db.commit()
    return txn


def reconcile(db: Session) -> list[dict]:
    """Acceptance principle: every balance must be explainable from the ledger.
    Returns buckets whose stored balance differs from their ledger sum (expected: none)."""
    ledger = (
        select(
            InventoryTransactionLine.material_id,
            InventoryTransactionLine.warehouse_id,
            InventoryTransactionLine.stock_status,
            InventoryTransactionLine.batch_no,
            func.sum(InventoryTransactionLine.quantity).label("ledger_qty"),
        )
        .group_by(
            InventoryTransactionLine.material_id,
            InventoryTransactionLine.warehouse_id,
            InventoryTransactionLine.stock_status,
            InventoryTransactionLine.batch_no,
        )
        .subquery()
    )
    b = InventoryBalance
    on = (
        (b.material_id == ledger.c.material_id)
        & (b.warehouse_id == ledger.c.warehouse_id)
        & (b.stock_status == ledger.c.stock_status)
        & (b.batch_no == ledger.c.batch_no)
    )
    rows = db.execute(
        select(
            func.coalesce(b.material_id, ledger.c.material_id),
            func.coalesce(b.warehouse_id, ledger.c.warehouse_id),
            func.coalesce(b.stock_status, ledger.c.stock_status),
            func.coalesce(b.batch_no, ledger.c.batch_no),
            func.coalesce(b.quantity, 0),
            func.coalesce(ledger.c.ledger_qty, 0),
        )
        .select_from(b)
        .join(ledger, on, full=True)
        .where(func.coalesce(b.quantity, 0) != func.coalesce(ledger.c.ledger_qty, 0))
    ).all()
    return [
        {
            "material_id": r[0],
            "warehouse_id": r[1],
            "stock_status": r[2],
            "batch_no": r[3],
            "balance_quantity": str(r[4]),
            "ledger_quantity": str(r[5]),
        }
        for r in rows
    ]
