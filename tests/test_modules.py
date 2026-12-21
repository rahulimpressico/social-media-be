import io
import zipfile
from datetime import date, timedelta

from tests.conftest import invite_member, setup_ws


def P(wid, p=""): return f"/api/v1/workspaces/{wid}/{p}"


def mk(client, h, wid, path, **body):
    r = client.post(P(wid, path), headers=h, json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_notes_crud_search_filters_privacy_pagination(client):
    h, wid = setup_ws(client)
    brand = mk(client, h, wid, "brands", name="Acme")
    n = mk(client, h, wid, "work-notes", title="Kickoff meeting", body="**Agenda** items", note_type="meeting", tags=["Client", "Q1"], pinned=True, brand_id=brand["id"])
    assert n["tags"] == ["client", "q1"] and n["brand_name"] == "Acme" and n["author_name"]
    mk(client, h, wid, "work-notes", title="Private thought", note_type="personal", favourite=True)
    for i in range(3): mk(client, h, wid, "work-notes", title=f"Research {i}", note_type="research")
    r = client.get(P(wid, "work-notes?page_size=2&sort=title&order=asc"), headers=h).json()
    assert r["total"] == 5 and len(r["items"]) == 2 and r["items"][0]["title"] == "Kickoff meeting"
    assert client.get(P(wid, "work-notes?q=agenda"), headers=h).json()["total"] == 1
    assert client.get(P(wid, "work-notes?tag=q1"), headers=h).json()["total"] == 1
    assert client.get(P(wid, "work-notes?pinned=true"), headers=h).json()["total"] == 1
    assert client.get(P(wid, "work-notes?favourite=true&note_type=personal"), headers=h).json()["total"] == 1
    assert client.get(P(wid, f"work-notes?brand_id={brand['id']}"), headers=h).json()["total"] == 1
    # a teammate sees shared notes but never someone else's personal note
    ed = invite_member(client, h, wid, "e@x.com", "editor")
    titles = {x["title"] for x in client.get(P(wid, "work-notes"), headers=ed).json()["items"]}
    assert "Private thought" not in titles and "Kickoff meeting" in titles
    pid = [x for x in client.get(P(wid, "work-notes?note_type=personal"), headers=h).json()["items"]][0]["id"]
    assert client.get(P(wid, f"work-notes/{pid}"), headers=ed).status_code == 404
    assert client.patch(P(wid, f"work-notes/{n['id']}"), headers=h, json={"pinned": False, "title": "Renamed"}).json()["pinned"] is False
    assert client.patch(P(wid, f"work-notes/{n['id']}"), headers=h, json={"brand_id": "00000000-0000-0000-0000-000000000009"}).status_code == 404
    assert client.delete(P(wid, f"work-notes/{n['id']}"), headers=h).status_code == 204
    assert client.get(P(wid, f"work-notes/{n['id']}"), headers=h).status_code == 404


def test_references_validation_and_convert_to_idea(client):
    h, wid = setup_ws(client)
    assert client.post(P(wid, "references"), headers=h, json={"title": "x", "url": "javascript:alert(1)"}).status_code == 422
    assert client.post(P(wid, "references"), headers=h, json={"title": "x"}).status_code == 422  # needs a link or an image
    ref = mk(client, h, wid, "references", title="Great reel", url="instagram.com/reel/abc", platform="instagram", observations="Strong hook", tags=["hooks"], favourite=True)
    assert ref["url"].startswith("https://instagram.com")
    idea = client.post(P(wid, f"references/{ref['id']}/to-idea"), headers=h).json()
    got = client.get(P(wid, f"ideas/{idea['id']}"), headers=h).json()
    assert got["title"] == "Great reel" and got["platform"] == "instagram" and got["creative_instructions"] == "Strong hook" and got["tags"] == ["hooks"]
    ls = client.get(P(wid, f"links?type=reference&id={ref['id']}"), headers=h).json()
    assert [(x["type"], x["title"]) for x in ls] == [("idea", "Great reel")]
    assert client.get(P(wid, "references?platform=instagram&favourite=true"), headers=h).json()["total"] == 1


def test_idea_to_calendar_inherits_links_and_updates_status(client):
    h, wid = setup_ws(client)
    ref = mk(client, h, wid, "references", title="Ref", url="https://example.com/a")
    strat = mk(client, h, wid, "strategies", name="Q1 social", strategy_type="social")
    idea = mk(client, h, wid, "ideas", title="Behind the scenes", platform="instagram", format="reel", hook="You won't believe", pillar="Culture", tags=["bts"])
    for t, i in (("reference", ref), ("strategy", strat)):
        assert client.post(P(wid, "links"), headers=h, json={"a_type": "idea", "a_id": idea["id"], "b_type": t, "b_id": i["id"]}).status_code == 201
    cal = client.post(P(wid, "calendars"), headers=h, json={"name": "Q1"}).json()
    r = client.post(P(wid, f"ideas/{idea['id']}/to-calendar"), headers=h, json={"calendar_id": cal["id"], "planned_date": "2026-12-30"}).json()
    e = [x for x in client.get(P(wid, f"calendars/{cal['id']}/entries"), headers=h).json()][0]
    assert e["hook"] == "You won't believe" and e["post_type"] == "reel" and e["platforms"] == ["instagram"] and e["hashtags"] == "#bts" and e["objective"] == "Pillar: Culture"
    assert client.get(P(wid, f"ideas/{idea['id']}"), headers=h).json()["status"] == "planned"
    entry_links = {x["type"] for x in client.get(P(wid, f"links?type=entry&id={e['id']}"), headers=h).json()}
    assert entry_links == {"idea", "reference", "strategy"}  # nothing was linked by hand
    assert r["post_code"] == "P-001"


def test_strategy_versions_and_restore(client):
    h, wid = setup_ws(client)
    s = mk(client, h, wid, "strategies", name="Brand strategy", strategy_type="brand", objective="Awareness", pillars=["Education", "Culture"], platforms=["instagram"],
           goals=[{"metric": "Followers", "target": "10k"}], start_date="2026-01-01", end_date="2026-03-31")
    assert s["version"] == 1 and s["goals"][0]["metric"] == "Followers"
    s2 = client.patch(P(wid, f"strategies/{s['id']}"), headers=h, json={"objective": "Leads", "status": "active"}).json()
    assert s2["version"] == 2
    assert client.patch(P(wid, f"strategies/{s['id']}"), headers=h, json={"objective": "Leads"}).json()["version"] == 2  # no change, no new version
    vs = client.get(P(wid, f"strategies/{s['id']}/versions"), headers=h).json()
    assert [v["version"] for v in vs] == [2, 1] and vs[1]["snapshot"]["objective"] == "Awareness"
    back = client.post(P(wid, f"strategies/{s['id']}/versions/{vs[1]['id']}/restore"), headers=h).json()
    assert back["objective"] == "Awareness" and back["version"] == 3 and back["start_date"] == "2026-01-01"
    assert client.post(P(wid, "strategies"), headers=h, json={"name": "x", "start_date": "2026-02-01", "end_date": "2026-01-01"}).status_code == 422


def test_tasks_my_tasks_filters_assignment_and_reminders(client):
    h, wid = setup_ws(client)
    ed = invite_member(client, h, wid, "e@x.com", "editor")
    me = client.get("/api/v1/auth/me", headers=h).json()["id"]
    ed_id = client.get("/api/v1/auth/me", headers=ed).json()["id"]
    today, yday = date.today(), date.today() - timedelta(days=1)
    mk(client, h, wid, "tasks", title="Due today", assignee_id=me, due_date=str(today), priority="high")
    od = mk(client, h, wid, "tasks", title="Late", assignee_id=me, due_date=str(yday), reminder_at="2020-01-01T00:00:00Z")
    mk(client, h, wid, "tasks", title="Theirs", assignee_id=ed_id)
    assert client.post(P(wid, "tasks"), headers=h, json={"title": "bad", "assignee_id": "00000000-0000-0000-0000-000000000009"}).status_code == 422
    assert {t["title"] for t in client.get(P(wid, "tasks?assignee=me"), headers=h).json()["items"]} == {"Due today", "Late"}
    assert [t["title"] for t in client.get(P(wid, "tasks?due=overdue"), headers=h).json()["items"]] == ["Late"]
    assert client.get(P(wid, "tasks?assignee=me&priority=high"), headers=h).json()["total"] == 1
    d = client.get(P(wid, "daily"), headers=h).json()
    assert {t["title"] for t in d["today_tasks"]} == {"Due today", "Late"} and d["overdue_count"] == 1 and [t["title"] for t in d["reminders"]] == ["Late"]
    done = client.patch(P(wid, f"tasks/{od['id']}"), headers=h, json={"status": "completed"}).json()
    assert done["completed_at"] is not None
    assert client.patch(P(wid, f"tasks/{od['id']}"), headers=h, json={"status": "pending"}).json()["completed_at"] is None
    assert client.get(P(wid, "tasks?assignee=me&open=true"), headers=ed).json()["total"] == 1  # teammate's own list


def test_campaign_progress_comes_from_linked_tasks_and_posts(client):
    h, wid = setup_ws(client)
    brand = mk(client, h, wid, "brands", name="Acme")
    c = mk(client, h, wid, "campaigns", name="Spring", brand_id=brand["id"], platforms=["instagram", "linkedin"], budget_notes="$2k", status="active")
    t1, t2 = (mk(client, h, wid, "tasks", title=f"T{i}") for i in range(2))
    cal = client.post(P(wid, "calendars"), headers=h, json={"name": "Q"}).json()
    e = client.post(P(wid, f"calendars/{cal['id']}/entries"), headers=h, json={"planned_date": "2026-12-22", "platforms": ["instagram"], "hook": "x"}).json()
    for t, i in (("task", t1), ("task", t2), ("entry", e)):
        client.post(P(wid, "links"), headers=h, json={"a_type": "campaign", "a_id": c["id"], "b_type": t, "b_id": i["id"]})
    client.patch(P(wid, f"tasks/{t1['id']}"), headers=h, json={"status": "completed"})
    got = client.get(P(wid, f"campaigns/{c['id']}"), headers=h).json()
    assert (got["tasks_total"], got["tasks_done"], got["posts"]) == (2, 1, 1) and got["brand_name"] == "Acme"
    assert client.get(P(wid, "daily"), headers=h).json()["active_campaigns"][0]["title"] == "Spring"
    client.patch(P(wid, f"campaigns/{c['id']}"), headers=h, json={"status": "completed"})
    assert [v["version"] for v in client.get(P(wid, f"campaigns/{c['id']}/versions"), headers=h).json()] == [2, 1]


def _docx():
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("[Content_Types].xml", "<x/>"); z.writestr("word/document.xml", "<x/>")
    return b.getvalue()


def test_research_library_files_and_history(client):
    h, wid = setup_ws(client)
    r = mk(client, h, wid, "research", title="Industry report", kind="industry", summary="# Findings", source_urls=["example.com/report"], tags=["market"])
    assert r["source_urls"] == ["https://example.com/report"]
    up = lambda name, data: client.post(P(wid, f"research/{r['id']}/file"), headers=h, files={"file": (name, io.BytesIO(data))})  # noqa: E731
    assert up("a.pdf", b"not a pdf").status_code == 415
    assert up("a.exe", b"MZ....").status_code == 415
    assert up("fake.docx", b"%PDF-1.4 hi").status_code == 415
    assert up("a.pdf", b"%PDF-1.4 hello").json()["file_name"] == "a.pdf"
    assert client.get(P(wid, f"research/{r['id']}/file"), headers=h).content == b"%PDF-1.4 hello"
    assert up("memo.docx", _docx()).json()["file_mime"].endswith("wordprocessingml.document")
    client.patch(P(wid, f"research/{r['id']}"), headers=h, json={"summary": "# Updated findings"})
    assert [v["version"] for v in client.get(P(wid, f"research/{r['id']}/versions"), headers=h).json()] == [2, 1]
    assert client.get(P(wid, "research?kind=industry&q=updated"), headers=h).json()["total"] == 1
    assert client.delete(P(wid, f"research/{r['id']}/file"), headers=h).status_code == 204
    assert client.get(P(wid, f"research/{r['id']}/file"), headers=h).status_code == 404


def test_brand_guidelines(client):
    h, wid = setup_ws(client)
    b = mk(client, h, wid, "brands", name="Acme")
    g = P(wid, f"brands/{b['id']}/guidelines")
    assert client.get(g, headers=h).json()["color_palette"] == []
    body = {"guidelines": "Always lowercase", "color_palette": ["#0B8577", "#FFFFFF"], "marketing_goals": "Grow", "important_links": [{"label": "Press kit", "url": "acme.com/press"}]}
    out = client.put(g, headers=h, json=body).json()
    assert out["color_palette"] == ["#0b8577", "#ffffff"] and out["important_links"][0]["url"] == "https://acme.com/press"
    assert client.put(g, headers=h, json={**body, "color_palette": ["red"]}).status_code == 422
    assert client.put(g, headers=h, json={**body, "important_links": [{"label": "x", "url": "javascript:1"}]}).status_code == 422
    assert client.put(g, headers=h, json={**body, "logo_media_id": "00000000-0000-0000-0000-000000000009"}).status_code == 404
    ed = invite_member(client, h, wid, "e@x.com", "editor")
    assert client.put(g, headers=ed, json=body).status_code == 403 and client.get(g, headers=ed).status_code == 200


def test_links_api_isolation_permissions_and_pruning(client):
    h, wid = setup_ws(client)
    a, b = mk(client, h, wid, "work-notes", title="A"), mk(client, h, wid, "ideas", title="B")
    body = {"a_type": "note", "a_id": a["id"], "b_type": "idea", "b_id": b["id"]}
    assert client.post(P(wid, "links"), headers=h, json=body).status_code == 201
    client.post(P(wid, "links"), headers=h, json={"a_type": "idea", "a_id": b["id"], "b_type": "note", "b_id": a["id"]})  # reverse = same link
    assert len(client.get(P(wid, f"links?type=note&id={a['id']}"), headers=h).json()) == 1
    assert client.post(P(wid, "links"), headers=h, json={**body, "b_id": a["id"], "b_type": "note"}).status_code == 422  # self link
    assert [x["title"] for x in client.get(P(wid, "links/search?type=idea&q=b"), headers=h).json()] == ["B"]
    h2, wid2 = setup_ws(client, "o@x.com")
    assert client.post(P(wid2, "links"), headers=h2, json=body).status_code == 404  # records of another workspace
    assert client.get(P(wid2, "work-notes"), headers=h2).json()["total"] == 0
    assert client.get(P(wid, f"work-notes/{a['id']}"), headers=h2).status_code == 404
    vw = invite_member(client, h, wid, "v@x.com", "viewer")
    assert client.post(P(wid, "links"), headers=vw, json=body).status_code == 403
    assert client.get(P(wid, f"links?type=note&id={a['id']}"), headers=vw).status_code == 200
    client.delete(P(wid, f"ideas/{b['id']}"), headers=h)
    assert client.get(P(wid, f"links?type=note&id={a['id']}"), headers=h).json() == []


def test_roles_and_daily_dashboard(client):
    h, wid = setup_ws(client)
    ed = invite_member(client, h, wid, "e@x.com", "editor")
    vw = invite_member(client, h, wid, "v@x.com", "viewer")
    assert client.post(P(wid, "work-notes"), headers=vw, json={"title": "x"}).status_code == 403
    assert client.post(P(wid, "ideas"), headers=ed, json={"title": "idea"}).status_code == 201
    assert client.post(P(wid, "strategies"), headers=ed, json={"name": "s"}).status_code == 403  # strategies and campaigns need a manager
    assert client.post(P(wid, "campaigns"), headers=ed, json={"name": "c"}).status_code == 403
    mk(client, h, wid, "work-notes", title="Pinned", pinned=True, note_type="meeting")
    mk(client, h, wid, "references", title="Fav", url="https://x.com/a", favourite=True)
    mk(client, h, wid, "strategies", name="Recent")
    mk(client, h, wid, "research", title="R")
    cal = client.post(P(wid, "calendars"), headers=h, json={"name": "Q"}).json()
    for st in ("in_review", "draft"):
        client.post(P(wid, f"calendars/{cal['id']}/entries"), headers=h, json={"planned_date": str(date.today()), "platforms": ["instagram"], "hook": st, "status": st})
    d = client.get(P(wid, "daily"), headers=vw).json()
    assert [x["title"] for x in d["important_notes"]] == ["Pinned"] and [x["title"] for x in d["pinned_references"]] == ["Fav"]
    assert len(d["upcoming_posts"]) == 2 and [x["title"].endswith("in_review") for x in d["pending_approvals"]] == [True]
    assert [x["title"] for x in d["new_ideas"]] == ["idea"] and d["recent_strategies"][0]["title"] == "Recent" and d["recent_research"][0]["title"] == "R"


def test_every_list_has_an_excel_download(client):
    from openpyxl import load_workbook
    h, wid = setup_ws(client)
    b = mk(client, h, wid, "brands", name="Acme")
    client.post(P(wid, f"brands/{b['id']}/competitors"), headers=h, json={"name": "Rival", "profiles": ["@rival"]})
    mk(client, h, wid, "work-notes", title="=SUM(A1)", note_type="meeting", tags=["x"])
    mk(client, h, wid, "work-notes", title="Mine only", note_type="personal")
    mk(client, h, wid, "references", title="Ref", url="https://a.com/x", tags=["t"])
    mk(client, h, wid, "strategies", name="S", pillars=["A", "B"], goals=[{"metric": "Followers", "target": "10k"}])
    mk(client, h, wid, "ideas", title="I")
    mk(client, h, wid, "tasks", title="T", status="completed")
    mk(client, h, wid, "campaigns", name="C", platforms=["instagram"])
    mk(client, h, wid, "research", title="R", source_urls=["a.com/r"])
    sheet = lambda path, hh=h: list(load_workbook(io.BytesIO(client.get(P(wid, path), headers=hh).content)).worksheets[0].iter_rows(values_only=True))  # noqa: E731
    for path in ("work-notes", "references", "strategies", "ideas", "tasks", "campaigns", "research"):
        rows = sheet(f"{path}/export")
        assert len(rows) >= 2 and rows[0][0] is not None, path
    notes = sheet("work-notes/export")
    assert notes[0][:2] == ("Created At", "Updated At") or "Title" in notes[0]
    titles = [r[notes[0].index("Title")] for r in notes[1:]]
    assert "'=SUM(A1)" in titles  # formulas neutralised
    assert sheet("strategies/export")[1][sheet("strategies/export")[0].index("Goals")] == "Followers: 10k"
    assert len(sheet("work-notes/export?note_type=meeting")) == 2  # honours the same filters as the list
    ed = invite_member(client, h, wid, "e@x.com", "editor")
    assert "Mine only" not in [r[0] for r in sheet("work-notes/export", ed)] and client.get(P(wid, "work-notes/export"), headers=ed).status_code == 200
    assert len(sheet("brands/export")) == 2 and sheet("members/export")[1][2] == "owner"
    vw = invite_member(client, h, wid, "v@x.com", "viewer")
    assert client.get(P(wid, "references/export"), headers=vw).status_code == 200  # read-only roles can download
    assert client.get("/api/v1/admin/users/export", headers=h).status_code == 403
