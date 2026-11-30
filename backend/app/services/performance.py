"""Supplier performance management (FR-15).

Metric definitions (formula v1 — PENDING Apex sign-off, docs/decisions.md D49–D52). Every input
is a verified record; nothing is estimated:

* Delivery reliability — per purchase order that was sent to the supplier and is due (promised
  date passed) or fully delivered: the share of the ordered quantity physically received on or
  before the promised delivery date of the current PO revision. Score = average share × 100.
  Quantity an authorised person short-closed is not counted against the supplier.
* Quality acceptance — per inspected delivery line (purchase and replacement deliveries):
  accepted ÷ received. Score = average × 100.
* Price competitiveness — per requirement the supplier quoted (validated quotation) where at least
  one other supplier also has a validated quotation: lowest landed unit price ÷ this supplier's
  landed unit price (incl. tax and freight per unit). Score = average × 100.
* Responsiveness — per RFQ sent to the supplier that was answered or is past its deadline:
  answered by the deadline = 1, answered late = 0.5, no answer = 0. Score = average × 100.

A metric is only scored once it has the configured minimum sample. The rating is the weighted
average of the scored metrics (weights renormalised). Without a scored delivery or quality metric
the supplier is NOT_RATED — which never disqualifies anyone (FR-06 business rule).
"""

import hashlib
import json
import logging
import statistics
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.errors import DomainError, NotFound
from app.models import (
    GoodsReceipt,
    GoodsReceiptLine,
    Grade,
    PoStatus,
    PurchaseOrder,
    PurchaseOrderRevision,
    QualityInspection,
    Quotation,
    QuotationStatus,
    ReceiptKind,
    ReceiptStatus,
    ReplacementCase,
    ResponseStatus,
    Rfq,
    RfqRecipient,
    RfqStatus,
    Supplier,
    SupplierPerformance,
    SupplierPerformanceExplanation,
    SupplierRatingOverride,
    SupplierStatus,
    User,
)
from app.services import ai, audit
from app.services import settings as cfg

log = logging.getLogger(__name__)

FORMULA_VERSION = "v1"
METRICS = ["delivery", "quality", "price", "responsiveness"]
METRIC_LABELS = {
    "delivery": "delivery reliability",
    "quality": "quality acceptance",
    "price": "price competitiveness",
    "responsiveness": "responsiveness",
}
GRADE_BANDS = [(Decimal(85), Grade.A), (Decimal(70), Grade.B), (Decimal(55), Grade.C)]
# Score used for a manager-overridden grade wherever a number is needed (recommendations).
GRADE_SCORE = {"A": Decimal("92.5"), "B": Decimal("77.5"), "C": Decimal("62.5"), "D": Decimal(40)}
_LOCK_NS = 7305


def _q2(v: Decimal) -> Decimal:
    return v.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _s(v: Decimal | None) -> str | None:
    return None if v is None else format(_q2(v), "f")


def _n(v: Decimal) -> str:
    return format(v.normalize(), "f")


def _today() -> date:
    return datetime.now(UTC).date()


def grade_for(score: Decimal) -> str:
    for floor, g in GRADE_BANDS:
        if score >= floor:
            return g.value
    return Grade.D.value


def _settings(db: Session) -> dict:
    return {
        "window_days": cfg.get(db, "supplier.performance_window_days"),
        "weights": {
            "delivery": cfg.get(db, "supplier.weight_delivery"),
            "quality": cfg.get(db, "supplier.weight_quality"),
            "price": cfg.get(db, "supplier.weight_price"),
            "responsiveness": cfg.get(db, "supplier.weight_responsiveness"),
        },
        "min_sample": {
            "delivery": cfg.get(db, "supplier.min_sample_deliveries"),
            "quality": cfg.get(db, "supplier.min_sample_inspections"),
            "price": cfg.get(db, "supplier.min_sample_quotes"),
            "responsiveness": cfg.get(db, "supplier.min_sample_rfqs"),
        },
    }


