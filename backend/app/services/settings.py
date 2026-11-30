"""Configurable business policy. Every key has a type, default and validation here; values are
stored in `system_settings` and changes are audited. Defaults marked PENDING in
docs/decisions.md still need Apex sign-off."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import DomainError, NotFound
from app.models import SystemSetting, User
from app.services import audit


@dataclass(frozen=True)
class Spec:
    type: type
    default: Any
    description: str
    validate: Callable[[Any], bool] = lambda v: True
    constraint: str = ""


CATALOGUE: dict[str, Spec] = {
    "demand.collection_window_minutes": Spec(
        int,
        180,
        "Demand collection window: how long a new procurement requirement keeps collecting "
        "shortages for the same material before it is finalised (FR-05, proposed 3–4 h).",
        lambda v: 15 <= v <= 1440,
        "15–1440 minutes",
    ),
    "requisition.approval_required": Spec(
        bool,
        False,
        "Whether material requisitions need approval (by a holder of requisitions.approve) "
        "before stock is reserved.",
    ),
    "rfq.default_response_hours": Spec(
        int,
        48,
        "Default supplier response deadline for a new RFQ.",
        lambda v: 1 <= v <= 720,
        "1–720 hours",
    ),
    "rfq.reminder_interval_hours": Spec(
        int,
        24,
        "Interval between automatic follow-ups to suppliers who have not responded.",
        lambda v: 1 <= v <= 240,
        "1–240 hours",
    ),
    "rfq.max_auto_reminders": Spec(
        int,
        2,
        "Automatic email reminders per supplier per RFQ before escalating to procurement.",
        lambda v: 0 <= v <= 10,
        "0–10",
    ),
    "purchase.approval_l1_max_value": Spec(
        int,
        500000,
        "Purchases (incl. tax and freight, INR) up to this value can be approved by a level-1 "
        "approver (purchase.approve_l1); above it a level-2 approver is required. Every purchase "
        "needs at least one human approval by someone other than the submitter.",
        lambda v: 0 <= v <= 10_000_000_000,
        "0–10,000,000,000",
    ),
    "purchase.override_justification_required": Spec(
        bool,
        False,
        "Whether a note is mandatory when the submitted allocation differs from the AI "
        "recommendation (FR-09 default: not mandatory).",
    ),
    "receipt.over_receipt_tolerance_percent": Spec(
        int,
        0,
        "How far a delivery may exceed the ordered quantity (%) before the receipt is refused.",
        lambda v: 0 <= v <= 20,
        "0–20",
    ),
    "quality.inspector_must_differ": Spec(
        bool,
        True,
        "The person who received goods cannot record their quality inspection.",
    ),
    "replacement.default_deadline_days": Spec(
        int,
        5,
        "Default replacement deadline proposed when quality rejects goods "
        "(FRD example: five days).",
        lambda v: 1 <= v <= 90,
        "1–90 days",
    ),
    "replacement.reminder_days_before": Spec(
        int,
        1,
        "Remind procurement (and email the supplier) this many days before a replacement is due. "
        "Overdue cases escalate to managers.",
        lambda v: 0 <= v <= 30,
        "0–30 days",
    ),
    "delivery.overdue_reminder_hours": Spec(
        int,
        24,
        "Interval between overdue-delivery alerts per PO.",
        lambda v: 1 <= v <= 168,
        "1–168 hours",
    ),
    "invoice.price_tolerance_percent": Spec(
        int,
        0,
        "Invoice unit price may exceed the PO price by this % before it is disputed.",
        lambda v: 0 <= v <= 10,
        "0–10",
    ),
    "invoice.four_eyes_required": Spec(
        bool,
        True,
        "The person who recorded a supplier invoice cannot approve it.",
    ),
    "quotation.expiry_warning_days": Spec(
        int,
        3,
        "Flag quotations whose validity ends within this many days.",
        lambda v: 0 <= v <= 60,
        "0–60",
    ),
    "supplier.performance_window_days": Spec(
        int,
        365,
        "Supplier performance is calculated from verified records of this many past days.",
        lambda v: 30 <= v <= 1095,
        "30–1095 days",
    ),
    "supplier.weight_delivery": Spec(
        int, 35, "Rating weight of delivery reliability.", lambda v: 0 <= v <= 100, "0–100"
    ),
    "supplier.weight_quality": Spec(
        int, 35, "Rating weight of quality acceptance.", lambda v: 0 <= v <= 100, "0–100"
    ),
    "supplier.weight_price": Spec(
        int, 15, "Rating weight of price competitiveness.", lambda v: 0 <= v <= 100, "0–100"
    ),
    "supplier.weight_responsiveness": Spec(
        int, 15, "Rating weight of RFQ responsiveness.", lambda v: 0 <= v <= 100, "0–100"
    ),
    "supplier.min_sample_deliveries": Spec(
        int,
        3,
        "Purchase orders due before delivery reliability is scored.",
        lambda v: 1 <= v <= 50,
        "1–50",
    ),
    "supplier.min_sample_inspections": Spec(
        int,
        3,
        "Inspected delivery lines before quality acceptance is scored.",
        lambda v: 1 <= v <= 50,
        "1–50",
    ),
    "supplier.min_sample_quotes": Spec(
        int,
        2,
        "Competitive quotations (another supplier quoted the same requirement) before price "
        "competitiveness is scored.",
        lambda v: 1 <= v <= 50,
        "1–50",
    ),
    "supplier.min_sample_rfqs": Spec(
        int,
        2,
        "RFQs answered or past their deadline before responsiveness is scored.",
        lambda v: 1 <= v <= 50,
        "1–50",
    ),
    "allocation.diversify_primary_share_percent": Spec(
        int,
        70,
        "Share of the quantity given to the main supplier in a 'diversified' split option "
        "(offered for critical materials or weakly rated suppliers).",
        lambda v: 50 <= v <= 90,
        "50–90",
    ),
}


def get(db: Session, key: str) -> Any:
    spec = CATALOGUE[key]
    row = db.get(SystemSetting, key)
    return spec.default if row is None else row.value


def all_settings(db: Session) -> list[dict]:
    rows = {r.key: r for r in db.scalars(select(SystemSetting))}
    out = []
    for key, spec in CATALOGUE.items():
        row = rows.get(key)
        out.append(
            {
                "key": key,
                "value": spec.default if row is None else row.value,
                "default": spec.default,
                "type": spec.type.__name__,
                "description": spec.description,
                "constraint": spec.constraint,
                "is_default": row is None,
                "updated_at": row.updated_at if row else None,
            }
        )
    return out


def set_value(db: Session, *, actor: User, key: str, value: Any, reason: str) -> Any:
    spec = CATALOGUE.get(key)
    if spec is None:
        raise NotFound("setting_not_found", f"Unknown setting {key}")
    if spec.type is bool:
        ok = isinstance(value, bool)
    elif spec.type is int:
        ok = isinstance(value, int) and not isinstance(value, bool)
    else:
        ok = isinstance(value, spec.type)
    if not ok or not spec.validate(value):
        raise DomainError(
            "invalid_setting", f"{key} must be {spec.type.__name__} {spec.constraint}".strip()
        )
    if not reason or not reason.strip():
        raise DomainError("reason_required", "A reason is required to change a setting")
    row = db.get(SystemSetting, key)
    before = spec.default if row is None else row.value
    if row is None:
        row = SystemSetting(key=key, value=value, updated_by_id=actor.id)
        db.add(row)
    else:
        row.value = value
        row.updated_by_id = actor.id
    audit.record(
        db,
        actor=actor,
        action="settings.update",
        entity_type="setting",
        entity_id=key,
        before={"value": before},
        after={"value": value},
        reason=reason.strip(),
    )
    db.commit()
    return value
