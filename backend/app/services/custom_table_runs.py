"""A custom table's run history (cqruns01).

One row per refresh that started: what started it, the range of data it
covered, what it read from the source, what that did to the table, and a
short event log. The table row itself only remembers its last refresh.

Writes go through their own short session, never the refresh's: a refresh
that rolls back keeps its row, and a write that fails is logged and dropped —
recording never breaks a refresh. Call them only while the refresh's own
session holds no uncommitted write (SQLite allows one writer).

Rows go after RETENTION_DAYS (`purge_old_runs`, daily).

A run is also the job (cqjobs01): `enqueue` writes it `pending` before any
work starts, and custom_table_jobs runs, watches, stops and retries it.
"""
import logging
import os
import socket
from datetime import datetime, timedelta

from sqlalchemy import and_, delete, or_, select

from app.models.custom_table_run import (
    ACTIVE_STATUSES,
    MODE_FULL,
    STATUS_PENDING,
    STATUS_RUNNING,
    CustomTableRun,
)

logger = logging.getLogger(__name__)

RETENTION_DAYS = 30
# A row still running this long after its last sign of life: the server
# stopped mid-run. Longer than the longest a single refresh may take.
INTERRUPTED_AFTER = timedelta(minutes=45)
ERROR_LIMIT = 2000
QUERY_LIMIT = 20_000
MAX_EVENTS = 200
MAX_CHUNKS = 500
# What a trimmed log always keeps: how the run started, and what went wrong.
KEEP_HEAD = 12
KEEP_PROBLEMS = 120


def trim_events(events: list) -> list:
    """`events` cut to MAX_EVENTS lines without losing what explains the run.

    Dropping the oldest lines would lose the start (queued by which worker,
    what was decided) and, on a long load, the warnings: everything but the
    tail of progress. So the head and the warnings/errors stay, the newest
    lines fill the rest, and one marker line stands in for what was left out
    (and keeps count across trims). The rule indexing uses for its log.
    """
    if len(events) <= MAX_EVENTS:
        return events
    omitted_before = sum(int(e.get("omitted") or 0) for e in events if isinstance(e, dict))
    lines = [e for e in events if not (isinstance(e, dict) and e.get("omitted"))]
    budget = MAX_EVENTS - 1
    keep = set(range(min(KEEP_HEAD, len(lines))))
    problems = [i for i, e in enumerate(lines)
                if isinstance(e, dict) and e.get("level") in ("warn", "warning", "error")]
    keep.update(problems[-KEEP_PROBLEMS:])
    for i in range(len(lines) - 1, -1, -1):
        if len(keep) >= budget:
            break
        keep.add(i)
    kept = sorted(keep)[:budget]
    dropped = len(lines) - len(kept) + omitted_before
    out = [lines[i] for i in kept]
    if dropped > 0:
        gap = next((n for n, i in enumerate(kept) if i != n), len(out))
        anchor = out[gap - 1] if gap else (out[0] if out else {})
        out.insert(gap, {
            "at": anchor.get("at") if isinstance(anchor, dict) else None,
            "level": "info",
            "message": f"… {dropped:,} earlier progress line(s) left out",
            "omitted": dropped,
        })
    return out


def worker_note() -> str:
    """Which process this is, for the first line of a run's log."""
    note = f"worker {socket.gethostname()} pid {os.getpid()}"
    try:
        import resource

        note += f", {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024} MB peak memory"
    except Exception:
        pass
    return note


async def _write(work) -> object:
    """`work(db)` in a session of its own, committed.

    One at a time per event loop: a run's writes read the row, change its
    JSON (the log, the chunks) and write it back, and two of them interleaved
    (the progress reporter and a step's own note) would lose the first one's
    lines.
    """
    import asyncio

    from app.dependencies import async_session_maker

    loop = asyncio.get_running_loop()
    lock = _write_locks.get(id(loop))
    if lock is None:
        lock = _write_locks[id(loop)] = asyncio.Lock()
    async with lock:
        async with async_session_maker() as db:
            result = await work(db)
            await db.commit()
            return result


