"""Goods receipt, quality inspection, replacement/refund cases, supplier invoices, credit notes
(FR-12, FR-13, FR-14).

Stock flow: receipt → QUARANTINE (physically here, not usable) → inspection moves accepted
quantity to USABLE and rejected quantity to REJECTED. Only USABLE stock is ever available.
"""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Sequence,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.inventory import QTY
from app.models.material import Material
from app.models.org import Warehouse
from app.models.purchasing import MONEY, PCT, PRICE, PurchaseOrder
from app.models.supplier import Supplier

grn_number_seq = Sequence("grn_number_seq", metadata=Base.metadata)
inspection_number_seq = Sequence("inspection_number_seq", metadata=Base.metadata)
case_number_seq = Sequence("replacement_case_number_seq", metadata=Base.metadata)
invoice_number_seq = Sequence("invoice_number_seq", metadata=Base.metadata)
credit_note_number_seq = Sequence("credit_note_number_seq", metadata=Base.metadata)


# ---------------------------------------------------------------- receipts
class ReceiptKind(StrEnum):
    PURCHASE = "PURCHASE"  # delivery against a PO
    REPLACEMENT = "REPLACEMENT"  # replacement for rejected goods (replacement case)


class ReceiptStatus(StrEnum):
    PENDING_INSPECTION = "PENDING_INSPECTION"
    INSPECTED = "INSPECTED"
    CANCELLED = "CANCELLED"  # entered in error, before inspection (stock reversed)


class GoodsReceipt(Base):
    __tablename__ = "goods_receipts"

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(
        String(20),
        unique=True,
        server_default=text("'GRN-' || lpad(nextval('grn_number_seq')::text, 6, '0')"),
    )
    kind: Mapped[str] = mapped_column(String(15))
    po_id: Mapped[int] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    po_revision: Mapped[int] = mapped_column(Integer)
    replacement_case_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "replacement_cases.id",
            use_alter=True,
            name="fk_goods_receipts_replacement_case_id_replacement_cases",
        ),
        index=True,
    )
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"), index=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"))
    delivery_date: Mapped[date] = mapped_column(Date)
    supplier_delivery_ref: Mapped[str | None] = mapped_column(String(100))  # challan / DC no.
    vehicle_ref: Mapped[str | None] = mapped_column(String(50))
    notes: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), index=True)
    received_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    receipt_txn_id: Mapped[int | None] = mapped_column(ForeignKey("inventory_transactions.id"))
    cancelled_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    cancel_reason: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str | None] = mapped_column(String(100), unique=True)

    po: Mapped[PurchaseOrder] = relationship(lazy="joined")
    supplier: Mapped[Supplier] = relationship(lazy="joined")
    warehouse: Mapped[Warehouse] = relationship(lazy="joined")
    lines: Mapped[list["GoodsReceiptLine"]] = relationship(
        back_populates="receipt", lazy="selectin", order_by="GoodsReceiptLine.id"
    )
    inspection: Mapped["QualityInspection | None"] = relationship(
        back_populates="receipt", lazy="selectin", uselist=False
    )


