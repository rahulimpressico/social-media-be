"""Manual (non-AI) workspace modules: notes, references, strategies, ideas, tasks, campaigns, research.
One small CRUD factory keeps the seven modules consistent: same search / filter / sort / pagination / permissions / versioning."""
import uuid
from datetime import UTC, date, datetime
from typing import Annotated, Callable, Literal

from fastapi import APIRouter, Depends, File, Request, UploadFile
from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator
from sqlalchemy import Boolean, String, and_, cast, func, or_, select
from sqlalchemy.orm import Session as Db, object_session

from app.api.deps import audit, current_user, membership
from app.db.session import get_db
from app.models import Brand, Campaign, Competitor, ContentIdea, ItemVersion, MediaAsset, ReferenceItem, ResearchItem, Strategy, Task, User, WorkNote, WorkspaceMember
from app.schemas import Out
from app.services import links as L
from app.services import storage
from app.services.export import xlsx_response
from app.services.access import reports_scope
from app.services.errors import ApiError

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["modules"])
view = membership("workspace.view")
Str = lambda n, lo=0: Annotated[str, StringConstraints(strip_whitespace=True, min_length=lo, max_length=n)]  # noqa: E731
Tags = Annotated[list[str], Field(max_length=30)]
Platform = Literal["instagram", "facebook", "linkedin", "youtube", "tiktok", "x", "pinterest", "other"]
Format = Literal["reel", "carousel", "image", "story", "video", "text", "other"]
Priority = Literal["low", "medium", "high"]


