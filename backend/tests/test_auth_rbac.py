def test_login_and_me(api):
    h = api.user("WAREHOUSE_OPERATOR", email="op@test.local")
    me = api.get("/auth/me", headers=h).json()
    assert me["email"] == "op@test.local"
    assert [r["code"] for r in me["roles"]] == ["WAREHOUSE_OPERATOR"]
    assert "inventory.opening.count" in me["permissions"]
    assert "inventory.adjust" not in me["permissions"]


def test_bad_password_rejected(api, client):
    api.user("PRODUCTION_EMPLOYEE", email="p@test.local")
    r = client.post("/api/v1/auth/login", data={"username": "p@test.local", "password": "nope"})
    assert r.status_code == 401


def test_unauthenticated_rejected(client):
    assert client.get("/api/v1/materials").status_code == 401


def test_permissions_enforced_at_api(api):
    prod = api.user("PRODUCTION_EMPLOYEE")
    r = api.post(
        "/materials", {"code": "X1", "name": "x", "category": "c", "uom": "kg"}, headers=prod
    )
    assert r.status_code == 403
    assert r.json()["detail"]["missing"] == ["materials.write"]
    # but can read
    api.get("/materials", headers=prod)


def test_warehouse_operator_cannot_adjust(api):
    site = api.setup_site()
    op = api.user("WAREHOUSE_OPERATOR")
    r = api.post(
        "/inventory/adjustments",
        {
            "material_id": site["material"]["id"],
            "warehouse_id": site["wh1"]["id"],
            "quantity_delta": "5",
            "reason": "found",
        },
        headers=op,
    )
    assert r.status_code == 403


def test_deactivation_revokes_existing_token(api):
    h = api.user("PROCUREMENT_EMPLOYEE", email="buyer@test.local")
    uid = api.get("/auth/me", headers=h).json()["id"]
    api.patch(f"/users/{uid}", {"is_active": False, "reason": "left company"}, expect=200)
    assert api.client.get("/api/v1/auth/me", headers=h).status_code == 401


def test_cannot_remove_last_admin(api):
    admin_id = api.get("/auth/me").json()["id"]
    r = api.patch(f"/users/{admin_id}", {"role_codes": ["PROCUREMENT_MANAGER"]})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "self_lockout"


def test_role_permission_change_is_audited(api):
    api.client.put(
        "/api/v1/roles/QUALITY_INSPECTOR/permissions",
        headers=api.admin,
        json={"permission_codes": ["materials.read"], "reason": "pilot"},
    )
    logs = api.get("/audit-logs", params={"entity_type": "role"}).json()["items"]
    assert logs[0]["action"] == "role.set_permissions"
    assert logs[0]["after"] == {"permissions": ["materials.read"]}
    assert logs[0]["reason"] == "pilot"