class GoodsReceiptLine(Base):
    __tablename__ = "goods_receipt_lines"
    __table_args__ = (
        CheckConstraint("quantity_received > 0", name="received_positive"),
        CheckConstraint(
            "quantity_accepted IS NULL OR (quantity_accepted >= 0 AND quantity_rejected >= 0 "
            "AND quantity_accepted + quantity_rejected = quantity_received)",
            name="inspection_balances",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    receipt_id: Mapped[int] = mapped_column(ForeignKey("goods_receipts.id"), index=True)
    po_line_no: Mapped[int] = mapped_column(Integer)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"))
    batch_no: Mapped[str] = mapped_column(String(80), default="", server_default="")
    quantity_received: Mapped[Decimal] = mapped_column(QTY)
    quantity_accepted: Mapped[Decimal | None] = mapped_column(QTY)
    quantity_rejected: Mapped[Decimal | None] = mapped_column(QTY)
    rejection_reason: Mapped[str | None] = mapped_column(Text)

    receipt: Mapped[GoodsReceipt] = relationship(back_populates="lines")
    material: Mapped[Material] = relationship(lazy="joined")


class InspectionResult(StrEnum):
    ACCEPTED = "ACCEPTED"
    PARTIALLY_ACCEPTED = "PARTIALLY_ACCEPTED"
    REJECTED = "REJECTED"


class QualityInspection(Base):
    """One inspection per receipt; immutable once recorded."""

    __tablename__ = "quality_inspections"

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(
        String(20),
        unique=True,
        server_default=text("'QI-' || lpad(nextval('inspection_number_seq')::text, 6, '0')"),
    )
    receipt_id: Mapped[int] = mapped_column(ForeignKey("goods_receipts.id"), unique=True)
    result: Mapped[str] = mapped_column(String(20))
    notes: Mapped[str | None] = mapped_column(Text)
    checks: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    inspector_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    inspected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    release_txn_id: Mapped[int | None] = mapped_column(ForeignKey("inventory_transactions.id"))

    receipt: Mapped[GoodsReceipt] = relationship(back_populates="inspection")
    evidence: Mapped[list["InspectionEvidence"]] = relationship(
        lazy="selectin", order_by="InspectionEvidence.id"
    )


class InspectionEvidence(Base):
    __tablename__ = "inspection_evidence"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    inspection_id: Mapped[int] = mapped_column(ForeignKey("quality_inspections.id"), index=True)
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(120))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    storage_key: Mapped[str] = mapped_column(String(300))
    uploaded_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ---------------------------------------------------------------- replacement / refund
class CaseResolution(StrEnum):
    REPLACEMENT = "REPLACEMENT"
    REFUND = "REFUND"  # credit note instead of goods


class CaseStatus(StrEnum):
    AWAITING_SUPPLIER = "AWAITING_SUPPLIER"  # rejected; supplier commitment not recorded yet
    REPLACEMENT_PENDING = "REPLACEMENT_PENDING"
    REFUND_PENDING = "REFUND_PENDING"
    CLOSED = "CLOSED"


class ReplacementCase(Base):
    __tablename__ = "replacement_cases"
    __table_args__ = (CheckConstraint("quantity_rejected > 0", name="rejected_positive"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(
        String(20),
        unique=True,
        server_default=text("'RC-' || lpad(nextval('replacement_case_number_seq')::text, 6, '0')"),
    )
    po_id: Mapped[int] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    po_line_no: Mapped[int] = mapped_column(Integer)
    receipt_line_id: Mapped[int] = mapped_column(ForeignKey("goods_receipt_lines.id"))
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"), index=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"))
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"))
    batch_no: Mapped[str] = mapped_column(String(80), default="")
    quantity_rejected: Mapped[Decimal] = mapped_column(QTY)
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    resolution: Mapped[str | None] = mapped_column(String(15))
    quantity_promised: Mapped[Decimal | None] = mapped_column(QTY)
    deadline: Mapped[date | None] = mapped_column(Date, index=True)
    supplier_commitment: Mapped[str | None] = mapped_column(Text)
    quantity_replaced: Mapped[Decimal] = mapped_column(QTY, default=Decimal(0), server_default="0")
    quantity_returned: Mapped[Decimal] = mapped_column(QTY, default=Decimal(0), server_default="0")
    quantity_written_off: Mapped[Decimal] = mapped_column(
        QTY, default=Decimal(0), server_default="0"
    )  # not replaced → credit note + new requirement
    shortfall_requirement_id: Mapped[int | None] = mapped_column(
        ForeignKey("procurement_requirements.id")
    )
    status: Mapped[str] = mapped_column(String(25), index=True)
    last_reminder_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    escalated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    close_note: Mapped[str | None] = mapped_column(Text)
    row_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")

    po: Mapped[PurchaseOrder] = relationship(lazy="joined")
    supplier: Mapped[Supplier] = relationship(lazy="joined")
    material: Mapped[Material] = relationship(lazy="joined")
    events: Mapped[list["ReplacementCaseEvent"]] = relationship(
        lazy="selectin", order_by="ReplacementCaseEvent.id"
    )

    @property
    def quantity_outstanding(self) -> Decimal:
        return max(
            self.quantity_rejected - self.quantity_replaced - self.quantity_written_off, Decimal(0)
        )


class ReplacementCaseEvent(Base):
    """Case history (append-only): commitments, deadline extensions, receipts, closure."""

    __tablename__ = "replacement_case_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("replacement_cases.id"), index=True)
    event: Mapped[str] = mapped_column(String(30))
    data: Mapped[dict] = mapped_column(JSONB, default=dict)
    note: Mapped[str | None] = mapped_column(Text)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ---------------------------------------------------------------- invoices
class InvoiceStatus(StrEnum):
    RECEIVED = "RECEIVED"  # recorded; reconciliation computed on the fly
    APPROVED = "APPROVED"  # fully approved for payment
    PARTIALLY_APPROVED = "PARTIALLY_APPROVED"  # undisputed portion approved, rest on hold
    REJECTED = "REJECTED"


class PaymentStatus(StrEnum):
    UNPAID = "UNPAID"
    PARTIALLY_PAID = "PARTIALLY_PAID"
    PAID = "PAID"


class SupplierInvoice(Base):
    __tablename__ = "supplier_invoices"
    __table_args__ = (UniqueConstraint("supplier_id", "supplier_invoice_no"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(
        String(20),
        unique=True,
        server_default=text("'INV-' || lpad(nextval('invoice_number_seq')::text, 6, '0')"),
    )
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"), index=True)
    po_id: Mapped[int] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    supplier_invoice_no: Mapped[str] = mapped_column(String(60))
    invoice_date: Mapped[date] = mapped_column(Date)
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    freight: Mapped[Decimal] = mapped_column(MONEY, default=Decimal(0))
    stated_total: Mapped[Decimal] = mapped_column(MONEY)  # as printed on the invoice
    status: Mapped[str] = mapped_column(String(20), index=True)
    payment_status: Mapped[str] = mapped_column(String(20), default=PaymentStatus.UNPAID)
    approved_amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal(0))
    paid_amount: Mapped[Decimal] = mapped_column(MONEY, default=Decimal(0))
    notes: Mapped[str | None] = mapped_column(Text)
    attachment_key: Mapped[str | None] = mapped_column(String(300))
    attachment_name: Mapped[str | None] = mapped_column(String(255))
    attachment_sha256: Mapped[str | None] = mapped_column(String(64))
    recorded_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    rejected_reason: Mapped[str | None] = mapped_column(Text)
    row_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")

    supplier: Mapped[Supplier] = relationship(lazy="joined")
    po: Mapped[PurchaseOrder] = relationship(lazy="joined")
    lines: Mapped[list["SupplierInvoiceLine"]] = relationship(
        lazy="selectin", order_by="SupplierInvoiceLine.po_line_no"
    )


class SupplierInvoiceLine(Base):
    __tablename__ = "supplier_invoice_lines"
    __table_args__ = (
        UniqueConstraint("invoice_id", "po_line_no"),
        CheckConstraint("quantity > 0", name="qty_positive"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("supplier_invoices.id"), index=True)
    po_line_no: Mapped[int] = mapped_column(Integer)
    quantity: Mapped[Decimal] = mapped_column(QTY)
    unit_price: Mapped[Decimal] = mapped_column(PRICE)
    tax_percent: Mapped[Decimal] = mapped_column(PCT)


class InvoiceApproval(Base):
    """Each approval of an (incremental) undisputed amount, with the reconciliation it was based
    on. Append-only."""

    __tablename__ = "invoice_approvals"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("supplier_invoices.id"), index=True)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    held_amount: Mapped[Decimal] = mapped_column(MONEY)
    reconciliation: Mapped[dict] = mapped_column(JSONB)
    note: Mapped[str | None] = mapped_column(Text)
    approved_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class InvoicePayment(Base):
    """Payment records (append-only). Payment is tracked separately from procurement status."""

    __tablename__ = "invoice_payments"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("supplier_invoices.id"), index=True)
    amount: Mapped[Decimal] = mapped_column(MONEY)
    paid_on: Mapped[date] = mapped_column(Date)
    reference: Mapped[str] = mapped_column(String(100))
    recorded_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class CreditNoteStatus(StrEnum):
    REQUESTED = "REQUESTED"
    RECEIVED = "RECEIVED"  # supplier's credit note recorded, amount differs → needs follow-up
    VERIFIED = "VERIFIED"  # matches the requested amount
    CANCELLED = "CANCELLED"


class CreditNote(Base):
    __tablename__ = "supplier_credit_notes"
    __table_args__ = (
        Index(
            "uq_supplier_credit_note_no",
            "supplier_id",
            "supplier_credit_note_no",
            unique=True,
            postgresql_where=text("supplier_credit_note_no IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(
        String(20),
        unique=True,
        server_default=text("'CN-' || lpad(nextval('credit_note_number_seq')::text, 6, '0')"),
    )
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"), index=True)
    po_id: Mapped[int] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("supplier_invoices.id"), index=True)
    replacement_case_id: Mapped[int | None] = mapped_column(ForeignKey("replacement_cases.id"))
    po_line_no: Mapped[int] = mapped_column(Integer)
    quantity: Mapped[Decimal] = mapped_column(QTY)
    unit_price: Mapped[Decimal] = mapped_column(PRICE)
    tax_percent: Mapped[Decimal] = mapped_column(PCT)
    amount_requested: Mapped[Decimal] = mapped_column(MONEY)
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(15), index=True)
    supplier_credit_note_no: Mapped[str | None] = mapped_column(String(60))
    credit_note_date: Mapped[date | None] = mapped_column(Date)
    amount_received: Mapped[Decimal | None] = mapped_column(MONEY)
    requested_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    recorded_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    supplier: Mapped[Supplier] = relationship(lazy="joined")
