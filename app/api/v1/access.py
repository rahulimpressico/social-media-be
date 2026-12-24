"""Settings → Team & Permissions: roles, per-member overrides, teams, client/project scope, audit trail. Admin-controlled; every route is permission-checked server-side."""
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session as Db

from app.api.deps import audit, current_user, membership
from app.core.permissions import ADMIN_LEVEL, ALL, CATALOG, LABELS, Role
from app.db.session import get_db
from app.models import ActivityLog, Brand, Campaign, RoleDef, Team, User, WorkspaceMember
from app.schemas import Name
from app.services import access as A
from app.services.errors import ApiError

router = APIRouter(prefix="/workspaces/{workspace_id}/access", tags=["access"])
SYSTEM = {r.value for r in Role}


@router.get("/me")
def me(m: WorkspaceMember = Depends(membership("dashboard.view"))):
    return {"role": m.role, "role_name": LABELS.get(m.role, m.role), "admin": m.role in ADMIN_LEVEL, "permissions": sorted(m.perms), "brand_ids": None if m.scope is None else sorted(map(str, m.scope))}  # type: ignore[attr-defined]


@router.get("/catalog")
def catalog(m: WorkspaceMember = Depends(membership("roles.view"))):
    return CATALOG


# ---------------- roles ----------------
class RoleBody(BaseModel):
    name: Name
    permissions: list[str] = Field(max_length=len(ALL))


def _check_perms(m: WorkspaceMember, perms: list[str]) -> list[str]:
    bad = set(perms) - ALL
    if bad:
        raise ApiError(422, "validation_error", f"Unknown permissions: {', '.join(sorted(bad))}")
    if m.role not in ADMIN_LEVEL and not set(perms) <= m.perms:  # type: ignore[attr-defined]
        raise ApiError(403, "forbidden", "You can't grant permissions you don't have")
    return sorted(set(perms))


@router.get("/roles")
def roles(m: WorkspaceMember = Depends(membership("roles.view")), db: Db = Depends(get_db)):
    return A.role_list(db, m.workspace_id)


@router.post("/roles", status_code=201)
def create_role(body: RoleBody, m: WorkspaceMember = Depends(membership("roles.create")), user: User = Depends(current_user), db: Db = Depends(get_db)):
    key = A.slug(body.name)
    if not key or key in SYSTEM or db.scalar(select(RoleDef.id).where(RoleDef.workspace_id == m.workspace_id, RoleDef.key == key)):
        raise ApiError(409, "duplicate", "A role with that name already exists")
    perms = _check_perms(m, body.permissions)
    db.add(RoleDef(workspace_id=m.workspace_id, key=key, name=body.name, permissions=perms))
    audit(db, "role.created", user, m.workspace_id, key=key, permissions=perms)
    db.flush()
    return next(r for r in A.role_list(db, m.workspace_id) if r["key"] == key)


@router.put("/roles/{key}")
def edit_role(key: str, body: RoleBody, m: WorkspaceMember = Depends(membership("roles.edit")), user: User = Depends(current_user), db: Db = Depends(get_db)):
    if key in ADMIN_LEVEL:
        raise ApiError(400, "locked", "Admin roles always have every permission")
    if key == m.role and m.role not in ADMIN_LEVEL:
        raise ApiError(403, "self_change", "You can't edit your own role")
    perms = _check_perms(m, body.permissions)
    row = db.scalar(select(RoleDef).where(RoleDef.workspace_id == m.workspace_id, RoleDef.key == key))
    if not row and key not in SYSTEM:
        raise ApiError(404, "not_found", "Role not found")
    old = A.role_perms(db, m.workspace_id, key)
    if not row:  # first edit of a system role stores a workspace-specific copy
        row = RoleDef(workspace_id=m.workspace_id, key=key, name=LABELS[Role(key)], permissions=[])
        db.add(row)
    row.permissions = perms
    if key not in SYSTEM:
        row.name = body.name
    audit(db, "role.permissions_changed", user, m.workspace_id, key=key, added=sorted(set(perms) - old), removed=sorted(old - set(perms)))
    db.flush()
    return next(r for r in A.role_list(db, m.workspace_id) if r["key"] == key)


@router.delete("/roles/{key}", status_code=204)
def delete_role(key: str, m: WorkspaceMember = Depends(membership("roles.delete")), user: User = Depends(current_user), db: Db = Depends(get_db)):
    row = db.scalar(select(RoleDef).where(RoleDef.workspace_id == m.workspace_id, RoleDef.key == key))
    if not row:
        raise ApiError(404, "not_found", "Role not found")
    if key not in SYSTEM and db.scalar(select(WorkspaceMember.id).where(WorkspaceMember.workspace_id == m.workspace_id, WorkspaceMember.role == key)):
        raise ApiError(409, "in_use", "Reassign the members with this role first")
    audit(db, "role.deleted" if key not in SYSTEM else "role.reset", user, m.workspace_id, key=key)
    db.delete(row)  # for a system role this restores the built-in defaults


