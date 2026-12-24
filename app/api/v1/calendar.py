import io
import json
import re
import uuid
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, StringConstraints, field_validator
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session as Db

from app.api.deps import audit, current_user, membership
from app.db.session import get_db
from app.models import Brand, Calendar, CalendarEntry, CalendarEvent, MediaAsset, User, WorkspaceMember
from app.schemas import Out
from app.services import calendar_io as io_
from app.services.access import visible
from app.services.errors import ApiError

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["calendar"])
view = membership("calendar.view")
write = membership("calendar.write")
manage = membership("calendar.manage")

Platform = Literal[io_.PLATFORMS]  # type: ignore[valid-type]
PostType = Literal[io_.POST_TYPES]  # type: ignore[valid-type]
Status = Literal[io_.STATUSES]  # type: ignore[valid-type]
Text = lambda n: Annotated[str, StringConstraints(strip_whitespace=True, max_length=n)]  # noqa: E731
HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_BYTES, MAX_ROWS = 5_000_000, 3000


# ---------------- schemas ----------------
class Task(BaseModel):
    id: Annotated[str, StringConstraints(max_length=40)] = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    done: bool = False


class EntryIn(BaseModel):
    planned_date: date
    post_type: PostType = "image"
    platforms: list[Platform] = Field(min_length=1, max_length=8)
    platform_times: dict[str, str] = {}
    hook: Text(300) = ""
    description: Text(4000) = ""
    caption: Text(4000) = ""
    hashtags: Text(1000) = ""
    objective: Text(500) = ""
    creative_direction: Text(4000) = ""
    media_ids: list[uuid.UUID] = Field(default=[], max_length=20)
    tasks: list[Task] = Field(default=[], max_length=30)
    status: Status = "draft"

    @field_validator("platforms")
    @classmethod
    def _uniq(cls, v):
        return list(dict.fromkeys(v))

    def check(self) -> "EntryIn":
        if not (self.hook or self.description or self.caption):
            raise ApiError(422, "validation_error", "Add a hook, description or caption")
        bad = [p for p, t in self.platform_times.items() if p not in self.platforms or not HHMM.match(t)]
        if bad:
            raise ApiError(422, "validation_error", "Publishing times must be HH:MM and belong to a selected platform")
        return self


class EntryPatch(BaseModel):
    planned_date: date | None = None
    post_type: PostType | None = None
    platforms: list[Platform] | None = Field(None, min_length=1, max_length=8)
    platform_times: dict[str, str] | None = None
    hook: Text(300) | None = None
    description: Text(4000) | None = None
    caption: Text(4000) | None = None
    hashtags: Text(1000) | None = None
    objective: Text(500) | None = None
    creative_direction: Text(4000) | None = None
    media_ids: list[uuid.UUID] | None = Field(None, max_length=20)
    tasks: list[Task] | None = Field(None, max_length=30)
    status: Status | None = None


class EntryOut(Out):
    id: uuid.UUID
    calendar_id: uuid.UUID
    calendar_name: str = ""
    post_code: str
    planned_date: date
    day: str
    post_type: str
    platforms: list[str]
    platform_times: dict[str, str]
    hook: str
    description: str
    caption: str
    hashtags: str
    objective: str
    creative_direction: str
    media_ids: list[uuid.UUID]
    tasks: list[Task]
    status: str
    updated_at: datetime


class CalendarIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    brand_id: uuid.UUID | None = None
    description: Text(2000) = ""
    start_date: date | None = None
    end_date: date | None = None
    status: Literal["draft", "active", "archived"] = "draft"
    notes: Text(8000) = ""
    posting_rules: Text(4000) = ""
    requires_approval: bool = False


class CalendarPatch(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)] | None = None
    brand_id: uuid.UUID | None = None
    description: Text(2000) | None = None
    start_date: date | None = None
    end_date: date | None = None
    status: Literal["draft", "active", "archived"] | None = None
    notes: Text(8000) | None = None
    posting_rules: Text(4000) | None = None
    requires_approval: bool | None = None