_write_locks: dict = {}


def _clip(text, limit: int):
    return (str(text)[:limit] or None) if text else None


def event(message: str, level: str = "info") -> dict:
    return {"at": datetime.utcnow().isoformat(timespec="seconds"), "level": level, "message": str(message)[:500]}


# What `start` returns for a queued run that had ended before it began.
CLOSED = "closed"


async def start(*, connection_table_id: str, organization_id: str, trigger: str, mode: str = MODE_FULL,
                triggered_by_user_id: str | None = None, inputs: dict | None = None,
                run_id: str | None = None) -> str | None:
    """The row of a refresh that is starting; its id, or None when it could
    not be written. A run that was queued first (`enqueue`) already has its
    row: that one is marked running and keeps what it recorded, unless it has
    ended meanwhile: then `CLOSED`, and the caller does no work."""
    async def work(db):
        queued = await db.get(CustomTableRun, run_id, with_for_update=True) if run_id else None
        if queued is not None:
            if queued.status not in ACTIVE_STATUSES:
                # Closed while it waited for its turn or for the table's file
                # (stopped, or failed by the sweep): that ending stands.
                return CLOSED
            queued.status, queued.mode = STATUS_RUNNING, mode
            if queued.phase in (None, "queued", "waiting"):
                queued.phase = "connecting"
            queued.worker_host, queued.worker_pid = socket.gethostname(), os.getpid()
            queued.last_activity_at = datetime.utcnow()
            return str(queued.id)
        run = CustomTableRun(
            connection_table_id=str(connection_table_id), organization_id=str(organization_id),
            trigger=trigger, mode=mode, status=STATUS_RUNNING,
            triggered_by_user_id=str(triggered_by_user_id) if triggered_by_user_id else None,
            inputs=inputs, started_at=datetime.utcnow(), events=[], chunks=None,
            connection_id=(inputs or {}).get("connection_id"),
            worker_host=socket.gethostname(), worker_pid=os.getpid(),
            last_activity_at=datetime.utcnow(),
        )
        if run_id:
            run.id = run_id
        db.add(run)
        await db.flush()
        return str(run.id)

    try:
        return await _write(work)
    except Exception:
        logger.warning("Custom table %s: run history row not started", connection_table_id, exc_info=True)
        return None


async def enqueue(db, *, connection_table_id: str, connection_id: str, organization_id: str,
                  trigger: str, force_full: bool = False, triggered_by_user_id: str | None = None,
                  attempt: int = 1, retry_of_run_id: str | None = None,
                  run_id: str | None = None) -> CustomTableRun:
    """A run that is waiting its turn, written in the caller's session (the
    caller commits). Its first log line says which process queued it, so a
    run that never starts still shows that it was queued, when and where."""
    now = datetime.utcnow()
    first = f"Queued ({worker_note()})"
    if attempt > 1:
        first = f"Queued: attempt {attempt}, retrying a refresh that failed ({worker_note()})"
    run = CustomTableRun(
        connection_table_id=str(connection_table_id), connection_id=str(connection_id),
        organization_id=str(organization_id), trigger=trigger, mode=MODE_FULL,
        status=STATUS_PENDING, phase="queued", force_full=bool(force_full),
        triggered_by_user_id=str(triggered_by_user_id) if triggered_by_user_id else None,
        inputs={"connection_id": str(connection_id)}, started_at=now, last_activity_at=now,
        events=[event(first)], chunks=None, attempt=attempt,
        retry_of_run_id=str(retry_of_run_id) if retry_of_run_id else None,
        worker_host=socket.gethostname(), worker_pid=os.getpid(),
    )
    if run_id:
        run.id = run_id
    db.add(run)
    await db.flush()
    return run


