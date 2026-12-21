"""flexible spreadsheet calendars: worksheets, columns, rows (JSON cells), import history

Revision ID: 0012
Revises: 0011
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0012"
down_revision = "0011"
J = sa.JSON().with_variant(JSONB(), "postgresql")
_id = lambda: [sa.Column("id", sa.Uuid(), primary_key=True), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False)]  # noqa: E731
_fk = lambda c, t, **k: sa.Column(c, sa.Uuid(), sa.ForeignKey(f"{t}.id", ondelete=k.pop("od", "CASCADE")), **k)  # noqa: E731


def upgrade() -> None:
    op.add_column("calendars", sa.Column("layout", sa.String(10), nullable=False, server_default="classic"))
    op.create_table("calendar_worksheets", *_id(), _fk("calendar_id", "calendars", nullable=False), _fk("workspace_id", "workspaces", nullable=False),
                    sa.Column("name", sa.String(120), nullable=False), sa.Column("position", sa.Integer(), nullable=False), sa.Column("config", J, nullable=False))
    op.create_index("ix_calendar_worksheets_calendar_id", "calendar_worksheets", ["calendar_id"])
    op.create_table("calendar_columns", *_id(), _fk("worksheet_id", "calendar_worksheets", nullable=False), sa.Column("key", sa.String(24), nullable=False),
                    sa.Column("name", sa.String(200), nullable=False), sa.Column("type", sa.String(20), nullable=False), sa.Column("position", sa.Integer(), nullable=False),
                    sa.Column("width", sa.Integer(), nullable=False), sa.Column("hidden", sa.Boolean(), nullable=False), sa.Column("required", sa.Boolean(), nullable=False),
                    sa.Column("default_value", sa.String(1000), nullable=False), sa.Column("options", J, nullable=False), sa.Column("validation", J, nullable=False),
                    sa.UniqueConstraint("worksheet_id", "key"))
    op.create_index("ix_calendar_columns_worksheet_id", "calendar_columns", ["worksheet_id"])
    op.create_table("calendar_rows", *_id(), _fk("worksheet_id", "calendar_worksheets", nullable=False), _fk("calendar_id", "calendars", nullable=False), _fk("workspace_id", "workspaces", nullable=False),
                    sa.Column("position", sa.Integer(), nullable=False), sa.Column("cells", J, nullable=False), sa.Column("links", J, nullable=False), sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_calendar_rows_sheet_pos", "calendar_rows", ["worksheet_id", "position"])
    op.create_index("ix_calendar_rows_calendar_id", "calendar_rows", ["calendar_id"])
    op.create_table("calendar_import_jobs", *_id(), _fk("calendar_id", "calendars", nullable=False), _fk("workspace_id", "workspaces", nullable=False), _fk("user_id", "users", od="SET NULL"),
                    sa.Column("filename", sa.String(255), nullable=False), sa.Column("summary", J, nullable=False))
    op.create_index("ix_calendar_import_jobs_calendar_id", "calendar_import_jobs", ["calendar_id"])


def downgrade() -> None:
    for t in ("calendar_import_jobs", "calendar_rows", "calendar_columns", "calendar_worksheets"):
        op.drop_table(t)
    op.drop_column("calendars", "layout")
