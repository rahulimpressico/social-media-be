import uuid
from collections.abc import Callable

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session as Db

from app.core.permissions import ALL, LEGACY
from app.services.access import brand_scope, effective
from app.db.session import get_db
from app.core.security import decode_access_token
from app.models import ActivityLog, Session, User, WorkspaceMember
from app.services.errors import ApiError

_bearer = HTTPBearer(auto_error=False)


def current_session(
    cred: HTTPAuthorizationCredentials | None = Depends(_bearer), db: Db = Depends(get_db)
) -> tuple[User, Session]:
    if not cred:
        raise ApiError(401, "unauthenticated", "Not authenticated")
    try:
        claims = decode_access_token(cred.credentials)
    except jwt.PyJWTError:
        raise ApiError(401, "invalid_token", "Invalid or expired token")
    sess = db.get(Session, uuid.UUID(claims["sid"]))
    user = db.get(User, uuid.UUID(claims["sub"]))
    if not sess or sess.revoked_at or not user or not user.is_active:
        raise ApiError(401, "invalid_token", "Session is no longer valid")
    return user, sess


def current_user(us: tuple[User, Session] = Depends(current_session)) -> User:
    return us[0]


def super_admin(user: User = Depends(current_user)) -> User:
    """Platform-level guard for /admin routes. Checked server-side on every request against the DB row."""
    if not user.is_super_admin:
        raise ApiError(403, "forbidden", "Super Admin access required")
    return user


def membership(perm: str) -> Callable:
    """Dependency factory: resolves the caller's membership in {workspace_id} and enforces a permission.
    Non-members get 404 (don't leak that the workspace exists). Sets `m.perms` (effective set) and `m.scope` (client ids or None)."""
    perm = LEGACY.get(perm, perm)
    if perm not in ALL:
        raise ValueError(f"unknown permission {perm}")

    def dep(workspace_id: uuid.UUID, user: User = Depends(current_user), db: Db = Depends(get_db)) -> WorkspaceMember:
        m = db.scalar(select(WorkspaceMember).where(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == user.id))
        if not m:
            raise ApiError(404, "not_found", "Workspace not found")
        if not m.active:
            raise ApiError(403, "deactivated", "Your account is deactivated in this workspace")
        m.perms = effective(db, m)  # resolved from the DB on every request, so changes apply immediately
        m.scope = brand_scope(m)
        if perm not in m.perms:
            raise ApiError(403, "forbidden", "You don't have permission to do that")
        return m

    return dep


def audit(db: Db, action: str, user: User | None, workspace_id: uuid.UUID | None = None, **detail) -> None:
    db.add(ActivityLog(action=action, user_id=user.id if user else None, workspace_id=workspace_id, detail=detail))


def client_ip(request: Request) -> str:
    return request.client.host if request.client else ""
