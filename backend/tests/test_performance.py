"""Phase 5: supplier performance from verified records, rating overrides, advanced allocation
options and operational reports."""

import json
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.core.db import SessionLocal, engine
from app.models import AuditLog, SupplierPerformance
from app.services import ai, performance
from app.services import recommendations as rec
from tests import test_receiving
from tests.test_purchasing import FakeAI
from tests.test_receiving import inspect, ordered_po, receive

ctx = test_receiving.ctx  # same users/site fixture as Phase 4


def D(x):
    return Decimal(str(x))


def set_setting(api, key, value):
    r = api.client.put(
        f"/api/v1/settings/{key}", json={"value": value, "reason": "test"}, headers=api.admin
    )
    assert r.status_code == 200, r.text


@pytest.fixture
def small_samples(api):
    set_setting(api, "supplier.min_sample_deliveries", 1)
    set_setting(api, "supplier.min_sample_inspections", 1)


def perf(api, sid, headers=None):
    return api.get(f"/suppliers/{sid}/performance", headers=headers).json()


# ---------------------------------------------------------------- metrics & snapshots
def test_metrics_from_verified_records_and_snapshots(api, ctx, small_samples):
    o = ordered_po(api, ctx, qty="300", price="720", delivery_days=7)
    sid = o["supplier"]["id"]
    grn = receive(api, ctx, o["po_id"], "300")
    inspect(api, ctx, grn, "280", "20", reason="thickness out of tolerance")

    p = perf(api, sid, headers=ctx["buyer"])
    latest = p["latest"]
    m = latest["metrics"]
    assert m["delivery"]["pos_evaluated"] == 1 and m["delivery"]["pos_fully_on_time"] == 1
    assert latest["delivery_score"] == "100.00"
    assert m["quality"]["lots_inspected"] == 1 and m["quality"]["lots_with_rejection"] == 1
    assert latest["quality_score"] == "93.33"  # 280 / 300
    # one competitor-less quotation and one RFQ: below the sample → not scored, not zero
    assert latest["price_score"] is None and latest["responsiveness_score"] is None
    assert set(m["not_scored"]) == {"price", "responsiveness"}
    # (100 × 35 + 93.33 × 35) / 70, weights renormalised over the scored metrics
    assert latest["score"] == "96.67" and latest["grade"] == "A"
    assert p["summary"]["effective_grade"] == "A" and not p["summary"]["overridden"]
    assert any(h["trigger"].startswith("INSPECTION:") for h in p["history"])

    # recalculating unchanged facts does not add a snapshot
    n = len(p["history"])
    api.post(f"/suppliers/{sid}/performance/recalculate", headers=ctx["buyer"], expect=200)
    assert len(perf(api, sid)["history"]) == n

    # the comparison sheet now carries the supplier's verified history
    rows = api.get(f"/requirements/{o['requirement_id']}/comparison").json()["rows"]
    assert rows[0]["performance"]["effective_grade"] == "A"
    assert rows[0]["scores"]["history"] == "96.67"

    # snapshots are immutable history
    with engine.connect() as c, pytest.raises(DBAPIError):
        c.execute(text("UPDATE supplier_performance SET grade = 'D'"))


def test_late_and_overdue_deliveries_reduce_reliability(api, ctx, small_samples):
    o = ordered_po(api, ctx, qty="300", delivery_days=2)
    sid = o["supplier"]["id"]
    with SessionLocal() as db:
        not_due = performance.calculate(db, sid)
        assert not_due["metrics"]["delivery"]["pos_not_yet_due"] == 1
        assert not_due["grade"] == "NOT_RATED"  # no history yet — never a penalty
    receive(api, ctx, o["po_id"], "100")  # on time, a third of the order
    with SessionLocal() as db:
        later = performance.calculate(db, sid, today=date.today() + timedelta(days=10))
    d = later["metrics"]["delivery"]
    assert d["pos_late"] == 1 and d["pos_overdue_open"] == 1
    assert d["score"] == "33.33" and d["avg_days_late"] == "8"


