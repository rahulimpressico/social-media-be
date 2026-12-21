"""workspace ai keys

Revision ID: 0007
Revises: 0006
"""
from alembic import op
import sqlalchemy as sa

revision = '0007'
down_revision = '0006'


def upgrade() -> None:
    op.create_table('ai_keys',
        sa.Column('workspace_id', sa.Uuid(), nullable=False),
        sa.Column('tier', sa.String(length=10), nullable=False),
        sa.Column('provider', sa.String(length=20), nullable=False),
        sa.Column('model', sa.String(length=80), nullable=False),
        sa.Column('api_key_enc', sa.String(length=1000), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('workspace_id', 'tier'))
    op.create_index('ix_ai_keys_workspace_id', 'ai_keys', ['workspace_id'])


def downgrade() -> None:
    op.drop_index('ix_ai_keys_workspace_id', table_name='ai_keys')
    op.drop_table('ai_keys')
