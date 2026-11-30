import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.core.db import SessionLocal, engine
from app.services import messaging, rfqs
from tests.test_procurement import expire_window
from tests.test_requisitions import raise_req

SECRET = {"X-Webhook-Secret": "test-webhook-secret"}


@pytest.fixture
def ctx(api):
    s = api.setup_site()
    s["prod"] = api.user("PRODUCTION_EMPLOYEE")
    s["buyer"] = api.user("PROCUREMENT_EMPLOYEE")
    s["manager"] = api.user("PROCUREMENT_MANAGER")
    return s


def make_supplier(
    api,
    ctx,
    name="Shree Steels Pvt Ltd",
    email="sales@shree.example",
    whatsapp="98765 43210",
    verify=True,
    map_material=True,
    channel="EMAIL",
):
    s = api.post(
        "/suppliers",
        {"legal_name": name, "gstin": None, "payment_terms": "30 days"},
        headers=ctx["buyer"],
        expect=201,
    ).json()
    c = api.post(
        f"/suppliers/{s['id']}/contacts",
        {
            "name": "Ravi",
            "email": email,
            "whatsapp": whatsapp,
            "preferred_channel": channel,
            "is_primary": True,
        },
        headers=ctx["buyer"],
        expect=201,
    ).json()
    if verify:
        api.post(
            f"/suppliers/{s['id']}/contacts/{c['id']}/verify",
            {"method": "Called back on number from signed letterhead"},
            headers=ctx["manager"],
            expect=200,
        )
    if map_material:
        api.post(
            f"/suppliers/{s['id']}/materials",
            {"material_id": ctx["material"]["id"], "lead_time_days": 7},
            headers=ctx["buyer"],
            expect=201,
        )
    return s, c


def finalised_requirement(api, ctx, qty="40"):
    r = raise_req(api, ctx, qty)
    rid = r["shortage"]["requirement_id"]
    api.post(f"/requirements/{rid}/finalise", {}, headers=ctx["buyer"], expect=200)
    return rid


def inbound(api, payload, files=None):
    return api.client.post(
        "/api/v1/integrations/inbound",
        headers=SECRET,
        data={"payload": json.dumps(payload)},
        files=files,
    )


# ---------------------------------------------------------------- supplier master
def test_supplier_controlled_update_and_history(api, ctx):
    s, _ = make_supplier(api, ctx)
    assert s["code"].startswith("SUP-")
    no_reason = api.client.patch(
        f"/api/v1/suppliers/{s['id']}",
        json={"version": 1, "payment_terms": "45 days"},
        headers=ctx["buyer"],
    )
    assert no_reason.status_code == 422
    upd = api.patch(
        f"/suppliers/{s['id']}",
        {"version": 1, "reason": "renegotiated", "payment_terms": "45 days"},
        headers=ctx["buyer"],
        expect=200,
    ).json()
    assert upd["version"] == 2 and upd["payment_terms"] == "45 days"
    stale = api.patch(
        f"/suppliers/{s['id']}",
        {"version": 1, "reason": "x", "payment_terms": "60 days"},
        headers=ctx["buyer"],
    )
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_version"
    dup = api.post("/suppliers", {"legal_name": "shree steels pvt ltd"}, headers=ctx["buyer"])
    assert dup.status_code == 409
    # Production cannot read suppliers; finance can read but not write
    api.get("/suppliers", headers=ctx["prod"], expect=403)
    fin = api.user("FINANCE_EMPLOYEE")
    api.get("/suppliers", headers=fin, expect=200)
    api.post("/suppliers", {"legal_name": "X"}, headers=fin, expect=403)
    logs = api.get("/audit-logs", params={"entity_type": "supplier"}).json()["items"]
    assert any(
        log["action"] == "supplier.update" and log["reason"] == "renegotiated" for log in logs
    )


def test_contact_verification_four_eyes_and_reset_on_change(api, ctx):
    s, c = make_supplier(api, ctx, verify=False)
    assert c["whatsapp"] == "+919876543210"  # normalised
    # The person who entered the contact cannot verify it (and lacks the permission anyway)
    api.post(
        f"/suppliers/{s['id']}/contacts/{c['id']}/verify",
        {"method": "x"},
        headers=ctx["buyer"],
        expect=403,
    )
    mgr_created = api.post(
        f"/suppliers/{s['id']}/contacts",
        {"name": "Self", "email": "self@shree.example"},
        headers=ctx["manager"],
        expect=201,
    ).json()
    own = api.post(
        f"/suppliers/{s['id']}/contacts/{mgr_created['id']}/verify",
        {"method": "trust me"},
        headers=ctx["manager"],
    )
    assert own.json()["error"]["code"] == "four_eyes"
    ok = api.post(
        f"/suppliers/{s['id']}/contacts/{c['id']}/verify",
        {"method": "video call"},
        headers=ctx["manager"],
        expect=200,
    ).json()
    assert ok["verification_status"] == "VERIFIED"
    changed = api.patch(
        f"/suppliers/{s['id']}/contacts/{c['id']}",
        {"email": "new@shree.example", "reason": "new sales desk"},
        headers=ctx["buyer"],
        expect=200,
    ).json()
    assert changed["verification_status"] == "UNVERIFIED"


