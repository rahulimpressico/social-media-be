import uuid
from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session as Db

from app.ai import run_structured
from app.ai.prompts import brand_profile as prompt
from app.ai.schemas import BrandProfileData
from app.api.deps import audit, current_user, membership
from app.db.session import get_db
from app.models import Brand, BrandKnowledgeProfile, Competitor, User, WorkspaceMember
from app.schemas import Name, Out
from app.services import web
from app.services.auth import now
from app.services.errors import ApiError
from app.services.profile_urls import normalize_website

router = APIRouter(prefix="/workspaces/{workspace_id}/brands", tags=["brands"])
view = membership("clients.view")
manage = membership("clients.edit")
research = membership("research.write")


class BrandIn(BaseModel):
    name: Name
    website: str = Field("", max_length=500)
    industry: str = Field("", max_length=120)
    description: str = Field("", max_length=2000)


class BrandPatch(BaseModel):
    name: Name | None = None
    website: str | None = Field(None, max_length=500)
    industry: str | None = Field(None, max_length=120)
    description: str | None = Field(None, max_length=2000)


class BrandOut(Out):
    id: uuid.UUID
    name: str
    website: str
    industry: str
    description: str
    competitor_count: int = 0
    profile_status: str = "empty"


def get_brand(db: Db, m: WorkspaceMember, brand_id: uuid.UUID) -> Brand:
    b = db.get(Brand, brand_id)
    if not b or b.workspace_id != m.workspace_id or (m.scope is not None and b.id not in m.scope):
        raise ApiError(404, "not_found", "Brand not found")
    return b


def _out(db: Db, b: Brand) -> BrandOut:
    n = db.scalar(select(func.count()).select_from(Competitor).where(Competitor.brand_id == b.id))
    st = db.scalar(select(BrandKnowledgeProfile.status).where(BrandKnowledgeProfile.brand_id == b.id)) or "empty"
    return BrandOut.model_validate(b).model_copy(update={"competitor_count": n, "profile_status": st})


