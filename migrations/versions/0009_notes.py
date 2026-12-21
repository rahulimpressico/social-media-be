"""notes and reference links on manual-entry items

Revision ID: 0009
Revises: 0008
"""
import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"

ENTITY_COLS = [("brand_id", "brands"), ("competitor_id", "competitors"), ("media_asset_id", "media_assets"), ("calendar_id", "calendars"), ("calendar_entry_id", "calendar_entries")]


def upgrade() -> None:
    op.create_table(
        "notes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        *[sa.Column(c, sa.Uuid(), sa.ForeignKey(f"{t}.id", ondelete="CASCADE")) for c, t in ENTITY_COLS],
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.String(8000), nullable=False),
        sa.Column("url", sa.String(1000), nullable=False),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "(CASE WHEN brand_id IS NOT NULL THEN 1 ELSE 0 END + CASE WHEN competitor_id IS NOT NULL THEN 1 ELSE 0 END + CASE WHEN media_asset_id IS NOT NULL THEN 1 ELSE 0 END"
            " + CASE WHEN calendar_id IS NOT NULL THEN 1 ELSE 0 END + CASE WHEN calendar_entry_id IS NOT NULL THEN 1 ELSE 0 END) = 1",
            name="ck_notes_one_entity",
        ),
    )
    op.create_index("ix_notes_ws_created", "notes", ["workspace_id", "created_at"])
    for c, _ in ENTITY_COLS:
        op.create_index(f"ix_notes_{c}", "notes", [c])


def downgrade() -> None:
    op.drop_table("notes")
