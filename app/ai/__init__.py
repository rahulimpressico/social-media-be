"""Provider-agnostic AI entry point. Features call `run_structured`; swapping vendors means adding a provider class here."""
import logging
import uuid
from dataclasses import dataclass, field
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session as Db

from app.core.config import get_settings
from app.core.crypto import decrypt
from app.models import AiKey, AiUsageLog, UserAiKey
from app.services.errors import ApiError

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


@dataclass
class Usage:
    model: str
    input_tokens: int
    output_tokens: int
    grounded: bool = False  # the answer used Google Search
    sources: list = field(default_factory=list)  # [{title, url}] the search drew on


class AIProvider(Protocol):
    def generate(self, *, system: str, prompt: str, schema: type[T], max_tokens: int) -> tuple[T, Usage]: ...


class AnthropicProvider:
    def __init__(self, api_key: str, model: str):
        import anthropic

        self.client, self.model = anthropic.Anthropic(api_key=api_key, max_retries=2, timeout=90), model

    def generate(self, *, system: str, prompt: str, schema: type[T], max_tokens: int) -> tuple[T, Usage]:
        r = self.client.messages.create(
            model=self.model, max_tokens=max_tokens, system=system, messages=[{"role": "user", "content": prompt}],
            tools=[{"name": "submit", "description": "Submit the structured result", "input_schema": schema.model_json_schema()}],
            tool_choice={"type": "tool", "name": "submit"},  # forces schema-shaped JSON
        )
        block = next((b for b in r.content if b.type == "tool_use"), None)
        if block is None:
            raise ValueError("model returned no structured output")
        return schema.model_validate(block.input), Usage(self.model, r.usage.input_tokens, r.usage.output_tokens)


def get_provider() -> AIProvider:  # monkeypatched in tests. Server-wide default: first provider that has a key in the environment.
    from app.ai.providers import PROVIDERS, build

    s = get_settings()
    for pid, key in (("anthropic", s.anthropic_api_key), ("gemini", s.gemini_api_key), ("groq", s.groq_api_key), ("openrouter", s.openrouter_api_key)):
        if key:
            return AnthropicProvider(key, s.ai_model) if pid == "anthropic" else build(pid, key, "")
    raise ApiError(409, "not_configured", "AI isn't set up yet. Add an API key in Settings → AI keys.")


def workspace_key(db: Db, workspace_id: uuid.UUID, tier: str):
    return db.scalar(select(AiKey).where(AiKey.workspace_id == workspace_id, AiKey.tier == tier))


def user_key(db: Db, user_id: uuid.UUID):
    return db.scalar(select(UserAiKey).where(UserAiKey.user_id == user_id))


def provider_for(db: Db, workspace_id: uuid.UUID, user_id: uuid.UUID, tier: str) -> tuple[AIProvider, str]:
    """Paid work uses the requesting person's OWN key; free work uses the workspace's shared free key. If the preferred one is missing the other
    is used, then the server default. Returns (provider, which key was used)."""
    from app.ai.providers import build

    own, shared = user_key(db, user_id), workspace_key(db, workspace_id, "free")
    for name, k in ((("paid", own), ("free", shared)) if tier == "paid" else (("free", shared), ("paid", own))):
        if k:
            return build(k.provider, decrypt(k.api_key_enc), k.model), name
    return get_provider(), "server"


def run_structured_usage(db: Db, *, workspace_id: uuid.UUID, user_id: uuid.UUID, feature: str, schema: type[T], system: str, prompt: str, max_tokens: int = 3000, tier: str = "paid", grounded: bool = False) -> tuple[T, Usage, str]:
    provider, used = provider_for(db, workspace_id, user_id, tier)
    extra = {"grounded": True} if grounded and getattr(provider, "grounding", False) else {}  # Google Search grounding exists on Gemini only; other providers just skip it
    try:
        out, usage = provider.generate(system=system, prompt=prompt, schema=schema, max_tokens=max_tokens, **extra)
    except ApiError:
        raise
    except (ValidationError, ValueError, KeyError, IndexError) as e:
        log.warning("AI output invalid for %s: %s", feature, type(e).__name__)
        raise ApiError(502, "ai_invalid_output", "The AI returned an unusable response. Please try again.")
    except Exception:
        log.exception("AI call failed for %s", feature)
        raise ApiError(502, "ai_unavailable", "The AI service is unavailable right now. Please try again.")
    db.add(AiUsageLog(workspace_id=workspace_id, user_id=user_id, feature=feature, model=usage.model, input_tokens=usage.input_tokens, output_tokens=usage.output_tokens))
    return out, usage, used


def run_structured(db: Db, *, workspace_id: uuid.UUID, user_id: uuid.UUID, feature: str, schema: type[T], system: str, prompt: str, max_tokens: int = 3000, tier: str = "paid") -> T:
    return run_structured_usage(db, workspace_id=workspace_id, user_id=user_id, feature=feature, schema=schema, system=system, prompt=prompt, max_tokens=max_tokens, tier=tier)[0]
