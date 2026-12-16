"""A custom table's refresh as a job (cqjobs01).

A refresh used to live inside whoever started it: the HTTP request for a
manual refresh, a create or an edit, and the scheduler's callback otherwise.
So nothing could stop it, a worker that died left its run "running" and its
table "running" for good, and a failure waited for the table's next
scheduled time.

Here the run row (`custom_table_runs`) is the job. `submit` writes it
`pending` and starts a task for it in this process; the row is what every
worker reads:

- One run per table at a time: a second request returns the run in flight.
- A few runs at a time per process (`BOW_CUSTOM_TABLE_CONCURRENCY`); the rest
  wait as `pending`.
- Stop (`request_stop`) works from any worker: it stamps the row, and the
  process running the job sees it on its next poll, cancels the query on the
  source and ends the run `cancelled`. The previous data keeps being served.
- Liveness: the runner touches the row every HEARTBEAT_SECONDS, queued or
  running. A row silent for STALE_AFTER_SECONDS has no runner anywhere; the
  sweep fails it, says whether it ever started, and resets its table's status.
- Retry: a failure that may pass (a lost connection, a worker that died) is
  tried again after a wait, MAX_ATTEMPTS in all. A refused query, a limit, a
  configuration error or a person's Stop is never retried. The one limit
  that is, once: the time limit met by a source that had gone silent.

Jobs run as tasks on the application's event loop (the blocking work is in
threads, as before), not on indexing's background loop: the refresh and its
run history write through the application's database engine, whose pooled
connections belong to that loop.
"""
import asyncio
import logging
import os
import threading
import time
from contextlib import suppress
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.models.connection import Connection
from app.models.connection_table import KIND_BOW, ConnectionTable
from app.models.custom_table_run import (
    ACTIVE_STATUSES,
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_PENDING,
    TRIGGER_RETRY,
    CustomTableRun,
    STATUS_RUNNING,
)
from app.services import custom_table_runs as runs

logger = logging.getLogger(__name__)


