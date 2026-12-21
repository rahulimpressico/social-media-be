"""notes, references, strategies, ideas, tasks, campaigns, research, brand guidelines, versions, relationships

Revision ID: 0010
Revises: 0009
"""
import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"

FK = sa.ForeignKey
J = sa.JSON


def base(*cols, ws=True, idx=True):
    out = [sa.Column("id", sa.Uuid(), primary_key=True), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False)]
    if ws:
        out.append(sa.Column("workspace_id", sa.Uuid(), FK("workspaces.id", ondelete="CASCADE"), nullable=False, index=idx))
    return [*out, *cols]


S = lambda n, d=None, null=False: sa.Column(n, sa.String(d), nullable=null)  # noqa: E731
FKC = lambda n, t, d="SET NULL", idx=False: sa.Column(n, sa.Uuid(), FK(f"{t}.id", ondelete=d), index=idx)  # noqa: E731
UP = lambda: sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False)  # noqa: E731
TS = lambda: sa.Column("tags", J, nullable=False)  # noqa: E731


def upgrade() -> None:
    op.create_table("work_notes", *base(S("title", 200), S("body", 20000), S("note_type", 20), S("category", 60), TS(), sa.Column("pinned", sa.Boolean, nullable=False), sa.Column("favourite", sa.Boolean, nullable=False),
                    FKC("brand_id", "brands", idx=True), FKC("competitor_id", "competitors"), FKC("created_by", "users"), UP()))
    op.create_table("reference_items", *base(S("title", 200), S("url", 1000), S("platform", 20), S("description", 4000), S("observations", 8000), S("category", 60), TS(), sa.Column("favourite", sa.Boolean, nullable=False),
                    FKC("brand_id", "brands", idx=True), FKC("competitor_id", "competitors"), FKC("media_id", "media_assets"), FKC("created_by", "users"), UP()))
    op.create_table("strategies", *base(S("strategy_type", 20), S("name", 200), S("objective", 1000), S("description", 8000), S("target_audience", 2000), S("positioning", 2000), sa.Column("pillars", J, nullable=False), sa.Column("platforms", J, nullable=False),
                    sa.Column("goals", J, nullable=False), sa.Column("start_date", sa.Date()), sa.Column("end_date", sa.Date()), S("action_plan", 8000), S("notes", 8000), S("status", 12), FKC("brand_id", "brands", idx=True),
                    sa.Column("version", sa.Integer, nullable=False), FKC("created_by", "users"), UP()))
    op.create_table("item_versions", *base(S("entity_type", 20), sa.Column("entity_id", sa.Uuid(), nullable=False), sa.Column("version", sa.Integer, nullable=False), sa.Column("snapshot", J, nullable=False), FKC("created_by", "users"), idx=False))
    op.create_index("ix_versions_entity", "item_versions", ["entity_type", "entity_id"])
    op.create_table("content_ideas", *base(S("title", 200), S("description", 4000), S("platform", 20), S("format", 20), S("pillar", 120), S("hook", 300), S("creative_instructions", 4000), S("priority", 10), TS(), S("status", 12),
                    FKC("brand_id", "brands", idx=True), FKC("created_by", "users"), UP()))
    op.create_table("tasks", *base(S("title", 200), S("description", 4000), FKC("assignee_id", "users", idx=True), sa.Column("due_date", sa.Date()), S("priority", 10), S("category", 60), S("status", 12),
                    sa.Column("reminder_at", sa.DateTime(timezone=True)), sa.Column("completed_at", sa.DateTime(timezone=True)), FKC("brand_id", "brands"), FKC("created_by", "users"), UP(), idx=False))
    op.create_index("ix_tasks_ws_status", "tasks", ["workspace_id", "status"])
    op.create_table("campaigns", *base(S("name", 200), FKC("brand_id", "brands", idx=True), S("objective", 1000), S("description", 8000), S("target_audience", 2000), sa.Column("start_date", sa.Date()), sa.Column("end_date", sa.Date()),
                    S("budget_notes", 2000), sa.Column("platforms", J, nullable=False), S("status", 12), sa.Column("version", sa.Integer, nullable=False), FKC("created_by", "users"), UP()))
    op.create_table("brand_guidelines", *base(sa.Column("brand_id", sa.Uuid(), FK("brands.id", ondelete="CASCADE"), nullable=False, unique=True), S("guidelines", 10000), sa.Column("color_palette", J, nullable=False), S("marketing_goals", 4000),
                    sa.Column("important_links", J, nullable=False), FKC("logo_media_id", "media_assets"), sa.Column("visual_media_ids", J, nullable=False), UP()))
    op.create_table("research_items", *base(S("title", 200), S("kind", 24), S("summary", 20000), S("observations", 8000), S("category", 60), TS(), sa.Column("source_urls", J, nullable=False), FKC("brand_id", "brands", idx=True), FKC("competitor_id", "competitors"),
                    S("file_key", 300), S("file_name", 255), S("file_mime", 120), sa.Column("file_size", sa.Integer, nullable=False), sa.Column("version", sa.Integer, nullable=False), FKC("created_by", "users"), UP()))
    op.create_table("module_relationships", *base(S("a_type", 20), sa.Column("a_id", sa.Uuid(), nullable=False), S("b_type", 20), sa.Column("b_id", sa.Uuid(), nullable=False), FKC("created_by", "users"),
                    sa.UniqueConstraint("workspace_id", "a_type", "a_id", "b_type", "b_id"), idx=False))
    op.create_index("ix_rel_a", "module_relationships", ["workspace_id", "a_type", "a_id"])
    op.create_index("ix_rel_b", "module_relationships", ["workspace_id", "b_type", "b_id"])


def downgrade() -> None:
    for t in ("module_relationships", "research_items", "brand_guidelines", "campaigns", "tasks", "content_ideas", "item_versions", "strategies", "reference_items", "work_notes"):
        op.drop_table(t)
