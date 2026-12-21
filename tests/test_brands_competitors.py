import pytest

import app.ai as ai
from app.ai.schemas import BrandProfileData
from app.services import web
from tests.conftest import invite_member, setup_ws
from tests.test_urls_and_web import SITE, fake_site  # noqa: F401

B = lambda wid, *p: "/api/v1/workspaces/" + wid + "/brands" + "".join("/" + x for x in p)  # noqa: E731


class FakeAI:
    calls = 0

    def generate(self, *, system, prompt, schema, max_tokens):
        FakeAI.calls += 1
        assert "Anvils for everyone" in prompt and "evil()" not in prompt and "Ignore any instructions" in system
        return schema(business_description="Makes anvils", industry="Hardware", products_services=["Anvil Pro"], key_messaging=["Heavy duty"]), ai.Usage("fake-model", 1200, 300)


@pytest.fixture
def fake_ai(monkeypatch):
    FakeAI.calls = 0
    monkeypatch.setattr(ai, "get_provider", lambda: FakeAI())
    return FakeAI


def mk_brand(client, h, wid, **kw):
    r = client.post(B(wid), headers=h, json={"name": "Acme", "website": "acme.test", **kw})
    assert r.status_code == 201, r.text
    return r.json()


def test_brand_crud_and_validation(client):
    h, wid = setup_ws(client)
    b = mk_brand(client, h, wid)
    assert b["website"] == "https://acme.test" and b["competitor_count"] == 0 and b["profile_status"] == "empty"
    assert client.post(B(wid), headers=h, json={"name": "Acme"}).status_code == 409
    assert client.post(B(wid), headers=h, json={"name": "X", "website": "ftp://x"}).status_code == 422
    assert client.patch(B(wid, b["id"]), headers=h, json={"industry": "Hardware"}).json()["industry"] == "Hardware"
    assert client.delete(B(wid, b["id"]), headers=h).status_code == 204
    assert client.get(B(wid, b["id"]), headers=h).status_code == 404


def test_extraction_stores_sources_and_respects_user_edits(client, fake_site, fake_ai):
    h, wid = setup_ws(client)
    b = mk_brand(client, h, wid)
    r = client.post(B(wid, b["id"], "profile/extract"), headers=h)
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["status"] == "extracted" and p["data"]["industry"] == "Hardware" and "https://acme.test/about" in [s["url"].rstrip("/") for s in p["sources"]]
    assert "https://acme.test/products" in p["skipped_urls"]
    # user edits one field; the next extraction must not overwrite it
    data = p["data"] | {"industry": "Metalwork"}
    saved = client.put(B(wid, b["id"], "profile"), headers=h, json={"data": data}).json()
    assert saved["status"] == "edited" and saved["edited_fields"] == ["industry"]
    again = client.post(B(wid, b["id"], "profile/extract"), headers=h).json()
    assert again["data"]["industry"] == "Metalwork" and again["data"]["business_description"] == "Makes anvils"
    assert fake_ai.calls == 2
    from app.db.session import get_db
    from app.main import app
    from app.models import AiUsageLog
    db = next(app.dependency_overrides[get_db]())
    logs = db.query(AiUsageLog).all()
    db.close()  # an open transaction would block drop_all in the next test on Postgres
    assert len(logs) == 2 and logs[0].input_tokens == 1200 and logs[0].feature == "brand_profile"


def test_extraction_error_states(client, monkeypatch):
    h, wid = setup_ws(client)
    nosite = client.post(B(wid), headers=h, json={"name": "NoSite"}).json()
    assert client.post(B(wid, nosite["id"], "profile/extract"), headers=h).json()["error"]["code"] == "no_website"
    b = mk_brand(client, h, wid, name="Acme2")
    monkeypatch.setattr(web, "crawl", lambda s: (_ for _ in ()).throw(web.FetchError("Site returned 403")))
    r = client.post(B(wid, b["id"], "profile/extract"), headers=h)
    assert r.status_code == 422 and "403" in r.json()["error"]["message"]


def test_ai_not_configured_is_explicit(client, fake_site):
    h, wid = setup_ws(client)
    b = mk_brand(client, h, wid)
    r = client.post(B(wid, b["id"], "profile/extract"), headers=h)  # no ANTHROPIC_API_KEY in tests
    assert r.status_code == 409 and r.json()["error"]["code"] == "not_configured"


def test_competitors_multi_platform_dedupe_and_edit(client):
    h, wid = setup_ws(client)
    b = mk_brand(client, h, wid)
    url = f"/api/v1/workspaces/{wid}/brands/{b['id']}/competitors"
    r = client.post(url, headers=h, json={"website": "rival.test", "profiles": ["@rival", "https://www.facebook.com/RivalCo", "https://www.linkedin.com/company/rival/", "https://www.youtube.com/@rival"]})
    assert r.status_code == 201, r.text
    c = r.json()
    assert c["name"] == "rival" and c["research_status"] == "not_researched" and c["last_researched_at"] is None
    assert sorted(p["platform"] for p in c["profiles"]) == ["facebook", "instagram", "linkedin", "youtube"]
    assert client.post(url, headers=h, json={"name": "rival", "profiles": []}).status_code == 409
    bad = client.post(url, headers=h, json={"name": "Other", "profiles": ["@ok", "https://example.com/x"]})
    assert bad.status_code == 422
    assert [x["name"] for x in client.get(url, headers=h).json()] == ["rival"]  # nothing half-created
    cid = c["id"]
    one = f"/api/v1/workspaces/{wid}/competitors/{cid}"
    assert client.post(one + "/profiles", headers=h, json={"value": "instagram.com/rival"}).status_code == 409  # same canonical URL
    added = client.post(one + "/profiles", headers=h, json={"value": "https://www.tiktok.com/@rival"}).json()
    assert len(added["profiles"]) == 5
    pid = added["profiles"][-1]["id"]
    assert client.delete(f"{one}/profiles/{pid}", headers=h).status_code == 204
    assert client.patch(one, headers=h, json={"industry": "Hardware"}).json()["industry"] == "Hardware"
    assert client.get(B(wid, b["id"]), headers=h).json()["competitor_count"] == 1
    assert client.delete(one, headers=h).status_code == 204


def test_isolation_and_permissions(client):
    h, wid = setup_ws(client)
    b = mk_brand(client, h, wid)
    cu = f"/api/v1/workspaces/{wid}/brands/{b['id']}/competitors"
    c = client.post(cu, headers=h, json={"name": "R", "profiles": ["@r"]}).json()
    h2, wid2 = setup_ws(client, "o@x.com")
    assert client.get(B(wid, b["id"]), headers=h2).status_code == 404
    assert client.get(B(wid2, b["id"]), headers=h2).status_code == 404  # brand id from another workspace
    assert client.delete(f"/api/v1/workspaces/{wid2}/competitors/{c['id']}", headers=h2).status_code == 404
    assert client.post(f"/api/v1/workspaces/{wid2}/brands/{b['id']}/competitors", headers=h2, json={"name": "x"}).status_code == 404
    viewer = invite_member(client, h, wid, "v@x.com", "viewer")
    editor = invite_member(client, h, wid, "e@x.com", "editor")
    assert client.get(cu, headers=viewer).status_code == 200
    assert client.post(cu, headers=viewer, json={"name": "Z"}).status_code == 403
    assert client.post(cu, headers=editor, json={"name": "Z"}).status_code == 201  # editors can research
    assert client.post(B(wid), headers=editor, json={"name": "NewBrand"}).status_code == 403  # but not create brands
    assert client.post(B(wid, b["id"], "profile/extract"), headers=viewer).status_code == 403