def test_supplier_suggestions_keep_new_suppliers_eligible(api, ctx):
    make_supplier(api, ctx, name="Old Hand Metals", email="a@old.example", whatsapp=None)
    new, _ = make_supplier(api, ctx, name="Newcomer Alloys", email="b@new.example", whatsapp=None)
    sug = api.get(
        "/suppliers/suggestions",
        params={"material_id": ctx["material"]["id"]},
        headers=ctx["buyer"],
    ).json()
    names = [x["name"] for x in sug]
    assert "Newcomer Alloys" in names and all(x["is_new"] for x in sug)


# ---------------------------------------------------------------- RFQs
def test_rfq_requires_finalised_requirement_and_blocks_duplicates(api, ctx):
    s, c = make_supplier(api, ctx)
    r = raise_req(api, ctx, "40")
    rid = r["shortage"]["requirement_id"]
    early = api.post(
        "/rfqs",
        {"requirement_id": rid, "recipients": [{"supplier_id": s["id"]}]},
        headers=ctx["buyer"],
    )
    assert early.status_code == 409 and early.json()["error"]["code"] == "requirement_not_finalised"
    api.post(f"/requirements/{rid}/finalise", {}, headers=ctx["buyer"], expect=200)
    rfq = api.post(
        "/rfqs",
        {"requirement_id": rid, "recipients": [{"supplier_id": s["id"]}]},
        headers=ctx["buyer"],
        expect=201,
    ).json()
    assert rfq["status"] == "DRAFT" and float(rfq["quantity"]) == 40
    assert "PLANT1" in rfq["delivery_location"]
    dup = api.post(
        "/rfqs",
        {"requirement_id": rid, "recipients": [{"supplier_id": s["id"]}]},
        headers=ctx["buyer"],
    )
    assert dup.json()["error"]["code"] == "rfq_already_open"


def test_rfq_send_email_and_manual_channels(api, ctx):
    s1, _ = make_supplier(api, ctx)
    s2, c2 = make_supplier(
        api,
        ctx,
        name="Phone Only Traders",
        email=None,
        whatsapp="+91 99999 00000",
        channel="WHATSAPP",
    )
    rid = finalised_requirement(api, ctx)
    rfq = api.post(
        "/rfqs",
        {
            "requirement_id": rid,
            "recipients": [{"supplier_id": s1["id"]}, {"supplier_id": s2["id"]}],
        },
        headers=ctx["buyer"],
        expect=201,
    ).json()
    sent = api.post(f"/rfqs/{rfq['id']}/send", headers=ctx["buyer"], expect=200).json()
    status = {x["supplier"]["code"]: x for x in sent["recipients"]}
    assert status[s1["code"]]["send_status"] == "SENT"  # email dispatched (eager worker)
    assert status[s2["code"]]["send_status"] == "MANUAL"
    assert len(messaging.OUTBOX) == 1 and rfq["number"] in messaging.OUTBOX[0]["subject"]
    assert "Quantity:" in messaging.OUTBOX[0]["body"]
    assert api.get(f"/requirements/{rid}").json()["status"] == "RFQ_IN_PROGRESS"
    wa = status[s2["code"]]
    after = api.post(
        f"/rfqs/{rfq['id']}/recipients/{wa['id']}/mark-sent",
        {"note": "sent from procurement phone"},
        headers=ctx["buyer"],
        expect=200,
    ).json()
    assert {x["send_status"] for x in after["recipients"]} == {"SENT"}
    comms = api.get(f"/rfqs/{rfq['id']}/communications").json()
    assert {(x["channel"], x["direction"]) for x in comms} == {
        ("EMAIL", "OUTBOUND"),
        ("WHATSAPP", "OUTBOUND"),
    }