# ---------------- people ----------------
def _person(m: WorkspaceMember, names: dict, teams: dict, brands: dict) -> dict:
    return {"id": m.id, "user_id": m.user_id, "name": m.user.full_name, "email": m.user.email, "role": m.role, "role_name": LABELS.get(m.role, names.get(m.role, m.role)),
            "team_id": m.team_id, "team_name": teams.get(m.team_id, ""), "manager_id": m.manager_id, "active": m.active and m.user.is_active, "overrides": m.overrides or {},
            "brand_ids": m.brand_ids, "brand_names": [brands[b] for b in map(uuid.UUID, m.brand_ids or []) if b in brands] if m.brand_ids is not None else None, "campaign_ids": m.campaign_ids}


@router.get("/people")
def people(m: WorkspaceMember = Depends(membership("users.view")), db: Db = Depends(get_db)):
    visible = A.reports_scope(db, m)  # admin-level sees everyone; others only their own team and reports
    rows = db.scalars(select(WorkspaceMember).where(WorkspaceMember.workspace_id == m.workspace_id).order_by(WorkspaceMember.created_at)).unique().all()
    names = {r["key"]: r["name"] for r in A.role_list(db, m.workspace_id)}
    teams = {t.id: t.name for t in db.scalars(select(Team).where(Team.workspace_id == m.workspace_id))}
    brands = {b.id: b.name for b in db.scalars(select(Brand).where(Brand.workspace_id == m.workspace_id))}
    return [_person(r, names, teams, brands) for r in rows if visible is None or r.user_id in visible]


class PersonPatch(BaseModel):
    role: str | None = Field(None, max_length=40)
    team_id: uuid.UUID | None = None
    manager_id: uuid.UUID | None = None
    active: bool | None = None
    brand_ids: list[uuid.UUID] | None = None
    campaign_ids: list[uuid.UUID] | None = None
    overrides: dict[str, bool] | None = None


@router.get("/people/{member_id}")
def person(member_id: uuid.UUID, m: WorkspaceMember = Depends(membership("users.view")), db: Db = Depends(get_db)):
    t = _member(db, m, member_id)
    data = _person(t, {r["key"]: r["name"] for r in A.role_list(db, m.workspace_id)}, {x.id: x.name for x in db.scalars(select(Team).where(Team.workspace_id == m.workspace_id))},
                   {b.id: b.name for b in db.scalars(select(Brand).where(Brand.workspace_id == m.workspace_id))})
    base = A.role_perms(db, m.workspace_id, t.role)
    return {**data, "role_permissions": sorted(base), "effective": sorted(A.effective(db, t))}


def _member(db: Db, actor: WorkspaceMember, mid: uuid.UUID) -> WorkspaceMember:
    t = db.get(WorkspaceMember, mid)
    if not t or t.workspace_id != actor.workspace_id:
        raise ApiError(404, "not_found", "Member not found")
    return t


@router.patch("/people/{member_id}")
def update_person(member_id: uuid.UUID, body: PersonPatch, m: WorkspaceMember = Depends(membership("users.edit")), user: User = Depends(current_user), db: Db = Depends(get_db)):
    t = _member(db, m, member_id)
    d = body.model_dump(exclude_unset=True)
    wid = m.workspace_id
    if t.role == Role.owner:
        raise ApiError(400, "owner_immutable", "The workspace owner can't be changed")
    if "role" in d or "overrides" in d:
        if "roles.assign" not in m.perms:  # type: ignore[attr-defined]
            raise ApiError(403, "forbidden", "You don't have permission to assign roles or permissions")
    new_role = d.get("role")
    if new_role is not None:
        if new_role == Role.owner or not A.role_exists(db, wid, new_role):
            raise ApiError(422, "validation_error", "Unknown or unassignable role")
    grants = {k for k, v in (d.get("overrides") or {}).items() if v}
    bad = set(d.get("overrides") or {}) - ALL
    if bad:
        raise ApiError(422, "validation_error", f"Unknown permissions: {', '.join(sorted(bad))}")
    A.guard_target(db, m, t, new_role=new_role, grants=grants)  # also blocks self-edits and escalation
    if (new_role and new_role not in ADMIN_LEVEL or d.get("active") is False) and A.last_admin(db, t):
        raise ApiError(409, "last_admin", "The workspace must keep at least one active Admin")
    for key, model in (("team_id", Team),):
        if d.get(key) and not db.scalar(select(model.id).where(model.id == d[key], model.workspace_id == wid)):
            raise ApiError(404, "not_found", "Team not found")
    if d.get("manager_id") and not db.scalar(select(WorkspaceMember.id).where(WorkspaceMember.workspace_id == wid, WorkspaceMember.user_id == d["manager_id"])):
        raise ApiError(404, "not_found", "Manager not found")
    for key, model in (("brand_ids", Brand), ("campaign_ids", Campaign)):
        ids = d.get(key)
        if ids and len(set(db.scalars(select(model.id).where(model.workspace_id == wid, model.id.in_(ids))))) != len(set(ids)):
            raise ApiError(404, "not_found", "Client or project not found")
        if key == "brand_ids" and m.scope is not None and (ids is None and key in d or ids and not set(ids) <= m.scope):  # type: ignore[attr-defined]
            raise ApiError(403, "forbidden", "You can only grant access to clients you have")
    before = {k: getattr(t, k) for k in d}
    for k, v in d.items():
        if k in ("brand_ids", "campaign_ids"):
            v = None if v is None else [str(x) for x in v]
        if k == "overrides":
            v = {a: b for a, b in v.items() if b is not None}
        setattr(t, k, v)
    audit(db, "member.access_changed", user, wid, target=str(t.user_id), email=t.user.email,
          changes={k: {"old": _j(before[k]), "new": _j(getattr(t, k))} for k in d if _j(before[k]) != _j(getattr(t, k))})
    db.flush()
    return person(member_id, m, db)


