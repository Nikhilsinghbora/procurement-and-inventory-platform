"""Phase 4: goods receipt, quality inspection, replacement cases, three-way match, credit notes."""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.db import SessionLocal, engine
from app.services import messaging, receiving
from tests.test_requisitions import raise_req
from tests.test_suppliers_rfqs import make_supplier

TODAY = str(date.today())
LATER = str(date.today() + timedelta(days=30))


def D(x):
    return Decimal(str(x))


@pytest.fixture
def ctx(api):
    s = api.setup_site()
    s["prod"] = api.user("PRODUCTION_EMPLOYEE")
    s["wh"] = api.user("WAREHOUSE_OPERATOR")
    s["qc"] = api.user("QUALITY_INSPECTOR")
    s["buyer"] = api.user("PROCUREMENT_EMPLOYEE")
    s["manager"] = api.user("PROCUREMENT_MANAGER")
    s["fin"] = api.user("FINANCE_EMPLOYEE")
    s["fin2"] = api.user("FINANCE_EMPLOYEE")
    return s


def ordered_po(api, ctx, qty="300", price="720", tax="0", delivery_days=7):
    """Requisition (no stock) → requirement → RFQ → manual validated quote → approved PO, sent."""
    n = ctx.setdefault("_n", 0) + 1
    ctx["_n"] = n
    s, _ = make_supplier(
        api,
        ctx,
        name=f"Supplier {n} Pvt Ltd",
        email=f"sales{n}@sup{n}.example",
        whatsapp=f"98110 0000{n}",
    )
    r = raise_req(api, ctx, qty, required_by=LATER)
    rid = r["shortage"]["requirement_id"]
    api.post(f"/requirements/{rid}/finalise", {}, headers=ctx["buyer"], expect=200)
    rfq = api.post(
        "/rfqs",
        {"requirement_id": rid, "recipients": [{"supplier_id": s["id"]}]},
        headers=ctx["buyer"],
        expect=201,
    ).json()
    api.post(f"/rfqs/{rfq['id']}/send", headers=ctx["buyer"], expect=200)
    q = api.post(
        "/quotations",
        {
            "rfq_id": rfq["id"],
            "supplier_id": s["id"],
            "valid_until": LATER,
            "payment_terms": "30 days",
            "quality_compliance": "MTC",
            "items": [
                {
                    "material_id": ctx["material"]["id"],
                    "description": "Steel sheet",
                    "uom": "KG",
                    "quantity_offered": qty,
                    "unit_price": price,
                    "tax_percent": tax,
                    "delivery_days": delivery_days,
                    "complies_with_spec": True,
                }
            ],
        },
        headers=ctx["buyer"],
        expect=201,
    ).json()
    api.post(
        f"/quotations/{q['id']}/validate",
        {"acknowledge_warnings": True},
        headers=ctx["buyer"],
        expect=200,
    )
    p = api.post(
        "/proposals",
        {
            "requirement_id": rid,
            "lines": [{"quotation_item_id": q["items"][0]["id"], "quantity": qty}],
        },
        headers=ctx["buyer"],
        expect=201,
    ).json()
    p = api.post(
        f"/proposals/{p['id']}/decision", {"approve": True}, headers=ctx["manager"], expect=200
    ).json()
    po_id = p["purchase_orders"][0]["id"]
    api.post(f"/purchase-orders/{po_id}/send", headers=ctx["buyer"], expect=200)
    return {"po_id": po_id, "requirement_id": rid, "requisition": r, "supplier": s}


def receive(api, ctx, po_id, qty, expect=201, **kw):
    return api.post(
        "/receipts",
        {
            "po_id": po_id,
            "warehouse_id": ctx["wh1"]["id"],
            "delivery_date": TODAY,
            "lines": [{"po_line_no": 1, "quantity": qty, "batch_no": kw.pop("batch", "B1")}],
            "supplier_delivery_ref": "DC-101",
            **kw,
        },
        headers=ctx["wh"],
        expect=expect,
    ).json()


def inspect(api, ctx, grn, accepted, rejected, reason=None, headers=None, expect=200, files=None):
    payload = {
        "lines": [
            {
                "line_id": grn["lines"][0]["id"],
                "quantity_accepted": accepted,
                "quantity_rejected": rejected,
                "rejection_reason": reason,
            }
        ],
        "notes": "visual + thickness check",
        "checks": {"thickness_mm": "2.0 ± 0.05"},
    }
    r = api.client.post(
        f"/api/v1/receipts/{grn['id']}/inspection",
        data={"payload": json.dumps(payload)},
        files=files,
        headers=headers or ctx["qc"],
    )
    assert r.status_code == expect, r.text
    return r.json()