# ---------------------------------------------------------------- raw metrics
def _delivery(db: Session, supplier_id: int, start: date, today: date) -> dict:
    pos = db.scalars(
        select(PurchaseOrder).where(
            PurchaseOrder.supplier_id == supplier_id,
            PurchaseOrder.status.notin_([PoStatus.ISSUED.value, PoStatus.CANCELLED.value]),
        )
    ).all()
    out = {
        "pos_evaluated": 0,
        "pos_fully_on_time": 0,
        "pos_late": 0,
        "pos_overdue_open": 0,
        "pos_not_yet_due": 0,
        "pos_without_promised_date": 0,
        "avg_days_late": None,
        "sample": 0,
    }
    fractions: list[Decimal] = []
    days_late: list[int] = []
    for po in pos:
        rev = db.scalars(
            select(PurchaseOrderRevision).where(
                PurchaseOrderRevision.po_id == po.id,
                PurchaseOrderRevision.revision == po.current_revision,
            )
        ).one()
        promised = rev.delivery_date
        if promised is None:
            out["pos_without_promised_date"] += 1
            continue
        if promised < start:
            continue
        ordered = sum((i.quantity for i in rev.items), Decimal(0))
        rows = db.execute(
            select(GoodsReceipt.delivery_date, func.sum(GoodsReceiptLine.quantity_received))
            .join(GoodsReceiptLine, GoodsReceiptLine.receipt_id == GoodsReceipt.id)
            .where(
                GoodsReceipt.po_id == po.id,
                GoodsReceipt.kind == ReceiptKind.PURCHASE.value,
                GoodsReceipt.status != ReceiptStatus.CANCELLED.value,
            )
            .group_by(GoodsReceipt.delivery_date)
            .order_by(GoodsReceipt.delivery_date)
        ).all()
        received = sum((q for _, q in rows), Decimal(0))
        closed = po.status == PoStatus.CLOSED.value
        due = promised < today
        if not due and received < ordered:
            out["pos_not_yet_due"] += 1
            continue
        basis = min(ordered, received) if closed else ordered
        if basis <= 0:
            continue
        on_time = min(sum((q for d, q in rows if d <= promised), Decimal(0)), basis)
        frac = on_time / basis
        fractions.append(frac)
        out["pos_evaluated"] += 1
        if frac >= 1:
            out["pos_fully_on_time"] += 1
            continue
        out["pos_late"] += 1
        if received >= basis:
            cum = Decimal(0)
            done = today
            for d, q in rows:
                cum += q
                if cum >= basis:
                    done = d
                    break
            days_late.append(max((done - promised).days, 0))
        else:
            out["pos_overdue_open"] += 1
            days_late.append((today - promised).days)
    out["sample"] = out["pos_evaluated"]
    if days_late:
        out["avg_days_late"] = _n(_q2(Decimal(sum(days_late)) / len(days_late)))
    out["score"] = _s(sum(fractions, Decimal(0)) / len(fractions) * 100) if fractions else None
    return out


def _quality(db: Session, supplier_id: int, start: date) -> dict:
    rows = db.execute(
        select(GoodsReceiptLine.quantity_received, GoodsReceiptLine.quantity_accepted)
        .join(GoodsReceipt, GoodsReceipt.id == GoodsReceiptLine.receipt_id)
        .join(QualityInspection, QualityInspection.receipt_id == GoodsReceipt.id)
        .where(
            GoodsReceipt.supplier_id == supplier_id,
            GoodsReceipt.status == ReceiptStatus.INSPECTED.value,
            GoodsReceiptLine.quantity_accepted.is_not(None),
            GoodsReceiptLine.quantity_received > 0,
            func.date(QualityInspection.inspected_at) >= start,
        )
    ).all()
    ratios = [a / r for r, a in rows]
    cases = db.execute(
        select(
            func.count(ReplacementCase.id),
            func.count(ReplacementCase.id).filter(ReplacementCase.quantity_written_off > 0),
        ).where(
            ReplacementCase.supplier_id == supplier_id,
            func.date(ReplacementCase.created_at) >= start,
        )
    ).one()
    return {
        "lots_inspected": len(rows),
        "lots_with_rejection": sum(1 for r, a in rows if a < r),
        "lots_fully_accepted": sum(1 for r, a in rows if a >= r),
        "replacement_cases": cases[0],
        "cases_with_write_off": cases[1],
        "sample": len(rows),
        "score": _s(sum(ratios, Decimal(0)) / len(ratios) * 100) if ratios else None,
    }


