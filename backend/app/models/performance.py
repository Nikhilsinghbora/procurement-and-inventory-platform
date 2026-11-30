"""Supplier performance (FR-15).

Three separate, append-only layers — none of them ever changes a transaction fact:
* `supplier_performance` — a snapshot of the raw metrics (counts and quantities taken from
  receipts, inspections, quotations and RFQ responses) plus the scores and grade calculated from
  them by a versioned formula. A new snapshot is written only when the facts changed.
* `supplier_rating_overrides` — a procurement manager's judgement on top of the calculated grade,
  with a mandatory reason. Clearing an override is a new row with `override_grade = NULL`.
* `supplier_performance_explanations` — optional AI (or template) wording about a snapshot.
"""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import BigInteger, Date, DateTime, ForeignKey, Numeric, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.supplier import Supplier

SCORE = Numeric(5, 2)


class Grade(StrEnum):
    A = "A"
    B = "B"
    C = "C"
    D = "D"
    NOT_RATED = "NOT_RATED"  # not enough verified history — never a reason to disqualify


class SupplierPerformance(Base):
    __tablename__ = "supplier_performance"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"), index=True)
    calculated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    window_start: Mapped[date] = mapped_column(Date)
    window_end: Mapped[date] = mapped_column(Date)
    formula_version: Mapped[str] = mapped_column(String(20))
    trigger: Mapped[str] = mapped_column(String(30))  # what caused the recalculation
    metrics: Mapped[dict] = mapped_column(JSONB)  # raw facts per metric
    weights: Mapped[dict] = mapped_column(JSONB)
    delivery_score: Mapped[Decimal | None] = mapped_column(SCORE)
    quality_score: Mapped[Decimal | None] = mapped_column(SCORE)
    price_score: Mapped[Decimal | None] = mapped_column(SCORE)
    responsiveness_score: Mapped[Decimal | None] = mapped_column(SCORE)
    score: Mapped[Decimal | None] = mapped_column(SCORE)
    grade: Mapped[str] = mapped_column(String(10))
    facts_hash: Mapped[str] = mapped_column(String(64))

    supplier: Mapped[Supplier] = relationship(lazy="joined")


class SupplierRatingOverride(Base):
    __tablename__ = "supplier_rating_overrides"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"), index=True)
    performance_id: Mapped[int | None] = mapped_column(ForeignKey("supplier_performance.id"))
    calculated_grade: Mapped[str] = mapped_column(String(10))  # as calculated at that moment
    calculated_score: Mapped[Decimal | None] = mapped_column(SCORE)
    override_grade: Mapped[str | None] = mapped_column(String(10))  # NULL = override cleared
    reason: Mapped[str] = mapped_column(Text)
    valid_until: Mapped[date | None] = mapped_column(Date)
    created_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class SupplierPerformanceExplanation(Base):
    __tablename__ = "supplier_performance_explanations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    performance_id: Mapped[int] = mapped_column(ForeignKey("supplier_performance.id"), index=True)
    explanation: Mapped[dict] = mapped_column(JSONB)
    source: Mapped[str] = mapped_column(String(10))  # AI | TEMPLATE
    ai_model: Mapped[str | None] = mapped_column(String(80))
    ai_note: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


__all__ = [
    "Grade",
    "SupplierPerformance",
    "SupplierPerformanceExplanation",
    "SupplierRatingOverride",
]
