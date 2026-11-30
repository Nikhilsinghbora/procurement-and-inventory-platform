"""Quotations, AI recommendations, purchase approvals and purchase orders (FR-08 … FR-11).

Integrity rules carried by the schema:
* Quotation values are only trusted after a human validates them (status VALIDATED).
* Recommendations and approval decisions are append-only history.
* A purchase order's commercial terms live in append-only *revisions* (header + items). The PO row
  itself only tracks workflow status, so confirmed terms cannot be edited in place — a change is a
  formally approved amendment that adds a new revision.
"""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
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
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.demand import ProcurementRequirement
from app.models.inventory import QTY
from app.models.material import Material
from app.models.rfq import CommunicationAttachment, Rfq
from app.models.supplier import Supplier

MONEY = Numeric(18, 2)
PRICE = Numeric(18, 4)
PCT = Numeric(7, 3)

quotation_number_seq = Sequence("quotation_number_seq", metadata=Base.metadata)
proposal_number_seq = Sequence("proposal_number_seq", metadata=Base.metadata)
po_number_seq = Sequence("po_number_seq", metadata=Base.metadata)


# ---------------------------------------------------------------- quotations
class QuotationStatus(StrEnum):
    EXTRACTING = "EXTRACTING"  # AI extraction running in the background
    NEEDS_REVIEW = "NEEDS_REVIEW"  # extracted / entered, awaiting human validation
    VALIDATED = "VALIDATED"  # human-checked; usable for comparison and purchase
    SUPERSEDED = "SUPERSEDED"  # replaced by a newer validated revision from the same supplier
    REJECTED = "REJECTED"


class ExtractionMethod(StrEnum):
    AI = "AI"
    MANUAL = "MANUAL"


class Quotation(Base):
    __tablename__ = "quotations"

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(
        String(20),
        unique=True,
        server_default=text("'QT-' || lpad(nextval('quotation_number_seq')::text, 6, '0')"),
    )
    requirement_id: Mapped[int] = mapped_column(
        ForeignKey("procurement_requirements.id"), index=True
    )
    rfq_id: Mapped[int | None] = mapped_column(ForeignKey("rfqs.id"), index=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"), index=True)
    communication_id: Mapped[int | None] = mapped_column(ForeignKey("supplier_communications.id"))
    revision_of_id: Mapped[int | None] = mapped_column(ForeignKey("quotations.id"))
    revision_no: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(20), index=True)
    # Quoted terms (header)
    supplier_reference: Mapped[str | None] = mapped_column(String(100))
    quote_date: Mapped[date | None] = mapped_column(Date)
    valid_until: Mapped[date | None] = mapped_column(Date)
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    payment_terms: Mapped[str | None] = mapped_column(String(200))
    payment_days: Mapped[int | None] = mapped_column(Integer)
    delivery_days: Mapped[int | None] = mapped_column(Integer)
    delivery_date: Mapped[date | None] = mapped_column(Date)
    freight: Mapped[Decimal | None] = mapped_column(MONEY)
    quality_compliance: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    declined: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Received after the purchase for this requirement was confirmed: recorded, never applied.
    after_confirmation: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # Extraction provenance
    extraction_method: Mapped[str] = mapped_column(String(10))
    extraction_model: Mapped[str | None] = mapped_column(String(80))
    extraction_error: Mapped[str | None] = mapped_column(Text)
    extraction: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    flags: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    # Workflow
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    validated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    validated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    validation_note: Mapped[str | None] = mapped_column(Text)
    rejected_reason: Mapped[str | None] = mapped_column(Text)
    row_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")

    requirement: Mapped[ProcurementRequirement] = relationship(lazy="joined")
    rfq: Mapped[Rfq | None] = relationship(lazy="joined")
    supplier: Mapped[Supplier] = relationship(lazy="joined")
    items: Mapped[list["QuotationItem"]] = relationship(
        back_populates="quotation",
        lazy="selectin",
        order_by="QuotationItem.line_no",
        cascade="all, delete-orphan",
    )
    documents: Mapped[list["QuotationDocument"]] = relationship(
        lazy="selectin", order_by="QuotationDocument.id"
    )


