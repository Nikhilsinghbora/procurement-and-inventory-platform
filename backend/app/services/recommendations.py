"""Quotation comparison, multi-supplier allocation options and AI-explained recommendations
(FR-08 comparison sheet, FR-09, FR-10).

Division of labour (TRD 6.4):
* Deterministic code computes every number: landed prices, criterion scores, allocations, totals,
  weighted average unit price, delivery, unallocated quantity, and the ranking.
* The AI only *explains* the computed result (summary, trade-offs, risks, missing information).
  Its text is checked: if it states a number that is not in the computed facts, the AI text is
  discarded and a deterministic explanation is used instead.
* Supplier history (FR-15) enters as the "history" criterion: the supplier's effective rating
  score (a manager override counts as the midpoint of its grade band). A supplier without enough
  verified history is NOT penalised: the criterion is left out of that supplier's score and the
  remaining weights are renormalised; this is stated as missing information.
* Beyond the greedy split strategies, an exhaustive search finds the lowest total cost (freight
  makes greedy fills sub-optimal), and a diversified split is offered for critical materials or
  when the best-scored supplier is weakly rated.
"""

import io
import json
import re
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from itertools import combinations

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import DomainError, NotFound
from app.models import (
    MaterialRequisition,
    PoStatus,
    Priority,
    ProcurementRequirement,
    PurchaseOrder,
    PurchaseRecommendation,
    ResponseStatus,
    Rfq,
    RfqRecipient,
    User,
)
from app.services import ai, audit, performance
from app.services import quotations as qsvc
from app.services import settings as cfg

MAX_SPLIT_SUPPLIERS = 3
MAX_OPTIONS = 8

# Scenario weights (FR-09). PENDING Apex sign-off — see docs/decisions.md D29.
# "history" = verified supplier performance (FR-15), added in Phase 5 (D53).
WEIGHTS: dict[str, dict[str, int]] = {
    "NORMAL": {
        "price": 40,
        "delivery": 15,
        "quality": 15,
        "fulfilment": 10,
        "payment": 10,
        "history": 10,
    },
    "URGENT": {
        "price": 20,
        "delivery": 40,
        "quality": 10,
        "fulfilment": 15,
        "payment": 5,
        "history": 10,
    },
    "CRITICAL": {
        "price": 15,
        "delivery": 15,
        "quality": 35,
        "fulfilment": 10,
        "payment": 5,
        "history": 20,
    },
    "PARTIAL": {
        "price": 25,
        "delivery": 20,
        "quality": 10,
        "fulfilment": 30,
        "payment": 5,
        "history": 10,
    },
}
CRITERIA = ["price", "delivery", "quality", "fulfilment", "payment", "history"]


def _q2(v: Decimal) -> Decimal:
    return v.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _s(v: Decimal | None) -> str | None:
    return None if v is None else format(v.normalize(), "f")


def _load_req(db: Session, requirement_id: int) -> ProcurementRequirement:
    req = db.get(ProcurementRequirement, requirement_id)
    if req is None:
        raise NotFound("requirement_not_found", "Procurement requirement not found")
    return req


def _supplier_history(db: Session, supplier_ids: list[int]) -> dict[int, dict]:
    if not supplier_ids:
        return {}
    rfq_hist = {
        sid: (inv, resp)
        for sid, inv, resp in db.execute(
            select(
                RfqRecipient.supplier_id,
                func.count(RfqRecipient.id),
                func.count(RfqRecipient.id).filter(
                    RfqRecipient.response_status.in_(
                        [ResponseStatus.RESPONDED.value, ResponseStatus.DECLINED.value]
                    )
                ),
            )
            .join(Rfq, Rfq.id == RfqRecipient.rfq_id)
            .where(RfqRecipient.supplier_id.in_(supplier_ids), Rfq.sent_at.is_not(None))
            .group_by(RfqRecipient.supplier_id)
        )
    }
    pos = dict(
        db.execute(
            select(PurchaseOrder.supplier_id, func.count(PurchaseOrder.id))
            .where(
                PurchaseOrder.supplier_id.in_(supplier_ids),
                PurchaseOrder.status != PoStatus.CANCELLED.value,
            )
            .group_by(PurchaseOrder.supplier_id)
        ).all()
    )
    return {
        sid: {
            "rfqs_invited": rfq_hist.get(sid, (0, 0))[0],
            "rfqs_answered": rfq_hist.get(sid, (0, 0))[1],
            "purchase_orders": pos.get(sid, 0),
        }
        for sid in supplier_ids
    }


