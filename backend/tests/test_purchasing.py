"""Phase 3: quotation extraction (fake AI), comparison, recommendation, approvals, POs."""

import io
import uuid
from datetime import date, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.config import get_settings
from app.core.db import engine
from app.services import ai, messaging
from tests.test_requisitions import raise_req
from tests.test_suppliers_rfqs import inbound, make_supplier

VALID = str(date.today() + timedelta(days=30))


def D(x):
    return Decimal(str(x))


@pytest.fixture
def ctx(api):
    s = api.setup_site()
    s["prod"] = api.user("PRODUCTION_EMPLOYEE")
    s["buyer"] = api.user("PROCUREMENT_EMPLOYEE")
    s["manager"] = api.user("PROCUREMENT_MANAGER")
    s["manager2"] = api.user("PROCUREMENT_MANAGER")
    s["senior"] = api.user("SENIOR_MANAGEMENT")
    return s


class FakeAI:
    """Stands in for Gemini. `responses` is a queue of dicts (or exceptions) to return."""

    def __init__(self, monkeypatch):
        self.responses: list = []
        self.calls: list[dict] = []
        monkeypatch.setattr(ai, "enabled", lambda: True)
        monkeypatch.setattr(ai, "model_name", lambda: "fake-gemini")
        monkeypatch.setattr(ai, "generate_json", self)

    def __call__(self, *, system, parts, schema, max_output_tokens=8192):
        self.calls.append({"system": system, "parts": parts, "schema": schema})
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


@pytest.fixture
def fake_ai(monkeypatch):
    return FakeAI(monkeypatch)


def quote_payload(price, qty, days, ref="Q-1", extra_evidence=None, **kw):
    items = [
        {
            "description": "Steel sheet",
            "uom": "kg",
            "quantity_offered": qty,
            "unit_price": price,
            "tax_percent": 18,
            "line_total": None,
            "moq": None,
            "delivery_days": days,
            "matches_requested_material": True,
            "complies_with_spec": True,
            "deviation_note": None,
        }
    ]
    ev = [
        {"field": "supplier_reference", "quote": f"Ref {ref}"},
        {"field": "valid_until", "quote": f"Valid till {VALID}"},
        {"field": "payment_terms", "quote": "30 days credit"},
        {"field": "items[0].unit_price", "quote": f"Rs {price}/kg"},
        {"field": "items[0].quantity_offered", "quote": f"Qty {qty} kg"},
        {"field": "items[0].tax_percent", "quote": "GST 18%"},
        {"field": "items[0].delivery_days", "quote": f"Delivery {days} days"},
    ] + (extra_evidence or [])
    return {
        "is_quotation": True,
        "declined": False,
        "supplier_reference": ref,
        "valid_until": VALID,
        "currency": "INR",
        "payment_terms": "30 days credit",
        "quality_compliance": "IS 2062 mill test certificate",
        "items": items,
        "evidence": ev,
        **kw,
    }


def body_for(price, qty, days, ref="Q-1"):
    return (
        f"Ref {ref}. Rs {price}/kg, Qty {qty} kg, GST 18%. Delivery {days} days. "
        f"30 days credit. Valid till {VALID}. IS 2062 mill test certificate."
    )


def setup_rfq(api, ctx, qty="100", suppliers=2):
    sups = []
    for n in range(suppliers):
        s, c = make_supplier(
            api,
            ctx,
            name=f"Supplier {n} Pvt Ltd",
            email=f"sales{n}@sup{n}.example",
            whatsapp=f"98000 0000{n}",
        )
        sups.append((s, c))
    # required in 30 days: normal priority (≤ 3 days would make it URGENT)
    r = raise_req(api, ctx, qty, required_by=str(date.today() + timedelta(days=30)))
    rid = r["shortage"]["requirement_id"]
    api.post(f"/requirements/{rid}/finalise", {}, headers=ctx["buyer"], expect=200)
    rfq = api.post(
        "/rfqs",
        {"requirement_id": rid, "recipients": [{"supplier_id": s["id"]} for s, _ in sups]},
        headers=ctx["buyer"],
        expect=201,
    ).json()
    api.post(f"/rfqs/{rfq['id']}/send", headers=ctx["buyer"], expect=200)
    return rid, rfq, sups


