"""query_runs: editor and preview runs a user can stop

Revision ID: queryrun01
Revises: refretry01
Create Date: 2026-12-11

One row per live run started from the query editor, a widget re-run, a table
preview or a custom table preview, named by the browser (X-Query-Run-Id). A
Stop sets `stop_requested_at`; the worker that owns the run polls it, so the
Stop works whichever worker receives it. A run id is single-use: the row is
kept with `ended_at` when its run ends, and purged an hour later.

Additive only.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "queryrun01"
down_revision: str | None = "refretry01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("query_runs"):
        return
    op.create_table(
        "query_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=True),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("stop_requested_at", sa.DateTime(), nullable=True),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_query_runs_id", "query_runs", ["id"], unique=True)
    op.create_index("ix_query_runs_organization_id", "query_runs", ["organization_id"])


def downgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table("query_runs"):
        return
    op.drop_index("ix_query_runs_organization_id", table_name="query_runs")
    op.drop_index("ix_query_runs_id", table_name="query_runs")
    op.drop_table("query_runs")