def _j(v):
    return [str(x) for x in v] if isinstance(v, list) else str(v) if isinstance(v, uuid.UUID) else v


# ---------------- teams ----------------
class TeamBody(BaseModel):
    name: Name
    manager_id: uuid.UUID | None = None
    lead_id: uuid.UUID | None = None


def _team_out(t: Team) -> dict:
    return {"id": t.id, "name": t.name, "manager_id": t.manager_id, "lead_id": t.lead_id}


@router.get("/teams")
def teams(m: WorkspaceMember = Depends(membership("team.view")), db: Db = Depends(get_db)):
    q = select(Team).where(Team.workspace_id == m.workspace_id).order_by(Team.name)
    return [_team_out(t) for t in db.scalars(q) if m.role in ADMIN_LEVEL or t.id == m.team_id or t.manager_id == m.user_id]


def _team_refs(db: Db, wid: uuid.UUID, body: TeamBody) -> None:
    for u in (body.manager_id, body.lead_id):
        if u and not db.scalar(select(WorkspaceMember.id).where(WorkspaceMember.workspace_id == wid, WorkspaceMember.user_id == u)):
            raise ApiError(404, "not_found", "Member not found")


@router.post("/teams", status_code=201)
def create_team(body: TeamBody, m: WorkspaceMember = Depends(membership("team.create")), user: User = Depends(current_user), db: Db = Depends(get_db)):
    if db.scalar(select(Team.id).where(Team.workspace_id == m.workspace_id, Team.name == body.name)):
        raise ApiError(409, "duplicate", "A team with that name already exists")
    _team_refs(db, m.workspace_id, body)
    t = Team(workspace_id=m.workspace_id, **body.model_dump())
    db.add(t)
    db.flush()
    audit(db, "team.created", user, m.workspace_id, name=t.name)
    return _team_out(t)


def _team(db: Db, m: WorkspaceMember, tid: uuid.UUID) -> Team:
    t = db.get(Team, tid)
    if not t or t.workspace_id != m.workspace_id or (m.role not in ADMIN_LEVEL and t.manager_id != m.user_id):
        raise ApiError(404, "not_found", "Team not found")
    return t


@router.patch("/teams/{team_id}")
def edit_team(team_id: uuid.UUID, body: TeamBody, m: WorkspaceMember = Depends(membership("team.edit")), user: User = Depends(current_user), db: Db = Depends(get_db)):
    t = _team(db, m, team_id)
    _team_refs(db, m.workspace_id, body)
    if m.role not in ADMIN_LEVEL and body.manager_id != t.manager_id:
        raise ApiError(403, "forbidden", "Only an Admin can reassign a team's manager")
    for k, v in body.model_dump().items():
        setattr(t, k, v)
    audit(db, "team.updated", user, m.workspace_id, team=str(t.id), manager=str(t.manager_id), lead=str(t.lead_id))
    return _team_out(t)


@router.delete("/teams/{team_id}", status_code=204)
def delete_team(team_id: uuid.UUID, m: WorkspaceMember = Depends(membership("team.delete")), user: User = Depends(current_user), db: Db = Depends(get_db)):
    t = _team(db, m, team_id)
    audit(db, "team.deleted", user, m.workspace_id, name=t.name)
    db.delete(t)


# ---------------- audit ----------------
@router.get("/audit")
def audit_log(m: WorkspaceMember = Depends(membership("settings.manage")), db: Db = Depends(get_db)):
    rows = db.scalars(select(ActivityLog).where(ActivityLog.workspace_id == m.workspace_id, ActivityLog.action.like("role.%") | ActivityLog.action.like("member.%") | ActivityLog.action.like("team.%")
                                                | ActivityLog.action.like("admin.%")).order_by(ActivityLog.created_at.desc()).limit(200)).all()
    who = {u.id: u.full_name for u in db.scalars(select(User).where(User.id.in_({r.user_id for r in rows if r.user_id})))}
    return [{"id": r.id, "action": r.action, "actor": who.get(r.user_id, ""), "detail": r.detail, "at": r.created_at} for r in rows]
