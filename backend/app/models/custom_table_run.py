from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    text,
)

from app.models.base import BaseSchema

# What started a run.
TRIGGER_CREATE = "create"          # the table was just created
TRIGGER_SCHEDULE = "schedule"      # the table's refresh schedule
TRIGGER_MANUAL = "manual"          # a person's Refresh
TRIGGER_DEFINITION = "definition"  # the query or its refresh settings changed
TRIGGER_RESUME = "resume"          # continuing a first load that paused
TRIGGER_RETRY = "retry"            # trying again a refresh that failed

# What kind of work it was.
MODE_FULL = "full"                 # the whole table, rebuilt
MODE_INCREMENTAL = "incremental"   # only the rows since the checkpoint

# How it went. `pending` while it waits its turn, `running` until it ends. A
# row that stops reporting is failed by the sweep (custom_table_jobs).
STATUS_PENDING = "pending"
STATUS_RUNNING = "running"
STATUS_SUCCESS = "success"
STATUS_PARTIAL = "partial"         # a first load paused part-way; it resumes
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"

ACTIVE_STATUSES = (STATUS_PENDING, STATUS_RUNNING)


# The runs that count as "in flight" for the one-per-table index.
ACTIVE_WHERE = "status IN ('pending', 'running')"


class CustomTableRun(BaseSchema):
    """One refresh of a custom table (migration cqruns01).

    The table row only remembers how its last refresh went; this is the log:
    what started each run, the range of data it covered, what it read from
    the source and what that did to the table.

    `connection_table_id` is a soft reference on purpose: a custom table is
    soft-deleted, and its history is purged by age rather than with it.
    `inputs` names what the run read from — today the connection — so a run
    that reads other custom tables can record them the same way.
    """
    __tablename__ = "custom_table_runs"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_custom_table_runs"),
        Index("ix_custom_table_runs_table_started", "connection_table_id", "started_at"),
        Index("ix_custom_table_runs_status", "status"),
        # One run of a table queued or running at a time: two workers that
        # both see none cannot both queue one.
        Index("uq_custom_table_runs_active", "connection_table_id", unique=True,
              sqlite_where=text(ACTIVE_WHERE), postgresql_where=text(ACTIVE_WHERE)),
    )

    connection_table_id = Column(String(36), nullable=False)
    organization_id = Column(String(36), ForeignKey("organizations.id",
                                                    name="fk_custom_table_runs_organization_id"),
                             nullable=False)
    trigger = Column(String(20), nullable=False)
    mode = Column(String(20), nullable=False, default=MODE_FULL, server_default=MODE_FULL)
    status = Column(String(20), nullable=False, default=STATUS_RUNNING, server_default=STATUS_RUNNING)
    triggered_by_user_id = Column(String(36), ForeignKey("users.id",
                                                         name="fk_custom_table_runs_triggered_by_user_id",
                                                         ondelete="SET NULL"), nullable=True)
    started_at = Column(DateTime, nullable=False)
    finished_at = Column(DateTime, nullable=True)
    elapsed_ms = Column(Integer, nullable=True)

    # The cursor range the run covered: where it read from, and the
    # checkpoint it left behind. Typed values (incremental.encode).
    window_from = Column(JSON, nullable=True)
    window_to = Column(JSON, nullable=True)

    rows_read = Column(BigInteger, nullable=True)
    rows_inserted = Column(BigInteger, nullable=True)
    rows_updated = Column(BigInteger, nullable=True)
    rows_deleted = Column(BigInteger, nullable=True)
    row_count = Column(BigInteger, nullable=True)       # the table after the run
    artifact_bytes = Column(BigInteger, nullable=True)

    # The query as it was sent, with the window filled in.
    rendered_query = Column(Text, nullable=True)
    schema_fingerprint = Column(String(32), nullable=True)
    inputs = Column(JSON, nullable=True)
    # A first load done in windows: [{lo, hi, rows, status}].
    chunks = Column(JSON, nullable=True)
    # A short structured log: [{at, level, message}].
    events = Column(JSON, nullable=True)
    error = Column(Text, nullable=True)

    # The run as a job (cqjobs01). The row is written before any work starts
    # and is what every worker coordinates through: who runs it, whether it is
    # still alive, whether someone asked for it to stop, and whether a failed
    # one is tried again.
    connection_id = Column(String(36), nullable=True)
    force_full = Column(Boolean, nullable=False, default=False, server_default="0")
    # Where the run is: queued, waiting, connecting, estimating, querying,
    # loading, publishing. What the reaper and the error text name.
    phase = Column(String(32), nullable=True)
    # Last progress from the source. Not `updated_at`: the heartbeat bumps
    # that while a run is alive but stuck.
    last_activity_at = Column(DateTime, nullable=True)
    worker_host = Column(String(255), nullable=True)
    worker_pid = Column(Integer, nullable=True)
    # Plain columns, like `connection_table_id`: read by id, never joined.
    cancel_requested_at = Column(DateTime, nullable=True)
    cancelled_by_user_id = Column(String(36), nullable=True)
    # Retry: `attempt` counts the chain, `retry_of_run_id` names the run this
    # one retries, `next_retry_at` on a failed run is when its retry starts
    # (cleared by whichever worker starts it).
    attempt = Column(Integer, nullable=False, default=1, server_default="1")
    retry_of_run_id = Column(String(36), nullable=True)
    next_retry_at = Column(DateTime, nullable=True)
    # Set on a run whose table's definition changed while it ran: when it
    # ends, a fresh run with this trigger follows it (and who asked).
    rerun_trigger = Column(String(20), nullable=True)
    rerun_by_user_id = Column(String(36), nullable=True)