def scenario_for(db: Session, req: ProcurementRequirement, any_single_covers: bool):
    reasons = []
    reqs = [db.get(MaterialRequisition, ln.requisition_id) for ln in req.lines if ln.is_active]
    rb = min((r.required_by for r in reqs), default=None)
    urgent = [r.number for r in reqs if r.priority == Priority.URGENT.value]
    if req.material.is_critical:
        reasons.append(f"{req.material.code} is marked as a critical material")
    if urgent:
        reasons.append(f"Urgent requisition(s): {', '.join(urgent)}")
    if rb is not None and rb <= date.today() + timedelta(days=3):
        reasons.append(f"Required by {rb} (within 3 days)")
    if not any_single_covers:
        reasons.append("No single supplier can supply the full quantity")
    if req.material.is_critical:
        scenario = "CRITICAL"
    elif urgent or (rb is not None and rb <= date.today() + timedelta(days=3)):
        scenario = "URGENT"
    elif not any_single_covers:
        scenario = "PARTIAL"
    else:
        scenario = "NORMAL"
        reasons.append("Normal priority: price and terms weighted most")
    return scenario, reasons, rb


def candidates(db: Session, req: ProcurementRequirement) -> tuple[list[dict], Decimal, date | None]:
    """One row per quoted line (latest validated quotation per supplier) with derived facts."""
    need = req.procurement_quantity
    today = date.today()
    quotes = qsvc.current_validated(db, req.id)
    rb = qsvc.required_by(db, req)
    sids = sorted({q.supplier_id for q in quotes})
    hist = _supplier_history(db, sids)
    perf = performance.summaries(db, sids)
    rows: list[dict] = []
    for q in quotes:
        h = hist.get(q.supplier_id, {})
        p = perf.get(q.supplier_id, {})
        pf = {
            k: p.get(k)
            for k in (
                "effective_grade",
                "effective_score",
                "calculated_grade",
                "overridden",
                "delivery_score",
                "quality_score",
                "avg_days_late",
            )
        }
        if p.get("override"):
            pf["override_reason"] = p["override"]["reason"]
        if q.declined:
            rows.append(
                {
                    "candidate_id": None,
                    "quotation_id": q.id,
                    "quotation_number": q.number,
                    "supplier_id": q.supplier_id,
                    "supplier_code": q.supplier.code,
                    "supplier_name": q.supplier.legal_name,
                    "eligible": False,
                    "ineligible_reason": "Supplier declined",
                }
            )
            continue
        for it in qsvc.item_for_requirement(q):
            days = qsvc.effective_delivery_days(q, it)
            base_date = q.quote_date or q.created_at.date()
            eta = base_date + timedelta(days=days) if days is not None else None
            qty = it.quantity_offered or Decimal(0)
            tax = it.tax_percent or Decimal(0)
            price_incl_tax = (it.unit_price or Decimal(0)) * (1 + tax / 100)
            alloc_basis = min(qty, need) if qty > 0 else need
            freight = q.freight or Decimal(0)
            landed = price_incl_tax + (freight / alloc_basis if alloc_basis > 0 else 0)
            reason = None
            if it.unit_price is None or qty <= 0:
                reason = "Price or quantity missing"
            elif q.valid_until is not None and q.valid_until < today:
                reason = f"Quotation expired on {q.valid_until}"
            elif it.moq is not None and it.moq > need:
                reason = f"MOQ {_s(it.moq)} exceeds the quantity needed"
            rows.append(
                {
                    "candidate_id": it.id,
                    "quotation_id": q.id,
                    "quotation_number": q.number,
                    "revision_no": q.revision_no,
                    "supplier_id": q.supplier_id,
                    "supplier_code": q.supplier.code,
                    "supplier_name": q.supplier.legal_name,
                    "description": it.description,
                    "quantity_offered": _s(qty),
                    "covers_full_quantity": qty >= need,
                    "unit_price": _s(it.unit_price),
                    "tax_percent": _s(tax),
                    "freight": _s(freight),
                    "landed_unit_price": str(_q2(landed)),
                    "delivery_days": days,
                    "expected_delivery": eta.isoformat() if eta else None,
                    "meets_required_by": (eta <= rb) if (eta and rb) else None,
                    "payment_terms": q.payment_terms,
                    "payment_days": q.payment_days,
                    "moq": _s(it.moq),
                    "valid_until": q.valid_until.isoformat() if q.valid_until else None,
                    "complies_with_spec": it.complies_with_spec,
                    "deviation_note": it.deviation_note,
                    "quality_compliance": q.quality_compliance,
                    "currency": q.currency,
                    "open_warnings": [f["code"] for f in q.flags if f["severity"] == "warning"],
                    "supplier_history": h,
                    "performance": pf,
                    "is_new_supplier": h.get("purchase_orders", 0) == 0,
                    "eligible": reason is None,
                    "ineligible_reason": reason,
                }
            )
    return rows, need, rb