def _sent_rfq(api, ctx):
    s, c = make_supplier(api, ctx)
    rid = finalised_requirement(api, ctx)
    rfq = api.post(
        "/rfqs",
        {"requirement_id": rid, "recipients": [{"supplier_id": s["id"]}]},
        headers=ctx["buyer"],
        expect=201,
    ).json()
    api.post(f"/rfqs/{rfq['id']}/send", headers=ctx["buyer"], expect=200)
    return s, c, rid, rfq


def test_inbound_from_verified_contact_is_matched_and_idempotent(api, ctx):
    s, c, rid, rfq = _sent_rfq(api, ctx)
    payload = {
        "channel": "WHATSAPP",
        "sender": "+919876543210",
        "message_id": "wamid.1",
        "body": f"Hi, quote for {rfq['number']}: Rs 182/kg, 7 days",
    }
    r1 = inbound(
        api, payload, files=[("files", ("quote.pdf", b"%PDF-1.4 fake", "application/pdf"))]
    )
    assert r1.status_code == 201, r1.text
    m = r1.json()
    assert m["identity_status"] == "MATCHED" and m["supplier"]["id"] == s["id"]
    assert m["rfq_id"] == rfq["id"] and m["attachments"][0]["filename"] == "quote.pdf"
    r2 = inbound(api, payload)  # provider retried the webhook
    assert r2.json()["id"] == m["id"]
    rcp = api.get(f"/rfqs/{rfq['id']}").json()["recipients"][0]
    assert rcp["response_status"] == "RESPONDED"
    att = api.client.get(f"/api/v1/attachments/{m['attachments'][0]['id']}", headers=api.admin)
    assert att.content == b"%PDF-1.4 fake"


def test_company_name_alone_is_not_identity(api, ctx):
    s, c, rid, rfq = _sent_rfq(api, ctx)
    r = inbound(
        api,
        {
            "channel": "WHATSAPP",
            "sender": "+91 88888 77777",
            "message_id": "wamid.2",
            "body": f"This is Shree Steels Pvt Ltd. Our quote for {rfq['number']} ...",
        },
    )
    m = r.json()
    assert m["identity_status"] == "UNKNOWN" and m["supplier"] is None
    rcp = api.get(f"/rfqs/{rfq['id']}").json()["recipients"][0]
    assert rcp["response_status"] == "AWAITING"
    queue = api.get("/communications", params={"needs_verification": True}).json()
    assert [x["id"] for x in queue["items"]] == [m["id"]]
    # Buyer cannot route it; the manager verifies and links it to the supplier
    api.post(
        f"/communications/{m['id']}/verify",
        {"approve": True, "note": "x", "supplier_id": s["id"]},
        headers=ctx["buyer"],
        expect=403,
    )
    v = api.post(
        f"/communications/{m['id']}/verify",
        {
            "approve": True,
            "supplier_id": s["id"],
            "note": "Called Ravi on verified number; new phone of their MD",
        },
        headers=ctx["manager"],
        expect=200,
    ).json()
    assert v["identity_status"] == "HUMAN_VERIFIED" and v["rfq_id"] == rfq["id"]
    assert api.get(f"/rfqs/{rfq['id']}").json()["recipients"][0]["response_status"] == "RESPONDED"


def test_unverified_contact_goes_to_queue(api, ctx):
    s, c = make_supplier(api, ctx, verify=False)
    m = inbound(
        api,
        {
            "channel": "EMAIL",
            "sender": "Sales@Shree.example",
            "message_id": "<m1@x>",
            "body": "price list",
        },
    ).json()
    assert m["identity_status"] == "UNVERIFIED_CONTACT" and m["supplier"] is None
    assert m["extra"]["candidate_supplier_id"] == s["id"]


def test_webhook_requires_secret(api, ctx):
    r = api.client.post(
        "/api/v1/integrations/inbound",
        data={"payload": json.dumps({"channel": "EMAIL", "sender": "a@b.co"})},
    )
    assert r.status_code == 403
    r = api.client.post(
        "/api/v1/integrations/inbound",
        headers={"X-Webhook-Secret": "nope"},
        data={"payload": json.dumps({"channel": "EMAIL", "sender": "a@b.co"})},
    )
    assert r.status_code == 403