# ---------------------------------------------------------------- overrides
def test_rating_override_rules_and_history(api, ctx, small_samples):
    o = ordered_po(api, ctx, qty="100", delivery_days=7)
    sid = o["supplier"]["id"]
    grn = receive(api, ctx, o["po_id"], "100")
    inspect(api, ctx, grn, "100", "0")
    before = perf(api, sid)
    assert before["summary"]["calculated_grade"] == "A"

    body = {"grade": "C", "reason": "Repeated documentation lapses at the gate"}
    r = api.client.post(f"/api/v1/suppliers/{sid}/rating-override", json=body, headers=ctx["buyer"])
    assert r.status_code == 403  # procurement managers only
    r = api.client.post(
        f"/api/v1/suppliers/{sid}/rating-override",
        json={"grade": "C", "reason": "bad"},
        headers=ctx["manager"],
    )
    assert r.status_code == 422  # reason is mandatory and meaningful

    p = api.post(
        f"/suppliers/{sid}/rating-override", body, headers=ctx["manager"], expect=200
    ).json()
    s = p["summary"]
    assert s["effective_grade"] == "C" and s["overridden"] and s["calculated_grade"] == "A"
    assert s["effective_score"] == "62.50" and s["override"]["reason"] == body["reason"]
    # the calculated rating and the facts are untouched
    assert p["latest"]["id"] == before["latest"]["id"] and p["latest"]["grade"] == "A"
    assert p["overrides"][0]["calculated_grade"] == "A"
    with SessionLocal() as db:
        a = db.scalars(select(AuditLog).where(AuditLog.action == "supplier.rating_override")).one()
        assert a.reason == body["reason"] and a.after["override_grade"] == "C"

    # recommendations use the override and say so
    rows = api.get(f"/requirements/{o['requirement_id']}/comparison").json()["rows"]
    assert rows[0]["scores"]["history"] == "62.50"

    p = api.post(
        f"/suppliers/{sid}/rating-override",
        {"grade": None, "reason": "Documentation issues resolved after audit"},
        headers=ctx["manager"],
        expect=200,
    ).json()
    assert p["summary"]["effective_grade"] == "A" and not p["summary"]["overridden"]
    assert [x["override_grade"] for x in p["overrides"]] == [None, "C"]
    r = api.client.post(
        f"/api/v1/suppliers/{sid}/rating-override",
        json={"grade": None, "reason": "Clearing a second time"},
        headers=ctx["manager"],
    )
    assert r.status_code == 400 and r.json()["error"]["code"] == "no_override"
    with engine.connect() as c, pytest.raises(DBAPIError):
        c.execute(text("DELETE FROM supplier_rating_overrides"))


def test_expired_override_falls_back_to_calculated(api, ctx):
    o = ordered_po(api, ctx, qty="10")
    sid = o["supplier"]["id"]
    api.post(
        f"/suppliers/{sid}/rating-override",
        {
            "grade": "B",
            "reason": "Known good supplier from the old ERP",
            "valid_until": str(date.today()),
        },
        headers=ctx["manager"],
        expect=200,
    )
    assert perf(api, sid)["summary"]["effective_grade"] == "B"  # NOT_RATED supplier, override
    with SessionLocal() as db:
        s = performance._summary(
            performance.latest_snapshot(db, sid),
            performance._latest_overrides(db, [sid])[sid],
            date.today() + timedelta(days=1),
        )
    assert s["effective_grade"] == "NOT_RATED" and not s["overridden"]


# ---------------------------------------------------------------- explanation
def test_explanation_grounded_or_template(api, ctx, small_samples, monkeypatch):
    o = ordered_po(api, ctx, qty="300", delivery_days=7)
    sid = o["supplier"]["id"]
    grn = receive(api, ctx, o["po_id"], "300")
    inspect(api, ctx, grn, "280", "20", reason="thickness")
    fake = FakeAI(monkeypatch)
    fake.responses.append(
        {
            "summary": "Grade A (score 96.67): on-time deliveries; quality acceptance 93.33.",
            "strengths": ["All purchase orders on time."],
            "concerns": ["1 of 1 inspected lots had rejections."],
        }
    )
    p = api.post(f"/suppliers/{sid}/performance/explain", headers=ctx["buyer"], expect=200).json()
    assert p["explanation"]["source"] == "AI"
    assert "96.67" in p["explanation"]["explanation"]["summary"]
    fake.responses.append(
        {
            "summary": "Delivers 12% faster than peers and saves ₹40,000.",
            "strengths": [],
            "concerns": [],
        }
    )
    p = api.post(f"/suppliers/{sid}/performance/explain", headers=ctx["buyer"], expect=200).json()
    e = p["explanation"]
    assert e["source"] == "TEMPLATE" and "40,000" in e["ai_note"]
    assert e["explanation"]["summary"].startswith("Calculated grade A (score 96.67)")
    fake.responses.append(ai.AIUnavailable("no key"))
    p = api.post(f"/suppliers/{sid}/performance/explain", headers=ctx["buyer"], expect=200).json()
    assert p["explanation"]["ai_note"] == "AI not configured"
    assert any(
        "Price competitiveness not scored" in c for c in p["explanation"]["explanation"]["concerns"]
    )


# ---------------------------------------------------------------- allocation (unit level)
def _row(code, price, qty, freight=0, moq=None, history=None, total=None):
    return {
        "candidate_id": hash(code) % 10000,
        "quotation_id": hash(code) % 10000,
        "quotation_number": f"QT-{code}",
        "supplier_id": hash(code) % 10000,
        "supplier_code": code,
        "unit_price": str(price),
        "tax_percent": "0",
        "freight": str(freight),
        "quantity_offered": str(qty),
        "landed_unit_price": str(D(price) + D(freight) / min(D(qty), D(100))),
        "moq": None if moq is None else str(moq),
        "delivery_days": 7,
        "covers_full_quantity": D(qty) >= 100,
        "eligible": True,
        "total_score": D(total) if total is not None else D(50),
        "performance": {"effective_score": history},
    }