def _delivery_score(d: int, min_days: int, scenario: str, rb: date | None) -> Decimal:
    """URGENT: speed itself matters (relative to the fastest offer). Otherwise delivery only
    matters as far as it threatens the required-by date: on time = 100, then a linear penalty
    per day late relative to the time available; without a required-by date, a linear penalty
    per day slower than the fastest offer over a 30-day horizon."""
    if scenario == "URGENT":
        return Decimal(min_days + 1) / Decimal(d + 1) * 100
    if rb is not None:
        available = max((rb - date.today()).days, 7)
        late = (date.today() + timedelta(days=d) - rb).days
        if late <= 0:
            return Decimal(100)
        return max(Decimal(0), Decimal(100) - Decimal(100) * late / available)
    return max(Decimal(0), Decimal(100) - Decimal(100) * (d - min_days) / 30)


def _score(rows: list[dict], need: Decimal, scenario: str, rb: date | None) -> None:
    el = [r for r in rows if r["eligible"]]
    if not el:
        return
    landed = [Decimal(r["landed_unit_price"]) for r in el]
    min_landed = min(landed)
    days_known = [r["delivery_days"] for r in el if r["delivery_days"] is not None]
    pay_known = [r["payment_days"] for r in el if r["payment_days"] is not None]
    min_days = min(days_known) if days_known else None
    max_pay = max(pay_known) if pay_known else None
    for r in el:
        sc: dict[str, Decimal | None] = {}
        lp = Decimal(r["landed_unit_price"])
        sc["price"] = Decimal(100) if lp == 0 else min_landed / lp * 100
        d = r["delivery_days"]
        sc["delivery"] = _delivery_score(d, min_days, scenario, rb) if d is not None else Decimal(0)
        p = r["payment_days"]
        if p is None:
            sc["payment"] = Decimal(0)
        elif not max_pay:
            sc["payment"] = Decimal(100)
        else:
            sc["payment"] = Decimal(p) / Decimal(max_pay) * 100
        sc["quality"] = Decimal(100) if r["complies_with_spec"] is True else Decimal(0)
        sc["fulfilment"] = (
            min(Decimal(r["quantity_offered"]) / need, Decimal(1)) * 100
            if need > 0
            else Decimal(100)  # nothing left to buy (e.g. requirement already fulfilled)
        )
        hs = r.get("performance", {}).get("effective_score")
        sc["history"] = Decimal(hs) if hs is not None else None  # not rated: left out, not 0
        r["scores"] = {k: (None if v is None else str(_q2(v))) for k, v in sc.items()}
        r["missing_for_scoring"] = [
            k
            for k, missing in (
                ("delivery", d is None),
                ("payment", p is None),
                ("quality", r["complies_with_spec"] is None),
            )
            if missing
        ]


def _total_score(r: dict, weights: dict[str, int]) -> Decimal:
    """Weighted average over the criteria that have a score (an unrated supplier's missing
    history is excluded and the other weights renormalised, so new suppliers are not penalised)."""
    used = [k for k in CRITERIA if r["scores"].get(k) is not None and weights.get(k)]
    total_w = sum(weights[k] for k in used)
    if not total_w:
        return Decimal(0)
    return sum((Decimal(r["scores"][k]) * weights[k] for k in used), Decimal(0)) / Decimal(total_w)


def _option(kind: str, label: str, allocs: list[tuple[dict, Decimal]], need: Decimal, weights):
    lines = []
    total = Decimal(0)
    freight_seen: set[int] = set()
    allocated = Decimal(0)
    score_acc = Decimal(0)
    latest = None
    for r, qty in allocs:
        price = Decimal(r["unit_price"])
        tax = Decimal(r["tax_percent"])
        value = qty * price * (1 + tax / 100)
        freight = Decimal(0)
        if r["quotation_id"] not in freight_seen:
            freight = Decimal(r["freight"] or 0)
            freight_seen.add(r["quotation_id"])
        total += value + freight
        allocated += qty
        score_acc += qty * r["total_score"]
        d = r["delivery_days"]
        latest = d if latest is None or (d is not None and d > latest) else latest
        lines.append(
            {
                "candidate_id": r["candidate_id"],
                "quotation_item_id": r["candidate_id"],
                "quotation_id": r["quotation_id"],
                "quotation_number": r["quotation_number"],
                "supplier_id": r["supplier_id"],
                "supplier_code": r["supplier_code"],
                "quantity": _s(qty),
                "unit_price": r["unit_price"],
                "tax_percent": r["tax_percent"],
                "value": str(_q2(value)),
                "freight": str(_q2(freight)),
                "delivery_days": d,
            }
        )
    score = (score_acc / allocated) * (allocated / need) if allocated else Decimal(0)
    if any(r["delivery_days"] is None for r, _ in allocs):
        latest = None
    return {
        "kind": kind,
        "label": label,
        "allocations": lines,
        "allocated_quantity": _s(allocated),
        "unallocated_quantity": _s(max(need - allocated, Decimal(0))),
        "total_value": str(_q2(total)),
        "weighted_avg_unit_price": str(_q2(total / allocated)) if allocated else None,
        "latest_delivery_days": latest,
        "supplier_count": len({r["supplier_id"] for r, _ in allocs}),
        "score": str(_q2(score)),
    }