# ---------------- helpers ----------------
def _cal(db: Db, m: WorkspaceMember, cid: uuid.UUID) -> Calendar:
    c = db.scalar(select(Calendar).where(Calendar.id == cid, Calendar.workspace_id == m.workspace_id))
    if not c or (m.scope is not None and c.brand_id not in m.scope and c.created_by != m.user_id):  # out-of-scope client: indistinguishable from missing
        raise ApiError(404, "not_found", "Calendar not found")
    return c


def _entry(db: Db, m: WorkspaceMember, eid: uuid.UUID) -> CalendarEntry:
    e = db.scalar(select(CalendarEntry).where(CalendarEntry.id == eid, CalendarEntry.workspace_id == m.workspace_id))
    if not e or not visible(db, m, e):
        raise ApiError(404, "not_found", "Post not found")
    return e


def _check_brand(db: Db, wid: uuid.UUID, brand_id) -> None:
    if brand_id and not db.scalar(select(Brand.id).where(Brand.id == brand_id, Brand.workspace_id == wid)):
        raise ApiError(404, "not_found", "Brand not found")


def _check_media(db: Db, wid: uuid.UUID, ids) -> None:
    if ids and db.scalar(select(func.count()).select_from(MediaAsset).where(MediaAsset.id.in_(ids), MediaAsset.workspace_id == wid)) != len(set(ids)):
        raise ApiError(404, "not_found", "Media item not found")


def _approval(m: WorkspaceMember, cal: Calendar, status: str | None) -> None:
    if cal.requires_approval and status == "approved" and "approvals.approve" not in m.perms:
        raise ApiError(403, "approval_required", "This calendar requires approval: a manager must approve posts")


def _event(db: Db, cal: Calendar, user: User, action: str, summary: str = "") -> None:
    cal.updated_at = datetime.now(UTC)
    db.add(CalendarEvent(calendar_id=cal.id, user_id=user.id, action=action, summary=summary[:300]))


def _out(e: CalendarEntry, cal_name: str = "") -> EntryOut:
    return EntryOut(id=e.id, calendar_id=e.calendar_id, calendar_name=cal_name, post_code=f"P-{e.seq:03d}", planned_date=e.planned_date, day=e.planned_date.strftime("%A"),
                    post_type=e.post_type, platforms=e.platforms, platform_times=e.platform_times, hook=e.hook, description=e.description, caption=e.caption, hashtags=e.hashtags,
                    objective=e.objective, creative_direction=e.creative_direction, media_ids=e.media_ids, tasks=e.tasks, status=e.status, updated_at=e.updated_at)


def _label(e: CalendarEntry) -> str:
    return e.hook or e.description[:60] or e.caption[:60] or f"P-{e.seq:03d}"


def _next_seq(db: Db, cid: uuid.UUID) -> int:
    return (db.scalar(select(func.max(CalendarEntry.seq)).where(CalendarEntry.calendar_id == cid)) or 0) + 1


def _new_entry(db: Db, cal: Calendar, user: User, body: dict) -> CalendarEntry:
    e = CalendarEntry(calendar_id=cal.id, workspace_id=cal.workspace_id, seq=_next_seq(db, cal.id), created_by=user.id, **body)
    db.add(e)
    db.flush()
    return e


