"""Permission catalog and built-in role defaults. Pure data: DB-backed resolution lives in services/access.py.

Permissions are explicit `module.action` keys. Roles are bundles of keys (system defaults here, editable per workspace
via the `roles` table); a member can additionally carry per-user overrides. Admin-level roles always hold everything."""
from enum import StrEnum


class Role(StrEnum):
    owner = "owner"
    admin = "admin"
    manager = "manager"
    team_lead = "team_lead"
    editor = "editor"  # shown as "User / Employee"
    viewer = "viewer"


LABELS = {Role.owner: "Owner", Role.admin: "Admin", Role.manager: "Manager", Role.team_lead: "Team Lead", Role.editor: "User / Employee", Role.viewer: "Viewer"}
ADMIN_LEVEL = {Role.owner.value, Role.admin.value}  # unrestricted, can't be scoped or have permissions removed

CATALOG: dict[str, list[str]] = {
    "dashboard": ["view"],
    "team": ["view", "create", "edit", "delete"],
    "clients": ["view", "create", "edit", "delete"],  # a client is a Brand
    "projects": ["view", "create", "edit", "delete"],
    "campaigns": ["view", "create", "edit", "delete"],  # campaigns are the project entity; projects.* is reserved for a separate model
    "tasks": ["view", "create", "edit", "assign", "delete"],
    "content": ["view", "create", "edit", "delete"],
    "calendar": ["view", "create", "edit", "manage"],
    "approvals": ["review", "approve", "reject"],  # review = team-level stage, approve = final stage
    "media": ["view", "upload", "edit", "delete"],
    "research": ["view", "create", "edit", "delete"],
    "reports": ["view", "export"],
    "settings": ["view", "edit", "manage"],
    "users": ["view", "create", "edit", "delete"],
    "roles": ["view", "create", "edit", "delete", "assign"],
}
ALL: frozenset[str] = frozenset(f"{m}.{a}" for m, acts in CATALOG.items() for a in acts)

# Route-level strings used before the catalog existed -> catalog keys.
LEGACY = {
    "workspace.view": "dashboard.view", "media.write": "media.upload", "research.write": "research.create", "calendar.write": "calendar.edit",
    "comments.write": "content.create", "brands.manage": "clients.edit", "calendar.approve": "approvals.approve", "calendar.manage": "calendar.manage",
    "members.manage": "users.edit", "workspace.update": "settings.edit",
}

_VIEW = {f"{m}.view" for m in ("dashboard", "clients", "projects", "campaigns", "tasks", "content", "calendar", "media", "research")}
_USER = _VIEW | {"tasks.create", "tasks.edit", "content.create", "content.edit", "content.delete", "calendar.create", "calendar.edit", "media.upload", "media.edit",
                 "research.create", "research.edit", "research.delete"}
_LEAD = _USER | {"team.view", "users.view", "tasks.assign", "approvals.review", "reports.view"}
_MANAGER = _LEAD | {"clients.edit", "projects.create", "projects.edit", "campaigns.create", "campaigns.edit", "campaigns.delete", "tasks.delete", "calendar.manage",
                    "approvals.approve", "approvals.reject", "reports.export", "media.delete", "settings.view", "roles.view", "roles.assign", "team.edit", "users.edit"}
DEFAULTS: dict[str, frozenset[str]] = {Role.viewer: frozenset(_VIEW), Role.editor: frozenset(_USER), Role.team_lead: frozenset(_LEAD), Role.manager: frozenset(_MANAGER)}