def _greedy(el: list[dict], need: Decimal, key) -> list[tuple[dict, Decimal]]:
    out: list[tuple[dict, Decimal]] = []
    used: set[int] = set()
    remaining = need
    for r in sorted(el, key=key):
        if remaining <= 0 or len(out) >= MAX_SPLIT_SUPPLIERS:
            break
        if r["supplier_id"] in used:
            continue
        qty = min(Decimal(r["quantity_offered"]), remaining)
        if r["moq"] is not None and qty < Decimal(r["moq"]):
            continue
        out.append((r, qty))
        used.add(r["supplier_id"])
        remaining -= qty
    return out


def _fill(subset: list[dict], need: Decimal) -> list[tuple[dict, Decimal]] | None:
    """Fill `need` from the subset, cheapest landed price first, honouring MOQ; every supplier
    in the subset must receive a quantity. None if the subset cannot cover the need."""
    out: list[tuple[dict, Decimal]] = []
    remaining = need
    for r in sorted(subset, key=lambda r: Decimal(r["landed_unit_price"])):
        if remaining <= 0:
            return None  # a supplier in the subset would get nothing: a smaller subset covers it
        qty = min(Decimal(r["quantity_offered"]), remaining)
        if r["moq"] is not None and qty < Decimal(r["moq"]):
            return None
        out.append((r, qty))
        remaining -= qty
    return out if remaining <= 0 else None


def _cost(allocs: list[tuple[dict, Decimal]]) -> Decimal:
    total = Decimal(0)
    seen: set[int] = set()
    for r, qty in allocs:
        total += qty * Decimal(r["unit_price"]) * (1 + Decimal(r["tax_percent"]) / 100)
        if r["quotation_id"] not in seen:
            total += Decimal(r["freight"] or 0)
            seen.add(r["quotation_id"])
    return total


def _optimal_cost(el: list[dict], need: Decimal) -> list[tuple[dict, Decimal]] | None:
    """Exhaustive search over supplier combinations (≤ MAX_SPLIT_SUPPLIERS) for the lowest total
    cost incl. tax and freight that covers the full quantity."""
    best: tuple[Decimal, int, list] | None = None
    by_supplier: dict[int, list[dict]] = {}
    for r in el:
        by_supplier.setdefault(r["supplier_id"], []).append(r)
    rows = [r for rs in by_supplier.values() for r in rs]
    for n in range(1, MAX_SPLIT_SUPPLIERS + 1):
        for subset in combinations(rows, n):
            if len({r["supplier_id"] for r in subset}) < n:
                continue
            allocs = _fill(list(subset), need)
            if allocs is None:
                continue
            key = (_cost(allocs), n)
            if best is None or key < best[:2]:
                best = (key[0], n, allocs)
    return best[2] if best else None


def _diversified(
    el: list[dict], need: Decimal, share_pct: int
) -> list[tuple[dict, Decimal]] | None:
    """Primary (best score) gets share_pct of the need, the next-best distinct supplier the rest."""
    ranked = sorted(el, key=lambda r: (-r["total_score"], Decimal(r["landed_unit_price"])))
    if len({r["supplier_id"] for r in ranked}) < 2:
        return None
    primary = ranked[0]
    secondary = next(r for r in ranked if r["supplier_id"] != primary["supplier_id"])
    q1 = min(
        Decimal(primary["quantity_offered"]),
        (need * share_pct / 100).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP),
    )
    q2 = min(Decimal(secondary["quantity_offered"]), need - q1)
    if q2 <= 0 or q1 + q2 < need:
        return None
    for r, q in ((primary, q1), (secondary, q2)):
        if r["moq"] is not None and q < Decimal(r["moq"]):
            return None
    return [(primary, q1), (secondary, q2)]


