"""watches: the conversation a watch's prompt runs in

Null = a new session each time, as before.

Revision ID: watches03
Revises: watches02
Create Date: 2026-12-31
"""
import sqlalchemy as sa

from alembic import op

revision = "watches03"
down_revision = "watches02"
branch_labels = None
depends_on = None


def _has_column() -> bool:
    inspector = sa.inspect(op.get_bind())
    return not inspector.has_table("watches") or "run_report_id" in {c["name"] for c in inspector.get_columns("watches")}


def upgrade() -> None:
    if not _has_column():
        op.add_column("watches", sa.Column("run_report_id", sa.String(36), nullable=True))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("watches") and _has_column():
        op.drop_column("watches", "run_report_id")