# ---------------- the factory ----------------
def crud(*, path: str, etype: str, Model, In: type[BaseModel], Patch: type[BaseModel], Out_: type[BaseModel], mod: str, search: tuple[str, ...], filters: dict[str, str] | None = None,
         tag_col: bool = True, sorts: dict[str, str] | None = None, default_sort: str = "updated_at", versioned: tuple[str, ...] | None = None, extra_conds: Callable | None = None,
         scope: Callable | None = None, decorate: Callable | None = None, before_delete: Callable | None = None, on_save: Callable | None = None, title_attr: str = "title") -> None:
    view, create_p, edit_p, delete_p = (membership(f"{mod}.{a}") for a in ("view", "create", "edit", "delete"))
    filters = filters or {}
    sorts = {"updated_at": "updated_at", "created_at": "created_at", title_attr: title_attr, **(sorts or {})}
    has = lambda col: hasattr(Model, col)  # noqa: E731

    def visible(user: User):
        return [scope(user)] if scope else []

    def names(db: Db, objs: list) -> list[dict]:
        b = {x.id: x.name for x in db.scalars(select(Brand).where(Brand.id.in_({o.brand_id for o in objs if getattr(o, "brand_id", None)})))} if has("brand_id") and any(o.brand_id for o in objs) else {}
        c = {x.id: x.name for x in db.scalars(select(Competitor).where(Competitor.id.in_({o.competitor_id for o in objs if getattr(o, "competitor_id", None)})))} if has("competitor_id") and any(o.competitor_id for o in objs) else {}
        uids = {o.created_by for o in objs if o.created_by} | {o.assignee_id for o in objs if getattr(o, "assignee_id", None)}
        u = {x.id: x.full_name for x in db.scalars(select(User).where(User.id.in_(uids)))} if uids else {}
        return [{"brand_name": b.get(getattr(o, "brand_id", None), ""), "competitor_name": c.get(getattr(o, "competitor_id", None), ""), "author_name": u.get(o.created_by, ""), "assignee_name": u.get(getattr(o, "assignee_id", None), "")} for o in objs]

    def out(db: Db, objs: list) -> list:
        extras = names(db, objs)
        if decorate:
            extras = [{**e, **d} for e, d in zip(extras, decorate(db, objs))]
        return [Out_.model_validate(o).model_copy(update={k: v for k, v in e.items() if k in Out_.model_fields}) for o, e in zip(objs, extras)]

    def check_refs(db: Db, wid: uuid.UUID, data: dict) -> None:
        for col, M in (("brand_id", Brand), ("competitor_id", Competitor), ("media_id", MediaAsset)):
            v = data.get(col)
            if v:
                o = db.get(M, v)
                if not o or o.workspace_id != wid:
                    raise ApiError(404, "not_found", f"{col.split('_')[0].title()} not found")
        if data.get("assignee_id") and not db.scalar(select(WorkspaceMember.id).where(WorkspaceMember.workspace_id == wid, WorkspaceMember.user_id == data["assignee_id"])):
            raise ApiError(422, "validation_error", "Assignee must be a workspace member")

    def seen(db: Db, m: WorkspaceMember, user: User) -> list:
        """Row-level access: restricted members only see their clients' records; without tasks.assign you only see your own tasks."""
        c = []
        if m.scope is not None and has("brand_id"):
            c.append(or_(Model.brand_id.in_(m.scope), and_(Model.brand_id.is_(None), Model.created_by == user.id)))
        if Model is Task and "tasks.assign" not in m.perms:
            c.append(or_(Task.assignee_id == user.id, Task.created_by == user.id))
        return c

    def can_assign(db: Db, m: WorkspaceMember, data: dict) -> None:
        a = data.get("assignee_id")
        if a and has("assignee_id") and a != m.user_id:
            team = reports_scope(db, m)
            if "tasks.assign" not in m.perms or (team is not None and a not in team):
                raise ApiError(403, "forbidden", "You can't assign work to that person")

    def get(db: Db, m: WorkspaceMember, user: User, oid: uuid.UUID):
        o = db.scalar(select(Model).where(Model.id == oid, Model.workspace_id == m.workspace_id, *visible(user), *seen(db, m, user)))
        if not o:
            raise ApiError(404, "not_found", "Not found")
        return o

    def parts(db: Db, qp, m: WorkspaceMember, user: User):
        conds = [Model.workspace_id == m.workspace_id, *visible(user), *seen(db, m, user)]
        q = qp.get("q", "").strip().lower().replace("%", "").replace("_", "")[:100]
        if q:
            conds.append(or_(*[func.lower(getattr(Model, c)).like(f"%{q}%") for c in search], *([func.lower(cast(Model.tags, String)).like(f"%{q}%")] if tag_col and has("tags") else [])))
        for param, col in filters.items():
            v = qp.get(param)
            if v not in (None, ""):
                column = getattr(Model, col)
                conds.append(column.is_(v == "true") if isinstance(column.type, Boolean) else column == (uuid.UUID(v) if col.endswith("_id") and _isuuid(v) else v))
        tag = qp.get("tag", "").strip().lower().replace('"', "")
        if tag and has("tags"):
            conds.append(cast(Model.tags, String).like(f'%"{tag}"%'))
        if extra_conds:
            conds += extra_conds(qp, user)
        col = getattr(Model, sorts.get(qp.get("sort", default_sort), sorts[default_sort]))
        return conds, (col.asc() if qp.get("order") == "asc" else col.desc())

    # registered before /{oid} so "export" is never parsed as an id
    @router.get(f"/{path}/export", name=f"export_{path}")
    def export(request: Request, m: WorkspaceMember = Depends(view), user: User = Depends(current_user), db: Db = Depends(get_db)):
        conds, order = parts(db, request.query_params, m, user)
        rows = db.scalars(select(Model).where(*conds).order_by(order, Model.id).limit(5000)).all()
        skip = {"id", "brand_id", "competitor_id", "media_id", "assignee_id", "file_size", "file_mime"}
        cols = [c for c in Out_.model_fields if c not in skip]
        data = [o.model_dump(mode="json") for o in out(db, list(rows))]
        return xlsx_response(f"{path}.xlsx", {path.replace("-", " ").title(): ([c.replace("_", " ").title() for c in cols], [[d.get(c) for c in cols] for d in data])})

    @router.get(f"/{path}", name=f"list_{path}")
    def list_(request: Request, m: WorkspaceMember = Depends(view), user: User = Depends(current_user), db: Db = Depends(get_db)):
        qp = request.query_params
        conds, order = parts(db, qp, m, user)
        page, size = max(_int(qp.get("page"), 1), 1), min(max(_int(qp.get("page_size"), 25), 1), 100)
        total = db.scalar(select(func.count()).select_from(Model).where(*conds))
        rows = db.scalars(select(Model).where(*conds).order_by(order, Model.id).limit(size).offset((page - 1) * size)).all()
        return {"total": total, "page": page, "page_size": size, "items": out(db, list(rows))}

    @router.post(f"/{path}", status_code=201, name=f"create_{path}")
    def create(body: In, m: WorkspaceMember = Depends(create_p), user: User = Depends(current_user), db: Db = Depends(get_db)):  # type: ignore[valid-type]
        data = body.model_dump()
        can_assign(db, m, data)
        check_refs(db, m.workspace_id, data)
        if m.scope is not None and data.get("brand_id") not in m.scope and has("brand_id") and data.get("brand_id"):
            raise ApiError(404, "not_found", "Brand not found")
        if "tags" in data:
            data["tags"] = L.clean_tags(data["tags"])
        o = Model(workspace_id=m.workspace_id, created_by=user.id, **data)
        if versioned:
            o.version = 1
        db.add(o)
        db.flush()
        if versioned:
            L.record_version(db, m.workspace_id, etype, o, versioned, user)
        if on_save:
            on_save(o, data, None)
        audit(db, f"{etype}.created", user, m.workspace_id, id=str(o.id))
        return out(db, [o])[0]

    @router.get(f"/{path}/{{oid}}", name=f"get_{path}")
    def read(oid: uuid.UUID, m: WorkspaceMember = Depends(view), user: User = Depends(current_user), db: Db = Depends(get_db)):
        return out(db, [get(db, m, user, oid)])[0]

    def apply(db: Db, m: WorkspaceMember, user: User, o, data: dict):
        can_assign(db, m, data)
        check_refs(db, m.workspace_id, data)
        if m.scope is not None and has("brand_id") and data.get("brand_id") and data["brand_id"] not in m.scope:
            raise ApiError(404, "not_found", "Brand not found")
        if "tags" in data and data["tags"] is not None:
            data["tags"] = L.clean_tags(data["tags"])
        changed = False
        for k, v in data.items():
            if v is None and not Model.__table__.c[k].nullable:
                continue
            if getattr(o, k) != v:
                setattr(o, k, v)
                changed = changed or (versioned is not None and k in versioned)
        if on_save:
            on_save(o, data, True)
        if versioned and changed:
            o.version += 1
            db.flush()
            L.record_version(db, m.workspace_id, etype, o, versioned, user)
        return o

    @router.patch(f"/{path}/{{oid}}", name=f"update_{path}")
    def update(oid: uuid.UUID, body: Patch, m: WorkspaceMember = Depends(edit_p), user: User = Depends(current_user), db: Db = Depends(get_db)):  # type: ignore[valid-type]
        o = apply(db, m, user, get(db, m, user, oid), body.model_dump(exclude_unset=True))
        db.flush()
        return out(db, [o])[0]

    @router.delete(f"/{path}/{{oid}}", status_code=204, name=f"delete_{path}")
    def delete(oid: uuid.UUID, m: WorkspaceMember = Depends(delete_p), user: User = Depends(current_user), db: Db = Depends(get_db)):
        o = get(db, m, user, oid)
        if before_delete:
            before_delete(o)
        L.purge(db, etype, o.id)
        for v in db.scalars(select(ItemVersion).where(ItemVersion.entity_type == etype, ItemVersion.entity_id == o.id)):
            db.delete(v)
        audit(db, f"{etype}.deleted", user, m.workspace_id, id=str(o.id))
        db.delete(o)

    if versioned:
        @router.get(f"/{path}/{{oid}}/versions", name=f"versions_{path}")
        def history(oid: uuid.UUID, m: WorkspaceMember = Depends(view), user: User = Depends(current_user), db: Db = Depends(get_db)):
            get(db, m, user, oid)
            return L.versions(db, m.workspace_id, etype, oid)

        @router.post(f"/{path}/{{oid}}/versions/{{vid}}/restore", name=f"restore_{path}")
        def restore(oid: uuid.UUID, vid: uuid.UUID, m: WorkspaceMember = Depends(edit_p), user: User = Depends(current_user), db: Db = Depends(get_db)):
            o = get(db, m, user, oid)
            v = db.get(ItemVersion, vid)
            if not v or v.entity_id != o.id or v.workspace_id != m.workspace_id:
                raise ApiError(404, "not_found", "Version not found")
            apply(db, m, user, o, Patch.model_validate(v.snapshot).model_dump(exclude_unset=True))
            db.flush()
            return out(db, [o])[0]


