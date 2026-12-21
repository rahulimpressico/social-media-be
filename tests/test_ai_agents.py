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
    assert s["tiers"]["free"]["provider"] == "gemini" and s["tiers"]["paid"] is None and "SECRET" not in str(s)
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
    assert client.get(f"{A(wid)}/settings", headers=h).json()["tiers"]["free"] is None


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
