import uuid
from datetime import UTC, date, datetime

from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy import CheckConstraint, JSON, LargeBinary, Boolean, Date, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.session import Base


def _now() -> datetime:
    return datetime.now(UTC)


class _Mixin:
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class User(_Mixin, Base):
    __tablename__ = "users"
    # The database itself guarantees a single primary Super Admin.
    __table_args__ = (Index("uq_single_super_admin", "is_super_admin", unique=True, postgresql_where=text("is_super_admin"), sqlite_where=text("is_super_admin")),)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)  # stored lowercased
    password_hash: Mapped[str] = mapped_column(String(255))
    full_name: Mapped[str] = mapped_column(String(200))
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    is_super_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Session(_Mixin, Base):
    """A login session. Refresh tokens belong to a session; revoking the session kills the access token too."""
    __tablename__ = "sessions"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    user_agent: Mapped[str] = mapped_column(String(300), default="")
    ip: Mapped[str] = mapped_column(String(64), default="")
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RefreshToken(_Mixin, Base):
    __tablename__ = "refresh_tokens"
    session_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("sessions.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # set on rotation; reuse => revoke session


class Workspace(_Mixin, Base):
    __tablename__ = "workspaces"
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(140), unique=True)
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))


class WorkspaceMember(_Mixin, Base):
    __tablename__ = "workspace_members"
    __table_args__ = (UniqueConstraint("workspace_id", "user_id"),)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(40))  # a system Role key or a custom RoleDef.key
    team_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("teams.id", ondelete="SET NULL"), index=True)
    manager_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))  # the user who manages this member
    overrides: Mapped[dict] = mapped_column(JSON, default=dict)  # {"tasks.delete": true, "reports.view": false}: individual grants/denies on top of the role
    active: Mapped[bool] = mapped_column(Boolean, default=True)  # workspace-level account status
    brand_ids: Mapped[list | None] = mapped_column(JSON)  # clients this member may access; None = unrestricted (legacy members)
    campaign_ids: Mapped[list | None] = mapped_column(JSON)  # projects (campaigns) this member may access; None = unrestricted
    user: Mapped[User] = relationship(lazy="joined", foreign_keys=[user_id])


class Team(_Mixin, Base):
    __tablename__ = "teams"
    __table_args__ = (UniqueConstraint("workspace_id", "name"),)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    manager_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    lead_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class RoleDef(_Mixin, Base):
    """Per-workspace role definition: a custom role, or an edit of a system role's default permissions."""
    __tablename__ = "roles"
    __table_args__ = (UniqueConstraint("workspace_id", "key"),)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(80))
    permissions: Mapped[list] = mapped_column(JSON, default=list)


class ActivityLog(_Mixin, Base):
    """Audit trail; every important mutation writes one."""
    __tablename__ = "activity_logs"
    __table_args__ = (Index("ix_activity_ws_created", "workspace_id", "created_at"),)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(60))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


# ---- brands and media (shared by research features) ----
class Brand(_Mixin, Base):
    __tablename__ = "brands"
    __table_args__ = (UniqueConstraint("workspace_id", "name"),)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    website: Mapped[str] = mapped_column(String(500), default="")
    industry: Mapped[str] = mapped_column(String(120), default="")
    description: Mapped[str] = mapped_column(String(2000), default="")


class MediaFolder(_Mixin, Base):
    __tablename__ = "media_folders"
    __table_args__ = (UniqueConstraint("workspace_id", "name"),)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))


class MediaAsset(_Mixin, Base):
    __tablename__ = "media_assets"
    __table_args__ = (Index("ix_media_ws_created", "workspace_id", "created_at"),)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    folder_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("media_folders.id", ondelete="SET NULL"))
    brand_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("brands.id", ondelete="SET NULL"))
    filename: Mapped[str] = mapped_column(String(255))
    mime: Mapped[str] = mapped_column(String(60))
    size: Mapped[int] = mapped_column(Integer)
    storage_key: Mapped[str] = mapped_column(String(200), unique=True)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    uploaded_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))


