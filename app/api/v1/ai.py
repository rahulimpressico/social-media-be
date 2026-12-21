import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import Session as Db

from app.ai import run_structured_usage, user_key, workspace_key
from app.ai.agents import AGENTS, _RULES, build_prompt
from app.ai.prompts.studio import clean, wants_emoji
from app.ai.providers import MODEL_RE, PROVIDERS
from app.api.deps import audit, current_user, membership
from app.core.crypto import encrypt
from app.core.config import get_settings
from app.db.session import get_db
from app.ai.agents import CustomOut
from app.models import AiKey, Brand, BrandKnowledgeProfile, Competitor, User, UserAiKey, WorkspaceMember
from app.services import web
from app.services import news as news_svc
from app.services.errors import ApiError

router = APIRouter(prefix="/workspaces/{workspace_id}/ai", tags=["ai"])
view = membership("workspace.view")
manage = membership("workspace.update")
use = membership("research.write")


@router.get("/agents")
def agents(m: WorkspaceMember = Depends(view)):
    return [{"id": a.id, "label": a.label, "description": a.description, "tier": a.tier, "soon": a.soon, "live": a.id in LIVE_AGENTS} for a in AGENTS.values()]


def _desc(k):
    return {"provider": k.provider, "model": k.model or PROVIDERS[k.provider]["model"]} if k else None  # the key itself is never returned


@router.get("/settings")
def get_settings_(m: WorkspaceMember = Depends(view), user: User = Depends(current_user), db: Db = Depends(get_db)):
    s = get_settings()
    server = any((s.anthropic_api_key, s.gemini_api_key, s.groq_api_key, s.openrouter_api_key))
    return {"providers": [{"id": i, **{k: v for k, v in p.items() if k != "model"}, "default_model": p["model"]} for i, p in PROVIDERS.items()],
            "free": _desc(workspace_key(db, m.workspace_id, "free")), "my_paid": _desc(user_key(db, user.id)), "server_default": server}


class KeyIn(BaseModel):
    provider: Literal["gemini", "groq", "openrouter", "anthropic"]
    model: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] = ""
    api_key: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""  # blank = keep the stored key


def _save(db: Db, existing, body: KeyIn, make):
    if body.model and not MODEL_RE.match(body.model):
        raise ApiError(422, "validation_error", "Model name has invalid characters")
    if body.api_key:
        enc = encrypt(body.api_key)
    elif existing and existing.provider == body.provider:
        enc = existing.api_key_enc
    else:
        raise ApiError(422, "validation_error", "Enter an API key")
    if existing:
        existing.provider, existing.model, existing.api_key_enc = body.provider, body.model, enc
    else:
        db.add(make(enc))


@router.put("/settings/free")
def put_free_key(body: KeyIn, m: WorkspaceMember = Depends(manage), user: User = Depends(current_user), db: Db = Depends(get_db)):
    """The workspace's shared free key (admins only)."""
    _save(db, workspace_key(db, m.workspace_id, "free"), body, lambda enc: AiKey(workspace_id=m.workspace_id, tier="free", provider=body.provider, model=body.model, api_key_enc=enc))
    audit(db, "ai.key_saved", user, m.workspace_id, tier="free", provider=body.provider)
    return {"ok": True}


@router.delete("/settings/free", status_code=204)
def delete_free_key(m: WorkspaceMember = Depends(manage), user: User = Depends(current_user), db: Db = Depends(get_db)):
    k = workspace_key(db, m.workspace_id, "free")
    if k:
        db.delete(k)
        audit(db, "ai.key_removed", user, m.workspace_id, tier="free")


@router.put("/my-key")
def put_my_key(body: KeyIn, m: WorkspaceMember = Depends(view), user: User = Depends(current_user), db: Db = Depends(get_db)):
    """Your own paid key: private to you, used only for your requests. Any member can set theirs."""
    _save(db, user_key(db, user.id), body, lambda enc: UserAiKey(user_id=user.id, provider=body.provider, model=body.model, api_key_enc=enc))
    audit(db, "ai.my_key_saved", user, m.workspace_id, provider=body.provider)  # the audit trail records that a key changed, never the key
    return {"ok": True}


@router.delete("/my-key", status_code=204)
def delete_my_key(m: WorkspaceMember = Depends(view), user: User = Depends(current_user), db: Db = Depends(get_db)):
    k = user_key(db, user.id)
    if k:
        db.delete(k)
        audit(db, "ai.my_key_removed", user, m.workspace_id)


class RunIn(BaseModel):
    topic: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]  # the user's own prompt for the custom agent
    platform: Literal["any", "instagram", "facebook", "linkedin", "youtube", "tiktok"] = "any"
    tone: Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)] = ""
    instructions: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] = ""
    brand_id: uuid.UUID | None = None
    live: bool = False  # live trends: Google News headlines for any provider, plus Google Search grounding when the key is Gemini
    use_paid: bool | None = None  # True: use MY paid key; False: force the shared free key; None: the agent's default


LIVE_AGENTS = {"post_pack", "captions", "hashtags", "content_ideas", "reel_script", "weekly_plan", "content_strategy"}  # tools where timely angles help (not replies / repurpose / custom)


