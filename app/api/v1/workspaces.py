import re
import secrets
import uuid
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session as Db

from app.api.deps import audit, current_user, membership
from app.core.config import get_settings
from app.core.permissions import ADMIN_LEVEL, Role
from app.services import access as A
from app.core.security import hash_token, new_token
from app.db.session import get_db
from app.models import ActivityLog, User, Workspace, WorkspaceMember
from app.schemas import (ActivityOut, MemberOut, RoleIn, WorkspaceIn, WorkspaceOut,
                         WorkspaceUpdate)
from app.services.auth import _aware, now
from app.services.errors import ApiError

router = APIRouter(prefix="/workspaces", tags=["workspaces"])
view = membership("workspace.view")
manage = membership("roles.assign")


def _out(w: Workspace, role: str) -> WorkspaceOut:
    return WorkspaceOut(id=w.id, name=w.name, slug=w.slug, timezone=w.timezone, role=role)


def _member_out(m: WorkspaceMember) -> MemberOut:
    return MemberOut(id=m.id, user_id=m.user_id, role=m.role, email=m.user.email, full_name=m.user.full_name)


@router.post("", response_model=WorkspaceOut, status_code=201)
def create(body: WorkspaceIn, user: User = Depends(current_user), db: Db = Depends(get_db)):
    slug = f"{re.sub(r'[^a-z0-9]+', '-', body.name.lower()).strip('-')[:60] or 'workspace'}-{secrets.token_hex(3)}"
    w = Workspace(name=body.name, slug=slug, timezone=body.timezone, created_by=user.id)
    db.add(w)
    db.flush()
    db.add(WorkspaceMember(workspace_id=w.id, user_id=user.id, role=Role.owner))
    audit(db, "workspace.created", user, w.id)
    return _out(w, Role.owner)


@router.get("", response_model=list[WorkspaceOut])
def mine(user: User = Depends(current_user), db: Db = Depends(get_db)):
    rows = db.execute(select(Workspace, WorkspaceMember.role).join(WorkspaceMember).where(WorkspaceMember.user_id == user.id).order_by(Workspace.created_at))
    return [_out(w, r) for w, r in rows]


@router.patch("/{workspace_id}", response_model=WorkspaceOut)
def update(body: WorkspaceUpdate, m: WorkspaceMember = Depends(membership("workspace.update")), user: User = Depends(current_user), db: Db = Depends(get_db)):
    w = db.get(Workspace, m.workspace_id)
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(w, k, v)
    audit(db, "workspace.updated", user, w.id)
    return _out(w, m.role)


@router.get("/{workspace_id}/members", response_model=list[MemberOut])
def members(m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    rows = db.scalars(select(WorkspaceMember).where(WorkspaceMember.workspace_id == m.workspace_id).order_by(WorkspaceMember.created_at))
    return [_member_out(r) for r in rows.unique()]


def _check_can_assign(actor: WorkspaceMember, role: str, target_current: str | None = None) -> None:
    if role == Role.owner or target_current == Role.owner:
        raise ApiError(400, "owner_immutable", "The workspace owner role can't be assigned or changed")


@router.patch("/{workspace_id}/members/{member_id}", response_model=MemberOut)
def set_role(member_id: uuid.UUID, body: RoleIn, actor: WorkspaceMember = Depends(manage), user: User = Depends(current_user), db: Db = Depends(get_db)):
    t = db.get(WorkspaceMember, member_id)
    if not t or t.workspace_id != actor.workspace_id:
        raise ApiError(404, "not_found", "Member not found")
    _check_can_assign(actor, body.role, t.role)
    if not A.role_exists(db, actor.workspace_id, body.role):
        raise ApiError(422, "validation_error", "Unknown role")
    A.guard_target(db, actor, t, new_role=body.role)  # no self-promotion, no escalation past your own permissions
    if body.role not in ADMIN_LEVEL and A.last_admin(db, t):
        raise ApiError(409, "last_admin", "The workspace must keep at least one active Admin")
    audit(db, "member.role_changed", user, actor.workspace_id, member=str(t.id), email=t.user.email, old=t.role, new=body.role)
    t.role = body.role
    return _member_out(t)


@router.delete("/{workspace_id}/members/{member_id}", status_code=204)
def remove(member_id: uuid.UUID, actor: WorkspaceMember = Depends(view), user: User = Depends(current_user), db: Db = Depends(get_db)):
    t = db.get(WorkspaceMember, member_id)
    if not t or t.workspace_id != actor.workspace_id:
        raise ApiError(404, "not_found", "Member not found")
    if t.user_id != user.id:  # leaving is always allowed (except owner); removing others needs permission
        if "users.delete" not in actor.perms:  # type: ignore[attr-defined]
            raise ApiError(403, "forbidden", "You don't have permission to do that")
        _check_can_assign(actor, Role.viewer, t.role)
        A.guard_target(db, actor, t)
        if A.last_admin(db, t):
            raise ApiError(409, "last_admin", "The workspace must keep at least one active Admin")
    elif t.role == Role.owner:
        raise ApiError(400, "owner_immutable", "The owner can't leave the workspace")
    db.delete(t)
    audit(db, "member.removed", user, actor.workspace_id, member=str(t.id))


@router.get("/{workspace_id}/dashboard")
def dashboard(date_from: datetime = Query(alias="from"), date_to: datetime = Query(alias="to"), m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    """Only reports what exists in Phase 1. Social/post/analytics metrics arrive with their modules and are never faked."""
    wid = m.workspace_id
    in_range = [ActivityLog.workspace_id == wid, ActivityLog.created_at >= date_from, ActivityLog.created_at <= date_to]
    if m.scope is not None:  # activity detail can name other clients: scoped members only see their own
        in_range.append(ActivityLog.user_id == m.user_id)
    recent = db.scalars(select(ActivityLog).where(*in_range).order_by(ActivityLog.created_at.desc()).limit(10))
    return {
        "members": db.scalar(select(func.count()).select_from(WorkspaceMember).where(WorkspaceMember.workspace_id == wid)),
        "activity_count": db.scalar(select(func.count()).select_from(ActivityLog).where(*in_range)),
        "recent_activity": [ActivityOut.model_validate(a) for a in recent],
    }