def reply(api, n, rfq, body, files=None):
    r = inbound(
        api,
        {
            "channel": "EMAIL",
            "sender": f"sales{n}@sup{n}.example",
            "message_id": str(uuid.uuid4()),
            "subject": f"Quote for {rfq['number']}",
            "body": body,
        },
        files=files,
    )
    assert r.status_code == 201, r.text
    return r.json()


def extract(api, ctx, comm_id, expect=201):
    return api.post(
        "/quotations/extract", {"communication_id": comm_id}, headers=ctx["buyer"], expect=expect
    ).json()


def validated_quote(api, ctx, fake_ai, n, rfq, price, qty, days, **kw):
    fake_ai.responses.append(quote_payload(price, qty, days, ref=f"Q-{n}", **kw))
    m = reply(api, n, rfq, body_for(price, qty, days, ref=f"Q-{n}"))
    q = extract(api, ctx, m["id"])
    return api.post(
        f"/quotations/{q['id']}/validate",
        {"acknowledge_warnings": True},
        headers=ctx["buyer"],
        expect=200,
    ).json()


# ---------------------------------------------------------------- extraction
def test_ai_extraction_is_grounded_and_needs_validation(api, ctx, fake_ai):
    rid, rfq, sups = setup_rfq(api, ctx, suppliers=1)
    payload = quote_payload(
        1250,
        100,
        7,
        freight=5000,
        extra_evidence=[{"field": "freight", "quote": "Freight Rs 5000 extra"}],
    )
    fake_ai.responses.append(payload)
    m = reply(api, 0, rfq, body_for(1250, 100, 7))
    q = extract(api, ctx, m["id"])
    assert q["status"] == "NEEDS_REVIEW" and q["extraction_method"] == "AI"
    assert q["extraction_model"] == "fake-gemini"
    item = q["items"][0]
    assert D(item["unit_price"]) == 1250 and D(item["quantity_offered"]) == 100
    assert item["material_id"] == ctx["material"]["id"]
    # The freight figure is not in the supplier's message → removed, not trusted
    assert q["freight"] is None
    codes = {f["code"] for f in q["flags"]}
    assert "ai_value_removed" in codes
    # Context sent to the model includes the RFQ, never the API key
    sent = str(fake_ai.calls[0]["parts"])
    assert rfq["number"] in sent and "rm-001".upper() in sent.upper()
    # Warnings must be acknowledged; then a human validates
    r = api.post(f"/quotations/{q['id']}/validate", {}, headers=ctx["buyer"])
    assert r.status_code == 400 and r.json()["error"]["code"] == "warnings_not_acknowledged"
    v = api.post(
        f"/quotations/{q['id']}/validate",
        {"acknowledge_warnings": True, "note": "checked against email"},
        headers=ctx["buyer"],
        expect=200,
    ).json()
    assert v["status"] == "VALIDATED"
    # Validated quotations are not edited in place
    r = api.client.put(
        f"/api/v1/quotations/{q['id']}",
        json={"row_version": v["row_version"], "payment_terms": "60 days"},
        headers=ctx["buyer"],
    )
    assert r.status_code == 409
    logs = api.get("/audit-logs", params={"entity_type": "quotation"}).json()["items"]
    assert {"quotation.create", "quotation.extracted", "quotation.validate"} <= {
        x["action"] for x in logs
    }


def test_interpreted_values_are_flagged(api, ctx, fake_ai):
    rid, rfq, _ = setup_rfq(api, ctx, suppliers=1)
    p = quote_payload(900, 100, 14)
    p["evidence"] = [e for e in p["evidence"] if e["field"] != "items[0].delivery_days"] + [
        {"field": "items[0].delivery_days", "quote": "within 2 weeks"}
    ]
    fake_ai.responses.append(p)
    m = reply(api, 0, rfq, body_for(900, 100, 14).replace("Delivery 14 days", "within 2 weeks"))
    q = extract(api, ctx, m["id"])
    assert q["items"][0]["delivery_days"] == 14
    assert any(
        f["code"] == "ai_value_interpreted" and "delivery_days" in f["field"] for f in q["flags"]
    )


def test_unverified_sender_cannot_become_quotation(api, ctx, fake_ai):
    rid, rfq, _ = setup_rfq(api, ctx, suppliers=1)
    m = inbound(
        api,
        {
            "channel": "EMAIL",
            "sender": "someone@impostor.example",
            "message_id": "x1",
            "body": f"Quote for {rfq['number']}: Rs 10/kg",
        },
    ).json()
    assert m["identity_status"] == "UNKNOWN"
    r = api.post("/quotations/extract", {"communication_id": m["id"]}, headers=ctx["buyer"])
    assert r.status_code == 400 and r.json()["error"]["code"] == "not_supplier_message"


