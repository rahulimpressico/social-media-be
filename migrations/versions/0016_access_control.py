"""Role-based access: teams, custom roles, per-member overrides and client/project scope.

Revision ID: 0016
Revises: 0015
"""
import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"


def upgrade() -> None:
    op.create_table("teams", sa.Column("id", sa.Uuid, primary_key=True), sa.Column("created_at", sa.DateTime(timezone=True)),
                    sa.Column("workspace_id", sa.Uuid, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), index=True), sa.Column("name", sa.String(120)),
                    sa.Column("manager_id", sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL")), sa.Column("lead_id", sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL")),
                    sa.UniqueConstraint("workspace_id", "name"))
    op.create_table("roles", sa.Column("id", sa.Uuid, primary_key=True), sa.Column("created_at", sa.DateTime(timezone=True)),
                    sa.Column("workspace_id", sa.Uuid, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), index=True), sa.Column("key", sa.String(40)),
                    sa.Column("name", sa.String(80)), sa.Column("permissions", sa.JSON), sa.UniqueConstraint("workspace_id", "key"))
    with op.batch_alter_table("workspace_members") as b:
        b.alter_column("role", type_=sa.String(40), existing_type=sa.String(20))
        b.add_column(sa.Column("team_id", sa.Uuid, sa.ForeignKey("teams.id", ondelete="SET NULL", name="fk_wm_team")))
        b.add_column(sa.Column("manager_id", sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL", name="fk_wm_manager")))
        b.add_column(sa.Column("overrides", sa.JSON, nullable=False, server_default="{}"))
        b.add_column(sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()))
        b.add_column(sa.Column("brand_ids", sa.JSON))
        b.add_column(sa.Column("campaign_ids", sa.JSON))
        b.create_index("ix_workspace_members_team_id", ["team_id"])


def downgrade() -> None:
    with op.batch_alter_table("workspace_members") as b:
        b.drop_index("ix_workspace_members_team_id")
        for c in ("campaign_ids", "brand_ids", "active", "overrides", "manager_id", "team_id"):
            b.drop_column(c)
    op.drop_table("roles")
    op.drop_table("teams")