def test_manual_phone_response_and_decline(api, ctx):
    s, c, rid, rfq = _sent_rfq(api, ctx)
    # Buyer records a call against a verified contact → trusted
    r = api.client.post(
        f"/api/v1/rfqs/{rfq['id']}/responses",
        headers=ctx["buyer"],
        data={
            "supplier_id": s["id"],
            "contact_id": c["id"],
            "channel": "PHONE",
            "body": "Cannot supply this month",
            "declined": "true",
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["identity_status"] == "MATCHED"
    assert api.get(f"/rfqs/{rfq['id']}").json()["recipients"][0]["response_status"] == "DECLINED"


def test_manual_entry_without_verified_contact_needs_second_person(api, ctx):
    s, c, rid, rfq = _sent_rfq(api, ctx)
    r = api.client.post(
        f"/api/v1/rfqs/{rfq['id']}/responses",
        headers=ctx["manager"],
        data={"supplier_id": s["id"], "channel": "PORTAL", "body": "Portal quote 180/kg"},
    )
    m = r.json()
    assert m["identity_status"] == "UNVERIFIED_CONTACT"
    own = api.post(
        f"/communications/{m['id']}/verify",
        {"approve": True, "note": "mine"},
        headers=ctx["manager"],
    )
    assert own.json()["error"]["code"] == "four_eyes"
    api.post(
        f"/communications/{m['id']}/verify",
        {"approve": True, "note": "checked on supplier portal login"},
        expect=200,
    )


def test_followups_auto_remind_then_escalate(api, ctx):
    s, c, rid, rfq = _sent_rfq(api, ctx)
    api.client.put(
        "/api/v1/settings/rfq.max_auto_reminders",
        json={"value": 1, "reason": "t"},
        headers=api.admin,
    )
    past = datetime.now(UTC) - timedelta(minutes=1)
    with engine.begin() as conn:
        conn.execute(text("UPDATE rfq_recipients SET follow_up_due_at = :t"), {"t": past})
    with SessionLocal() as db:
        assert rfqs.run_followups(db) == {"emailed": 1, "escalated": 0}
    assert messaging.OUTBOX[-1]["subject"].startswith("Reminder:")
    with engine.begin() as conn:
        conn.execute(text("UPDATE rfq_recipients SET follow_up_due_at = :t"), {"t": past})
    with SessionLocal() as db:
        assert rfqs.run_followups(db) == {"emailed": 0, "escalated": 1}
    notes = api.get("/notifications", headers=ctx["buyer"]).json()["items"]
    assert any(n["kind"] == "rfq_overdue" for n in notes)
    with SessionLocal() as db:  # not due again yet
        assert rfqs.run_followups(db) == {"emailed": 0, "escalated": 0}


def test_reopen_flags_revision_and_revised_rfq_supersedes(api, ctx):
    s, c, rid, rfq = _sent_rfq(api, ctx)
    late = raise_req(api, ctx, "10")  # arrives after finalisation → waits
    assert late["shortage"]["requirement_id"] is None
    api.post(
        f"/requirements/{rid}/reopen", {"reason": "late demand"}, headers=ctx["buyer"], expect=200
    )
    # Cannot send/raise RFQs while collecting again
    expire_window(rid)
    api.post("/requirements/close-expired-windows", headers=ctx["buyer"], expect=200)
    req = api.get(f"/requirements/{rid}").json()
    assert req["status"] == "RFQ_IN_PROGRESS" and float(req["procurement_quantity"]) == 50
    assert req["rfq_revision_needed"] is True
    rev = api.post(
        "/rfqs",
        {
            "requirement_id": rid,
            "revision_of_id": rfq["id"],
            "recipients": [{"supplier_id": s["id"]}],
        },
        headers=ctx["buyer"],
        expect=201,
    ).json()
    assert float(rev["quantity"]) == 50
    api.post(f"/rfqs/{rev['id']}/send", headers=ctx["buyer"], expect=200)
    assert api.get(f"/rfqs/{rfq['id']}").json()["status"] == "SUPERSEDED"
    assert "REVISED RFQ" in messaging.OUTBOX[-1]["body"]
    assert api.get(f"/requirements/{rid}").json()["rfq_revision_needed"] is False


def test_rfq_close_marks_no_response(api, ctx):
    s, c, rid, rfq = _sent_rfq(api, ctx)
    closed = api.post(
        f"/rfqs/{rfq['id']}/close", {"note": "deadline passed"}, headers=ctx["buyer"], expect=200
    ).json()
    assert closed["recipients"][0]["response_status"] == "NO_RESPONSE"


def test_inbound_rfq_guess_when_single_open_rfq(api, ctx):
    s, c, rid, rfq = _sent_rfq(api, ctx)
    m = inbound(
        api,
        {
            "channel": "EMAIL",
            "sender": "sales@shree.example",
            "message_id": str(uuid.uuid4()),
            "subject": "Our offer",
            "body": "Please find attached",
        },
    ).json()
    assert m["identity_status"] == "MATCHED" and m["rfq_id"] == rfq["id"]
