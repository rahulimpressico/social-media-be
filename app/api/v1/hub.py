"""What ties the modules together: cross-module links, idea/reference conversions, brand guidelines and the daily dashboard."""
import re
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, StringConstraints, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session as Db

from app.api.deps import audit, current_user, membership
from app.api.v1 import calendar as cal_api
from app.api.v1.modules import _url
from app.db.session import get_db
from app.models import Brand, BrandGuideline, Calendar, CalendarEntry, Campaign, ContentIdea, MediaAsset, ModuleRelationship, ReferenceItem, ResearchItem, Strategy, Task, User, WorkNote, WorkspaceMember
from app.schemas import Out
from app.services import links as L
from app.services.errors import ApiError

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["hub"])
view = membership("workspace.view")
write = membership("research.write")
manage = membership("brands.manage")
Type = Literal[tuple(L.KINDS)]  # type: ignore[valid-type]


# ---------------- links ----------------
@router.get("/links")
def get_links(type: Type, id: uuid.UUID, m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    L._get(db, m.workspace_id, type, id, m)
    return L.linked(db, m.workspace_id, type, id, m)


@router.get("/links/search")
def search_links(type: Type, q: str = Query("", max_length=100), m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    return L.titles(db, m.workspace_id, type, q, m=m)


class LinkIn(BaseModel):
    a_type: Type
    a_id: uuid.UUID
    b_type: Type
    b_id: uuid.UUID


@router.post("/links", status_code=201)
def add_link(body: LinkIn, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    L.link(db, m.workspace_id, (body.a_type, body.a_id), (body.b_type, body.b_id), user, m)
    return L.linked(db, m.workspace_id, body.a_type, body.a_id, m)


@router.delete("/links/{link_id}", status_code=204)
def remove_link(link_id: uuid.UUID, m: WorkspaceMember = Depends(write), db: Db = Depends(get_db)):
    r = db.get(ModuleRelationship, link_id)
    if not r or r.workspace_id != m.workspace_id:
        raise ApiError(404, "not_found", "Link not found")
    db.delete(r)


# ---------------- conversions: reference -> idea -> calendar post ----------------
@router.post("/references/{rid}/to-idea", status_code=201)
def reference_to_idea(rid: uuid.UUID, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    r = L._get(db, m.workspace_id, "reference", rid, m)
    plat = r.platform if r.platform in ("instagram", "facebook", "linkedin", "youtube", "tiktok") else "other"
    idea = ContentIdea(workspace_id=m.workspace_id, created_by=user.id, title=r.title, description=r.description, platform=plat, creative_instructions=r.observations[:4000], tags=list(r.tags), brand_id=r.brand_id)
    db.add(idea)
    db.flush()
    L.link(db, m.workspace_id, ("reference", r.id), ("idea", idea.id), user)
    audit(db, "idea.from_reference", user, m.workspace_id, reference=str(r.id), idea=str(idea.id))
    return {"id": idea.id, "title": idea.title, "href": f"/ideas?open={idea.id}"}


class ToCalendar(BaseModel):
    calendar_id: uuid.UUID
    planned_date: date


@router.post("/ideas/{iid}/to-calendar", status_code=201)
def idea_to_calendar(iid: uuid.UUID, body: ToCalendar, m: WorkspaceMember = Depends(membership("calendar.write")), user: User = Depends(current_user), db: Db = Depends(get_db)):
    idea = L._get(db, m.workspace_id, "idea", iid, m)
    cal = cal_api._cal(db, m, body.calendar_id)
    ptype = idea.format if idea.format in ("reel", "carousel", "image", "story", "video", "text") else "image"
    plat = idea.platform if idea.platform in ("instagram", "facebook", "linkedin", "youtube", "tiktok", "x", "pinterest") else "other"
    entry = cal_api._new_entry(db, cal, user, {"planned_date": body.planned_date, "post_type": ptype, "platforms": [plat], "hook": idea.hook or idea.title, "description": idea.description,
                                               "creative_direction": idea.creative_instructions, "hashtags": " ".join(f"#{t}" for t in idea.tags)[:1000], "objective": f"Pillar: {idea.pillar}"[:500] if idea.pillar else "", "status": "draft"})
    L.link(db, m.workspace_id, ("idea", idea.id), ("entry", entry.id), user)
    for x in L.linked(db, m.workspace_id, "idea", idea.id):  # the post inherits the idea's references, strategies and campaigns: no re-linking by hand
        if x["type"] in ("reference", "strategy", "campaign"):
            L.link(db, m.workspace_id, ("entry", entry.id), (x["type"], x["id"]), user)
    idea.status = "planned"
    cal_api._event(db, cal, user, "post_created", f"P-{entry.seq:03d} from idea: {idea.title}")
    return {"entry_id": entry.id, "calendar_id": cal.id, "post_code": f"P-{entry.seq:03d}", "href": f"/calendar/{cal.id}"}


# ---------------- brand guidelines (manual brand kit; profile fields already live on the brand profile) ----------------
class GLink(BaseModel):
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    url: str

    @field_validator("url")
    @classmethod
    def _u(cls, v):
        return _url(v)


class GuidelinesIn(BaseModel):
    guidelines: Annotated[str, StringConstraints(max_length=10000)] = ""
    color_palette: list[Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$")]] = []
    marketing_goals: Annotated[str, StringConstraints(max_length=4000)] = ""
    important_links: list[GLink] = []
    logo_media_id: uuid.UUID | None = None
    visual_media_ids: list[uuid.UUID] = []

    @field_validator("color_palette")
    @classmethod
    def _c(cls, v):
        if len(v) > 12:
            raise ValueError("Up to 12 colours")
        return [c.lower() for c in v]

    @field_validator("important_links", "visual_media_ids")
    @classmethod
    def _n(cls, v):
        if len(v) > 20:
            raise ValueError("Up to 20 items")
        return v


class GuidelinesOut(Out):
    guidelines: str = ""
    color_palette: list[str] = []
    marketing_goals: str = ""
    important_links: list[GLink] = []
    logo_media_id: uuid.UUID | None = None
    visual_media_ids: list[uuid.UUID] = []


def _brand(db: Db, wid: uuid.UUID, bid: uuid.UUID) -> Brand:
    b = db.get(Brand, bid)
    if not b or b.workspace_id != wid:
        raise ApiError(404, "not_found", "Brand not found")
    return b


@router.get("/brands/{brand_id}/guidelines", response_model=GuidelinesOut)
def get_guidelines(brand_id: uuid.UUID, m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    _brand(db, m.workspace_id, brand_id)
    return db.scalar(select(BrandGuideline).where(BrandGuideline.brand_id == brand_id)) or GuidelinesOut()


@router.put("/brands/{brand_id}/guidelines", response_model=GuidelinesOut)
def put_guidelines(brand_id: uuid.UUID, body: GuidelinesIn, m: WorkspaceMember = Depends(manage), user: User = Depends(current_user), db: Db = Depends(get_db)):
    _brand(db, m.workspace_id, brand_id)
    ids = ([body.logo_media_id] if body.logo_media_id else []) + body.visual_media_ids
    if ids and db.scalar(select(func.count()).select_from(MediaAsset).where(MediaAsset.id.in_(ids), MediaAsset.workspace_id == m.workspace_id)) != len(set(ids)):
        raise ApiError(404, "not_found", "Media item not found")
    g = db.scalar(select(BrandGuideline).where(BrandGuideline.brand_id == brand_id))
    data = body.model_dump(mode="json")
    if not g:
        g = BrandGuideline(workspace_id=m.workspace_id, brand_id=brand_id)
        db.add(g)
    for k, v in data.items():
        setattr(g, k, v)
    db.flush()
    audit(db, "brand.guidelines_updated", user, m.workspace_id, brand=str(brand_id))
    return g


# ---------------- daily workspace ----------------
def _row(rtype: str, o, **meta) -> dict:
    k = L.KINDS[rtype]
    return {"id": o.id, "type": rtype, "title": k.title(o), "href": k.href(o), **meta}


@router.get("/daily")
def daily(m: WorkspaceMember = Depends(view), user: User = Depends(current_user), db: Db = Depends(get_db)):
    wid, today = m.workspace_id, date.today()
    now = datetime.now(UTC)
    mine_open = [Task.workspace_id == wid, Task.assignee_id == user.id, Task.status != "completed"]
    tasks = lambda *c, n=10: db.scalars(select(Task).where(*mine_open, *c).order_by(Task.due_date.is_(None), Task.due_date, Task.created_at).limit(n)).all()  # noqa: E731
    t_meta = lambda t: {"due_date": t.due_date, "priority": t.priority, "status": t.status}  # noqa: E731
    visible_note = or_(WorkNote.note_type != "personal", WorkNote.created_by == user.id)
    upcoming = db.execute(select(CalendarEntry, Calendar.name).join(Calendar, Calendar.id == CalendarEntry.calendar_id).where(
        CalendarEntry.workspace_id == wid, Calendar.status != "archived", CalendarEntry.planned_date >= today, CalendarEntry.planned_date <= today + timedelta(days=7), CalendarEntry.status != "done").order_by(CalendarEntry.planned_date, CalendarEntry.seq).limit(10)).all()
    pending = db.execute(select(CalendarEntry, Calendar.name).join(Calendar, Calendar.id == CalendarEntry.calendar_id).where(
        CalendarEntry.workspace_id == wid, Calendar.status != "archived", CalendarEntry.status == "in_review").order_by(CalendarEntry.planned_date).limit(10)).all()
    post = lambda e, n: _row("entry", e, planned_date=e.planned_date, calendar=n, status=e.status)  # noqa: E731
    camps = db.scalars(select(Campaign).where(Campaign.workspace_id == wid, Campaign.status == "active").order_by(Campaign.updated_at.desc()).limit(6)).all()
    return {
        "today_tasks": [_row("task", t, **t_meta(t)) for t in tasks(Task.due_date <= today)],
        "reminders": [_row("task", t, **t_meta(t)) for t in tasks(Task.reminder_at <= now, n=5)],
        "pending_tasks": [_row("task", t, **t_meta(t)) for t in tasks()],
        "overdue_count": db.scalar(select(func.count()).select_from(Task).where(*mine_open, Task.due_date < today)),
        "important_notes": [_row("note", n, category=n.category) for n in db.scalars(select(WorkNote).where(WorkNote.workspace_id == wid, WorkNote.pinned.is_(True), visible_note).order_by(WorkNote.updated_at.desc()).limit(8))],
        "pinned_references": [_row("reference", r, platform=r.platform, url=r.url) for r in db.scalars(select(ReferenceItem).where(ReferenceItem.workspace_id == wid, ReferenceItem.favourite.is_(True)).order_by(ReferenceItem.updated_at.desc()).limit(8))],
        "upcoming_posts": [post(e, n) for e, n in upcoming],
        "pending_approvals": [post(e, n) for e, n in pending],
        "new_ideas": [_row("idea", i, platform=i.platform, priority=i.priority) for i in db.scalars(select(ContentIdea).where(ContentIdea.workspace_id == wid, ContentIdea.status == "new").order_by(ContentIdea.created_at.desc()).limit(8))],
        "active_campaigns": [_row("campaign", c, end_date=c.end_date) for c in camps],
        "recent_research": [_row("research", r, kind=r.kind) for r in db.scalars(select(ResearchItem).where(ResearchItem.workspace_id == wid).order_by(ResearchItem.updated_at.desc()).limit(5))],
        "recent_strategies": [_row("strategy", s, status=s.status, version=s.version) for s in db.scalars(select(Strategy).where(Strategy.workspace_id == wid).order_by(Strategy.updated_at.desc()).limit(5))],
    }
