"""Turns the curated data files into exactly what the production prompt paths consume.

* Quotations: the model input is built by the production `quotations.build_sources()` and
  `quotations._context()`, fed with lightweight stand-ins for the ORM objects (no database).
* Recommendation facts: candidate rows shaped like `recommendations.candidates()` output go
  through the production `_score`, `build_options` and `_risks`, and the facts dict is assembled
  key-for-key as in `recommendations.recommend()`.
* Performance facts: hand-curated dicts in the shape of `performance._facts()`.
"""

from __future__ import annotations

import contextlib
import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from app.services import quotations as qsvc
from app.services import recommendations as rsvc

DATA = Path(__file__).parent / "data"


# ------------------------------------------------------------------ quotations
def load_quotation_cases() -> list[dict]:
    out = []
    for d in sorted((DATA / "quotations").iterdir()):
        f = d / "case.json"
        if f.exists():
            c = json.loads(f.read_text())
            c["_dir"] = str(d)
            out.append(c)
    return out


@contextlib.contextmanager
def _patched(obj, name, value):
    old = getattr(obj, name)
    setattr(obj, name, value)
    try:
        yield
    finally:
        setattr(obj, name, old)


def extraction_inputs(case: dict) -> dict:
    """→ {context, parts, texts, unverifiable, skipped} via the production builders."""
    d = Path(case["_dir"])
    cx = case["context"]
    docs = [
        SimpleNamespace(
            attachment=SimpleNamespace(
                filename=a["filename"],
                content_type=a["content_type"],
                storage_key=str(d / a["filename"]),
            )
        )
        for a in case["attachments"]
    ]
    material = SimpleNamespace(
        code=cx["material_code"],
        name=cx["material_name"],
        uom=cx["uom"],
        specifications={},
    )
    q = SimpleNamespace(
        documents=docs,
        requirement=SimpleNamespace(material=material),
        rfq=SimpleNamespace(number=f"RFQ-EVAL-{case['id']}", specification=cx["specification"]),
        supplier=SimpleNamespace(legal_name=cx["supplier"]),
    )
    comm = SimpleNamespace(
        channel=case["channel"], subject=case.get("subject"), body=case.get("body") or ""
    )
    with (
        _patched(qsvc.storage, "load", lambda key: Path(key).read_bytes()),
        _patched(qsvc, "requested_quantity", lambda _q: Decimal(str(cx["quantity"]))),
        _patched(qsvc, "required_by", lambda _db, _req: cx["required_by"]),
    ):
        parts, texts, unverifiable, skipped = qsvc.build_sources(q, comm)
        context = qsvc._context(None, q)
    return {
        "context": context,
        "parts": parts,
        "texts": texts,
        "unverifiable": unverifiable,
        "skipped": skipped,
    }


# ------------------------------------------------------------------ recommendation facts
def load_recommendation_fixtures() -> list[dict]:
    return json.loads((DATA / "explanations" / "recommendation.json").read_text())["fixtures"]


def _d(v) -> Decimal:
    return Decimal(str(v))


def _row(i: int, c: dict, need: Decimal, rb: date | None, today: date) -> dict:
    qty = _d(c["qty"])
    tax = _d(c["tax"])
    price_incl_tax = _d(c["price"]) * (1 + tax / 100)
    alloc_basis = min(qty, need) if qty > 0 else need
    freight = _d(c.get("freight") or 0)
    landed = price_incl_tax + (freight / alloc_basis if alloc_basis > 0 else 0)
    days = c.get("days")
    eta = today + timedelta(days=days) if days is not None else None
    valid = today + timedelta(days=c.get("valid_in_days", 20))
    p = c.get("perf") or {}
    pf = {
        "effective_grade": p.get("grade", "NOT_RATED"),
        "effective_score": p.get("score"),
        "calculated_grade": p.get("calc_grade", p.get("grade", "NOT_RATED")),
        "overridden": bool(p.get("overridden")),
        "delivery_score": p.get("delivery"),
        "quality_score": p.get("quality"),
        "avg_days_late": p.get("avg_days_late"),
    }
    if p.get("reason"):
        pf["override_reason"] = p["reason"]
    reason = c.get("ineligible_reason")
    pos = 0 if c.get("new_supplier") else 5
    return {
        "candidate_id": 100 + i,
        "quotation_id": 200 + i,
        "quotation_number": f"QT-2026-{200 + i:04d}",
        "revision_no": 1,
        "supplier_id": 300 + i,
        "supplier_code": c["code"],
        "supplier_name": c["code"],
        "description": None,
        "quantity_offered": rsvc._s(qty),
        "covers_full_quantity": qty >= need,
        "unit_price": rsvc._s(_d(c["price"])),
        "tax_percent": rsvc._s(tax),
        "freight": rsvc._s(freight),
        "landed_unit_price": str(rsvc._q2(landed)),
        "delivery_days": days,
        "expected_delivery": eta.isoformat() if eta else None,
        "meets_required_by": (eta <= rb) if (eta and rb) else None,
        "payment_terms": c.get("pay_terms"),
        "payment_days": c.get("pay_days"),
        "moq": None,
        "valid_until": valid.isoformat(),
        "complies_with_spec": c.get("complies"),
        "deviation_note": c.get("deviation_note"),
        "quality_compliance": None,
        "currency": "INR",
        "open_warnings": c.get("open_warnings", []),
        "supplier_history": {"rfqs_invited": 4, "rfqs_answered": 3, "purchase_orders": pos},
        "performance": pf,
        "is_new_supplier": pos == 0,
        "eligible": reason is None,
        "ineligible_reason": reason,
    }


def recommendation_facts(fx: dict, today: date | None = None) -> dict:
    """Production pipeline from candidate rows to the facts dict sent to the model."""
    today = today or date.today()
    need = _d(fx["need"])
    rb = today + timedelta(days=fx["required_in_days"]) if fx.get("required_in_days") else None
    rows = [_row(i, c, need, rb, today) for i, c in enumerate(fx["candidates"])]
    scenario = fx["scenario"]
    weights = rsvc.WEIGHTS[scenario]
    rsvc._score(rows, need, scenario, rb)
    options = rsvc.build_options(rows, need, weights, diversify_share=fx.get("diversify"))
    rec = 0 if options else None
    risks, missing = rsvc._risks(rows, options, rec, need, rb, fx["uom"])
    return {
        "requirement": {
            "number": f"PR-EVAL-{fx['id']}",
            "material": fx["material"],
            "uom": fx["uom"],
            "quantity_needed": rsvc._s(need),
            "required_by": rb.isoformat() if rb else None,
        },
        "scenario": scenario,
        "scenario_reasons": fx["reasons"],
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


# ------------------------------------------------------------------ performance facts
def load_performance_fixtures() -> list[dict]:
    return json.loads((DATA / "explanations" / "performance.json").read_text())["fixtures"]