async def heartbeat(run_id: str) -> tuple:
    """Say the run is alive (bumps `updated_at`) and read what the row says:
    `(status, cancel_requested_at)`, or `(None, None)` when the row is gone."""
    from sqlalchemy import update

    async def work(db):
        await db.execute(
            update(CustomTableRun)
            .where(CustomTableRun.id == run_id, CustomTableRun.status.in_(ACTIVE_STATUSES))
            .values(updated_at=datetime.utcnow())
        )
        row = (await db.execute(
            select(CustomTableRun.status, CustomTableRun.cancel_requested_at)
            .where(CustomTableRun.id == run_id)
        )).first()
        return (row[0], row[1]) if row else (None, None)

    return await _write(work)


async def progress(run_id: str | None, *, events: list | None = None, chunks: list | None = None,
                   **fields) -> None:
    """Record what a run has done so far: new events, the chunk list, any
    plain column (mode, rendered_query, window_from, rows_read, …)."""
    if not run_id:
        return

    async def work(db):
        # Locked: the Stop route on another worker appends to the same log.
        run = await db.get(CustomTableRun, run_id, with_for_update=True)
        if run is None:
            return
        if events:
            run.events = trim_events(list(run.events or []) + list(events))
        if chunks is not None:
            run.chunks = list(chunks)[:MAX_CHUNKS]
        for name, value in fields.items():
            if name == "rendered_query":
                value = _clip(value, QUERY_LIMIT)
            setattr(run, name, value)
        # Proof of life, and of progress: this is only called when the run
        # has something new to say.
        run.updated_at = run.last_activity_at = datetime.utcnow()

    try:
        await _write(work)
    except Exception:
        logger.warning("Run history row %s not updated", run_id, exc_info=True)


async def finish(run_id: str | None, *, status: str, error: str | None = None,
                 events: list | None = None, chunks: list | None = None, **fields) -> bool:
    """How the run `run_id` ended. A run ends once: when the row is closed
    already (its owner finished it while the sweep was failing it as dead, or
    the other way round) the first ending stands, nothing is overwritten and
    False is returned, so the caller does not act on an ending that is not
    the run's (reset the table, arm a retry)."""
    if not run_id:
        return False

    async def work(db):
        # Locked: the Stop route on another worker appends to the same log,
        # and so that of two endings only one finds the run still open.
        run = await db.get(CustomTableRun, run_id, with_for_update=True)
        if run is None:
            return False
        if run.status not in ACTIVE_STATUSES:
            if status != run.status:
                run.events = trim_events(list(run.events or []) + [event(
                    f"Reported as {status} after the run was closed as {run.status}; "
                    f"the first ending stands.", "warning")])
            return False
        now = datetime.utcnow()
        run.status, run.error, run.finished_at = status, _clip(error, ERROR_LIMIT), now
        if run.started_at:
            run.elapsed_ms = int((now - run.started_at).total_seconds() * 1000)
        if events:
            run.events = trim_events(list(run.events or []) + list(events))
        if chunks is not None:
            run.chunks = list(chunks)[:MAX_CHUNKS]
        for name, value in fields.items():
            if name == "rendered_query":
                value = _clip(value, QUERY_LIMIT)
            setattr(run, name, value)
        return True

    try:
        return bool(await _write(work))
    except Exception:
        logger.warning("Run history row %s not finished", run_id, exc_info=True)
        return False


async def discard(run_id: str | None) -> None:
    """Remove a queued run that did nothing and decided nothing (its turn was
    handed to another server). Only a run that is still open is removed."""
    if not run_id:
        return
    from sqlalchemy import delete

    async def work(db):
        await db.execute(delete(CustomTableRun).where(
            CustomTableRun.id == run_id, CustomTableRun.status.in_(ACTIVE_STATUSES)))

    try:
        await _write(work)
    except Exception:
        logger.warning("Run history row %s not removed", run_id, exc_info=True)


