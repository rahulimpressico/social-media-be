"""uploaded file bytes in the database

Revision ID: 0015
Revises: 0014
"""
import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"


def upgrade() -> None:
    op.create_table("stored_files", sa.Column("id", sa.Uuid(), primary_key=True), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
                    sa.Column("key", sa.String(200), nullable=False, unique=True), sa.Column("data", sa.LargeBinary(), nullable=False))


def downgrade() -> None:
    op.drop_table("stored_files")