def _landed(q: Quotation) -> Decimal | None:
    for it in q.items:
        if it.material_id != q.requirement.material_id:
            continue
        if it.unit_price is None or not it.quantity_offered or it.quantity_offered <= 0:
            continue
        tax = it.tax_percent or Decimal(0)
        return it.unit_price * (1 + tax / 100) + (q.freight or Decimal(0)) / it.quantity_offered
    return None


def _price(db: Session, supplier_id: int, start: date) -> dict:
    mine = db.scalars(
        select(Quotation).where(
            Quotation.supplier_id == supplier_id,
            Quotation.status == QuotationStatus.VALIDATED.value,
            Quotation.declined.is_(False),
            Quotation.after_confirmation.is_(False),
            func.date(Quotation.validated_at) >= start,
        )
    ).all()
    ratios: list[Decimal] = []
    lowest = 0
    alone = 0
    for q in mine:
        own = _landed(q)
        if own is None or own <= 0:
            continue
        others = db.scalars(
            select(Quotation).where(
                Quotation.requirement_id == q.requirement_id,
                Quotation.supplier_id != supplier_id,
                Quotation.status == QuotationStatus.VALIDATED.value,
                Quotation.declined.is_(False),
                Quotation.after_confirmation.is_(False),
            )
        ).all()
        prices = [p for p in (_landed(o) for o in others) if p is not None and p > 0]
        if not prices:
            alone += 1
            continue
        best = min([own, *prices])
        ratios.append(best / own)
        if own <= best:
            lowest += 1
    return {
        "quotes_compared": len(ratios),
        "times_lowest": lowest,
        "quotes_without_competition": alone,
        "sample": len(ratios),
        "score": _s(sum(ratios, Decimal(0)) / len(ratios) * 100) if ratios else None,
    }


def _responsiveness(db: Session, supplier_id: int, start: date, now: datetime) -> dict:
    rows = db.execute(
        select(RfqRecipient, Rfq.response_due_at)
        .join(Rfq, Rfq.id == RfqRecipient.rfq_id)
        .where(
            RfqRecipient.supplier_id == supplier_id,
            RfqRecipient.sent_at.is_not(None),
            Rfq.status != RfqStatus.CANCELLED.value,
            func.date(RfqRecipient.sent_at) >= start,
        )
    ).all()
    on_time = late = none = declined = pending = 0
    hours: list[float] = []
    for r, due in rows:
        answered = r.response_status in (
            ResponseStatus.RESPONDED.value,
            ResponseStatus.DECLINED.value,
        )
        if not answered and due > now:
            pending += 1
            continue
        if not answered:
            none += 1
            continue
        if r.response_status == ResponseStatus.DECLINED.value:
            declined += 1
        at = r.responded_at or now
        if at <= due:
            on_time += 1
        else:
            late += 1
        hours.append(max((at - r.sent_at).total_seconds() / 3600, 0))
    n = on_time + late + none
    return {
        "rfqs_evaluated": n,
        "answered_on_time": on_time,
        "answered_late": late,
        "no_response": none,
        "declined": declined,
        "awaiting_within_deadline": pending,
        "median_response_hours": _n(_q2(Decimal(str(statistics.median(hours))))) if hours else None,
        "sample": n,
        "score": _s((Decimal(on_time) + Decimal(late) / 2) / n * 100) if n else None,
    }


