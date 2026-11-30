import threading
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text

from app.core.db import engine

TOMORROW = str(date.today() + timedelta(days=1))


@pytest.fixture
def site(api):
    s = api.setup_site()
    s["prod"] = api.user("PRODUCTION_EMPLOYEE")
    s["wh"] = api.user("WAREHOUSE_OPERATOR")
    return s


def raise_req(api, site, qty, headers=None, **kw):
    body = {
        "warehouse_id": site["wh1"]["id"],
        "material_id": site["material"]["id"],
        "quantity": qty,
        "required_by": TOMORROW,
        **kw,
    }
    return api.post("/requisitions", body, headers=headers or site["prod"], expect=201).json()


def get_req(api, rid, headers=None):
    return api.get(f"/requisitions/{rid}", headers=headers).json()


def D(x) -> Decimal:
    return Decimal(str(x))


def test_full_stock_is_reserved_no_shortage(api, site):
    api.open_stock(site["material"]["id"], site["wh1"]["id"], "100")
    r = raise_req(api, site, "40")
    assert r["status"] == "APPROVED"  # default policy: no approval required
    assert D(r["quantity_reserved"]) == 40 and D(r["quantity_short"]) == 0
    assert r["shortage"] is None and r["can_issue_now"]
    avail = api.get(f"/materials/{site['material']['id']}/availability").json()
    assert D(avail[0]["on_hand"]) == 100 and D(avail[0]["available"]) == 60


def test_shortage_ticket_requirement_and_notification(api, site):
    api.open_stock(site["material"]["id"], site["wh1"]["id"], "30")
    r = raise_req(api, site, "100")
    assert D(r["quantity_reserved"]) == 30 and D(r["quantity_short"]) == 70
    sh = r["shortage"]
    assert sh["status"] == "OPEN" and D(sh["available_at_creation"]) == 30
    assert D(sh["initial_shortage"]) == 70 and sh["requirement_number"].startswith("PRQ-")
    notes = api.get("/notifications", headers=site["prod"]).json()
    assert any(n["kind"] == "shortage" and "short by 70" in n["title"] for n in notes["items"])
    # Reserved stock is not available to anyone else
    r2 = raise_req(api, site, "5")
    assert D(r2["quantity_reserved"]) == 0 and D(r2["quantity_short"]) == 5


def test_quarantine_and_damaged_never_available(api, site):
    m, w = site["material"]["id"], site["wh1"]["id"]
    api.open_stock(m, w, "50")
    api.post(
        "/inventory/adjustments",
        {
            "material_id": m,
            "warehouse_id": w,
            "stock_status": "QUARANTINE",
            "quantity_delta": "500",
            "reason": "test",
        },
        expect=201,
    )
    api.post(
        "/inventory/damages",
        {"material_id": m, "warehouse_id": w, "quantity": "10", "reason": "dropped"},
        expect=201,
    )
    r = raise_req(api, site, "60")
    assert D(r["quantity_reserved"]) == 40 and D(r["quantity_short"]) == 20


def test_approval_policy_and_no_self_approval(api, site):
    api.open_stock(site["material"]["id"], site["wh1"]["id"], "100")
    api.client.put(
        "/api/v1/settings/requisition.approval_required",
        json={"value": True, "reason": "policy"},
        headers=api.admin,
    )
    approver = api.user("PROCUREMENT_MANAGER")
    r = raise_req(api, site, "10")
    assert r["status"] == "PENDING_APPROVAL" and D(r["quantity_reserved"]) == 0
    # Production cannot approve; approver sees the notification
    api.post(f"/requisitions/{r['id']}/approve", {}, headers=site["prod"], expect=403)
    assert any(
        n["kind"] == "approval_needed"
        for n in api.get("/notifications", headers=approver).json()["items"]
    )
    # An approver cannot approve their own requisition
    own = raise_req(api, site, "1", headers=api.admin)
    assert (
        api.post(f"/requisitions/{own['id']}/approve", {}).json()["error"]["code"]
        == "self_approval"
    )
    ok = api.post(f"/requisitions/{r['id']}/approve", {"note": "ok"}, headers=approver, expect=200)
    assert ok.json()["status"] == "APPROVED" and D(ok.json()["quantity_reserved"]) == 10
    rej = raise_req(api, site, "2")
    api.post(
        f"/requisitions/{rej['id']}/reject", {"reason": "not needed"}, headers=approver, expect=200
    )
    assert get_req(api, rej["id"])["status"] == "REJECTED"


