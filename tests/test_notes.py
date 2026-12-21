import io
import os

from tests.conftest import invite_member, setup_ws

N = lambda wid: f"/api/v1/workspaces/{wid}/notes"  # noqa: E731
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 50


def mk(client, h, wid):
    b = client.post(f"/api/v1/workspaces/{wid}/brands", headers=h, json={"name": "Acme"}).json()
    c = client.post(f"/api/v1/workspaces/{wid}/brands/{b['id']}/competitors", headers=h, json={"name": "Rival", "profiles": ["@rival"]}).json()
    a = client.post(f"/api/v1/workspaces/{wid}/media", headers=h, files={"file": ("a.png", io.BytesIO(PNG))}).json()
    return b, c, a


def test_notes_and_references_on_every_entity_type(client):
    h, wid = setup_ws(client)
    b, c, a = mk(client, h, wid)
    for t, e in (("brand", b), ("competitor", c), ("media", a)):
        n = client.post(N(wid), headers=h, json={"entity_type": t, "entity_id": e["id"], "kind": "note", "body": f"my {t} note"})
        assert n.status_code == 201, n.text
        r = client.post(N(wid), headers=h, json={"entity_type": t, "entity_id": e["id"], "kind": "reference", "url": "example.com/article"})
        assert r.status_code == 201 and r.json()["url"] == "https://example.com/article" and r.json()["title"] == "example.com"
        got = client.get(N(wid), headers=h, params={"entity_type": t, "entity_id": e["id"]}).json()
        assert {x["kind"] for x in got} == {"note", "reference"} and got[0]["author_name"] == "Ann"
        assert [x["kind"] for x in client.get(N(wid), headers=h, params={"entity_type": t, "entity_id": e["id"], "kind": "note"}).json()] == ["note"]
    # notes are scoped to their own item
    assert len(client.get(N(wid), headers=h, params={"entity_type": "brand", "entity_id": b["id"]}).json()) == 2


def test_validation_and_unsafe_links(client):
    h, wid = setup_ws(client)
    b, _, _ = mk(client, h, wid)
    base = {"entity_type": "brand", "entity_id": b["id"]}
    assert client.post(N(wid), headers=h, json=base | {"kind": "note", "body": "  "}).status_code == 422
    for bad in ("javascript:alert(1)", "data:text/html,x", "ftp://x.com/f", "not a url", "localhost"):
        assert client.post(N(wid), headers=h, json=base | {"kind": "reference", "url": bad}).status_code == 422, bad
    assert client.post(N(wid), headers=h, json=base | {"kind": "note", "body": "x", "entity_type": "nope"}).status_code == 422


def test_edit_delete_rules_and_cascade(client):
    h, wid = setup_ws(client)
    b, c, _ = mk(client, h, wid)
    editor = invite_member(client, h, wid, "e@x.com", "editor")
    editor2 = invite_member(client, h, wid, "e2@x.com", "editor")
    viewer = invite_member(client, h, wid, "v@x.com", "viewer")
    note = client.post(N(wid), headers=editor, json={"entity_type": "competitor", "entity_id": c["id"], "kind": "note", "body": "mine"}).json()
    assert client.post(N(wid), headers=viewer, json={"entity_type": "competitor", "entity_id": c["id"], "kind": "note", "body": "x"}).status_code == 403
    assert client.get(N(wid), headers=viewer, params={"entity_type": "competitor", "entity_id": c["id"]}).status_code == 200  # read-only access
    assert client.patch(f"{N(wid)}/{note['id']}", headers=editor2, json={"body": "hijack"}).status_code == 403  # not the author
    assert client.patch(f"{N(wid)}/{note['id']}", headers=editor, json={"body": "updated"}).json()["body"] == "updated"
    assert client.patch(f"{N(wid)}/{note['id']}", headers=h, json={"body": "owner edit"}).status_code == 200  # managers+ may edit anyone's
    assert client.patch(f"{N(wid)}/{note['id']}", headers=editor, json={"body": ""}).status_code == 422
    # deleting the item removes its notes (DB cascade)
    assert client.delete(f"/api/v1/workspaces/{wid}/competitors/{c['id']}", headers=h).status_code == 204
    if os.environ.get("TEST_DATABASE_URL", "sqlite").startswith("sqlite"):
        return  # SQLite doesn't enforce FK cascades by default; this check runs against Postgres
    from app.db.session import get_db
    from app.main import app
    from app.models import Note
    db = next(app.dependency_overrides[get_db]())
    assert db.query(Note).count() == 0
    db.close()


def test_notes_isolated_between_workspaces(client):
    h, wid = setup_ws(client)
    b, _, _ = mk(client, h, wid)
    n = client.post(N(wid), headers=h, json={"entity_type": "brand", "entity_id": b["id"], "kind": "note", "body": "secret"}).json()
    h2, wid2 = setup_ws(client, "o@x.com")
    assert client.get(N(wid), headers=h2, params={"entity_type": "brand", "entity_id": b["id"]}).status_code == 404
    assert client.get(N(wid2), headers=h2, params={"entity_type": "brand", "entity_id": b["id"]}).status_code == 404  # brand id from another workspace
    assert client.post(N(wid2), headers=h2, json={"entity_type": "brand", "entity_id": b["id"], "kind": "note", "body": "x"}).status_code == 404
    assert client.delete(f"{N(wid2)}/{n['id']}", headers=h2).status_code == 404
