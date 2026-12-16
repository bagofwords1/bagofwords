"""Dashboard run jobs: per-tile, durable chart runs for readers

Revision ID: runjob01
Revises: entlink01
Create Date: 2026-12-04

- `dashboard_run_jobs`: one row per (reader, chart, filter values) run, with
  a partial unique index that keeps one open job per key (single flight).
- `dashboard_run_job_watchers`: the tabs (or pre-runs) waiting for a job.
- `step_user_results.stale_at`: a refresh marks readers' results stale
  instead of deleting them.
- `query_executions.run_job_id`: which job a query ran for (history, kill).

Additive only: no existing row changes.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "runjob01"
down_revision: str | None = "entlink01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

S36 = sa.String(length=36)
OPEN = sa.text("status IN ('queued', 'running')")


def _insp():
    return sa.inspect(op.get_bind())


def _has_table(name: str) -> bool:
    return _insp().has_table(name)


def _has_column(table: str, column: str) -> bool:
    return any(c["name"] == column for c in _insp().get_columns(table))


def upgrade() -> None:
    if not _has_table("dashboard_run_jobs"):
        op.create_table(
            "dashboard_run_jobs",
            sa.Column("id", S36, nullable=False),
            sa.Column("organization_id", S36, nullable=False),
            sa.Column("artifact_id", S36, nullable=True),
            sa.Column("scope", sa.String(length=16), nullable=False),
            sa.Column("scope_id", S36, nullable=False),
            sa.Column("step_id", S36, nullable=False),
            sa.Column("query_id", S36, nullable=True),
            sa.Column("user_id", S36, nullable=False),
            sa.Column("credential_user_id", S36, nullable=True),
            sa.Column("executed_as", sa.String(length=20), nullable=True),
            sa.Column("params_fingerprint", sa.String(length=64), nullable=False, server_default=""),
            sa.Column("request_params", sa.Text(), nullable=True),
            sa.Column("trigger", sa.String(length=20), nullable=False, server_default="open"),
            sa.Column("priority", sa.String(length=16), nullable=False, server_default="interactive"),
            sa.Column("status", sa.String(length=16), nullable=False, server_default="queued"),
            sa.Column("depends_on", sa.JSON(), nullable=True),
            sa.Column("rerun_after", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
            sa.Column("not_before", sa.DateTime(), nullable=True),
            sa.Column("lease_owner", sa.String(length=128), nullable=True),
            sa.Column("lease_expires_at", sa.DateTime(), nullable=True),
            sa.Column("cancel_requested_at", sa.DateTime(), nullable=True),
            sa.Column("cancel_reason", sa.String(length=40), nullable=True),
            sa.Column("cancelled_by_user_id", S36, nullable=True),
            sa.Column("result_status", sa.String(length=20), nullable=True),
            sa.Column("error_code", sa.String(length=40), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("rows", sa.Integer(), nullable=True),
            sa.Column("requested_by_tab", sa.String(length=64), nullable=True),
            sa.Column("queued_at", sa.DateTime(), nullable=False),
            sa.Column("started_at", sa.DateTime(), nullable=True),
            sa.Column("finished_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("deleted_at", sa.DateTime(), nullable=True),
            sa.PrimaryKeyConstraint("id", name="pk_dashboard_run_jobs"),
            sa.ForeignKeyConstraint(["organization_id"], ["organizations.id"],
                                    name="fk_dashboard_run_jobs_organization_id", ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="fk_dashboard_run_jobs_user_id",
                                    ondelete="CASCADE"),
        )
        op.create_index("ix_dashboard_run_jobs_id", "dashboard_run_jobs", ["id"], unique=True)
        op.create_index("uq_dashboard_run_jobs_open", "dashboard_run_jobs",
                        ["step_id", "user_id", "params_fingerprint"], unique=True,
                        sqlite_where=OPEN, postgresql_where=OPEN)
        op.create_index("ix_dashboard_run_jobs_scope_user", "dashboard_run_jobs",
                        ["scope_id", "user_id", "updated_at"])
        op.create_index("ix_dashboard_run_jobs_claim", "dashboard_run_jobs", ["status", "priority", "queued_at"])
        op.create_index("ix_dashboard_run_jobs_artifact_queued", "dashboard_run_jobs", ["artifact_id", "queued_at"])

    if not _has_table("dashboard_run_job_watchers"):
        op.create_table(
            "dashboard_run_job_watchers",
            sa.Column("id", S36, nullable=False),
            sa.Column("job_id", S36, nullable=False),
            sa.Column("tab_id", sa.String(length=64), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.Column("deleted_at", sa.DateTime(), nullable=True),
            sa.PrimaryKeyConstraint("id", name="pk_dashboard_run_job_watchers"),
            sa.ForeignKeyConstraint(["job_id"], ["dashboard_run_jobs.id"],
                                    name="fk_dashboard_run_job_watchers_job_id", ondelete="CASCADE"),
        )
        op.create_index("ix_dashboard_run_job_watchers_id", "dashboard_run_job_watchers", ["id"], unique=True)
        op.create_index("uq_dashboard_run_job_watchers_job_tab", "dashboard_run_job_watchers",
                        ["job_id", "tab_id"], unique=True)
        op.create_index("ix_dashboard_run_job_watchers_tab", "dashboard_run_job_watchers", ["tab_id"])

    if not _has_column("step_user_results", "stale_at"):
        with op.batch_alter_table("step_user_results") as batch:
            batch.add_column(sa.Column("stale_at", sa.DateTime(), nullable=True))

    if not _has_column("query_executions", "run_job_id"):
        with op.batch_alter_table("query_executions") as batch:
            batch.add_column(sa.Column("run_job_id", S36, nullable=True))
        op.create_index("ix_query_executions_run_job_id", "query_executions", ["run_job_id"])


def downgrade() -> None:
    if _has_column("query_executions", "run_job_id"):
        op.drop_index("ix_query_executions_run_job_id", table_name="query_executions")
        with op.batch_alter_table("query_executions") as batch:
            batch.drop_column("run_job_id")
    if _has_column("step_user_results", "stale_at"):
        with op.batch_alter_table("step_user_results") as batch:
            batch.drop_column("stale_at")
    if _has_table("dashboard_run_job_watchers"):
        op.drop_table("dashboard_run_job_watchers")
    if _has_table("dashboard_run_jobs"):
        op.drop_table("dashboard_run_jobs")
