from enum import StrEnum


class Role(StrEnum):
    owner = "owner"
    admin = "admin"
    manager = "manager"  # Social Media Manager
    editor = "editor"
    viewer = "viewer"


# Super Admin is a platform-level flag on User, not a workspace role.
# Permissions are cumulative up the ladder; later phases add theirs here.
_VIEWER = {"workspace.view"}
_EDITOR = _VIEWER | {"media.write", "research.write", "calendar.write"}
_MANAGER = _EDITOR | {"brands.manage", "calendar.approve", "calendar.manage"}
_ADMIN = _MANAGER | {"members.manage", "workspace.update"}
_OWNER = _ADMIN | {"workspace.delete", "members.manage_admins"}

PERMISSIONS: dict[Role, set[str]] = {Role.viewer: _VIEWER, Role.editor: _EDITOR, Role.manager: _MANAGER, Role.admin: _ADMIN, Role.owner: _OWNER}
RANK = {Role.viewer: 0, Role.editor: 1, Role.manager: 2, Role.admin: 3, Role.owner: 4}


def can(role: Role, perm: str) -> bool:
    return perm in PERMISSIONS[role]