async def active_runs(db, connection_table_ids) -> dict:
    """The run in flight (queued or running) of each table that has one:
    `{table_id: summary}`. A run that has stopped reporting is left out; the
    sweep fails it (custom_table_jobs)."""
    ids = [str(i) for i in connection_table_ids or []]
    if not ids:
        return {}
    rows = (await db.execute(
        select(CustomTableRun)
        .where(CustomTableRun.connection_table_id.in_(ids), CustomTableRun.status.in_(ACTIVE_STATUSES))
        .order_by(CustomTableRun.started_at.asc())
    )).scalars().all()
    now = datetime.utcnow()
    out: dict = {}
    for run in rows:
        if status_of(run, now) not in ACTIVE_STATUSES:
            continue
        inputs = run.inputs if isinstance(run.inputs, dict) else {}
        source_rows = inputs.get("source_rows")
        out[str(run.connection_table_id)] = {
            **summary(run, None, now),
            "rows": int(run.rows_read or 0),
            "source_rows": int(source_rows) if source_rows else None,
        }
    return out


async def pending_retries(db, connection_table_ids) -> dict:
    """When each table's failed refresh is tried again, for the tables that
    have a retry waiting: `{table_id: {"at", "attempt"}}`."""
    ids = [str(i) for i in connection_table_ids or []]
    if not ids:
        return {}
    rows = (await db.execute(
        select(CustomTableRun.connection_table_id, CustomTableRun.next_retry_at, CustomTableRun.attempt)
        .where(CustomTableRun.connection_table_id.in_(ids), CustomTableRun.next_retry_at.is_not(None))
    )).all()
    return {str(t): {"at": at, "attempt": int(attempt or 1) + 1} for t, at, attempt in rows}


# ── reading ──────────────────────────────────────────────────────────────

def _cursor(run) -> str:
    return f"{run.started_at.isoformat()}|{run.id}"


def _parse_cursor(before: str):
    at, sep, run_id = (before or "").partition("|")
    if not sep or not run_id:
        return None
    try:
        when = datetime.fromisoformat(at)
    except ValueError:
        return None
    return (when, run_id) if when.tzinfo is None else None


def status_of(run, now: datetime | None = None) -> str:
    """The stored status, except that a run which stopped reporting reads as
    interrupted rather than running forever."""
    now = now or datetime.utcnow()
    last = run.updated_at or run.started_at
    if run.status in ACTIVE_STATUSES and last and now - last > INTERRUPTED_AFTER:
        return "interrupted"
    return run.status


def summary(run, people: dict | None = None, now: datetime | None = None) -> dict:
    return {
        "id": str(run.id),
        "trigger": run.trigger,
        "mode": run.mode,
        "status": status_of(run, now),
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "elapsed_ms": run.elapsed_ms,
        "window_from": run.window_from,
        "window_to": run.window_to,
        "rows_read": run.rows_read,
        "rows_inserted": run.rows_inserted,
        "rows_updated": run.rows_updated,
        "rows_deleted": run.rows_deleted,
        "row_count": run.row_count,
        "artifact_bytes": run.artifact_bytes,
        "error": run.error,
        "triggered_by": (people or {}).get(str(run.triggered_by_user_id)) if run.triggered_by_user_id else None,
        "chunks_total": len(run.chunks) if run.chunks else None,
        "chunks_done": sum(1 for c in run.chunks if c.get("status") == "done") if run.chunks else None,
        "phase": run.phase,
        "attempt": run.attempt or 1,
        "retry_of_run_id": run.retry_of_run_id,
        "next_retry_at": run.next_retry_at,
        "stop_requested": run.cancel_requested_at is not None,
        "last_activity_at": run.last_activity_at,
        "worker": f"{run.worker_host} pid {run.worker_pid}" if run.worker_host else None,
    }


async def _people(db, runs) -> dict:
    from app.models.user import User

    ids = {str(r.triggered_by_user_id) for r in runs if r.triggered_by_user_id}
    if not ids:
        return {}
    users = (await db.execute(select(User).where(User.id.in_(ids)))).scalars()
    return {str(u.id): {"id": str(u.id), "name": u.name or u.email} for u in users}


