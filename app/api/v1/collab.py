"""Comments, review/approval steps and the in-app notification inbox. One generic endpoint set serves every record type."""
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, StringConstraints
from sqlalchemy import select
from sqlalchemy.orm import Session as Db

from app.api.deps import current_user, membership
from app.core.permissions import ADMIN_LEVEL
from app.services.access import effective
from app.db.session import get_db
from app.models import Comment, Notification, SheetRow, SheetTab, User, WorkspaceMember
from app.services import links as L
from app.services.access import visible
from app.services.errors import ApiError

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["collab"])
view = membership("workspace.view")
write = membership("comments.write")
Type = Literal[tuple([*L.KINDS, "row"])]  # type: ignore[valid-type]
Body = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
STATE = {"review_requested": "requested", "team_approved": "team_approved", "approved": "approved", "changes_requested": "changes"}


def _target(db: Db, m: WorkspaceMember, t: str, i: uuid.UUID) -> tuple[object, str, str]:
    """(record, title, href) for any commentable record."""
    wid = m.workspace_id
    if t == "row":
        r = db.get(SheetRow, i)
        if not r or r.workspace_id != wid or not visible(db, m, r):
            raise ApiError(404, "not_found", "Row not found")
        tab = db.get(SheetTab, r.worksheet_id)
        first = next((str(v) for v in (r.cells or {}).values() if v and not str(v).startswith("20")), "row")
        return r, f"Row “{first[:40]}”", f"/calendar/{tab.calendar_id}"
    o = L._get(db, wid, t, i, m)
    return o, L.KINDS[t].title(o), L.KINDS[t].href(o)


def _notify(db: Db, wid: uuid.UUID, users: set, actor: User, text: str, href: str) -> None:
    for uid in users - {actor.id}:
        db.add(Notification(workspace_id=wid, user_id=uid, text=text[:300], href=href[:200]))


def _history(db: Db, wid: uuid.UUID, t: str, i: uuid.UUID) -> list[Comment]:
    return list(db.scalars(select(Comment).where(Comment.workspace_id == wid, Comment.rec_type == t, Comment.rec_id == i).order_by(Comment.created_at, Comment.id)))


def _state(items: list[Comment]) -> str:
    return next((STATE[c.kind] for c in reversed(items) if c.kind in STATE), "")


def _out(db: Db, items: list[Comment]) -> list[dict]:
    names = {u.id: u.full_name for u in db.scalars(select(User).where(User.id.in_({c.user_id for c in items if c.user_id})))} if items else {}
    return [{"id": str(c.id), "user_id": str(c.user_id) if c.user_id else None, "author": names.get(c.user_id, "Former member"), "kind": c.kind, "body": c.body, "created_at": c.created_at.isoformat()} for c in items]


def _thread(db: Db, wid: uuid.UUID, t: str, i: uuid.UUID) -> dict:
    items = _history(db, wid, t, i)
    return {"state": _state(items), "items": _out(db, items)}


