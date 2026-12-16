from enum import Enum as PyEnum

from sqlalchemy import Column, DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.models.base import BaseSchema


class ConnectionIndexingStatus(str, PyEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_INDEXING_STATUSES = {
    ConnectionIndexingStatus.COMPLETED.value,
    ConnectionIndexingStatus.FAILED.value,
    ConnectionIndexingStatus.CANCELLED.value,
}


class ConnectionIndexing(BaseSchema):
    """Tracks an in-flight or completed schema discovery run for a Connection.

    A Connection has many ConnectionIndexing rows, one per refresh attempt.
    Only one non-terminal (pending/running) row is allowed to exist at a time
    per connection *per scope* — the service layer enforces this.

    Two scopes share the table:

    - ``user_id IS NULL`` — the org-shared catalog run (service credentials).
    - ``user_id = <user>`` — a per-user catalog run. Sources whose catalog is
      owned per user (OneDrive, personal Drive) have nothing to index with the
      service account; their catalog is built from the signing-in user's own
      token. That build used to run inline in the OAuth callback, so the browser
      sat on the redirect for the length of a full drive walk. It now runs in
      the background against one of these rows, which is what the UI polls.
    """

    __tablename__ = "connection_indexings"

    connection_id = Column(
        String(36),
        ForeignKey("connections.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # NULL = the org-shared run. Set = a per-user catalog sync for this user.
    # Plain indexed column rather than a declared FK: the column is added by an
    # ALTER, and SQLite (the test/dev backend) cannot ALTER in a constraint, so a
    # declared FK here would describe a constraint the migrated database doesn't
    # have. Rows are read scoped by connection_id + user_id, never joined.
    user_id = Column(String(36), nullable=True, index=True)

    status = Column(
        String,
        nullable=False,
        default=ConnectionIndexingStatus.PENDING.value,
        index=True,
    )
    phase = Column(String(64), nullable=True)
    current_item = Column(String, nullable=True)
    progress_done = Column(Integer, nullable=False, default=0)
    progress_total = Column(Integer, nullable=False, default=0)

    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    # Last progress reported by the source. Not `updated_at`: the liveness
    # heartbeat bumps that even while the run is stuck.
    last_activity_at = Column(DateTime, nullable=True)

    error = Column(Text, nullable=True)
    stats_json = Column(JSON, nullable=True)
    events_json = Column(JSON, nullable=True)  # List[{ts, level, phase, message, done, total}]

    # Durable progress (see ConnectionIndexingUnit). `fingerprint` identifies
    # the crawl (connection settings + scope); a later run with the same
    # fingerprint may continue an interrupted one. `resumed_from_id` names the
    # run whose finished units this one took over; `attempt` counts the chain.
    fingerprint = Column(String(64), nullable=True)
    resumed_from_id = Column(String(36), nullable=True)
    attempt = Column(Integer, nullable=False, default=1, server_default="1")

    # Why this run exists and who asked for it, for the run history.
    # `trigger_source`: manual (someone pressed Reindex), schedule (automatic
    # reindex), created / edited (the connection was saved), sign_in (a user
    # connected their own account). NULL on runs from before these columns.
    # `triggered_by_user_id` is the person, when there is one; a plain column
    # for the same reason as `user_id` above. Not to be confused with
    # `user_id`, which is the run's scope (whose catalog), not who started it.
    trigger_source = Column(String(32), nullable=True)
    triggered_by_user_id = Column(String(36), nullable=True)

    connection = relationship("Connection", back_populates="indexings")

    def is_active(self) -> bool:
        return self.status in (
            ConnectionIndexingStatus.PENDING.value,
            ConnectionIndexingStatus.RUNNING.value,
        )

    def mark_running(self) -> None:
        self.status = ConnectionIndexingStatus.RUNNING.value
        self.started_at = func.now()

    def mark_completed(self, stats: dict | None = None) -> None:
        self.status = ConnectionIndexingStatus.COMPLETED.value
        self.finished_at = func.now()
        if stats is not None:
            self.stats_json = stats

    def mark_failed(self, error: str) -> None:
        self.status = ConnectionIndexingStatus.FAILED.value
        self.finished_at = func.now()
        self.error = error

    def mark_cancelled(self) -> None:
        self.status = ConnectionIndexingStatus.CANCELLED.value
        self.finished_at = func.now()

    def is_terminal(self) -> bool:
        return self.status in TERMINAL_INDEXING_STATUSES

    def __repr__(self) -> str:
        scope = f" user_id={self.user_id}" if self.user_id else ""
        return (
            f"<ConnectionIndexing id={self.id} connection_id={self.connection_id}"
            f"{scope} status={self.status} {self.progress_done}/{self.progress_total}>"
        )


class ConnectionIndexingUnit(BaseSchema):
    """One finished piece of an indexing run's crawl: a table, a semantic
    model, a file — whatever the source client reads as a unit.

    Discovery used to live only in memory until the run's single publish
    commit, so any failure, timeout, restart or stop threw away everything read
    so far. Clients now hand each finished unit to a sink that commits them
    here in small batches. The LIVE catalog is still written only by the
    publish step (from the units, in one short commit); this table is staging.

    Units belong to exactly one run, and so to one scope: the org-shared run or
    one user's run. A later run of the same crawl (same connection, same scope,
    same fingerprint) takes them over and skips re-reading them. They are
    deleted once their run publishes, and purged when abandoned.
    """

    __tablename__ = "connection_indexing_units"
    __table_args__ = (
        UniqueConstraint("indexing_id", "unit_key", name="uq_connection_indexing_unit_key"),
    )

    indexing_id = Column(
        String(36),
        ForeignKey("connection_indexings.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    connection_id = Column(String(36), nullable=False, index=True)
    user_id = Column(String(36), nullable=True)
    unit_key = Column(String(1024), nullable=False)
    unit_version = Column(String(255), nullable=True)
    payload = Column(JSON, nullable=True)