@router.post("/agents/{agent_id}")
def run_agent(agent_id: str, body: RunIn, m: WorkspaceMember = Depends(use), user: User = Depends(current_user), db: Db = Depends(get_db)):
    agent = AGENTS.get(agent_id)
    if not agent:
        raise ApiError(404, "not_found", "Unknown agent")
    if agent.soon:
        raise ApiError(409, "coming_soon", "This tool is coming soon. It needs a paid AI model for good results.")
    if agent.id not in ("custom", "repurpose", "replies") and len(body.topic) > 500:
        raise ApiError(422, "validation_error", "Topic must be 500 characters or fewer")
    brand = None
    if body.brand_id:
        b = db.scalar(select(Brand).where(Brand.id == body.brand_id, Brand.workspace_id == m.workspace_id))
        if not b:
            raise ApiError(404, "not_found", "Brand not found")
        prof = db.scalar(select(BrandKnowledgeProfile).where(BrandKnowledgeProfile.brand_id == b.id))
        d = (prof.data if prof else {}) or {}
        brand = {"name": b.name, **{k: d.get(k) for k in ("business_description", "industry", "target_audience", "brand_positioning", "tone_of_voice", "content_themes") if d.get(k)}}
    live = body.live and agent.id in LIVE_AGENTS
    st = get_settings()
    headlines = news_svc.headlines(f"{body.topic} {brand['name'] if brand else ''}", country=st.news_country, lang=st.news_lang) if live else []
    out, usage, used = run_structured_usage(
        db, workspace_id=m.workspace_id, user_id=user.id, feature=f"agent.{agent.id}", schema=agent.schema, system=agent.system,
        prompt=build_prompt(agent.task, topic=body.topic, platform=body.platform, tone=body.tone, brand=brand, instructions=body.instructions, custom=agent.id == "custom", news=headlines, grounded=live), max_tokens=agent.max_tokens, tier=agent.tier if body.use_paid is None else ("paid" if body.use_paid else "free"), grounded=live,
    )
    result = clean(out.model_dump(), allow_emoji=wants_emoji(body.topic, body.instructions, body.tone))  # no emojis or em dashes unless the user asked
    resp = {"agent": agent.id, "result": result, "ai_generated": True, "model": usage.model, "key_used": used}
    if live:
        seen, sources = set(), []
        for src in [*usage.sources, *({"title": h["title"], "url": h["url"], "source": h["source"]} for h in headlines)]:
            if src["url"] and src["url"] not in seen:
                seen.add(src["url"])
                sources.append(src)
        resp["live"] = {"grounded": usage.grounded, "news": len(headlines), "sources": sources[:10]}
    return resp


TASKS = {
    "research": "For each competitor, write a research brief: what they appear to offer, who they target, how they position themselves, their tone, and the content angles they seem to use.",
    "compare": "Compare my brand with each competitor side by side: positioning, offer, audience, tone and content approach. Finish with a short 'where we differ' list.",
    "outperform": "Give me a practical plan to outperform these competitors on social media: gaps they leave open, 5 angles to own, content formats to lean on, and a first-30-days action list.",
}


class CompIn(BaseModel):
    brand_id: uuid.UUID
    competitor_ids: list[uuid.UUID] = []  # empty = all of the brand's competitors


@router.post("/competitors/{mode}")
def competitor_ai(mode: Literal["research", "compare", "outperform"], body: CompIn, m: WorkspaceMember = Depends(use), user: User = Depends(current_user), db: Db = Depends(get_db)):
    """Grounded only in what the user stored plus each competitor's public website text; no invented numbers."""
    b = db.scalar(select(Brand).where(Brand.id == body.brand_id, Brand.workspace_id == m.workspace_id))
    if not b:
        raise ApiError(404, "not_found", "Brand not found")
    q = select(Competitor).where(Competitor.brand_id == b.id, Competitor.workspace_id == m.workspace_id).limit(5)
    if body.competitor_ids:
        q = q.where(Competitor.id.in_(body.competitor_ids))
    comps = db.scalars(q).all()
    if not comps:
        raise ApiError(422, "no_competitors", "Add at least one competitor to this brand first")
    prof = db.scalar(select(BrandKnowledgeProfile).where(BrandKnowledgeProfile.brand_id == b.id))
    mine = {k: v for k, v in ((prof.data if prof else {}) or {}).items() if v and k in ("business_description", "industry", "target_audience", "brand_positioning", "tone_of_voice", "content_themes")}
    parts = [TASKS[mode], f"MY BRAND: {b.name}. {b.description}\n{mine}"]
    for c in comps:
        site = ""
        if c.website:
            try:  # ponytail: sequential crawl (a few seconds per site); fine for <=5 competitors
                pages, _ = web.crawl(c.website, max_pages=2, text_limit=2500)
                site = "\n".join(f"{p.title}: {p.text}" for p in pages if p.text)[:5000]
            except Exception:
                site = ""
        handles = ", ".join(f"{p.platform} {p.handle}" for p in c.profiles)
        parts.append(f"COMPETITOR: {c.name}\nIndustry: {c.industry}\nNotes: {c.description}\nSocial profiles: {handles or 'none'}\nWebsite text: {site or 'not available'}")
    parts.append("Use only the information above. Where it is missing, say so instead of guessing. Plain text with short headings, no markdown tables.")
    out, usage, used = run_structured_usage(db, workspace_id=m.workspace_id, user_id=user.id, feature=f"competitors.{mode}", schema=CustomOut, system=_RULES,
                                            prompt="\n\n".join(parts), max_tokens=3500, tier="free")
    return {"mode": mode, "text": clean(out.text), "model": usage.model, "key_used": used, "competitors": [c.name for c in comps]}