def test_manual_flow_when_ai_not_configured(api, ctx):
    rid, rfq, _ = setup_rfq(api, ctx, suppliers=1)
    m = reply(api, 0, rfq, "Price on call")
    q = extract(api, ctx, m["id"])
    assert q["extraction_method"] == "MANUAL" and "GEMINI_API_KEY" in q["extraction_error"]
    assert {"missing_unit_price", "missing_quantity"} <= {f["code"] for f in q["flags"]}
    r = api.post(
        f"/quotations/{q['id']}/validate", {"acknowledge_warnings": True}, headers=ctx["buyer"]
    )
    assert r.json()["error"]["code"] == "quotation_incomplete"
    item = q["items"][0]
    upd = api.client.put(
        f"/api/v1/quotations/{q['id']}",
        json={
            "row_version": q["row_version"],
            "valid_until": VALID,
            "payment_terms": "45 days from invoice",
            "items": [
                {
                    **{k: item[k] for k in ("material_id", "description", "uom")},
                    "quantity_offered": "100",
                    "unit_price": "1180.50",
                    "tax_percent": "18",
                    "delivery_days": 10,
                    "complies_with_spec": True,
                }
            ],
        },
        headers=ctx["buyer"],
    )
    assert upd.status_code == 200, upd.text
    q2 = upd.json()
    assert q2["payment_days"] == 45  # parsed deterministically from the terms text
    stale = api.client.put(
        f"/api/v1/quotations/{q['id']}",
        json={"row_version": q["row_version"], "notes": "x"},
        headers=ctx["buyer"],
    )
    assert stale.status_code == 409
    api.post(
        f"/quotations/{q['id']}/validate",
        {"acknowledge_warnings": True},
        headers=ctx["buyer"],
        expect=200,
    )


def test_ai_failure_falls_back_to_manual(api, ctx, fake_ai):
    rid, rfq, _ = setup_rfq(api, ctx, suppliers=1)
    fake_ai.responses.append(ai.AIError("Gemini returned HTTP 503: overloaded"))
    m = reply(api, 0, rfq, body_for(10, 100, 5))
    q = extract(api, ctx, m["id"])
    assert q["status"] == "NEEDS_REVIEW" and q["extraction_method"] == "MANUAL"
    assert "503" in q["extraction_error"]


