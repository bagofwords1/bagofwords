"""One chart's run for one reader: the durable unit behind per-tile loading.

A reader opening a dashboard used to run every chart in one blocking
request; a closed tab, a dropped connection or a restarted worker lost the
charts not finished yet, and the page showed nothing until all of them were
done. Now each (reader, chart, filter values) is a row here, picked up by a
runner in any backend worker (app/services/dashboard_run_jobs.py), and the
page follows the rows (snapshot + server-sent events, polling as fallback).

The row tracks work, never rows of data: a run's result is still written to
`step_user_results` (or, for the conversation's owner, to the step), so every
read path keeps one source of truth. A cancelled job never writes a result.

Single flight: at most one open (queued or running) job per (step, user,
params fingerprint), enforced by a partial unique index on both SQLite and
PostgreSQL. A second request for the same work joins the open job.
"""
from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, text

from app.ee.encryption import EncryptedJSON
from app.models.base import BaseSchema

# Lifecycle.
STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_SUCCEEDED = "succeeded"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
STATUS_SUPERSEDED = "superseded"
OPEN_STATUSES = (STATUS_QUEUED, STATUS_RUNNING)
TERMINAL_STATUSES = (STATUS_SUCCEEDED, STATUS_FAILED, STATUS_CANCELLED, STATUS_SUPERSEDED)

# Who is waiting.
PRIORITY_INTERACTIVE = "interactive"   # a reader has the page open
PRIORITY_BACKGROUND = "background"     # nobody is waiting (pre-runs)

# Where the chart lives.
SCOPE_RELEASE = "release"   # a published dashboard (/d/{id})
SCOPE_REPORT = "report"     # the conversation's dashboard (/sessions/{id})

# What asked for it.
TRIGGER_OPEN = "open"
TRIGGER_REFRESH = "refresh"
TRIGGER_FILTER = "filter"
TRIGGER_RUN_REST = "run_rest"
TRIGGER_FOLLOW_UP = "follow_up"
TRIGGER_PRERUN = "prerun"          # the schedule prepares a reader's charts


class DashboardRunJob(BaseSchema):
    __tablename__ = "dashboard_run_jobs"
    __table_args__ = (
        # Single flight: one open job per (step, reader, filter values).
        Index(
            "uq_dashboard_run_jobs_open", "step_id", "user_id", "params_fingerprint",
            unique=True,
            sqlite_where=text("status IN ('queued', 'running')"),
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
        # The page's snapshot and the stream's tick: a reader's jobs on a scope.
        Index("ix_dashboard_run_jobs_scope_user", "scope_id", "user_id", "updated_at"),
        # The runner's claim: open jobs by priority and age.
        Index("ix_dashboard_run_jobs_claim", "status", "priority", "queued_at"),
        # History: a dashboard's jobs, newest first.
        Index("ix_dashboard_run_jobs_artifact_queued", "artifact_id", "queued_at"),
    )

    organization_id = Column(String(36), ForeignKey("organizations.id", name="fk_dashboard_run_jobs_organization_id",
                                                    ondelete="CASCADE"), nullable=False)
    artifact_id = Column(String(36), nullable=True)
    scope = Column(String(16), nullable=False)
    # The release id (scope release) or the report id (scope report).
    scope_id = Column(String(36), nullable=False)
    step_id = Column(String(36), nullable=False)
    query_id = Column(String(36), nullable=True)
    # Whose result this produces, and whose credentials ran it.
    user_id = Column(String(36), ForeignKey("users.id", name="fk_dashboard_run_jobs_user_id", ondelete="CASCADE"),
                     nullable=False)
    credential_user_id = Column(String(36), nullable=True)
    executed_as = Column(String(20), nullable=True)

    params_fingerprint = Column(String(64), nullable=False, default="", server_default="")
    # The reader's requested filter values (None: the chart's defaults).
    request_params = Column(EncryptedJSON(none_as_null=True), nullable=True)

    trigger = Column(String(20), nullable=False, default=TRIGGER_OPEN, server_default=TRIGGER_OPEN)
    priority = Column(String(16), nullable=False, default=PRIORITY_INTERACTIVE, server_default=PRIORITY_INTERACTIVE)
    status = Column(String(16), nullable=False, default=STATUS_QUEUED, server_default=STATUS_QUEUED)
    # Job ids this one waits for (a step it loads).
    depends_on = Column(JSON, nullable=True)
    # Run once more after this one ends (the data changed while it ran).
    rerun_after = Column(Boolean, nullable=False, default=False, server_default=text("false"))

    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    max_attempts = Column(Integer, nullable=False, default=3, server_default="3")
    # Connection busy: not before this time.
    not_before = Column(DateTime, nullable=True)
    lease_owner = Column(String(128), nullable=True)
    lease_expires_at = Column(DateTime, nullable=True)

    cancel_requested_at = Column(DateTime, nullable=True)
    # viewer_stop | unwatched | superseded_filter | release_replaced | admin_kill | ...
    cancel_reason = Column(String(40), nullable=True)
    cancelled_by_user_id = Column(String(36), nullable=True)

    # The result the run produced: success | error | needs_input.
    result_status = Column(String(20), nullable=True)
    # credentials_required | no_access | connection_failed | timeout | error
    error_code = Column(String(40), nullable=True)
    error = Column(Text, nullable=True)
    rows = Column(Integer, nullable=True)

    requested_by_tab = Column(String(64), nullable=True)
    # The scheduled pre-run (dashboard_refresh_runs row) that queued it.
    prerun_id = Column(String(36), nullable=True, index=True)
    queued_at = Column(DateTime, nullable=False)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)


class DashboardRunJobWatcher(BaseSchema):
    """A browser tab (or a pre-run) waiting for a job. A job with no watcher
    seen for the grace period is cancelled; a newer filter value removes the
    tab that asked for the older one."""
    __tablename__ = "dashboard_run_job_watchers"
    __table_args__ = (
        Index("uq_dashboard_run_job_watchers_job_tab", "job_id", "tab_id", unique=True),
        Index("ix_dashboard_run_job_watchers_tab", "tab_id"),
    )

    job_id = Column(String(36), ForeignKey("dashboard_run_jobs.id", name="fk_dashboard_run_job_watchers_job_id",
                                           ondelete="CASCADE"), nullable=False)
    tab_id = Column(String(64), nullable=False)
    last_seen_at = Column(DateTime, nullable=False)
