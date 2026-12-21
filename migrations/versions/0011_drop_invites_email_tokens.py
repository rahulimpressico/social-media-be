"""Remove team invites and email tokens (no email sending in this product for now).

Revision ID: 0011
Revises: 0010
"""
from alembic import op

revision = "0011"
down_revision = "0010"


def upgrade() -> None:
    op.drop_table("workspace_invites")
    op.drop_table("email_tokens")


def downgrade() -> None:
    raise NotImplementedError("Irreversible: invite and email-token data was removed with the feature")