def balances(api, ctx):
    rows = api.get(
        "/inventory/balances",
        params={"material_id": ctx["material"]["id"], "include_zero": True},
    ).json()["items"]
    out: dict[str, Decimal] = {}
    for r in rows:
        out[r["stock_status"]] = out.get(r["stock_status"], D(0)) + D(r["quantity"])
    return out


def rejected_300(api, ctx):
    o = ordered_po(api, ctx)
    grn = receive(api, ctx, o["po_id"], "300")
    grn = inspect(api, ctx, grn, "280", "20", "Surface rust on 20 kg")
    case = api.get("/replacement-cases", params={"po_id": o["po_id"]}).json()["items"][0]
    return o, grn, case


# ---------------------------------------------------------------- receipt & quality
def test_receipt_goes_to_quarantine_and_only_accepted_becomes_usable(api, ctx):
    o = ordered_po(api, ctx)
    req_id = o["requisition"]["id"]
    grn = receive(api, ctx, o["po_id"], "300")
    assert grn["number"].startswith("GRN-") and grn["status"] == "PENDING_INSPECTION"
    b = balances(api, ctx)
    assert b.get("QUARANTINE") == 300 and b.get("USABLE", 0) == 0
    # Received but uninspected stock is not reserved for anyone
    assert D(api.get(f"/requisitions/{req_id}").json()["quantity_reserved"]) == 0
    assert api.get(f"/purchase-orders/{o['po_id']}").json()["status"] == "RECEIVED"
    # Quality inspectors are notified; the receiver cannot inspect
    notes = api.get("/notifications", headers=ctx["qc"]).json()["items"]
    assert any(n["kind"] == "inspection_needed" for n in notes)
    r = inspect(api, ctx, grn, "300", "0", headers=ctx["wh"], expect=403)
    # Must balance; rejection needs a reason
    inspect(api, ctx, grn, "280", "10", "x", expect=400)
    inspect(api, ctx, grn, "280", "20", None, expect=400)
    r = inspect(
        api,
        ctx,
        grn,
        "280",
        "20",
        "Surface rust on 20 kg",
        files=[("files", ("photo.jpg", b"\xff\xd8 photo", "image/jpeg"))],
    )
    assert r["status"] == "INSPECTED" and r["inspection"]["result"] == "PARTIALLY_ACCEPTED"
    assert r["inspection"]["evidence"][0]["filename"] == "photo.jpg"
    b = balances(api, ctx)
    assert b["USABLE"] == 280 and b["REJECTED"] == 20 and b["QUARANTINE"] == 0
    # Accepted stock flows to the waiting requisition automatically
    req = api.get(f"/requisitions/{req_id}").json()
    assert D(req["quantity_reserved"]) == 280 and D(req["quantity_short"]) == 20
    # A case for the rejected quantity; PO not closed while it's open
    case = api.get("/replacement-cases", params={"po_id": o["po_id"]}).json()["items"][0]
    assert case["status"] == "AWAITING_SUPPLIER" and D(case["quantity_rejected"]) == 20
    assert api.get(f"/purchase-orders/{o['po_id']}").json()["status"] == "RECEIVED"
    # Inspection is final
    inspect(api, ctx, grn, "300", "0", expect=409)
    with engine.connect() as c, pytest.raises(DBAPIError):
        c.execute(text("UPDATE quality_inspections SET result = 'ACCEPTED'"))


def test_partial_deliveries_over_receipt_and_completion(api, ctx):
    o = ordered_po(api, ctx, qty="100")
    g1 = receive(api, ctx, o["po_id"], "60")
    assert api.get(f"/purchase-orders/{o['po_id']}").json()["status"] == "PARTIALLY_RECEIVED"
    over = receive(api, ctx, o["po_id"], "50", expect=400)
    assert over["error"]["code"] == "over_receipt"
    g2 = receive(api, ctx, o["po_id"], "40", batch="B2")
    inspect(api, ctx, g1, "60", "0")
    assert api.get(f"/purchase-orders/{o['po_id']}").json()["status"] == "RECEIVED"
    inspect(api, ctx, g2, "40", "0")
    po = api.get(f"/purchase-orders/{o['po_id']}").json()
    assert po["status"] == "CLOSED"
    assert api.get(f"/requirements/{o['requirement_id']}").json()["status"] == "FULFILLED"
    receive(api, ctx, o["po_id"], "1", expect=409)
    pic = api.get(f"/purchase-orders/{o['po_id']}/receiving").json()
    assert pic["lines"][0]["accepted_total"] == "100.0000" and len(pic["receipts"]) == 2