class BrandKnowledgeProfile(_Mixin, Base):
    """What we know about the user's business. `data` holds the fields; `edited_fields` are user-owned and never overwritten by re-extraction."""
    __tablename__ = "brand_knowledge_profiles"
    brand_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("brands.id", ondelete="CASCADE"), unique=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    edited_fields: Mapped[list] = mapped_column(JSON, default=list)
    sources: Mapped[list] = mapped_column(JSON, default=list)  # [{url, fetched_at}] pages the extraction was based on
    status: Mapped[str] = mapped_column(String(20), default="empty")  # empty | extracted | edited
    extracted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class Competitor(_Mixin, Base):
    __tablename__ = "competitors"
    __table_args__ = (UniqueConstraint("brand_id", "name"),)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    brand_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("brands.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    website: Mapped[str] = mapped_column(String(500), default="")
    industry: Mapped[str] = mapped_column(String(120), default="")
    description: Mapped[str] = mapped_column(String(2000), default="")
    research_status: Mapped[str] = mapped_column(String(20), default="not_researched")
    last_researched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    profiles: Mapped[list["CompetitorPlatformProfile"]] = relationship(cascade="all, delete-orphan", lazy="selectin", order_by="CompetitorPlatformProfile.created_at")


class CompetitorPlatformProfile(_Mixin, Base):
    __tablename__ = "competitor_platform_profiles"
    __table_args__ = (UniqueConstraint("competitor_id", "platform", "canonical_url"),)
    competitor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("competitors.id", ondelete="CASCADE"), index=True)
    platform: Mapped[str] = mapped_column(String(20))  # instagram | facebook | linkedin | youtube | tiktok
    handle: Mapped[str] = mapped_column(String(200), default="")
    canonical_url: Mapped[str] = mapped_column(String(500))


class AiUsageLog(_Mixin, Base):
    """Token accounting. Cost is intentionally not computed: we don't hard-code vendor prices."""
    __tablename__ = "ai_usage_logs"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    feature: Mapped[str] = mapped_column(String(60))
    model: Mapped[str] = mapped_column(String(80))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)