def _env_seconds(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _env_delays(name: str, default: tuple) -> tuple:
    try:
        values = tuple(float(v) for v in os.environ.get(name, "").split(",") if v.strip())
    except ValueError:
        return default
    return values if values and all(v > 0 for v in values) else default


CONCURRENCY = max(1, int(_env_seconds("BOW_CUSTOM_TABLE_CONCURRENCY", 2)))
HEARTBEAT_SECONDS = _env_seconds("BOW_CUSTOM_TABLE_HEARTBEAT_S", 30.0)
# How often a job re-reads its row for a Stop asked of another worker.
STOP_POLL_SECONDS = _env_seconds("BOW_CUSTOM_TABLE_STOP_POLL_S", 2.0)
# A queued job does no work to stop, so it is checked less often.
PENDING_POLL_SECONDS = _env_seconds("BOW_CUSTOM_TABLE_PENDING_POLL_S", 5.0)
STALE_AFTER_SECONDS = _env_seconds("BOW_CUSTOM_TABLE_STALE_AFTER_S", 180.0)
SWEEP_SECONDS = _env_seconds("BOW_CUSTOM_TABLE_SWEEP_S", 30.0)
# The wait before each retry; one more attempt than there are waits.
RETRY_DELAYS = _env_delays("BOW_CUSTOM_TABLE_RETRY_DELAYS_S", (60.0, 300.0, 900.0))
MAX_ATTEMPTS = len(RETRY_DELAYS) + 1

# A run's `rerun_trigger` once the run that follows it has been started: the
# trigger stays readable (the run was replaced, nobody stopped it), marked.
FOLLOWED = "~"

STOPPED_BY_PERSON = "user"
STOPPED_BY_SWEEP = "stale"

# Jobs living in THIS process: the task, and the refresh in flight once it
# has one (set by CustomQueryService.refresh). Touched from the event loop
# and, for the refresh's abort flag, from worker threads.
_lock = threading.Lock()
_tasks: dict[str, asyncio.Task] = {}
_live: dict[str, object] = {}
_stops: dict[str, str] = {}
_gates: dict[int, tuple] = {}
# What a job's refresh raised, kept until the caller that waits for it reads
# it, and the service instance a job was submitted through (this process only).
# Each job's turn (its slot in the gate) and the event its waiters wait on.
_slots: dict[str, "_Slot"] = {}
_tables: dict[str, str] = {}             # run id -> its table, for jobs of this process
_ended: dict[str, asyncio.Event] = {}
_outcomes: dict[str, BaseException] = {}
_services: dict[str, object] = {}
_closing = False
_timers: set = set()


def _gate() -> asyncio.Semaphore:
    """This loop's concurrency gate (a semaphore belongs to one loop)."""
    loop = asyncio.get_running_loop()
    held = _gates.get(id(loop))
    if held is None or held[0] is not loop:     # an id can be a closed loop's
        held = _gates[id(loop)] = (loop, asyncio.Semaphore(CONCURRENCY))
    return held[1]


class _Slot:
    """One job's turn in the gate, given back once."""

    def __init__(self, gate: asyncio.Semaphore):
        self._gate = gate

    def release(self) -> None:
        gate, self._gate = self._gate, None
        if gate is not None:
            gate.release()


def let_go(run_id: str) -> None:
    """The run `run_id` is closed, though its task is not over: it is waiting
    for a thread that a silent source still holds, which can be hours. Give
    its turn to the next job and stop keeping its waiters; the task keeps
    only the locks that stop anything writing next to that thread. Called on
    the event loop."""
    run_id = str(run_id)
    with _lock:
        slot, ended = _slots.pop(run_id, None), _ended.get(run_id)
    if slot is not None:
        slot.release()
    if ended is not None:
        ended.set()


def was_replaced(run) -> bool:
    """Whether `run` ended because the table's definition changed under it
    (a run of the new definition follows it), not because someone stopped it."""
    return bool(getattr(run, "rerun_trigger", None))


def register_live(run_id: str, run) -> None:
    with _lock:
        _live[str(run_id)] = run


def forget_live(run_id: str) -> None:
    with _lock:
        _live.pop(str(run_id), None)


def stop_reason(run_id: Optional[str]) -> Optional[str]:
    """Why the job `run_id` was told to stop in this process, if it was."""
    with _lock:
        return _stops.get(str(run_id)) if run_id else None


def is_local(run_id: str) -> bool:
    with _lock:
        task = _tasks.get(str(run_id))
    return task is not None and not task.done()


# ── classification ───────────────────────────────────────────────────────

# A source's own words for "this will fail the same way next time".
_PERMANENT = (
    "password authentication failed", "login failed", "authentication failed",
    "access denied", "permission denied", "not authorized", "insufficient privilege",
    "does not exist", "invalid object name", "invalid column name", "unknown column",
    "unknown table", "no such table", "no such column", "syntax error", "incorrect syntax",
    "undefined", "invalid identifier", "ora-00942", "ora-00904", "ora-01017",
    # The source's own time limit: the same query meets it again.
    "statement timeout", "maximum statement execution time",
)
# … and for "the connection, not the query".
_TRANSIENT = (
    "connection", "timeout", "timed out", "broken pipe", "reset by peer", "eof",
    "server closed", "terminat", "network", "unreachable", "refused", "temporar",
    "too many", "busy", "deadlock", "communication link", "link failure", "08s01",
    "08001", "10054", "10060", "ssl", "shutdown", "shutting down", "starting up",
    "in recovery", "lost", "killed", "cancel", "session is in the kill state",
)
_TRANSIENT_TYPES = ("OperationalError", "InterfaceError", "TimeoutError", "ConnectionError",
                    "DisconnectionError", "OSError", "InternalError")


def _chain(error: BaseException):
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        yield error
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)


def is_retryable(error: BaseException) -> bool:
    """Whether a refresh that failed with `error` may pass if tried again.

    Our own refusals and limits are never retried: the same query meets the
    same limit. A source's error is read from its text first (a wrong password
    is an OperationalError too), then from its type.
    """
    from app.data_sources.fast import extractor, incremental, loader

    if isinstance(error, extractor.ExtractionAborted):
        return bool(getattr(error, "retryable", False))
    if isinstance(error, (extractor.ExtractionRefused, incremental.IncrementalConfigError,
                          loader.SchemaChanged)):
        return False
    chain = list(_chain(error))
    text = " ".join(str(e) for e in chain).lower()
    if any(word in text for word in _PERMANENT):
        return False
    if any(isinstance(e, (ConnectionError, TimeoutError, OSError)) for e in chain):
        return True
    if any(type(e).__name__ in _TRANSIENT_TYPES for e in chain) and any(w in text for w in _TRANSIENT):
        return True
    return any(word in text for word in _TRANSIENT) and not any(
        type(e).__name__ in ("ProgrammingError", "DataError", "IntegrityError") for e in chain)


def _human(seconds: float) -> str:
    seconds = int(round(seconds))
    if seconds < 90:
        return f"{seconds} second(s)"
    return f"{round(seconds / 60)} minute(s)"