def test_cancel_receipt_before_inspection_and_no_generic_reversal(api, ctx):
    o = ordered_po(api, ctx, qty="50")
    grn = receive(api, ctx, o["po_id"], "50")
    led = api.get("/inventory/ledger", params={"material_id": ctx["material"]["id"]}).json()
    txn_id = led["items"][0]["txn_id"]
    r = api.post(f"/inventory/transactions/{txn_id}/reverse", {"reason": "oops"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "not_reversible"
    api.post(f"/receipts/{grn['id']}/cancel", {"reason": "wrong PO"}, headers=ctx["wh"], expect=200)
    assert balances(api, ctx).get("QUARANTINE") == 0
    assert api.get(f"/purchase-orders/{o['po_id']}").json()["status"] == "SENT"
    inspect(api, ctx, grn, "50", "0", expect=409)


def test_permissions(api, ctx):
    o = ordered_po(api, ctx, qty="10")
    body = {
        "po_id": o["po_id"],
        "warehouse_id": ctx["wh1"]["id"],
        "delivery_date": TODAY,
        "lines": [{"po_line_no": 1, "quantity": "10"}],
    }
    api.post("/receipts", body, headers=ctx["prod"], expect=403)
    api.post("/receipts", body, headers=ctx["qc"], expect=403)
    grn = api.post("/receipts", body, headers=ctx["wh"], expect=201).json()
    inspect(api, ctx, grn, "10", "0", headers=ctx["buyer"], expect=403)
    api.get("/invoices", headers=ctx["wh"], expect=403)
    api.get("/invoices", headers=ctx["fin"], expect=200)


# ---------------------------------------------------------------- replacement (FR-13)
def test_replacement_partial_then_linked_requirement(api, ctx):
    o, grn, case = rejected_300(api, ctx)
    cid = case["id"]
    # Replacement can't be received before the supplier's commitment is recorded
    r = api.post(
        f"/replacement-cases/{cid}/receipts",
        {"delivery_date": TODAY, "quantity": "15"},
        headers=ctx["wh"],
    )
    assert r.status_code == 409
    deadline = str(date.today() + timedelta(days=5))
    c = api.post(
        f"/replacement-cases/{cid}/commitment",
        {
            "resolution": "REPLACEMENT",
            "quantity_promised": "20",
            "deadline": deadline,
            "supplier_commitment": "Ravi (sales) confirmed by phone",
        },
        headers=ctx["buyer"],
        expect=200,
    ).json()
    assert c["status"] == "REPLACEMENT_PENDING"
    # Deadline extension needs a later date and a reason
    api.post(
        f"/replacement-cases/{cid}/extend",
        {"deadline": TODAY, "reason": "x"},
        headers=ctx["buyer"],
        expect=400,
    )
    api.post(
        f"/replacement-cases/{cid}/extend",
        {"deadline": str(date.today() + timedelta(days=8)), "reason": "transport strike"},
        headers=ctx["buyer"],
        expect=200,
    )
    # Only 15 of 20 arrive
    too_much = api.post(
        f"/replacement-cases/{cid}/receipts",
        {"delivery_date": TODAY, "quantity": "25"},
        headers=ctx["wh"],
    )
    assert too_much.json()["error"]["code"] == "over_receipt"
    rg = api.post(
        f"/replacement-cases/{cid}/receipts",
        {"delivery_date": TODAY, "quantity": "15", "batch_no": "R1"},
        headers=ctx["wh"],
        expect=201,
    ).json()
    assert rg["kind"] == "REPLACEMENT"
    inspect(api, ctx, rg, "15", "0")
    c = api.get(f"/replacement-cases/{cid}").json()
    assert D(c["quantity_replaced"]) == 15 and D(c["quantity_outstanding"]) == 5
    assert D(api.get(f"/requisitions/{o['requisition']['id']}").json()["quantity_reserved"]) == 295
    # Supplier can't send the last 5 → close: written off + linked requirement for 5
    c = api.post(
        f"/replacement-cases/{cid}/close",
        {"note": "Supplier out of stock"},
        headers=ctx["buyer"],
        expect=200,
    ).json()
    assert c["status"] == "CLOSED" and D(c["quantity_written_off"]) == 5
    sf = api.get(f"/requirements/{c['shortfall_requirement_id']}").json()
    assert sf["status"] == "FINALISED" and D(sf["procurement_quantity"]) == 5
    assert sf["parent_requirement_id"] == o["requirement_id"]
    r = api.post(f"/requirements/{sf['id']}/reopen", {"reason": "x"}, headers=ctx["buyer"])
    assert r.json()["error"]["code"] == "shortfall_not_reopenable"
    po = api.get(f"/purchase-orders/{o['po_id']}").json()
    assert po["status"] == "CLOSED"
    assert api.get(f"/requirements/{o['requirement_id']}").json()["status"] == "FULFILLED"
    # New demand for the same material still opens its own requirement alongside the shortfall
    new = raise_req(api, ctx, "999", required_by=LATER)
    assert new["shortage"]["requirement_id"] not in (None, sf["id"])
    events = [e["event"] for e in c["events"]]
    assert events[:2] == ["OPENED", "COMMITMENT"] and "DEADLINE_EXTENDED" in events


def test_return_rejected_goods_to_supplier(api, ctx):
    o, grn, case = rejected_300(api, ctx)
    api.post(
        f"/replacement-cases/{case['id']}/return",
        {"quantity": "25", "note": "gate pass 77"},
        headers=ctx["wh"],
        expect=400,
    )
    c = api.post(
        f"/replacement-cases/{case['id']}/return",
        {"quantity": "20", "note": "gate pass 77, vehicle MH12"},
        headers=ctx["wh"],
        expect=200,
    ).json()
    assert D(c["quantity_returned"]) == 20
    assert balances(api, ctx)["REJECTED"] == 0


def test_followups_overdue_delivery_and_replacement(api, ctx):
    o, grn, case = rejected_300(api, ctx)
    api.post(
        f"/replacement-cases/{case['id']}/commitment",
        {
            "resolution": "REPLACEMENT",
            "quantity_promised": "20",
            "deadline": str(date.today() + timedelta(days=1)),
            "supplier_commitment": "email 26-Nov",
        },
        headers=ctx["buyer"],
        expect=200,
    )
    o2 = ordered_po(api, ctx, qty="10", delivery_days=2)
    messaging.OUTBOX.clear()
    with SessionLocal() as db:
        now = datetime.now(UTC)
        r1 = receiving.run_followups(db, now=now)
        assert r1.get("reminded") == [case["number"]]
        assert any("Reminder: replacement due" in m["subject"] for m in messaging.OUTBOX)
        later = now + timedelta(days=5)
        r2 = receiving.run_followups(db, now=later)
        assert r2.get("escalated") == [case["number"]]
        po2 = api.get(f"/purchase-orders/{o2['po_id']}").json()["number"]
        assert po2 in r2.get("overdue_po", [])
        assert receiving.run_followups(db, now=later).get("escalated") is None  # once only
    notes = api.get("/notifications", headers=ctx["manager"]).json()["items"]
    assert {"replacement_overdue", "delivery_overdue"} <= {n["kind"] for n in notes}


def test_short_close_and_cancel_rules(api, ctx):
    o = ordered_po(api, ctx, qty="100")
    g = receive(api, ctx, o["po_id"], "60")
    r = api.post(f"/purchase-orders/{o['po_id']}/cancel", {"reason": "x"}, headers=ctx["manager"])
    assert r.status_code == 409
    # amendment below the received quantity is refused
    a = api.post(
        f"/purchase-orders/{o['po_id']}/amendments",
        {"reason": "x", "supplier_agreement_ref": "y", "items": [{"line_no": 1, "quantity": "50"}]},
        headers=ctx["manager"],
    )
    assert a.json()["error"]["code"] == "below_received"
    inspect(api, ctx, g, "60", "0")
    po = api.post(
        f"/purchase-orders/{o['po_id']}/short-close",
        {"reason": "Supplier discontinued the grade"},
        headers=ctx["buyer"],
        expect=200,
    ).json()
    assert po["status"] == "CLOSED"
    reqs = api.get("/requirements", params={"status": ["FINALISED"]}).json()["items"]
    sf = [x for x in reqs if x["parent_requirement_id"] == o["requirement_id"]]
    assert len(sf) == 1 and D(sf[0]["procurement_quantity"]) == 40


# ---------------------------------------------------------------- invoices (FR-14)
def invoice(
    api,
    ctx,
    po_id,
    qty,
    price="720",
    tax="0",
    no="INV-1",
    total=None,
    headers=None,
    file=None,
    expect=201,
):
    total = total if total is not None else str(D(qty) * D(price) * (1 + D(tax) / 100))
    payload = {
        "po_id": po_id,
        "supplier_invoice_no": no,
        "invoice_date": TODAY,
        "lines": [{"po_line_no": 1, "quantity": qty, "unit_price": price, "tax_percent": tax}],
        "stated_total": total,
    }
    r = api.client.post(
        "/api/v1/invoices",
        data={"payload": json.dumps(payload)},
        files=[("file", file)] if file else None,
        headers=headers or ctx["fin"],
    )
    assert r.status_code == expect, r.text
    return r.json()


def test_three_way_match_spec_example_and_credit_note(api, ctx):
    o, grn, case = rejected_300(api, ctx)
    inv = invoice(api, ctx, o["po_id"], "300", file=("inv.pdf", b"%PDF invoice", "application/pdf"))
    rec = inv["reconciliation"]
    line = rec["lines"][0]
    # FRD example: 300 kg × ₹720, 280 accepted → ₹2,01,600 payable, ₹14,400 discrepancy
    assert (
        line["accepted_value_pre_tax"] == "201600.00" and line["discrepancy_pre_tax"] == "14400.00"
    )
    assert rec["payable_total"] == "201600.00" and rec["disputed_total"] == "14400.00"
    assert line["disputes"][0]["reason"] == "REJECTED"
    assert inv["attachment_name"] == "inv.pdf"
    # Finance discrepancy alert; recorder can't approve
    notes = api.get("/notifications", headers=ctx["fin2"]).json()["items"]
    assert any(n["kind"] == "invoice_discrepancy" for n in notes)
    r = api.post(f"/invoices/{inv['id']}/approve", {}, headers=ctx["fin"])
    assert r.status_code == 403 and r.json()["error"]["code"] == "self_approval"
    inv = api.post(
        f"/invoices/{inv['id']}/approve",
        {"note": "undisputed part"},
        headers=ctx["fin2"],
        expect=200,
    ).json()
    assert inv["status"] == "PARTIALLY_APPROVED" and D(inv["approved_amount"]) == 201600
    api.post(f"/invoices/{inv['id']}/approve", {}, headers=ctx["fin2"], expect=400)
    # No credit note while a replacement is still possible
    r = api.post(
        f"/invoices/{inv['id']}/credit-notes",
        {"po_line_no": 1, "quantity": "20", "reason": "rejected"},
        headers=ctx["fin"],
    )
    assert r.json()["error"]["code"] == "not_credit_note_eligible"
    # Supplier opts for a refund → credit note for the rejected 20 kg
    api.post(
        f"/replacement-cases/{case['id']}/commitment",
        {"resolution": "REFUND", "supplier_commitment": "Supplier will issue credit note"},
        headers=ctx["buyer"],
        expect=200,
    )
    messaging.OUTBOX.clear()
    cn = api.post(
        f"/invoices/{inv['id']}/credit-notes",
        {"po_line_no": 1, "quantity": "20", "reason": "20 kg rejected (rust)"},
        headers=ctx["fin"],
        expect=201,
    ).json()
    assert D(cn["amount_requested"]) == 14400 and cn["status"] == "REQUESTED"
    assert any("Credit note request" in m["subject"] for m in messaging.OUTBOX)
    wrong = api.post(
        f"/credit-notes/{cn['id']}/record",
        {"supplier_credit_note_no": "CN/88", "credit_note_date": TODAY, "amount": "14000"},
        headers=ctx["fin"],
        expect=200,
    ).json()
    assert wrong["status"] == "RECEIVED"  # amount mismatch is flagged, not verified
    ok = api.post(
        f"/credit-notes/{cn['id']}/record",
        {"supplier_credit_note_no": "CN/88", "credit_note_date": TODAY, "amount": "14400"},
        headers=ctx["fin"],
        expect=200,
    ).json()
    assert ok["status"] == "VERIFIED"
    inv = api.get(f"/invoices/{inv['id']}").json()
    assert inv["status"] == "APPROVED" and inv["reconciliation"]["disputed_unresolved"] == "0.00"
    # Payment is tracked separately and can't exceed the approved amount
    api.post(
        f"/invoices/{inv['id']}/payments",
        {"amount": "201601", "paid_on": TODAY, "reference": "NEFT 1"},
        headers=ctx["fin"],
        expect=400,
    )
    inv = api.post(
        f"/invoices/{inv['id']}/payments",
        {"amount": "201600", "paid_on": TODAY, "reference": "NEFT 1"},
        headers=ctx["fin"],
        expect=200,
    ).json()
    assert inv["payment_status"] == "PAID"
    with engine.connect() as c, pytest.raises(DBAPIError):
        c.execute(text("UPDATE invoice_payments SET amount = 1"))


def test_replacement_is_not_paid_twice(api, ctx):
    o, grn, case = rejected_300(api, ctx)
    api.post(
        f"/replacement-cases/{case['id']}/commitment",
        {
            "resolution": "REPLACEMENT",
            "quantity_promised": "20",
            "deadline": LATER,
            "supplier_commitment": "ok",
        },
        headers=ctx["buyer"],
        expect=200,
    )
    rg = api.post(
        f"/replacement-cases/{case['id']}/receipts",
        {"delivery_date": TODAY, "quantity": "20"},
        headers=ctx["wh"],
        expect=201,
    ).json()
    inspect(api, ctx, rg, "20", "0")
    assert api.get(f"/purchase-orders/{o['po_id']}").json()["status"] == "CLOSED"
    inv1 = invoice(api, ctx, o["po_id"], "300")
    assert inv1["reconciliation"]["payable_total"] == "216000.00"
    assert inv1["reconciliation"]["disputed_total"] == "0.00"
    api.post(f"/invoices/{inv1['id']}/approve", {}, headers=ctx["fin2"], expect=200)
    # Supplier bills the replacement goods separately → nothing payable
    inv2 = invoice(api, ctx, o["po_id"], "20", no="INV-2")
    rec2 = inv2["reconciliation"]
    assert rec2["payable_total"] == "0.00" and rec2["disputed_total"] == "14400.00"
    assert rec2["lines"][0]["disputes"][0]["reason"] == "EXCEEDS_ORDER"
    r = api.post(f"/invoices/{inv2['id']}/approve", {}, headers=ctx["fin2"])
    assert r.json()["error"]["code"] == "nothing_to_approve"


def test_invoice_price_tax_duplicate_and_pending_inspection(api, ctx):
    o = ordered_po(api, ctx, qty="100", price="500", tax="18")
    g = receive(api, ctx, o["po_id"], "100")
    inv = invoice(api, ctx, o["po_id"], "100", price="520", tax="18", total="61000")
    rec = inv["reconciliation"]
    reasons = {d["reason"] for d in rec["lines"][0]["disputes"]}
    assert "PENDING_INSPECTION" in reasons
    assert any(f["code"] == "total_mismatch" for f in rec["flags"])
    assert rec["payable_total"] == "0.00"
    dup = invoice(api, ctx, o["po_id"], "1", no="inv-1", expect=409)
    assert dup["error"]["code"] == "duplicate_invoice"
    inspect(api, ctx, g, "100", "0")
    rec = api.get(f"/invoices/{inv['id']}").json()["reconciliation"]
    # paid at PO price: 100 × 500 × 1.18; the ₹20/unit increase (+GST) is disputed
    assert rec["payable_total"] == "59000.00" and rec["disputed_total"] == "2360.00"
    assert rec["lines"][0]["disputes"][0]["reason"] == "PRICE_ABOVE_PO"
    inv = api.post(f"/invoices/{inv['id']}/approve", {}, headers=ctx["fin2"], expect=200).json()
    assert inv["status"] == "PARTIALLY_APPROVED" and D(inv["approved_amount"]) == 59000
    # An un-sent (ISSUED) PO can't be invoiced
    o2 = ordered_po(api, ctx, qty="5")
    assert api.get(f"/purchase-orders/{o2['po_id']}").json()["status"] == "SENT"
