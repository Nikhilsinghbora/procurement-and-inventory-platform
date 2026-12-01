"""Supplier master (FR-06)."""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    Boolean,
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
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.inventory import QTY
from app.models.material import Material

supplier_code_seq = Sequence("supplier_code_seq", metadata=Base.metadata)


class SupplierStatus(StrEnum):
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"
    BLOCKED = "BLOCKED"


class Channel(StrEnum):
    EMAIL = "EMAIL"
    WHATSAPP = "WHATSAPP"
    PHONE = "PHONE"
    PORTAL = "PORTAL"


class ContactVerification(StrEnum):
    UNVERIFIED = "UNVERIFIED"
    VERIFIED = "VERIFIED"
    REJECTED = "REJECTED"


class Supplier(Base):
    __tablename__ = "suppliers"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(
        String(30),
        unique=True,
        server_default=text("'SUP-' || lpad(nextval('supplier_code_seq')::text, 4, '0')"),
    )
    legal_name: Mapped[str] = mapped_column(String(200), index=True)
    trade_name: Mapped[str | None] = mapped_column(String(200))
    gstin: Mapped[str | None] = mapped_column(String(20), unique=True)
    pan: Mapped[str | None] = mapped_column(String(20))
    address: Mapped[str | None] = mapped_column(Text)
    city: Mapped[str | None] = mapped_column(String(80))
    state: Mapped[str | None] = mapped_column(String(80))
    country: Mapped[str] = mapped_column(String(80), default="India")
    payment_terms: Mapped[str | None] = mapped_column(String(120))
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    portal_url: Mapped[str | None] = mapped_column(String(300))
    notes: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default=SupplierStatus.ACTIVE, index=True)
    status_reason: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Loaded on access (lists that need it use selectinload); see docs/decisions.md D58.
    contacts: Mapped[list["SupplierContact"]] = relationship(
        back_populates="supplier", order_by="SupplierContact.id"
    )
    materials: Mapped[list["SupplierMaterial"]] = relationship(
        back_populates="supplier", order_by="SupplierMaterial.id"
    )


class SupplierContact(Base):
    """A person/channel at a supplier. Messages are only attributed to a supplier automatically
    when they come from a VERIFIED contact (FR-07 business rule)."""

    __tablename__ = "supplier_contacts"
    __table_args__ = (
        Index("ix_supplier_contacts_email", text("lower(email)")),
        Index("ix_supplier_contacts_phone", "phone"),
        Index("ix_supplier_contacts_whatsapp", "whatsapp"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"), index=True)
    name: Mapped[str] = mapped_column(String(150))
    designation: Mapped[str | None] = mapped_column(String(100))
    email: Mapped[str | None] = mapped_column(String(254))
    phone: Mapped[str | None] = mapped_column(String(20))  # normalised +<digits>
    whatsapp: Mapped[str | None] = mapped_column(String(20))  # normalised +<digits>
    preferred_channel: Mapped[str] = mapped_column(String(20), default=Channel.EMAIL)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    verification_status: Mapped[str] = mapped_column(
        String(20), default=ContactVerification.UNVERIFIED
    )
    verification_method: Mapped[str | None] = mapped_column(Text)
    verified_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    details_changed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    supplier: Mapped[Supplier] = relationship(back_populates="contacts")


class SupplierMaterial(Base):
    """Materials a supplier can supply (used to shortlist RFQ recipients)."""

    __tablename__ = "supplier_materials"
    __table_args__ = (UniqueConstraint("supplier_id", "material_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"), index=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"), index=True)
    supplier_part_no: Mapped[str | None] = mapped_column(String(80))
    lead_time_days: Mapped[int | None] = mapped_column(Integer)
    min_order_qty: Mapped[Decimal | None] = mapped_column(QTY)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    supplier: Mapped[Supplier] = relationship(back_populates="materials")
    material: Mapped[Material] = relationship(lazy="joined")
