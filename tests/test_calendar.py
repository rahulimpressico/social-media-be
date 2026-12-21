import io
import json
from datetime import date

from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from app.main import app
from tests.conftest import invite_member, setup_ws, signup

def W(wid): return f"/api/v1/workspaces/{wid}"
BODY = {"planned_date": "2026-12-22", "post_type": "reel", "platforms": ["instagram", "linkedin"], "platform_times": {"instagram": "10:00"}, "hook": "Stop scrolling", "status": "draft"}


def mkcal(client, h, wid, **kw):
    r = client.post(f"{W(wid)}/calendars", headers=h, json={"name": "Q1 Launch", **kw})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def xlsx(rows, header=("Date", "Type", "Channel", "Time", "Opening Line", "Notes", "Progress")):
    wb = Workbook(); ws = wb.active; ws.title = "Plan"
    ws.append(["My content plan"]); ws.append([])  # title rows above the header, as real sheets have
    ws.append(list(header))
    for r in rows: ws.append(r)
    b = io.BytesIO(); wb.save(b); b.seek(0)
    return b


def test_create_calendar_and_posts_without_any_file(client):
    h, wid = setup_ws(client)
    brand = client.post(f"{W(wid)}/brands", headers=h, json={"name": "Acme"}).json()["id"]
    cid = mkcal(client, h, wid, brand_id=brand, description="d", start_date="2026-12-01", end_date="2026-12-31")
    assert client.post(f"{W(wid)}/calendars", headers=h, json={"name": "x", "start_date": "2026-12-05", "end_date": "2026-12-01"}).status_code == 422
    e = client.post(f"{W(wid)}/calendars/{cid}/entries", headers=h, json=BODY).json()
    assert e["post_code"] == "P-001" and e["day"] == "Tuesday" and e["platforms"] == ["instagram", "linkedin"]
    e2 = client.post(f"{W(wid)}/calendars/{cid}/entries", headers=h, json={**BODY, "hook": "Second"}).json()
    assert e2["post_code"] == "P-002"
    cal = client.get(f"{W(wid)}/calendars/{cid}", headers=h).json()
    assert cal["brand_name"] == "Acme" and cal["entry_count"] == 2
    # multiple calendars per brand
    mkcal(client, h, wid, brand_id=brand, name="Q2")
    assert len(client.get(f"{W(wid)}/calendars?brand_id={brand}", headers=h).json()) == 2
    # validation
    assert client.post(f"{W(wid)}/calendars/{cid}/entries", headers=h, json={**BODY, "hook": "", "description": ""}).status_code == 422
    assert client.post(f"{W(wid)}/calendars/{cid}/entries", headers=h, json={**BODY, "platform_times": {"facebook": "10:00"}}).status_code == 422
    assert client.post(f"{W(wid)}/calendars/{cid}/entries", headers=h, json={**BODY, "platform_times": {"instagram": "25:00"}}).status_code == 422
    assert client.post(f"{W(wid)}/calendars/{cid}/entries", headers=h, json={**BODY, "platforms": []}).status_code == 422


def test_edit_move_duplicate_filter_delete_and_history(client):
    h, wid = setup_ws(client)
    cid = mkcal(client, h, wid)
    e = client.post(f"{W(wid)}/calendars/{cid}/entries", headers=h, json={**BODY, "tasks": [{"title": "Shoot video"}]}).json()
    p = client.patch(f"{W(wid)}/entries/{e['id']}", headers=h, json={"planned_date": "2026-12-24", "platforms": ["instagram"], "status": "in_production"}).json()
    assert p["planned_date"] == "2026-12-24" and p["platform_times"] == {"instagram": "10:00"} and p["tasks"][0]["done"] is False
    p = client.patch(f"{W(wid)}/entries/{e['id']}", headers=h, json={"platforms": ["linkedin"]}).json()
    assert p["platform_times"] == {}  # times for removed platforms are dropped
    d = client.post(f"{W(wid)}/entries/{e['id']}/duplicate", headers=h).json()
    assert d["post_code"] == "P-002" and d["status"] == "draft" and d["hook"] == e["hook"]
    assert [x["post_code"] for x in client.get(f"{W(wid)}/calendars/{cid}/entries?status=draft", headers=h).json()] == ["P-002"]
    assert [x["post_code"] for x in client.get(f"{W(wid)}/calendars/{cid}/entries?platform=linkedin&from=2026-12-24&to=2026-12-24", headers=h).json()] == ["P-001", "P-002"]
    assert client.delete(f"{W(wid)}/entries/{d['id']}", headers=h).status_code == 204
    acts = [x["action"] for x in client.get(f"{W(wid)}/calendars/{cid}/history", headers=h).json()]
    assert {"calendar_created", "post_created", "post_moved", "post_duplicated", "post_deleted", "status_changed"} <= set(acts)
    wl = client.get(f"{W(wid)}/calendars/{cid}/workload", headers=h).json()
    assert wl[0]["total"] == 1 and wl[0]["open_tasks"] == 1 and wl[0]["week_start"] == "2026-12-21"


