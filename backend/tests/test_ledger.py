import threading
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.db import engine


@pytest.fixture
def stocked(api):
    site = api.setup_site()
    api.open_stock(site["material"]["id"], site["wh1"]["id"], "100")
    return site


def _ids(s):
    return s["material"]["id"], s["wh1"]["id"], s["wh2"]["id"]


def test_transfer_moves_usable_stock(api, stocked):
    m, w1, w2 = _ids(stocked)
    t = api.post(
        "/inventory/transfers",
        {"material_id": m, "from_warehouse_id": w1, "to_warehouse_id": w2, "quantity": "30"},
        expect=201,
    ).json()
    assert t["txn_type"] == "TRANSFER" and len(t["lines"]) == 2
    assert api.usable(m, w1) == "70" and api.usable(m, w2) == "30"


def test_insufficient_stock_rejected_atomically(api, stocked):
    m, w1, w2 = _ids(stocked)
    r = api.post(
        "/inventory/transfers",
        {"material_id": m, "from_warehouse_id": w1, "to_warehouse_id": w2, "quantity": "100.0001"},
    )
    assert r.status_code == 409
    err = r.json()["error"]
    assert err["code"] == "insufficient_stock" and err["details"]["on_hand"] == "100.0000"
    assert api.usable(m, w1) == "100" and api.usable(m, w2) == "0"
    assert api.get("/inventory/ledger").json()["total"] == 1  # only the opening line


def test_damage_moves_to_damaged_bucket_not_available(api, stocked):
    m, w1, _ = _ids(stocked)
    api.post(
        "/inventory/damages",
        {"material_id": m, "warehouse_id": w1, "quantity": "4", "reason": "forklift"},
        expect=201,
    )
    assert api.usable(m, w1) == "96"
    summ = api.get("/inventory/summary").json()[0]
    assert Decimal(summ["usable"]) == 96 and Decimal(summ["damaged"]) == 4


def test_adjustment_requires_reason_and_cannot_go_negative(api, stocked):
    m, w1, _ = _ids(stocked)
    body = {"material_id": m, "warehouse_id": w1, "quantity_delta": "-5", "reason": ""}
    assert api.post("/inventory/adjustments", body).status_code == 422
    body["reason"] = "cycle count variance"
    api.post("/inventory/adjustments", body, expect=201)
    assert api.usable(m, w1) == "95"
    body["quantity_delta"] = "-96"
    assert api.post("/inventory/adjustments", body).status_code == 409


def test_reversal_restores_and_is_single_use(api, stocked):
    m, w1, w2 = _ids(stocked)
    t = api.post(
        "/inventory/transfers",
        {"material_id": m, "from_warehouse_id": w1, "to_warehouse_id": w2, "quantity": "25"},
        expect=201,
    ).json()
    rev = api.post(
        f"/inventory/transactions/{t['id']}/reverse", {"reason": "wrong store"}, expect=201
    ).json()
    assert rev["reversal_of_id"] == t["id"] and rev["reference_id"] == t["txn_number"]
    assert api.usable(m, w1) == "100" and api.usable(m, w2) == "0"
    again = api.post(f"/inventory/transactions/{t['id']}/reverse", {"reason": "again"})
    assert again.status_code == 409
    no_rev_rev = api.post(f"/inventory/transactions/{rev['id']}/reverse", {"reason": "x"})
    assert no_rev_rev.status_code == 400


def test_opening_balance_not_reversible(api, stocked):
    txn_id = api.get("/inventory/ledger").json()["items"][0]["txn_id"]
    r = api.post(f"/inventory/transactions/{txn_id}/reverse", {"reason": "x"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "not_reversible"


def test_reversal_blocked_if_stock_already_consumed(api, stocked):
    m, w1, w2 = _ids(stocked)
    t = api.post(
        "/inventory/transfers",
        {"material_id": m, "from_warehouse_id": w1, "to_warehouse_id": w2, "quantity": "25"},
        expect=201,
    ).json()
    api.post(
        "/inventory/transfers",
        {"material_id": m, "from_warehouse_id": w2, "to_warehouse_id": w1, "quantity": "20"},
        expect=201,
    )
    r = api.post(f"/inventory/transactions/{t['id']}/reverse", {"reason": "late"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "insufficient_stock"


def test_idempotency_key_prevents_double_posting(api, stocked):
    m, w1, w2 = _ids(stocked)
    key = uuid.uuid4().hex
    body = {"material_id": m, "from_warehouse_id": w1, "to_warehouse_id": w2, "quantity": "10"}
    h = {**api.admin, "Idempotency-Key": key}
    a = api.post("/inventory/transfers", body, headers=h, expect=201).json()
    b = api.post("/inventory/transfers", body, headers=h, expect=201).json()
    assert a["id"] == b["id"]
    assert api.usable(m, w1) == "90"
    # same key, different user -> conflict
    other = {**api.user("SYSTEM_ADMIN"), "Idempotency-Key": key}
    assert api.post("/inventory/transfers", body, headers=other).status_code == 409


def test_precision_is_enforced(api, stocked):
    m, w1, w2 = _ids(stocked)
    r = api.post(
        "/inventory/transfers",
        {"material_id": m, "from_warehouse_id": w1, "to_warehouse_id": w2, "quantity": "1.00001"},
    )
    assert r.status_code == 422


def test_ledger_is_append_only_in_database(api, stocked):
    for stmt in (
        "UPDATE inventory_transaction_lines SET quantity = 1",
        "DELETE FROM inventory_transactions",
        "UPDATE audit_logs SET reason = 'tampered'",
        "TRUNCATE inventory_transaction_lines CASCADE",
    ):
        with pytest.raises(DBAPIError, match="append-only"):
            with engine.begin() as conn:
                conn.execute(text(stmt))


def test_balances_reconcile_with_ledger(api, stocked):
    m, w1, w2 = _ids(stocked)
    api.post(
        "/inventory/transfers",
        {"material_id": m, "from_warehouse_id": w1, "to_warehouse_id": w2, "quantity": "12.5"},
        expect=201,
    )
    api.post(
        "/inventory/damages",
        {"material_id": m, "warehouse_id": w2, "quantity": "2.25", "reason": "rust"},
        expect=201,
    )
    rec = api.get("/inventory/reconcile").json()
    assert rec == {"consistent": True, "mismatches": []}


def test_concurrent_withdrawals_never_oversell(api, stocked):
    """20 parallel transfers of 10 from a bucket holding 100: exactly 10 may succeed."""
    m, w1, w2 = _ids(stocked)
    body = {"material_id": m, "from_warehouse_id": w1, "to_warehouse_id": w2, "quantity": "10"}
    results: list[int] = []
    lock = threading.Lock()
    headers = api.admin

    def worker():
        r = api.client.post("/api/v1/inventory/transfers", json=body, headers=headers)
        with lock:
            results.append(r.status_code)

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(201) == 10 and results.count(409) == 10
    assert api.usable(m, w1) == "0" and api.usable(m, w2) == "100"
    assert api.get("/inventory/reconcile").json()["consistent"]