class Calendar(_Mixin, Base):
    """A named content plan (e.g. 'Q1 Launch'). A brand can have many. Planning only: nothing is published from here."""
    __tablename__ = "calendars"
    __table_args__ = (Index("ix_calendars_ws", "workspace_id"),)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    brand_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("brands.id", ondelete="SET NULL"))
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(2000), default="")
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(10), default="draft")  # draft | active | archived
    notes: Mapped[str] = mapped_column(String(8000), default="")  # calendar-specific notes and instructions
    posting_rules: Mapped[str] = mapped_column(String(4000), default="")  # brand-specific posting rules
    requires_approval: Mapped[bool] = mapped_column(Boolean, default=False)
    layout: Mapped[str] = mapped_column(String(10), default="classic")  # classic = fixed post fields | sheet = flexible spreadsheet
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class CalendarEntry(_Mixin, Base):
    __tablename__ = "calendar_entries"
    __table_args__ = (UniqueConstraint("calendar_id", "seq"), Index("ix_entries_ws_date", "workspace_id", "planned_date"))
    calendar_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("calendars.id", ondelete="CASCADE"), index=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)  # Post ID is P-{seq:03d}, unique per calendar
    planned_date: Mapped[date] = mapped_column(Date)
    post_type: Mapped[str] = mapped_column(String(20), default="image")
    platforms: Mapped[list] = mapped_column(JSON, default=list)
    platform_times: Mapped[dict] = mapped_column(JSON, default=dict)  # {platform: "HH:MM"}
    hook: Mapped[str] = mapped_column(String(300), default="")
    description: Mapped[str] = mapped_column(String(4000), default="")
    caption: Mapped[str] = mapped_column(String(4000), default="")
    hashtags: Mapped[str] = mapped_column(String(1000), default="")
    objective: Mapped[str] = mapped_column(String(500), default="")
    creative_direction: Mapped[str] = mapped_column(String(4000), default="")
    media_ids: Mapped[list] = mapped_column(JSON, default=list)
    tasks: Mapped[list] = mapped_column(JSON, default=list)  # [{id, title, done}] content production tasks
    status: Mapped[str] = mapped_column(String(20), default="draft")
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class CalendarEvent(_Mixin, Base):
    """Calendar history: who changed what, and when."""
    __tablename__ = "calendar_events"
    calendar_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("calendars.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(30))
    summary: Mapped[str] = mapped_column(String(300), default="")


class AiKey(_Mixin, Base):
    """A workspace's own AI provider key. Two slots per workspace: 'free' (small tasks) and 'paid' (heavier tasks). Key is encrypted at rest."""
    __tablename__ = "ai_keys"
    __table_args__ = (UniqueConstraint("workspace_id", "tier"),)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    tier: Mapped[str] = mapped_column(String(10))  # free | paid
    provider: Mapped[str] = mapped_column(String(20))
    model: Mapped[str] = mapped_column(String(80), default="")
    api_key_enc: Mapped[str] = mapped_column(String(1000))


class Note(_Mixin, Base):
    """A user's note or reference link attached to exactly one manual-entry item. One real FK per entity type so deletes cascade."""
    __tablename__ = "notes"
    __table_args__ = (
        Index("ix_notes_ws_created", "workspace_id", "created_at"),
        CheckConstraint(
            "(CASE WHEN brand_id IS NOT NULL THEN 1 ELSE 0 END + CASE WHEN competitor_id IS NOT NULL THEN 1 ELSE 0 END + CASE WHEN media_asset_id IS NOT NULL THEN 1 ELSE 0 END"
            " + CASE WHEN calendar_id IS NOT NULL THEN 1 ELSE 0 END + CASE WHEN calendar_entry_id IS NOT NULL THEN 1 ELSE 0 END) = 1",
            name="ck_notes_one_entity",
        ),
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    brand_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("brands.id", ondelete="CASCADE"), index=True)
    competitor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("competitors.id", ondelete="CASCADE"), index=True)
    media_asset_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("media_assets.id", ondelete="CASCADE"), index=True)
    calendar_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("calendars.id", ondelete="CASCADE"), index=True)
    calendar_entry_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("calendar_entries.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # note | reference
    title: Mapped[str] = mapped_column(String(200), default="")
    body: Mapped[str] = mapped_column(String(8000), default="")
    url: Mapped[str] = mapped_column(String(1000), default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


# ---- workspace modules: notes, references, strategies, ideas, tasks, campaigns, research, guidelines, links ----
class WorkNote(_Mixin, Base):
    """Standalone note (not to be confused with `Note`, the small note/link attached to a single item)."""
    __tablename__ = "work_notes"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(String(20000), default="")  # markdown
    note_type: Mapped[str] = mapped_column(String(20), default="personal")  # personal | brand | competitor | meeting | research | client_feedback
    category: Mapped[str] = mapped_column(String(60), default="")
    tags: Mapped[list] = mapped_column(JSON, default=list)
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    favourite: Mapped[bool] = mapped_column(Boolean, default=False)
    brand_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("brands.id", ondelete="SET NULL"), index=True)
    competitor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("competitors.id", ondelete="SET NULL"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class ReferenceItem(_Mixin, Base):
    __tablename__ = "reference_items"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    url: Mapped[str] = mapped_column(String(1000), default="")
    platform: Mapped[str] = mapped_column(String(20), default="other")
    description: Mapped[str] = mapped_column(String(4000), default="")
    observations: Mapped[str] = mapped_column(String(8000), default="")
    category: Mapped[str] = mapped_column(String(60), default="")
    tags: Mapped[list] = mapped_column(JSON, default=list)
    favourite: Mapped[bool] = mapped_column(Boolean, default=False)
    brand_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("brands.id", ondelete="SET NULL"), index=True)
    competitor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("competitors.id", ondelete="SET NULL"))
    media_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("media_assets.id", ondelete="SET NULL"))  # screenshot / design file from the Media Library
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class Strategy(_Mixin, Base):
    __tablename__ = "strategies"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    strategy_type: Mapped[str] = mapped_column(String(20), default="social")  # brand | social | competitor | monthly | campaign | platform
    name: Mapped[str] = mapped_column(String(200))
    objective: Mapped[str] = mapped_column(String(1000), default="")
    description: Mapped[str] = mapped_column(String(8000), default="")
    target_audience: Mapped[str] = mapped_column(String(2000), default="")
    positioning: Mapped[str] = mapped_column(String(2000), default="")
    pillars: Mapped[list] = mapped_column(JSON, default=list)
    platforms: Mapped[list] = mapped_column(JSON, default=list)
    goals: Mapped[list] = mapped_column(JSON, default=list)  # [{metric, target}]
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    action_plan: Mapped[str] = mapped_column(String(8000), default="")
    notes: Mapped[str] = mapped_column(String(8000), default="")
    status: Mapped[str] = mapped_column(String(12), default="draft")  # draft | active | completed | archived
    brand_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("brands.id", ondelete="SET NULL"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class ItemVersion(_Mixin, Base):
    """History of an item's content: one row per saved state. Used by strategies, campaigns and research."""
    __tablename__ = "item_versions"
    __table_args__ = (Index("ix_versions_entity", "entity_type", "entity_id"),)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    entity_type: Mapped[str] = mapped_column(String(20))
    entity_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    version: Mapped[int] = mapped_column(Integer)
    snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class ContentIdea(_Mixin, Base):
    __tablename__ = "content_ideas"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(String(4000), default="")
    platform: Mapped[str] = mapped_column(String(20), default="other")
    format: Mapped[str] = mapped_column(String(20), default="image")
    pillar: Mapped[str] = mapped_column(String(120), default="")
    hook: Mapped[str] = mapped_column(String(300), default="")
    creative_instructions: Mapped[str] = mapped_column(String(4000), default="")
    priority: Mapped[str] = mapped_column(String(10), default="medium")
    tags: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(12), default="new")  # new | shortlisted | planned | used | rejected
    brand_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("brands.id", ondelete="SET NULL"), index=True)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class Task(_Mixin, Base):
    __tablename__ = "tasks"
    __table_args__ = (Index("ix_tasks_ws_status", "workspace_id", "status"),)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(String(4000), default="")
    assignee_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    due_date: Mapped[date | None] = mapped_column(Date)
    priority: Mapped[str] = mapped_column(String(10), default="medium")
    category: Mapped[str] = mapped_column(String(60), default="")
    status: Mapped[str] = mapped_column(String(12), default="pending")  # pending | in_progress | completed
    reminder_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # shown in-app once due; no email
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    brand_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("brands.id", ondelete="SET NULL"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class Campaign(_Mixin, Base):
    __tablename__ = "campaigns"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    brand_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("brands.id", ondelete="SET NULL"), index=True)
    objective: Mapped[str] = mapped_column(String(1000), default="")
    description: Mapped[str] = mapped_column(String(8000), default="")
    target_audience: Mapped[str] = mapped_column(String(2000), default="")
    start_date: Mapped[date | None] = mapped_column(Date)
    end_date: Mapped[date | None] = mapped_column(Date)
    budget_notes: Mapped[str] = mapped_column(String(2000), default="")
    platforms: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(12), default="planning")  # planning | active | paused | completed
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class BrandGuideline(_Mixin, Base):
    """Manual brand-kit data. Profile fields (audience, positioning, voice, products) already live in BrandKnowledgeProfile."""
    __tablename__ = "brand_guidelines"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    brand_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("brands.id", ondelete="CASCADE"), unique=True)
    guidelines: Mapped[str] = mapped_column(String(10000), default="")
    color_palette: Mapped[list] = mapped_column(JSON, default=list)  # ["#0b8577", ...]
    marketing_goals: Mapped[str] = mapped_column(String(4000), default="")
    important_links: Mapped[list] = mapped_column(JSON, default=list)  # [{label, url}]
    logo_media_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("media_assets.id", ondelete="SET NULL"))
    visual_media_ids: Mapped[list] = mapped_column(JSON, default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class ResearchItem(_Mixin, Base):
    __tablename__ = "research_items"
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(24), default="report")  # report | competitor_observation | industry | article | document
    summary: Mapped[str] = mapped_column(String(20000), default="")
    observations: Mapped[str] = mapped_column(String(8000), default="")
    category: Mapped[str] = mapped_column(String(60), default="")
    tags: Mapped[list] = mapped_column(JSON, default=list)
    source_urls: Mapped[list] = mapped_column(JSON, default=list)
    brand_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("brands.id", ondelete="SET NULL"), index=True)
    competitor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("competitors.id", ondelete="SET NULL"))
    file_key: Mapped[str] = mapped_column(String(300), default="")
    file_name: Mapped[str] = mapped_column(String(255), default="")
    file_mime: Mapped[str] = mapped_column(String(120), default="")
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class ModuleRelationship(_Mixin, Base):
    """Generic many-to-many link between any two records (reference <-> idea <-> strategy <-> post <-> campaign ...).
    Polymorphic, so ids are validated against their tables in the service layer; rows pointing at deleted records are pruned on read."""
    __tablename__ = "module_relationships"
    __table_args__ = (UniqueConstraint("workspace_id", "a_type", "a_id", "b_type", "b_id"), Index("ix_rel_a", "workspace_id", "a_type", "a_id"), Index("ix_rel_b", "workspace_id", "b_type", "b_id"))
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    a_type: Mapped[str] = mapped_column(String(20))
    a_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    b_type: Mapped[str] = mapped_column(String(20))
    b_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


