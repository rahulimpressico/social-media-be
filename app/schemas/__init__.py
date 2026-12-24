import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints

from app.core.permissions import Role

Password = Annotated[str, StringConstraints(min_length=10, max_length=128)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class AccessTokenOut(BaseModel):
    access_token: str


class UserOut(Out):
    id: uuid.UUID
    email: str
    full_name: str
    timezone: str
    email_verified: bool
    is_super_admin: bool


class ProfileIn(BaseModel):
    full_name: Name | None = None
    timezone: str | None = Field(None, max_length=64)


class PasswordChangeIn(BaseModel):
    current_password: str
    new_password: Password


class SessionOut(Out):
    id: uuid.UUID
    user_agent: str
    ip: str
    created_at: datetime
    last_used_at: datetime
    current: bool = False


class WorkspaceIn(BaseModel):
    name: Name
    timezone: str = "UTC"


class WorkspaceUpdate(BaseModel):
    name: Name | None = None
    timezone: str | None = None


class WorkspaceOut(Out):
    id: uuid.UUID
    name: str
    slug: str
    timezone: str
    role: str | None = None


class MemberOut(Out):
    id: uuid.UUID
    user_id: uuid.UUID
    role: str
    email: str
    full_name: str


class RoleIn(BaseModel):
    role: str = Field(min_length=1, max_length=40)


class ActivityOut(Out):
    id: uuid.UUID
    action: str
    detail: dict
    user_id: uuid.UUID | None
    created_at: datetime