def plan_retry(attempt: int, error: BaseException) -> tuple:
    """`(when, note)`: when a run that failed with `error` on its `attempt`
    is tried again (None: it is not) and the line that says so in its log."""
    if not is_retryable(error):
        return None, None
    # An error may allow fewer attempts than the rule (`max_attempts`): the
    # time limit, which costs the source a long query each time.
    attempts = max(1, min(MAX_ATTEMPTS, int(getattr(error, "max_attempts", MAX_ATTEMPTS))))
    if attempt >= attempts:
        return None, (f"Attempt {attempt} of {attempts} failed; no more automatic retries. "
                      f"It is tried again at the table's next scheduled refresh, or with Refresh.")
    delay = RETRY_DELAYS[attempt - 1]
    return (datetime.utcnow() + timedelta(seconds=delay),
            f"Trying again in {_human(delay)} (attempt {attempt + 1} of {attempts}).")


# ── submitting ───────────────────────────────────────────────────────────

async def _active_run(db, table_id: str) -> Optional[CustomTableRun]:
    rows = (await db.execute(
        select(CustomTableRun)
        .where(CustomTableRun.connection_table_id == str(table_id),
               CustomTableRun.status.in_(ACTIVE_STATUSES))
        .order_by(CustomTableRun.started_at.asc())
    )).scalars().all()
    for row in rows:
        if await _reap_if_stale(db, row):
            continue
        return row
    return None


async def submit(db, connection: Connection, cq: ConnectionTable, *, trigger: str, full: bool = False,
                 user_id: Optional[str] = None, attempt: int = 1,
                 retry_of_run_id: Optional[str] = None, retry: bool = True,
                 supersede: bool = False, service=None) -> dict:
    """Queue a refresh of `cq` and start it in this process; the run's summary.

    One run per table, enforced by the database (a unique index over the
    runs that are queued or running): when one exists already, that one is
    returned with `already_running` and nothing new starts. A new run
    replaces any retry that was waiting (it is that retry, started early).

    `supersede` says the caller changed what the table holds. A run that is
    still queued reads the table when it starts, so it is left alone; one
    that is already running read the old definition, so it is told to stop
    and a fresh run is recorded to follow it (`start_follow_up`).
    """
    # Read before anything can roll the session back and expire them.
    table_id, connection_id = str(cq.id), str(connection.id)
    organization_id = str(connection.organization_id)
    active = await _active_run(db, table_id)
    if active is None:
        try:
            await db.execute(
                update(CustomTableRun)
                .where(CustomTableRun.connection_table_id == table_id,
                       CustomTableRun.next_retry_at.is_not(None))
                .values(next_retry_at=None)
                .execution_options(synchronize_session=False)
            )
            run = await runs.enqueue(
                db, connection_table_id=table_id, connection_id=connection_id,
                organization_id=organization_id, trigger=trigger, force_full=full,
                triggered_by_user_id=user_id, attempt=attempt, retry_of_run_id=retry_of_run_id,
            )
            out = runs.summary(run)
            run_id = str(run.id)
            await db.commit()
        except IntegrityError:
            # Another worker queued this table between the lookup and the
            # insert: its run is the one. Nothing of ours was written.
            await db.rollback()
            for row in (cq, connection):
                with suppress(Exception):
                    await db.refresh(row)
            active = await _active_run(db, table_id)
            if active is None:
                raise
        else:
            if service is not None:
                with _lock:
                    _services[run_id] = service
            _spawn(run_id, retry=retry)
            logger.info("custom_table.job.queued", extra={"run_id": run_id, "custom_query": table_id,
                                                         "trigger": trigger, "attempt": attempt})
            return out
    if supersede and active.status == STATUS_RUNNING:
        await _supersede(db, active, trigger=trigger, user_id=user_id)
    return {**runs.summary(active), "already_running": True}


async def _supersede(db, active: CustomTableRun, *, trigger: str, user_id: Optional[str]) -> None:
    """The running `active` read a definition that has since changed: record
    that a fresh run must follow it, and stop it (its result would be
    discarded at publication anyway)."""
    run_id = str(active.id)
    await db.refresh(active, with_for_update=True)
    if active.status not in ACTIVE_STATUSES:
        await db.rollback()
        return
    active.rerun_trigger = trigger
    active.rerun_by_user_id = str(user_id) if user_id else None
    if active.cancel_requested_at is None:
        active.cancel_requested_at = datetime.utcnow()
        active.events = runs.trim_events(list(active.events or []) + [
            runs.event("The table's definition changed while this refresh ran: stopping it. "
                       "A new refresh follows.", "warning")])
    await db.commit()
    logger.info("custom_table.job.superseded", extra={"run_id": run_id})
    stop_local(run_id, STOPPED_BY_PERSON)