def calculate(db: Session, supplier_id: int, *, today: date | None = None) -> dict:
    """Pure read: raw metrics → scores → grade, using the current settings."""
    today = today or _today()
    now = datetime.now(UTC)
    st = _settings(db)
    start = today - timedelta(days=st["window_days"])
    metrics = {
        "delivery": _delivery(db, supplier_id, start, today),
        "quality": _quality(db, supplier_id, start),
        "price": _price(db, supplier_id, start),
        "responsiveness": _responsiveness(db, supplier_id, start, now),
    }
    scores: dict[str, Decimal | None] = {}
    not_scored: dict[str, str] = {}
    for k in METRICS:
        m = metrics[k]
        m["min_sample"] = st["min_sample"][k]
        if m["score"] is None or m["sample"] < st["min_sample"][k]:
            scores[k] = None
            not_scored[k] = (
                f"needs at least {st['min_sample'][k]}, has {m['sample']}"
                if m["sample"] < st["min_sample"][k]
                else "no data"
            )
        else:
            scores[k] = Decimal(m["score"])
    weights = st["weights"]
    used = {k: weights[k] for k in METRICS if scores[k] is not None and weights[k] > 0}
    score = None
    grade = Grade.NOT_RATED.value
    if used and (scores["delivery"] is not None or scores["quality"] is not None):
        score = _q2(sum((scores[k] * w for k, w in used.items()), Decimal(0)) / sum(used.values()))
        grade = grade_for(score)
    return {
        "window_start": start,
        "window_end": today,
        "metrics": metrics,
        "not_scored": not_scored,
        "weights": weights,
        "scores": scores,
        "score": score,
        "grade": grade,
    }


def _hash(calc: dict) -> str:
    payload = {
        "formula": FORMULA_VERSION,
        "metrics": calc["metrics"],
        "weights": calc["weights"],
        "score": calc["score"],
        "grade": calc["grade"],
    }
    return hashlib.sha256(
        json.dumps(audit._jsonable(payload), sort_keys=True, default=str).encode()
    ).hexdigest()


def latest_snapshot(db: Session, supplier_id: int) -> SupplierPerformance | None:
    return db.scalars(
        select(SupplierPerformance)
        .where(SupplierPerformance.supplier_id == supplier_id)
        .order_by(SupplierPerformance.id.desc())
        .limit(1)
    ).first()


def refresh(db: Session, supplier_id: int, *, trigger: str) -> SupplierPerformance | None:
    """Recalculate and store a snapshot if the facts changed. Caller commits."""
    db.flush()
    db.execute(text("SELECT pg_advisory_xact_lock(:a, :b)"), {"a": _LOCK_NS, "b": supplier_id})
    calc = calculate(db, supplier_id)
    h = _hash(calc)
    last = latest_snapshot(db, supplier_id)
    if last is not None and last.facts_hash == h:
        return last
    s = SupplierPerformance(
        supplier_id=supplier_id,
        window_start=calc["window_start"],
        window_end=calc["window_end"],
        formula_version=FORMULA_VERSION,
        trigger=trigger,
        metrics=audit._jsonable({**calc["metrics"], "not_scored": calc["not_scored"]}),
        weights=calc["weights"],
        delivery_score=calc["scores"]["delivery"],
        quality_score=calc["scores"]["quality"],
        price_score=calc["scores"]["price"],
        responsiveness_score=calc["scores"]["responsiveness"],
        score=calc["score"],
        grade=calc["grade"],
        facts_hash=h,
    )
    db.add(s)
    db.flush()
    if last is not None and last.grade != s.grade:
        audit.record(
            db,
            actor=None,
            action="supplier.rating_recalculated",
            entity_type="supplier",
            entity_id=supplier_id,
            before={"grade": last.grade, "score": last.score},
            after={"grade": s.grade, "score": s.score, "trigger": trigger},
        )
    return s


