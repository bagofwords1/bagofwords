"""A custom table refresh is a job: queued, stoppable, watched, retried

Revision ID: cqjobs01
Revises: refretry01
Create Date: 2026-12-11

A refresh used to live inside the request (or scheduler tick) that started it,
so nothing could stop it, a dead worker left it "running", and a failure
waited for the next schedule. The run row is now written first and every
worker coordinates through it (custom_table_jobs):

- `connection_id`, `force_full`: what the queued run is to do;
- `phase`, `last_activity_at`, `worker_host`, `worker_pid`: where it is and
  who runs it;
- `cancel_requested_at`, `cancelled_by_user_id`: a Stop, from any worker;
- `attempt`, `retry_of_run_id`, `next_retry_at`: the retry chain.

Additive only. Existing rows read as attempt 1 with nothing waiting.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "cqjobs01"
down_revision: str | None = "refretry01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "custom_table_runs"
INDEX = "ix_custom_table_runs_status"


def _columns() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(TABLE)}


def _indexes() -> set[str]:
    return {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(TABLE)}


def _new_columns() -> list:
    return [
        sa.Column("connection_id", sa.String(36), nullable=True),
        sa.Column("force_full", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("phase", sa.String(32), nullable=True),
        sa.Column("last_activity_at", sa.DateTime(), nullable=True),
        sa.Column("worker_host", sa.String(255), nullable=True),
        sa.Column("worker_pid", sa.Integer(), nullable=True),
        sa.Column("cancel_requested_at", sa.DateTime(), nullable=True),
        sa.Column("cancelled_by_user_id", sa.String(36), nullable=True),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("retry_of_run_id", sa.String(36), nullable=True),
        sa.Column("next_retry_at", sa.DateTime(), nullable=True),
    ]


def upgrade() -> None:
    have = _columns()
    with op.batch_alter_table(TABLE) as batch:
        for column in _new_columns():
            if column.name not in have:
                batch.add_column(column)
    if INDEX not in _indexes():
        op.create_index(INDEX, TABLE, ["status"])


def downgrade() -> None:
    if INDEX in _indexes():
        op.drop_index(INDEX, table_name=TABLE)
    have = _columns()
    with op.batch_alter_table(TABLE) as batch:
        for column in reversed(_new_columns()):
            if column.name in have:
                batch.drop_column(column.name)
