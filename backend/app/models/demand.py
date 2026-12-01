"""Demand side (FR-03/04/05): requisitions, reservations, shortages, procurement requirements."""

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
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.identity import User
from app.models.inventory import QTY
from app.models.material import Material
from app.models.org import Facility, Warehouse

requisition_number_seq = Sequence("requisition_number_seq", metadata=Base.metadata)
shortage_number_seq = Sequence("shortage_number_seq", metadata=Base.metadata)
requirement_number_seq = Sequence("requirement_number_seq", metadata=Base.metadata)


class Priority(StrEnum):
    LOW = "LOW"
    NORMAL = "NORMAL"
    HIGH = "HIGH"
    URGENT = "URGENT"


PRIORITY_RANK = {Priority.URGENT: 0, Priority.HIGH: 1, Priority.NORMAL: 2, Priority.LOW: 3}


class RequisitionStatus(StrEnum):
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"  # open for reservation / issue
    PARTIALLY_ISSUED = "PARTIALLY_ISSUED"
    ISSUED = "ISSUED"  # fully issued (terminal)
    CLOSED = "CLOSED"  # closed short by requester/warehouse (terminal)
    REJECTED = "REJECTED"  # terminal
    CANCELLED = "CANCELLED"  # terminal


OPEN_REQUISITION_STATUSES = (
    RequisitionStatus.APPROVED.value,
    RequisitionStatus.PARTIALLY_ISSUED.value,
)


class FulfilmentPreference(StrEnum):
    PARTIAL_ALLOWED = "PARTIAL_ALLOWED"  # issue whatever is reserved now
    WAIT_FOR_FULL = "WAIT_FOR_FULL"  # issue only when the full remaining quantity is reserved


class MaterialRequisition(Base):
    __tablename__ = "material_requisitions"
    __table_args__ = (
        CheckConstraint("quantity_requested > 0", name="qty_positive"),
        CheckConstraint(
            "quantity_issued >= 0 AND quantity_issued <= quantity_requested", name="issued_range"
        ),
        CheckConstraint(
            "status <> 'APPROVED' OR approved_at IS NOT NULL", name="approved_has_timestamp"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(
        String(20),
        unique=True,
        server_default=text("'MR-' || lpad(nextval('requisition_number_seq')::text, 6, '0')"),
    )
    facility_id: Mapped[int] = mapped_column(ForeignKey("facilities.id"), index=True)
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"), index=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"), index=True)
    specification: Mapped[str | None] = mapped_column(Text)
    quantity_requested: Mapped[Decimal] = mapped_column(QTY)
    quantity_issued: Mapped[Decimal] = mapped_column(QTY, default=Decimal(0), server_default="0")
    required_by: Mapped[date] = mapped_column(Date)
    priority: Mapped[str] = mapped_column(String(10), default=Priority.NORMAL)
    fulfilment_preference: Mapped[str] = mapped_column(
        String(20), default=FulfilmentPreference.PARTIAL_ALLOWED
    )
    remarks: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), index=True)
    requested_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    approved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approval_note: Mapped[str | None] = mapped_column(Text)
    closed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    close_reason: Mapped[str | None] = mapped_column(Text)
    row_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")

    material: Mapped[Material] = relationship(lazy="joined")
    facility: Mapped[Facility] = relationship(lazy="joined")
    warehouse: Mapped[Warehouse] = relationship(lazy="joined")
    requested_by: Mapped[User] = relationship(lazy="joined", foreign_keys=[requested_by_id])
    reservation: Mapped["StockReservation | None"] = relationship(
        back_populates="requisition", lazy="selectin", uselist=False
    )
    shortage: Mapped["ShortageTicket | None"] = relationship(
        back_populates="requisition", lazy="selectin", uselist=False
    )


class StockReservation(Base):
    """Usable stock earmarked for one requisition in its fulfilling warehouse (FR-04).
    Open quantity = reserved - issued - released. Available stock = USABLE on hand - open."""

    __tablename__ = "stock_reservations"
    __table_args__ = (
        CheckConstraint(
            "quantity_reserved >= 0 AND quantity_issued >= 0 AND quantity_released >= 0",
            name="nonneg",
        ),
        CheckConstraint(
            "quantity_issued + quantity_released <= quantity_reserved", name="consumed_le_reserved"
        ),
        Index("ix_reservation_mw", "material_id", "warehouse_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    requisition_id: Mapped[int] = mapped_column(ForeignKey("material_requisitions.id"), unique=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"))
    warehouse_id: Mapped[int] = mapped_column(ForeignKey("warehouses.id"))
    quantity_reserved: Mapped[Decimal] = mapped_column(QTY, default=Decimal(0))
    quantity_issued: Mapped[Decimal] = mapped_column(QTY, default=Decimal(0))
    quantity_released: Mapped[Decimal] = mapped_column(QTY, default=Decimal(0))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    requisition: Mapped[MaterialRequisition] = relationship(back_populates="reservation")

    @property
    def open_quantity(self) -> Decimal:
        return self.quantity_reserved - self.quantity_issued - self.quantity_released


class ShortageStatus(StrEnum):
    OPEN = "OPEN"
    RESOLVED = "RESOLVED"  # covered from stock (no procurement needed any more)
    CANCELLED = "CANCELLED"  # requisition cancelled/closed


