from datetime import datetime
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
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base

barcode_seq = Sequence("material_barcode_seq", metadata=Base.metadata)


class BarcodeSource(StrEnum):
    MAPPED = "MAPPED"  # an existing barcode already printed on stock / supplier labels
    GENERATED = "GENERATED"  # issued by this system


class Material(Base):
    __tablename__ = "materials"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str] = mapped_column(String(200), index=True)
    description: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(80), index=True)
    uom: Mapped[str] = mapped_column(String(20))
    specifications: Mapped[dict] = mapped_column(JSONB, default=dict, server_default="{}")
    # Critical materials put quality compliance first in supplier recommendations (FR-09).
    is_critical: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    # Optimistic concurrency: an update must quote the version it was based on.
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    # Loaded on access only. Materials are joined into most PO/requirement/invoice rows, so an
    # eager load here fired one extra query per row everywhere (load test: 2,048 SQL on /invoices).
    # Endpoints that return barcodes ask for them with selectinload().
    barcodes: Mapped[list["MaterialBarcode"]] = relationship(
        back_populates="material", order_by="MaterialBarcode.id"
    )


class MaterialBarcode(Base):
    __tablename__ = "material_barcodes"
    __table_args__ = (
        # At most one active primary barcode per material.
        Index(
            "uq_material_barcodes_primary",
            "material_id",
            unique=True,
            postgresql_where=text("is_primary AND is_active"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"), index=True)
    barcode: Mapped[str] = mapped_column(String(128), unique=True)
    symbology: Mapped[str] = mapped_column(String(20), default="CODE128")
    source: Mapped[str] = mapped_column(String(20))
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    material: Mapped[Material] = relationship(back_populates="barcodes")
