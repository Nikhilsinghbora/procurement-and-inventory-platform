from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.db import SessionLocal, engine
from app.models import ProcurementRequirement
from app.services import procurement
from tests.test_requisitions import TOMORROW, raise_req


@pytest.fixture
def site(api):
    s = api.setup_site()
    s["prod"] = api.user("PRODUCTION_EMPLOYEE")
    s["buyer"] = api.user("PROCUREMENT_EMPLOYEE")
    return s


def D(x):
    return Decimal(str(x))


def expire_window(rid: int):
    with engine.begin() as c:
        c.execute(
            text(
                "UPDATE procurement_requirements SET window_closes_at = now() - interval '1 min' "
                "WHERE id = :id"
            ),
            {"id": rid},
        )


def test_shortages_consolidate_within_window(api, site):
    a = raise_req(api, site, "30")
    b = raise_req(api, site, "20")
    assert a["shortage"]["requirement_id"] == b["shortage"]["requirement_id"]
    rid = a["shortage"]["requirement_id"]
    req = api.get(f"/requirements/{rid}", headers=site["buyer"]).json()
    assert req["status"] == "COLLECTING" and D(req["shortage_quantity"]) == 50
    assert req["line_count"] == 2
    opened = datetime.fromisoformat(req["window_opened_at"])
    closes = datetime.fromisoformat(req["window_closes_at"])
    assert closes - opened == timedelta(minutes=180)  # default 3 h window
    assert {ln["requisition_number"] for ln in req["lines"]} == {a["number"], b["number"]}
    # production employee has no procurement access
    api.get(f"/requirements/{rid}", headers=site["prod"], expect=403)


def test_window_setting_is_configurable_and_validated(api, site):
    bad = api.client.put(
        "/api/v1/settings/demand.collection_window_minutes",
        json={"value": 5, "reason": "x"},
        headers=api.admin,
    )
    assert bad.status_code == 400
    api.client.put(
        "/api/v1/settings/demand.collection_window_minutes",
        json={"value": 240, "reason": "Apex prefers 4h"},
        headers=api.admin,
    )
    nope = api.client.put(
        "/api/v1/settings/demand.collection_window_minutes",
        json={"value": 200, "reason": "x"},
        headers=site["buyer"],
    )
    assert nope.status_code == 403
    a = raise_req(api, site, "5")
    req = api.get(f"/requirements/{a['shortage']['requirement_id']}").json()
    delta = datetime.fromisoformat(req["window_closes_at"]) - datetime.fromisoformat(
        req["window_opened_at"]
    )
    assert delta == timedelta(minutes=240)


def test_window_expiry_finalises_and_later_demand_waits(api, site):
    a = raise_req(api, site, "30")
    rid = a["shortage"]["requirement_id"]
    expire_window(rid)
    with SessionLocal() as db:
        assert procurement.close_expired_windows(db) == [db.get(ProcurementRequirement, rid).number]
    req = api.get(f"/requirements/{rid}").json()
    assert req["status"] == "FINALISED"
    # New demand after the window does NOT silently change the finalised requirement
    b = raise_req(api, site, "7")
    assert b["shortage"]["requirement_id"] is None
    req = api.get(f"/requirements/{rid}").json()
    assert D(req["shortage_quantity"]) == 30 and D(req["waiting_demand"]) == 7
    assert [s["number"] for s in req["waiting_shortages"]] == [b["shortage"]["number"]]
    unlinked = api.get("/shortages", params={"unlinked": True}).json()
    assert unlinked["total"] == 1
    # Reopen pulls it in, recalculates and starts a new window; versions keep history
    api.post(
        f"/requirements/{rid}/reopen", {"reason": "late demand"}, headers=site["buyer"], expect=200
    )
    req = api.get(f"/requirements/{rid}").json()
    assert req["status"] == "COLLECTING" and D(req["shortage_quantity"]) == 37
    events = [v["event"] for v in api.get(f"/requirements/{rid}/versions").json()]
    assert events[:3] == ["REOPENED", "FINALISED", "CREATED"]


def test_lazy_window_close_when_demand_arrives(api, site):
    a = raise_req(api, site, "10")
    rid = a["shortage"]["requirement_id"]
    expire_window(rid)  # beat has not run yet
    b = raise_req(api, site, "4")
    assert b["shortage"]["requirement_id"] is None
    assert api.get(f"/requirements/{rid}").json()["status"] == "FINALISED"


def test_requirement_quantity_tracks_stock_and_adjustment(api, site):
    m, w = site["material"]["id"], site["wh1"]["id"]
    a = raise_req(api, site, "30")
    rid = a["shortage"]["requirement_id"]
    # Stock found during the window → net shortage recalculated
    api.post(
        "/inventory/adjustments",
        {"material_id": m, "warehouse_id": w, "quantity_delta": "12", "reason": "found"},
        expect=201,
    )
    req = api.get(f"/requirements/{rid}").json()
    assert D(req["shortage_quantity"]) == 18
    # Authorised employee adjusts the procurement quantity (e.g. pack size)
    api.post(
        f"/requirements/{rid}/adjust",
        {"quantity": "25", "reason": "pack of 25"},
        headers=site["prod"],
        expect=403,
    )
    req = api.post(
        f"/requirements/{rid}/adjust",
        {"quantity": "25", "reason": "pack of 25"},
        headers=site["buyer"],
        expect=200,
    ).json()
    assert D(req["procurement_quantity"]) == 25 and D(req["shortage_quantity"]) == 18


def test_fully_covered_requirement_auto_cancels_on_finalise(api, site):
    m, w = site["material"]["id"], site["wh1"]["id"]
    a = raise_req(api, site, "10")
    rid = a["shortage"]["requirement_id"]
    api.open_stock(m, w, "10")
    req = api.post(f"/requirements/{rid}/finalise", {}, headers=site["buyer"], expect=200).json()
    assert req["status"] == "CANCELLED"
    # A later shortage starts a fresh requirement (the cancelled one is not reused)
    b = raise_req(api, site, "3")
    assert b["shortage"]["requirement_id"] not in (None, rid)


def test_only_one_unconfirmed_requirement_per_material(api, site):
    raise_req(api, site, "5")
    with engine.connect() as c:
        row = c.execute(text("SELECT material_id FROM procurement_requirements")).first()
        with pytest.raises(DBAPIError):
            c.execute(
                text(
                    "INSERT INTO procurement_requirements (material_id, status, window_opened_at, "
                    "window_closes_at, version) VALUES (:m, 'COLLECTING', now(), now(), 1)"
                ),
                {"m": row[0]},
            )


def test_requirement_versions_are_append_only(api, site):
    raise_req(api, site, "5")
    with engine.connect() as c, pytest.raises(DBAPIError):
        c.execute(text("UPDATE procurement_requirement_versions SET reason = 'tampered'"))


def test_cancel_requirement(api, site):
    a = raise_req(api, site, "5")
    rid = a["shortage"]["requirement_id"]
    req = api.post(
        f"/requirements/{rid}/cancel",
        {"reason": "handled via transfer"},
        headers=site["buyer"],
        expect=200,
    ).json()
    assert req["status"] == "CANCELLED"
    assert api.get("/shortages", params={"unlinked": True}).json()["total"] == 1


def test_window_close_time_is_in_future(api, site):
    a = raise_req(api, site, "5", required_by=TOMORROW)
    req = api.get(f"/requirements/{a['shortage']['requirement_id']}").json()
    assert datetime.fromisoformat(req["window_closes_at"]) > datetime.now(UTC)