def test_issue_with_scan_partial_then_complete(api, site):
    m, w = site["material"]["id"], site["wh1"]["id"]
    api.open_stock(m, w, "30")
    r = raise_req(api, site, "50")
    barcode = site["material"]["barcodes"][0]["barcode"]
    # Over the reservation → refused, nothing posted
    over = api.post(
        f"/requisitions/{r['id']}/issue",
        {"quantity": "31", "scanned_barcode": barcode},
        headers=site["wh"],
    )
    assert over.status_code == 409 and over.json()["error"]["code"] == "exceeds_reserved"
    # Production employee cannot issue
    api.post(f"/requisitions/{r['id']}/issue", {"quantity": "1"}, headers=site["prod"], expect=403)
    t = api.post(
        f"/requisitions/{r['id']}/issue",
        {"quantity": "30", "scanned_barcode": barcode},
        headers=site["wh"],
        expect=201,
    ).json()
    assert t["txn_type"] == "MATERIAL_ISSUE" and t["reference_id"] == r["number"]
    r = get_req(api, r["id"])
    assert r["status"] == "PARTIALLY_ISSUED" and D(r["quantity_issued"]) == 30
    assert D(r["quantity_remaining"]) == 20 and D(r["quantity_short"]) == 20
    assert api.usable(m, w) == "0"
    # Stock arrives → automatically reserved for the open shortage → issue the rest
    api.post(
        "/inventory/adjustments",
        {"material_id": m, "warehouse_id": w, "quantity_delta": "25", "reason": "found"},
        expect=201,
    )
    r = get_req(api, r["id"])
    assert D(r["quantity_reserved"]) == 20 and D(r["quantity_short"]) == 0
    assert r["shortage"]["status"] == "RESOLVED"
    api.post(f"/requisitions/{r['id']}/issue", {"quantity": "20"}, headers=site["wh"], expect=201)
    r = get_req(api, r["id"])
    assert r["status"] == "ISSUED" and api.usable(m, w) == "5"
    assert api.get("/inventory/reconcile").json()["consistent"] is True


def test_scan_of_wrong_material_rejected(api, site):
    api.open_stock(site["material"]["id"], site["wh1"]["id"], "10")
    other = api.post(
        "/materials",
        {"code": "OTHER", "name": "Other", "category": "X", "uom": "NOS", "generate_barcode": True},
        expect=201,
    ).json()
    r = raise_req(api, site, "5")
    res = api.post(
        f"/requisitions/{r['id']}/issue",
        {"quantity": "5", "scanned_barcode": other["barcodes"][0]["barcode"]},
        headers=site["wh"],
    )
    assert res.status_code == 400 and res.json()["error"]["code"] == "scanned_material_mismatch"


def test_wait_for_full_blocks_partial_issue(api, site):
    api.open_stock(site["material"]["id"], site["wh1"]["id"], "10")
    r = raise_req(api, site, "15", fulfilment_preference="WAIT_FOR_FULL")
    assert r["can_issue_now"] is False
    res = api.post(f"/requisitions/{r['id']}/issue", {"quantity": "10"}, headers=site["wh"])
    assert res.json()["error"]["code"] == "waiting_for_full_quantity"
    # Requester changes their mind → partial allowed
    api.patch(
        f"/requisitions/{r['id']}",
        {"fulfilment_preference": "PARTIAL_ALLOWED", "reason": "need some now"},
        headers=site["prod"],
        expect=200,
    )
    api.post(f"/requisitions/{r['id']}/issue", {"quantity": "10"}, headers=site["wh"], expect=201)


def test_reduce_quantity_resolves_shortage_and_frees_stock(api, site):
    api.open_stock(site["material"]["id"], site["wh1"]["id"], "20")
    a = raise_req(api, site, "30")  # reserves 20, short 10
    b = raise_req(api, site, "5")  # short 5
    inc = api.patch(
        f"/requisitions/{a['id']}", {"quantity": "40", "reason": "more"}, headers=site["prod"]
    )
    assert inc.json()["error"]["code"] == "quantity_increase_not_allowed"
    a = api.patch(
        f"/requisitions/{a['id']}",
        {"quantity": "15", "reason": "less needed"},
        headers=site["prod"],
        expect=200,
    ).json()
    assert D(a["quantity_reserved"]) == 15 and a["shortage"]["status"] == "RESOLVED"
    b = get_req(api, b["id"])  # freed stock went to the other requisition
    assert D(b["quantity_reserved"]) == 5 and b["shortage"]["status"] == "RESOLVED"
    # Someone else's requisition cannot be modified
    other = api.user("PRODUCTION_EMPLOYEE")
    api.patch(
        f"/requisitions/{a['id']}", {"quantity": "1", "reason": "x"}, headers=other, expect=403
    )


def test_cancel_and_close_short_release_reservation(api, site):
    m, w = site["material"]["id"], site["wh1"]["id"]
    api.open_stock(m, w, "10")
    a = raise_req(api, site, "10")
    api.post(
        f"/requisitions/{a['id']}/cancel",
        {"reason": "plan changed"},
        headers=site["prod"],
        expect=200,
    )
    b = raise_req(api, site, "10")
    assert D(b["quantity_reserved"]) == 10
    api.post(f"/requisitions/{b['id']}/issue", {"quantity": "4"}, headers=site["wh"], expect=201)
    res = api.post(f"/requisitions/{b['id']}/cancel", {"reason": "x"}, headers=site["prod"])
    assert res.json()["error"]["code"] == "already_issued"
    b = api.post(
        f"/requisitions/{b['id']}/close",
        {"reason": "rest not needed"},
        headers=site["prod"],
        expect=200,
    ).json()
    assert b["status"] == "CLOSED" and D(b["quantity_reserved"]) == 0
    avail = api.get(f"/materials/{m}/availability").json()[0]
    assert D(avail["available"]) == 6 and D(avail["reserved"]) == 0