async def list_runs(db, connection_table_id: str, *, limit: int = 20, before: str | None = None) -> dict:
    """The table's runs, newest first, `limit` at a time; `before`: the
    previous page's `next_before`. A cursor that does not parse returns
    nothing (never the first page again)."""
    stmt = select(CustomTableRun).where(CustomTableRun.connection_table_id == str(connection_table_id))
    if before:
        cursor = _parse_cursor(before)
        if cursor is None:
            return {"runs": [], "has_more": False, "next_before": None}
        at, run_id = cursor
        stmt = stmt.where(or_(
            CustomTableRun.started_at < at,
            and_(CustomTableRun.started_at == at, CustomTableRun.id < run_id),
        ))
    rows = list((await db.execute(
        stmt.order_by(CustomTableRun.started_at.desc(), CustomTableRun.id.desc()).limit(limit + 1)
    )).scalars())
    has_more = len(rows) > limit
    rows = rows[:limit]
    people = await _people(db, rows)
    now = datetime.utcnow()
    return {
        "runs": [summary(r, people, now) for r in rows],
        "has_more": has_more,
        "next_before": _cursor(rows[-1]) if has_more and rows else None,
    }


async def get_run(db, connection_table_id: str, run_id: str) -> dict | None:
    """One run in full: the summary plus the query, the chunks and the log."""
    run = (await db.execute(
        select(CustomTableRun).where(
            CustomTableRun.id == str(run_id),
            CustomTableRun.connection_table_id == str(connection_table_id),
        )
    )).scalar_one_or_none()
    if run is None:
        return None
    out = summary(run, await _people(db, [run]))
    out.update({
        "rendered_query": run.rendered_query,
        "chunks": run.chunks or [],
        "events": run.events or [],
        "inputs": run.inputs,
        "schema_fingerprint": run.schema_fingerprint,
    })
    return out


# ── retention ────────────────────────────────────────────────────────────

async def purge_old_runs(days: int = RETENTION_DAYS) -> int:
    """Delete runs that started more than `days` ago (the daily job). The
    rows are a log, not a record: deleted, not soft-deleted."""
    import asyncio

    from app.core.scheduler import claim_scheduled_run

    if not await asyncio.to_thread(claim_scheduled_run, "purge_custom_table_runs_daily"):
        return 0
    cutoff = datetime.utcnow() - timedelta(days=days)

    async def work(db):
        result = await db.execute(delete(CustomTableRun).where(CustomTableRun.started_at < cutoff))
        return result.rowcount or 0

    removed = await _write(work)
    logger.info("Custom table run history: %d runs older than %d days deleted", removed, days)
    return removed


async def live_progress(db, connection_table_ids) -> dict:
    """How far each table's refresh has got, for the tables that have one
    running: `{table_id: {"rows", "source_rows", "started_at", "trigger"}}`.

    `source_rows` is the source's own count where the load asked for one and
    None until then (and for sources that cannot count), so a reader shows a
    fraction when it can and a plain row count when it cannot. A run that has
    stopped reporting (see `status_of`) is not live and is left out.
    """
    ids = [str(i) for i in connection_table_ids or []]
    if not ids:
        return {}
    rows = (await db.execute(
        select(CustomTableRun)
        .where(CustomTableRun.connection_table_id.in_(ids), CustomTableRun.status == STATUS_RUNNING)
        .order_by(CustomTableRun.started_at.asc())
    )).scalars().all()
    now = datetime.utcnow()
    out: dict = {}
    for run in rows:
        if status_of(run, now) != STATUS_RUNNING:
            continue
        inputs = run.inputs if isinstance(run.inputs, dict) else {}
        source_rows = inputs.get("source_rows")
        out[str(run.connection_table_id)] = {
            "rows": int(run.rows_read or 0),
            "source_rows": int(source_rows) if source_rows else None,
            "started_at": run.started_at.isoformat() if run.started_at else None,
            "trigger": run.trigger,
        }
    return out