def refresh_all(db: Session, *, trigger: str = "SCHEDULED") -> dict:
    ids = db.scalars(
        select(Supplier.id).where(Supplier.status != SupplierStatus.BLOCKED.value)
    ).all()
    changed = 0
    for sid in ids:
        before = latest_snapshot(db, sid)
        after = refresh(db, sid, trigger=trigger)
        if after is not None and (before is None or before.id != after.id):
            changed += 1
        db.commit()
    return {"suppliers": len(ids), "changed": changed}


def queue_refresh(supplier_ids, trigger: str) -> None:
    """Called after a business transaction committed. Runs in the worker (inline when eager).
    A failure here must never undo or block the business transaction."""
    from app.worker import refresh_supplier_performance

    for sid in sorted({s for s in supplier_ids if s}):
        try:
            refresh_supplier_performance.delay(sid, trigger)
        except Exception:  # noqa: BLE001
            log.exception("could not queue performance refresh for supplier %s", sid)


# ---------------------------------------------------------------- effective rating
def _latest_overrides(db: Session, supplier_ids: list[int]) -> dict[int, SupplierRatingOverride]:
    if not supplier_ids:
        return {}
    sub = (
        select(func.max(SupplierRatingOverride.id))
        .where(SupplierRatingOverride.supplier_id.in_(supplier_ids))
        .group_by(SupplierRatingOverride.supplier_id)
    )
    return {
        o.supplier_id: o
        for o in db.scalars(
            select(SupplierRatingOverride).where(SupplierRatingOverride.id.in_(sub))
        )
    }


def _latest_snapshots(db: Session, supplier_ids: list[int]) -> dict[int, SupplierPerformance]:
    if not supplier_ids:
        return {}
    sub = (
        select(func.max(SupplierPerformance.id))
        .where(SupplierPerformance.supplier_id.in_(supplier_ids))
        .group_by(SupplierPerformance.supplier_id)
    )
    return {
        s.supplier_id: s
        for s in db.scalars(select(SupplierPerformance).where(SupplierPerformance.id.in_(sub)))
    }


def _active(o: SupplierRatingOverride | None, today: date) -> bool:
    return (
        o is not None
        and o.override_grade is not None
        and (o.valid_until is None or o.valid_until >= today)
    )


def _summary(snap: SupplierPerformance | None, ov: SupplierRatingOverride | None, today) -> dict:
    calc_grade = snap.grade if snap else Grade.NOT_RATED.value
    calc_score = snap.score if snap else None
    active = _active(ov, today)
    eff_grade = ov.override_grade if active else calc_grade
    eff_score = GRADE_SCORE[ov.override_grade] if active else calc_score
    d = (snap.metrics.get("delivery") or {}) if snap else {}
    q = (snap.metrics.get("quality") or {}) if snap else {}
    return {
        "calculated_grade": calc_grade,
        "calculated_score": _s(calc_score),
        "effective_grade": eff_grade,
        "effective_score": _s(eff_score),
        "overridden": active,
        "override": {
            "grade": ov.override_grade,
            "reason": ov.reason,
            "valid_until": ov.valid_until.isoformat() if ov.valid_until else None,
            "by_id": ov.created_by_id,
            "at": ov.created_at.isoformat() if ov.created_at else None,
            "calculated_grade_at_override": ov.calculated_grade,
            "calculated_changed_since": ov.calculated_grade != calc_grade,
        }
        if active
        else None,
        "delivery_score": _s(snap.delivery_score) if snap else None,
        "quality_score": _s(snap.quality_score) if snap else None,
        "price_score": _s(snap.price_score) if snap else None,
        "responsiveness_score": _s(snap.responsiveness_score) if snap else None,
        "avg_days_late": d.get("avg_days_late"),
        "pos_evaluated": d.get("pos_evaluated", 0),
        "lots_inspected": q.get("lots_inspected", 0),
        "calculated_at": snap.calculated_at.isoformat() if snap else None,
        "performance_id": snap.id if snap else None,
    }


