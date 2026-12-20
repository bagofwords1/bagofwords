"""Tool executions say what kind of call they are and who made it

`kind` is "tool" or "decision"; `trigger` is "planner" or "prehook". Both are
nullable: rows written before this revision read as an ordinary tool call the
planner issued. See app/ai/prehook.py.

Revision ID: prehook01
Revises: stepoutcome01
Create Date: 2026-12-18
"""
import sqlalchemy as sa

from alembic import op

revision = "prehook01"
down_revision = "stepoutcome01"
branch_labels = None
depends_on = None

TABLE = "tool_executions"


def _columns() -> set:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}


def upgrade() -> None:
    existing = _columns()
    with op.batch_alter_table(TABLE) as batch:
        if "kind" not in existing:
            batch.add_column(sa.Column("kind", sa.String(length=20), nullable=True))
        if "trigger" not in existing:
            batch.add_column(sa.Column("trigger", sa.String(length=20), nullable=True))


def downgrade() -> None:
    existing = _columns()
    with op.batch_alter_table(TABLE) as batch:
        if "trigger" in existing:
            batch.drop_column("trigger")
        if "kind" in existing:
            batch.drop_column("kind")
