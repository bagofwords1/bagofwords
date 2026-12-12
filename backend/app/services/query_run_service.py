"""Stop a run started from the query editor or a preview.

The query editor (Run, Save), a widget's parameter re-run, a table preview and
a custom table's preview each run as one HTTP request that can wait minutes on
the source. The browser names the run with an id of its own, sent as the
``X-Query-Run-Id`` header, and the person who started it can stop it with
``POST /api/query-runs/{id}/stop`` (route: ``app/routes/query_run.py``).

**What a stop does.** The request's work runs as a task of its own (:func:`run`).
A stop sets the run's stop event and cancels that task, and the request
answers ``409 query.run_stopped``:

* code runs (``StreamingCodeExecutor.execute_code_async``) already treat a
  cancelled task as a Stop: the sandbox child is killed and the query in
  flight is cancelled at the source (``query_cancellation``);
* preview runs read the stop event in ``run_tracked_call`` (their worker
  thread watches it), which cancels the statement at the source and closes
  the query's history row as ``cancelled``.

**Any worker can receive the stop.** A run on this worker is stopped at once
(the in-process registry). Otherwise the stop is written to the run's
``query_runs`` row and the owning worker, which polls its own runs every
:data:`POLL_SECONDS`, stops it within about a second. Only the user who
started a run can stop it: a stop names the run *and* its user.

Rows are written through the query tracker's own synchronous engine
(``query_executions.get_engine``), never the request's session, and they are
best effort: if one cannot be written (SQLite's writer lock held elsewhere),
the run still runs and a stop on this worker still reaches it.

**A run id is used once.** The row is kept, with ``ended_at``, after its run
ends, and an id already recorded is refused (``409 query.run_invalid_id``).
Without this, a client that re-sends the stopped request (ofetch retries a GET
that answered 409 once, by default) would start the same query again, under
an id whose Stop has already been spent, with nobody waiting for it.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
import threading
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TypeVar

from sqlalchemy import delete, insert, select, update
from sqlalchemy.exc import IntegrityError

from app.errors import AppError, ErrorCode

logger = logging.getLogger(__name__)

RUN_ID_HEADER = "X-Query-Run-Id"
# How often the worker that owns a run checks whether a stop for it was
# written by another worker.
POLL_SECONDS = 1.0
# A row older than this belongs to a worker that died mid-run.
ORPHAN_AFTER = timedelta(hours=6)
# An ended run's row is kept this long, so its id cannot start a second run.
ENDED_KEPT_FOR = timedelta(hours=1)

T = TypeVar("T")


@dataclass
class _Run:
    id: str
    user_id: str
    organization_id: str
    kind: str
    loop: asyncio.AbstractEventLoop
    stop_event: threading.Event = field(default_factory=threading.Event)
    task: asyncio.Task | None = None


_local: dict[str, _Run] = {}
_local_lock = threading.Lock()
_stop_var: contextvars.ContextVar[threading.Event | None] = contextvars.ContextVar(
    "bow_query_run_stop", default=None)


def _table():
    from app.models.query_run import QueryRun

    return QueryRun.__table__


def _engine():
    from app.data_sources.query_executions import get_engine

    return get_engine()


def parse_run_id(value: str | None) -> str | None:
    """The run id a request sent, normalized; None when it sent none.

    A value that is not a UUID is refused rather than ignored: a client that
    sends a malformed id would otherwise show a Stop button that stops nothing.
    """
    if value is None or not str(value).strip():
        return None
    try:
        return str(uuid.UUID(str(value).strip()))
    except ValueError:
        raise AppError.bad_request(ErrorCode.QUERY_RUN_INVALID_ID, "Invalid query run id")


def current_stop_event() -> threading.Event | None:
    """The stop event of the run this code runs for (None outside a run).

    Read on the request's task, or on a thread started from it with the
    context copied (``asyncio.to_thread`` copies it).
    """
    return _stop_var.get()


def stopped_error() -> AppError:
    return AppError.conflict(ErrorCode.QUERY_RUN_STOPPED, "The run was stopped")


# ---------------------------------------------------------------------------
# Rows (synchronous; called through asyncio.to_thread)
# ---------------------------------------------------------------------------


def _insert_row(entry: _Run) -> None:
    from app.data_sources.query_executions import worker_id

    now = datetime.utcnow()
    with _engine().begin() as conn:
        conn.execute(insert(_table()).values(
            id=entry.id, organization_id=entry.organization_id, user_id=entry.user_id,
            kind=entry.kind[:32], worker_id=worker_id(), created_at=now, updated_at=now,
        ))


def _end_row(run_id: str) -> None:
    now = datetime.utcnow()
    with _engine().begin() as conn:
        conn.execute(update(_table()).where(_table().c.id == run_id).values(ended_at=now, updated_at=now))


def _stop_requested(run_id: str) -> bool:
    qr = _table()
    with _engine().connect() as conn:
        return conn.execute(
            select(qr.c.stop_requested_at).where(qr.c.id == run_id)
        ).scalar_one_or_none() is not None


def request_stop_in_db(run_id: str, user_id: str, organization_id: str) -> bool:
    """Write a stop on the run's row, for the worker that owns it.

    Returns whether a live run of this user was found. Public for the stop
    route and for tests that stand in for a second worker.
    """
    qr = _table()
    now = datetime.utcnow()
    with _engine().begin() as conn:
        found = conn.execute(
            select(qr.c.id).where(qr.c.id == run_id, qr.c.user_id == str(user_id),
                                  qr.c.organization_id == str(organization_id), qr.c.ended_at.is_(None))
        ).first()
        if found is None:
            return False
        conn.execute(update(qr).where(qr.c.id == run_id, qr.c.stop_requested_at.is_(None))
                     .values(stop_requested_at=now, updated_at=now))
        return True


def purge_orphans(now: datetime | None = None) -> int:
    """Delete ended runs' rows once their id can no longer come back, and
    rows a dead worker left behind."""
    now = now or datetime.utcnow()
    qr = _table()
    with _engine().begin() as conn:
        result = conn.execute(delete(qr).where(
            ((qr.c.ended_at.is_not(None)) & (qr.c.ended_at < now - ENDED_KEPT_FOR))
            | (qr.c.created_at < now - ORPHAN_AFTER)
        ))
        return int(result.rowcount or 0)


async def run_orphan_purge() -> None:
    count = await asyncio.to_thread(purge_orphans)
    if count:
        logger.info("Purged %d query runs left by stopped workers", count)


# ---------------------------------------------------------------------------
# Running and stopping
# ---------------------------------------------------------------------------


def _stop_local(entry: _Run) -> None:
    """Stop a run owned by this process. Safe from any thread or event loop."""
    entry.stop_event.set()
    task = entry.task
    if task is None or task.done():
        return
    try:
        entry.loop.call_soon_threadsafe(task.cancel)
    except RuntimeError:
        # The run's loop has closed: the run is over.
        pass


async def _poll_for_stop(entry: _Run) -> None:
    """Stop the run when another worker wrote a stop on its row."""
    while not entry.stop_event.is_set():
        await asyncio.sleep(POLL_SECONDS)
        try:
            stopped = await asyncio.to_thread(_stop_requested, entry.id)
        except Exception:
            logger.debug("Could not read query run %s", entry.id, exc_info=True)
            continue
        if stopped:
            logger.info("Stop for query run %s received from another worker", entry.id)
            _stop_local(entry)
            return


async def run(
    run_id: str | None,
    work: Callable[[], Awaitable[T]],
    *,
    user_id: str,
    organization_id: str,
    kind: str,
) -> T:
    """Await ``work()`` as a run the user can stop.

    Without a run id the work simply runs (older clients, API callers).
    Raises ``409 query.run_stopped`` when the run was stopped.
    """
    if not run_id:
        return await work()
    entry = _Run(id=run_id, user_id=str(user_id), organization_id=str(organization_id), kind=kind,
                 loop=asyncio.get_running_loop())
    with _local_lock:
        if run_id in _local:
            raise AppError.conflict(ErrorCode.QUERY_RUN_INVALID_ID, "This run id is already in use")
        _local[run_id] = entry
    recorded = False
    poller: asyncio.Task | None = None
    try:
        try:
            await asyncio.to_thread(_insert_row, entry)
            recorded = True
        except IntegrityError:
            # The id was used before: a re-sent request, not a new run.
            raise AppError.conflict(ErrorCode.QUERY_RUN_INVALID_ID, "This run id was already used") from None
        except Exception:
            # The run still runs and a stop on this worker still reaches it;
            # only a stop received by another worker cannot.
            logger.warning("Could not record query run %s; it can only be stopped on this worker",
                           run_id, exc_info=True)

        async def guarded():
            _stop_var.set(entry.stop_event)
            return await work()

        # create_task copies the context: the stop event is visible to the
        # work and to the threads it starts, never to the caller.
        entry.task = asyncio.create_task(guarded())
        if entry.stop_event.is_set():
            # A stop that arrived while the row was being written.
            entry.task.cancel()
        if recorded:
            poller = asyncio.create_task(_poll_for_stop(entry))
        try:
            return await entry.task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            caller_cancelled = current is not None and current.cancelling() > 0
            if entry.stop_event.is_set() and entry.task.cancelled() and not caller_cancelled:
                raise stopped_error() from None
            raise
    finally:
        if poller is not None:
            poller.cancel()
        with _local_lock:
            _local.pop(run_id, None)
        if recorded:
            try:
                await asyncio.to_thread(_end_row, run_id)
            except Exception:
                logger.debug("Could not end query run %s (the orphan purge removes it)", run_id, exc_info=True)


async def stop(run_id: str, *, user_id: str, organization_id: str) -> str:
    """Stop one of the user's runs. Returns ``stopping`` or ``not_running``.

    A run that already finished, belongs to someone else or never existed is
    ``not_running``: nothing is stopped and nothing is said about it.
    """
    with _local_lock:
        entry = _local.get(run_id)
    if entry is not None and entry.user_id == str(user_id) and entry.organization_id == str(organization_id):
        _stop_local(entry)
        return "stopping"
    try:
        found = await asyncio.to_thread(request_stop_in_db, run_id, str(user_id), str(organization_id))
    except Exception:
        logger.warning("Could not record a stop for query run %s", run_id, exc_info=True)
        found = False
    return "stopping" if found else "not_running"


def live_run_ids() -> set[str]:
    """This process's live runs (tests, diagnostics)."""
    with _local_lock:
        return set(_local)