def _cal_out(db: Db, cals: list[Calendar]) -> list[dict]:
    ids = [c.id for c in cals]
    counts = {c: (n, d) for c, n, d in db.execute(select(CalendarEntry.calendar_id, func.count(), func.sum(case((CalendarEntry.status == "done", 1), else_=0))).where(CalendarEntry.calendar_id.in_(ids)).group_by(CalendarEntry.calendar_id))} if ids else {}
    brands = {b.id: b.name for b in db.scalars(select(Brand).where(Brand.id.in_({c.brand_id for c in cals if c.brand_id})))} if any(c.brand_id for c in cals) else {}
    from app.models import SheetRow

    sheet_rows = dict(db.execute(select(SheetRow.calendar_id, func.count()).where(SheetRow.calendar_id.in_(ids)).group_by(SheetRow.calendar_id)).all()) if ids else {}
    return [{"id": c.id, "brand_id": c.brand_id, "brand_name": brands.get(c.brand_id, ""), "name": c.name, "description": c.description, "start_date": c.start_date, "end_date": c.end_date,
             "status": c.status, "notes": c.notes, "posting_rules": c.posting_rules, "requires_approval": c.requires_approval, "layout": c.layout, "entry_count": counts.get(c.id, (0, 0))[0] + sheet_rows.get(c.id, 0),
             "done_count": int(counts.get(c.id, (0, 0))[1] or 0), "updated_at": c.updated_at} for c in cals]


def _range(q, date_from, date_to):
    if date_from:
        q = q.where(CalendarEntry.planned_date >= date_from)
    if date_to:
        q = q.where(CalendarEntry.planned_date <= date_to)
    return q.order_by(CalendarEntry.planned_date, CalendarEntry.seq)


def _filtered(rows, platform: str | None, status: str | None):
    return [e for e in rows if (not platform or platform in e.platforms) and (not status or e.status == status)]


# ---------------- calendars ----------------
@router.get("/calendars")
def list_calendars(m: WorkspaceMember = Depends(view), db: Db = Depends(get_db), brand_id: uuid.UUID | None = None):
    q = select(Calendar).where(Calendar.workspace_id == m.workspace_id)
    if m.scope is not None:
        q = q.where(or_(Calendar.brand_id.in_(m.scope), Calendar.created_by == m.user_id))
    if brand_id:
        q = q.where(Calendar.brand_id == brand_id)
    return _cal_out(db, list(db.scalars(q.order_by(Calendar.updated_at.desc()))))


@router.post("/calendars", status_code=201)
def create_calendar(body: CalendarIn, m: WorkspaceMember = Depends(membership("calendar.create")), user: User = Depends(current_user), db: Db = Depends(get_db)):
    if body.start_date and body.end_date and body.end_date < body.start_date:
        raise ApiError(422, "validation_error", "End date must be on or after the start date")
    _check_brand(db, m.workspace_id, body.brand_id)
    c = Calendar(workspace_id=m.workspace_id, created_by=user.id, **body.model_dump())
    db.add(c)
    db.flush()
    _event(db, c, user, "calendar_created", c.name)
    return _cal_out(db, [c])[0]


