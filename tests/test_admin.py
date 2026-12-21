from fastapi.testclient import TestClient

from app.db.session import get_db
from app.main import app
from app.models import User
from tests.conftest import PW, invite_member, setup_ws, signup

A = "/api/v1/admin"


def make_admin(client, email="root@x.com"):
    h = signup(client, email, "Rahul Katoch")
    db = next(app.dependency_overrides[get_db]())
    db.query(User).filter(User.email == email).update({"is_super_admin": True})
    db.commit()
    return h


def test_register_cannot_create_super_admin(client):
    assert client.post("/api/v1/auth/register", json={"email": "x@x.com", "password": PW, "full_name": "X", "is_super_admin": True}).status_code in (404, 405)  # no self-registration
    h = signup(client, "y@x.com", "Y")
    assert client.get("/api/v1/auth/me", headers=h).json()["is_super_admin"] is False
    assert client.patch("/api/v1/auth/me", headers=h, json={"is_super_admin": True}).json()["is_super_admin"] is False


def test_admin_routes_are_forbidden_for_everyone_else(client):
    assert client.get(f"{A}/users").status_code == 401
    h = signup(client)
    assert client.get(f"{A}/users", headers=h).status_code == 403
    uid = client.get("/api/v1/auth/me", headers=h).json()["id"]
    assert client.patch(f"{A}/users/{uid}", headers=h, json={"is_active": False}).status_code == 403
    assert client.delete(f"{A}/users/{uid}", headers=h).status_code == 403


def test_list_search_filter(client):
    root = make_admin(client)
    h, wid = setup_ws(client, "owner@x.com")
    invite_member(client, h, wid, "ed@x.com", "editor")
    r = client.get(f"{A}/users", headers=root).json()
    assert r["total"] == 3 and {"created_at", "is_active", "platform_role"} <= set(r["items"][0])
    assert [u["email"] for u in client.get(f"{A}/users?q=ED@", headers=root).json()["items"]] == ["ed@x.com"]
    assert [u["email"] for u in client.get(f"{A}/users?role=editor", headers=root).json()["items"]] == ["ed@x.com"]
    assert client.get(f"{A}/users?role=super_admin", headers=root).json()["items"][0]["platform_role"] == "SUPER_ADMIN"
    assert client.get(f"{A}/users?status=inactive", headers=root).json()["total"] == 0


def test_deactivate_blocks_session_and_activate_restores(client):
    root = make_admin(client)
    c2 = TestClient(app)
    h2 = signup(c2, "u@x.com", "U")
    uid = c2.get("/api/v1/auth/me", headers=h2).json()["id"]
    assert client.patch(f"{A}/users/{uid}", headers=root, json={"is_active": False}).json()["is_active"] is False
    assert c2.get("/api/v1/auth/me", headers=h2).status_code == 401
    assert c2.post("/api/v1/auth/login", json={"email": "u@x.com", "password": PW}).status_code == 401
    client.patch(f"{A}/users/{uid}", headers=root, json={"is_active": True})
    assert c2.post("/api/v1/auth/login", json={"email": "u@x.com", "password": PW}).status_code == 200


def test_roles_and_last_owner_rule(client):
    root = make_admin(client)
    h, wid = setup_ws(client, "owner@x.com")
    me = client.get("/api/v1/auth/me", headers=h).json()["id"]
    assert client.put(f"{A}/users/{me}/memberships/{wid}", headers=root, json={"role": "viewer"}).status_code == 409
    ed = invite_member(client, h, wid, "ed@x.com", "editor")
    eid = client.get("/api/v1/auth/me", headers=ed).json()["id"]
    r = client.put(f"{A}/users/{eid}/memberships/{wid}", headers=root, json={"role": "admin"}).json()
    assert r["memberships"][0]["role"] == "admin"


def test_delete_and_protections(client):
    root = make_admin(client)
    rid = client.get("/api/v1/auth/me", headers=root).json()["id"]
    assert client.delete(f"{A}/users/{rid}", headers=root).status_code == 409
    assert client.patch(f"{A}/users/{rid}", headers=root, json={"is_active": False}).status_code == 409
    h = signup(TestClient(app), "gone@x.com", "G")
    uid = client.get(f"{A}/users?q=gone", headers=root).json()["items"][0]["id"]
    assert client.delete(f"{A}/users/{uid}", headers=root).status_code == 204
    assert client.get(f"{A}/users/{uid}", headers=root).status_code == 404
    h2, _ = setup_ws(client, "owner@x.com")  # owns a workspace: deleting must be refused, not crash
    oid = client.get(f"{A}/users?q=owner", headers=root).json()["items"][0]["id"]
    assert client.delete(f"{A}/users/{oid}", headers=root).status_code == 409