def _int(v, d):
    try:
        return int(v)
    except (TypeError, ValueError):
        return d


def _isuuid(v: str) -> bool:
    try:
        uuid.UUID(v)
        return True
    except ValueError:
        return False


# ---------------- schemas ----------------
class _Out(Out):
    id: uuid.UUID
    created_at: datetime
    updated_at: datetime
    brand_name: str = ""
    competitor_name: str = ""
    author_name: str = ""


# notes
NoteType = Literal["personal", "brand", "competitor", "meeting", "research", "client_feedback"]


class NoteIn(BaseModel):
    title: Str(200, 1)
    body: Str(20000) = ""
    note_type: NoteType = "personal"
    category: Str(60) = ""
    tags: Tags = []
    pinned: bool = False
    favourite: bool = False
    brand_id: uuid.UUID | None = None
    competitor_id: uuid.UUID | None = None


class NotePatch(BaseModel):
    title: Str(200, 1) | None = None
    body: Str(20000) | None = None
    note_type: NoteType | None = None
    category: Str(60) | None = None
    tags: Tags | None = None
    pinned: bool | None = None
    favourite: bool | None = None
    brand_id: uuid.UUID | None = None
    competitor_id: uuid.UUID | None = None


class NoteOut(_Out):
    title: str
    body: str
    note_type: str
    category: str
    tags: list[str]
    pinned: bool
    favourite: bool
    brand_id: uuid.UUID | None
    competitor_id: uuid.UUID | None


