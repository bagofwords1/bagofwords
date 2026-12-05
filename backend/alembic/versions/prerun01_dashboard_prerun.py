"""Dashboard pre-run: prepare a scheduled per-reader dashboard for its readers

Revision ID: prerun01
Revises: runjob01
Create Date: 2026-12-04

- `dashboard_visits`: who opened a published dashboard, and when last.
- `artifacts.prerun_visited_within_days`: whose charts the schedule prepares.
- `dashboard_run_jobs.prerun_id`: the scheduled run that queued a job.
- `dashboard_refresh_runs.people_total`, `window_end_at`: a pre-run's size
  and when its queued charts stop waiting.

Additive only: no existing row changes.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "prerun01"
down_revision: str | None = "runjob01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

S36 = sa.String(length=36)


def _insp():
    return sa.inspect(op.get_bind())


def _has_table(name: str) -> bool:
    return _insp().has_table(name)


def _has_column(table: str, column: str) -> bool:
    return any(c["name"] == column for c in _insp().get_columns(table))


def upgrade() -> None:
    if not _has_table("dashboard_visits"):
        op.create_table(
            "dashboard_visits",
            sa.Column("id", S36, nullable=False),
            sa.Column("artifact_id", S36, nullable=False),
            sa.Column("user_id", S36, nullable=False),
            sa.Column("last_visited_at", sa.DateTime(), nullable=False),
            sa.Column("visits", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("deleted_at", sa.DateTime(), nullable=True),
            sa.PrimaryKeyConstraint("id", name="pk_dashboard_visits"),
            sa.ForeignKeyConstraint(["artifact_id"], ["artifacts.id"], name="fk_dashboard_visits_artifact_id",
                                    ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_dashboard_visits_user_id",
                                    ondelete="CASCADE"),
        )
        op.create_index("ix_dashboard_visits_id", "dashboard_visits", ["id"], unique=True)
        op.create_index("uq_dashboard_visits_artifact_user", "dashboard_visits", ["artifact_id", "user_id"],
                        unique=True)
        op.create_index("ix_dashboard_visits_artifact_visited", "dashboard_visits",
                        ["artifact_id", "last_visited_at"])

    if not _has_column("artifacts", "prerun_visited_within_days"):
        with op.batch_alter_table("artifacts") as batch:
            batch.add_column(sa.Column("prerun_visited_within_days", sa.Integer(), nullable=False,
                                       server_default="14"))

    if not _has_column("dashboard_run_jobs", "prerun_id"):
        with op.batch_alter_table("dashboard_run_jobs") as batch:
            batch.add_column(sa.Column("prerun_id", S36, nullable=True))
        op.create_index("ix_dashboard_run_jobs_prerun_id", "dashboard_run_jobs", ["prerun_id"])

    with op.batch_alter_table("dashboard_refresh_runs") as batch:
        if not _has_column("dashboard_refresh_runs", "people_total"):
            batch.add_column(sa.Column("people_total", sa.Integer(), nullable=True))
        if not _has_column("dashboard_refresh_runs", "window_end_at"):
            batch.add_column(sa.Column("window_end_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("dashboard_refresh_runs") as batch:
        if _has_column("dashboard_refresh_runs", "window_end_at"):
            batch.drop_column("window_end_at")
        if _has_column("dashboard_refresh_runs", "people_total"):
            batch.drop_column("people_total")
    if _has_column("dashboard_run_jobs", "prerun_id"):
        op.drop_index("ix_dashboard_run_jobs_prerun_id", table_name="dashboard_run_jobs")
        with op.batch_alter_table("dashboard_run_jobs") as batch:
            batch.drop_column("prerun_id")
    if _has_column("artifacts", "prerun_visited_within_days"):
        # A native DROP COLUMN, not batch_alter_table: on SQLite batch mode
        # rebuilds `artifacts`, and with foreign keys on, dropping the old
        # table cascades into every child (artifact_host_applications, ...).
        # Same as dashlist01's downgrade.
        op.drop_column("artifacts", "prerun_visited_within_days")
    if _has_table("dashboard_visits"):
        op.drop_table("dashboard_visits")