def test_transfer_cannot_take_reserved_stock(api, site):
    m, w1, w2 = site["material"]["id"], site["wh1"]["id"], site["wh2"]["id"]
    api.open_stock(m, w1, "50")
    raise_req(api, site, "40")
    res = api.post(
        "/inventory/transfers",
        {"material_id": m, "from_warehouse_id": w1, "to_warehouse_id": w2, "quantity": "11"},
    )
    assert res.status_code == 409 and res.json()["error"]["details"]["available"] == "10.0000"
    api.post(
        "/inventory/transfers",
        {"material_id": m, "from_warehouse_id": w1, "to_warehouse_id": w2, "quantity": "10"},
        expect=201,
    )


def test_damage_of_reserved_stock_rebalances_lowest_priority_first(api, site):
    m, w = site["material"]["id"], site["wh1"]["id"]
    api.open_stock(m, w, "20")
    urgent = raise_req(api, site, "10", priority="URGENT")
    low = raise_req(api, site, "10", priority="LOW")
    api.post(
        "/inventory/damages",
        {"material_id": m, "warehouse_id": w, "quantity": "6", "reason": "forklift"},
        expect=201,
    )
    urgent, low = get_req(api, urgent["id"]), get_req(api, low["id"])
    assert D(urgent["quantity_reserved"]) == 10
    assert D(low["quantity_reserved"]) == 4 and D(low["quantity_short"]) == 6
    assert low["shortage"]["status"] == "OPEN"
    assert api.get("/inventory/reconcile").json()["consistent"] is True


def test_issue_reversal_re_reserves(api, site):
    m, w = site["material"]["id"], site["wh1"]["id"]
    api.open_stock(m, w, "10")
    r = raise_req(api, site, "10")
    t = api.post(
        f"/requisitions/{r['id']}/issue", {"quantity": "10"}, headers=site["wh"], expect=201
    ).json()
    assert get_req(api, r["id"])["status"] == "ISSUED"
    api.post(
        f"/inventory/transactions/{t['id']}/reverse", {"reason": "wrong item picked"}, expect=201
    )
    r = get_req(api, r["id"])
    assert r["status"] == "APPROVED" and D(r["quantity_issued"]) == 0
    assert D(r["quantity_reserved"]) == 10 and api.usable(m, w) == "10"


def test_issue_idempotent(api, site):
    m, w = site["material"]["id"], site["wh1"]["id"]
    api.open_stock(m, w, "10")
    r = raise_req(api, site, "10")
    h = {**site["wh"], "Idempotency-Key": str(uuid.uuid4())}
    a = api.post(f"/requisitions/{r['id']}/issue", {"quantity": "3"}, headers=h, expect=201).json()
    b = api.post(f"/requisitions/{r['id']}/issue", {"quantity": "3"}, headers=h, expect=201).json()
    assert a["id"] == b["id"] and api.usable(m, w) == "7"


def test_production_sees_only_own_requisitions(api, site):
    api.open_stock(site["material"]["id"], site["wh1"]["id"], "10")
    mine = raise_req(api, site, "1")
    other_user = api.user("PRODUCTION_EMPLOYEE")
    theirs = raise_req(api, site, "1", headers=other_user)
    listed = api.get("/requisitions", headers=site["prod"]).json()["items"]
    assert [r["id"] for r in listed] == [mine["id"]]
    api.get(f"/requisitions/{theirs['id']}", headers=site["prod"], expect=403)
    assert api.get("/requisitions", headers=site["wh"]).json()["total"] == 2
    to_issue = api.get("/requisitions", headers=site["wh"], params={"to_issue": True}).json()
    assert to_issue["total"] == 2


def test_concurrent_requisitions_never_overreserve(api, site):
    """20 parallel requests for 10 each against 100 in stock: exactly 100 reserved in total."""
    m, w = site["material"]["id"], site["wh1"]["id"]
    api.open_stock(m, w, "100")
    headers = site["prod"]
    results = []

    def worker():
        r = api.client.post(
            "/api/v1/requisitions",
            headers=headers,
            json={"warehouse_id": w, "material_id": m, "quantity": "10", "required_by": TOMORROW},
        )
        results.append(r.status_code)

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(201) == 20
    with engine.connect() as c:
        reserved = c.execute(
            text(
                "SELECT sum(quantity_reserved - quantity_issued - quantity_released) "
                "FROM stock_reservations"
            )
        ).scalar_one()
        short = c.execute(text("SELECT sum(quantity_short) FROM shortage_tickets")).scalar_one()
        prq = c.execute(text("SELECT count(*) FROM procurement_requirements")).scalar_one()
    assert reserved == 100 and short == 100
    assert prq == 1  # all shortages consolidated into ONE requirement