# ---- flexible spreadsheet calendars: columns are rows in calendar_columns, cell values live in one JSON blob per row, so adding a column never needs a migration ----
FlexJSON = JSON().with_variant(JSONB(), "postgresql")


class SheetTab(_Mixin, Base):
    """A worksheet inside a spreadsheet calendar."""
    __tablename__ = "calendar_worksheets"
    calendar_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("calendars.id", ondelete="CASCADE"), index=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(120))
    position: Mapped[int] = mapped_column(Integer, default=0)
    config: Mapped[dict] = mapped_column(FlexJSON, default=dict)  # {date_col, title_col, status_col, carry_date, preamble}


class SheetColumn(_Mixin, Base):
    __tablename__ = "calendar_columns"
    __table_args__ = (UniqueConstraint("worksheet_id", "key"),)
    worksheet_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("calendar_worksheets.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(24))  # stable id used inside row.cells; renaming a column never touches row data
    name: Mapped[str] = mapped_column(String(200))
    type: Mapped[str] = mapped_column(String(20), default="text")
    position: Mapped[int] = mapped_column(Integer, default=0)
    width: Mapped[int] = mapped_column(Integer, default=160)
    hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    required: Mapped[bool] = mapped_column(Boolean, default=False)
    default_value: Mapped[str] = mapped_column(String(1000), default="")
    options: Mapped[list] = mapped_column(FlexJSON, default=list)
    validation: Mapped[dict] = mapped_column(FlexJSON, default=dict)  # {min, max, max_length, pattern}


class SheetRow(_Mixin, Base):
    __tablename__ = "calendar_rows"
    __table_args__ = (Index("ix_calendar_rows_sheet_pos", "worksheet_id", "position"),)
    worksheet_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("calendar_worksheets.id", ondelete="CASCADE"))
    calendar_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("calendars.id", ondelete="CASCADE"), index=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer, default=0)  # gaps of 1000 so inserts rarely renumber
    cells: Mapped[dict] = mapped_column(FlexJSON, default=dict)  # {column key: value}
    links: Mapped[dict] = mapped_column(FlexJSON, default=dict)  # {column key: hyperlink target} when the cell text differs from its link
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class SheetImport(_Mixin, Base):
    """Import history."""
    __tablename__ = "calendar_import_jobs"
    calendar_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("calendars.id", ondelete="CASCADE"), index=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    filename: Mapped[str] = mapped_column(String(255))
    summary: Mapped[dict] = mapped_column(FlexJSON, default=dict)