# references
RefPlatform = Literal["instagram", "facebook", "linkedin", "youtube", "tiktok", "website", "article", "image", "design", "other"]


def _url(v: str) -> str:
    from app.api.v1.notes import clean_url

    return clean_url(v) if v else ""


class RefIn(BaseModel):
    title: Str(200, 1)
    url: Str(1000) = ""
    platform: RefPlatform = "other"
    description: Str(4000) = ""
    observations: Str(8000) = ""
    category: Str(60) = ""
    tags: Tags = []
    favourite: bool = False
    brand_id: uuid.UUID | None = None
    competitor_id: uuid.UUID | None = None
    media_id: uuid.UUID | None = None

    @field_validator("url")
    @classmethod
    def _chk(cls, v):
        return _url(v)

    @model_validator(mode="after")
    def _need_one(self):
        if not (self.url or self.media_id):
            raise ValueError("Add a link or attach an image")
        return self


class RefPatch(BaseModel):
    title: Str(200, 1) | None = None
    url: Str(1000) | None = None
    platform: RefPlatform | None = None
    description: Str(4000) | None = None
    observations: Str(8000) | None = None
    category: Str(60) | None = None
    tags: Tags | None = None
    favourite: bool | None = None
    brand_id: uuid.UUID | None = None
    competitor_id: uuid.UUID | None = None
    media_id: uuid.UUID | None = None

    @field_validator("url")
    @classmethod
    def _chk(cls, v):
        return _url(v) if v is not None else v


class RefOut(_Out):
    title: str
    url: str
    platform: str
    description: str
    observations: str
    category: str
    tags: list[str]
    favourite: bool
    brand_id: uuid.UUID | None
    competitor_id: uuid.UUID | None
    media_id: uuid.UUID | None


# strategies
StratType = Literal["brand", "social", "competitor", "monthly", "campaign", "platform"]
StratStatus = Literal["draft", "active", "completed", "archived"]


class Goal(BaseModel):
    metric: Str(120, 1)
    target: Str(120) = ""