def summaries(db: Session, supplier_ids: list[int]) -> dict[int, dict]:
    ids = sorted(set(supplier_ids))
    snaps = _latest_snapshots(db, ids)
    ovs = _latest_overrides(db, ids)
    today = _today()
    return {sid: _summary(snaps.get(sid), ovs.get(sid), today) for sid in ids}


def detail(db: Session, supplier_id: int) -> dict:
    sup = db.get(Supplier, supplier_id)
    if sup is None:
        raise NotFound("supplier_not_found", "Supplier not found")
    snap = latest_snapshot(db, supplier_id)
    ovs = db.scalars(
        select(SupplierRatingOverride)
        .where(SupplierRatingOverride.supplier_id == supplier_id)
        .order_by(SupplierRatingOverride.id.desc())
    ).all()
    hist = db.scalars(
        select(SupplierPerformance)
        .where(SupplierPerformance.supplier_id == supplier_id)
        .order_by(SupplierPerformance.id.desc())
        .limit(50)
    ).all()
    expl = None
    if snap is not None:
        expl = db.scalars(
            select(SupplierPerformanceExplanation)
            .where(SupplierPerformanceExplanation.performance_id == snap.id)
            .order_by(SupplierPerformanceExplanation.id.desc())
            .limit(1)
        ).first()
    users = {
        u.id: u.full_name
        for u in db.scalars(select(User).where(User.id.in_({o.created_by_id for o in ovs})))
    }
    summary = _summary(snap, ovs[0] if ovs else None, _today())
    if summary["override"]:
        summary["override"]["by"] = users.get(summary["override"]["by_id"])
    return {
        "supplier_id": supplier_id,
        "supplier_code": sup.code,
        "formula_version": FORMULA_VERSION,
        "summary": summary,
        "latest": _snap_dict(snap) if snap else None,
        "history": [_snap_dict(s, brief=True) for s in hist],
        "overrides": [
            {
                "id": o.id,
                "override_grade": o.override_grade,
                "calculated_grade": o.calculated_grade,
                "calculated_score": _s(o.calculated_score),
                "reason": o.reason,
                "valid_until": o.valid_until.isoformat() if o.valid_until else None,
                "created_by": users.get(o.created_by_id),
                "created_at": o.created_at.isoformat(),
            }
            for o in ovs
        ],
        "explanation": {
            "id": expl.id,
            "performance_id": expl.performance_id,
            "explanation": expl.explanation,
            "source": expl.source,
            "ai_model": expl.ai_model,
            "ai_note": expl.ai_note,
            "created_at": expl.created_at.isoformat(),
        }
        if expl
        else None,
    }


def _snap_dict(s: SupplierPerformance, brief: bool = False) -> dict:
    d = {
        "id": s.id,
        "calculated_at": s.calculated_at.isoformat(),
        "trigger": s.trigger,
        "grade": s.grade,
        "score": _s(s.score),
        "delivery_score": _s(s.delivery_score),
        "quality_score": _s(s.quality_score),
        "price_score": _s(s.price_score),
        "responsiveness_score": _s(s.responsiveness_score),
    }
    if not brief:
        d.update(
            {
                "window_start": s.window_start.isoformat(),
                "window_end": s.window_end.isoformat(),
                "formula_version": s.formula_version,
                "metrics": s.metrics,
                "weights": s.weights,
            }
        )
    return d


