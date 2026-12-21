"""multi-calendar content planning; moves old flat content_items into a 'General' calendar per workspace

Revision ID: 0008
Revises: 0007
"""
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = '0008'
down_revision = '0007'

STATUS = {"draft": "draft", "in_review": "in_review", "approved": "approved", "planned": "planned"}


def upgrade() -> None:
    op.create_table('calendars',
        sa.Column('workspace_id', sa.Uuid(), nullable=False), sa.Column('brand_id', sa.Uuid(), nullable=True),
        sa.Column('name', sa.String(120), nullable=False), sa.Column('description', sa.String(2000), nullable=False),
        sa.Column('start_date', sa.Date()), sa.Column('end_date', sa.Date()),
        sa.Column('status', sa.String(10), nullable=False), sa.Column('notes', sa.String(8000), nullable=False),
        sa.Column('posting_rules', sa.String(4000), nullable=False), sa.Column('requires_approval', sa.Boolean(), nullable=False),
        sa.Column('created_by', sa.Uuid()), sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False), sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['brand_id'], ['brands.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], ondelete='SET NULL'), sa.PrimaryKeyConstraint('id'))
    op.create_index('ix_calendars_ws', 'calendars', ['workspace_id'])
    op.create_table('calendar_entries',
        sa.Column('calendar_id', sa.Uuid(), nullable=False), sa.Column('workspace_id', sa.Uuid(), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False), sa.Column('planned_date', sa.Date(), nullable=False),
        sa.Column('post_type', sa.String(20), nullable=False), sa.Column('platforms', sa.JSON(), nullable=False),
        sa.Column('platform_times', sa.JSON(), nullable=False), sa.Column('hook', sa.String(300), nullable=False),
        sa.Column('description', sa.String(4000), nullable=False), sa.Column('caption', sa.String(4000), nullable=False),
        sa.Column('hashtags', sa.String(1000), nullable=False), sa.Column('objective', sa.String(500), nullable=False),
        sa.Column('creative_direction', sa.String(4000), nullable=False), sa.Column('media_ids', sa.JSON(), nullable=False),
        sa.Column('tasks', sa.JSON(), nullable=False), sa.Column('status', sa.String(20), nullable=False),
        sa.Column('created_by', sa.Uuid()), sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False), sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['calendar_id'], ['calendars.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['workspace_id'], ['workspaces.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'), sa.UniqueConstraint('calendar_id', 'seq'))
    op.create_index('ix_calendar_entries_calendar_id', 'calendar_entries', ['calendar_id'])
    op.create_index('ix_entries_ws_date', 'calendar_entries', ['workspace_id', 'planned_date'])
    op.create_table('calendar_events',
        sa.Column('calendar_id', sa.Uuid(), nullable=False), sa.Column('user_id', sa.Uuid()),
        sa.Column('action', sa.String(30), nullable=False), sa.Column('summary', sa.String(300), nullable=False),
        sa.Column('id', sa.Uuid(), nullable=False), sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['calendar_id'], ['calendars.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='SET NULL'), sa.PrimaryKeyConstraint('id'))
    op.create_index('ix_calendar_events_calendar_id', 'calendar_events', ['calendar_id'])

    # carry over existing flat items
    db, now = op.get_bind(), datetime.now(UTC)
    old = sa.table('content_items', *[sa.column(c) for c in ('workspace_id', 'planned_date', 'title', 'platform', 'format', 'status', 'notes', 'created_by', 'created_at')])
    cal = sa.table('calendars', *[sa.column(c) for c in ('id', 'workspace_id', 'name', 'description', 'status', 'notes', 'posting_rules', 'requires_approval', 'updated_at', 'created_at')])
    JSON = ('platforms', 'platform_times', 'media_ids', 'tasks')
    ent = sa.table('calendar_entries', *[sa.column(c, sa.JSON) if c in JSON else sa.column(c) for c in ('id', 'calendar_id', 'workspace_id', 'seq', 'planned_date', 'post_type', 'platforms', 'platform_times', 'hook', 'description', 'caption', 'hashtags', 'objective', 'creative_direction', 'media_ids', 'tasks', 'status', 'created_by', 'updated_at', 'created_at')])
    rows = db.execute(sa.select(old).order_by(old.c.workspace_id, old.c.planned_date, old.c.created_at)).all()
    cals: dict = {}
    for r in rows:
        if r.workspace_id not in cals:
            cals[r.workspace_id] = (uuid.uuid4(), 0)
            db.execute(sa.insert(cal).values(id=cals[r.workspace_id][0], workspace_id=r.workspace_id, name="General", description="Items from your earlier calendar", status="active", notes="", posting_rules="", requires_approval=False, updated_at=now, created_at=now))
        cid, n = cals[r.workspace_id]
        cals[r.workspace_id] = (cid, n + 1)
        fmt = r.format if r.format in ("carousel", "reel", "image", "video", "text") else "image"
        db.execute(sa.insert(ent).values(id=uuid.uuid4(), calendar_id=cid, workspace_id=r.workspace_id, seq=n + 1, planned_date=r.planned_date, post_type=fmt, platforms=[r.platform], platform_times={}, hook=r.title, description=r.notes or "", caption="", hashtags="", objective="", creative_direction="", media_ids=[], tasks=[], status=STATUS.get(r.status, "draft"), created_by=r.created_by, updated_at=now, created_at=r.created_at))
    op.drop_index('ix_content_ws_date', table_name='content_items')
    op.drop_table('content_items')


def downgrade() -> None:
    raise NotImplementedError("one-way migration: calendars replace content_items")
