from fastapi.testclient import TestClient

from app.main import app
from tests.conftest import invite_member, signup

W = "/api/v1/workspaces"


def second_user(email, name):
    c = TestClient(app)  # separate cookie jar, shares the overridden DB
    return c, signup(c, email, name)


def test_create_and_list(client):
    h = signup(client)
    ws = client.post(W, headers=h, json={"name": "Acme Co"}).json()
    assert ws["role"] == "owner" and ws["slug"].startswith("acme-co-")
    assert [w["id"] for w in client.get(W, headers=h).json()] == [ws["id"]]


def test_workspace_isolation(client):
    h1 = signup(client)
    ws = client.post(W, headers=h1, json={"name": "Acme"}).json()
    _, h2 = second_user("b@x.com", "Bob")
    assert client.get(W, headers=h2).json() == []
    for path in ("members", "dashboard?from=2020-01-01&to=2030-01-01"):
        assert client.get(f"{W}/{ws['id']}/{path}", headers=h2).status_code == 404  # existence not leaked
    assert client.patch(f"{W}/{ws['id']}", headers=h2, json={"name": "x"}).status_code == 404


def test_viewer_can_read_but_not_manage(client):
    h1 = signup(client)
    ws = client.post(W, headers=h1, json={"name": "Acme"}).json()
    h2 = invite_member(client, h1, ws["id"], "b@x.com", "viewer")
    assert len(client.get(f"{W}/{ws['id']}/members", headers=h2).json()) == 2
    assert client.patch(f"{W}/{ws['id']}", headers=h2, json={"name": "Hax"}).status_code == 403
    members = {m["email"]: m for m in client.get(f"{W}/{ws['id']}/members", headers=h1).json()}
    assert client.patch(f"{W}/{ws['id']}/members/{members['a@x.com']['id']}", headers=h2, json={"role": "viewer"}).status_code == 403
    assert client.delete(f"{W}/{ws['id']}/members/{members['a@x.com']['id']}", headers=h2).status_code == 403


def test_invite_endpoints_are_gone(client):
    h = signup(client)
    ws = client.post(W, headers=h, json={"name": "Acme"}).json()
    assert client.post(f"{W}/{ws['id']}/invites", headers=h, json={"email": "z@x.com"}).status_code in (404, 405)
    assert client.get(f"{W}/{ws['id']}/invites", headers=h).status_code in (404, 405)
    assert client.post(f"{W}/invites/accept", headers=h, json={"token": "x"}).status_code in (404, 405, 422)


def test_owner_is_protected_and_admin_cannot_grant_admin(client):
    h1 = signup(client)
    ws = client.post(W, headers=h1, json={"name": "Acme"}).json()
    h2 = invite_member(client, h1, ws["id"], "b@x.com", "admin")
    members = {m["email"]: m for m in client.get(f"{W}/{ws['id']}/members", headers=h1).json()}
    owner, bob = members["a@x.com"], members["b@x.com"]
    # admin can't touch owner, can't mint another admin
    assert client.patch(f"{W}/{ws['id']}/members/{owner['id']}", headers=h2, json={"role": "viewer"}).status_code == 400
    third = invite_member(client, h1, ws["id"], "c@x.com", "editor")
    third_id = {m["email"]: m for m in client.get(f"{W}/{ws['id']}/members", headers=h1).json()}["c@x.com"]["id"]
    assert client.patch(f"{W}/{ws['id']}/members/{third_id}", headers=h2, json={"role": "admin"}).status_code == 403  # admins can't mint admins
    assert third
    assert client.delete(f"{W}/{ws['id']}/members/{owner['id']}", headers=h2).status_code == 400
    # owner can demote the admin; the admin can leave
    assert client.patch(f"{W}/{ws['id']}/members/{bob['id']}", headers=h1, json={"role": "editor"}).json()["role"] == "editor"
    assert client.delete(f"{W}/{ws['id']}/members/{bob['id']}", headers=h2).status_code == 204


def test_dashboard_reports_real_counts(client):
    h = signup(client)
    ws = client.post(W, headers=h, json={"name": "Acme"}).json()
    d = client.get(f"{W}/{ws['id']}/dashboard?from=2020-01-01T00:00:00Z&to=2100-01-01T00:00:00Z", headers=h).json()
    assert d["members"] == 1 and "pending_invites" not in d
    assert {a["action"] for a in d["recent_activity"]} == {"workspace.created"}