def build_options(
    rows: list[dict],
    need: Decimal,
    weights: dict[str, int],
    *,
    diversify_share: int | None = None,
) -> list[dict]:
    el = [r for r in rows if r["eligible"]]
    for r in el:
        r["total_score"] = _total_score(r, weights)
    options = []
    for r in el:
        if r["covers_full_quantity"]:
            options.append(
                _option(
                    "SINGLE", f"Single supplier: {r['supplier_code']}", [(r, need)], need, weights
                )
            )
    strategies = [
        ("best score first", lambda r: (-r["total_score"], Decimal(r["landed_unit_price"]))),
        (
            "lowest landed price first",
            lambda r: (Decimal(r["landed_unit_price"]), -r["total_score"]),
        ),
        (
            "fastest delivery first",
            lambda r: (
                r["delivery_days"] if r["delivery_days"] is not None else 10**6,
                Decimal(r["landed_unit_price"]),
            ),
        ),
    ]
    for name, key in strategies:
        allocs = _greedy(el, need, key)
        if len(allocs) >= 2 or (allocs and not allocs[0][0]["covers_full_quantity"]):
            parts = " + ".join(f"{r['supplier_code']} {_s(q)}" for r, q in allocs)
            kind = "SPLIT" if len(allocs) >= 2 else "PARTIAL"
            options.append(
                _option(kind, f"{kind.title()}: {parts} ({name})", allocs, need, weights)
            )
    best_cost = _optimal_cost(el, need)
    if best_cost is not None and len(best_cost) >= 2:
        parts = " + ".join(f"{r['supplier_code']} {_s(q)}" for r, q in best_cost)
        options.append(
            _option(
                "SPLIT",
                f"Split: {parts} (lowest total cost incl. freight)",
                best_cost,
                need,
                weights,
            )
        )
    if diversify_share is not None:
        div = _diversified(el, need, diversify_share)
        if div is not None:
            parts = " + ".join(f"{r['supplier_code']} {_s(q)}" for r, q in div)
            o = _option(
                "SPLIT",
                f"Diversified: {parts} (less dependence on one supplier)",
                div,
                need,
                weights,
            )
            o["diversified"] = True
            options.append(o)
    seen = set()
    unique = []
    for o in options:
        sig = tuple(sorted((a["candidate_id"], a["quantity"]) for a in o["allocations"]))
        if sig not in seen:
            seen.add(sig)
            unique.append(o)
    unique.sort(key=lambda o: (-Decimal(o["score"]), Decimal(o["total_value"])))
    for r in el:
        r["total_score"] = str(_q2(r["total_score"]))
    return unique[:MAX_OPTIONS]


def _risks(rows, options, rec, need, rb, uom) -> tuple[list[str], list[str]]:
    risks: list[str] = []
    missing: list[str] = []
    el = [r for r in rows if r["eligible"]]
    excluded = [r for r in rows if not r["eligible"]]
    if len(el) == 1:
        risks.append("Only one valid quotation — no price competition.")
    for r in excluded:
        risks.append(
            f"{r['supplier_code']} {r['quotation_number']} excluded: {r['ineligible_reason']}."
        )
    for r in el:
        pf = r.get("performance") or {}
        if pf.get("effective_score") is None:
            missing.append(
                f"{r['supplier_code']} has no rated performance history yet; history is left "
                "out of its score (not counted against it)."
            )
        if r.get("missing_for_scoring"):
            missing.append(
                f"{r['supplier_code']}: {', '.join(r['missing_for_scoring'])} not stated "
                "(scored 0 for that criterion)."
            )
    if rec is not None:
        o = options[rec]
        by_id = {r["candidate_id"]: r for r in el}
        for a in o["allocations"]:
            r = by_id[a["candidate_id"]]
            if r["is_new_supplier"]:
                risks.append(
                    f"{r['supplier_code']} has no purchase history with Apex (new supplier)."
                )
            pf = r.get("performance") or {}
            if pf.get("overridden"):
                risks.append(
                    f"{r['supplier_code']} rating is a manager override: grade "
                    f"{pf['effective_grade']} (calculated {pf['calculated_grade']}) — "
                    f"{pf.get('override_reason')}."
                )
            elif pf.get("effective_grade") in ("C", "D"):
                risks.append(
                    f"{r['supplier_code']} is rated {pf['effective_grade']} on verified "
                    f"performance (score {pf['effective_score']})."
                )
            if pf.get("delivery_score") is not None and Decimal(pf["delivery_score"]) < 80:
                risks.append(
                    f"{r['supplier_code']} delivery reliability is {pf['delivery_score']}"
                    + (
                        f"; late orders averaged {pf['avg_days_late']} days late"
                        if pf.get("avg_days_late")
                        else ""
                    )
                    + "."
                )
            if pf.get("quality_score") is not None and Decimal(pf["quality_score"]) < 95:
                risks.append(f"{r['supplier_code']} quality acceptance is {pf['quality_score']}.")
            if r["meets_required_by"] is False:
                risks.append(
                    f"{r['supplier_code']} expected delivery {r['expected_delivery']} is after the "
                    f"required-by date {rb}."
                )
            if r["complies_with_spec"] is False:
                risks.append(
                    f"{r['supplier_code']} deviates from the specification: {r['deviation_note']}."
                )
            elif r["complies_with_spec"] is None:
                risks.append(f"{r['supplier_code']} has not confirmed specification compliance.")
            if r["valid_until"] and date.fromisoformat(
                r["valid_until"]
            ) <= date.today() + timedelta(days=3):
                risks.append(
                    f"{r['supplier_code']} quotation is valid only until {r['valid_until']}."
                )
            if r["open_warnings"]:
                risks.append(
                    f"{r['supplier_code']} quotation was validated with warnings: "
                    f"{', '.join(sorted(set(r['open_warnings'])))}."
                )
        if Decimal(o["unallocated_quantity"]) > 0:
            risks.append(
                f"{o['unallocated_quantity']} {uom} of {_s(need)} {uom} cannot be covered by "
                "current quotations."
            )
        if o["supplier_count"] > 1:
            risks.append(
                f"Split across {o['supplier_count']} suppliers: each delivery is tracked "
                "separately."
            )
    return risks, missing