def _spawn(run_id: str, *, retry: bool = True) -> asyncio.Task:
    task = asyncio.get_running_loop().create_task(_execute(run_id, retry=retry), name=f"custom-table-{run_id}")
    ended = asyncio.Event()
    with _lock:
        _tasks[run_id] = task
        _ended[run_id] = ended

    def done(t: asyncio.Task) -> None:
        ended.set()
        with _lock:
            if _tasks.get(run_id) is t:
                _tasks.pop(run_id, None)
            if _ended.get(run_id) is ended:
                _ended.pop(run_id, None)
            _stops.pop(run_id, None)
            _tables.pop(run_id, None)
            _live.pop(run_id, None)
            _services.pop(run_id, None)
        if not t.cancelled() and t.exception() is not None:
            logger.error("custom_table.job.crashed", extra={"run_id": run_id}, exc_info=t.exception())
        if not _closing:
            # A run recorded to follow this one (the definition changed under
            # it) starts now; the sweep is the backstop.
            with suppress(RuntimeError):
                follow = asyncio.get_running_loop().create_task(start_follow_up(run_id))
                _timers.add(follow)
                follow.add_done_callback(_timers.discard)

    task.add_done_callback(done)
    return task


async def wait(run_id: str) -> None:
    """Until the job `run_id` ends, when it lives in this process. A caller
    that is itself cancelled leaves the job running, and a job that was
    stopped does not cancel its caller. A job whose run is closed while a
    silent source still holds its thread has ended, for a waiter (`let_go`)."""
    with _lock:
        ended = _ended.get(str(run_id))
    if ended is not None:
        await ended.wait()


async def wait_gone(run_id: str) -> None:
    """Until the job's task itself is over, thread included."""
    with _lock:
        task = _tasks.get(str(run_id))
    if task is not None:
        await asyncio.wait({task})


async def wait_ended(run_id: str) -> Optional[CustomTableRun]:
    """Until the run `run_id` has ended, wherever it runs; its row then.
    Here that is the job's task; on another worker the row is polled."""
    from app.dependencies import async_session_maker

    run_id = str(run_id)
    await wait(run_id)
    while True:
        async with async_session_maker() as db:
            row = await db.get(CustomTableRun, run_id)
        if row is None or row.status not in ACTIVE_STATUSES:
            return row
        await asyncio.sleep(STOP_POLL_SECONDS)
        await wait(run_id)


def take_outcome(run_id: str) -> Optional[BaseException]:
    """What the job `run_id` raised in this process, once (None: nothing, or
    it ran elsewhere)."""
    with _lock:
        return _outcomes.pop(str(run_id), None)


async def _after_earlier_job(run_id: str) -> None:
    """Wait, without a turn, until no earlier job of the same table is left
    in this process.

    A run closed over a silent source (`let_go`) gave its turn back, but its
    thread still holds the table's file until the source answers or the
    connection dies. Its retry would take a turn and then wait for that file,
    for hours, and with a turn per stuck table nothing else in this process
    would refresh. So the retry waits here, where it costs no turn; it keeps
    its heartbeat and can still be stopped."""
    from app.dependencies import async_session_maker

    async with async_session_maker() as db:
        run = await db.get(CustomTableRun, run_id)
        table_id = str(run.connection_table_id) if run is not None else None
    if table_id is None:
        return
    with _lock:
        _tables[run_id] = table_id
        earlier = [task for other, task in _tasks.items()
                   if other != run_id and _tables.get(other) == table_id and not task.done()]
    if not earlier:
        return
    await runs.progress(run_id, phase="waiting", events=[runs.event(
        "The previous refresh of this table is still held by its source; "
        "waiting for it to let go before starting.", "warning")])
    await asyncio.wait(earlier)


async def _execute(run_id: str, *, retry: bool) -> None:
    """One job: wait for a turn, run the refresh, keep the row alive."""
    from app.dependencies import async_session_maker
    from app.models.user import User
    from app.services.custom_query_service import custom_query_service

    watcher = asyncio.create_task(_watch(run_id))
    slot = None
    try:
        await _after_earlier_job(run_id)
        gate = _gate()
        await gate.acquire()
        slot = _Slot(gate)
        with _lock:
            _slots[run_id] = slot
        async with async_session_maker() as db:
            run = await db.get(CustomTableRun, run_id)
            if run is None or run.status != STATUS_PENDING:
                return          # stopped or reaped while it waited
            if run.cancel_requested_at is not None:
                await _finish_stopped(run_id)
                return
            connection = await db.get(Connection, run.connection_id)
            cq = (await db.execute(
                select(ConnectionTable).where(
                    ConnectionTable.id == run.connection_table_id,
                    ConnectionTable.kind == KIND_BOW,
                    ConnectionTable.deleted_at.is_(None),
                )
            )).scalar_one_or_none()
            if connection is None or cq is None:
                await runs.finish(run_id, status=STATUS_CANCELLED,
                                  error="The table was deleted before its refresh started.")
                return
            user = await db.get(User, run.triggered_by_user_id) if run.triggered_by_user_id else None
            trigger, full, attempt = run.trigger, bool(run.force_full), int(run.attempt or 1)
            with _lock:
                service = _services.get(run_id) or custom_query_service
            try:
                await service.refresh(
                    db, connection, cq, current_user=user, trigger=trigger, full=full,
                    job={"run_id": run_id, "attempt": attempt, "retry": retry},
                )
            except Exception as e:
                # Recorded on the run by the refresh itself; kept for a
                # caller that waits for this job (`take_outcome`).
                with _lock:
                    if run_id not in _slots:
                        return      # closed and let go long ago: nobody waits for it
                    _outcomes[run_id] = e
                    while len(_outcomes) > 256:
                        _outcomes.pop(next(iter(_outcomes)))
    except asyncio.CancelledError:
        # Stopped (or the server is going down) before the refresh had a row
        # state of its own to close: while queued, or between two steps.
        await _drain(_close_if_open(run_id))
        raise
    finally:
        if slot is not None:
            with _lock:
                _slots.pop(run_id, None)
            slot.release()
        watcher.cancel()
        with suppress(asyncio.CancelledError, Exception):
            await watcher


