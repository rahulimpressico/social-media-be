"""comments, review steps and notifications

Revision ID: 0014
Revises: 0013
"""
import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"


def _base():
    return [sa.Column("id", sa.Uuid(), primary_key=True), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("workspace_id", sa.Uuid(), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)]


def upgrade() -> None:
    op.create_table("comments", *_base(),
                    sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
                    sa.Column("rec_type", sa.String(20), nullable=False), sa.Column("rec_id", sa.Uuid(), nullable=False),
                    sa.Column("kind", sa.String(20), nullable=False, server_default="comment"), sa.Column("body", sa.String(2000), nullable=False, server_default=""))
    op.create_index("ix_comments_rec", "comments", ["workspace_id", "rec_type", "rec_id"])
    op.create_table("notifications", *_base(),
                    sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
                    sa.Column("text", sa.String(300), nullable=False), sa.Column("href", sa.String(200), nullable=False, server_default=""),
                    sa.Column("read_at", sa.DateTime(timezone=True)))
    op.create_index("ix_notifications_user", "notifications", ["user_id", "workspace_id", "read_at"])


def downgrade() -> None:
    op.drop_table("notifications")
    op.drop_table("comments")