@router.get("", response_model=list[BrandOut])
def brands(m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    return [_out(db, b) for b in db.scalars(select(Brand).where(Brand.workspace_id == m.workspace_id, *([Brand.id.in_(m.scope)] if m.scope is not None else [])).order_by(Brand.name))]


@router.post("", response_model=BrandOut, status_code=201)
def create_brand(body: BrandIn, m: WorkspaceMember = Depends(membership("clients.create")), user: User = Depends(current_user), db: Db = Depends(get_db)):
    if db.scalar(select(Brand.id).where(Brand.workspace_id == m.workspace_id, Brand.name == body.name)):
        raise ApiError(409, "duplicate", "A brand with that name already exists")
    b = Brand(workspace_id=m.workspace_id, name=body.name, website=normalize_website(body.website), industry=body.industry, description=body.description)
    db.add(b)
    db.flush()
    audit(db, "brand.created", user, m.workspace_id, name=b.name)
    return _out(db, b)


@router.get("/{brand_id}", response_model=BrandOut)
def one(brand_id: uuid.UUID, m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    return _out(db, get_brand(db, m, brand_id))


@router.patch("/{brand_id}", response_model=BrandOut)
def update(brand_id: uuid.UUID, body: BrandPatch, m: WorkspaceMember = Depends(manage), db: Db = Depends(get_db)):
    b = get_brand(db, m, brand_id)
    d = body.model_dump(exclude_none=True)
    if "website" in d:
        d["website"] = normalize_website(d["website"])
    if "name" in d and d["name"] != b.name and db.scalar(select(Brand.id).where(Brand.workspace_id == m.workspace_id, Brand.name == d["name"])):
        raise ApiError(409, "duplicate", "A brand with that name already exists")
    for k, v in d.items():
        setattr(b, k, v)
    return _out(db, b)


@router.delete("/{brand_id}", status_code=204)
def delete_brand(brand_id: uuid.UUID, m: WorkspaceMember = Depends(membership("clients.delete")), user: User = Depends(current_user), db: Db = Depends(get_db)):
    b = get_brand(db, m, brand_id)
    audit(db, "brand.deleted", user, m.workspace_id, name=b.name)
    db.delete(b)  # competitors and profile cascade


# ---- Brand Knowledge Profile ----
class ProfileOut(BaseModel):
    data: BrandProfileData
    edited_fields: list[str]
    sources: list[dict]
    status: str
    extracted_at: datetime | None
    skipped_urls: list[str] = []


def _profile(db: Db, b: Brand) -> BrandKnowledgeProfile:
    p = db.scalar(select(BrandKnowledgeProfile).where(BrandKnowledgeProfile.brand_id == b.id))
    if not p:
        p = BrandKnowledgeProfile(brand_id=b.id, workspace_id=b.workspace_id, data={}, edited_fields=[], sources=[])
        db.add(p)
        db.flush()
    return p


def _pout(p: BrandKnowledgeProfile, skipped: list[str] | None = None) -> ProfileOut:
    return ProfileOut(data=BrandProfileData(**p.data), edited_fields=p.edited_fields, sources=p.sources, status=p.status, extracted_at=p.extracted_at, skipped_urls=skipped or [])


@router.get("/{brand_id}/profile", response_model=ProfileOut)
def get_profile(brand_id: uuid.UUID, m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    return _pout(_profile(db, get_brand(db, m, brand_id)))


class ProfilePut(BaseModel):
    data: BrandProfileData


@router.put("/{brand_id}/profile", response_model=ProfileOut)
def save_profile(brand_id: uuid.UUID, body: ProfilePut, m: WorkspaceMember = Depends(research), user: User = Depends(current_user), db: Db = Depends(get_db)):
    """User edits win: every field that differs from the stored value becomes user-owned and survives re-extraction."""
    p = _profile(db, get_brand(db, m, brand_id))
    new, old = body.data.model_dump(), BrandProfileData(**p.data).model_dump()
    changed = [k for k in new if new[k] != old[k]]
    p.data, p.edited_fields = new, sorted(set(p.edited_fields) | set(changed))
    if changed:
        p.status = "edited"
        audit(db, "brand.profile_edited", user, m.workspace_id, brand=str(brand_id), fields=changed)
    return _pout(p)


@router.post("/{brand_id}/profile/extract", response_model=ProfileOut)
def extract_profile(brand_id: uuid.UUID, m: WorkspaceMember = Depends(research), user: User = Depends(current_user), db: Db = Depends(get_db)):
    """Crawls the brand's own website (robots.txt respected) and extracts a profile. Runs inline for now."""
    # ponytail: synchronous (~10-60s); moves onto the research job queue in Phase 2
    b = get_brand(db, m, brand_id)
    if not b.website:
        raise ApiError(422, "no_website", "Add a website to this brand first")
    try:
        pages, skipped = web.crawl(b.website)
    except web.FetchError as e:
        raise ApiError(422, "crawl_failed", f"Couldn't read the website: {e}")
    if not any(p.text for p in pages):
        raise ApiError(422, "crawl_failed", "The website has no readable text (it may be rendered by JavaScript)")
    out = run_structured(db, workspace_id=m.workspace_id, user_id=user.id, feature="brand_profile", schema=BrandProfileData,
                         system=prompt.SYSTEM, prompt=prompt.user_prompt(b.name, pages))
    p = _profile(db, b)
    merged = dict(p.data)
    for k, v in out.model_dump().items():
        if k not in p.edited_fields:  # never overwrite what the user wrote
            merged[k] = v
    p.data, p.sources, p.extracted_at = merged, [{"url": pg.url, "fetched_at": now().isoformat()} for pg in pages], now()
    p.status = "edited" if p.edited_fields else "extracted"
    audit(db, "brand.profile_extracted", user, m.workspace_id, brand=str(b.id), pages=len(pages))
    return _pout(p, skipped)