async def _drain(coro) -> None:
    """Run cleanup to completion however many times this task is cancelled."""
    task = asyncio.create_task(coro)
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
    with suppress(Exception):
        task.result()


async def _close_if_open(run_id: str) -> None:
    """End a job that was cancelled before its refresh recorded how it ended."""
    from app.dependencies import async_session_maker

    try:
        async with async_session_maker() as db:
            run = await db.get(CustomTableRun, run_id)
            if run is None or run.status not in ACTIVE_STATUSES:
                return
            stopped = run.cancel_requested_at is not None or stop_reason(run_id) == STOPPED_BY_PERSON
        if stopped:
            await _finish_stopped(run_id)
        else:
            await _fail_interrupted(run_id, "The server stopped before this refresh could finish.")
    except Exception:
        logger.warning("custom_table.job.close_failed", extra={"run_id": run_id}, exc_info=True)


async def stopped_message(db, run: CustomTableRun) -> str:
    who = None
    if run.cancelled_by_user_id:
        from app.models.user import User

        user = await db.get(User, run.cancelled_by_user_id)
        who = (user.name or user.email) if user is not None else None
    if run.rerun_trigger and not who:
        return ("Stopped: the table's definition changed while this refresh ran. "
                "The previous data is still being served; a new refresh follows.")
    by = f" by {who}" if who else ""
    return f"Stopped{by}. The previous data is still being served."


async def _finish_stopped(run_id: str) -> None:
    """A job stopped before it did any work: close the row, leave the table
    as it was."""
    from app.dependencies import async_session_maker

    async with async_session_maker() as db:
        run = await db.get(CustomTableRun, run_id)
        if run is None or run.status not in ACTIVE_STATUSES:
            return
        message = await stopped_message(db, run)
        table_id = run.connection_table_id
    if not await runs.finish(run_id, status=STATUS_CANCELLED, error=message,
                             events=[runs.event(message, "warning")]):
        return          # ended meanwhile by whoever ran it: that ending stands
    async with async_session_maker() as db:
        table = await db.get(ConnectionTable, table_id)
        if table is not None and table.deleted_at is None and table.last_refresh_status in ("running", "pending"):
            table.last_refresh_status = "cancelled"
            table.last_refresh_error = message
            await db.commit()


async def _fail_interrupted(run_id: str, message: str, *, retry_at: Optional[datetime] = None,
                            note: Optional[str] = None) -> bool:
    """Fail a run whose runner is gone, and take its table out of "running".

    False when the run had ended already: a runner that was only stalled may
    finish its run between the sweep's claim and this write. Its ending
    stands, the table is left as it set it and no retry is planned."""
    from app.dependencies import async_session_maker

    async with async_session_maker() as db:
        run = await db.get(CustomTableRun, run_id)
        if run is None or run.status not in ACTIVE_STATUSES:
            return False
        attempt, table_id = int(run.attempt or 1), run.connection_table_id
    if retry_at is None and note is None:
        retry_at, note = plan_retry(attempt, ConnectionError(message))
    events = [runs.event(message, "error")]
    if note:
        events.append(runs.event(note, "warning"))
    if not await runs.finish(run_id, status=STATUS_FAILED, error=message, events=events,
                             next_retry_at=retry_at):
        return False
    async with async_session_maker() as db:
        table = await db.get(ConnectionTable, table_id)
        if table is not None and table.deleted_at is None and table.last_refresh_status in ("running", "pending"):
            table.last_refresh_status = "error"
            table.last_refresh_error = message
            await db.commit()
    arm_retry(run_id, retry_at)
    return True


# ── watching a job from the process that runs it ─────────────────────────

