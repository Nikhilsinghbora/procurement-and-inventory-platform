"""Temporary (admin-set) passwords and self-service password reset by email."""

from urllib.parse import parse_qs, urlparse

from app.core.security import create_access_token, create_reset_token
from app.services import messaging
from tests.conftest import PASSWORD

NEW_PW = "Brand-New-Pass-42"


def _admin_creates(api, email="temp@example.com", pw="Temp-Pass-123"):
    r = api.post(
        "/users",
        {
            "email": email,
            "full_name": "Temp User",
            "password": pw,
            "role_codes": ["PROCUREMENT_EMPLOYEE"],
        },
        expect=201,
    )
    assert r.json()["must_change_password"] is True
    return r.json()["id"]


def test_admin_created_user_must_change_password_first(api):
    _admin_creates(api)
    h = api.login("temp@example.com", "Temp-Pass-123")
    me = api.get("/auth/me", headers=h).json()
    assert me["must_change_password"] is True
    # everything else is closed until the password is changed
    r = api.client.get("/api/v1/materials", headers=h)
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "password_change_required"
    # reusing the temporary password is refused
    r = api.post(
        "/auth/change-password",
        {"current_password": "Temp-Pass-123", "new_password": "Temp-Pass-123"},
        headers=h,
    )
    assert r.status_code == 400 and r.json()["error"]["code"] == "same_password"
    api.post(
        "/auth/change-password",
        {"current_password": "Temp-Pass-123", "new_password": NEW_PW},
        headers=h,
        expect=204,
    )
    h2 = api.login("temp@example.com", NEW_PW)
    assert api.get("/auth/me", headers=h2).json()["must_change_password"] is False
    api.get("/materials", headers=h2)


def test_admin_reset_makes_password_temporary_again(api):
    h = api.user("PROCUREMENT_EMPLOYEE", email="b@test.local")
    uid = api.get("/auth/me", headers=h).json()["id"]
    assert api.get("/auth/me", headers=h).json()["must_change_password"] is False
    api.post(f"/users/{uid}/reset-password", {"new_password": "Reset-By-Admin-1"}, expect=204)
    h2 = api.login("b@test.local", "Reset-By-Admin-1")
    assert api.get("/auth/me", headers=h2).json()["must_change_password"] is True


def _reset_link_for(email):
    mail = [m for m in messaging.OUTBOX if m["to"] == email][-1]
    url = next(w for w in mail["body"].split() if "/reset-password?token=" in w)
    return parse_qs(urlparse(url).query)["token"][0]


def test_forgot_password_flow(api, client):
    h = api.user("FINANCE_EMPLOYEE", email="f@test.local")
    messaging.OUTBOX.clear()
    r = client.post("/api/v1/auth/forgot-password", json={"email": "F@test.local"})
    assert r.status_code == 202
    token = _reset_link_for("f@test.local")
    r = client.post("/api/v1/auth/reset-password", json={"token": token, "new_password": NEW_PW})
    assert r.status_code == 204
    # old sessions are signed out, the new password works, the old one doesn't
    assert client.get("/api/v1/auth/me", headers=h).status_code == 401
    api.login("f@test.local", NEW_PW)
    bad = client.post("/api/v1/auth/login", data={"username": "f@test.local", "password": PASSWORD})
    assert bad.status_code == 401
    # the link is single-use
    r = client.post(
        "/api/v1/auth/reset-password", json={"token": token, "new_password": "Another-Pass-99"}
    )
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_reset_link"


def test_forgot_password_reveals_nothing_and_throttles(api, client):
    api.user("FINANCE_EMPLOYEE", email="g@test.local")
    messaging.OUTBOX.clear()
    r = client.post("/api/v1/auth/forgot-password", json={"email": "nobody@test.local"})
    assert r.status_code == 202
    assert messaging.OUTBOX == []
    for _ in range(3):
        client.post("/api/v1/auth/forgot-password", json={"email": "g@test.local"})
    assert len([m for m in messaging.OUTBOX if m["to"] == "g@test.local"]) == 1


def test_reset_and_access_tokens_are_not_interchangeable(api, client):
    h = api.user("FINANCE_EMPLOYEE", email="h@test.local")
    me = api.get("/auth/me", headers=h).json()
    from app.models import User

    user = api.db.get(User, me["id"])
    api.db.refresh(user)
    reset = create_reset_token(user.id, user.password_hash)
    r = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {reset}"})
    assert r.status_code == 401
    access = create_access_token(user.id, user.token_version)
    r = client.post("/api/v1/auth/reset-password", json={"token": access, "new_password": NEW_PW})
    assert r.status_code == 400