# ---------------------------------------------------------------- explanation
def _template(facts: dict) -> dict:
    opts = facts["options"]
    uom = facts["requirement"]["uom"]
    if not opts:
        return {
            "summary": "No eligible quotation can be recommended yet.",
            "tradeoffs": [],
            "risks": facts["risks"],
            "missing_information": facts["missing_information"],
        }
    top = opts[0]
    w = ", ".join(f"{k} {v}%" for k, v in facts["weights"].items())
    days = top["latest_delivery_days"]
    summary = (
        f"Recommended: {top['label']}. Total ₹{top['total_value']} for "
        f"{top['allocated_quantity']} {uom} (weighted average ₹{top['weighted_avg_unit_price']}/"
        f"{uom} incl. tax and freight)"
        + (
            f", latest delivery in {days} days"
            if days is not None
            else ", delivery time not stated"
        )
        + f". Scenario {facts['scenario']} — weights: {w}."
    )
    tradeoffs = []
    for o in opts[1:3]:
        diff = Decimal(o["total_value"]) - Decimal(top["total_value"])
        part = f"{o['label']}: ₹{o['total_value']} (" + (
            f"₹{abs(diff):f} more"
            if diff > 0
            else f"₹{abs(diff):f} less"
            if diff < 0
            else "same cost"
        )
        if o["latest_delivery_days"] is not None and top["latest_delivery_days"] is not None:
            dd = o["latest_delivery_days"] - top["latest_delivery_days"]
            part += (
                f", {abs(dd)} days {'slower' if dd > 0 else 'faster'}" if dd else ", same delivery"
            )
        part += f"), score {o['score']} vs {top['score']}."
        tradeoffs.append(part)
    return {
        "summary": summary,
        "tradeoffs": tradeoffs,
        "risks": facts["risks"],
        "missing_information": facts["missing_information"],
    }


EXPLAIN_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "summary": {"type": "STRING"},
        "tradeoffs": {"type": "ARRAY", "items": {"type": "STRING"}},
        "risks": {"type": "ARRAY", "items": {"type": "STRING"}},
        "missing_information": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": ["summary", "tradeoffs", "risks", "missing_information"],
}

EXPLAIN_SYSTEM = """You explain a supplier recommendation to an industrial procurement manager.
The ranking and every number were computed by the system and are in the JSON facts.
Rules:
- Explain why the top-ranked option (options[0]) is recommended and the main trade-offs versus
  the alternatives, in plain business English, concisely (summary ≤ 90 words; each bullet ≤ 35).
- Use ONLY numbers that appear in the facts, written exactly as they appear there. Do not
  calculate new figures (no new differences, percentages or totals) and do not round.
- Do not change the ranking, invent supplier qualities, or claim history that is not in facts.
- Include every risk and missing-information item from the facts (you may rephrase).
- You do not approve or place purchases; a human manager decides."""

_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _allowed_numbers(facts: dict) -> set[Decimal]:
    out: set[Decimal] = set()
    for m in _NUM.finditer(json.dumps(facts, default=str)):
        d = qsvc._dec(m.group(0))
        if d is None:
            continue
        out.add(d.normalize())
        for places in (0, 1, 2):
            out.add(d.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP).normalize())
    out.update(Decimal(i) for i in range(0, 11))
    return out


def ungrounded_numbers(text: str, facts: dict) -> list[str]:
    allowed = _allowed_numbers(facts)
    bad = []
    for m in _NUM.finditer(text):
        d = qsvc._dec(m.group(0))
        if d is not None and d.normalize() not in allowed:
            bad.append(m.group(0))
    return bad