@router.get("/calendars/{calendar_id}")
def get_calendar(calendar_id: uuid.UUID, m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    return _cal_out(db, [_cal(db, m, calendar_id)])[0]


@router.patch("/calendars/{calendar_id}")
def patch_calendar(calendar_id: uuid.UUID, body: CalendarPatch, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    c = _cal(db, m, calendar_id)
    data = body.model_dump(exclude_unset=True)
    if "brand_id" in data:
        _check_brand(db, m.workspace_id, data["brand_id"])
    for k, v in data.items():
        setattr(c, k, v)
    if c.start_date and c.end_date and c.end_date < c.start_date:
        raise ApiError(422, "validation_error", "End date must be on or after the start date")
    _event(db, c, user, "calendar_updated", ", ".join(sorted(data)))
    return _cal_out(db, [c])[0]


@router.delete("/calendars/{calendar_id}", status_code=204)
def delete_calendar(calendar_id: uuid.UUID, m: WorkspaceMember = Depends(manage), user: User = Depends(current_user), db: Db = Depends(get_db)):
    c = _cal(db, m, calendar_id)
    audit(db, "calendar.deleted", user, m.workspace_id, name=c.name)
    db.delete(c)


@router.get("/calendars/{calendar_id}/history")
def history(calendar_id: uuid.UUID, m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    _cal(db, m, calendar_id)
    rows = db.execute(select(CalendarEvent, User.full_name).outerjoin(User, User.id == CalendarEvent.user_id).where(CalendarEvent.calendar_id == calendar_id).order_by(CalendarEvent.created_at.desc()).limit(200)).all()
    return [{"id": e.id, "action": e.action, "summary": e.summary, "user": n or "Former member", "created_at": e.created_at} for e, n in rows]


@router.get("/calendars/{calendar_id}/workload")
def workload(calendar_id: uuid.UUID, m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    _cal(db, m, calendar_id)
    weeks: dict[date, dict] = defaultdict(lambda: {"total": 0, "by_status": defaultdict(int), "by_platform": defaultdict(int), "open_tasks": 0, "done_tasks": 0})
    for e in db.scalars(select(CalendarEntry).where(CalendarEntry.calendar_id == calendar_id)):
        w = weeks[e.planned_date - timedelta(days=e.planned_date.weekday())]
        w["total"] += 1
        w["by_status"][e.status] += 1
        for p in e.platforms:
            w["by_platform"][p] += 1
        for t in e.tasks:
            w["done_tasks" if t.get("done") else "open_tasks"] += 1
    return [{"week_start": k, **{a: (dict(b) if isinstance(b, dict) else b) for a, b in v.items()}} for k, v in sorted(weeks.items())]


# ---------------- entries ----------------
@router.get("/calendars/{calendar_id}/entries", response_model=list[EntryOut])
def list_entries(calendar_id: uuid.UUID, date_from: date | None = Query(None, alias="from"), date_to: date | None = Query(None, alias="to"), platform: str | None = None, status: str | None = None,
                 m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    c = _cal(db, m, calendar_id)
    rows = db.scalars(_range(select(CalendarEntry).where(CalendarEntry.calendar_id == c.id), date_from, date_to).limit(5000))
    return [_out(e, c.name) for e in _filtered(rows, platform, status)]


@router.post("/calendars/{calendar_id}/entries", response_model=EntryOut, status_code=201)
def create_entry(calendar_id: uuid.UUID, body: EntryIn, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    c = _cal(db, m, calendar_id)
    body.check()
    _approval(m, c, body.status)
    _check_media(db, m.workspace_id, body.media_ids)
    data = body.model_dump(mode="json")
    e = _new_entry(db, c, user, {**data, "planned_date": body.planned_date})
    _event(db, c, user, "post_created", f"P-{e.seq:03d} {_label(e)}")
    return _out(e, c.name)


@router.patch("/entries/{entry_id}", response_model=EntryOut)
def patch_entry(entry_id: uuid.UUID, body: EntryPatch, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    e = _entry(db, m, entry_id)
    c = _cal(db, m, e.calendar_id)
    data = body.model_dump(exclude_unset=True, mode="json")
    if "planned_date" in data:
        data["planned_date"] = body.planned_date
    if data.get("status") != e.status:
        _approval(m, c, data.get("status"))
    if "media_ids" in data:
        _check_media(db, m.workspace_id, body.media_ids)
    old_status, old_date = e.status, e.planned_date
    for k, v in data.items():
        if v is None:  # null never clears a field; send "" to clear text
            continue
        setattr(e, k, v)
    e.platform_times = {p: t for p, t in e.platform_times.items() if p in e.platforms}
    merged = EntryIn(planned_date=e.planned_date, post_type=e.post_type, platforms=e.platforms, platform_times=e.platform_times, hook=e.hook, description=e.description, caption=e.caption, status=e.status)
    merged.check()
    note = f"P-{e.seq:03d} {_label(e)}"
    changed = False
    if e.status != old_status:
        _event(db, c, user, "status_changed", f"{note}: {old_status} → {e.status}")
        changed = True
    if e.planned_date != old_date:
        _event(db, c, user, "post_moved", f"{note}: {old_date} → {e.planned_date}")
        changed = True
    if not changed:
        _event(db, c, user, "post_updated", note)
    return _out(e, c.name)


@router.delete("/entries/{entry_id}", status_code=204)
def delete_entry(entry_id: uuid.UUID, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    e = _entry(db, m, entry_id)
    c = _cal(db, m, e.calendar_id)
    _event(db, c, user, "post_deleted", f"P-{e.seq:03d} {_label(e)}")
    db.delete(e)


@router.post("/entries/{entry_id}/duplicate", response_model=EntryOut, status_code=201)
def duplicate_entry(entry_id: uuid.UUID, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    e = _entry(db, m, entry_id)
    c = _cal(db, m, e.calendar_id)
    cols = ("planned_date", "post_type", "platforms", "platform_times", "hook", "description", "caption", "hashtags", "objective", "creative_direction", "media_ids")
    n = _new_entry(db, c, user, {**{k: getattr(e, k) for k in cols}, "tasks": [{**t, "done": False, "id": uuid.uuid4().hex[:12]} for t in e.tasks], "status": "draft"})
    _event(db, c, user, "post_duplicated", f"P-{e.seq:03d} → P-{n.seq:03d}")
    return _out(n, c.name)


# workspace-wide views (Overview, AI Studio) ---------------------------------
@router.get("/calendar-entries", response_model=list[EntryOut])
def workspace_entries(date_from: date | None = Query(None, alias="from"), date_to: date | None = Query(None, alias="to"), m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    q = select(CalendarEntry, Calendar.name).join(Calendar, Calendar.id == CalendarEntry.calendar_id).where(CalendarEntry.workspace_id == m.workspace_id, Calendar.status != "archived")
    if m.scope is not None:
        q = q.where(or_(Calendar.brand_id.in_(m.scope), Calendar.created_by == m.user_id))
    return [_out(e, n) for e, n in db.execute(_range(q, date_from, date_to).limit(5000))]


class QuickIn(BaseModel):
    planned_date: date
    hook: Text(300)
    platform: Platform = "other"
    post_type: PostType = "image"
    description: Text(4000) = ""


@router.post("/calendar-entries/quick", response_model=EntryOut, status_code=201)
def quick_add(body: QuickIn, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    """Adds a draft to the workspace's 'General' calendar (created on first use). Used by the AI Studio."""
    c = db.scalar(select(Calendar).where(Calendar.workspace_id == m.workspace_id, Calendar.name == "General"))
    if not c:
        c = Calendar(workspace_id=m.workspace_id, name="General", status="active", created_by=user.id)
        db.add(c)
        db.flush()
    e = _new_entry(db, c, user, {"planned_date": body.planned_date, "hook": body.hook, "description": body.description, "platforms": [body.platform], "post_type": body.post_type, "status": "draft"})
    _event(db, c, user, "post_created", f"P-{e.seq:03d} {_label(e)}")
    return _out(e, c.name)


# ---------------- Excel ----------------
def _stream(wb, name: str) -> StreamingResponse:
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(buf, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/calendars/{calendar_id}/export")
def export_calendar(calendar_id: uuid.UUID, m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    c = _cal(db, m, calendar_id)
    rows = list(db.scalars(_range(select(CalendarEntry).where(CalendarEntry.calendar_id == c.id), None, None)))
    ids = {i for e in rows for i in e.media_ids}
    names = {str(a.id): a.filename for a in db.scalars(select(MediaAsset).where(MediaAsset.id.in_(ids)))} if ids else {}
    slug = re.sub(r"[^A-Za-z0-9]+", "-", c.name).strip("-").lower() or "calendar"
    return _stream(io_.workbook(rows, names), f"{slug}.xlsx")


@router.get("/calendars/{calendar_id}/template")
def template(calendar_id: uuid.UUID, m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    _cal(db, m, calendar_id)
    return _stream(io_.workbook([], {}), "content-calendar-template.xlsx")


def _read(file: UploadFile, sheet: str | None):
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise ApiError(422, "bad_file", "Upload an .xlsx file")
    data = file.file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ApiError(413, "too_large", "File is larger than 5 MB")
    try:
        return io_.open_sheet(data, sheet)
    except Exception:
        raise ApiError(422, "bad_file", "Couldn't read that file. Is it a valid .xlsx?")


@router.post("/calendars/{calendar_id}/import/headers")
def import_headers(calendar_id: uuid.UUID, file: UploadFile = File(...), sheet: str | None = Form(None), header_row: int | None = Form(None), m: WorkspaceMember = Depends(write), db: Db = Depends(get_db)):
    """Step 1: what's in the file, and a suggested column mapping."""
    _cal(db, m, calendar_id)
    sheets, name, rows = _read(file, sheet)
    if not rows:
        raise ApiError(422, "bad_file", "The sheet is empty")
    h = io_.detect_header_row(rows) if header_row is None else max(0, min(header_row - 1, len(rows) - 1))
    headers = [str(c).strip() if c is not None else "" for c in rows[h]]
    return {"sheets": sheets, "sheet": name, "header_row": h + 1, "headers": headers, "mapping": io_.suggest_mapping(headers),
            "fields": [{"key": k, "label": v[0]} for k, v in io_.FIELDS.items()], "row_count": max(len(rows) - h - 1, 0),
            "sample": [[("" if c is None else str(c)) for c in r[: len(headers)]] for r in rows[h + 1 : h + 4]]}


@router.post("/calendars/{calendar_id}/import")
def import_entries(calendar_id: uuid.UUID, file: UploadFile = File(...), mapping: str = Form(...), sheet: str | None = Form(None), header_row: int = Form(1), commit: bool = Form(False),
                   m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    """Step 2 (commit=false) previews every row with its validation result; step 3 (commit=true) saves the valid, non-duplicate rows."""
    c = _cal(db, m, calendar_id)
    try:
        mp = {k: (int(v) if v is not None else None) for k, v in json.loads(mapping).items() if k in io_.FIELDS}
    except (ValueError, TypeError):
        raise ApiError(422, "bad_mapping", "Invalid column mapping")
    if mp.get("date") is None or mp.get("platforms") is None:
        raise ApiError(422, "bad_mapping", "Map at least the Date and Platform columns")
    _, _, rows = _read(file, sheet)
    parsed = io_.parse_rows(rows, max(header_row - 1, 0), mp)
    if len(parsed) > MAX_ROWS:
        raise ApiError(422, "too_many_rows", f"At most {MAX_ROWS} rows per import")
    seen = {io_.dup_key(e.planned_date, e.platforms, e.hook, e.description) for e in db.scalars(select(CalendarEntry).where(CalendarEntry.calendar_id == c.id))}
    for p in parsed:
        if p["errors"]:
            p["status"] = "error"
            continue
        k = io_.dup_key(p["record"]["planned_date"], p["record"]["platforms"], p["record"]["hook"], p["record"]["description"])
        p["status"] = "duplicate" if k in seen else "ok"
        seen.add(k)
    counts = {s: sum(1 for p in parsed if p["status"] == s) for s in ("ok", "error", "duplicate")}
    if commit:
        if c.requires_approval and "approvals.approve" not in m.perms:
            for p in parsed:  # an editor can't bypass approval through a spreadsheet
                if p["record"].get("status") == "approved":
                    p["record"]["status"] = "in_review"
        for p in parsed:
            if p["status"] == "ok":
                _new_entry(db, c, user, p["record"])
        _event(db, c, user, "imported", f"{counts['ok']} added, {counts['duplicate']} duplicates skipped, {counts['error']} invalid")
    out = [{"row": p["row"], "status": p["status"], "errors": p["errors"], "record": ({**p["record"], "planned_date": p["record"].get("planned_date")} if p["record"] else None)} for p in parsed[:300]]
    return {"committed": commit, "counts": counts, "total": len(parsed), "rows": out}
