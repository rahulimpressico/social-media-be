import httpx
import pytest

import app.ai.providers as prov
from app.ai import providers
from tests.conftest import invite_member, setup_ws


def A(wid): return f"/api/v1/workspaces/{wid}/ai"


class FakeResp:
    def __init__(self, status, data): self.status_code, self._d = status, data
    def json(self): return self._d


def fake_post(calls, status=200):
    def post(url, headers=None, json=None, timeout=None):
        calls.append((url, headers, json))
        if "generativelanguage" in url:
            body = {"candidates": [{"content": {"parts": [{"text": 'Sure!\n```json\n{"captions": ["a", "b"]}\n```'}]}}], "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 7}}
        else:
            body = {"choices": [{"message": {"content": '{"broad": ["#a"], "niche": ["#b"], "branded": []}'}}], "usage": {"prompt_tokens": 3, "completion_tokens": 4}}
        return FakeResp(status, body)
    return post


def test_not_configured_then_free_key_runs_agent(client, monkeypatch):
    h, wid = setup_ws(client)
    assert client.post(f"{A(wid)}/agents/captions", headers=h, json={"topic": "launch"}).json()["error"]["code"] == "not_configured"
    assert client.put(f"{A(wid)}/settings/free", headers=h, json={"provider": "gemini"}).status_code == 422  # key required
    assert client.put(f"{A(wid)}/settings/free", headers=h, json={"provider": "gemini", "api_key": "SECRET-KEY-123"}).status_code == 200
    s = client.get(f"{A(wid)}/settings", headers=h).json()
    assert s["free"]["provider"] == "gemini" and s["my_paid"] is None and "SECRET" not in str(s)
    calls = []
    monkeypatch.setattr(prov.httpx, "post", fake_post(calls))
    r = client.post(f"{A(wid)}/agents/captions", headers=h, json={"topic": "launch", "platform": "instagram"}).json()
    assert r["result"]["captions"] == ["a", "b"] and r["ai_generated"] and r["key_used"] == "free"
    url, headers, body = calls[0]
    assert headers["x-goog-api-key"] == "SECRET-KEY-123" and "SECRET" not in url  # key in header, never URL
    # paid-preferred agent falls back to the only configured (free) key
    monkeypatch.setattr(prov.httpx, "post", fake_post([]))


def test_groq_hashtags_and_errors(client, monkeypatch):
    h, wid = setup_ws(client)
    client.put(f"{A(wid)}/settings/free", headers=h, json={"provider": "groq", "api_key": "k"})
    monkeypatch.setattr(prov.httpx, "post", fake_post([]))
    assert client.post(f"{A(wid)}/agents/hashtags", headers=h, json={"topic": "coffee"}).json()["result"]["broad"] == ["#a"]
    monkeypatch.setattr(prov.httpx, "post", fake_post([], 429))
    assert client.post(f"{A(wid)}/agents/hashtags", headers=h, json={"topic": "coffee"}).json()["error"]["code"] == "ai_rate_limited"
    monkeypatch.setattr(prov.httpx, "post", fake_post([], 401))
    assert client.post(f"{A(wid)}/agents/hashtags", headers=h, json={"topic": "coffee"}).json()["error"]["code"] == "ai_key_invalid"
    assert client.post(f"{A(wid)}/agents/nope", headers=h, json={"topic": "x"}).status_code == 404


def test_permissions_and_delete(client):
    h, wid = setup_ws(client)
    ed = invite_member(client, h, wid, "e@x.com", "editor")
    vw = invite_member(client, h, wid, "v@x.com", "viewer")
    k = {"provider": "groq", "api_key": "k"}
    assert client.put(f"{A(wid)}/settings/free", headers=ed, json=k).status_code == 403  # only admins manage keys
    assert client.put(f"{A(wid)}/settings/free", headers=h, json={**k, "model": "bad model!"}).status_code == 422
    assert client.put(f"{A(wid)}/settings/free", headers=h, json=k).status_code == 200
    assert client.post(f"{A(wid)}/agents/captions", headers=vw, json={"topic": "x"}).status_code == 403
    assert client.get(f"{A(wid)}/settings", headers=vw).status_code == 200
    assert client.delete(f"{A(wid)}/settings/free", headers=h).status_code == 204
    assert client.get(f"{A(wid)}/settings", headers=h).json()["free"] is None


def test_parse_json_handles_fences():
    assert providers.parse_json('text ```json\n{"a": 1}\n``` bye') == {"a": 1}
    with pytest.raises(ValueError):
        providers.parse_json("no json")


def test_custom_prompt_and_extra_instructions(client, monkeypatch):
    h, wid = setup_ws(client)
    client.put(f"{A(wid)}/settings/free", headers=h, json={"provider": "groq", "api_key": "k"})
    assert "custom" in [a["id"] for a in client.get(f"{A(wid)}/agents", headers=h).json()]
    calls = []
    def post(url, headers=None, json=None, timeout=None):
        calls.append(json)
        return FakeResp(200, {"choices": [{"message": {"content": '{"text": "Here is my answer"}'}}], "usage": {}})
    monkeypatch.setattr(prov.httpx, "post", post)
    long_prompt = "Write a launch thread about our new espresso machine. " * 20
    r = client.post(f"{A(wid)}/agents/custom", headers=h, json={"topic": long_prompt, "instructions": "Keep it under 5 tweets"}).json()
    assert r["result"] == {"text": "Here is my answer"} and r["ai_generated"]
    sent = calls[0]["messages"][1]["content"]
    assert "Request: Write a launch thread" in sent and "Keep it under 5 tweets" in sent
    # long topics are only for the custom prompt
    assert client.post(f"{A(wid)}/agents/captions", headers=h, json={"topic": "x" * 501}).status_code == 422


def test_competitor_ai_modes(client, monkeypatch):
    h, wid = setup_ws(client)
    b = client.post(f"/api/v1/workspaces/{wid}/brands", headers=h, json={"name": "Mine"}).json()
    client.put(f"{A(wid)}/settings/free", headers=h, json={"provider": "groq", "api_key": "k"})
    body = {"brand_id": b["id"]}
    assert client.post(f"{A(wid)}/competitors/compare", headers=h, json=body).json()["error"]["code"] == "no_competitors"
    client.post(f"/api/v1/workspaces/{wid}/brands/{b['id']}/competitors", headers=h, json={"name": "Rival", "description": "cheap coffee"})
    calls = []
    def post(url, headers=None, json=None, timeout=None):
        calls.append(json)
        return FakeResp(200, {"choices": [{"message": {"content": '{"text": "brief"}'}}], "usage": {}})
    monkeypatch.setattr(prov.httpx, "post", post)
    r = client.post(f"{A(wid)}/competitors/outperform", headers=h, json=body).json()
    assert r["text"] == "brief" and r["competitors"] == ["Rival"] and "cheap coffee" in calls[0]["messages"][1]["content"]


def test_paid_key_belongs_to_each_user(client, monkeypatch):
    h, wid = setup_ws(client)
    ed = invite_member(client, h, wid, "e@x.com", "editor")
    vw = invite_member(client, h, wid, "v@x.com", "viewer")
    # workspace-wide paid keys no longer exist; the shared free key is admin-only
    assert client.put(f"{A(wid)}/settings/paid", headers=h, json={"provider": "anthropic", "api_key": "k"}).status_code in (404, 405, 422)
    assert client.put(f"{A(wid)}/settings/free", headers=ed, json={"provider": "gemini", "api_key": "k"}).status_code == 403
    client.put(f"{A(wid)}/settings/free", headers=h, json={"provider": "groq", "api_key": "SHARED-FREE"})
    # every member can set their own paid key, even viewers (they just can't run agents)
    assert client.put(f"{A(wid)}/my-key", headers=h, json={"provider": "anthropic", "api_key": "OWNER-PAID"}).status_code == 200
    assert client.put(f"{A(wid)}/my-key", headers=ed, json={"provider": "gemini", "api_key": "EDITOR-PAID"}).status_code == 200
    assert client.put(f"{A(wid)}/my-key", headers=vw, json={"provider": "gemini"}).status_code == 422  # key required
    mine = lambda hh: client.get(f"{A(wid)}/settings", headers=hh).json()  # noqa: E731
    assert mine(h)["my_paid"]["provider"] == "anthropic" and mine(ed)["my_paid"]["provider"] == "gemini" and mine(vw)["my_paid"] is None
    assert "PAID" not in str(mine(h)) + str(mine(ed))  # nobody can read a key back, not even their owner
    seen = []
    def post(url, headers=None, json=None, timeout=None):
        seen.append((url, headers))
        return FakeResp(200, {"candidates": [{"content": {"parts": [{"text": '{"summary": "s", "pillars": [], "posting_cadence": "c", "tips": []}'}]}}], "usageMetadata": {}})
    monkeypatch.setattr(prov.httpx, "post", post)
    body = {"topic": "grow awareness"}
    r = client.post(f"{A(wid)}/agents/content_strategy", headers=ed, json={**body, "use_paid": True}).json()  # "use my paid key" -> the editor's OWN gemini key
    assert r["key_used"] == "paid" and seen[0][1]["x-goog-api-key"] == "EDITOR-PAID" and "generativelanguage" in seen[0][0]
    # a user with no paid key of their own falls back to the shared free key, never to someone else's paid key
    client.delete(f"{A(wid)}/my-key", headers=ed)
    seen.clear()
    monkeypatch.setattr(prov.httpx, "post", fake_post(seen))
    r = client.post(f"{A(wid)}/agents/hashtags", headers=ed, json={**body, "use_paid": True}).json()  # asked for a paid key but has none
    assert r["key_used"] == "free" and seen[0][1]["Authorization"] == "Bearer SHARED-FREE"
    # default (no choice made) never spends a personal paid key on a free-tier agent
    r = client.post(f"{A(wid)}/agents/hashtags", headers=h, json=body).json()
    assert r["key_used"] == "free" and seen[1][1]["Authorization"] == "Bearer SHARED-FREE"
    r = client.post(f"{A(wid)}/agents/hashtags", headers=h, json={**body, "use_paid": False}).json()
    assert r["key_used"] == "free"
    assert mine(ed)["my_paid"] is None and mine(h)["my_paid"]["provider"] == "anthropic"  # deleting yours leaves others untouched


def test_studio_output_is_cleaned_and_one_call_per_agent(client, monkeypatch):
    from app.ai.prompts.studio import clean, wants_emoji

    assert clean("Great reel \U0001F525 — try this ✨") == "Great reel, try this"
    assert clean({"a": ["Plan 10–15 days", "x—y"]}) == {"a": ["Plan 10-15 days", "x, y"]}
    assert clean("Keep #hashtag and 2026 numbers") == "Keep #hashtag and 2026 numbers"
    assert wants_emoji("write it with emojis") and not wants_emoji("no emojis please")

    h, wid = setup_ws(client)
    client.put(f"{A(wid)}/settings/free", headers=h, json={"provider": "groq", "api_key": "k"})
    calls = []
    def post(url, headers=None, json=None, timeout=None):
        calls.append(json)
        pack = '{"hooks": ["Stop doing this \\ud83d\\udd25", "b", "c"], "caption": "Line one \\u2014 line two", "hashtags": ["#a"], "visual": "shot 1", "cta": "Save it", "format": "reel, because it reaches non-followers"}'
        return FakeResp(200, {"choices": [{"message": {"content": pack}}], "usage": {}})
    monkeypatch.setattr(prov.httpx, "post", post)
    r = client.post(f"{A(wid)}/agents/post_pack", headers=h, json={"topic": "hair fall tips", "platform": "instagram"}).json()
    assert len(calls) == 1  # the whole pack costs a single API call
    assert r["result"]["hooks"][0] == "Stop doing this" and r["result"]["caption"] == "Line one, line two"
    sent_system, sent_user = calls[0]["messages"][0]["content"], calls[0]["messages"][1]["content"]
    assert "No emojis" in sent_system and "Hinglish" in sent_system
    assert "Platform rules: Instagram" in sent_user and "LinkedIn" not in sent_user  # only the chosen platform's rules are sent
    assert "post_pack" in [a["id"] for a in client.get(f"{A(wid)}/agents", headers=h).json()]


RSS = b"""<?xml version="1.0"?><rss><channel>
<item><title>Hair transplant myths people still believe - Health Daily</title><link>https://news.example/1</link><pubDate>Mon, 21 Dec 2026 10:00:00 GMT</pubDate><source url="https://hd.example">Health Daily</source></item>
<item><title>New PRP clinic opens - City News</title><link>https://news.example/2</link><source>City News</source></item></channel></rss>"""


def test_live_trends_news_headlines_and_gemini_grounding(client, monkeypatch):
    import app.services.news as news

    h, wid = setup_ws(client)
    client.put(f"{A(wid)}/settings/free", headers=h, json={"provider": "gemini", "api_key": "k"})
    seen = {}
    monkeypatch.setattr(news.httpx, "get", lambda url, **kw: type("R", (), {"status_code": 200, "content": RSS})() if seen.setdefault("news", url) else None)
    body = {"hooks": ["a", "b", "c"], "caption": "cap", "hashtags": ["#a"], "visual": "v", "cta": "c", "format": "reel"}
    def post(url, headers=None, json=None, timeout=None):
        import json as j
        seen["body"] = json
        data = {"candidates": [{"content": {"parts": [{"text": "```json\n" + j.dumps(body) + "\n```"}]}, "groundingMetadata": {"groundingChunks": [{"web": {"uri": "https://g.example/x", "title": "Hair trends"}}, {"web": {"uri": "https://g.example/x", "title": "dup"}}]}}], "usageMetadata": {}}
        return FakeResp(200, data)
    monkeypatch.setattr(prov.httpx, "post", post)
    r = client.post(f"{A(wid)}/agents/post_pack", headers=h, json={"topic": "hair transplant", "platform": "instagram", "live": True}).json()
    cfg = seen["body"]["generationConfig"]
    assert seen["body"]["tools"] == [{"google_search": {}}] and "responseMimeType" not in cfg  # grounded: search tool on, JSON mode off, still ONE call
    prompt = seen["body"]["contents"][0]["parts"][0]["text"]
    assert "<headlines>" in prompt and "Hair transplant myths people still believe (Health Daily)" in prompt and "Use Google Search" in prompt
    assert "hl=en-IN" in seen["news"] and "gl=IN" in seen["news"]
    live = r["live"]
    assert live["grounded"] and live["news"] == 2 and [s["url"] for s in live["sources"]] == ["https://g.example/x", "https://news.example/1", "https://news.example/2"]
    assert r["result"]["hooks"] == ["a", "b", "c"]
    # not live: no tools, JSON mode, no live block
    r2 = client.post(f"{A(wid)}/agents/post_pack", headers=h, json={"topic": "hair transplant"}).json()
    assert "tools" not in seen["body"] and seen["body"]["generationConfig"]["responseMimeType"] == "application/json" and "live" not in r2


def test_live_trends_with_non_gemini_key_uses_news_only_and_survives_news_failure(client, monkeypatch):
    import app.services.news as news

    h, wid = setup_ws(client)
    client.put(f"{A(wid)}/settings/free", headers=h, json={"provider": "groq", "api_key": "k"})
    sent = []
    def post(url, headers=None, json=None, timeout=None):
        sent.append(json)
        return FakeResp(200, {"choices": [{"message": {"content": '{"captions": ["x"]}'}}], "usage": {}})
    monkeypatch.setattr(prov.httpx, "post", post)
    monkeypatch.setattr(news.httpx, "get", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("down")))
    r = client.post(f"{A(wid)}/agents/captions", headers=h, json={"topic": "coffee", "live": True})
    assert r.status_code == 200 and r.json()["live"] == {"grounded": False, "news": 0, "sources": []}  # no grounding on Groq, news down: still works
    assert "<headlines>" not in sent[0]["messages"][1]["content"] and "tools" not in sent[0]
    # replies / repurpose / custom ignore the live flag
    assert "live" not in client.post(f"{A(wid)}/agents/custom", headers=h, json={"topic": "hi", "live": True}).json()
    assert next(a for a in client.get(f"{A(wid)}/agents", headers=h).json() if a["id"] == "post_pack")["live"] is True
