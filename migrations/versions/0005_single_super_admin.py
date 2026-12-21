"""at most one super admin

Revision ID: 0005
Revises: 0004
"""
from alembic import op
import sqlalchemy as sa

revision = '0005'
down_revision = '0004'


def upgrade() -> None:
    op.create_index('uq_single_super_admin', 'users', ['is_super_admin'], unique=True, postgresql_where=sa.text('is_super_admin'))


def downgrade() -> None:
    op.drop_index('uq_single_super_admin', table_name='users')