class QuotationItem(Base):
    __tablename__ = "quotation_items"
    __table_args__ = (
        UniqueConstraint("quotation_id", "line_no"),
        CheckConstraint("quantity_offered IS NULL OR quantity_offered >= 0", name="qty_nonneg"),
        CheckConstraint("unit_price IS NULL OR unit_price >= 0", name="price_nonneg"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    quotation_id: Mapped[int] = mapped_column(ForeignKey("quotations.id"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    material_id: Mapped[int | None] = mapped_column(ForeignKey("materials.id"))
    description: Mapped[str | None] = mapped_column(Text)
    specification_offered: Mapped[str | None] = mapped_column(Text)
    uom: Mapped[str | None] = mapped_column(String(20))
    quantity_offered: Mapped[Decimal | None] = mapped_column(QTY)
    unit_price: Mapped[Decimal | None] = mapped_column(PRICE)
    tax_percent: Mapped[Decimal | None] = mapped_column(PCT)
    quoted_line_total: Mapped[Decimal | None] = mapped_column(MONEY)  # as printed by supplier
    moq: Mapped[Decimal | None] = mapped_column(QTY)
    delivery_days: Mapped[int | None] = mapped_column(Integer)
    complies_with_spec: Mapped[bool | None] = mapped_column(Boolean)
    deviation_note: Mapped[str | None] = mapped_column(Text)

    quotation: Mapped[Quotation] = relationship(back_populates="items")
    material: Mapped[Material | None] = relationship(lazy="joined")


class QuotationDocument(Base):
    """Links a quotation to the original, unchanged supplier file(s) it was read from."""

    __tablename__ = "quotation_documents"
    __table_args__ = (UniqueConstraint("quotation_id", "attachment_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    quotation_id: Mapped[int] = mapped_column(ForeignKey("quotations.id"), index=True)
    attachment_id: Mapped[int] = mapped_column(ForeignKey("communication_attachments.id"))

    attachment: Mapped[CommunicationAttachment] = relationship(lazy="joined")


# ---------------------------------------------------------------- recommendations
class PurchaseRecommendation(Base):
    """Immutable decision-support record: deterministic scoring + (optional) AI explanation."""

    __tablename__ = "purchase_recommendations"

    id: Mapped[int] = mapped_column(primary_key=True)
    requirement_id: Mapped[int] = mapped_column(
        ForeignKey("procurement_requirements.id"), index=True
    )
    requirement_version: Mapped[int] = mapped_column(Integer)
    quantity_needed: Mapped[Decimal] = mapped_column(QTY)
    scenario: Mapped[str] = mapped_column(String(20))
    scenario_reasons: Mapped[list] = mapped_column(JSONB, default=list)
    weights: Mapped[dict] = mapped_column(JSONB)
    candidates: Mapped[list] = mapped_column(JSONB)  # per quotation line: facts + criterion scores
    options: Mapped[list] = mapped_column(JSONB)  # allocations, ranked
    recommended_option: Mapped[int | None] = mapped_column(Integer)
    risks: Mapped[list] = mapped_column(JSONB, default=list)
    missing_information: Mapped[list] = mapped_column(JSONB, default=list)
    explanation: Mapped[dict] = mapped_column(JSONB, default=dict)
    explanation_source: Mapped[str] = mapped_column(String(10))  # AI | TEMPLATE
    ai_model: Mapped[str | None] = mapped_column(String(80))
    ai_note: Mapped[str | None] = mapped_column(Text)  # why AI text was not used, if so
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ---------------------------------------------------------------- proposals & approvals
class ProposalStatus(StrEnum):
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    WITHDRAWN = "WITHDRAWN"


class PurchaseProposal(Base):
    """The supplier allocation chosen by procurement and submitted for approval (FR-10/11)."""

    __tablename__ = "purchase_proposals"
    __table_args__ = (
        Index(
            "uq_one_pending_proposal_per_requirement",
            "requirement_id",
            unique=True,
            postgresql_where=text("status = 'PENDING_APPROVAL'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(
        String(20),
        unique=True,
        server_default=text("'PP-' || lpad(nextval('proposal_number_seq')::text, 6, '0')"),
    )
    requirement_id: Mapped[int] = mapped_column(
        ForeignKey("procurement_requirements.id"), index=True
    )
    requirement_quantity: Mapped[Decimal] = mapped_column(QTY)
    allocated_quantity: Mapped[Decimal] = mapped_column(QTY)
    shortfall_reason: Mapped[str | None] = mapped_column(Text)
    recommendation_id: Mapped[int | None] = mapped_column(ForeignKey("purchase_recommendations.id"))
    recommended_option: Mapped[int | None] = mapped_column(Integer)
    follows_recommendation: Mapped[bool | None] = mapped_column(Boolean)
    override_note: Mapped[str | None] = mapped_column(Text)
    total_value: Mapped[Decimal] = mapped_column(MONEY)
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    required_level: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), index=True)
    submitted_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    submitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    note: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    withdrawn_reason: Mapped[str | None] = mapped_column(Text)

    requirement: Mapped[ProcurementRequirement] = relationship(lazy="joined")
    lines: Mapped[list["PurchaseProposalLine"]] = relationship(
        lazy="selectin", order_by="PurchaseProposalLine.id"
    )
    approvals: Mapped[list["PurchaseApproval"]] = relationship(
        lazy="selectin", order_by="PurchaseApproval.id"
    )


class PurchaseProposalLine(Base):
    __tablename__ = "purchase_proposal_lines"
    __table_args__ = (CheckConstraint("quantity > 0", name="qty_positive"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    proposal_id: Mapped[int] = mapped_column(ForeignKey("purchase_proposals.id"), index=True)
    quotation_id: Mapped[int] = mapped_column(ForeignKey("quotations.id"))
    quotation_item_id: Mapped[int] = mapped_column(ForeignKey("quotation_items.id"))
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"))
    quantity: Mapped[Decimal] = mapped_column(QTY)
    unit_price: Mapped[Decimal] = mapped_column(PRICE)
    tax_percent: Mapped[Decimal] = mapped_column(PCT)
    value: Mapped[Decimal] = mapped_column(MONEY)  # incl. tax, excl. freight

    supplier: Mapped[Supplier] = relationship(lazy="joined")
    quotation: Mapped[Quotation] = relationship(lazy="joined")


class ApprovalDecision(StrEnum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class PurchaseApproval(Base):
    """Approval history (append-only). Covers both purchase proposals and PO amendments."""

    __tablename__ = "purchase_approvals"
    __table_args__ = (
        CheckConstraint(
            "(proposal_id IS NULL) <> (amendment_id IS NULL)", name="exactly_one_subject"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    proposal_id: Mapped[int | None] = mapped_column(ForeignKey("purchase_proposals.id"), index=True)
    amendment_id: Mapped[int | None] = mapped_column(
        ForeignKey("purchase_order_amendments.id"), index=True
    )
    approver_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    approver_level: Mapped[int] = mapped_column(Integer)
    required_level: Mapped[int] = mapped_column(Integer)
    value: Mapped[Decimal] = mapped_column(MONEY)
    decision: Mapped[str] = mapped_column(String(10))
    note: Mapped[str | None] = mapped_column(Text)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# ---------------------------------------------------------------- purchase orders
class PoStatus(StrEnum):
    ISSUED = "ISSUED"  # approved and generated; terms locked; not yet sent to supplier
    SENT = "SENT"  # communicated to the supplier
    PARTIALLY_RECEIVED = "PARTIALLY_RECEIVED"
    RECEIVED = "RECEIVED"  # full ordered quantity physically received; may await QC/replacement
    CLOSED = "CLOSED"  # all quantities accepted, or the gap closed by an authorised exception
    CANCELLED = "CANCELLED"


OPEN_PO_STATUSES = (
    PoStatus.ISSUED.value,
    PoStatus.SENT.value,
    PoStatus.PARTIALLY_RECEIVED.value,
    PoStatus.RECEIVED.value,
)


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(
        String(20),
        unique=True,
        server_default=text("'PO-' || lpad(nextval('po_number_seq')::text, 6, '0')"),
    )
    proposal_id: Mapped[int] = mapped_column(ForeignKey("purchase_proposals.id"), index=True)
    requirement_id: Mapped[int] = mapped_column(
        ForeignKey("procurement_requirements.id"), index=True
    )
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"), index=True)
    status: Mapped[str] = mapped_column(String(20), index=True)
    current_revision: Mapped[int] = mapped_column(Integer, default=1)
    send_channel: Mapped[str | None] = mapped_column(String(20))
    send_status: Mapped[str | None] = mapped_column(String(20))
    send_error: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))  # the approver
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    cancelled_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_reason: Mapped[str | None] = mapped_column(Text)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    close_reason: Mapped[str | None] = mapped_column(Text)
    short_closed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    overdue_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    supplier: Mapped[Supplier] = relationship(lazy="joined")
    requirement: Mapped[ProcurementRequirement] = relationship(lazy="joined")
    revisions: Mapped[list["PurchaseOrderRevision"]] = relationship(
        lazy="selectin", order_by="PurchaseOrderRevision.revision"
    )

    @property
    def current(self) -> "PurchaseOrderRevision":
        return next(r for r in self.revisions if r.revision == self.current_revision)


class PurchaseOrderRevision(Base):
    """Locked commercial terms. Append-only (DB trigger): revision 1 is the approved purchase;
    later revisions only come from approved amendments."""

    __tablename__ = "purchase_order_revisions"
    __table_args__ = (UniqueConstraint("po_id", "revision"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    po_id: Mapped[int] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    revision: Mapped[int] = mapped_column(Integer)
    quotation_id: Mapped[int] = mapped_column(ForeignKey("quotations.id"))
    currency: Mapped[str] = mapped_column(String(3))
    payment_terms: Mapped[str | None] = mapped_column(String(200))
    delivery_date: Mapped[date | None] = mapped_column(Date)
    delivery_location: Mapped[str | None] = mapped_column(Text)
    subtotal: Mapped[Decimal] = mapped_column(MONEY)
    tax_total: Mapped[Decimal] = mapped_column(MONEY)
    freight: Mapped[Decimal] = mapped_column(MONEY)
    total: Mapped[Decimal] = mapped_column(MONEY)
    terms_hash: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str | None] = mapped_column(Text)
    amendment_id: Mapped[int | None] = mapped_column(ForeignKey("purchase_order_amendments.id"))
    created_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    items: Mapped[list["PurchaseOrderItem"]] = relationship(
        lazy="selectin", order_by="PurchaseOrderItem.line_no"
    )


class PurchaseOrderItem(Base):
    __tablename__ = "purchase_order_items"
    __table_args__ = (
        UniqueConstraint("revision_id", "line_no"),
        CheckConstraint("quantity > 0", name="qty_positive"),
        CheckConstraint("unit_price >= 0", name="price_nonneg"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    revision_id: Mapped[int] = mapped_column(ForeignKey("purchase_order_revisions.id"), index=True)
    po_id: Mapped[int] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"))
    description: Mapped[str | None] = mapped_column(Text)
    uom: Mapped[str] = mapped_column(String(20))
    quantity: Mapped[Decimal] = mapped_column(QTY)
    unit_price: Mapped[Decimal] = mapped_column(PRICE)
    tax_percent: Mapped[Decimal] = mapped_column(PCT)
    line_subtotal: Mapped[Decimal] = mapped_column(MONEY)
    line_tax: Mapped[Decimal] = mapped_column(MONEY)
    quotation_item_id: Mapped[int | None] = mapped_column(ForeignKey("quotation_items.id"))

    material: Mapped[Material] = relationship(lazy="joined")


class AmendmentStatus(StrEnum):
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    WITHDRAWN = "WITHDRAWN"


class PurchaseOrderAmendment(Base):
    """A mutually agreed post-confirmation change. Takes effect only after authorised approval."""

    __tablename__ = "purchase_order_amendments"
    __table_args__ = (
        Index(
            "uq_one_pending_amendment_per_po",
            "po_id",
            unique=True,
            postgresql_where=text("status = 'PENDING_APPROVAL'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    po_id: Mapped[int] = mapped_column(ForeignKey("purchase_orders.id"), index=True)
    base_revision: Mapped[int] = mapped_column(Integer)
    proposed: Mapped[dict] = mapped_column(JSONB)  # new terms + items
    old_total: Mapped[Decimal] = mapped_column(MONEY)
    new_total: Mapped[Decimal] = mapped_column(MONEY)
    reason: Mapped[str] = mapped_column(Text)
    supplier_agreement_ref: Mapped[str] = mapped_column(Text)
    required_level: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), index=True)
    requested_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    po: Mapped[PurchaseOrder] = relationship(lazy="joined")
    approvals: Mapped[list[PurchaseApproval]] = relationship(
        lazy="selectin", order_by="PurchaseApproval.id"
    )