class StrategyIn(BaseModel):
    strategy_type: StratType = "social"
    name: Str(200, 1)
    objective: Str(1000) = ""
    description: Str(8000) = ""
    target_audience: Str(2000) = ""
    positioning: Str(2000) = ""
    pillars: Annotated[list[Str(120, 1)], Field(max_length=12)] = []
    platforms: list[Platform] = []
    goals: Annotated[list[Goal], Field(max_length=20)] = []
    start_date: date | None = None
    end_date: date | None = None
    action_plan: Str(8000) = ""
    notes: Str(8000) = ""
    status: StratStatus = "draft"
    brand_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _dates(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("End date must be on or after the start date")
        return self


class StrategyPatch(BaseModel):
    strategy_type: StratType | None = None
    name: Str(200, 1) | None = None
    objective: Str(1000) | None = None
    description: Str(8000) | None = None
    target_audience: Str(2000) | None = None
    positioning: Str(2000) | None = None
    pillars: Annotated[list[Str(120, 1)], Field(max_length=12)] | None = None
    platforms: list[Platform] | None = None
    goals: Annotated[list[Goal], Field(max_length=20)] | None = None
    start_date: date | None = None
    end_date: date | None = None
    action_plan: Str(8000) | None = None
    notes: Str(8000) | None = None
    status: StratStatus | None = None
    brand_id: uuid.UUID | None = None


class StrategyOut(_Out):
    strategy_type: str
    name: str
    objective: str
    description: str
    target_audience: str
    positioning: str
    pillars: list[str]
    platforms: list[str]
    goals: list[Goal]
    start_date: date | None
    end_date: date | None
    action_plan: str
    notes: str
    status: str
    brand_id: uuid.UUID | None
    version: int


STRATEGY_FIELDS = ("strategy_type", "name", "objective", "description", "target_audience", "positioning", "pillars", "platforms", "goals", "start_date", "end_date", "action_plan", "notes", "status", "brand_id")


# ideas
IdeaStatus = Literal["new", "shortlisted", "planned", "used", "rejected"]


class IdeaIn(BaseModel):
    title: Str(200, 1)
    description: Str(4000) = ""
    platform: Platform = "other"
    format: Format = "image"
    pillar: Str(120) = ""
    hook: Str(300) = ""
    creative_instructions: Str(4000) = ""
    priority: Priority = "medium"
    tags: Tags = []
    status: IdeaStatus = "new"
    brand_id: uuid.UUID | None = None


class IdeaPatch(BaseModel):
    title: Str(200, 1) | None = None
    description: Str(4000) | None = None
    platform: Platform | None = None
    format: Format | None = None
    pillar: Str(120) | None = None
    hook: Str(300) | None = None
    creative_instructions: Str(4000) | None = None
    priority: Priority | None = None
    tags: Tags | None = None
    status: IdeaStatus | None = None
    brand_id: uuid.UUID | None = None


class IdeaOut(_Out):
    title: str
    description: str
    platform: str
    format: str
    pillar: str
    hook: str
    creative_instructions: str
    priority: str
    tags: list[str]
    status: str
    brand_id: uuid.UUID | None


# tasks
TaskStatus = Literal["pending", "in_progress", "completed"]


class TaskIn(BaseModel):
    title: Str(200, 1)
    description: Str(4000) = ""
    assignee_id: uuid.UUID | None = None
    due_date: date | None = None
    priority: Priority = "medium"
    category: Str(60) = ""
    status: TaskStatus = "pending"
    reminder_at: datetime | None = None
    brand_id: uuid.UUID | None = None


class TaskPatch(BaseModel):
    title: Str(200, 1) | None = None
    description: Str(4000) | None = None
    assignee_id: uuid.UUID | None = None
    due_date: date | None = None
    priority: Priority | None = None
    category: Str(60) | None = None
    status: TaskStatus | None = None
    reminder_at: datetime | None = None
    brand_id: uuid.UUID | None = None


class TaskOut(_Out):
    title: str
    description: str
    assignee_id: uuid.UUID | None
    assignee_name: str = ""
    due_date: date | None
    priority: str
    category: str
    status: str
    reminder_at: datetime | None
    completed_at: datetime | None
    brand_id: uuid.UUID | None


# campaigns
CampStatus = Literal["planning", "active", "paused", "completed"]


class CampaignIn(BaseModel):
    name: Str(200, 1)
    brand_id: uuid.UUID | None = None
    objective: Str(1000) = ""
    description: Str(8000) = ""
    target_audience: Str(2000) = ""
    start_date: date | None = None
    end_date: date | None = None
    budget_notes: Str(2000) = ""
    platforms: list[Platform] = []
    status: CampStatus = "planning"

    @model_validator(mode="after")
    def _dates(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("End date must be on or after the start date")
        return self


class CampaignPatch(BaseModel):
    name: Str(200, 1) | None = None
    brand_id: uuid.UUID | None = None
    objective: Str(1000) | None = None
    description: Str(8000) | None = None
    target_audience: Str(2000) | None = None
    start_date: date | None = None
    end_date: date | None = None
    budget_notes: Str(2000) | None = None
    platforms: list[Platform] | None = None
    status: CampStatus | None = None


class CampaignOut(_Out):
    name: str
    brand_id: uuid.UUID | None
    objective: str
    description: str
    target_audience: str
    start_date: date | None
    end_date: date | None
    budget_notes: str
    platforms: list[str]
    status: str
    version: int
    tasks_total: int = 0
    tasks_done: int = 0
    posts: int = 0


CAMPAIGN_FIELDS = ("name", "brand_id", "objective", "description", "target_audience", "start_date", "end_date", "budget_notes", "platforms", "status")


# research
ResKind = Literal["report", "competitor_observation", "industry", "article", "document"]


class ResearchIn(BaseModel):
    title: Str(200, 1)
    kind: ResKind = "report"
    summary: Str(20000) = ""
    observations: Str(8000) = ""
    category: Str(60) = ""
    tags: Tags = []
    source_urls: Annotated[list[Str(1000, 1)], Field(max_length=20)] = []
    brand_id: uuid.UUID | None = None
    competitor_id: uuid.UUID | None = None

    @field_validator("source_urls")
    @classmethod
    def _urls(cls, v):
        return [_url(u) for u in v]


class ResearchPatch(BaseModel):
    title: Str(200, 1) | None = None
    kind: ResKind | None = None
    summary: Str(20000) | None = None
    observations: Str(8000) | None = None
    category: Str(60) | None = None
    tags: Tags | None = None
    source_urls: Annotated[list[Str(1000, 1)], Field(max_length=20)] | None = None
    brand_id: uuid.UUID | None = None
    competitor_id: uuid.UUID | None = None

    @field_validator("source_urls")
    @classmethod
    def _urls(cls, v):
        return [_url(u) for u in v] if v is not None else v


class ResearchOut(_Out):
    title: str
    kind: str
    summary: str
    observations: str
    category: str
    tags: list[str]
    source_urls: list[str]
    brand_id: uuid.UUID | None
    competitor_id: uuid.UUID | None
    file_name: str
    file_mime: str
    file_size: int
    version: int


RESEARCH_FIELDS = ("title", "kind", "summary", "observations", "category", "tags", "source_urls", "brand_id", "competitor_id")


# ---------------- registration ----------------
def _personal_only(user: User):
    return or_(WorkNote.note_type != "personal", WorkNote.created_by == user.id)  # personal notes are private to their author


crud(path="work-notes", etype="note", Model=WorkNote, In=NoteIn, Patch=NotePatch, Out_=NoteOut, mod="research", search=("title", "body", "category"),
     filters={"note_type": "note_type", "category": "category", "pinned": "pinned", "favourite": "favourite", "brand_id": "brand_id", "competitor_id": "competitor_id"}, scope=_personal_only)
crud(path="references", etype="reference", Model=ReferenceItem, In=RefIn, Patch=RefPatch, Out_=RefOut, mod="research", search=("title", "url", "description", "observations", "category"),
     filters={"platform": "platform", "category": "category", "favourite": "favourite", "brand_id": "brand_id", "competitor_id": "competitor_id"})
crud(path="strategies", etype="strategy", Model=Strategy, In=StrategyIn, Patch=StrategyPatch, Out_=StrategyOut, mod="campaigns", search=("name", "objective", "description"),
     filters={"strategy_type": "strategy_type", "status": "status", "brand_id": "brand_id"}, title_attr="name", versioned=STRATEGY_FIELDS)
crud(path="ideas", etype="idea", Model=ContentIdea, In=IdeaIn, Patch=IdeaPatch, Out_=IdeaOut, mod="content", search=("title", "description", "hook", "pillar"),
     filters={"status": "status", "platform": "platform", "format": "format", "priority": "priority", "pillar": "pillar", "brand_id": "brand_id"})


def _task_conds(qp, user: User):
    out, today = [], date.today()
    a = qp.get("assignee")
    if a == "me":
        out.append(Task.assignee_id == user.id)
    elif a == "none":
        out.append(Task.assignee_id.is_(None))
    elif a and _isuuid(a):
        out.append(Task.assignee_id == uuid.UUID(a))
    due = qp.get("due")
    if due == "overdue":
        out += [Task.due_date < today, Task.status != "completed"]
    elif due == "today":
        out.append(Task.due_date == today)
    elif due == "upcoming":
        out.append(Task.due_date > today)
    elif due == "none":
        out.append(Task.due_date.is_(None))
    if qp.get("open") == "true":
        out.append(Task.status != "completed")
    return out


def _task_save(t: Task, data: dict, _existing):
    if "status" in data:
        t.completed_at = datetime.now(UTC) if t.status == "completed" else None


crud(path="tasks", etype="task", Model=Task, In=TaskIn, Patch=TaskPatch, Out_=TaskOut, mod="tasks", search=("title", "description", "category"), tag_col=False,
     filters={"status": "status", "priority": "priority", "category": "category", "brand_id": "brand_id"}, sorts={"due_date": "due_date", "priority": "priority"}, extra_conds=_task_conds, on_save=_task_save)


def _campaign_stats(db: Db, objs: list) -> list[dict]:
    out = []
    for c in objs:
        ls = L.linked(db, c.workspace_id, "campaign", c.id)
        ids = [x["id"] for x in ls if x["type"] == "task"]
        done = db.scalar(select(func.count()).select_from(Task).where(Task.id.in_(ids), Task.status == "completed")) if ids else 0
        out.append({"tasks_total": len(ids), "tasks_done": done or 0, "posts": sum(1 for x in ls if x["type"] == "entry")})
    return out


crud(path="campaigns", etype="campaign", Model=Campaign, In=CampaignIn, Patch=CampaignPatch, Out_=CampaignOut, mod="campaigns", search=("name", "objective", "description"), tag_col=False,
     filters={"status": "status", "brand_id": "brand_id"}, title_attr="name", versioned=CAMPAIGN_FIELDS, decorate=_campaign_stats)


def _drop_file(r: ResearchItem) -> None:
    if r.file_key:
        storage.delete(r.file_key, object_session(r))


crud(path="research", etype="research", Model=ResearchItem, In=ResearchIn, Patch=ResearchPatch, Out_=ResearchOut, mod="research", search=("title", "summary", "observations", "category"),
     filters={"kind": "kind", "category": "category", "brand_id": "brand_id", "competitor_id": "competitor_id"}, versioned=RESEARCH_FIELDS, before_delete=_drop_file)


# research files: PDF, DOCX, XLSX
@router.post("/research/{rid}/file", response_model=ResearchOut)
def upload_file(rid: uuid.UUID, file: UploadFile = File(...), m: WorkspaceMember = Depends(membership("research.create")), user: User = Depends(current_user), db: Db = Depends(get_db)):
    r = db.scalar(select(ResearchItem).where(ResearchItem.id == rid, ResearchItem.workspace_id == m.workspace_id))
    if not r:
        raise ApiError(404, "not_found", "Not found")
    name = (file.filename or "document").replace("\\", "/").split("/")[-1][:255]
    key, mime, size = storage.save_document(m.workspace_id, file.file, name, db)
    _drop_file(r)
    r.file_key, r.file_name, r.file_mime, r.file_size = key, name, mime, size
    audit(db, "research.file_uploaded", user, m.workspace_id, id=str(r.id), filename=name)
    return ResearchOut.model_validate(r)


@router.get("/research/{rid}/file")
def download_file(rid: uuid.UUID, m: WorkspaceMember = Depends(membership("research.view")), db: Db = Depends(get_db)):
    r = db.scalar(select(ResearchItem).where(ResearchItem.id == rid, ResearchItem.workspace_id == m.workspace_id))
    if not r or not r.file_key:
        raise ApiError(404, "not_found", "File not found")
    return storage.response(r.file_key, db, r.file_mime, filename=r.file_name, headers={"X-Content-Type-Options": "nosniff"})


@router.delete("/research/{rid}/file", status_code=204)
def remove_file(rid: uuid.UUID, m: WorkspaceMember = Depends(membership("research.create")), db: Db = Depends(get_db)):
    r = db.scalar(select(ResearchItem).where(ResearchItem.id == rid, ResearchItem.workspace_id == m.workspace_id))
    if not r:
        raise ApiError(404, "not_found", "Not found")
    _drop_file(r)
    r.file_key = r.file_name = r.file_mime = ""
    r.file_size = 0