class UserAiKey(_Mixin, Base):
    """A person's own paid AI key. Private to them: used only for their requests, never shown to admins or teammates."""
    __tablename__ = "user_ai_keys"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    provider: Mapped[str] = mapped_column(String(20))
    model: Mapped[str] = mapped_column(String(80), default="")
    api_key_enc: Mapped[str] = mapped_column(String(1000))


class Comment(_Mixin, Base):
    """A note on any record (post, sheet row, idea, task ...). Review steps are comments too: the latest non-'comment' kind is the record's review state."""
    __tablename__ = "comments"
    __table_args__ = (Index("ix_comments_rec", "workspace_id", "rec_type", "rec_id"),)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    rec_type: Mapped[str] = mapped_column(String(20))
    rec_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    kind: Mapped[str] = mapped_column(String(20), default="comment")  # comment | review_requested | approved | changes_requested
    body: Mapped[str] = mapped_column(String(2000), default="")


class Notification(_Mixin, Base):
    __tablename__ = "notifications"
    __table_args__ = (Index("ix_notifications_user", "user_id", "workspace_id", "read_at"),)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    text: Mapped[str] = mapped_column(String(300))
    href: Mapped[str] = mapped_column(String(200), default="")
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StoredFile(_Mixin, Base):
    """File bytes kept in the database (MEDIA_BACKEND=db), so uploads survive redeploys on hosts with an ephemeral disk."""
    __tablename__ = "stored_files"
    key: Mapped[str] = mapped_column(String(200), unique=True)
    data: Mapped[bytes] = mapped_column(LargeBinary)
