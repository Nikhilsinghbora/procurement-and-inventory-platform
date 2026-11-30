def _mat(api, **kw):
    body = {"code": "rm-100", "name": "Copper wire", "category": "RM", "uom": "kg"} | kw
    return api.post("/materials", body, expect=201).json()


def test_create_normalises_and_rejects_duplicates(api):
    m = _mat(api)
    assert m["code"] == "RM-100" and m["uom"] == "KG" and m["version"] == 1
    r = api.post("/materials", {"code": " rm-100 ", "name": "dup", "category": "RM", "uom": "kg"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "material_code_exists"


def test_controlled_update_requires_reason_and_current_version(api):
    m = _mat(api)
    r = api.patch(f"/materials/{m['id']}", {"version": 1, "reason": "", "name": "n"})
    assert r.status_code == 422
    ok = api.patch(
        f"/materials/{m['id']}",
        {
            "version": 1,
            "reason": "spec clarified",
            "name": "Copper wire 2mm",
            "specifications": {"dia_mm": "2"},
        },
        expect=200,
    ).json()
    assert ok["version"] == 2
    stale = api.patch(f"/materials/{m['id']}", {"version": 1, "reason": "x", "name": "y"})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_version"

    hist = api.get(f"/materials/{m['id']}/history").json()
    upd = next(h for h in hist if h["action"] == "material.update")
    assert upd["before"]["name"] == "Copper wire"
    assert upd["after"]["name"] == "Copper wire 2mm"
    assert upd["reason"] == "spec clarified"
    assert upd["actor_name"]


def test_barcodes_generate_map_lookup(api):
    m = _mat(api, generate_barcode=True)
    gen = m["barcodes"][0]
    assert gen["source"] == "GENERATED" and gen["is_primary"] and gen["barcode"].startswith("APX")
    mapped = api.post(
        f"/materials/{m['id']}/barcodes",
        {"barcode": "8901234567890", "symbology": "EAN13"},
        expect=201,
    ).json()
    assert mapped["source"] == "MAPPED" and not mapped["is_primary"]
    found = api.get("/barcodes/lookup", params={"code": "8901234567890"}).json()
    assert found["id"] == m["id"]
    # barcode cannot be assigned twice
    other = _mat(api, code="rm-101")
    r = api.post(f"/materials/{other['id']}/barcodes", {"barcode": "8901234567890"})
    assert r.status_code == 409
    # retire it -> lookup fails
    api.post(f"/barcodes/{mapped['id']}/deactivate", {"reason": "label damaged"}, expect=204)
    api.get("/barcodes/lookup", params={"code": "8901234567890"}, expect=404)


def test_new_primary_barcode_demotes_old(api):
    m = _mat(api, generate_barcode=True)
    api.post(f"/materials/{m['id']}/barcodes", {"barcode": "NEW-1", "is_primary": True}, expect=201)
    bcs = api.get(f"/materials/{m['id']}").json()["barcodes"]
    assert [b["barcode"] for b in bcs if b["is_primary"]] == ["NEW-1"]