async def _watch(run_id: str) -> None:
    """Keep the job's row alive and stop the job when its row says so.

    Runs on the loop, not in the worker thread, so a blocking source call
    cannot starve it. A failure to reach the database is logged once per
    streak: a job whose heartbeat cannot be written is failed by the sweep.
    """
    since_beat, failing, status = 0.0, False, STATUS_PENDING
    while True:
        interval = min(PENDING_POLL_SECONDS if status == STATUS_PENDING else STOP_POLL_SECONDS,
                       HEARTBEAT_SECONDS)
        await asyncio.sleep(interval)
        since_beat += interval
        try:
            if since_beat >= HEARTBEAT_SECONDS:
                since_beat = 0.0
                status, stop_at = await runs.heartbeat(run_id)
            else:
                status, stop_at = await _read(run_id)
            if failing:
                failing = False
                logger.warning("custom_table.job.heartbeat_recovered", extra={"run_id": run_id})
        except Exception:
            if not failing:
                failing = True
                logger.warning("custom_table.job.heartbeat_failed", extra={"run_id": run_id}, exc_info=True)
            continue
        if status is None:
            return
        if stop_at is not None and status in ACTIVE_STATUSES:
            stop_local(run_id, STOPPED_BY_PERSON)
            return
        if status not in ACTIVE_STATUSES:
            # Ended by someone else (reaped while this process was stalled):
            # stop the work rather than let it publish under a closed run.
            if status in (STATUS_FAILED, STATUS_CANCELLED) and is_local(run_id):
                stop_local(run_id, STOPPED_BY_SWEEP)
            return


async def _read(run_id: str) -> tuple:
    from app.dependencies import async_session_maker

    async with async_session_maker() as db:
        row = (await db.execute(
            select(CustomTableRun.status, CustomTableRun.cancel_requested_at)
            .where(CustomTableRun.id == run_id)
        )).first()
    return (row[0], row[1]) if row else (None, None)


def stop_local(run_id: str, reason: str) -> bool:
    """Stop the job `run_id` if it lives in this process: cancel its query on
    the source, then its task. True when it was here."""
    run_id = str(run_id)
    with _lock:
        task, live = _tasks.get(run_id), _live.get(run_id)
        if task is None or task.done():
            return False
        _stops[run_id] = reason
    if live is not None:
        live.abort.set()
        threading.Thread(target=_cancel_at_source, args=(live,), daemon=True,
                         name=f"custom-table-cancel-{run_id}").start()
    task.cancel()
    return True


def _cancel_at_source(live) -> None:
    """Ask the source to stop the query this run is waiting on. Best effort:
    a source with no cancel stops at its next batch instead."""
    from app.data_sources import query_cancellation

    ident, client = getattr(live, "thread_ident", None), getattr(live, "client", None)
    if ident is None or client is None:
        return
    try:
        outcome = query_cancellation.cancel_thread(client, ident)
        live.note(f"Asked the source to stop the query: {outcome}.")
        logger.info("custom_table.job.source_cancel", extra={"run_id": live.run_id, "outcome": outcome})
    except Exception:
        logger.warning("custom_table.job.source_cancel_failed", exc_info=True)


# ── stop, from any worker ────────────────────────────────────────────────

async def request_stop(db, cq: ConnectionTable, user_id: Optional[str] = None) -> Optional[dict]:
    """Stop the table's refresh in flight, or call off the retry that is
    waiting. The run's summary, or None when there was nothing to stop."""
    run = await _active_run(db, str(cq.id))
    if run is None:
        waiting = (await db.execute(
            select(CustomTableRun)
            .where(CustomTableRun.connection_table_id == str(cq.id), CustomTableRun.next_retry_at.is_not(None))
            .order_by(CustomTableRun.started_at.desc())
        )).scalars().first()
        if waiting is None:
            return None
        waiting.next_retry_at = None
        waiting.events = runs.trim_events(list(waiting.events or []) + [
            runs.event("The retry that was waiting was called off.", "warning")])
        out = runs.summary(waiting)
        await db.commit()
        return out
    run_id = str(run.id)
    if run.cancel_requested_at is None:
        await db.refresh(run, with_for_update=True)
        run.cancel_requested_at = datetime.utcnow()
        run.cancelled_by_user_id = str(user_id) if user_id else None
        run.events = runs.trim_events(list(run.events or []) + [
            runs.event(f"Stop requested (received by worker pid {os.getpid()}).", "warning")])
        await db.commit()
    logger.info("custom_table.job.stop_requested", extra={"run_id": run_id, "custom_query": str(cq.id)})
    # Here: stop at once. Elsewhere: the owner sees the row on its next poll.
    stop_local(run_id, STOPPED_BY_PERSON)
    deadline = time.monotonic() + max(STOP_POLL_SECONDS * 3, 6.0)
    while time.monotonic() < deadline:
        await asyncio.sleep(0.25)
        db.expire_all()
        current = await db.get(CustomTableRun, run_id)
        if current is None or current.status not in ACTIVE_STATUSES:
            break
    db.expire_all()
    current = await db.get(CustomTableRun, run_id)
    return runs.summary(current) if current is not None else None


