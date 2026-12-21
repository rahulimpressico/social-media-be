"""Notes and reference links on manual-entry items (brands, competitors, uploads, calendars, calendar entries)."""
import uuid
from datetime import datetime
from typing import Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session as Db

from app.api.deps import audit, current_user, membership
from app.core.permissions import Role, can
from app.db.session import get_db
from app.models import Brand, Calendar, CalendarEntry, Competitor, MediaAsset, Note, User, WorkspaceMember
from app.schemas import Out
from app.services.errors import ApiError

router = APIRouter(prefix="/workspaces/{workspace_id}/notes", tags=["notes"])
view = membership("workspace.view")
write = membership("research.write")

EntityType = Literal["brand", "competitor", "media", "calendar", "calendar_entry"]
# entity type -> (model, Note column)
ENTITIES = {"brand": (Brand, "brand_id"), "competitor": (Competitor, "competitor_id"), "media": (MediaAsset, "media_asset_id"),
            "calendar": (Calendar, "calendar_id"), "calendar_entry": (CalendarEntry, "calendar_entry_id")}


class NoteIn(BaseModel):
    entity_type: EntityType
    entity_id: uuid.UUID
    kind: Literal["note", "reference"]
    title: str = Field("", max_length=200)
    body: str = Field("", max_length=8000)
    url: str = Field("", max_length=1000)


class NotePatch(BaseModel):
    title: str | None = Field(None, max_length=200)
    body: str | None = Field(None, max_length=8000)
    url: str | None = Field(None, max_length=1000)


class NoteOut(Out):
    id: uuid.UUID
    entity_type: str = ""  # filled in by _out from whichever FK is set
    entity_id: uuid.UUID | None = None
    kind: str
    title: str
    body: str
    url: str
    created_by: uuid.UUID | None
    author_name: str = ""
    created_at: datetime
    updated_at: datetime


def _entity(n: Note) -> tuple[str, uuid.UUID]:
    for t, (_, col) in ENTITIES.items():
        if getattr(n, col):
            return t, getattr(n, col)
    raise RuntimeError("note without entity")  # prevented by the DB check constraint


def _out(db: Db, n: Note) -> NoteOut:
    t, i = _entity(n)
    author = db.get(User, n.created_by) if n.created_by else None
    return NoteOut.model_validate(n).model_copy(update={"entity_type": t, "entity_id": i, "author_name": author.full_name if author else ""})


def clean_url(raw: str) -> str:
    """Only http(s) links: blocks javascript:, data: and friends from ever being rendered as a clickable reference."""
    s = raw.strip()
    u = urlparse(s if "://" in s else f"https://{s}")
    if u.scheme not in ("http", "https") or not u.hostname or "." not in u.hostname or " " in s:
        raise ApiError(422, "invalid_url", "Enter a valid http(s) link")
    return u.geturl()


def _check_entity(db: Db, wid: uuid.UUID, t: str, eid: uuid.UUID) -> None:
    model, _ = ENTITIES[t]
    row = db.get(model, eid)
    if not row or row.workspace_id != wid:
        raise ApiError(404, "not_found", "Item not found")


def _validate(kind: str, title: str, body: str, url: str) -> tuple[str, str, str]:
    title, body = title.strip(), body.strip()
    if kind == "note":
        if not body:
            raise ApiError(422, "validation_error", "Write something in the note")
        return title, body, ""
    url = clean_url(url)
    return title or urlparse(url).hostname or url, body, url


@router.get("", response_model=list[NoteOut])
def list_notes(entity_type: EntityType, entity_id: uuid.UUID, kind: Literal["note", "reference"] | None = None, m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    _check_entity(db, m.workspace_id, entity_type, entity_id)
    col = getattr(Note, ENTITIES[entity_type][1])
    q = select(Note).where(Note.workspace_id == m.workspace_id, col == entity_id)
    if kind:
        q = q.where(Note.kind == kind)
    return [_out(db, n) for n in db.scalars(q.order_by(Note.created_at.desc()).limit(500))]


@router.post("", response_model=NoteOut, status_code=201)
def create(body: NoteIn, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    _check_entity(db, m.workspace_id, body.entity_type, body.entity_id)
    title, text, url = _validate(body.kind, body.title, body.body, body.url)
    n = Note(workspace_id=m.workspace_id, kind=body.kind, title=title, body=text, url=url, created_by=user.id, **{ENTITIES[body.entity_type][1]: body.entity_id})
    db.add(n)
    db.flush()
    audit(db, f"{body.kind}.created", user, m.workspace_id, entity=body.entity_type, entity_id=str(body.entity_id))
    return _out(db, n)


def _own(db: Db, m: WorkspaceMember, user: User, nid: uuid.UUID) -> Note:
    n = db.get(Note, nid)
    if not n or n.workspace_id != m.workspace_id:
        raise ApiError(404, "not_found", "Note not found")
    if n.created_by != user.id and not can(Role(m.role), "brands.manage"):  # authors, or Social Media Managers and above
        raise ApiError(403, "forbidden", "You can only change your own notes")
    return n


@router.patch("/{note_id}", response_model=NoteOut)
def update(note_id: uuid.UUID, body: NotePatch, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    n = _own(db, m, user, note_id)
    d = body.model_dump(exclude_none=True)
    title, text, url = _validate(n.kind, d.get("title", n.title), d.get("body", n.body), d.get("url", n.url))
    n.title, n.body, n.url = title, text, url
    return _out(db, n)


@router.delete("/{note_id}", status_code=204)
def delete(note_id: uuid.UUID, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    n = _own(db, m, user, note_id)
    audit(db, f"{n.kind}.deleted", user, m.workspace_id, note=str(n.id))
    db.delete(n)