# ---------------------------------------------------------------- overrides
def override(
    db: Session,
    *,
    actor: User,
    supplier_id: int,
    grade: str | None,
    reason: str,
    valid_until: date | None,
) -> dict:
    sup = db.get(Supplier, supplier_id, with_for_update=True)
    if sup is None:
        raise NotFound("supplier_not_found", "Supplier not found")
    reason = (reason or "").strip()
    if len(reason) < 10:
        raise DomainError("reason_required", "Give a reason of at least 10 characters")
    if grade is not None and grade not in GRADE_SCORE:
        raise DomainError("invalid_grade", "Grade must be A, B, C or D")
    if valid_until is not None and valid_until < _today():
        raise DomainError("invalid_date", "The override end date is in the past")
    snap = latest_snapshot(db, supplier_id) or refresh(db, supplier_id, trigger="OVERRIDE")
    prev = _latest_overrides(db, [supplier_id]).get(supplier_id)
    was_active = _active(prev, _today())
    if grade is None and not was_active:
        raise DomainError("no_override", "There is no active override to clear")
    o = SupplierRatingOverride(
        supplier_id=supplier_id,
        performance_id=snap.id if snap else None,
        calculated_grade=snap.grade if snap else Grade.NOT_RATED.value,
        calculated_score=snap.score if snap else None,
        override_grade=grade,
        reason=reason,
        valid_until=valid_until if grade else None,
        created_by_id=actor.id,
    )
    db.add(o)
    db.flush()
    audit.record(
        db,
        actor=actor,
        action="supplier.rating_override" if grade else "supplier.rating_override_cleared",
        entity_type="supplier",
        entity_id=supplier_id,
        before={"override_grade": prev.override_grade if was_active else None},
        after={
            "override_grade": grade,
            "calculated_grade": o.calculated_grade,
            "calculated_score": o.calculated_score,
            "valid_until": o.valid_until,
        },
        reason=reason,
    )
    db.commit()
    return detail(db, supplier_id)


# ---------------------------------------------------------------- explanation
EXPLAIN_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "summary": {"type": "STRING"},
        "strengths": {"type": "ARRAY", "items": {"type": "STRING"}},
        "concerns": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": ["summary", "strengths", "concerns"],
}
EXPLAIN_SYSTEM = """You explain a supplier's performance rating to an industrial procurement team.
Every number was computed by the system from verified receipts, inspections, quotations and RFQ
responses and is in the JSON facts.
Rules:
- Summary ≤ 70 words; each strength/concern ≤ 30 words; plain business English.
- Use ONLY numbers that appear in the facts, exactly as written. Never compute new figures.
- Metrics listed under not_scored lack enough history: say so, do not guess them.
- If a manager override is present, mention it and its reason; do not argue with it.
- Do not recommend blocking or choosing a supplier; humans decide."""


def _facts(db: Session, snap: SupplierPerformance) -> dict:
    s = summaries(db, [snap.supplier_id])[snap.supplier_id]
    return {
        "supplier": f"{snap.supplier.code} {snap.supplier.legal_name}",
        "calculated_grade": snap.grade,
        "calculated_score": _s(snap.score),
        "scores": {
            "delivery_reliability": _s(snap.delivery_score),
            "quality_acceptance": _s(snap.quality_score),
            "price_competitiveness": _s(snap.price_score),
            "responsiveness": _s(snap.responsiveness_score),
        },
        "weights": snap.weights,
        "metrics": {k: v for k, v in snap.metrics.items() if k != "not_scored"},
        "not_scored": snap.metrics.get("not_scored", {}),
        "window": f"{snap.window_start} to {snap.window_end}",
        "manager_override": s["override"],
    }


