"""Close the app database's pooled connections once they have sat idle.

A SQLAlchemy ``QueuePool`` never shrinks: ``pool_recycle`` is applied lazily at
checkout and *replaces* a stale connection instead of closing it, and there is
no built-in idle reaper. So after one burst a worker keeps ``pool_size``
PostgreSQL backends open for its whole life, and with several uvicorn workers
those idle backends alone can fill a stock server's ``max_connections = 100``
("too many clients already") while the app is doing nothing.

``idle_session_timeout`` solves this server-side, but it is PostgreSQL 14+ and
an unknown GUC sent as a startup parameter fails every connect, so it has to
stay opt-in (``BOW_DB_IDLE_SESSION_TIMEOUT_MS``). This reaper is the
client-side equivalent that works on any server version, so it is on by
default: every interval it closes the pooled connections that were last
returned to the pool more than ``BOW_DB_POOL_IDLE_TTL_S`` seconds ago.

Only connections sitting *in* the pool are touched — one that is checked out is
never in the queue, so a running query or an open transaction cannot be closed
from here. A reaped slot is given back to the pool's overflow counter, which is
exactly what the pool itself does when it closes an overflow connection on
return; the next checkout that needs the slot simply opens a new connection.

``data_sources/engine_pool.py`` has the matching reaper for data-source
engines. That one disposes a whole engine once nobody has used it; the app pool
is never wholly idle on a live worker, so this one works per connection.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import List, Optional, Tuple

from sqlalchemy import event
from sqlalchemy.pool import QueuePool
from sqlalchemy.util import queue as sa_queue

logger = logging.getLogger(__name__)

DEFAULT_IDLE_TTL_S = 300
_MAX_INTERVAL_S = 60.0

# connection_record.info key: time.monotonic() of the last return to the pool.
_IDLE_SINCE = "bow_idle_since"

# (kind, engine) pairs this process reaps; kind is "async" or "sync".
_engines: List[Tuple[str, object]] = []
_task: Optional[asyncio.Task] = None


def idle_ttl_s() -> int:
    """Seconds a pooled connection may sit idle before it is closed. 0 = off."""
    raw = os.environ.get("BOW_DB_POOL_IDLE_TTL_S")
    if raw is None or not raw.strip():
        return DEFAULT_IDLE_TTL_S
    try:
        value = int(raw)
    except (TypeError, ValueError):
        logger.warning(
            "BOW_DB_POOL_IDLE_TTL_S=%r is not an integer; using %d", raw, DEFAULT_IDLE_TTL_S
        )
        return DEFAULT_IDLE_TTL_S
    if value < 0:
        logger.warning(
            "BOW_DB_POOL_IDLE_TTL_S=%d is negative; using %d", value, DEFAULT_IDLE_TTL_S
        )
        return DEFAULT_IDLE_TTL_S
    return value


def _interval_s(ttl: float) -> float:
    return max(1.0, min(_MAX_INTERVAL_S, ttl / 2.0))


def _stamp_checkin(dbapi_connection, connection_record) -> None:
    connection_record.info[_IDLE_SINCE] = time.monotonic()


def register(engine) -> None:
    """Track when each of the engine's connections goes idle, and reap them.

    Accepts a sync ``Engine`` or an ``AsyncEngine``. Engines whose pool is not a
    ``QueuePool`` (NullPool, SQLite's pools) hold nothing to reap and are
    ignored.
    """
    sync_engine = getattr(engine, "sync_engine", None)
    kind = "async" if sync_engine is not None else "sync"
    target = sync_engine if sync_engine is not None else engine
    if not isinstance(target.pool, QueuePool):
        return
    if any(existing is engine for _, existing in _engines):
        return
    event.listen(target, "checkin", _stamp_checkin)
    _engines.append((kind, engine))


def reap_idle_connections(pool, ttl_s: float, *, _now: Optional[float] = None) -> int:
    """Close the pool's connections that have been idle for at least ``ttl_s``.

    Returns how many were closed. Must run on the thread (and, for an async
    engine, inside the greenlet) that may close the pool's connections.
    """
    if not isinstance(pool, QueuePool):
        return 0
    now = time.monotonic() if _now is None else _now
    idle_queue = pool._pool

    # Take every idle record out, decide, and put the keepers straight back.
    # Nothing here yields to the event loop, so on an async engine no checkout
    # can run in between; on a sync engine a checkout racing this window just
    # opens an overflow connection, which the pool closes on return as usual.
    taken = []
    while True:
        try:
            taken.append(idle_queue.get(False))
        except sa_queue.Empty:
            break

    keep, stale = [], []
    for record in taken:
        if record.dbapi_connection is None:
            keep.append(record)  # already closed; reconnects lazily at checkout
            continue
        since = record.info.get(_IDLE_SINCE)
        if since is None:
            # Went idle before tracking started: start its clock now.
            record.info[_IDLE_SINCE] = now
            keep.append(record)
        elif now - since >= ttl_s:
            stale.append(record)
        else:
            keep.append(record)

    # `taken` is in checkout order. Restore that order: a LIFO queue hands out
    # the last one put, a FIFO queue the first.
    for record in (reversed(keep) if getattr(idle_queue, "use_lifo", False) else keep):
        try:
            idle_queue.put(record, False)
        except sa_queue.Full:  # pragma: no cover - only if returns raced us
            stale.append(record)

    # Free the slots before closing, so a checkout waiting on a full pool is
    # not held up by the (awaited) closes below.
    for _ in stale:
        pool._dec_overflow()

    closed = 0
    for record in stale:
        try:
            record.close()
            closed += 1
        except Exception:
            logger.warning("db_idle_reaper.close_failed", exc_info=True)
    return closed


async def reap_once(ttl_s: Optional[float] = None) -> int:
    """Run one reaping pass over every registered engine."""
    ttl = idle_ttl_s() if ttl_s is None else ttl_s
    total = 0
    for kind, engine in list(_engines):
        try:
            if kind == "async":
                from sqlalchemy.util import greenlet_spawn

                # asyncpg closes are awaited through SQLAlchemy's greenlet
                # bridge, so the pass has to run inside one.
                total += await greenlet_spawn(
                    reap_idle_connections, engine.sync_engine.pool, ttl
                )
            else:
                # psycopg2 closes block on the socket; keep them off the loop.
                total += await asyncio.to_thread(reap_idle_connections, engine.pool, ttl)
        except Exception:
            logger.exception("db_idle_reaper.pass_failed")
    if total:
        logger.info("db_idle_reaper.closed_idle connections=%d ttl_s=%s", total, ttl)
    return total


async def _loop(ttl: float) -> None:
    interval = _interval_s(ttl)
    while True:
        await asyncio.sleep(interval)
        await reap_once(ttl)


def start() -> None:
    """Start this worker's reaper task (no-op when disabled or nothing to reap)."""
    global _task
    ttl = idle_ttl_s()
    if ttl <= 0 or not _engines or (_task is not None and not _task.done()):
        return
    _task = asyncio.get_running_loop().create_task(_loop(ttl), name="bow-db-idle-reaper")
    logger.info(
        "db_idle_reaper.started ttl_s=%s interval_s=%s engines=%d",
        ttl, _interval_s(ttl), len(_engines),
    )


async def stop() -> None:
    global _task
    task, _task = _task, None
    if task is None:
        return
    task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):
        pass