def explain(facts: dict) -> tuple[dict, str, str | None, str | None]:
    """→ (explanation, source AI|TEMPLATE, model, note)."""
    template = _template(facts)
    if not facts["options"]:
        return template, "TEMPLATE", None, None
    try:
        out = ai.generate_json(
            system=EXPLAIN_SYSTEM,
            parts=[ai.text_part("FACTS:\n" + json.dumps(facts, default=str, ensure_ascii=False))],
            schema=EXPLAIN_SCHEMA,
            max_output_tokens=2048,
        )
    except ai.AIUnavailable:
        return template, "TEMPLATE", None, "AI not configured"
    except ai.AIError as e:
        return template, "TEMPLATE", None, f"AI explanation failed: {e}"[:300]
    text = " ".join(
        [str(out.get("summary", ""))]
        + [str(x) for k in ("tradeoffs", "risks", "missing_information") for x in out.get(k) or []]
    )
    bad = ungrounded_numbers(text, facts)
    if bad or not str(out.get("summary", "")).strip():
        note = (
            f"AI text discarded: it stated figures not in the computed data ({', '.join(bad[:5])})"
            if bad
            else "AI returned an empty summary"
        )
        return template, "TEMPLATE", ai.model_name(), note
    expl = {
        "summary": str(out["summary"]).strip(),
        "tradeoffs": [str(x) for x in out.get("tradeoffs") or []],
        # deterministic risks are always shown; AI may add wording but not remove items
        "risks": facts["risks"],
        "missing_information": facts["missing_information"],
        "ai_risk_notes": [str(x) for x in out.get("risks") or []],
    }
    return expl, "AI", ai.model_name(), None


def _diversify_share(db: Session, scenario: str, rows: list[dict], weights) -> int | None:
    """Offer a diversified split for critical materials, or when the best-scored eligible
    supplier is weakly rated (C/D)."""
    el = [r for r in rows if r["eligible"]]
    if len({r["supplier_id"] for r in el}) < 2:
        return None
    best = max(el, key=lambda r: _total_score(r, weights))
    weak = (best.get("performance") or {}).get("effective_grade") in ("C", "D")
    if scenario == "CRITICAL" or weak:
        return cfg.get(db, "allocation.diversify_primary_share_percent")
    return None


# ---------------------------------------------------------------- public API
def comparison(db: Session, requirement_id: int) -> dict:
    req = _load_req(db, requirement_id)
    rows, need, rb = candidates(db, req)
    any_single = any(r["eligible"] and r["covers_full_quantity"] for r in rows)
    scenario, reasons, _ = scenario_for(db, req, any_single)
    weights = WEIGHTS[scenario]
    _score(rows, need, scenario, rb)
    for r in rows:
        if r["eligible"]:
            r["total_score"] = str(_q2(_total_score(r, weights)))
    return {
        "requirement_id": req.id,
        "requirement_number": req.number,
        "requirement_status": req.status,
        "material": {"id": req.material.id, "code": req.material.code, "name": req.material.name},
        "uom": req.material.uom,
        "quantity_needed": _s(need),
        "required_by": rb.isoformat() if rb else None,
        "scenario": scenario,
        "scenario_reasons": reasons,
        "weights": weights,
        "rows": rows,
    }


