from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    Sequence,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.material import Material
from app.models.org import Warehouse

QTY = Numeric(18, 4)


class StockStatus(StrEnum):
    USABLE = "USABLE"
    QUARANTINE = "QUARANTINE"  # received, awaiting quality inspection
    REJECTED = "REJECTED"  # failed QC; awaiting replacement/return — never available
    DAMAGED = "DAMAGED"


class TransactionType(StrEnum):
    OPENING_BALANCE = "OPENING_BALANCE"
    GOODS_RECEIPT = "GOODS_RECEIPT"
    MATERIAL_ISSUE = "MATERIAL_ISSUE"
    PRODUCTION_CONSUMPTION = "PRODUCTION_CONSUMPTION"
    TRANSFER = "TRANSFER"
    DAMAGE = "DAMAGE"
    REJECTION = "REJECTION"
    ADJUSTMENT = "ADJUSTMENT"
    REPLACEMENT_RECEIPT = "REPLACEMENT_RECEIPT"
    QUALITY_RELEASE = "QUALITY_RELEASE"  # QC: quarantine → usable / rejected
    RETURN_TO_SUPPLIER = "RETURN_TO_SUPPLIER"  # rejected goods sent back
    REVERSAL = "REVERSAL"


txn_number_seq = Sequence("inventory_txn_number_seq", metadata=Base.metadata)


class InventoryTransaction(Base):
    """Header of an inventory movement. Append-only (DB trigger); corrections are REVERSALs."""

    __tablename__ = "inventory_transactions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    txn_number: Mapped[str] = mapped_column(
        String(20),
        unique=True,
        server_default=text("'IT-' || lpad(nextval('inventory_txn_number_seq')::text, 8, '0')"),
    )
    txn_type: Mapped[str] = mapped_column(String(30), index=True)
    reference_type: Mapped[str | None] = mapped_column(String(40))
    reference_id: Mapped[str | None] = mapped_column(String(60))
    reason: Mapped[str | None] = mapped_column(Text)
    performed_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    performed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    reversal_of_id: Mapped[int | None] = mapped_column(
        ForeignKey("inventory_transactions.id"), unique=True
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(100), unique=True)

    lines: Mapped[list["InventoryTransactionLine"]] = relationship(
        back_populates="transaction", lazy="selectin", order_by="InventoryTransactionLine.id"
    )


class InventoryTransactionLine(Base):
    """A signed quantity movement against one stock bucket. Append-only."""

    __tablename__ = "inventory_transaction_lines"
    __table_args__ = (
        CheckConstraint("quantity <> 0", name="nonzero_quantity"),
        CheckConstraint("balance_after >= 0", name="nonnegative_balance_after"),
        Index("ix_itl_bucket", "material_id", "warehouse_id", "stock_status", "batch_no"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    transaction_id: Mapped[int] = mapped_column(ForeignKey("inventory_transactions.id"), index=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"))
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"))
    stock_status: Mapped[str] = mapped_column(String(20))
    batch_no: Mapped[str] = mapped_column(String(60), default="", server_default="")
    quantity: Mapped[Decimal] = mapped_column(QTY)
    balance_after: Mapped[Decimal] = mapped_column(QTY)

    transaction: Mapped[InventoryTransaction] = relationship(back_populates="lines")
    material: Mapped[Material] = relationship(lazy="joined")
    warehouse: Mapped[Warehouse] = relationship(lazy="joined")


class InventoryBalance(Base):
    """Materialised running balance per stock bucket. Only changed by the ledger posting service,
    in the same DB transaction as the ledger line, so it is always derivable from the ledger."""

    __tablename__ = "inventory_balances"
    __table_args__ = (
        UniqueConstraint("material_id", "warehouse_id", "stock_status", "batch_no"),
        CheckConstraint("quantity >= 0", name="nonnegative_quantity"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"), index=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"), index=True)
    stock_status: Mapped[str] = mapped_column(String(20))
    batch_no: Mapped[str] = mapped_column(String(60), default="", server_default="")
    quantity: Mapped[Decimal] = mapped_column(QTY, default=Decimal(0), server_default="0")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    material: Mapped[Material] = relationship(lazy="joined")
    warehouse: Mapped[Warehouse] = relationship(lazy="joined")


class OpeningStockStatus(StrEnum):
    PENDING_VERIFICATION = "PENDING_VERIFICATION"  # reference only — NOT inventory
    POSTED = "POSTED"  # physically verified and posted to the ledger
    CANCELLED = "CANCELLED"


class OpeningStockEntry(Base):
    """FR-01: opening inventory must be physically verified before it becomes stock.
    `reference_quantity` (e.g. from a legacy spreadsheet) is informational only and is never
    copied into the ledger; only `counted_quantity` entered by a verifying employee is posted."""

    __tablename__ = "opening_stock_entries"
    __table_args__ = (
        Index(
            "uq_opening_stock_active",
            "material_id",
            "warehouse_id",
            "batch_no",
            unique=True,
            postgresql_where=text("status <> 'CANCELLED'"),
        ),
        CheckConstraint(
            "status <> 'POSTED' OR (counted_quantity IS NOT NULL AND verified_by_id IS NOT NULL"
            " AND verified_at IS NOT NULL)",
            name="posted_requires_verification",
        ),
        CheckConstraint("counted_quantity IS NULL OR counted_quantity >= 0", name="count_nonneg"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"), index=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"), index=True)
    batch_no: Mapped[str] = mapped_column(String(60), default="", server_default="")
    location: Mapped[str | None] = mapped_column(String(60))  # bin / rack
    reference_quantity: Mapped[Decimal | None] = mapped_column(QTY)
    reference_source: Mapped[str | None] = mapped_column(String(255))
    counted_quantity: Mapped[Decimal | None] = mapped_column(QTY)
    status: Mapped[str] = mapped_column(
        String(30), default=OpeningStockStatus.PENDING_VERIFICATION, index=True
    )
    remarks: Mapped[str | None] = mapped_column(Text)
    verified_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    transaction_id: Mapped[int | None] = mapped_column(ForeignKey("inventory_transactions.id"))
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    row_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")

    material: Mapped[Material] = relationship(lazy="joined")
    warehouse: Mapped[Warehouse] = relationship(lazy="joined")