def test_excel_quotation_is_read_and_checked(api, ctx, fake_ai):
    from openpyxl import Workbook

    rid, rfq, _ = setup_rfq(api, ctx, suppliers=1)
    wb = Workbook()
    ws = wb.active
    ws.append(["Item", "Qty", "Rate", "GST"])
    ws.append(["Steel sheet", "Qty 100 kg", "Rs 777/kg", "GST 18%"])
    ws.append([f"Ref Q-0  Valid till {VALID}  30 days credit  Delivery 9 days"])
    buf = io.BytesIO()
    wb.save(buf)
    fake_ai.responses.append(quote_payload(777, 100, 9, ref="Q-0"))
    m = reply(
        api,
        0,
        rfq,
        "Please see attached",
        files=[
            (
                "files",
                (
                    "quote.xlsx",
                    buf.getvalue(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                ),
            )
        ],
    )
    q = extract(api, ctx, m["id"])
    assert D(q["items"][0]["unit_price"]) == 777
    assert not [f for f in q["flags"] if f["code"].startswith("ai_value")]
    assert q["documents"][0]["attachment"]["filename"] == "quote.xlsx"
    assert "Rs 777/kg" in str(fake_ai.calls[0]["parts"])  # spreadsheet text sent, not raw bytes


def test_scanned_image_values_flagged_for_manual_check(api, ctx, fake_ai):
    rid, rfq, _ = setup_rfq(api, ctx, suppliers=1)
    fake_ai.responses.append(quote_payload(500, 100, 3))
    m = reply(api, 0, rfq, "", files=[("files", ("scan.jpg", b"\xff\xd8\xff fake", "image/jpeg"))])
    q = extract(api, ctx, m["id"])
    codes = [f["code"] for f in q["flags"]]
    assert "source_not_text_checkable" in codes
    assert D(q["items"][0]["unit_price"]) == 500  # kept, but must be checked by a person


def test_revised_quotation_supersedes_previous(api, ctx, fake_ai):
    rid, rfq, _ = setup_rfq(api, ctx, suppliers=1)
    q1 = validated_quote(api, ctx, fake_ai, 0, rfq, 1000, 100, 7)
    q2 = validated_quote(api, ctx, fake_ai, 0, rfq, 950, 100, 7)
    assert q2["revision_of_id"] == q1["id"] and q2["revision_no"] == 2
    assert api.get(f"/quotations/{q1['id']}").json()["status"] == "SUPERSEDED"
    rows = api.get(f"/requirements/{rid}/comparison").json()["rows"]
    assert [r["quotation_number"] for r in rows] == [q2["number"]]


# ---------------------------------------------------------------- comparison / recommendation
def test_comparison_recommendation_and_excel(api, ctx, fake_ai):
    rid, rfq, sups = setup_rfq(api, ctx)
    validated_quote(api, ctx, fake_ai, 0, rfq, 1000, 100, 14)  # cheaper, slower
    validated_quote(api, ctx, fake_ai, 1, rfq, 1100, 100, 5)  # dearer, faster
    cmp_ = api.get(f"/requirements/{rid}/comparison").json()
    assert cmp_["scenario"] == "NORMAL" and len(cmp_["rows"]) == 2
    a = next(r for r in cmp_["rows"] if r["supplier_code"] == sups[0][0]["code"])
    assert a["landed_unit_price"] == "1180.00" and a["eligible"]
    x = api.client.get(f"/api/v1/requirements/{rid}/comparison.xlsx", headers=ctx["buyer"])
    assert x.status_code == 200 and x.content[:2] == b"PK"
    # AI explanation using only the computed figures is accepted
    fake_ai.responses.append(
        {
            "summary": f"{sups[0][0]['code']} is recommended: total ₹118000.00 at ₹1180.00/kg.",
            "tradeoffs": ["The faster option delivers in 5 days but costs more."],
            "risks": [],
            "missing_information": [],
        }
    )
    rec = api.post(f"/requirements/{rid}/recommendations", headers=ctx["buyer"], expect=201).json()
    top = rec["options"][rec["recommended_option"]]
    assert top["kind"] == "SINGLE" and top["allocations"][0]["supplier_code"] == sups[0][0]["code"]
    assert top["total_value"] == "118000.00" and top["weighted_avg_unit_price"] == "1180.00"
    assert rec["explanation_source"] == "AI" and "118000.00" in rec["explanation"]["summary"]
    assert any("no rated performance history" in m for m in rec["missing_information"])
    assert any("new supplier" in r for r in rec["risks"])
    # An AI explanation that invents a figure is discarded in favour of the template
    fake_ai.responses.append(
        {
            "summary": "Saves ₹9,999 compared with the alternative and 23% faster.",
            "tradeoffs": [],
            "risks": [],
            "missing_information": [],
        }
    )
    rec2 = api.post(f"/requirements/{rid}/recommendations", headers=ctx["buyer"], expect=201).json()
    assert rec2["explanation_source"] == "TEMPLATE" and "9,999" in rec2["ai_note"]
    assert rec2["explanation"]["summary"].startswith("Recommended:")
    # Recommendations are immutable history
    with engine.connect() as c, pytest.raises(DBAPIError):
        c.execute(text("UPDATE purchase_recommendations SET scenario = 'X'"))


def test_urgent_requirement_weights_delivery(api, ctx, fake_ai):
    s0, _ = make_supplier(
        api, ctx, name="Fast Co", email="sales0@sup0.example", whatsapp="9811100001"
    )
    s1, _ = make_supplier(
        api, ctx, name="Cheap Co", email="sales1@sup1.example", whatsapp="9811100002"
    )
    r = raise_req(api, ctx, "100", priority="URGENT", required_by=VALID)
    rid = r["shortage"]["requirement_id"]
    api.post(f"/requirements/{rid}/finalise", {}, headers=ctx["buyer"], expect=200)
    rfq = api.post(
        "/rfqs",
        {
            "requirement_id": rid,
            "recipients": [{"supplier_id": s0["id"]}, {"supplier_id": s1["id"]}],
        },
        headers=ctx["buyer"],
        expect=201,
    ).json()
    api.post(f"/rfqs/{rfq['id']}/send", headers=ctx["buyer"], expect=200)
    validated_quote(api, ctx, fake_ai, 0, rfq, 1100, 100, 2)
    validated_quote(api, ctx, fake_ai, 1, rfq, 1000, 100, 20)
    fake_ai.responses.append(ai.AIUnavailable("no key"))
    rec = api.post(f"/requirements/{rid}/recommendations", headers=ctx["buyer"], expect=201).json()
    assert rec["scenario"] == "URGENT"
    top = rec["options"][rec["recommended_option"]]
    assert top["allocations"][0]["supplier_code"] == s0["code"]  # faster wins despite price
    assert rec["explanation_source"] == "TEMPLATE"


def test_split_allocation_when_no_single_supplier_covers(api, ctx, fake_ai):
    rid, rfq, sups = setup_rfq(api, ctx, qty="100")
    validated_quote(api, ctx, fake_ai, 0, rfq, 1000, 60, 7)
    validated_quote(api, ctx, fake_ai, 1, rfq, 1050, 50, 7)
    fake_ai.responses.append(ai.AIUnavailable("no key"))
    rec = api.post(f"/requirements/{rid}/recommendations", headers=ctx["buyer"], expect=201).json()
    assert rec["scenario"] == "PARTIAL"
    top = rec["options"][rec["recommended_option"]]
    assert top["kind"] == "SPLIT" and top["unallocated_quantity"] == "0"
    alloc = {a["supplier_code"]: a["quantity"] for a in top["allocations"]}
    assert alloc == {sups[0][0]["code"]: "60", sups[1][0]["code"]: "40"}
    # weighted average = (60×1180 + 40×1239) / 100
    assert top["weighted_avg_unit_price"] == "1203.60"


# ---------------------------------------------------------------- proposals / approvals / POs
def _recommend(api, ctx, fake_ai, rid):
    fake_ai.responses.append(ai.AIUnavailable("no key"))
    return api.post(f"/requirements/{rid}/recommendations", headers=ctx["buyer"], expect=201).json()


def _submit_from_rec(api, ctx, rid, rec, headers):
    top = rec["options"][rec["recommended_option"]]
    return api.post(
        "/proposals",
        {
            "requirement_id": rid,
            "recommendation_id": rec["id"],
            "lines": [
                {"quotation_item_id": a["quotation_item_id"], "quantity": a["quantity"]}
                for a in top["allocations"]
            ],
        },
        headers=headers,
    )


def test_approval_generates_locked_pos(api, ctx, fake_ai):
    rid, rfq, sups = setup_rfq(api, ctx, qty="100")
    validated_quote(api, ctx, fake_ai, 0, rfq, 1000, 60, 7)
    validated_quote(api, ctx, fake_ai, 1, rfq, 1050, 50, 7)
    rec = _recommend(api, ctx, fake_ai, rid)
    # A production employee cannot propose; the manager can
    assert _submit_from_rec(api, ctx, rid, rec, ctx["prod"]).status_code == 403
    p = _submit_from_rec(api, ctx, rid, rec, ctx["manager"])
    assert p.status_code == 201, p.text
    p = p.json()
    assert p["follows_recommendation"] is True and p["required_level"] == 1
    assert D(p["total_value"]) == D("120360.00")
    dup = _submit_from_rec(api, ctx, rid, rec, ctx["buyer"])
    assert dup.json()["error"]["code"] == "proposal_pending"
    # Requirement can't be reopened while awaiting approval
    r = api.post(f"/requirements/{rid}/reopen", {"reason": "x"}, headers=ctx["buyer"])
    assert r.json()["error"]["code"] == "proposal_pending"
    # Approvers are notified; the submitter cannot approve; a buyer has no approval level
    notes = api.get("/notifications", headers=ctx["manager2"]).json()["items"]
    assert any(n["kind"] == "approval_requested" for n in notes)
    own = api.post(f"/proposals/{p['id']}/decision", {"approve": True}, headers=ctx["manager"])
    assert own.status_code == 403 and own.json()["error"]["code"] == "self_approval"
    nolevel = api.post(f"/proposals/{p['id']}/decision", {"approve": True}, headers=ctx["buyer"])
    assert nolevel.json()["error"]["code"] == "approval_limit_exceeded"
    pend = api.get("/approvals/pending", headers=ctx["manager2"]).json()
    assert [x["id"] for x in pend["proposals"]] == [p["id"]]
    ok = api.post(
        f"/proposals/{p['id']}/decision",
        {"approve": True, "note": "ok"},
        headers=ctx["manager2"],
        expect=200,
    ).json()
    assert ok["status"] == "APPROVED" and len(ok["purchase_orders"]) == 2
    assert ok["approvals"][0]["approver_level"] == 1
    req = api.get(f"/requirements/{rid}").json()
    assert req["status"] == "ORDERED"
    assert api.get(f"/rfqs/{rfq['id']}").json()["status"] == "CLOSED"
    pos = api.get("/purchase-orders", params={"requirement_id": rid}).json()["items"]
    by_sup = {po["supplier"]["code"]: po for po in pos}
    po_a = api.get(f"/purchase-orders/{by_sup[sups[0][0]['code']]['id']}").json()
    rev = po_a["revisions"][0]
    assert po_a["status"] == "ISSUED" and po_a["terms_intact"]
    assert D(rev["items"][0]["quantity"]) == 60 and D(rev["total"]) == D("70800.00")
    assert rev["payment_terms"] == "30 days credit" and len(rev["terms_hash"]) == 64
    # Locked terms: the DB refuses edits to revisions and items
    with engine.connect() as c:
        with pytest.raises(DBAPIError):
            c.execute(text("UPDATE purchase_order_items SET unit_price = 1"))
        c.rollback()
        with pytest.raises(DBAPIError):
            c.execute(text("UPDATE purchase_order_revisions SET total = 1"))
        c.rollback()
        with pytest.raises(DBAPIError):
            c.execute(text("DELETE FROM purchase_approvals"))
    # Finance can read POs but not send or amend
    fin = api.user("FINANCE_EMPLOYEE")
    api.get(f"/purchase-orders/{po_a['id']}", headers=fin, expect=200)
    api.post(f"/purchase-orders/{po_a['id']}/send", headers=fin, expect=403)


def test_value_band_requires_level_two(api, ctx, fake_ai):
    api.client.put(
        "/api/v1/settings/purchase.approval_l1_max_value",
        json={"value": 50000, "reason": "test band"},
        headers=api.admin,
    )
    rid, rfq, _ = setup_rfq(api, ctx, suppliers=1)
    validated_quote(api, ctx, fake_ai, 0, rfq, 1000, 100, 7)
    rec = _recommend(api, ctx, fake_ai, rid)
    p = _submit_from_rec(api, ctx, rid, rec, ctx["buyer"]).json()
    assert p["required_level"] == 2
    r = api.post(f"/proposals/{p['id']}/decision", {"approve": True}, headers=ctx["manager"])
    assert r.status_code == 403 and r.json()["error"]["code"] == "approval_limit_exceeded"
    assert api.get("/approvals/pending", headers=ctx["manager"]).json()["proposals"] == []
    api.post(f"/proposals/{p['id']}/decision", {"approve": True}, headers=ctx["senior"], expect=200)


def test_override_and_rejection(api, ctx, fake_ai):
    rid, rfq, sups = setup_rfq(api, ctx)
    q0 = validated_quote(api, ctx, fake_ai, 0, rfq, 1000, 100, 7)
    q1 = validated_quote(api, ctx, fake_ai, 1, rfq, 1100, 100, 7)
    rec = _recommend(api, ctx, fake_ai, rid)
    assert rec["options"][0]["allocations"][0]["quotation_id"] == q0["id"]
    # Choosing the other supplier is allowed without justification (FR-09 default)
    p = api.post(
        "/proposals",
        {
            "requirement_id": rid,
            "recommendation_id": rec["id"],
            "lines": [{"quotation_item_id": q1["items"][0]["id"], "quantity": "100"}],
        },
        headers=ctx["buyer"],
        expect=201,
    ).json()
    assert p["follows_recommendation"] is False
    # Rejection needs a reason
    api.post(
        f"/proposals/{p['id']}/decision", {"approve": False}, headers=ctx["manager"], expect=400
    )
    api.post(
        f"/proposals/{p['id']}/decision",
        {"approve": False, "note": "use the cheaper supplier"},
        headers=ctx["manager"],
        expect=200,
    )
    # Policy switch: override note mandatory
    api.client.put(
        "/api/v1/settings/purchase.override_justification_required",
        json={"value": True, "reason": "audit asked"},
        headers=api.admin,
    )
    r = api.post(
        "/proposals",
        {
            "requirement_id": rid,
            "recommendation_id": rec["id"],
            "lines": [{"quotation_item_id": q1["items"][0]["id"], "quantity": "100"}],
        },
        headers=ctx["buyer"],
    )
    assert r.json()["error"]["code"] == "override_note_required"


def test_allocation_rules(api, ctx, fake_ai):
    rid, rfq, _ = setup_rfq(api, ctx, suppliers=1)
    q = validated_quote(api, ctx, fake_ai, 0, rfq, 1000, 80, 7)
    item = q["items"][0]["id"]

    def submit(qty, **kw):
        return api.post(
            "/proposals",
            {"requirement_id": rid, "lines": [{"quotation_item_id": item, "quantity": qty}], **kw},
            headers=ctx["buyer"],
        )

    assert submit("90").json()["error"]["code"] == "exceeds_offer"
    assert submit("80").json()["error"]["code"] == "shortfall_reason_required"
    ok = submit("80", shortfall_reason="Balance 20 kg via next requirement")
    assert ok.status_code == 201 and ok.json()["shortfall_reason"]


def test_stale_proposal_cannot_be_approved(api, ctx, fake_ai):
    rid, rfq, _ = setup_rfq(api, ctx, suppliers=1)
    validated_quote(api, ctx, fake_ai, 0, rfq, 1000, 100, 7)
    rec = _recommend(api, ctx, fake_ai, rid)
    p = _submit_from_rec(api, ctx, rid, rec, ctx["buyer"]).json()
    # Stock is found → the requirement's net quantity drops after submission
    api.post(
        "/inventory/adjustments",
        {
            "material_id": ctx["material"]["id"],
            "warehouse_id": ctx["wh1"]["id"],
            "quantity_delta": "30",
            "reason": "found in WH1",
        },
        expect=201,
    )
    r = api.post(f"/proposals/{p['id']}/decision", {"approve": True}, headers=ctx["manager"])
    assert r.status_code == 409 and r.json()["error"]["code"] == "requirement_quantity_changed"
    api.post(
        f"/proposals/{p['id']}/withdraw",
        {"reason": "qty changed"},
        headers=ctx["buyer"],
        expect=200,
    )


def test_send_po_by_email_and_amendment(api, ctx, fake_ai):
    rid, rfq, sups = setup_rfq(api, ctx, suppliers=1)
    validated_quote(api, ctx, fake_ai, 0, rfq, 1000, 100, 7)
    rec = _recommend(api, ctx, fake_ai, rid)
    p = _submit_from_rec(api, ctx, rid, rec, ctx["buyer"]).json()
    p = api.post(
        f"/proposals/{p['id']}/decision", {"approve": True}, headers=ctx["manager"], expect=200
    ).json()
    po_id = p["purchase_orders"][0]["id"]
    messaging.OUTBOX.clear()
    po = api.post(f"/purchase-orders/{po_id}/send", headers=ctx["buyer"], expect=200).json()
    assert po["status"] == "SENT" and po["send_channel"] == "EMAIL"
    assert messaging.OUTBOX[0]["to"] == "sales0@sup0.example"
    assert po["number"] in messaging.OUTBOX[0]["subject"]
    assert "118,000.00" in messaging.OUTBOX[0]["body"]
    comms = api.get(f"/suppliers/{sups[0][0]['id']}/communications").json()
    assert any(c["kind"] == "PURCHASE_ORDER" for c in comms)
    # A formal amendment needs reason + supplier agreement and a different approver
    no_ref = api.post(
        f"/purchase-orders/{po_id}/amendments",
        {"reason": "steel index up", "supplier_agreement_ref": ""},
        headers=ctx["manager"],
    )
    assert no_ref.status_code == 422
    api.post(
        f"/purchase-orders/{po_id}/amendments",
        {"reason": "x", "supplier_agreement_ref": "y"},
        headers=ctx["buyer"],
        expect=403,
    )
    a = api.post(
        f"/purchase-orders/{po_id}/amendments",
        {
            "reason": "Steel index rose; supplier asked +2%",
            "supplier_agreement_ref": "Email from supplier 2026-11-20, agreed by phone",
            "items": [{"line_no": 1, "unit_price": "1020"}],
        },
        headers=ctx["manager"],
        expect=201,
    ).json()
    assert D(a["old_total"]) == D("118000.00") and D(a["new_total"]) == D("120360.00")
    own = api.post(f"/amendments/{a['id']}/decision", {"approve": True}, headers=ctx["manager"])
    assert own.json()["error"]["code"] == "self_approval"
    api.post(
        f"/amendments/{a['id']}/decision", {"approve": True}, headers=ctx["manager2"], expect=200
    )
    po = api.get(f"/purchase-orders/{po_id}").json()
    assert po["current_revision"] == 2 and D(po["total"]) == D("120360.00")
    assert po["status"] == "ISSUED"  # amended terms must be re-sent
    assert D(po["revisions"][0]["total"]) == D("118000.00")  # original kept unchanged
    assert po["terms_intact"]


def test_quote_after_confirmation_is_not_applied(api, ctx, fake_ai):
    rid, rfq, sups = setup_rfq(api, ctx, suppliers=1)
    validated_quote(api, ctx, fake_ai, 0, rfq, 1000, 100, 7)
    rec = _recommend(api, ctx, fake_ai, rid)
    p = _submit_from_rec(api, ctx, rid, rec, ctx["buyer"]).json()
    p = api.post(
        f"/proposals/{p['id']}/decision", {"approve": True}, headers=ctx["manager"], expect=200
    ).json()
    fake_ai.responses.append(quote_payload(1200, 100, 7, ref="Q-0"))
    m = reply(api, 0, rfq, body_for(1200, 100, 7, ref="Q-0"))
    q = extract(api, ctx, m["id"])
    assert q["after_confirmation"] and any(f["code"] == "after_confirmation" for f in q["flags"])
    po = api.get(f"/purchase-orders/{p['purchase_orders'][0]['id']}").json()
    assert D(po["revisions"][-1]["items"][0]["unit_price"]) == 1000
    notes = api.get("/notifications", headers=ctx["manager"]).json()["items"]
    assert any(n["kind"] == "quote_after_confirmation" for n in notes)


def test_cancel_po_returns_requirement_for_reallocation(api, ctx, fake_ai):
    rid, rfq, _ = setup_rfq(api, ctx, suppliers=1)
    validated_quote(api, ctx, fake_ai, 0, rfq, 1000, 100, 7)
    rec = _recommend(api, ctx, fake_ai, rid)
    p = _submit_from_rec(api, ctx, rid, rec, ctx["buyer"]).json()
    p = api.post(
        f"/proposals/{p['id']}/decision", {"approve": True}, headers=ctx["manager"], expect=200
    ).json()
    po_id = p["purchase_orders"][0]["id"]
    api.post(f"/purchase-orders/{po_id}/cancel", {"reason": "x"}, headers=ctx["buyer"], expect=403)
    po = api.post(
        f"/purchase-orders/{po_id}/cancel",
        {"reason": "Supplier cannot honour the date"},
        headers=ctx["manager"],
        expect=200,
    ).json()
    assert po["status"] == "CANCELLED"
    assert api.get(f"/requirements/{rid}").json()["status"] == "FINALISED"


def test_gemini_client_request_and_parsing(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "gemini_api_key", None)
    with pytest.raises(ai.AIUnavailable):
        ai.generate_json(system="x", parts=[ai.text_part("y")], schema={"type": "OBJECT"})
    monkeypatch.setattr(s, "gemini_api_key", "test-key-123")
    seen = {}

    def fake_post(url, json, headers, timeout):
        seen.update(url=url, json=json, headers=headers)
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]},
        )

    monkeypatch.setattr(httpx, "post", fake_post)
    out = ai.generate_json(system="sys", parts=[ai.text_part("hello")], schema={"type": "OBJECT"})
    assert out == {"ok": True}
    assert "test-key-123" not in seen["url"] and seen["headers"]["x-goog-api-key"] == "test-key-123"
    assert seen["json"]["generationConfig"]["temperature"] == 0
    assert seen["json"]["generationConfig"]["responseMimeType"] == "application/json"
    monkeypatch.setattr(
        httpx,
        "post",
        lambda *a, **k: httpx.Response(429, json={"error": {"message": "quota exceeded"}}),
    )
    with pytest.raises(ai.AIError, match="429"):
        ai.generate_json(system="s", parts=[], schema={})