@router.get("/comments")
def thread(type: Type, id: uuid.UUID, m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    _target(db, m, type, id)
    return _thread(db, m.workspace_id, type, id)


class CommentIn(BaseModel):
    type: Type
    id: uuid.UUID
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


@router.post("/comments", status_code=201)
def add_comment(body: CommentIn, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    rec, title, href = _target(db, m, body.type, body.id)
    db.add(Comment(workspace_id=m.workspace_id, user_id=user.id, rec_type=body.type, rec_id=body.id, body=body.body))
    db.flush()
    owners = {x for x in (getattr(rec, "created_by", None), getattr(rec, "assignee_id", None)) if x}
    _notify(db, m.workspace_id, owners, user, f"{user.full_name} commented on {title}", href)
    return _thread(db, m.workspace_id, body.type, body.id)


@router.delete("/comments/{cid}", status_code=204)
def delete_comment(cid: uuid.UUID, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    c = db.get(Comment, cid)
    if not c or c.workspace_id != m.workspace_id:
        raise ApiError(404, "not_found", "Comment not found")
    if c.user_id != user.id and "calendar.manage" not in m.perms:
        raise ApiError(403, "forbidden", "You can only delete your own comments")
    db.delete(c)


class ReviewIn(BaseModel):
    type: Type
    id: uuid.UUID
    action: Literal["request", "team_approve", "approve", "changes"]
    note: Body = ""


@router.post("/reviews")
def review(body: ReviewIn, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    """Staged review: anyone requests; approvals.review holders do the team-level pass (team_approve) or ask for changes; approvals.approve holders give final approval."""
    need = {"request": None, "changes": "approvals.review", "team_approve": "approvals.review", "approve": "approvals.approve"}[body.action]
    if need and need not in m.perms:
        raise ApiError(403, "forbidden", "You don't have permission to do that review step")
    if body.action == "changes" and not body.note:
        raise ApiError(422, "validation_error", "Say what needs to change")
    rec, title, href = _target(db, m, body.type, body.id)
    prev = _history(db, m.workspace_id, body.type, body.id)
    if body.action in ("team_approve", "approve"):
        author = getattr(rec, "created_by", None)
        asker = next((c.user_id for c in reversed(prev) if c.kind == "review_requested"), None)
        if user.id in (author, asker) and m.role not in ADMIN_LEVEL:
            raise ApiError(403, "self_approval", "You can't approve your own work")
    kind = {"request": "review_requested", "team_approve": "team_approved", "approve": "approved", "changes": "changes_requested"}[body.action]
    db.add(Comment(workspace_id=m.workspace_id, user_id=user.id, rec_type=body.type, rec_id=body.id, kind=kind, body=body.note))
    if body.action == "approve" and body.type == "entry":
        rec.status = "approved"  # keeps the classic calendar's status in step
    if body.action == "request":
        mgrs = {x.user_id for x in db.scalars(select(WorkspaceMember).where(WorkspaceMember.workspace_id == m.workspace_id)) if effective(db, x) & {"approvals.review", "approvals.approve"}}
        _notify(db, m.workspace_id, mgrs, user, f"{user.full_name} asked for a review of {title}", href)
    else:
        asked = next((c.user_id for c in reversed(prev) if c.kind == "review_requested" and c.user_id), None) or getattr(rec, "created_by", None)
        _notify(db, m.workspace_id, {asked} if asked else set(), user, f"{user.full_name} {dict(approve='approved', team_approve='passed team review on').get(body.action, 'asked for changes on')} {title}", href)
    db.flush()
    return _thread(db, m.workspace_id, body.type, body.id)


@router.get("/reviews/pending")
def pending(m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    """Records whose latest review step is 'requested', newest first."""
    latest: dict = {}
    for c in db.scalars(select(Comment).where(Comment.workspace_id == m.workspace_id, Comment.kind.in_(STATE)).order_by(Comment.created_at, Comment.id)):
        latest[(c.rec_type, c.rec_id)] = c
    out = []
    for (t, i), c in sorted(latest.items(), key=lambda kv: kv[1].created_at, reverse=True):
        if c.kind not in ("review_requested", "team_approved"):
            continue
        try:
            _, title, href = _target(db, m, t, i)
        except ApiError:
            continue  # record was deleted
        out.append({"type": t, "id": str(i), "title": title, "href": href, "requested_at": c.created_at.isoformat()})
    return out[:20]


@router.get("/notifications")
def notifications(m: WorkspaceMember = Depends(view), user: User = Depends(current_user), db: Db = Depends(get_db)):
    rows = db.scalars(select(Notification).where(Notification.workspace_id == m.workspace_id, Notification.user_id == user.id).order_by(Notification.created_at.desc()).limit(30)).all()
    return {"unread": sum(1 for n in rows if not n.read_at), "items": [{"id": str(n.id), "text": n.text, "href": n.href, "read": bool(n.read_at), "created_at": n.created_at.isoformat()} for n in rows]}


@router.post("/notifications/read", status_code=204)
def read_all(m: WorkspaceMember = Depends(view), user: User = Depends(current_user), db: Db = Depends(get_db)):
    for n in db.scalars(select(Notification).where(Notification.workspace_id == m.workspace_id, Notification.user_id == user.id, Notification.read_at.is_(None))):
        n.read_at = datetime.now(UTC)