def test_optimal_cost_beats_greedy_when_freight_is_amortised_wrongly():
    # Greedy by landed price picks B for the last 30 (freight spread over 100 units looks
    # cheap) but on 30 units C is cheaper: exhaustive search finds A 70 + C 30 = 9300.
    a, b, c = _row("A", 90, 70), _row("B", 92, 100, freight=300), _row("C", 100, 30)
    best = rec._optimal_cost([a, b, c], D(100))
    assert {r["supplier_code"]: q for r, q in best} == {"A": D(70), "C": D(30)}
    assert rec._cost(best) == D(9300)
    greedy = rec._greedy([a, b, c], D(100), key=lambda r: D(r["landed_unit_price"]))
    assert rec._cost(greedy) == D(9360)


def test_diversified_split_and_history_renormalisation():
    a, b = _row("A", 100, 100, total=80), _row("B", 101, 100, total=70)
    div = rec._diversified([a, b], D(100), 70)
    assert [(r["supplier_code"], q) for r, q in div] == [("A", D(70)), ("B", D(30))]
    # an unrated supplier's history is left out, not scored as zero
    w = rec.WEIGHTS["NORMAL"]
    base = {
        "price": "100",
        "delivery": "100",
        "quality": "100",
        "fulfilment": "100",
        "payment": "100",
    }
    new = {"scores": {**base, "history": None}}
    weak = {"scores": {**base, "history": "40"}}
    assert rec._total_score(new, w) == D(100)
    assert rec._total_score(weak, w) == D(94)  # (90 × 100 + 10 × 40) / 100


# ---------------------------------------------------------------- reports
def test_reports_content_permissions_and_export(api, ctx, small_samples):
    o = ordered_po(api, ctx, qty="300", price="720", delivery_days=7)
    grn = receive(api, ctx, o["po_id"], "300")

    names = [r["name"] for r in api.get("/reports", headers=ctx["wh"]).json()]
    assert names == ["inventory"]
    assert api.client.get("/api/v1/reports/finance", headers=ctx["wh"]).status_code == 403
    assert api.client.get("/api/v1/reports/nope", headers=ctx["wh"]).status_code == 404

    inv = api.get("/reports/inventory", headers=ctx["wh"]).json()
    k = {x["key"]: x["value"] for x in inv["kpis"]}
    assert k["quarantine"] == 1
    stock = next(t for t in inv["tables"] if t["key"] == "stock")["rows"]
    assert any(D(r["quarantine"]) == 300 for r in stock)

    inspect(api, ctx, grn, "280", "20", reason="thickness")
    proc = api.get("/reports/procurement", headers=ctx["buyer"]).json()
    pk = {x["key"]: x["value"] for x in proc["kpis"]}
    assert pk["confirmed_30d"] == 1 and pk["confirmed_value_30d"] == "216000.00"
    assert pk["delayed"] == 0

    sup = api.get("/reports/suppliers", headers=ctx["buyer"]).json()
    row = next(t for t in sup["tables"] if t["key"] == "scorecard")["rows"][0]
    assert row["grade"] == "A" and row["quality"] == "93.33"

    api.client.post(
        "/api/v1/invoices",
        data={
            "payload": json.dumps(
                {
                    "po_id": o["po_id"],
                    "supplier_invoice_no": "INV-9",
                    "invoice_date": str(date.today()),
                    "stated_total": "216000",
                    "freight": "0",
                    "lines": [
                        {
                            "po_line_no": 1,
                            "quantity": "300",
                            "unit_price": "720",
                            "tax_percent": "0",
                        }
                    ],
                }
            )
        },
        headers=ctx["fin"],
    ).raise_for_status()
    fin = api.get("/reports/finance", headers=ctx["fin"]).json()
    fk = {x["key"]: x["value"] for x in fin["kpis"]}
    assert fk["pending"] == 1 and fk["disputed"] == "14400.00"  # the FRD example
    disc = next(t for t in fin["tables"] if t["key"] == "discrepancies")["rows"]
    assert "REJECTED" in disc[0]["reasons"]
    x = api.client.get("/api/v1/reports/finance.xlsx", headers=ctx["fin"])
    assert x.status_code == 200 and x.content[:2] == b"PK"


def test_daily_refresh_records_only_changes(api, ctx, small_samples):
    o = ordered_po(api, ctx, qty="50", delivery_days=1)
    with SessionLocal() as db:
        first = performance.refresh_all(db)
        again = performance.refresh_all(db)
        assert again["changed"] == 0 and first["suppliers"] >= 1
        n = db.scalar(
            select(SupplierPerformance.id)
            .where(SupplierPerformance.supplier_id == o["supplier"]["id"])
            .order_by(SupplierPerformance.id.desc())
            .limit(1)
        )
        assert n is not None
