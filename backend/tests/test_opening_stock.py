"""FR-01: unverified spreadsheet quantities must never become confirmed inventory."""


def _upload(api, url, name, content, dry_run):
    return api.client.post(
        f"/api/v1{url}",
        headers=api.admin,
        params={"dry_run": dry_run},
        files={"file": (name, content.encode(), "text/csv")},
    )


def test_imported_reference_qty_is_not_stock(api):
    site = api.setup_site()
    csv = "warehouse_code,material_code,quantity,location\nWH1,RM-001,100,R1-B2\n"
    dry = _upload(api, "/imports/opening-stock-reference", "legacy.csv", csv, True).json()
    assert dry == {
        "dry_run": True,
        "total_rows": 1,
        "created": 1,
        "skipped": [],
        "errors": [],
        "committed": False,
    }
    assert api.get("/opening-stock").json()["total"] == 0

    rep = _upload(api, "/imports/opening-stock-reference", "legacy.csv", csv, False).json()
    assert rep["committed"] and rep["created"] == 1

    entries = api.get("/opening-stock").json()["items"]
    assert entries[0]["status"] == "PENDING_VERIFICATION"
    assert entries[0]["reference_quantity"] == "100.0000"
    # Business rule: nothing in the ledger / balances yet
    assert api.usable(site["material"]["id"], site["wh1"]["id"]) == "0"
    assert api.get("/inventory/ledger").json()["total"] == 0


def test_verification_posts_counted_not_reference(api):
    site = api.setup_site()
    _upload(
        api,
        "/imports/opening-stock-reference",
        "legacy.csv",
        "warehouse_code,material_code,quantity\nWH1,RM-001,100\n",
        False,
    )
    entry = api.get("/opening-stock").json()["items"][0]
    op = api.user("WAREHOUSE_OPERATOR")
    posted = api.post(
        f"/opening-stock/{entry['id']}/verify",
        {"counted_quantity": "95.5", "location": "R1"},
        headers=op,
        expect=200,
    ).json()
    assert posted["status"] == "POSTED"
    assert posted["counted_quantity"] == "95.5000"
    assert posted["verified_by_id"] and posted["verified_at"]
    assert api.usable(site["material"]["id"], site["wh1"]["id"]) == "95.5"

    led = api.get("/inventory/ledger").json()["items"]
    assert led[0]["txn_type"] == "OPENING_BALANCE"
    assert led[0]["reference_type"] == "opening_stock_entry"

    audit = api.get("/audit-logs", params={"action": "opening_stock.verify"}).json()["items"][0]
    assert audit["after"]["variance_vs_reference"] == "-4.5000"

    # cannot verify twice, cannot cancel once posted
    again = api.post(f"/opening-stock/{entry['id']}/verify", {"counted_quantity": "1"}, headers=op)
    assert again.status_code == 409
    cancel = api.post(f"/opening-stock/{entry['id']}/cancel", {"reason": "oops"}, headers=op)
    assert cancel.status_code == 409


def test_one_active_opening_entry_per_bucket(api):
    site = api.setup_site()
    api.open_stock(site["material"]["id"], site["wh1"]["id"], "10")
    r = api.post(
        "/opening-stock/count",
        {
            "material_id": site["material"]["id"],
            "warehouse_id": site["wh1"]["id"],
            "counted_quantity": "5",
        },
    )
    assert r.status_code == 409
    # a different batch is a different bucket
    api.open_stock(site["material"]["id"], site["wh1"]["id"], "5", batch_no="B-2")
    assert api.usable(site["material"]["id"], site["wh1"]["id"]) == "15"


def test_zero_count_posts_without_ledger_line(api):
    site = api.setup_site()
    e = api.open_stock(site["material"]["id"], site["wh1"]["id"], "0")
    assert e["status"] == "POSTED" and e["transaction_id"] is None
    assert api.get("/inventory/ledger").json()["total"] == 0


def test_material_import_is_atomic_and_never_overwrites(api):
    api.setup_site()  # creates RM-001
    good = "code,name,category,uom,spec_grade\nRM-200,Brass rod,RM,kg,C36000\nRM-001,x,y,kg,\n"
    rep = _upload(api, "/imports/materials", "m.csv", good, False).json()
    assert rep["created"] == 1 and rep["skipped"][0]["code"] == "RM-001"
    m = api.get("/materials", params={"q": "RM-200"}).json()["items"][0]
    assert m["specifications"] == {"grade": "C36000"}
    assert api.get("/materials", params={"q": "RM-001"}).json()["items"][0]["name"] == "Steel sheet"

    bad = "code,name,category,uom\nRM-300,ok,RM,kg\nRM-301,,RM,kg\n"
    rep = _upload(api, "/imports/materials", "m.csv", bad, False).json()
    assert not rep["committed"] and rep["errors"][0]["row"] == 3
    assert api.get("/materials", params={"q": "RM-300"}).json()["total"] == 0