def _template(f: dict) -> dict:
    m = f["metrics"]
    sc = f["scores"]
    if f["calculated_grade"] == Grade.NOT_RATED.value:
        summary = (
            "Not rated yet: there is not enough verified delivery or quality history in the "
            f"window {f['window']}. This does not count against the supplier."
        )
    else:
        summary = (
            f"Calculated grade {f['calculated_grade']} (score {f['calculated_score']}) from "
            f"verified records in the window {f['window']}."
        )
    if f["manager_override"]:
        summary += (
            f" A manager overrode the grade to {f['manager_override']['grade']}: "
            f"{f['manager_override']['reason']}"
        )
    strengths: list[str] = []
    concerns: list[str] = []
    d = m["delivery"]
    if sc["delivery_reliability"] is not None:
        line = (
            f"Delivery reliability {sc['delivery_reliability']}: {d['pos_fully_on_time']} of "
            f"{d['pos_evaluated']} purchase orders fully on time"
            + (
                f"; late orders averaged {d['avg_days_late']} days late"
                if d["avg_days_late"]
                else ""
            )
            + "."
        )
        (strengths if Decimal(sc["delivery_reliability"]) >= 85 else concerns).append(line)
    q = m["quality"]
    if sc["quality_acceptance"] is not None:
        line = (
            f"Quality acceptance {sc['quality_acceptance']}: {q['lots_with_rejection']} of "
            f"{q['lots_inspected']} inspected lots had rejections."
        )
        (strengths if Decimal(sc["quality_acceptance"]) >= 95 else concerns).append(line)
    p = m["price"]
    if sc["price_competitiveness"] is not None:
        line = (
            f"Price competitiveness {sc['price_competitiveness']}: lowest price in "
            f"{p['times_lowest']} of {p['quotes_compared']} competitive quotations."
        )
        (strengths if Decimal(sc["price_competitiveness"]) >= 90 else concerns).append(line)
    r = m["responsiveness"]
    if sc["responsiveness"] is not None:
        line = (
            f"Responsiveness {sc['responsiveness']}: {r['answered_on_time']} of "
            f"{r['rfqs_evaluated']} RFQs answered by the deadline, {r['no_response']} unanswered."
        )
        (strengths if Decimal(sc["responsiveness"]) >= 80 else concerns).append(line)
    for k, why in f["not_scored"].items():
        concerns.append(f"{METRIC_LABELS[k].capitalize()} not scored ({why}).")
    return {"summary": summary, "strengths": strengths, "concerns": concerns}


def explain(db: Session, *, actor: User, supplier_id: int) -> dict:
    from app.services.recommendations import ungrounded_numbers

    snap = latest_snapshot(db, supplier_id) or refresh(db, supplier_id, trigger="MANUAL")
    if snap is None:
        raise NotFound("supplier_not_found", "Supplier not found")
    facts = _facts(db, snap)
    expl = _template(facts)
    source, model, note = "TEMPLATE", None, None
    try:
        out = ai.generate_json(
            system=EXPLAIN_SYSTEM,
            parts=[ai.text_part("FACTS:\n" + json.dumps(facts, default=str, ensure_ascii=False))],
            schema=EXPLAIN_SCHEMA,
            max_output_tokens=1024,
        )
        text_all = " ".join(
            [str(out.get("summary", ""))]
            + [str(x) for k in ("strengths", "concerns") for x in out.get(k) or []]
        )
        bad = ungrounded_numbers(text_all, facts)
        model = ai.model_name()
        if bad:
            note = f"AI text discarded: it stated figures not in the data ({', '.join(bad[:5])})"
        elif not str(out.get("summary", "")).strip():
            note = "AI returned an empty summary"
        else:
            expl = {
                "summary": str(out["summary"]).strip(),
                "strengths": [str(x) for x in out.get("strengths") or []],
                "concerns": [str(x) for x in out.get("concerns") or []],
            }
            source = "AI"
    except ai.AIUnavailable:
        note = "AI not configured"
    except ai.AIError as e:
        note = f"AI explanation failed: {e}"[:300]
    row = SupplierPerformanceExplanation(
        performance_id=snap.id,
        explanation=expl,
        source=source,
        ai_model=model,
        ai_note=note,
        created_by_id=actor.id,
    )
    db.add(row)
    db.commit()
    return detail(db, supplier_id)


def recalculate(db: Session, *, actor: User, supplier_id: int) -> dict:
    if db.get(Supplier, supplier_id) is None:
        raise NotFound("supplier_not_found", "Supplier not found")
    refresh(db, supplier_id, trigger=f"MANUAL:{actor.id}")
    db.commit()
    return detail(db, supplier_id)