# ── the sweep: dead runs and due retries ─────────────────────────────────

async def _reap_if_stale(db, run: CustomTableRun) -> bool:
    """Fail an active run whose runner stopped reporting. True when reaped."""
    last = run.updated_at or run.started_at
    if run.status not in ACTIVE_STATUSES or last is None:
        return False
    silent = (datetime.utcnow() - last).total_seconds()
    if silent < STALE_AFTER_SECONDS:
        return False
    run_id, was_queued, phase = str(run.id), run.status == STATUS_PENDING, run.phase
    stop_asked = run.cancel_requested_at is not None
    # The claim: only one worker's UPDATE matches a row that is still active
    # and still silent. In a session of its own: the caller's session keeps
    # its rows (a commit or expiry there would strand whoever loaded them).
    from app.dependencies import async_session_maker

    async with async_session_maker() as own:
        claimed = await own.execute(
            update(CustomTableRun)
            .where(CustomTableRun.id == run_id, CustomTableRun.status.in_(ACTIVE_STATUSES),
                   CustomTableRun.updated_at == run.updated_at)
            .values(updated_at=datetime.utcnow())
            .execution_options(synchronize_session=False)
        )
        await own.commit()
    if claimed.rowcount != 1:
        return False
    closed = True
    if stop_asked:
        await _finish_stopped(run_id)
    else:
        minutes = max(1, round(silent / 60))
        if was_queued:
            message = (f"This refresh never started: it was queued, and the server process that queued it "
                       f"stopped reporting for {minutes} minute(s). It most likely restarted before the "
                       f"refresh's turn came. The previous data is still being served.")
        else:
            during = f" while {PHASE_LABELS.get(phase, phase)}" if phase else ""
            message = (f"This refresh stopped reporting for {minutes} minute(s){during}: the server running "
                       f"it most likely restarted or ran out of memory. The previous data is still being served.")
        closed = await _fail_interrupted(run_id, message)
    # Only this row changed under the caller's session.
    with suppress(Exception):
        await db.refresh(run)
    if not closed:
        # Its runner was alive after all and ended it first.
        return run.status not in ACTIVE_STATUSES
    # A slow-but-alive runner in this process must not publish under it.
    stop_local(run_id, STOPPED_BY_SWEEP)
    logger.warning("custom_table.job.reaped", extra={"run_id": run_id, "silent_s": round(silent)})
    return True


PHASE_LABELS = {
    "queued": "waiting for its turn",
    "waiting": "waiting for another refresh of this connection",
    "connecting": "connecting to the source",
    "estimating": "estimating the query",
    "querying": "waiting for the source to answer",
    "loading": "loading rows",
    "publishing": "publishing the new data",
}


async def sweep() -> dict:
    """Fail runs whose runner is gone and start the retries that are due.

    Every worker runs this; each step is an atomic claim on the row, so a run
    is reaped once and a retry starts once.
    """
    from app.dependencies import async_session_maker

    reaped = started = 0
    try:
        async with async_session_maker() as db:
            cutoff = datetime.utcnow() - timedelta(seconds=STALE_AFTER_SECONDS)
            stale = (await db.execute(
                select(CustomTableRun).where(CustomTableRun.status.in_(ACTIVE_STATUSES),
                                             CustomTableRun.updated_at < cutoff)
            )).scalars().all()
            for run in stale:
                with suppress(Exception):
                    reaped += 1 if await _reap_if_stale(db, run) else 0
            due = (await db.execute(
                select(CustomTableRun.id).where(CustomTableRun.next_retry_at.is_not(None),
                                                CustomTableRun.next_retry_at <= datetime.utcnow())
            )).scalars().all()
            follow = (await db.execute(
                select(CustomTableRun.id).where(CustomTableRun.rerun_trigger.is_not(None),
                                                CustomTableRun.rerun_trigger.not_like(f"{FOLLOWED}%"),
                                                CustomTableRun.status.not_in(ACTIVE_STATUSES))
            )).scalars().all()
        for run_id in due:
            started += 1 if await start_due_retry(str(run_id)) else 0
        for run_id in follow:
            started += 1 if await start_follow_up(str(run_id)) else 0
    except Exception:
        logger.warning("custom_table.job.sweep_failed", exc_info=True)
    if reaped or started:
        logger.info("custom_table.job.sweep", extra={"reaped": reaped, "retries_started": started})
    return {"reaped": reaped, "retries_started": started}


