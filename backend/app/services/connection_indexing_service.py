"""Connection indexing service — runs `refresh_schema` in the background
and tracks progress in the `connection_indexings` table.

Jobs execute on a dedicated daemon-thread event loop (`_get_background_loop`).
The request thread calls `asyncio.run_coroutine_threadsafe` to submit and
returns immediately — so the HTTP POST completes in milliseconds even if
the job takes minutes. A persistent loop (rather than the request's loop)
means the runner survives request completion in every deployment mode we
support, including FastAPI's sync TestClient used in e2e tests.

Multi-worker safety (per-pod election / APScheduler-backed runner) is a
follow-up hardening step.
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from datetime import datetime, timedelta
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import select, desc, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.errors.redact import sanitize_user_message
from app.data_sources.clients.progress import (
    IndexingCancelled, NOT_FOUND_REASON, SKIPPED_NAME_REASON, format_name_list, split_unreadable,
)
from app.models.connection import Connection
from app.models.connection_indexing import (
    ConnectionIndexing,
    ConnectionIndexingStatus,
    TERMINAL_INDEXING_STATUSES,
)
from app.services.connection_identity import catalog_requires_user_sign_in
from app.services import indexing_units


logger = logging.getLogger(__name__)


def _connection_secrets(connection) -> list:
    """The connection's secret values (passwords, tokens, keys), masked out of
    any error text written to the run's log. Read once, right after the
    connection loads: a failed refresh rolls the session back and expires it."""
    from app.services.connection_service import ConnectionService

    return ConnectionService._error_secrets(connection)


_PHASE_LABELS = {
    "connecting": "connecting to the source",
    "warming": "warming the cache",
    "saving": "saving the catalog",
    "syncing_agents": "syncing agents",
    "catalog_ready": "reading the catalog",
}


def _failure_message(prefix: str, phase, exc: BaseException, secrets) -> str:
    """``<prefix> while <phase>: <Type>: <message> (caused by …)`` — redacted.

    The phase says where the run stopped; the exception type makes terse
    messages (``KeyError: '…'``, an empty ``TimeoutError()``) intelligible.
    """
    from app.errors.redact import user_facing_error

    where = ""
    if phase in _PHASE_LABELS:
        where = f" while {_PHASE_LABELS[phase]}"
    elif phase:
        where = f" during the {str(phase).replace('_', ' ')} phase"
    return f"{prefix}{where}: {user_facing_error(exc, secrets)}"


# Cooperative cancellation. Keyed by indexing_id. The request thread sets the
# event via `request_cancel`; the runner thread (and the clients it drives via
# progress/cancel checks) poll it and abort at the next checkpoint — between
# schema items and, crucially, mid QVD→Parquet convert so a 40-minute job can
# actually be stopped. Guarded by a lock because setter and reader live on
# different threads.
_cancel_events: dict[str, threading.Event] = {}
_cancel_lock = threading.Lock()


def _get_cancel_event(indexing_id: str) -> threading.Event:
    with _cancel_lock:
        ev = _cancel_events.get(indexing_id)
        if ev is None:
            ev = threading.Event()
            _cancel_events[indexing_id] = ev
        return ev


def _signal_stop(indexing_id: str) -> None:
    """Stop a run living in THIS process, if it is here. Never creates an
    event: a run that already finished must not leave one behind."""
    with _cancel_lock:
        ev = _cancel_events.get(str(indexing_id))
    if ev is not None:
        ev.set()


def _clear_cancel_event(indexing_id: str) -> None:
    with _cancel_lock:
        _cancel_events.pop(indexing_id, None)


# A single daemon thread runs an event loop for the whole process — any thread
# can submit coroutines via `asyncio.run_coroutine_threadsafe(..., loop)`. This
# is what makes the runner survive the request that spawned it.
_background_loop: "asyncio.AbstractEventLoop | None" = None
_background_loop_lock = threading.Lock()


def _start_background_loop() -> asyncio.AbstractEventLoop:
    loop = asyncio.new_event_loop()

    def _run() -> None:
        asyncio.set_event_loop(loop)
        try:
            loop.run_forever()
        finally:
            loop.close()

    t = threading.Thread(target=_run, name="connection-indexing-loop", daemon=True)
    t.start()
    return loop


#: How many indexing runs may crawl a source at once.
#: Creating connections in bulk (an import, a scripted rollout) dispatched one
#: job per connection with nothing holding them back, so 100 new SharePoint
#: connections opened 100 simultaneous Graph crawls — enough to saturate the
#: loop and the outbound pool, and to slow down unrelated requests (including
#: an in-flight login) for minutes. Jobs still start immediately; they just
#: queue on this gate instead of all crawling at once.
#: Override with BOW_INDEXING_CONCURRENCY.
_INDEXING_CONCURRENCY = max(1, int(os.environ.get("BOW_INDEXING_CONCURRENCY", "4")))
_indexing_gate: "asyncio.Semaphore | None" = None
_indexing_gate_lock = threading.Lock()


def _get_indexing_gate() -> asyncio.Semaphore:
    """The concurrency gate, created on first use.

    Only ever awaited from the background loop, so a single instance is safe.
    """
    global _indexing_gate
    with _indexing_gate_lock:
        if _indexing_gate is None:
            _indexing_gate = asyncio.Semaphore(_INDEXING_CONCURRENCY)
        return _indexing_gate


def _get_background_loop() -> asyncio.AbstractEventLoop:
    global _background_loop
    with _background_loop_lock:
        if _background_loop is None or _background_loop.is_closed():
            _background_loop = _start_background_loop()
        return _background_loop


def shutdown_background_loop(timeout: float = 5.0) -> None:
    """Cancel pending tasks on the bg loop and stop it. Used by tests to keep
    a leaked indexing job from holding a Postgres `idle in transaction` lock
    across test boundaries (which blocks the per-test schema reset).
    """
    global _background_loop, _indexing_gate
    with _background_loop_lock:
        loop = _background_loop
        # The gate belongs to the loop it was created on; drop it alongside so
        # the next loop builds a fresh one.
        with _indexing_gate_lock:
            _indexing_gate = None
        if loop is None or loop.is_closed():
            _background_loop = None
            return

    async def _cancel_all() -> None:
        # `all_tasks` includes this coroutine's own task. Cancelling it and then
        # awaiting `shield(self)` can never complete, so every shutdown that
        # reached it burned the full `timeout` — ~5s of teardown per e2e test
        # that kicked off an indexing run. Exclude ourselves and wait for the
        # rest concurrently (one deadline for all, not one per task).
        me = asyncio.current_task()
        tasks = [t for t in asyncio.all_tasks(loop) if not t.done() and t is not me]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=timeout)

    try:
        fut = asyncio.run_coroutine_threadsafe(_cancel_all(), loop)
        fut.result(timeout=timeout + 1.0)
    except Exception:
        pass
    loop.call_soon_threadsafe(loop.stop)
    with _background_loop_lock:
        _background_loop = None


# How often we flush progress updates to the DB. Progress callbacks from the
# client loop can fire thousands of times; we coalesce into one write per
# `_PROGRESS_FLUSH_SECONDS` (plus one final flush at end-of-phase).
_PROGRESS_FLUSH_SECONDS = 0.25

# Per-run event log cap. Keep enough to be useful, drop oldest beyond.
_EVENT_LOG_MAX = 200
# When a run's log outgrows the cap, what is kept: how the run began, every
# warning and error (up to `_EVENT_KEEP_PROBLEMS`), and the latest lines.
# Progress lines from the middle go first; they are the ones that repeat.
_EVENT_KEEP_HEAD = 12
_EVENT_KEEP_PROBLEMS = 120

# Run history kept per connection and scope (shared / one user's).
_HISTORY_KEEP_RUNS = 50
_HISTORY_KEEP_DAYS = 90
_HISTORY_KEEP_ALWAYS = 5

# Why a run exists (`ConnectionIndexing.trigger_source`).
INDEXING_TRIGGERS = ("manual", "schedule", "created", "edited", "sign_in")


def _trim_events(events: list) -> list:
    """`events` cut to `_EVENT_LOG_MAX` lines without losing what explains the run.

    Dropping the oldest lines lost the start line (which worker, how much
    memory) and, on a long crawl, the warnings that said which parts were
    skipped — everything but the tail of progress. One marker line stands in
    for what was left out and keeps count across trims.
    """
    if len(events) <= _EVENT_LOG_MAX:
        return events
    omitted_before = sum(int(e.get("omitted") or 0) for e in events if isinstance(e, dict))
    lines = [e for e in events if not (isinstance(e, dict) and e.get("omitted"))]
    budget = _EVENT_LOG_MAX - 1  # one line is the marker
    keep = set(range(min(_EVENT_KEEP_HEAD, len(lines))))
    problems = [
        i for i, e in enumerate(lines)
        if isinstance(e, dict) and e.get("level") in ("warn", "warning", "error")
    ]
    keep.update(problems[-_EVENT_KEEP_PROBLEMS:])
    for i in range(len(lines) - 1, -1, -1):
        if len(keep) >= budget:
            break
        keep.add(i)
    kept = sorted(keep)[:budget] if len(keep) > budget else sorted(keep)
    dropped = len(lines) - len(kept) + omitted_before
    out = [lines[i] for i in kept]
    if dropped > 0:
        # Where the first gap is, so the log still reads in order.
        gap = next((n for n, i in enumerate(kept) if i != n), len(out))
        anchor = out[gap - 1] if gap else (out[0] if out else {})
        out.insert(gap, {
            "ts": anchor.get("ts") if isinstance(anchor, dict) else None,
            "level": "info",
            "phase": None,
            "message": f"… {dropped:,} earlier progress line(s) left out",
            "done": 0,
            "total": 0,
            "omitted": dropped,
        })
    return out


def _env_seconds(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


# Liveness. A run lives only in the process that started it, so a restart,
# deploy or OOM kill mid-run left its row `running` forever: every reindex
# returned that dead row as "in flight", the scheduled sweeper was blocked, and
# the UI showed a job that would never finish. The runner now touches
# `updated_at` every `_HEARTBEAT_SECONDS` (while queued on the gate, too); a
# non-terminal row silent for `_STALE_AFTER_SECONDS` has no runner anywhere and
# is failed the next time anyone reads it. Staleness is judged by the heartbeat
# rather than "everything active at boot", so one pod restarting never fails a
# run that is alive on another pod.
_HEARTBEAT_SECONDS = 30.0
# How often a run re-reads its own row. A stop request lands on whichever
# worker serves it, and the in-process cancel event only exists in the worker
# running the crawl; the row is the one signal every worker shares. So each run
# watches its row and stops itself once it is no longer pending/running —
# stopped by a user, replaced by a forced reindex, or reaped.
_CANCEL_POLL_SECONDS = _env_seconds("BOW_INDEXING_CANCEL_POLL_S", 2.0)
# How long a reindex waits for a run stopped moments ago to save its last
# batch of units, so it can continue from them (see `_await_units_settled`).
_SETTLE_WAIT_SECONDS = _env_seconds("BOW_INDEXING_SETTLE_WAIT_S", 10.0)
# A queued run does no work to stop, so it is checked less often.
_PENDING_POLL_SECONDS = _env_seconds("BOW_INDEXING_PENDING_POLL_S", 10.0)
_STALE_AFTER_SECONDS = _env_seconds("BOW_INDEXING_STALE_AFTER_S", 600)

# Stage timeouts. Discovery runs blocking client calls in a worker thread with
# no timeout of their own, so one hung catalog query held its gate slot — and,
# with `_INDEXING_CONCURRENCY` of them, every other connection's indexing —
# indefinitely.
#
# Discovery is stopped when the source reports NO PROGRESS for
# `_IDLE_TIMEOUT_SECONDS`, not when it has merely run long: a fixed total
# ceiling is simultaneously too long for a 2-minute SQL crawl that hung (the
# user waits the whole ceiling) and too short for a healthy multi-hour Power BI
# or SharePoint tenant walk (killed mid-way, and again on every retry). The
# total ceiling stays only as a last-resort bound.
#
# Warm keeps a total ceiling only — a single large QVD→Parquet convert can be
# legitimately quiet for a long time — and a warm timeout is non-fatal (the
# catalog is already indexed; the scheduled warmup retries).
_IDLE_TIMEOUT_SECONDS = _env_seconds("BOW_INDEXING_IDLE_TIMEOUT_S", 900)
_DISCOVERY_TIMEOUT_SECONDS = _env_seconds("BOW_INDEXING_TIMEOUT_S", 14400)
_WARM_TIMEOUT_SECONDS = _env_seconds("BOW_INDEXING_WARM_TIMEOUT_S", 7200)


def _rss_mb() -> Optional[int]:
    """Resident memory of this process in MB, or None where /proc is missing.

    Recorded on the run's event log so a worker killed for memory mid-run
    leaves its last reading behind, visible without cluster access.
    """
    try:
        with open("/proc/self/statm") as f:
            pages = int(f.read().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE") // (1024 * 1024)
    except (OSError, ValueError, IndexError):
        return None


def _rss_note() -> str:
    rss = _rss_mb()
    return f"rss {rss:,} MB" if rss is not None else "rss unknown"


class IndexingStageTimeout(Exception):
    """A stage of an indexing run ran out of time — in total, or (``idle``)
    without reporting any progress."""

    def __init__(self, stage: str, seconds: float, *, idle: bool = False,
                 last_phase: str | None = None):
        self.stage = stage
        self.seconds = seconds
        self.idle = idle
        minutes = max(1, round(seconds / 60))
        if idle:
            where = f" (last stage: {last_phase})" if last_phase else ""
            message = f"{stage} made no progress for {minutes} minute(s){where} and was stopped"
        else:
            message = f"{stage} did not finish within {minutes} minute(s) and was stopped"
        super().__init__(message)


async def _with_stage_timeout(
    coro,
    seconds: float,
    stage: str,
    *,
    idle_seconds: float | None = None,
    last_activity=None,
    last_phase=None,
):
    """Await `coro`, stopping it after `seconds` in total or — when
    `idle_seconds` is given — once `last_activity()` (a `time.perf_counter()`
    reading) is older than `idle_seconds`.

    Only these deadlines become `IndexingStageTimeout`; a TimeoutError raised by
    the work itself (a driver's own socket timeout) propagates unchanged.
    """
    task = asyncio.ensure_future(coro)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    poll = min(1.0, idle_seconds / 4) if idle_seconds else None
    try:
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise IndexingStageTimeout(stage, seconds)
            done, _ = await asyncio.wait(
                {task}, timeout=min(remaining, poll) if poll else remaining
            )
            if done:
                return task.result()
            if idle_seconds and time.perf_counter() - last_activity() >= idle_seconds:
                raise IndexingStageTimeout(
                    stage, idle_seconds, idle=True,
                    last_phase=last_phase() if last_phase else None,
                )
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait({task})


def _human_bytes(n: int) -> str:
    """Compact human-readable size (e.g. 1.5 GB) for indexing log lines."""
    step = 1024.0
    size = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < step or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= step
    return f"{size:.1f} PB"


class ConnectionIndexingService:
    """Create, poll, and (internally) run `ConnectionIndexing` rows."""

    @staticmethod
    def _scope_clause(user_id: Optional[str]):
        """Restrict a query to one indexing scope.

        `user_id=None` means the ORG-shared run (`user_id IS NULL`), not "any
        scope" — a user's own catalog sync must never be mistaken for the shared
        one, in either direction: the shared run would otherwise refuse to start
        while somebody's OneDrive sync was in flight.
        """
        if user_id is None:
            return ConnectionIndexing.user_id.is_(None)
        return ConnectionIndexing.user_id == str(user_id)

    async def get_latest(
        self,
        db: AsyncSession,
        connection_id: str,
        user_id: Optional[str] = None,
    ) -> Optional[ConnectionIndexing]:
        """Return the most recent indexing row for a connection scope (any status)."""
        result = await db.execute(
            select(ConnectionIndexing)
            .where(
                ConnectionIndexing.connection_id == str(connection_id),
                self._scope_clause(user_id),
            )
            .order_by(desc(ConnectionIndexing.created_at))
            .limit(1)
            .execution_options(populate_existing=True)
        )
        row = result.scalar_one_or_none()
        await self._reap_if_stale(db, row)
        return row

    async def get_active(
        self,
        db: AsyncSession,
        connection_id: str,
        user_id: Optional[str] = None,
    ) -> Optional[ConnectionIndexing]:
        """Return the current pending/running indexing row for a connection scope."""
        result = await db.execute(
            select(ConnectionIndexing)
            .where(
                ConnectionIndexing.connection_id == str(connection_id),
                self._scope_clause(user_id),
                ConnectionIndexing.status.in_([
                    ConnectionIndexingStatus.PENDING.value,
                    ConnectionIndexingStatus.RUNNING.value,
                ]),
            )
            .order_by(desc(ConnectionIndexing.created_at))
            .limit(1)
            # Re-read the heartbeat: callers poll this on one session
            # (`wait_for_active`), and an identity-map copy of `updated_at`
            # would make a live run look stale.
            .execution_options(populate_existing=True)
        )
        row = result.scalar_one_or_none()
        if await self._reap_if_stale(db, row):
            return None
        return row

    async def _reap_if_stale(
        self, db: AsyncSession, row: Optional[ConnectionIndexing]
    ) -> bool:
        """Fail a non-terminal row whose runner stopped heartbeating.

        Returns True when the row was reaped. See `_STALE_AFTER_SECONDS`.
        """
        if row is None or row.is_terminal():
            return False
        last_seen = row.updated_at or row.created_at
        if last_seen is None:
            return False
        silent_s = (datetime.utcnow() - last_seen).total_seconds()
        if silent_s < _STALE_AFTER_SECONDS:
            return False
        row.finished_at = datetime.utcnow()
        # `updated_at` is touched by every write the runner makes (heartbeat,
        # progress, events), so this is silence from the whole runner, not
        # missing progress.
        try:
            # Savepoint: on Postgres a failed statement would otherwise abort
            # the transaction, and the reap below would fail with it.
            async with db.begin_nested():
                saved = await indexing_units.count_units(db, str(row.id))
        except Exception:
            saved = 0
        was_queued = row.status == ConnectionIndexingStatus.PENDING.value or row.started_at is None
        minutes = max(1, round(silent_s / 60))
        resume_note = (
            f"Reindex to continue from the {saved:,} item(s) it already read."
            if saved else "Reindex to start it again."
        )
        if was_queued:
            # Nothing was read: the run was still waiting for its turn. Saying
            # "ran out of memory" about a run that never ran sends the admin
            # looking at the wrong thing.
            row.error = (
                f"Indexing never started: it was queued, and the server process that queued it "
                f"stopped reporting for {minutes} minute(s) — it most likely restarted or stalled "
                f"before the run's turn came. {resume_note}"
            )
        else:
            during = f" during {row.phase.replace('_', ' ')}" if row.phase else ""
            row.error = (
                f"Indexing stopped reporting for {minutes} minute(s){during} — "
                f"the server running it most likely restarted or ran out of memory. {resume_note}"
            )
        row.status = ConnectionIndexingStatus.FAILED.value
        # The log says so too: it otherwise just stops, and it is the log that
        # gets copied into a support ticket.
        row.events_json = _trim_events(list(row.events_json or []) + [{
            "ts": datetime.utcnow().isoformat() + "Z",
            "level": "error",
            "phase": row.phase,
            "message": row.error,
            "done": row.progress_done or 0,
            "total": row.progress_total or 0,
        }])
        # Always recorded: it also tells a reindex there is nothing left to wait
        # for (`_await_units_settled`) — this run's worker is gone.
        row.stats_json = {**(row.stats_json or {}), "units_saved": saved}
        await db.commit()
        # Should a slow-but-alive runner exist in this process after all, stop
        # it at its next checkpoint rather than let it race a fresh run.
        #
        # This leaves a known defect in place: such a runner stops `cancelled`
        # after committing the catalog but before syncing agents (P2.2 in
        # docs/mssql-indexing-stale-reap-analysis.md). Removing the signal
        # fixes that, but a reaped-yet-live runner then continues through warm
        # and agent sync while `get_active` reports nothing active, so a
        # replacement run admitted by `start()` can overlap it inside one
        # worker and commit a stale catalog over the newer one. Deferred until
        # a two-run test establishes what that overlap actually does.
        _signal_stop(str(row.id))
        # Nobody watched this run end, whoever started it: announce it. Off the
        # caller's request, on the loop the runs use.
        try:
            asyncio.run_coroutine_threadsafe(
                self._alert_outcome(str(row.id), reaped=True), _get_background_loop()
            )
        except Exception:
            logger.warning("indexing.alert_schedule_failed", exc_info=True)
        logger.warning(
            "indexing.reaped_stale",
            extra={
                "connection_id": str(row.connection_id),
                "indexing_id": str(row.id),
                "silent_s": round(silent_s),
            },
        )
        return True

    async def request_cancel(
        self,
        db: AsyncSession,
        connection_id: str,
        user_id: Optional[str] = None,
        reason: str = "Cancelled by user",
    ) -> Optional[ConnectionIndexing]:
        """Request cancellation of the active indexing run for a connection scope.

        Signals the running task to stop cooperatively (kills an in-flight QVD
        convert subprocess mid-stream) and optimistically marks the row
        `cancelled` so polling reflects it immediately. The runner re-checks the
        cancel event before finalizing and will not flip a cancelled row back to
        completed. Returns the row, or None if nothing was active.

        Works from any worker: the in-process event stops a run living here at
        once; a run living in another worker sees its row turn `cancelled` on
        its next status poll (`_heartbeat`) and stops there.
        """
        row = await self.get_active(db, connection_id, user_id=user_id)
        if row is None:
            return None
        _signal_stop(str(row.id))
        row.status = ConnectionIndexingStatus.CANCELLED.value
        row.finished_at = datetime.utcnow()
        row.error = reason
        if user_id is None:
            # A stop must stick: without this the scheduled sweep saw the
            # (never-synced) connection as due again and restarted it on its
            # next tick, a minute or less after the user pressed Stop. Hold it
            # off until the connection's next scheduled time instead; a manual
            # reindex still starts at once (and continues from the kept work).
            await self._hold_off_scheduled_reindex(db, str(connection_id))
        await db.commit()
        await db.refresh(row)
        logger.info(
            "indexing.cancel.requested",
            extra={"connection_id": str(connection_id), "indexing_id": str(row.id)},
        )
        return row

    async def _hold_off_scheduled_reindex(self, db: AsyncSession, connection_id: str) -> None:
        try:
            from app.services.reindex_schedule import get_org_timezone, next_run_after

            conn = await db.get(Connection, connection_id)
            if conn is None:
                return
            tz = await get_org_timezone(db, str(conn.organization_id))
            conn.next_retry_at = next_run_after(conn, datetime.utcnow(), tz)
        except Exception:
            logger.debug("indexing.cancel.hold_off_failed", exc_info=True)

    async def wait_for_active(
        self,
        db: AsyncSession,
        connection_id: str,
        *,
        poll_interval_s: float = 0.05,
        timeout_s: float = 600.0,
    ) -> None:
        """Block until any pending/running indexing for this connection reaches a
        terminal state. Used by sync paths (e.g. data-source-level refresh) that
        need a deterministic post-condition. Polls the row's status — runs on
        the request thread. Raises on timeout so callers can surface a clear
        error rather than proceeding on stale state.
        """
        deadline = time.perf_counter() + timeout_s
        while time.perf_counter() < deadline:
            active = await self.get_active(db, connection_id)
            if active is None:
                return
            await asyncio.sleep(poll_interval_s)
        logger.warning(
            "indexing.wait_for_active.timeout",
            extra={"connection_id": str(connection_id), "timeout_s": timeout_s},
        )
        raise TimeoutError(
            f"Indexing for connection {connection_id} did not finish within {timeout_s}s"
        )

    async def start(
        self,
        db: AsyncSession,
        connection: Connection,
        *,
        user_id: Optional[str] = None,
        kick_off: bool = True,
        force_refresh: bool = False,
        resume: bool = True,
        trigger: Optional[str] = None,
        triggered_by: Optional[str] = None,
    ) -> ConnectionIndexing:
        """Create a pending indexing row and (unless already in-flight) kick off
        the background runner. Idempotent — returns the active row if one
        already exists.

        `user_id` selects the scope: omit it for the org-shared catalog run, pass
        a user for a per-user catalog sync (OneDrive / personal Drive after that
        user signs in). The two scopes are independent, so a user signing in
        never blocks — or is blocked by — the shared run. `force_refresh` is
        set for an explicit personal refresh; routine OAuth sign-in can reuse
        known model definitions. The option is persisted for the worker.

        Durable progress: when the scope's most recent run of the same crawl
        (`indexing_units.crawl_fingerprint`) was interrupted recently and kept
        finished units, the new run takes them over and its client skips them.
        `resume=False` (a forced reindex) always starts from scratch.

        `trigger` says why the run exists (one of `INDEXING_TRIGGERS`) and
        `triggered_by` which user asked for it, if a person did: the run
        history shows both. They describe the request that created the row, so
        a call that returns an already active run leaves that run's as they are.
        """
        existing = await self.get_active(db, str(connection.id), user_id=user_id)
        if existing is not None:
            return existing

        fingerprint = indexing_units.crawl_fingerprint(connection, user_id)
        if resume:
            await self._await_units_settled(db, str(connection.id), user_id)
        previous = None
        lookup_failed = False
        try:
            # Savepoint: a failed lookup must not abort the transaction the
            # new run is about to be written in (Postgres).
            async with db.begin_nested():
                await indexing_units.purge_stale_units(db, str(connection.id))
                if resume:
                    previous = await indexing_units.find_resumable(
                        db, str(connection.id), user_id, fingerprint
                    )
        except Exception:
            # Resume is an optimization; never let it block a run.
            logger.warning("indexing.resume_lookup_failed", exc_info=True)
            previous = None
            lookup_failed = True

        row = ConnectionIndexing(
            connection_id=str(connection.id),
            user_id=str(user_id) if user_id else None,
            status=ConnectionIndexingStatus.PENDING.value,
            phase=None,
            progress_done=0,
            progress_total=0,
            stats_json={"force_schema_refresh": True} if force_refresh else None,
            fingerprint=fingerprint,
            resumed_from_id=str(previous.id) if previous is not None else None,
            attempt=((previous.attempt or 1) + 1) if previous is not None else 1,
            trigger_source=trigger if trigger in INDEXING_TRIGGERS else None,
            triggered_by_user_id=str(triggered_by) if triggered_by else None,
            # First line of the run's log, written with the row: a run that
            # never gets to start (its worker dies while it waits its turn)
            # still shows that it was queued, when, and by which process.
            events_json=[{
                "ts": datetime.utcnow().isoformat() + "Z",
                "level": "info",
                "phase": None,
                "message": f"Queued (worker pid {os.getpid()}, {_rss_note()})",
                "done": 0,
                "total": 0,
            }],
        )
        db.add(row)
        await db.flush()
        if previous is not None:
            await indexing_units.adopt_units(db, str(previous.id), str(row.id))
        elif not lookup_failed:
            # Nothing in this scope can be continued any more: whatever an
            # earlier interrupted run staged is unreachable from here on.
            await self._drop_scope_units(db, str(connection.id), user_id)
        try:
            # Savepoint: history housekeeping must never cost the new run.
            async with db.begin_nested():
                await self._prune_history(db, str(connection.id), user_id, keep_id=str(row.id))
        except Exception:
            logger.warning("indexing.history_prune_failed", exc_info=True)
        await db.commit()
        await db.refresh(row)

        if kick_off:
            loop = _get_background_loop()
            asyncio.run_coroutine_threadsafe(self._run(row.id), loop)

        return row

    async def list_runs(
        self,
        db: AsyncSession,
        connection_id: str,
        *,
        limit: int = 20,
        offset: int = 0,
        status: Optional[str] = None,
    ) -> tuple[list[ConnectionIndexing], int]:
        """A connection's runs, newest first, in every scope (the shared
        catalog and each user's own), without their logs.

        Returns `(rows, total)`. `events_json` is not loaded: a page of runs
        would otherwise carry megabytes of log nobody opened.
        """
        from sqlalchemy import func as sa_func
        from sqlalchemy.orm import defer

        # A run whose worker died is only marked failed when somebody reads it;
        # do that first so the history never lists it as still running.
        active = (await db.execute(
            select(ConnectionIndexing).where(
                ConnectionIndexing.connection_id == str(connection_id),
                ConnectionIndexing.status.in_([
                    ConnectionIndexingStatus.PENDING.value,
                    ConnectionIndexingStatus.RUNNING.value,
                ]),
            ).execution_options(populate_existing=True)
        )).scalars().all()
        for row in active:
            await self._reap_if_stale(db, row)

        where = [ConnectionIndexing.connection_id == str(connection_id)]
        if status:
            where.append(ConnectionIndexing.status == status)
        total = (await db.execute(
            select(sa_func.count()).select_from(ConnectionIndexing).where(*where)
        )).scalar() or 0
        rows = (await db.execute(
            select(ConnectionIndexing)
            .where(*where)
            .options(defer(ConnectionIndexing.events_json))
            .order_by(desc(ConnectionIndexing.created_at), desc(ConnectionIndexing.id))
            .limit(limit)
            .offset(offset)
            .execution_options(populate_existing=True)
        )).scalars().all()
        return list(rows), int(total)

    async def get_run(
        self, db: AsyncSession, connection_id: str, run_id: str,
    ) -> Optional[ConnectionIndexing]:
        """One run of this connection, with its log. None when the run does
        not exist or belongs to another connection."""
        row = (await db.execute(
            select(ConnectionIndexing)
            .where(
                ConnectionIndexing.id == str(run_id),
                ConnectionIndexing.connection_id == str(connection_id),
            )
            .execution_options(populate_existing=True)
        )).scalars().first()
        if row is not None:
            await self._reap_if_stale(db, row)
        return row

    async def _prune_history(
        self, db: AsyncSession, connection_id: str, user_id: Optional[str], keep_id: str,
    ) -> None:
        """Bound the run history of one scope: the newest `_HISTORY_KEEP_RUNS`
        finished runs, and of those only the ones from the last
        `_HISTORY_KEEP_DAYS` days — except that the newest few stay however
        old, so a connection indexed once a year still shows its last runs."""
        from sqlalchemy import delete as _delete

        terminal = [
            ConnectionIndexingStatus.COMPLETED.value,
            ConnectionIndexingStatus.FAILED.value,
            ConnectionIndexingStatus.CANCELLED.value,
        ]
        rows = (await db.execute(
            select(ConnectionIndexing.id, ConnectionIndexing.created_at)
            .where(
                ConnectionIndexing.connection_id == str(connection_id),
                self._scope_clause(user_id),
                ConnectionIndexing.status.in_(terminal),
                ConnectionIndexing.id != keep_id,
            )
            .order_by(desc(ConnectionIndexing.created_at), desc(ConnectionIndexing.id))
        )).all()
        cutoff = datetime.utcnow() - timedelta(days=_HISTORY_KEEP_DAYS)
        doomed = [
            str(run_id) for position, (run_id, created_at) in enumerate(rows)
            if position >= _HISTORY_KEEP_RUNS
            or (position >= _HISTORY_KEEP_ALWAYS and created_at is not None and created_at < cutoff)
        ]
        if not doomed:
            return
        from app.models.connection_indexing import ConnectionIndexingUnit

        for start in range(0, len(doomed), 200):
            batch = doomed[start:start + 200]
            await db.execute(_delete(ConnectionIndexingUnit).where(ConnectionIndexingUnit.indexing_id.in_(batch)))
            await db.execute(_delete(ConnectionIndexing).where(ConnectionIndexing.id.in_(batch)))

    async def _await_units_settled(self, db: AsyncSession, connection_id: str, user_id: Optional[str]) -> None:
        """Give a just-interrupted run's worker a moment to save its last batch.

        A stop marks the row `cancelled` at once, but the worker writes the
        units it had queued only when it unwinds (`_settle_units`, which then
        records `units_saved`). A reindex sent in between found nothing to
        continue and started over. Wait — briefly, and only for a run that
        ended moments ago and has not settled — so Stop → Reindex continues.
        """
        deadline = time.perf_counter() + _SETTLE_WAIT_SECONDS
        while True:
            latest = (await db.execute(
                select(ConnectionIndexing)
                .where(
                    ConnectionIndexing.connection_id == str(connection_id),
                    self._scope_clause(user_id),
                )
                .order_by(desc(ConnectionIndexing.created_at))
                .limit(1)
                .execution_options(populate_existing=True)
            )).scalars().first()
            if (
                latest is None
                or latest.status not in (
                    ConnectionIndexingStatus.FAILED.value,
                    ConnectionIndexingStatus.CANCELLED.value,
                )
                or "units_saved" in (latest.stats_json or {})
                or latest.finished_at is None
                or (datetime.utcnow() - latest.finished_at).total_seconds() > _SETTLE_WAIT_SECONDS * 3
                or time.perf_counter() >= deadline
            ):
                return
            await db.commit()  # end the read transaction so the next read sees new rows
            await asyncio.sleep(0.2)

    async def _drop_scope_units(self, db: AsyncSession, connection_id: str, user_id: Optional[str]) -> None:
        from sqlalchemy import delete as _delete
        from app.models.connection_indexing import ConnectionIndexingUnit

        run_ids = select(ConnectionIndexing.id).where(
            ConnectionIndexing.connection_id == str(connection_id),
            self._scope_clause(user_id),
            ConnectionIndexing.status.in_([
                ConnectionIndexingStatus.FAILED.value,
                ConnectionIndexingStatus.CANCELLED.value,
                ConnectionIndexingStatus.COMPLETED.value,
            ]),
        )
        await db.execute(
            _delete(ConnectionIndexingUnit).where(ConnectionIndexingUnit.indexing_id.in_(run_ids))
        )

    async def _run(self, indexing_id: str) -> None:
        """Gate wrapper around `_run_inner`.

        Runs queue on `_get_indexing_gate()` so a bulk dispatch (N connections
        created at once) crawls a few sources at a time instead of all N. The
        row stays PENDING while queued, which is what the UI already renders.
        """
        heartbeat = asyncio.create_task(self._heartbeat(indexing_id))
        try:
            async with _get_indexing_gate():
                await self._run_inner(indexing_id)
        finally:
            heartbeat.cancel()
            try:
                await heartbeat
            except asyncio.CancelledError:
                pass
        await self._alert_outcome(str(indexing_id))

    @staticmethod
    async def _alert_outcome(indexing_id: str, *, reaped: bool = False) -> None:
        """Tell the connection's admins about a failed (or recovered) run.

        Runs after the outcome is committed, on its own short-lived engine like
        the run itself. Best-effort: an alert can never change the outcome.
        """
        from app.services.connection_alerts import notify_indexing_outcome
        from app.settings.database import create_async_database_engine_for_indexing

        engine = None
        try:
            engine = create_async_database_engine_for_indexing()
            session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
            async with session_factory() as db:
                await notify_indexing_outcome(db, indexing_id, reaped=reaped)
        except Exception:
            logger.warning("indexing.alert_failed", extra={"indexing_id": indexing_id}, exc_info=True)
        finally:
            if engine is not None:
                await engine.dispose()

    async def _heartbeat(self, indexing_id: str) -> None:
        """Keep the run's row alive, and stop the run when its row says so.

        Reads the row's status every `_CANCEL_POLL_SECONDS` while the run is
        running (every `_PENDING_POLL_SECONDS` while it waits on the gate):
        once the row is no longer pending/running — stopped from another
        worker, replaced by a forced reindex, reaped — the run in this process
        is told to stop at its next checkpoint. Touches `updated_at` every
        `_HEARTBEAT_SECONDS` so `_reap_if_stale` can tell a live run from one
        whose process died. One connection is held for the watch (autocommit,
        so no transaction stays open) instead of one per poll. Runs on the
        loop, not the worker thread, so a blocking client call cannot starve
        it. Cadence is counted in sleeps, not read off a clock."""
        from app.settings.database import create_async_database_engine_for_indexing

        engine = create_async_database_engine_for_indexing()
        failing = False
        since_beat = 0.0
        status: Optional[str] = None  # unknown until read: poll at the running pace
        conn = None
        active = (
            ConnectionIndexingStatus.PENDING.value,
            ConnectionIndexingStatus.RUNNING.value,
        )
        try:
            while True:
                interval = min(
                    _PENDING_POLL_SECONDS if status == ConnectionIndexingStatus.PENDING.value
                    else _CANCEL_POLL_SECONDS,
                    _HEARTBEAT_SECONDS,
                )
                await asyncio.sleep(interval)
                since_beat += interval
                try:
                    if conn is None:
                        conn = await engine.connect()
                        conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
                    status = (await conn.execute(
                        select(ConnectionIndexing.status).where(ConnectionIndexing.id == indexing_id)
                    )).scalar()
                    if status not in active:
                        if status != ConnectionIndexingStatus.COMPLETED.value:
                            _signal_stop(indexing_id)
                        return
                    if since_beat < _HEARTBEAT_SECONDS:
                        continue
                    since_beat = 0.0
                    result = await conn.execute(
                        update(ConnectionIndexing)
                        .where(
                            ConnectionIndexing.id == indexing_id,
                            ConnectionIndexing.status.in_(active),
                        )
                        .values(updated_at=datetime.utcnow())
                    )
                    if result.rowcount == 0:
                        _signal_stop(indexing_id)
                        return
                    if failing:
                        failing = False
                        logger.warning("indexing.heartbeat_recovered", extra={"indexing_id": indexing_id})
                except Exception:
                    # Drop the connection; the next tick opens a fresh one.
                    if conn is not None:
                        try:
                            await conn.close()
                        except Exception:
                            pass
                        conn = None
                    # A run whose heartbeat cannot be written is reaped after
                    # the stale window, so the first failure of a streak must
                    # be visible at default log levels.
                    if failing:
                        logger.debug("indexing.heartbeat_failed", exc_info=True)
                    else:
                        failing = True
                        logger.warning(
                            "indexing.heartbeat_failed",
                            extra={"indexing_id": indexing_id},
                            exc_info=True,
                        )
        finally:
            if conn is not None:
                try:
                    await conn.close()
                except Exception:
                    pass
            await engine.dispose()

    async def _run_inner(self, indexing_id: str) -> None:
        """Runner that opens a fresh session and executes `refresh_schema` (SQL connections)
        or `refresh_tools` (MCP/custom_api connections).

        Exceptions are captured onto the row — never re-raised. The task must
        not let its wrapping session outlive work, so we open/close a session
        for each significant phase (mark-running, progress flush, finalize).
        """
        # Avoid circular import at module load.
        from app.services.connection_service import ConnectionService
        from app.settings.database import create_async_database_engine_for_indexing

        # The loop this coroutine is currently executing on. Progress callbacks
        # fire from worker threads (via `asyncio.to_thread` inside aget_schemas)
        # and must post their flush coroutine BACK to this loop.
        runner_loop = asyncio.get_running_loop()
        start = time.perf_counter()

        # Cancellation flag for this run — set by `request_cancel` from a request
        # thread, polled here and inside the client's schema/warm loops.
        cancel_event = _get_cancel_event(indexing_id)

        # Dedicated NullPool engine for this run — see
        # `create_async_database_engine_for_indexing` for the rationale.
        engine = create_async_database_engine_for_indexing()
        session_factory = async_sessionmaker(
            engine, class_=AsyncSession, expire_on_commit=False,
        )

        def _new_session():
            return session_factory()

        # `events_json` is read, extended and written back by two writers on
        # separate sessions: `_append_event` and the progress `_flush`. Run
        # concurrently, the later commit drops the other's entries, so both
        # hold this lock around their read-modify-write.
        events_lock = asyncio.Lock()

        async def _append_event(level: str, phase: str | None, message: str,
                                done: int = 0, total: int = 0) -> None:
            """Append a single entry to the indexing row's events_json.

            Best-effort: a failure to log must never affect the run. Events
            are capped at `_EVENT_LOG_MAX` (see `_trim_events`).
            """
            try:
                async with events_lock, _new_session() as ev_db:
                    fresh = await ev_db.get(ConnectionIndexing, indexing_id)
                    if fresh is None:
                        return
                    events = list(fresh.events_json or [])
                    events.append({
                        "ts": datetime.utcnow().isoformat() + "Z",
                        "level": level,
                        "phase": phase,
                        "message": message,
                        "done": done,
                        "total": total,
                    })
                    fresh.events_json = _trim_events(events)
                    await ev_db.commit()
            except Exception:
                logger.debug("indexing.event_append_failed", exc_info=True)

        # Set once the connection loads; empty until then, so the last-ditch
        # handler below can always build a message.
        run_secrets: list = []
        run_state: dict = {"sink": None, "resumed_from": None, "attempt": 1}
        try:
            async with _new_session() as db:
                row = await db.get(ConnectionIndexing, indexing_id)
                if row is None:
                    logger.warning("indexing.run.missing", extra={"indexing_id": indexing_id})
                    return
                if row.is_terminal():
                    # Cancelled (or reaped) while queued on the gate — flipping
                    # it back to running would start work nobody wants.
                    return
                row.status = ConnectionIndexingStatus.RUNNING.value
                row.started_at = datetime.utcnow()
                row.last_activity_at = row.started_at
                await db.commit()

                # pid + memory on the run's own log: if the worker dies, the
                # next run's pid differs and the last reading shows how big it
                # had grown — the evidence an admin can send without kubectl.
                await _append_event(
                    "info", None,
                    f"Indexing started (worker pid {os.getpid()}, {_rss_note()})",
                )

                # Rollback expires ORM objects; error reporting must use a plain ID.
                run_connection_id = str(row.connection_id)
                conn_result = await db.execute(
                    select(Connection).where(Connection.id == run_connection_id)
                )
                connection = conn_result.scalar_one_or_none()
                if connection is None:
                    row.status = ConnectionIndexingStatus.FAILED.value
                    row.error = "Connection not found"
                    row.finished_at = datetime.utcnow()
                    await db.commit()
                    return
                run_secrets = _connection_secrets(connection)

                # Durable progress: the units this run took over from the
                # interrupted run it continues (if any), plus a sink the
                # client stages every newly finished unit in.
                staged_units = await indexing_units.load_units(db, indexing_id)
                unit_sink = indexing_units.IndexingUnitSink(
                    runner_loop, session_factory,
                    indexing_id=indexing_id,
                    connection_id=run_connection_id,
                    user_id=row.user_id,
                    staged=staged_units,
                )
                run_state["sink"] = unit_sink
                run_state["resumed_from"] = row.resumed_from_id
                run_state["attempt"] = row.attempt or 1
                if staged_units:
                    await _append_event(
                        "info", None,
                        f"Continuing the previous attempt (#{(row.attempt or 2) - 1}): "
                        f"{len(staged_units):,} item(s) it already read are reused",
                    )

                async def _confirm_still_wanted() -> None:
                    """Last check before the catalog is published: the run may
                    have been stopped from another worker since the watcher's
                    last poll. Raising abandons the publish (rolled back)."""
                    if cancel_event.is_set():
                        raise IndexingCancelled()
                    async with _new_session() as chk:
                        status = (await chk.execute(
                            select(ConnectionIndexing.status).where(ConnectionIndexing.id == indexing_id)
                        )).scalar()
                    if status not in (
                        ConnectionIndexingStatus.PENDING.value,
                        ConnectionIndexingStatus.RUNNING.value,
                    ):
                        cancel_event.set()
                        raise IndexingCancelled()

                # Progress state shared across the runner loop and worker
                # thread (where the client's `get_schemas` runs). Reads/writes
                # are guarded by a `threading.Lock` so we always observe a
                # consistent (phase, item, done, total) tuple even when the
                # callback fires mid-flush.
                last_flush_at = 0.0
                pending_state: dict = {
                    "phase": None, "item": None, "done": 0, "total": 0,
                    # Last progress report: wall clock for the UI, monotonic
                    # for the inactivity timeout.
                    "activity_at": datetime.utcnow(),
                    "activity_mono": time.perf_counter(),
                    # Rows of a file conversion durably saved so far (QVD
                    # resumable parts); a retry continues from them.
                    "saved": None,
                }
                state_lock = threading.Lock()
                activity_events: list[tuple] = []
                last_activity = {"phase": None, "bucket": -1, "time": 0.0}
                flush_lock = asyncio.Lock()
                flush_scheduled = False
                last_scheduled_at = float("-inf")

                def _state_snapshot() -> dict:
                    with state_lock:
                        return dict(pending_state)

                def _last_activity() -> float:
                    with state_lock:
                        return pending_state["activity_mono"]

                def _last_phase() -> str | None:
                    with state_lock:
                        return pending_state["phase"]

                async def _flush(force: bool = False) -> None:
                    nonlocal last_flush_at
                    async with flush_lock:
                        now = time.perf_counter()
                        if not force and (now - last_flush_at) < _PROGRESS_FLUSH_SECONDS:
                            return
                        # Snapshot after acquiring the write lock: queued flushes
                        # must never write an older snapshot over newer progress.
                        with state_lock:
                            snap = dict(pending_state)
                            events = list(activity_events)
                            activity_events.clear()
                        try:
                            async with events_lock, _new_session() as flush_db:
                                fresh = await flush_db.get(ConnectionIndexing, indexing_id)
                                if fresh is None:
                                    return
                                fresh.phase = snap["phase"]
                                fresh.current_item = snap["item"]
                                fresh.progress_done = snap["done"]
                                fresh.progress_total = snap["total"]
                                fresh.last_activity_at = snap["activity_at"]
                                if snap["saved"] is not None:
                                    saved_rows, saved_total = snap["saved"]
                                    fresh.stats_json = {
                                        **(fresh.stats_json or {}),
                                        "conversion_rows_saved": saved_rows,
                                        "conversion_rows_total": saved_total,
                                    }
                                history = list(fresh.events_json or [])
                                for ts, phase, item, done, total, transition in events:
                                    message = f"Phase: {phase}" if transition else str(item or phase)
                                    if total > 0:
                                        message += f" ({done}/{total})"
                                    history.append({"ts": ts, "level": "info", "phase": phase,
                                                    "message": message, "done": done, "total": total})
                                fresh.events_json = _trim_events(history)
                                await flush_db.commit()
                        except Exception:
                            with state_lock:
                                activity_events[:0] = events
                                del activity_events[:-_EVENT_LOG_MAX]
                            logger.debug("indexing.flush_failed", exc_info=True)
                        last_flush_at = now

                async def _scheduled_flush(delay: float):
                    nonlocal flush_scheduled
                    try:
                        if delay > 0:
                            await asyncio.sleep(delay)
                    finally:
                        # Re-arm BEFORE snapshotting: a report landing while this
                        # write is in progress must schedule its own flush, not
                        # be absorbed by one that already took its snapshot.
                        with state_lock:
                            flush_scheduled = False
                    await _flush(force=True)

                def progress_cb(phase, current_item, done, total):
                    nonlocal flush_scheduled, last_scheduled_at
                    # Called from inside `asyncio.to_thread(...)` — a worker
                    # thread (schema discovery or warm/convert). Raising here
                    # aborts that loop promptly on cancel.
                    if cancel_event.is_set():
                        raise IndexingCancelled()
                    # Update state under a lock so the runner loop never reads a
                    # torn (phase, item, done, total).
                    with state_lock:
                        # None counts (stage markers) keep the current ones, so
                        # a finished run still reports what discovery found.
                        if done is None:
                            done = pending_state["done"]
                        if total is None:
                            total = pending_state["total"]
                        pending_state["phase"] = phase
                        pending_state["item"] = current_item
                        pending_state["done"] = done
                        pending_state["total"] = total
                        now = time.perf_counter()
                        pending_state["activity_at"] = datetime.utcnow()
                        pending_state["activity_mono"] = now
                        transition = phase != last_activity["phase"]
                        bucket = int(10 * done / total) if total > 0 else -1
                        if phase and (transition or bucket > last_activity["bucket"] or
                                      (current_item and now - last_activity["time"] >= 5)):
                            activity_events.append((datetime.utcnow().isoformat() + "Z", phase,
                                                    current_item, done, total, transition))
                            del activity_events[:-_EVENT_LOG_MAX]
                            last_activity.update(phase=phase, bucket=bucket, time=now)

                        # Bound scheduled work as well as DB writes. A 35k-table
                        # crawl must not enqueue a coroutine for every column:
                        # at most one flush is pending at a time. It is a
                        # TRAILING flush (delayed, snapshotting when it runs), so
                        # the last report before a hang still reaches the row —
                        # dropping it would show the stage before the stuck one.
                        if flush_scheduled:
                            return
                        flush_scheduled = True
                        delay = max(0.0, _PROGRESS_FLUSH_SECONDS - (now - last_scheduled_at))
                        last_scheduled_at = now + delay

                    if runner_loop.is_closed():
                        with state_lock:
                            flush_scheduled = False
                        return
                    task = _scheduled_flush(delay)
                    try:
                        asyncio.run_coroutine_threadsafe(task, runner_loop)
                    except RuntimeError:
                        task.close()
                        with state_lock:
                            flush_scheduled = False

                def report_saved(saved_rows: int, total_rows: int) -> None:
                    """Rows of the file conversion durably saved; written with
                    the next progress flush (conversions report constantly)."""
                    with state_lock:
                        pending_state["saved"] = (saved_rows, total_rows)

                # Optional extension of the progress callback contract, read by
                # clients that save resumable work (`QVDClient.awarm_all`).
                progress_cb.report_saved = report_saved

                def _stage(phase: str) -> None:
                    """Record entry into a stage that reports no progress of its
                    own (connecting, saving, syncing), so a run stuck there
                    shows WHERE — instead of the last stage that did report."""
                    progress_cb(phase, None, None, None)

                svc = ConnectionService()
                from app.schemas.data_source_registry import (
                    tool_provider_types,
                    data_shape_for,
                    catalog_nouns_for,
                    REGISTRY,
                )
                is_tool_provider = connection.type in tool_provider_types()
                # Copy is driven by the registry's data_shape (files / objects /
                # tools / tables), not the binary tool-provider split — a OneDrive
                # or Power BI run must not report "N table(s)".
                data_shape = data_shape_for(connection.type)
                noun_sing, noun_plural = catalog_nouns_for(connection.type)
                _entry = REGISTRY.get(connection.type)
                from app.schemas.data_source_registry import connection_catalog_ownership
                catalog_ownership = connection_catalog_ownership(connection) if _entry else "shared"

                # ── Per-user catalog scope ──────────────────────────────────
                # A row carrying a user_id syncs THAT user's catalog with THAT
                # user's own credentials. This is the work the OAuth callback
                # used to do inline — a full drive walk on the redirect, with
                # the browser waiting on it — moved here so sign-in returns at
                # once and the progress is pollable.
                # Tool providers are the exception: their catalog is a flat tool
                # list, not a per-user schema overlay, so a user-scoped run just
                # means "discover with THIS user's token" — which is the only way
                # a per-user OAuth connector (DCR / OAuth app) can be indexed at
                # all. Fall through to the shared tool path with that identity.
                index_user = None
                if row.user_id and is_tool_provider:
                    from app.models.user import User

                    index_user = await db.get(User, str(row.user_id))

                if row.user_id and not is_tool_provider:
                    try:
                        _stage("connecting")
                        await _with_stage_timeout(
                            self._run_user_catalog_sync(
                                db=db,
                                new_session=_new_session,
                                indexing_id=indexing_id,
                                connection_id=run_connection_id,
                                user_id=str(row.user_id),
                                progress_cb=progress_cb,
                                flush=_flush,
                                append_event=_append_event,
                                state_snapshot=_state_snapshot,
                                started=start,
                                data_shape=data_shape,
                                nouns=(noun_sing, noun_plural),
                                force_refresh=bool((row.stats_json or {}).get("force_schema_refresh")),
                                secrets=run_secrets,
                                unit_sink=unit_sink,
                                before_publish=_confirm_still_wanted,
                                run_state=run_state,
                            ),
                            _DISCOVERY_TIMEOUT_SECONDS,
                            "Catalog sync",
                            idle_seconds=_IDLE_TIMEOUT_SECONDS,
                            last_activity=_last_activity,
                            last_phase=_last_phase,
                        )
                    except IndexingCancelled:
                        await self._finalize_cancelled(_new_session, indexing_id, _append_event, _state_snapshot)
                    except IndexingStageTimeout as exc:
                        cancel_event.set()
                        logger.warning(
                            "indexing.user_catalog.timeout",
                            extra={"indexing_id": indexing_id, "timeout_s": exc.seconds, "idle": exc.idle},
                        )
                        await _flush(force=True)
                        failure = _failure_message(
                            "Catalog sync failed", _state_snapshot()["phase"], exc,
                            run_secrets,
                        )
                        # Log the reason before the row turns terminal: a poller that
                        # sees "failed" stops polling and would miss a later event.
                        await _append_event("error", _state_snapshot()["phase"], failure)
                        async with _new_session() as err_db:
                            fresh = await err_db.get(ConnectionIndexing, indexing_id)
                            if fresh is not None and not fresh.is_terminal():
                                fresh.status = ConnectionIndexingStatus.FAILED.value
                                fresh.error = failure
                                fresh.finished_at = datetime.utcnow()
                                await err_db.commit()
                    return

                # Per-user-owned catalogs (OneDrive, personal Drive, mail) have
                # nothing to index admin-side — each user's catalog is fetched
                # when they sign in. Complete the run with an honest explanation
                # instead of a "Discovered 0 tables" that reads as broken.
                from app.schemas.data_source_registry import has_shared_mail_index
                mail_index_run = has_shared_mail_index(connection)
                if not is_tool_provider and catalog_ownership == "per_user" and not mail_index_run:
                    fresh = await db.get(ConnectionIndexing, indexing_id)
                    if fresh is None:
                        return
                    elapsed_s = round(time.perf_counter() - start, 3)
                    fresh.status = ConnectionIndexingStatus.COMPLETED.value
                    fresh.finished_at = datetime.utcnow()
                    fresh.error = None
                    fresh.stats_json = {
                        "table_count": 0,
                        "per_user_catalog": True,
                        "data_shape": data_shape,
                        "item_noun": noun_sing,
                        "item_noun_plural": noun_plural,
                        "elapsed_s": elapsed_s,
                    }
                    await db.commit()
                    await _append_event(
                        "info", None,
                        f"Per-user catalog — nothing to index admin-side; each "
                        f"user's {noun_plural} are indexed when they sign in",
                    )
                    return

                # Per-user OAuth connectors (an MCP/Custom-API tile connected via
                # DCR or an admin OAuth app) hold an OAuth client, never a token.
                # A run with no user in scope would go out unauthenticated and
                # come back 401 — on every scheduled sweep, with a red "Indexing
                # failed" the admin can do nothing about. Say what's actually
                # true instead: this catalog is discovered when a user signs in.
                if index_user is None and catalog_requires_user_sign_in(connection):
                    fresh = await db.get(ConnectionIndexing, indexing_id)
                    if fresh is None:
                        return
                    elapsed_s = round(time.perf_counter() - start, 3)
                    fresh.status = ConnectionIndexingStatus.COMPLETED.value
                    fresh.finished_at = datetime.utcnow()
                    fresh.error = None
                    fresh.stats_json = {
                        "table_count": 0,
                        "awaiting_user_sign_in": True,
                        "data_shape": data_shape,
                        "item_noun": noun_sing,
                        "item_noun_plural": noun_plural,
                        "elapsed_s": elapsed_s,
                    }
                    await db.commit()
                    await _append_event(
                        "info", None,
                        f"This connection signs in per user — {noun_plural} are "
                        f"discovered with each user's own credentials, so there is "
                        f"nothing to index with the connection's own.",
                    )
                    return

                try:
                    _stage("connecting")
                    if is_tool_provider:
                        discovery = svc.refresh_tools(
                            db=db,
                            connection=connection,
                            current_user=index_user,
                        )
                    else:
                        async def _diagnostics(stage: str, info: dict) -> None:
                            if stage == "discovered":
                                message = (
                                    f"Discovered {info['tables']:,} {noun_plural} / "
                                    f"{info['columns']:,} columns, {_rss_note()}"
                                )
                            else:
                                message = f"Saving catalog of {info['tables']:,} {noun_plural}, {_rss_note()}"
                            # Write the progress queued so far first, so the
                            # log keeps the order things happened in.
                            await _flush(force=True)
                            await _append_event("info", stage, message)

                        def _client_note(level: str, message: str) -> None:
                            """A line for this run's log from the client's
                            discovery (a retry, a skipped schema). Called from
                            its worker threads; the write happens on this loop."""
                            if runner_loop.is_closed():
                                return
                            text = sanitize_user_message(message, run_secrets, max_len=600)
                            line_level = "warn" if level in ("warn", "warning") else "info"
                            phase = _state_snapshot()["phase"]

                            async def _write() -> None:
                                # Progress lines queued before this note go in
                                # first, so the log reads in the order things
                                # happened.
                                await _flush(force=True)
                                await _append_event(line_level, phase, text)

                            note = _write()
                            try:
                                asyncio.run_coroutine_threadsafe(note, runner_loop)
                            except RuntimeError:
                                note.close()

                        discovery = svc.refresh_schema(
                            db=db,
                            connection=connection,
                            current_user=None,
                            progress_callback=progress_cb,
                            # The runner never reuses the fetched list; keeping
                            # it alive until finalize only raises peak memory.
                            keep_fresh_tables=False,
                            diagnostics_hook=_diagnostics,
                            unit_sink=unit_sink,
                            before_publish=_confirm_still_wanted,
                            event_sink=_client_note,
                            **({"defer_file_conversion": True} if connection.type == "network_dir" else {}),
                        )
                    items = await _with_stage_timeout(
                        discovery, _DISCOVERY_TIMEOUT_SECONDS, "Schema discovery",
                        idle_seconds=_IDLE_TIMEOUT_SECONDS,
                        last_activity=_last_activity,
                        last_phase=_last_phase,
                    )
                except IndexingCancelled:
                    await _flush(force=True)
                    await self._finalize_cancelled(_new_session, indexing_id, _append_event, _state_snapshot)
                    return
                except Exception as exc:  # pragma: no cover — surface via row
                    if cancel_event.is_set() and not isinstance(exc, IndexingStageTimeout):
                        # Stopped: whatever the client raised on the way out
                        # (a wrapped cancel, a closed connection) is the stop,
                        # not a failure of the crawl.
                        await _flush(force=True)
                        await self._finalize_cancelled(_new_session, indexing_id, _append_event, _state_snapshot)
                        return
                    if isinstance(exc, IndexingStageTimeout):
                        # The worker thread cannot be killed; this makes its
                        # next progress checkpoint raise so it stops working.
                        cancel_event.set()
                        logger.warning(
                            "indexing.run.timeout",
                            extra={"indexing_id": indexing_id, "timeout_s": exc.seconds, "idle": exc.idle},
                        )
                    else:
                        logger.exception("indexing.run.failed", extra={"indexing_id": indexing_id})
                    await _flush(force=True)
                    failure = _failure_message(
                        "Indexing failed", _state_snapshot()["phase"], exc,
                        run_secrets,
                    )
                    # Log the reason before the row turns terminal: a poller that
                    # sees "failed" stops polling and would miss a later event.
                    await _append_event("error", _state_snapshot()["phase"], failure)
                    # Use a fresh session — the service may have rolled back.
                    async with _new_session() as err_db:
                        fresh = await err_db.get(ConnectionIndexing, indexing_id)
                        if fresh is not None:
                            fresh.status = ConnectionIndexingStatus.FAILED.value
                            fresh.error = failure
                            fresh.finished_at = datetime.utcnow()
                        # Record the failure on the connection for the scheduled
                        # auto-reindex sweeper's diagnostics. next_retry_at was
                        # already stamped by the sweeper before kicking, so the
                        # connection won't be re-kicked until its interval elapses
                        # (user_required catalogs heal on user login meanwhile).
                        conn_row = await err_db.get(Connection, run_connection_id)
                        if conn_row is not None:
                            conn_row.last_reindex_error = failure
                        await err_db.commit()
                    return

                # Force one final flush so schema-phase progress ends at its total.
                await _flush(force=True)

                # ── Warm phase — the expensive part for file-based sources. ──
                # For QVD this is the 40-minute QVD→Parquet convert. We now run it
                # *inside* the tracked run (awaited, progress-reported, cancellable)
                # so the bar reflects real work and doesn't settle at 100% while a
                # long convert is still churning in the background. Warm failures
                # are non-fatal: the catalog is already indexed and the scheduled
                # warmup retries the convert.
                extra_stats: dict = {}
                if not is_tool_provider:
                    warm_timed_out = threading.Event()
                    try:
                        _stage("warming")
                        if getattr(svc, "pending_file_conversions", False):
                            # The first catalog commit already made documents and pending
                            # captures visible. Publish decoded schemas in a second commit.
                            def warm_progress(*args):
                                if warm_timed_out.is_set():
                                    raise IndexingCancelled()
                                return progress_cb(*args)
                            items = await _with_stage_timeout(
                                svc.refresh_schema(db, connection, progress_callback=warm_progress,
                                                   keep_fresh_tables=False),
                                _WARM_TIMEOUT_SECONDS, "File table conversion",
                            )
                        else:
                            client = await svc.construct_client(db, connection, catalog_only=True)
                            await _with_stage_timeout(
                                client.awarm_all(
                                    progress_callback=progress_cb,
                                    cancel_check=lambda: cancel_event.is_set() or warm_timed_out.is_set(),
                                ),
                                _WARM_TIMEOUT_SECONDS,
                                "Cache warm",
                            )
                            extra_stats = client.index_stats() or {}
                        await _flush(force=True)
                    except IndexingCancelled:
                        await self._finalize_cancelled(
                            _new_session, indexing_id, _append_event, _state_snapshot
                        )
                        return
                    except HTTPException as exc:
                        # Expected for user_required connections: warming runs in a
                        # background context with no current_user, so credential
                        # resolution returns 403. The first user-initiated query warms
                        # the cache instead. Log cleanly without a scary traceback.
                        logger.debug("indexing.warm.skipped status=%s detail=%s", exc.status_code, exc.detail)
                    except IndexingStageTimeout as warm_exc:
                        # Non-fatal like any warm failure; stop the convert at
                        # its next cancel check without cancelling the run.
                        warm_timed_out.set()
                        logger.warning(
                            "indexing.warm.timeout",
                            extra={"indexing_id": indexing_id, "timeout_s": warm_exc.seconds},
                        )
                        await _append_event(
                            "warn", _state_snapshot()["phase"],
                            f"{warm_exc} (catalog still indexed)",
                        )
                    except Exception as warm_exc:
                        logger.warning("indexing.warm.failed", exc_info=True)
                        await _append_event(
                            "warn", _state_snapshot()["phase"],
                            _failure_message(
                                "Cache warm failed (catalog still indexed)", None,
                                warm_exc, run_secrets,
                            ),
                        )

                # A cancel that arrived during sync/finalize still wins.
                if cancel_event.is_set():
                    await self._finalize_cancelled(
                        _new_session, indexing_id, _append_event, _state_snapshot
                    )
                    return

                # Catalog and all agent selections were published together by
                # refresh_schema. Never fan out again in separate transactions.
                synced_domains = getattr(svc, "last_synced_domains", 0)

                # Re-read: the identity map still holds the row as this runner
                # last wrote it. Another process may have reaped it (`failed`)
                # or a user cancelled it from another worker since; without the
                # re-read a reaped run ended `completed` with the reaper's
                # error kept (unchanged vs. the cached `None`, so never
                # written), and a cancel was overwritten.
                fresh = await db.get(ConnectionIndexing, indexing_id, populate_existing=True)
                if fresh is None:
                    return
                if fresh.status == ConnectionIndexingStatus.CANCELLED.value:
                    await self._finalize_cancelled(
                        _new_session, indexing_id, _append_event, _state_snapshot
                    )
                    return
                fresh.status = ConnectionIndexingStatus.COMPLETED.value
                fresh.finished_at = datetime.utcnow()
                fresh.error = None
                item_count = len(items) if items else 0
                # A mailbox has no catalog of its own: what the run indexed is
                # the messages now in its search index.
                if mail_index_run and getattr(svc, "last_fulltext_stats", None):
                    item_count = int(svc.last_fulltext_stats.get("files") or 0)
                elapsed_s = round(time.perf_counter() - start, 3)
                count_key = "tool_count" if is_tool_provider else "table_count"
                # Datasets/tables that were found but could not be introspected
                # (e.g. Power BI models with no Build permission / RLS). Captured
                # by refresh_schema on the service instance; report them on the
                # job so admins can see what was skipped and why, rather than the
                # models silently disappearing from the catalog.
                unreadable = list(getattr(svc, "last_discovery_diagnostics", []) or [])
                stats_json = {
                    count_key: item_count,
                    # Shape-aware copy for the UI ("Discovered N files", not
                    # "N tables"). Older runs lack these keys; consumers fall
                    # back to the tables/tools binary.
                    "data_shape": data_shape,
                    "item_noun": noun_sing,
                    "item_noun_plural": noun_plural,
                    "synced_domains": synced_domains,
                    "elapsed_s": elapsed_s,
                    **extra_stats,  # source_bytes / file_count / row_count for file sources
                }
                if unreadable:
                    stats_json["unreadable_datasets"] = unreadable
                    stats_json["unreadable_dataset_count"] = len(unreadable)
                stats_json.update(self._resume_stats(run_state))
                # A cache conversion that stopped short (warm timeout or
                # failure; the catalog is still indexed) keeps its saved rows:
                # say how much the next reindex or warmup continues from.
                saved_snap = _state_snapshot().get("saved")
                if saved_snap and saved_snap[0] < saved_snap[1]:
                    stats_json["conversion_rows_saved"], stats_json["conversion_rows_total"] = saved_snap
                # Full-text index tier: what the index now holds (files by
                # status, sections) and what this run wrote / reused / pruned.
                fulltext_stats = getattr(svc, "last_fulltext_stats", None)
                if fulltext_stats:
                    stats_json["fulltext"] = fulltext_stats
                fresh.stats_json = stats_json
                # Ensure progress_done == progress_total so the UI settles at 100%.
                if fresh.progress_total and fresh.progress_done < fresh.progress_total:
                    fresh.progress_done = fresh.progress_total
                # Published: the staged units have served their purpose.
                await indexing_units.delete_units(db, indexing_id)
                await db.commit()

                item_label = noun_sing if item_count == 1 else noun_plural
                size_note = ""
                if extra_stats.get("source_bytes"):
                    size_note = f" ({_human_bytes(extra_stats['source_bytes'])})"
                await _append_event(
                    "info", _state_snapshot()["phase"],
                    f"Completed: {item_count} {item_label} in {elapsed_s}s{size_note}",
                    done=item_count, total=item_count,
                )
                if fulltext_stats:
                    _by = fulltext_stats.get("by_status") or {}
                    _notes = [f"{fulltext_stats.get('files', 0)} {'messages' if mail_index_run else 'files'}, "
                              f"{fulltext_stats.get('sections', 0)} sections"]
                    if fulltext_stats.get("written") or fulltext_stats.get("reused"):
                        _notes.append(f"{fulltext_stats.get('written', 0)} read, "
                                      f"{fulltext_stats.get('reused', 0)} unchanged")
                    if fulltext_stats.get("pruned"):
                        _notes.append(f"{fulltext_stats['pruned']} removed")
                    for _k, _label in (("partial", "indexed up to a size limit"),
                                       ("no_text", "with no extractable text"),
                                       ("error", "could not be read")):
                        if _by.get(_k):
                            _notes.append(f"{_by[_k]} {_label}")
                    await _append_event(
                        "info", _state_snapshot()["phase"],
                        ("Mail search index: " if mail_index_run else "Full-text index: ") + "; ".join(_notes),
                    )
                elif mail_index_run and getattr(svc, "last_index_identity_missing", False):
                    await _append_event(
                        "warn", _state_snapshot()["phase"],
                        "Mail search index not updated: the mailbox could not be opened with the "
                        "connection's own identity, and no one who has pressed Reindex has a saved "
                        "sign-in on this connection. The index was left as it is. Sign in to the "
                        "connection and press Reindex.",
                    )
                if unreadable:
                    not_found, skipped, not_readable = split_unreadable(unreadable)
                    # Entries that say why (a schema Trino could not list, with
                    # the coordinator's error) are reported with that reason.
                    # "Check permissions" is a guess, right only for the
                    # sources that cannot say more.
                    explained = [d for d in not_readable if isinstance(d, dict) and d.get("reason")]
                    not_readable = [d for d in not_readable if d not in explained]
                    if explained:
                        shown = "; ".join(
                            f"{d.get('datasetName') or d.get('name') or d.get('datasetId')} ({d['reason']})"
                            for d in explained[:5]
                        )
                        more = f"; and {len(explained) - 5:,} more" if len(explained) > 5 else ""
                        await _append_event(
                            "warn", _state_snapshot()["phase"],
                            f"{len(explained):,} could not be read: "
                            + sanitize_user_message(shown + more, run_secrets, max_len=900),
                        )
                    for entries, text in (
                        (not_found, NOT_FOUND_REASON),
                        (skipped, f"skipped ({SKIPPED_NAME_REASON})"),
                        (not_readable, "found but not readable (check permissions)"),
                    ):
                        if entries:
                            names = format_name_list([
                                str(d.get("datasetName") or d.get("name") or d.get("datasetId"))
                                for d in entries
                            ])
                            await _append_event(
                                "warn", _state_snapshot()["phase"], f"{len(entries)} {text}: {names}",
                            )

        except IndexingCancelled:
            # A cancel that surfaced outside the inner handlers — treat as a
            # clean stop, never a failure.
            try:
                await self._finalize_cancelled(_new_session, indexing_id, _append_event, _state_snapshot)
            except Exception:
                pass
        except Exception as exc:  # pragma: no cover — last-ditch guard
            logger.exception("indexing.run.crash", extra={"indexing_id": indexing_id})
            failure = _failure_message("Indexing failed", None, exc, run_secrets)
            # Without this the log just stops: the admin saw progress lines
            # and then nothing, with no reason anywhere on the screen.
            await _append_event("error", None, failure)
            try:
                async with _new_session() as err_db:
                    fresh = await err_db.get(ConnectionIndexing, indexing_id)
                    if fresh is not None and not fresh.is_terminal():
                        fresh.status = ConnectionIndexingStatus.FAILED.value
                        fresh.error = failure
                        fresh.finished_at = datetime.utcnow()
                        await err_db.commit()
            except Exception:
                pass
        finally:
            await self._settle_units(_new_session, indexing_id, run_state)
            _clear_cancel_event(indexing_id)
            # Telemetry: schema/catalog sync finished, covers every completion
            # branch above via this single finally. Runs before engine.dispose()
            # so _new_session() is still backed by a live engine. Best-effort and
            # fully isolated from the run's own outcome — this is already a
            # background job, so nothing here adds request-path latency.
            try:
                from app.core.telemetry import telemetry
                async with _new_session() as tel_db:
                    fresh = await tel_db.get(ConnectionIndexing, indexing_id)
                    if fresh is not None and fresh.status == ConnectionIndexingStatus.COMPLETED.value:
                        conn = await tel_db.get(Connection, fresh.connection_id)
                        stats = fresh.stats_json or {}
                        await telemetry.capture(
                            "data_source_schema_synced",
                            {
                                "connection_id": fresh.connection_id,
                                "connection_type": conn.type if conn else None,
                                "table_count": stats.get("table_count"),
                                "item_noun": stats.get("item_noun"),
                            },
                            user_id=fresh.user_id,
                            org_id=conn.organization_id if conn else None,
                        )
            except Exception:
                logger.debug("indexing.telemetry_failed", exc_info=True)
            try:
                await engine.dispose()
            except Exception:
                logger.debug("indexing.engine_dispose_failed", exc_info=True)

    async def _run_user_catalog_sync(
        self,
        *,
        db: AsyncSession,
        new_session,
        indexing_id: str,
        connection_id: str,
        user_id: str,
        progress_cb,
        flush,
        append_event,
        state_snapshot,
        started: float,
        data_shape: str,
        nouns: tuple,
        force_refresh: bool = False,
        secrets: list | None = None,
        unit_sink=None,
        before_publish=None,
        run_state: dict | None = None,
    ) -> None:
        """Build ONE user's catalog for this connection, in the background.

        Discovers once with the user's credentials and publishes overlays for
        every linked agent in one transaction. Progress is written independently
        from the catalog so failures retain both the prior catalog and diagnostics.

        Never raises: the outcome lands on the indexing row.
        """
        from sqlalchemy.orm import selectinload

        from app.models.data_source import DataSource
        from app.models.user import User
        from app.services.data_source_service import DataSourceService

        noun_sing, noun_plural = nouns

        conn_row = await db.execute(
            select(Connection)
            .options(selectinload(Connection.data_sources))
            .where(Connection.id == connection_id)
        )
        connection = conn_row.scalar_one_or_none()
        ds_ids = [
            str(ds.id)
            for ds in (getattr(connection, "data_sources", None) or [])
            if getattr(ds, "deleted_at", None) is None
        ]

        await append_event(
            "info", None,
            f"Building your {noun_plural} catalog"
            + (f" across {len(ds_ids)} data source(s)" if len(ds_ids) > 1 else ""),
        )

        ds_service = DataSourceService()
        item_count = 0
        unreadable = []
        synced = 0
        try:
            async with new_session() as per_db:
                conn = await per_db.get(Connection, connection_id)
                user = await per_db.get(User, user_id)
                if conn is None or user is None:
                    raise ValueError("Connection or user no longer exists")
                tables, synced = await ds_service.refresh_user_connection_catalog(
                    per_db, conn, user, progress_callback=progress_cb,
                    force_refresh=force_refresh,
                    unit_sink=unit_sink,
                    before_publish=before_publish,
                )
                unreadable = ds_service.last_discovery_diagnostics
                item_count = len(tables)
        except IndexingCancelled:
            await self._finalize_cancelled(new_session, indexing_id, append_event, state_snapshot)
            return
        except Exception as exc:
            with _cancel_lock:
                stop_event = _cancel_events.get(str(indexing_id))
            if stop_event is not None and stop_event.is_set():
                # Stopped: the error is how the client unwound, not a failure.
                await self._finalize_cancelled(new_session, indexing_id, append_event, state_snapshot)
                return
            logger.exception(
                "indexing.user_catalog.failed",
                extra={"indexing_id": indexing_id, "user_id": user_id},
            )
            failure = _failure_message("Catalog sync failed", state_snapshot()["phase"], exc, secrets or [])
            # Log the reason before the row turns terminal: a poller that
            # sees "failed" stops polling and would miss a later event.
            await append_event("error", state_snapshot()["phase"], failure)
            async with new_session() as err_db:
                fresh = await err_db.get(ConnectionIndexing, indexing_id)
                if fresh is not None:
                    fresh.status = ConnectionIndexingStatus.FAILED.value
                    fresh.error = failure
                    fresh.finished_at = datetime.utcnow()
                    await err_db.commit()
            return

        await flush(force=True)
        elapsed_s = round(time.perf_counter() - started, 3)
        async with new_session() as fin_db:
            fresh = await fin_db.get(ConnectionIndexing, indexing_id)
            if fresh is None:
                return
            fresh.status = ConnectionIndexingStatus.COMPLETED.value
            fresh.finished_at = datetime.utcnow()
            fresh.error = None
            fresh.stats_json = {
                "table_count": item_count,
                "user_catalog": True,
                "synced_domains": synced,
                "data_shape": data_shape,
                "item_noun": noun_sing,
                "item_noun_plural": noun_plural,
                "elapsed_s": elapsed_s,
            }
            if unreadable:
                fresh.stats_json["unreadable_datasets"] = unreadable
                fresh.stats_json["unreadable_dataset_count"] = len(unreadable)
            fresh.stats_json.update(self._resume_stats(run_state or {}))
            if fresh.progress_total and fresh.progress_done < fresh.progress_total:
                fresh.progress_done = fresh.progress_total
            await indexing_units.delete_units(fin_db, indexing_id)
            await fin_db.commit()

        if unreadable:
            for diagnostic in unreadable:
                await append_event(
                    "warn", state_snapshot()["phase"],
                    f"{diagnostic.get('datasetName') or diagnostic.get('datasetId')}: "
                    f"{diagnostic.get('reason', 'No tables discovered')}",
                )
        item_label = noun_sing if item_count == 1 else noun_plural
        await append_event(
            "info", state_snapshot()["phase"],
            f"Completed: {item_count} {item_label} in {elapsed_s}s",
            done=item_count, total=item_count,
        )
        logger.info(
            "indexing.user_catalog.completed",
            extra={
                "indexing_id": indexing_id,
                "user_id": user_id,
                "item_count": item_count,
                "elapsed_s": elapsed_s,
            },
        )

    @staticmethod
    def _resume_stats(run_state: dict) -> dict:
        sink = run_state.get("sink")
        out: dict = {}
        if run_state.get("resumed_from"):
            out["resumed_from"] = run_state["resumed_from"]
            out["attempt"] = run_state.get("attempt") or 2
        if sink is not None and sink.reused:
            out["units_reused"] = sink.reused
        return out

    async def _settle_units(self, new_session, indexing_id: str, run_state: dict) -> None:
        """On any exit: commit units the worker queued, and on an interrupted
        run record how many are kept, so the UI can say the next run continues
        from there. Best-effort: never changes the run's outcome."""
        sink = run_state.get("sink")
        try:
            async with new_session() as db:
                status = (await db.execute(
                    select(ConnectionIndexing.status).where(ConnectionIndexing.id == indexing_id)
                )).scalar()
            if status not in (
                ConnectionIndexingStatus.FAILED.value,
                ConnectionIndexingStatus.CANCELLED.value,
            ):
                # Published (or gone): the run's units were deleted with the
                # publish, and the worker's last partial batch must not be
                # written after that.
                if sink is not None:
                    sink.discard()
                return
            if sink is not None:
                await sink.aflush()
            async with new_session() as db:
                fresh = await db.get(ConnectionIndexing, indexing_id)
                if fresh is None:
                    return
                saved = await indexing_units.count_units(db, indexing_id)
                stats = dict(fresh.stats_json or {})
                stats["units_saved"] = saved
                stats.update(self._resume_stats(run_state))
                fresh.stats_json = stats
                await db.commit()
            if saved:
                logger.info(
                    "indexing.units.kept",
                    extra={"indexing_id": indexing_id, "units": saved},
                )
        except Exception:
            logger.debug("indexing.units.settle_failed", exc_info=True)

    async def _finalize_cancelled(
        self,
        new_session,
        indexing_id: str,
        append_event,
        state_snapshot,
    ) -> None:
        """Mark a run cancelled from inside the runner. Idempotent: if
        `request_cancel` already flipped the row (the common path), we only
        stamp finished_at/error when still missing and log the stop event once.
        """
        try:
            async with new_session() as db:
                fresh = await db.get(ConnectionIndexing, indexing_id)
                if fresh is None:
                    return
                if fresh.status in (
                    ConnectionIndexingStatus.FAILED.value,
                    ConnectionIndexingStatus.COMPLETED.value,
                ):
                    # Reaped (failed) or already finished elsewhere: the stop
                    # this run saw came from that, not from a user.
                    return
                fresh.status = ConnectionIndexingStatus.CANCELLED.value
                if fresh.finished_at is None:
                    fresh.finished_at = datetime.utcnow()
                if not fresh.error:
                    fresh.error = "Cancelled by user"
                await db.commit()
        except Exception:
            logger.debug("indexing.finalize_cancelled_failed", exc_info=True)
        try:
            await append_event("warn", state_snapshot()["phase"], "Indexing cancelled")
        except Exception:
            pass
        logger.info("indexing.cancelled", extra={"indexing_id": indexing_id})


async def start_member_catalog_sync(
    db: AsyncSession,
    connection: Connection,
    user,
    *,
    supersede: bool = True,
) -> bool:
    """Start the background run that builds one member's own catalog.

    The single rule for every per-user sign-in: OAuth callback, a manual token
    or login (`ConnectionService.save_windows_user_credentials`), per-data-source
    credentials, and the schema context's first-use backstop. The crawl runs as
    a tracked per-user `ConnectionIndexing` job in the background worker, never
    inside the caller's request or on its session's transaction.

    Every connection type that has a catalog is included, file sources too
    (a OneDrive, SharePoint or Documentum walk); tool providers have none, and
    a connection on no agent has nowhere to publish it.

    `supersede`: the member just saved new credentials, so a run still in
    flight was started for the old ones. It is stopped and a fresh run starts
    without resuming its units (the resume fingerprint hashes the connection's
    shared credentials, not the member's, so it cannot tell two logins apart).
    Without it an active run is left alone and returned as is.

    Best-effort: returns True only when a new run was started. On failure the
    session is rolled back so the caller can keep using it.
    """
    try:
        from app.schemas.data_source_registry import tool_provider_types
        if connection.type in tool_provider_types() or not (connection.data_sources or []):
            return False
        indexing = ConnectionIndexingService()
        if supersede:
            await indexing.request_cancel(
                db, str(connection.id), user_id=str(user.id),
                reason="Superseded: the member signed in again",
            )
        elif await indexing.get_active(db, str(connection.id), user_id=str(user.id)) is not None:
            return False
        await indexing.start(
            db=db, connection=connection, user_id=str(user.id),
            trigger="sign_in", triggered_by=str(user.id), resume=not supersede,
        )
        return True
    except Exception:
        try:
            await db.rollback()
        except Exception:
            pass
        logger.warning(
            "Per-user catalog sync could not start for connection %s user %s",
            getattr(connection, "id", None), getattr(user, "id", None), exc_info=True,
        )
        return False