class ShortageTicket(Base):
    """One per requisition. `quantity_short` is kept live (requested - issued - reserved)."""

    __tablename__ = "shortage_tickets"
    __table_args__ = (CheckConstraint("quantity_short >= 0", name="nonneg"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(
        String(20),
        unique=True,
        server_default=text("'SH-' || lpad(nextval('shortage_number_seq')::text, 6, '0')"),
    )
    requisition_id: Mapped[int] = mapped_column(ForeignKey("material_requisitions.id"), unique=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"), index=True)
    facility_id: Mapped[int] = mapped_column(ForeignKey("facilities.id"))
    quantity_requested: Mapped[Decimal] = mapped_column(QTY)
    available_at_creation: Mapped[Decimal] = mapped_column(QTY)
    initial_shortage: Mapped[Decimal] = mapped_column(QTY)
    quantity_short: Mapped[Decimal] = mapped_column(QTY)
    status: Mapped[str] = mapped_column(String(20), default=ShortageStatus.OPEN, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    requisition: Mapped[MaterialRequisition] = relationship(back_populates="shortage")
    material: Mapped[Material] = relationship(lazy="joined")
    requirement_line: Mapped["ProcurementRequirementLine | None"] = relationship(
        back_populates="shortage", lazy="selectin", uselist=False
    )


class RequirementStatus(StrEnum):
    COLLECTING = "COLLECTING"  # demand collection window open; new shortages join automatically
    FINALISED = "FINALISED"  # window closed; ready for RFQ
    RFQ_IN_PROGRESS = "RFQ_IN_PROGRESS"
    ORDERED = "ORDERED"  # purchase confirmed (Phase 3) — never altered; new demand → new PRQ
    FULFILLED = "FULFILLED"  # every PO closed: quantities accepted or exceptions recorded
    CANCELLED = "CANCELLED"


class RequirementKind(StrEnum):
    DEMAND = "DEMAND"  # consolidated from shortage tickets (FR-05)
    SHORTFALL = "SHORTFALL"  # supplier could not replace / deliver: linked re-procurement (FR-13)


UNCONFIRMED_REQUIREMENT_STATUSES = (
    RequirementStatus.COLLECTING.value,
    RequirementStatus.FINALISED.value,
    RequirementStatus.RFQ_IN_PROGRESS.value,
)


class ProcurementRequirement(Base):
    """Consolidated demand for one material (FR-05)."""

    __tablename__ = "procurement_requirements"
    __table_args__ = (
        # Never two unconfirmed requirements for the same material → no duplicate procurement.
        Index(
            "uq_requirement_active_material",
            "material_id",
            unique=True,
            postgresql_where=text(
                "status IN ('COLLECTING', 'FINALISED', 'RFQ_IN_PROGRESS') AND kind = 'DEMAND'"
            ),
        ),
        CheckConstraint(
            "adjusted_quantity IS NULL OR adjusted_quantity >= 0", name="adjusted_nonneg"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(
        String(20),
        unique=True,
        server_default=text("'PRQ-' || lpad(nextval('requirement_number_seq')::text, 6, '0')"),
    )
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"), index=True)
    status: Mapped[str] = mapped_column(String(20), index=True)
    kind: Mapped[str] = mapped_column(
        String(10), default=RequirementKind.DEMAND, server_default="DEMAND"
    )
    window_opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    window_closes_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    finalised_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finalised_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    adjusted_quantity: Mapped[Decimal | None] = mapped_column(QTY)
    adjustment_reason: Mapped[str | None] = mapped_column(Text)
    parent_requirement_id: Mapped[int | None] = mapped_column(
        ForeignKey("procurement_requirements.id")
    )
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    cancel_reason: Mapped[str | None] = mapped_column(Text)

    material: Mapped[Material] = relationship(lazy="joined")
    # Loaded on access (lists that need it use selectinload); see docs/decisions.md D58.
    lines: Mapped[list["ProcurementRequirementLine"]] = relationship(
        back_populates="requirement", order_by="ProcurementRequirementLine.id"
    )

    @property
    def shortage_quantity(self) -> Decimal:
        return sum(
            (ln.shortage.quantity_short for ln in self.lines if ln.is_active),
            Decimal(0),
        )

    @property
    def procurement_quantity(self) -> Decimal:
        return (
            self.adjusted_quantity if self.adjusted_quantity is not None else self.shortage_quantity
        )


class ProcurementRequirementLine(Base):
    """Links a requirement to every originating requisition (via its shortage ticket)."""

    __tablename__ = "procurement_requirement_lines"
    __table_args__ = (
        Index(
            "uq_requirement_line_active_shortage",
            "shortage_ticket_id",
            unique=True,
            postgresql_where=text("removed_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    requirement_id: Mapped[int] = mapped_column(
        ForeignKey("procurement_requirements.id"), index=True
    )
    shortage_ticket_id: Mapped[int] = mapped_column(ForeignKey("shortage_tickets.id"))
    requisition_id: Mapped[int] = mapped_column(ForeignKey("material_requisitions.id"))
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    added_in_version: Mapped[int] = mapped_column(Integer)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    requirement: Mapped[ProcurementRequirement] = relationship(back_populates="lines")
    shortage: Mapped[ShortageTicket] = relationship(
        back_populates="requirement_line", lazy="joined"
    )

    @property
    def is_active(self) -> bool:
        return self.removed_at is None


class ProcurementRequirementVersion(Base):
    """Immutable snapshot taken at every material change of a requirement. Append-only."""

    __tablename__ = "procurement_requirement_versions"
    __table_args__ = (Index("uq_requirement_version", "requirement_id", "version", unique=True),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    requirement_id: Mapped[int] = mapped_column(ForeignKey("procurement_requirements.id"))
    version: Mapped[int] = mapped_column(Integer)
    event: Mapped[str] = mapped_column(String(40))
    snapshot: Mapped[dict] = mapped_column(JSONB)
    reason: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
