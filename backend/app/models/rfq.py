"""RFQs and centralised supplier communication (FR-07)."""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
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
from app.models.demand import ProcurementRequirement
from app.models.inventory import QTY
from app.models.material import Material
from app.models.supplier import Supplier, SupplierContact

rfq_number_seq = Sequence("rfq_number_seq", metadata=Base.metadata)


class RfqStatus(StrEnum):
    DRAFT = "DRAFT"
    SENT = "SENT"
    CLOSED = "CLOSED"  # responses collected; no more expected
    SUPERSEDED = "SUPERSEDED"  # replaced by a revised RFQ
    CANCELLED = "CANCELLED"


class SendStatus(StrEnum):
    PENDING = "PENDING"  # not dispatched yet
    QUEUED = "QUEUED"  # handed to the background sender
    SENT = "SENT"
    FAILED = "FAILED"
    MANUAL = "MANUAL"  # channel without an integration: employee sends and confirms


class ResponseStatus(StrEnum):
    AWAITING = "AWAITING"
    RESPONDED = "RESPONDED"
    DECLINED = "DECLINED"
    NO_RESPONSE = "NO_RESPONSE"


class Rfq(Base):
    __tablename__ = "rfqs"
    __table_args__ = (CheckConstraint("quantity > 0", name="qty_positive"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    number: Mapped[str] = mapped_column(
        String(20),
        unique=True,
        server_default=text("'RFQ-' || lpad(nextval('rfq_number_seq')::text, 6, '0')"),
    )
    requirement_id: Mapped[int] = mapped_column(
        ForeignKey("procurement_requirements.id"), index=True
    )
    requirement_version: Mapped[int] = mapped_column(Integer)
    revision_of_id: Mapped[int | None] = mapped_column(ForeignKey("rfqs.id"), unique=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"))
    quantity: Mapped[Decimal] = mapped_column(QTY)
    specification: Mapped[str | None] = mapped_column(Text)
    delivery_location: Mapped[str | None] = mapped_column(Text)
    required_by: Mapped[date | None] = mapped_column(Date)
    response_due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default=RfqStatus.DRAFT, index=True)
    created_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    requirement: Mapped[ProcurementRequirement] = relationship(lazy="joined")
    material: Mapped[Material] = relationship(lazy="joined")
    recipients: Mapped[list["RfqRecipient"]] = relationship(
        back_populates="rfq", lazy="selectin", order_by="RfqRecipient.id"
    )


class RfqRecipient(Base):
    __tablename__ = "rfq_recipients"
    __table_args__ = (UniqueConstraint("rfq_id", "supplier_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    rfq_id: Mapped[int] = mapped_column(ForeignKey("rfqs.id"), index=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"), index=True)
    contact_id: Mapped[int | None] = mapped_column(ForeignKey("supplier_contacts.id"))
    channel: Mapped[str] = mapped_column(String(20))
    send_status: Mapped[str] = mapped_column(String(20), default=SendStatus.PENDING)
    send_error: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    follow_up_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    reminder_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_reminder_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    response_status: Mapped[str] = mapped_column(String(20), default=ResponseStatus.AWAITING)
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    rfq: Mapped[Rfq] = relationship(back_populates="recipients")
    supplier: Mapped[Supplier] = relationship(lazy="joined")
    contact: Mapped[SupplierContact | None] = relationship(lazy="joined")


class Direction(StrEnum):
    OUTBOUND = "OUTBOUND"
    INBOUND = "INBOUND"


class CommKind(StrEnum):
    RFQ = "RFQ"
    REMINDER = "REMINDER"
    RESPONSE = "RESPONSE"
    CLARIFICATION = "CLARIFICATION"
    CALL_NOTE = "CALL_NOTE"
    PURCHASE_ORDER = "PURCHASE_ORDER"
    OTHER = "OTHER"


class IdentityStatus(StrEnum):
    MATCHED = "MATCHED"  # sender matched a VERIFIED supplier contact
    UNVERIFIED_CONTACT = "UNVERIFIED_CONTACT"  # matched a contact that is not verified yet
    UNKNOWN = "UNKNOWN"  # no matching contact
    HUMAN_VERIFIED = "HUMAN_VERIFIED"  # an authorised employee confirmed the supplier
    REJECTED = "REJECTED"  # confirmed NOT to be from a supplier
    INTERNAL = "INTERNAL"  # outbound / recorded by an employee


NEEDS_VERIFICATION = (IdentityStatus.UNVERIFIED_CONTACT.value, IdentityStatus.UNKNOWN.value)


class SupplierCommunication(Base):
    """Every message to/from a supplier on any channel, in one timeline."""

    __tablename__ = "supplier_communications"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    supplier_id: Mapped[int | None] = mapped_column(ForeignKey("suppliers.id"), index=True)
    contact_id: Mapped[int | None] = mapped_column(ForeignKey("supplier_contacts.id"))
    rfq_id: Mapped[int | None] = mapped_column(ForeignKey("rfqs.id"), index=True)
    direction: Mapped[str] = mapped_column(String(10))
    channel: Mapped[str] = mapped_column(String(20))
    kind: Mapped[str] = mapped_column(String(20))
    sender: Mapped[str | None] = mapped_column(String(254))  # raw address / number as received
    recipient: Mapped[str | None] = mapped_column(String(254))
    subject: Mapped[str | None] = mapped_column(String(300))
    body: Mapped[str | None] = mapped_column(Text)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    identity_status: Mapped[str] = mapped_column(String(25), index=True)
    identity_note: Mapped[str | None] = mapped_column(Text)
    verified_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    external_message_id: Mapped[str | None] = mapped_column(String(200), unique=True)
    recorded_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    extra: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")

    supplier: Mapped[Supplier | None] = relationship(lazy="joined")
    attachments: Mapped[list["CommunicationAttachment"]] = relationship(
        lazy="selectin", order_by="CommunicationAttachment.id"
    )


class CommunicationAttachment(Base):
    """Original supplier documents are preserved unchanged (TRD 6.6); content is in object
    storage, addressed by its SHA-256."""

    __tablename__ = "communication_attachments"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    communication_id: Mapped[int] = mapped_column(
        ForeignKey("supplier_communications.id"), index=True
    )
    filename: Mapped[str] = mapped_column(String(255))
    content_type: Mapped[str] = mapped_column(String(120))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    storage_key: Mapped[str] = mapped_column(String(300))
    uploaded_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
