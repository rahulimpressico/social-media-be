import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, EmailStr
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session as Db

from app.api.deps import audit, super_admin
from app.core.permissions import Role
from app.db.session import get_db
from app.models import MediaAsset, Session, User, Workspace, WorkspaceMember
from app.core.security import hash_password
from app.schemas import Name, Out, Password
from app.services.access import role_exists
from app.services.errors import ApiError

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(super_admin)])


class MembershipOut(BaseModel):
    workspace_id: uuid.UUID
    workspace_name: str
    role: str


class AdminUserOut(Out):
    id: uuid.UUID
    email: str
    full_name: str
    created_at: datetime
    is_active: bool
    email_verified: bool
    is_super_admin: bool
    platform_role: str  # SUPER_ADMIN | USER
    memberships: list[MembershipOut]


class AdminUserPage(BaseModel):
    total: int
    items: list[AdminUserOut]


class UserPatch(BaseModel):
    is_active: bool | None = None
    full_name: Name | None = None
    email: EmailStr | None = None
    email_verified: bool | None = None
    password: Password | None = None  # admin-set; the user is signed out everywhere
    unlock: bool = False  # clear failed-login lockout


class UserCreate(BaseModel):
    email: EmailStr
    full_name: Name
    password: Password
    workspace_id: uuid.UUID | None = None
    role: Role = Role.editor


class WorkspaceRef(Out):
    id: uuid.UUID
    name: str


class RoleIn(BaseModel):
    role: Role


def _out(db: Db, u: User) -> AdminUserOut:
    rows = db.execute(select(WorkspaceMember, Workspace.name).join(Workspace, Workspace.id == WorkspaceMember.workspace_id).where(WorkspaceMember.user_id == u.id).order_by(Workspace.name)).all()
    return AdminUserOut(
        id=u.id, email=u.email, full_name=u.full_name, created_at=u.created_at, is_active=u.is_active, email_verified=u.email_verified,
        is_super_admin=u.is_super_admin, platform_role="SUPER_ADMIN" if u.is_super_admin else "USER",
        memberships=[MembershipOut(workspace_id=m.workspace_id, workspace_name=n, role=m.role) for m, n in rows],
    )


def _target(db: Db, user_id: uuid.UUID) -> User:
    u = db.get(User, user_id)
    if not u:
        raise ApiError(404, "not_found", "User not found")
    return u


def _protected(me: User, u: User, what: str) -> None:
    if u.id == me.id or u.is_super_admin:
        raise ApiError(409, "protected_user", f"The Super Admin account cannot be {what}")


@router.get("/workspaces", response_model=list[WorkspaceRef])
def all_workspaces(db: Db = Depends(get_db)):
    return db.scalars(select(Workspace).order_by(Workspace.name))


@router.post("/users", response_model=AdminUserOut, status_code=201)
def create_user(body: UserCreate, me: User = Depends(super_admin), db: Db = Depends(get_db)):
    """Creates a normal, active, email-verified user (never a Super Admin; that role is CLI-only and unique)."""
    email = body.email.lower()
    if db.scalar(select(User.id).where(User.email == email)):
        raise ApiError(409, "email_taken", "An account with this email already exists")
    if body.workspace_id and not db.get(Workspace, body.workspace_id):
        raise ApiError(404, "not_found", "Workspace not found")
    if body.role == Role.owner:
        raise ApiError(400, "owner_immutable", "Add members as admin or lower; ownership is set when a workspace is created")
    u = User(email=email, full_name=body.full_name, password_hash=hash_password(body.password), email_verified=True, is_active=True)
    db.add(u)
    db.flush()
    if body.workspace_id:
        db.add(WorkspaceMember(workspace_id=body.workspace_id, user_id=u.id, role=body.role))
    audit(db, "admin.user_created", me, body.workspace_id, target=str(u.id), email=email)
    db.flush()
    return _out(db, u)


@router.get("/users", response_model=AdminUserPage)
def list_users(
    q: str = Query("", max_length=100), status: str = Query("all", pattern="^(all|active|inactive)$"),
    role: str = Query("all", pattern="^(all|super_admin|owner|admin|manager|team_lead|editor|viewer)$"),
    limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0), db: Db = Depends(get_db),
):
    conds = []
    if q.strip():
        like = f"%{q.strip().lower().replace('%', '').replace('_', '')}%"
        conds.append(or_(func.lower(User.email).like(like), func.lower(User.full_name).like(like)))
    if status != "all":
        conds.append(User.is_active.is_(status == "active"))
    if role == "super_admin":
        conds.append(User.is_super_admin.is_(True))
    elif role != "all":
        conds.append(User.id.in_(select(WorkspaceMember.user_id).where(WorkspaceMember.role == role)))
    total = db.scalar(select(func.count()).select_from(User).where(*conds))
    users = db.scalars(select(User).where(*conds).order_by(User.created_at.desc()).limit(limit).offset(offset)).all()
    return AdminUserPage(total=total, items=[_out(db, u) for u in users])


@router.get("/users/{user_id}", response_model=AdminUserOut)
def get_user(user_id: uuid.UUID, db: Db = Depends(get_db)):
    return _out(db, _target(db, user_id))