async def start_due_retry(run_id: str) -> bool:
    """Start the retry of the failed run `run_id`, if nobody else has."""
    from app.dependencies import async_session_maker

    try:
        async with async_session_maker() as db:
            claimed = await db.execute(
                update(CustomTableRun)
                .where(CustomTableRun.id == run_id, CustomTableRun.next_retry_at.is_not(None))
                .values(next_retry_at=None)
                .execution_options(synchronize_session=False)
            )
            if claimed.rowcount != 1:
                await db.rollback()
                return False
            # The claim is committed together with the new run's row (by
            # `submit`): committed alone, the table would show nothing in
            # flight and no retry waiting until the new row arrived.
            failed = await db.get(CustomTableRun, run_id)
            connection = await db.get(Connection, failed.connection_id) if failed.connection_id else None
            cq = (await db.execute(
                select(ConnectionTable).where(ConnectionTable.id == failed.connection_table_id,
                                              ConnectionTable.deleted_at.is_(None))
            )).scalar_one_or_none()
            if connection is None or cq is None:
                await db.commit()
                return False
            queued = await submit(db, connection, cq, trigger=TRIGGER_RETRY, full=bool(failed.force_full),
                                  user_id=failed.triggered_by_user_id, attempt=int(failed.attempt or 1) + 1,
                                  retry_of_run_id=run_id)
            if queued.get("already_running"):
                # Another run of the table is in flight: nothing was queued,
                # and the claim still stands (it may have been rolled back
                # with a lost race for the table, so it is made again).
                await db.execute(
                    update(CustomTableRun).where(CustomTableRun.id == run_id)
                    .values(next_retry_at=None).execution_options(synchronize_session=False))
            await db.commit()
            return True
    except Exception:
        logger.warning("custom_table.job.retry_start_failed", extra={"run_id": run_id}, exc_info=True)
        return False


async def start_follow_up(run_id: str) -> bool:
    """Start the run recorded to follow the ended run `run_id` (the table's
    definition changed while it ran), if nobody else has."""
    from app.dependencies import async_session_maker

    try:
        async with async_session_maker() as db:
            ended = await db.get(CustomTableRun, run_id)
            if (ended is None or not ended.rerun_trigger or ended.rerun_trigger.startswith(FOLLOWED)
                    or ended.status in ACTIVE_STATUSES):
                return False
            trigger, user_id = ended.rerun_trigger, ended.rerun_by_user_id
            table_id, connection_id = ended.connection_table_id, ended.connection_id
            claim = (update(CustomTableRun)
                     .where(CustomTableRun.id == run_id, CustomTableRun.rerun_trigger == trigger)
                     .values(rerun_trigger=FOLLOWED + trigger).execution_options(synchronize_session=False))
            if (await db.execute(claim)).rowcount != 1:
                await db.rollback()
                return False
            connection = await db.get(Connection, connection_id) if connection_id else None
            cq = (await db.execute(
                select(ConnectionTable).where(ConnectionTable.id == table_id,
                                              ConnectionTable.deleted_at.is_(None))
            )).scalar_one_or_none()
            if connection is None or cq is None:
                await db.commit()
                return False
            queued = await submit(db, connection, cq, trigger=trigger, user_id=user_id)
            if queued.get("already_running"):
                # A run that started after the change reads the new
                # definition (and is itself checked at publication).
                await db.execute(claim)
            await db.commit()
            return not queued.get("already_running")
    except Exception:
        logger.warning("custom_table.job.follow_up_failed", extra={"run_id": run_id}, exc_info=True)
        return False


async def shutdown(timeout: float = 20.0) -> None:
    """Stop this process's jobs because the server is going down. Each one
    records that (a failure that is retried), which a killed process cannot."""
    global _closing
    _closing = True
    for timer in list(_timers):
        timer.cancel()
    with _lock:
        tasks = [t for t in _tasks.values() if not t.done()]
    for task in tasks:
        task.cancel()
    try:
        if tasks:
            await asyncio.wait(tasks, timeout=timeout)
    finally:
        _closing = False


def arm_retry(run_id: str, at: Optional[datetime]) -> None:
    """Start this run's retry from here when it is due, without waiting for
    the sweep's next pass (which stays the backstop: this timer dies with
    the process)."""
    if at is None:
        return

    async def arm() -> None:
        try:
            await asyncio.sleep(max(0.0, (at - datetime.utcnow()).total_seconds()))
            await start_due_retry(run_id)
        except Exception:
            logger.debug("custom_table.job.retry_arm_failed", exc_info=True)

    with suppress(RuntimeError):
        task = asyncio.get_running_loop().create_task(arm(), name=f"custom-table-retry-{run_id}")
        _timers.add(task)
        task.add_done_callback(_timers.discard)
