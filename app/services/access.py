"""Effective-permission resolution and the escalation guards. Single source of truth; routes only call `membership(perm)`."""
import re
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session as Db

from app.core.permissions import ADMIN_LEVEL, ALL, DEFAULTS, LABELS, Role
from app.models import Brand, Calendar, CalendarEntry, RoleDef, SheetRow, SheetTab, User, WorkspaceMember
from app.services.errors import ApiError


def role_perms(db: Db, wid: uuid.UUID, key: str) -> set[str]:
    if key in ADMIN_LEVEL:
        return set(ALL)
    row = db.scalar(select(RoleDef).where(RoleDef.workspace_id == wid, RoleDef.key == key))
    return set(row.permissions) & ALL if row else set(DEFAULTS.get(key, ()))


def effective(db: Db, m: WorkspaceMember) -> set[str]:
    p = role_perms(db, m.workspace_id, m.role)
    if m.role not in ADMIN_LEVEL:
        for k, allow in (m.overrides or {}).items():
            if k in ALL:
                p.add(k) if allow else p.discard(k)
    return p


def brand_scope(m: WorkspaceMember) -> set[uuid.UUID] | None:
    """None = unrestricted (admin-level, or legacy members never scoped); otherwise the client ids this member may see."""
    return None if m.role in ADMIN_LEVEL or m.brand_ids is None else {uuid.UUID(str(x)) for x in m.brand_ids}


def visible(db: Db, m: WorkspaceMember, o) -> bool:
    """Can this member see record `o`? Single rule for every client-scoped record: its client is in the member's scope,
    or it has no client and the member created it. Calendars (and their posts / sheet rows) also stay visible to their creator."""
    sc = m.scope  # set by membership(); None = unrestricted
    if sc is None:
        return True
    if isinstance(o, SheetRow):
        o = db.get(SheetTab, o.worksheet_id)
    if isinstance(o, SheetTab):
        o = db.get(Calendar, o.calendar_id)
    if isinstance(o, CalendarEntry):
        o = db.get(Calendar, o.calendar_id)
    if isinstance(o, Brand):
        return o.id in sc
    brand = getattr(o, "brand_id", None)
    owner = getattr(o, "created_by", None) or getattr(o, "uploaded_by", None)
    if brand in sc:
        return True
    return owner == m.user_id and (brand is None or isinstance(o, Calendar))


def role_exists(db: Db, wid: uuid.UUID, key: str) -> bool:
    return key in {r.value for r in Role} or bool(db.scalar(select(RoleDef.id).where(RoleDef.workspace_id == wid, RoleDef.key == key)))


def role_list(db: Db, wid: uuid.UUID) -> list[dict]:
    rows = {r.key: r for r in db.scalars(select(RoleDef).where(RoleDef.workspace_id == wid))}
    out = [{"key": r.value, "name": LABELS[r], "system": True, "permissions": sorted(role_perms(db, wid, r.value)), "locked": r.value in ADMIN_LEVEL,
            "customised": r.value in rows} for r in Role]
    out += [{"key": r.key, "name": r.name, "system": False, "permissions": sorted(set(r.permissions) & ALL), "locked": False, "customised": False} for r in rows.values() if r.key not in {x.value for x in Role}]
    return out


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:40]


def admin_level(m: WorkspaceMember) -> bool:
    return m.role in ADMIN_LEVEL


def reports_scope(db: Db, m: WorkspaceMember) -> set[uuid.UUID] | None:
    """User ids this member may assign work to / see as team: None = everyone (admin-level)."""
    if admin_level(m):
        return None
    from app.models import Team
    teams = {t.id for t in db.scalars(select(Team).where(Team.workspace_id == m.workspace_id, Team.manager_id == m.user_id))}
    if m.team_id:
        teams.add(m.team_id)
    q = select(WorkspaceMember.user_id).where(WorkspaceMember.workspace_id == m.workspace_id, (WorkspaceMember.manager_id == m.user_id) | (WorkspaceMember.team_id.in_(teams)))
    return set(db.scalars(q)) | {m.user_id}


def guard_target(db: Db, actor: WorkspaceMember, target: WorkspaceMember, *, new_role: str | None = None, grants: set[str] | None = None) -> None:
    """Privilege-escalation rules for changing another member. Raises 403 on violation."""
    deny = ApiError(403, "forbidden", "You can't change that member or grant that access")
    if target.user_id == actor.user_id:
        raise ApiError(403, "self_change", "You can't change your own role or permissions")
    if admin_level(actor):
        return
    mine = actor.perms  # type: ignore[attr-defined]
    if target.role in ADMIN_LEVEL or not effective(db, target) <= mine:
        raise deny  # never touch someone with more access than you
    if new_role is not None and (new_role in ADMIN_LEVEL or not role_perms(db, actor.workspace_id, new_role) <= mine):
        raise deny
    if grants and not grants <= mine:
        raise deny


def last_admin(db: Db, target: WorkspaceMember) -> bool:
    n = db.scalars(select(WorkspaceMember).where(WorkspaceMember.workspace_id == target.workspace_id, WorkspaceMember.role.in_(ADMIN_LEVEL), WorkspaceMember.active.is_(True), WorkspaceMember.id != target.id)).first()
    return n is None and target.role in ADMIN_LEVEL