def recommend(db: Session, *, actor: User, requirement_id: int) -> PurchaseRecommendation:
    req = _load_req(db, requirement_id)
    if req.status not in ("FINALISED", "RFQ_IN_PROGRESS"):
        raise DomainError(
            "invalid_status", f"{req.number} is {req.status}; recommendations need a finalised one"
        )
    rows, need, rb = candidates(db, req)
    if not any(r["eligible"] for r in rows):
        raise DomainError(
            "no_valid_quotations",
            "No validated, unexpired quotations to compare for this requirement",
        )
    any_single = any(r["eligible"] and r["covers_full_quantity"] for r in rows)
    scenario, reasons, _ = scenario_for(db, req, any_single)
    weights = WEIGHTS[scenario]
    _score(rows, need, scenario, rb)
    options = build_options(
        rows, need, weights, diversify_share=_diversify_share(db, scenario, rows, weights)
    )
    rec = 0 if options else None
    uom = req.material.uom
    risks, missing = _risks(rows, options, rec, need, rb, uom)
    facts = {
        "requirement": {
            "number": req.number,
            "material": f"{req.material.code} {req.material.name}",
            "uom": uom,
            "quantity_needed": _s(need),
            "required_by": rb.isoformat() if rb else None,
        },
        "scenario": scenario,
        "scenario_reasons": reasons,
        "weights": weights,
        "candidates": [
            {
                k: r.get(k)
                for k in (
                    "supplier_code",
                    "quotation_number",
                    "quantity_offered",
                    "unit_price",
                    "tax_percent",
                    "freight",
                    "landed_unit_price",
                    "delivery_days",
                    "expected_delivery",
                    "meets_required_by",
                    "payment_terms",
                    "payment_days",
                    "valid_until",
                    "complies_with_spec",
                    "quality_compliance",
                    "is_new_supplier",
                    "performance",
                    "scores",
                    "total_score",
                    "eligible",
                    "ineligible_reason",
                )
            }
            for r in rows
        ],
        "options": options[:3],
        "risks": risks,
        "missing_information": missing,
    }
    explanation, source, model, note = explain(facts)
    r = PurchaseRecommendation(
        requirement_id=req.id,
        requirement_version=req.version,
        quantity_needed=need,
        scenario=scenario,
        scenario_reasons=reasons,
        weights=weights,
        candidates=audit._jsonable(rows),
        options=audit._jsonable(options),
        recommended_option=rec,
        risks=risks,
        missing_information=missing,
        explanation=explanation,
        explanation_source=source,
        ai_model=model,
        ai_note=note,
        created_by_id=actor.id,
    )
    db.add(r)
    db.flush()
    audit.record(
        db,
        actor=actor,
        action="recommendation.create",
        entity_type="procurement_requirement",
        entity_id=req.id,
        after={
            "recommendation_id": r.id,
            "scenario": scenario,
            "recommended": options[0]["label"] if options else None,
            "explanation_source": source,
        },
    )
    db.commit()
    db.refresh(r)
    return r


def latest(db: Session, requirement_id: int) -> PurchaseRecommendation | None:
    return db.scalars(
        select(PurchaseRecommendation)
        .where(PurchaseRecommendation.requirement_id == requirement_id)
        .order_by(PurchaseRecommendation.id.desc())
        .limit(1)
    ).first()


def comparison_xlsx(db: Session, requirement_id: int) -> tuple[str, bytes]:
    """Excel export of the comparison sheet (the database stays the source of truth)."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    data = comparison(db, requirement_id)
    wb = Workbook()
    ws = wb.active
    ws.title = "Comparison"
    ws.append([f"Quotation comparison — {data['requirement_number']}"])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append(["Material", f"{data['material']['code']} {data['material']['name']}"])
    ws.append(["Quantity needed", f"{data['quantity_needed']} {data['uom']}"])
    ws.append(["Required by", data["required_by"] or "-"])
    ws.append(["Scenario", data["scenario"], "; ".join(data["scenario_reasons"])])
    ws.append(["Weights", ", ".join(f"{k} {v}%" for k, v in data["weights"].items())])
    ws.append([])
    cols = [
        ("Supplier", "supplier_code"),
        ("Supplier name", "supplier_name"),
        ("Quotation", "quotation_number"),
        ("Revision", "revision_no"),
        ("Qty offered", "quantity_offered"),
        ("Unit price", "unit_price"),
        ("Tax %", "tax_percent"),
        ("Freight", "freight"),
        ("Landed unit price", "landed_unit_price"),
        ("Delivery days", "delivery_days"),
        ("Expected delivery", "expected_delivery"),
        ("Meets required-by", "meets_required_by"),
        ("Payment terms", "payment_terms"),
        ("MOQ", "moq"),
        ("Valid until", "valid_until"),
        ("Complies with spec", "complies_with_spec"),
        ("Deviation", "deviation_note"),
        ("Quality compliance", "quality_compliance"),
        ("New supplier", "is_new_supplier"),
        ("Rating", "rating"),
        ("History score", "history_score"),
        ("Score", "total_score"),
        ("Eligible", "eligible"),
        ("Not eligible because", "ineligible_reason"),
    ]
    ws.append([c for c, _ in cols])
    for cell in ws[ws.max_row]:
        cell.font = Font(bold=True)
    num = {"quantity_offered", "unit_price", "tax_percent", "freight", "landed_unit_price", "moq"}
    for r in data["rows"]:
        out = []
        pf = r.get("performance") or {}
        r = {
            **r,
            "rating": (pf.get("effective_grade") or "-")
            + (" (override)" if pf.get("overridden") else ""),
            "history_score": pf.get("effective_score"),
        }
        for _, k in cols:
            v = r.get(k)
            if k in num and v is not None:
                v = float(Decimal(v))
            elif isinstance(v, bool):
                v = "Yes" if v else "No"
            out.append(v)
        ws.append(out)
    for col in ws.columns:
        ws.column_dimensions[col[0].column_letter].width = 16
    buf = io.BytesIO()
    wb.save(buf)
    return f"comparison-{data['requirement_number']}.xlsx", buf.getvalue()
