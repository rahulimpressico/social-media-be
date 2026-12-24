import uuid
from datetime import datetime
from urllib.parse import urlparse

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session as Db

from app.api.deps import audit, current_user, membership
from app.api.v1.brands import get_brand
from app.db.session import get_db
from app.models import Competitor, CompetitorPlatformProfile, User, WorkspaceMember
from app.schemas import Name, Out
from app.services.access import visible
from app.services.errors import ApiError
from app.services.profile_urls import normalize_website, parse_profile

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["competitors"])
view = membership("clients.view")
write = membership("research.write")


class ProfileOut(Out):
    id: uuid.UUID
    platform: str
    handle: str
    canonical_url: str


class CompetitorOut(Out):
    id: uuid.UUID
    brand_id: uuid.UUID
    name: str
    website: str
    industry: str
    description: str
    research_status: str
    last_researched_at: datetime | None
    profiles: list[ProfileOut]


class CompetitorIn(BaseModel):
    name: Name | None = None
    website: str = Field("", max_length=500)
    industry: str = Field("", max_length=120)
    description: str = Field("", max_length=2000)
    profiles: list[str] = Field(default_factory=list, max_length=12)  # URLs or @usernames


class CompetitorPatch(BaseModel):
    name: Name | None = None
    website: str | None = Field(None, max_length=500)
    industry: str | None = Field(None, max_length=120)
    description: str | None = Field(None, max_length=2000)


class ProfileIn(BaseModel):
    value: str = Field(max_length=500)


def _get(db: Db, m: WorkspaceMember, cid: uuid.UUID) -> Competitor:
    c = db.get(Competitor, cid)
    if not c or c.workspace_id != m.workspace_id or not visible(db, m, c):
        raise ApiError(404, "not_found", "Competitor not found")
    return c


def _add_profile(c: Competitor, raw: str) -> None:
    platform, handle, canon = parse_profile(raw)
    if any(p.platform == platform and p.canonical_url == canon for p in c.profiles):
        raise ApiError(409, "duplicate", f"{canon} is already added")
    c.profiles.append(CompetitorPlatformProfile(platform=platform, handle=handle, canonical_url=canon))


@router.get("/brands/{brand_id}/competitors", response_model=list[CompetitorOut])
def competitors(brand_id: uuid.UUID, m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    b = get_brand(db, m, brand_id)
    return db.scalars(select(Competitor).where(Competitor.brand_id == b.id).order_by(Competitor.name))


@router.post("/brands/{brand_id}/competitors", response_model=CompetitorOut, status_code=201)
def create(brand_id: uuid.UUID, body: CompetitorIn, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    b = get_brand(db, m, brand_id)
    website = normalize_website(body.website)
    parsed = [parse_profile(r) for r in body.profiles]  # validate everything before writing anything
    name = body.name or (parsed[0][1] if parsed else urlparse(website).hostname or "").removeprefix("www.")
    if not name:
        raise ApiError(422, "validation_error", "Give the competitor a name, a website or at least one profile")
    if db.scalar(select(Competitor.id).where(Competitor.brand_id == b.id, Competitor.name == name)):
        raise ApiError(409, "duplicate", f"A competitor named '{name}' already exists for this brand")
    c = Competitor(workspace_id=m.workspace_id, brand_id=b.id, name=name, website=website, industry=body.industry, description=body.description)
    db.add(c)
    for raw in body.profiles:
        _add_profile(c, raw)
    db.flush()
    audit(db, "competitor.created", user, m.workspace_id, name=name, brand=str(b.id))
    return c


@router.patch("/competitors/{competitor_id}", response_model=CompetitorOut)
def update(competitor_id: uuid.UUID, body: CompetitorPatch, m: WorkspaceMember = Depends(write), db: Db = Depends(get_db)):
    c = _get(db, m, competitor_id)
    d = body.model_dump(exclude_none=True)
    if "website" in d:
        d["website"] = normalize_website(d["website"])
    if "name" in d and d["name"] != c.name and db.scalar(select(Competitor.id).where(Competitor.brand_id == c.brand_id, Competitor.name == d["name"])):
        raise ApiError(409, "duplicate", "A competitor with that name already exists for this brand")
    for k, v in d.items():
        setattr(c, k, v)
    return c


@router.delete("/competitors/{competitor_id}", status_code=204)
def delete(competitor_id: uuid.UUID, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    c = _get(db, m, competitor_id)
    audit(db, "competitor.deleted", user, m.workspace_id, name=c.name)
    db.delete(c)  # TODO(phase 2): snapshots and posts cascade from here; add an explicit confirm for researched competitors


@router.post("/competitors/{competitor_id}/profiles", response_model=CompetitorOut, status_code=201)
def add_profile(competitor_id: uuid.UUID, body: ProfileIn, m: WorkspaceMember = Depends(write), db: Db = Depends(get_db)):
    c = _get(db, m, competitor_id)
    _add_profile(c, body.value)
    db.flush()  # assign the new profile's id before serializing
    return c


@router.delete("/competitors/{competitor_id}/profiles/{profile_id}", status_code=204)
def remove_profile(competitor_id: uuid.UUID, profile_id: uuid.UUID, m: WorkspaceMember = Depends(write), db: Db = Depends(get_db)):
    c = _get(db, m, competitor_id)
    p = next((p for p in c.profiles if p.id == profile_id), None)
    if not p:
        raise ApiError(404, "not_found", "Profile not found")
    c.profiles.remove(p)