def test_only_one_super_admin_in_db(client):
    make_admin(client)
    signup(client, "two@x.com", "Two")
    import pytest
    from sqlalchemy.exc import IntegrityError
    db = next(app.dependency_overrides[get_db]())
    with pytest.raises(IntegrityError):
        db.query(User).filter(User.email == "two@x.com").update({"is_super_admin": True})
        db.commit()


def test_admin_creates_user_who_can_log_in(client):
    root = make_admin(client)
    h, wid = setup_ws(client, "owner@x.com")
    r = client.post(f"{A}/users", headers=root, json={"email": "New@X.com", "full_name": "New Person", "password": "initial-pass-123", "workspace_id": wid, "role": "editor"})
    assert r.status_code == 201, r.text
    u = r.json()
    assert u["email"] == "new@x.com" and u["email_verified"] and not u["is_super_admin"] and u["memberships"][0]["role"] == "editor"
    assert client.post("/api/v1/auth/login", json={"email": "new@x.com", "password": "initial-pass-123"}).status_code == 200  # no email verification step needed
    assert client.post(f"{A}/users", headers=root, json={"email": "new@x.com", "full_name": "Dup", "password": "initial-pass-123"}).status_code == 409
    assert client.post(f"{A}/users", headers=root, json={"email": "o@x.com", "full_name": "O", "password": "initial-pass-123", "workspace_id": wid, "role": "owner"}).status_code == 400
    assert client.post(f"{A}/users", headers=h, json={"email": "z@x.com", "full_name": "Z", "password": "initial-pass-123"}).status_code == 403


def test_admin_edits_name_email_password_and_unlocks(client):
    root = make_admin(client)
    h = signup(client, "u@x.com", "Old Name")
    uid = client.get("/api/v1/auth/me", headers=h).json()["id"]
    other = signup(client, "taken@x.com", "T")
    assert client.patch(f"{A}/users/{uid}", headers=root, json={"email": "taken@x.com"}).status_code == 409
    r = client.patch(f"{A}/users/{uid}", headers=root, json={"full_name": "New Name", "email": "renamed@x.com", "password": "brand-new-password"})
    assert r.status_code == 200 and r.json()["full_name"] == "New Name" and r.json()["email"] == "renamed@x.com"
    assert client.get("/api/v1/auth/me", headers=h).status_code == 401  # old session revoked
    assert client.post("/api/v1/auth/login", json={"email": "u@x.com", "password": PW}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"email": "renamed@x.com", "password": "brand-new-password"}).status_code == 200
    assert client.patch(f"{A}/users/{uid}", headers=root, json={"password": "short"}).status_code == 422
    for _ in range(3):  # MAX_FAILED_LOGINS=3 in tests
        client.post("/api/v1/auth/login", json={"email": "renamed@x.com", "password": "wrong-wrong-wrong"})
    assert client.post("/api/v1/auth/login", json={"email": "renamed@x.com", "password": "brand-new-password"}).status_code == 429
    client.patch(f"{A}/users/{uid}", headers=root, json={"unlock": True})
    assert client.post("/api/v1/auth/login", json={"email": "renamed@x.com", "password": "brand-new-password"}).status_code == 200
    assert other  # untouched


def test_admin_adds_and_removes_workspace_membership(client):
    root = make_admin(client)
    h, wid = setup_ws(client, "owner@x.com")
    signup(client, "m@x.com", "M")
    uid = next(u["id"] for u in client.get(f"{A}/users", headers=root, params={"q": "m@x.com"}).json()["items"])
    assert client.get(f"{A}/workspaces", headers=root).json()[0]["id"] == wid
    r = client.put(f"{A}/users/{uid}/memberships/{wid}", headers=root, json={"role": "manager"})
    assert r.status_code == 200 and r.json()["memberships"][0]["role"] == "manager"
    owner_id = client.get("/api/v1/auth/me", headers=h).json()["id"]
    assert client.delete(f"{A}/users/{owner_id}/memberships/{wid}", headers=root).status_code == 409  # last owner
    assert client.delete(f"{A}/users/{uid}/memberships/{wid}", headers=root).json()["memberships"] == []
    assert client.put(f"{A}/users/{uid}/memberships/{wid}", headers=root, json={"role": "owner"}).status_code == 400