@router.patch("/users/{user_id}", response_model=AdminUserOut)
def patch_user(user_id: uuid.UUID, body: UserPatch, me: User = Depends(super_admin), db: Db = Depends(get_db)):
    u = _target(db, user_id)
    changed: list[str] = []
    if body.full_name is not None and body.full_name != u.full_name:
        u.full_name = body.full_name
        changed.append("name")
    if body.email is not None and body.email.lower() != u.email:
        new = body.email.lower()
        if db.scalar(select(User.id).where(User.email == new, User.id != u.id)):
            raise ApiError(409, "email_taken", "An account with this email already exists")
        u.email = new
        u.email_verified = True if body.email_verified is None else body.email_verified  # admin-entered address is trusted unless said otherwise
        changed.append("email")
    elif body.email_verified is not None and body.email_verified != u.email_verified:
        u.email_verified = body.email_verified
        changed.append("email_verified")
    if body.password is not None:
        u.password_hash = hash_password(body.password)
        u.failed_logins, u.locked_until = 0, None
        changed.append("password")
    if body.unlock and (u.failed_logins or u.locked_until):
        u.failed_logins, u.locked_until = 0, None
        changed.append("unlock")
    if ("password" in changed or "email" in changed) and u.id != me.id:  # force re-login with the new credentials
        db.execute(update(Session).where(Session.user_id == u.id, Session.revoked_at.is_(None)).values(revoked_at=datetime.now(UTC)))
    if changed:
        audit(db, "admin.user_updated", me, target=str(u.id), email=u.email, fields=changed)  # never log the password itself
    if body.is_active is not None and body.is_active != u.is_active:
        _protected(me, u, "deactivated")
        u.is_active = body.is_active
        if not u.is_active:  # kill live sessions immediately
            db.execute(update(Session).where(Session.user_id == u.id, Session.revoked_at.is_(None)).values(revoked_at=datetime.now(UTC)))
        audit(db, "admin.user_activated" if u.is_active else "admin.user_deactivated", me, target=str(u.id), email=u.email)
    return _out(db, u)


@router.put("/users/{user_id}/memberships/{workspace_id}", response_model=AdminUserOut)
def set_role(user_id: uuid.UUID, workspace_id: uuid.UUID, body: RoleIn, me: User = Depends(super_admin), db: Db = Depends(get_db)):
    u = _target(db, user_id)
    if not role_exists(db, workspace_id, body.role):
        raise ApiError(422, "validation_error", "Unknown role")
    m = db.scalar(select(WorkspaceMember).where(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == user_id))
    if not m:  # PUT is an upsert: this is how an admin adds an existing user to a workspace
        if not db.get(Workspace, workspace_id):
            raise ApiError(404, "not_found", "Workspace not found")
        if body.role == Role.owner:
            raise ApiError(400, "owner_immutable", "Add members as admin or lower")
        db.add(WorkspaceMember(workspace_id=workspace_id, user_id=user_id, role=body.role))
        audit(db, "admin.member_added", me, workspace_id, target=str(u.id), email=u.email, role=body.role)
        db.flush()
        return _out(db, u)
    if m.role == Role.owner and body.role != Role.owner:
        owners = db.scalar(select(func.count()).select_from(WorkspaceMember).where(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.role == Role.owner))
        if owners <= 1:
            raise ApiError(409, "last_owner", "A workspace must keep at least one owner")
    audit(db, "admin.role_changed", me, workspace_id, target=str(u.id), email=u.email, old=m.role, new=body.role)
    m.role = body.role
    return _out(db, u)


@router.delete("/users/{user_id}/memberships/{workspace_id}", response_model=AdminUserOut)
def remove_membership(user_id: uuid.UUID, workspace_id: uuid.UUID, me: User = Depends(super_admin), db: Db = Depends(get_db)):
    u = _target(db, user_id)
    m = db.scalar(select(WorkspaceMember).where(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == user_id))
    if not m:
        raise ApiError(404, "not_found", "Membership not found")
    if m.role == Role.owner:
        owners = db.scalar(select(func.count()).select_from(WorkspaceMember).where(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.role == Role.owner))
        if owners <= 1:
            raise ApiError(409, "last_owner", "A workspace must keep at least one owner")
    db.delete(m)
    audit(db, "admin.member_removed", me, workspace_id, target=str(u.id), email=u.email)
    db.flush()
    return _out(db, u)


@router.delete("/users/{user_id}", status_code=204)
def delete_user(user_id: uuid.UUID, me: User = Depends(super_admin), db: Db = Depends(get_db)):
    u = _target(db, user_id)
    _protected(me, u, "deleted")
    email = u.email
    owns = any(db.scalar(select(func.count()).select_from(m).where(col == u.id)) for m, col in ((Workspace, Workspace.created_by), (MediaAsset, MediaAsset.uploaded_by)))
    if owns:
        raise ApiError(409, "has_content", "This user created workspaces or uploads. Deactivate the account instead.")
    db.delete(u)
    audit(db, "admin.user_deleted", me, email=email)
