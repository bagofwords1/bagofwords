"""Retry a dashboard's scheduled refresh that failed

Revision ID: refretry01
Revises: gitverifyssl01
Create Date: 2026-12-08

A scheduled refresh of a published dashboard that fails for a reason that
may pass (a timeout, a source that could not be reached) is tried again
after a wait, a few times (dashboard_refresh_retry):

- `artifacts.refresh_retries`: how many more tries (0: none; default 3);
- `artifacts.refresh_retry_delay_minutes`: the wait before the first, which
  doubles each time (default 5);
- `artifacts.refresh_retry_attempt` / `refresh_retry_at`: the try that is
  waiting and when it runs (0 / NULL: none);
- `dashboard_refresh_runs.attempt`: which retry a run of the history is.

Additive only: every dashboard gets the defaults, nothing is waiting.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "refretry01"
down_revision: str | None = "gitverifyssl01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _columns(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    have = _columns("artifacts")
    with op.batch_alter_table("artifacts") as batch:
        if "refresh_retries" not in have:
            batch.add_column(sa.Column("refresh_retries", sa.Integer(), nullable=False, server_default="3"))
        if "refresh_retry_delay_minutes" not in have:
            batch.add_column(sa.Column("refresh_retry_delay_minutes", sa.Integer(), nullable=False,
                                       server_default="5"))
        if "refresh_retry_attempt" not in have:
            batch.add_column(sa.Column("refresh_retry_attempt", sa.Integer(), nullable=False, server_default="0"))
        if "refresh_retry_at" not in have:
            batch.add_column(sa.Column("refresh_retry_at", sa.DateTime(), nullable=True))
    if "attempt" not in _columns("dashboard_refresh_runs"):
        with op.batch_alter_table("dashboard_refresh_runs") as batch:
            batch.add_column(sa.Column("attempt", sa.Integer(), nullable=True))


def downgrade() -> None:
    if "attempt" in _columns("dashboard_refresh_runs"):
        with op.batch_alter_table("dashboard_refresh_runs") as batch:
            batch.drop_column("attempt")
    have = _columns("artifacts")
    # Native DROP COLUMN, not batch_alter_table: on SQLite batch mode rebuilds
    # `artifacts`, and with foreign keys on, dropping the old table cascades
    # into every child. Same as prerun01's downgrade.
    for name in ("refresh_retry_at", "refresh_retry_attempt", "refresh_retry_delay_minutes", "refresh_retries"):
        if name in have:
            op.drop_column("artifacts", name)
