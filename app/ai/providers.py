"""Free-tier providers (Gemini, Groq, OpenRouter). All speak JSON over httpx; base URLs are fixed so a user-supplied
key or model name can never redirect a request elsewhere."""
import json
import re

import httpx
from pydantic import BaseModel

from app.services.errors import ApiError

# id -> metadata. `model` is only a default: the user can change it in Settings when a provider retires one.
PROVIDERS: dict[str, dict] = {
    "gemini": {"label": "Google Gemini", "free_tier": True, "model": "gemini-3.5-flash-lite", "key_url": "https://aistudio.google.com/apikey"},
    "groq": {"label": "Groq", "free_tier": True, "model": "llama-3.3-70b-versatile", "key_url": "https://console.groq.com/keys"},
    "openrouter": {"label": "OpenRouter", "free_tier": True, "model": "meta-llama/llama-3.3-70b-instruct:free", "key_url": "https://openrouter.ai/keys"},
    "anthropic": {"label": "Anthropic Claude", "free_tier": False, "model": "claude-sonnet-5-5", "key_url": "https://console.anthropic.com/settings/keys"},
}
MODEL_RE = re.compile(r"^[A-Za-z0-9._:/\-]{1,80}$")
_BASES = {"groq": "https://api.groq.com/openai/v1", "openrouter": "https://openrouter.ai/api/v1"}


def parse_json(text: str) -> dict:
    """Models sometimes wrap JSON in prose or code fences; take the outermost object."""
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b <= a:
        raise ValueError("no JSON object in model output")
    return json.loads(text[a : b + 1])


def _post(url: str, headers: dict, body: dict) -> dict:
    try:
        r = httpx.post(url, headers=headers, json=body, timeout=90)
    except httpx.HTTPError:
        raise ApiError(502, "ai_unavailable", "Couldn't reach the AI provider. Please try again.")
    if r.status_code == 429:
        raise ApiError(429, "ai_rate_limited", "The AI provider's rate limit or free quota was reached. Try again shortly, or add a paid key in Settings.")
    if r.status_code == 404:  # providers retire models; the key itself is fine
        raise ApiError(400, "ai_model_unavailable", "That AI model isn't available (it may have been retired). Change the model name in Settings → AI keys.")
    if r.status_code in (400, 401, 403):
        raise ApiError(400, "ai_key_invalid", "The AI provider rejected the API key or request. Check the key in Settings → AI keys.")
    if r.status_code >= 400:
        raise ApiError(502, "ai_unavailable", "The AI provider had a problem. Please try again.")
    return r.json()


def _prompt(prompt: str, schema: type[BaseModel]) -> str:
    return f"{prompt}\n\nReply with ONLY one JSON object matching this JSON Schema, no other text:\n{json.dumps(schema.model_json_schema())}"


class OpenAICompatProvider:
    def __init__(self, provider: str, api_key: str, model: str):
        self.provider, self.key, self.model = provider, api_key, model

    def generate(self, *, system, prompt, schema, max_tokens):
        from app.ai import Usage

        body = {"model": self.model, "max_tokens": max_tokens, "temperature": 0.7,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": _prompt(prompt, schema)}]}
        if self.provider == "groq":  # not every OpenRouter model supports JSON mode, so only force it where it is reliable
            body["response_format"] = {"type": "json_object"}
        d = _post(f"{_BASES[self.provider]}/chat/completions", {"Authorization": f"Bearer {self.key}"}, body)
        u = d.get("usage") or {}
        return schema.model_validate(parse_json(d["choices"][0]["message"]["content"])), Usage(self.model, u.get("prompt_tokens", 0), u.get("completion_tokens", 0))


class GeminiProvider:
    grounding = True  # supports Google Search grounding in the same call

    def __init__(self, api_key: str, model: str):
        self.key, self.model = api_key, model

    def generate(self, *, system, prompt, schema, max_tokens, grounded=False):
        from app.ai import Usage

        cfg = {"maxOutputTokens": max_tokens, "temperature": 0.8, **({"thinkingConfig": {"thinkingBudget": 0}} if "flash" in self.model else {})}
        if not grounded:
            cfg["responseMimeType"] = "application/json"  # JSON mode cannot be combined with the search tool, so grounded answers are parsed from text
        body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": [{"role": "user", "parts": [{"text": _prompt(prompt, schema)}]}], "generationConfig": cfg}
        if grounded:
            body["tools"] = [{"google_search": {}}]
        d = _post(f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent", {"x-goog-api-key": self.key}, body)
        u = d.get("usageMetadata") or {}
        cand = d["candidates"][0]
        text = "".join(p.get("text", "") for p in cand["content"]["parts"])
        seen, sources = set(), []
        for c in (cand.get("groundingMetadata") or {}).get("groundingChunks", []):
            w = c.get("web") or {}
            if w.get("uri") and w["uri"] not in seen:
                seen.add(w["uri"])
                sources.append({"title": (w.get("title") or w["uri"])[:200], "url": w["uri"][:600]})
        return schema.model_validate(parse_json(text)), Usage(self.model, u.get("promptTokenCount", 0), u.get("candidatesTokenCount", 0), grounded=grounded, sources=sources[:8])


def build(provider: str, api_key: str, model: str):
    model = model or PROVIDERS[provider]["model"]
    if provider == "gemini":
        return GeminiProvider(api_key, model)
    if provider in _BASES:
        return OpenAICompatProvider(provider, api_key, model)
    from app.ai import AnthropicProvider

    return AnthropicProvider(api_key, model)