def test_permissions_isolation_and_approval(client):
    h, wid = setup_ws(client)
    cid = mkcal(client, h, wid, requires_approval=True)
    ed = invite_member(client, h, wid, "e@x.com", "editor")
    vw = invite_member(client, h, wid, "v@x.com", "viewer")
    mg = invite_member(client, h, wid, "m@x.com", "manager")
    assert client.post(f"{W(wid)}/calendars/{cid}/entries", headers=vw, json=BODY).status_code == 403
    assert client.get(f"{W(wid)}/calendars/{cid}/entries", headers=vw).status_code == 200
    assert client.post(f"{W(wid)}/calendars/{cid}/entries", headers=ed, json={**BODY, "status": "approved"}).json()["error"]["code"] == "approval_required"
    e = client.post(f"{W(wid)}/calendars/{cid}/entries", headers=ed, json={**BODY, "status": "in_review"}).json()
    assert client.patch(f"{W(wid)}/entries/{e['id']}", headers=ed, json={"status": "approved"}).status_code == 403
    assert client.patch(f"{W(wid)}/entries/{e['id']}", headers=mg, json={"status": "approved"}).json()["status"] == "approved"
    assert client.delete(f"{W(wid)}/calendars/{cid}", headers=ed).status_code == 403
    # another workspace sees nothing
    h2, wid2 = setup_ws(client, "o@x.com")
    assert client.get(f"{W(wid2)}/calendars/{cid}", headers=h2).status_code == 404
    assert client.patch(f"{W(wid2)}/entries/{e['id']}", headers=h2, json={"hook": "x"}).status_code == 404
    assert client.get(f"{W(wid)}/calendars/{cid}", headers=h2).status_code == 404
    assert client.get(f"{W(wid2)}/calendar-entries", headers=h2).json() == []
    assert client.delete(f"{W(wid)}/calendars/{cid}", headers=mg).status_code == 204


def test_quick_add_and_workspace_feed(client):
    h, wid = setup_ws(client)
    q = client.post(f"{W(wid)}/calendar-entries/quick", headers=h, json={"planned_date": "2026-12-22", "hook": "Idea", "platform": "youtube"}).json()
    assert q["calendar_name"] == "General" and q["status"] == "draft"
    client.post(f"{W(wid)}/calendar-entries/quick", headers=h, json={"planned_date": "2026-12-23", "hook": "Idea 2"})
    assert len(client.get(f"{W(wid)}/calendars", headers=h).json()) == 1
    assert len(client.get(f"{W(wid)}/calendar-entries?from=2026-12-22&to=2026-12-22", headers=h).json()) == 1


def test_export_and_import_wizard(client):
    h, wid = setup_ws(client)
    cid = mkcal(client, h, wid)
    client.post(f"{W(wid)}/calendars/{cid}/entries", headers=h, json={**BODY, "hook": '=HYPERLINK("x")'})
    ws = load_workbook(io.BytesIO(client.get(f"{W(wid)}/calendars/{cid}/export", headers=h).content))["Calendar"]
    rows = list(ws.iter_rows(values_only=True))
    assert rows[0][0] == "Post ID" and rows[1][0] == "P-001" and rows[1][2] == "Tuesday" and rows[1][6].startswith("'=")
    assert client.get(f"{W(wid)}/calendars/{cid}/template", headers=h).status_code == 200

    f = lambda b: {"file": ("plan.xlsx", b, "application/octet-stream")}  # noqa: E731
    r = client.post(f"{W(wid)}/calendars/{cid}/import/headers", headers=h, files=f(xlsx([]))).json()
    assert r["header_row"] == 3 and r["headers"][:3] == ["Date", "Type", "Channel"]
    mp = r["mapping"]  # auto-suggested from custom header names
    assert mp["date"] == 0 and mp["post_type"] == 1 and mp["platforms"] == 2 and mp["time"] == 3 and mp["hook"] == 4 and mp["status"] == 6
    data = [[date(2026, 12, 24), "Reels", "IG, LinkedIn", "10:30 AM", "Hook A", "n", "In Progress"],
            ["25/12/2026", "carousel", "Facebook", None, "Hook B", "", ""],
            ["not a date", "reel", "Instagram", None, "Bad row", "", ""],
            [date(2026, 12, 26), "reel", "Myspace", None, "Bad platform", "", ""],
            [date(2026, 12, 24), "reel", "Instagram, LinkedIn", None, "hook a", "dup of first", ""]]
    form = {"mapping": json.dumps(mp), "header_row": "3"}
    pre = client.post(f"{W(wid)}/calendars/{cid}/import", headers=h, files=f(xlsx(data)), data=form).json()
    assert pre["committed"] is False and pre["counts"] == {"ok": 2, "error": 2, "duplicate": 1}
    assert [x["row"] for x in pre["rows"] if x["status"] == "error"] == [6, 7]
    assert pre["rows"][0]["record"]["platform_times"] == {"instagram": "10:30", "linkedin": "10:30"} and pre["rows"][0]["record"]["status"] == "in_production"
    n_before = len(client.get(f"{W(wid)}/calendars/{cid}/entries", headers=h).json())
    assert n_before == 1  # preview saved nothing
    done = client.post(f"{W(wid)}/calendars/{cid}/import", headers=h, files=f(xlsx(data)), data={**form, "commit": "true"}).json()
    assert done["committed"] and done["counts"]["ok"] == 2
    assert len(client.get(f"{W(wid)}/calendars/{cid}/entries", headers=h).json()) == 3
    again = client.post(f"{W(wid)}/calendars/{cid}/import", headers=h, files=f(xlsx(data)), data={**form, "commit": "true"}).json()
    assert again["counts"]["ok"] == 0 and again["counts"]["duplicate"] == 3  # re-importing adds nothing
    assert client.post(f"{W(wid)}/calendars/{cid}/import", headers=h, files=f(xlsx(data)), data={"mapping": json.dumps({"hook": 4})}).status_code == 422
    assert client.post(f"{W(wid)}/calendars/{cid}/import/headers", headers=h, files={"file": ("a.csv", b"a", "text/csv")}).status_code == 422
    vw = invite_member(client, h, wid, "v@x.com", "viewer")
    assert client.post(f"{W(wid)}/calendars/{cid}/import", headers=vw, files=f(xlsx(data)), data=form).status_code == 403
    assert client.get(f"{W(wid)}/calendars/{cid}/export", headers=vw).status_code == 200
