"""Product pivot: remove social-account connections and publishing tables.

Revision ID: 0003
Revises: 0002
"""
from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    # children first (foreign keys)
    for t in ("post_media", "post_targets", "content_versions", "content_posts", "social_account_tokens", "social_accounts", "oauth_states"):
        op.drop_table(t)


def downgrade() -> None:
    raise NotImplementedError("Irreversible: social/publishing tables were removed by the competitor-intelligence pivot")
