"""Pooled app-database connections are closed once they have sat idle.

A QueuePool never shrinks on its own, so after one burst every uvicorn worker
kept `pool_size` PostgreSQL backends open for good; with four workers the idle
backends alone filled a stock server's 100 connection slots. The reaper closes
the ones nobody has used for `BOW_DB_POOL_IDLE_TTL_S`.

What must hold, whatever the pool geometry:
  * a connection idle past the TTL is closed, a recently used one is kept;
  * a connection that is checked out is never closed;
  * the pool keeps its full capacity and its ceiling afterwards;
  * pools that hold nothing (NullPool) are left alone;
  * a bad TTL value never breaks startup, and 0 turns the reaper off.

The pools here are real SQLAlchemy pools over SQLite files, so the test follows
the installed SQLAlchemy's pool behaviour rather than a model of it.
"""
import asyncio
import time

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import AsyncAdaptedQueuePool, NullPool, QueuePool

from app.core import db_idle_reaper as reaper

FAR_FUTURE = 10**9  # "now" long after every connection went idle


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch):
    monkeypatch.setattr(reaper, "_engines", [])
    monkeypatch.delenv("BOW_DB_POOL_IDLE_TTL_S", raising=False)


def _engine(tmp_path, *, pool_size, max_overflow, lifo=True):
    engine = create_engine(
        f"sqlite:///{tmp_path}/pool.db",
        poolclass=QueuePool,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_use_lifo=lifo,
        pool_timeout=0.05,
        connect_args={"check_same_thread": False},
    )
    closes = []
    event.listen(engine, "close", lambda dbapi_conn, record: closes.append(dbapi_conn))
    reaper.register(engine)
    return engine, closes


def _warm(engine, n):
    """Open n connections at once and return them all to the pool."""
    conns = [engine.connect() for _ in range(n)]
    for c in conns:
        c.execute(text("select 1"))
    for c in conns:
        c.close()


@pytest.mark.parametrize("pool_size,lifo", [(1, True), (4, True), (4, False), (9, True)])
def test_idle_connections_are_closed_and_the_pool_still_works(tmp_path, pool_size, lifo):
    engine, closes = _engine(tmp_path, pool_size=pool_size, max_overflow=2, lifo=lifo)
    _warm(engine, pool_size)
    assert engine.pool.checkedin() == pool_size

    closed = reaper.reap_idle_connections(engine.pool, ttl_s=60, _now=FAR_FUTURE)

    assert closed == pool_size
    assert len(closes) == pool_size
    assert engine.pool.checkedin() == 0
    with engine.connect() as c:
        assert c.execute(text("select 1")).scalar() == 1


def test_recently_used_connections_are_kept(tmp_path):
    engine, closes = _engine(tmp_path, pool_size=5, max_overflow=0)
    _warm(engine, 5)

    assert reaper.reap_idle_connections(engine.pool, ttl_s=3600) == 0
    assert closes == []
    assert engine.pool.checkedin() == 5


def test_only_the_connections_idle_past_the_ttl_go(tmp_path):
    """Steady light traffic keeps one connection warm; the cold tail is closed."""
    engine, closes = _engine(tmp_path, pool_size=5, max_overflow=0)
    _warm(engine, 5)
    burst_over = time.monotonic()
    # One more round trip, later than the burst: exactly one connection is hot.
    with engine.connect() as c:
        hot = c.connection.dbapi_connection
        c.execute(text("select 1"))
    # At `now` the burst's connections have been idle for the whole TTL; the
    # hot one, returned after `burst_over`, has not.
    ttl = 100
    now = burst_over + ttl

    closed = reaper.reap_idle_connections(engine.pool, ttl_s=ttl, _now=now)

    assert closed == 4
    assert hot not in closes
    assert engine.pool.checkedin() == 1
    with engine.connect() as c:
        assert c.connection.dbapi_connection is hot


def test_a_checked_out_connection_is_never_closed(tmp_path):
    engine, closes = _engine(tmp_path, pool_size=3, max_overflow=0)
    _warm(engine, 3)
    busy = engine.connect()
    busy.execute(text("select 1"))
    in_use = busy.connection.dbapi_connection

    closed = reaper.reap_idle_connections(engine.pool, ttl_s=0, _now=FAR_FUTURE)

    assert closed == 2
    assert in_use not in closes
    assert busy.execute(text("select 1")).scalar() == 1
    busy.close()


@pytest.mark.parametrize("pool_size,max_overflow", [(1, 0), (2, 3), (5, 5)])
def test_capacity_and_ceiling_survive_reaping(tmp_path, pool_size, max_overflow):
    """Reaping must neither lose slots nor let the pool grow past its ceiling."""
    engine, _ = _engine(tmp_path, pool_size=pool_size, max_overflow=max_overflow)
    ceiling = pool_size + max_overflow
    for _ in range(3):
        _warm(engine, ceiling)
        reaper.reap_idle_connections(engine.pool, ttl_s=0, _now=FAR_FUTURE)

    held = [engine.connect() for _ in range(ceiling)]
    with pytest.raises(PoolTimeout):
        engine.connect()
    for c in held:
        c.close()
    assert engine.pool.checkedin() == pool_size


def test_pools_that_hold_nothing_are_ignored(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/null.db", poolclass=NullPool)
    reaper.register(engine)
    assert reaper._engines == []
    assert reaper.reap_idle_connections(engine.pool, ttl_s=0) == 0


def test_registering_twice_reaps_once(tmp_path):
    engine, closes = _engine(tmp_path, pool_size=2, max_overflow=0)
    reaper.register(engine)
    _warm(engine, 2)

    assert asyncio.run(reaper.reap_once(0)) == 2
    assert len(closes) == 2


def test_async_engine_connections_are_reaped(tmp_path):
    async def scenario():
        engine = create_async_engine(
            f"sqlite+aiosqlite:///{tmp_path}/async.db",
            poolclass=AsyncAdaptedQueuePool,
            pool_size=3,
            max_overflow=1,
            pool_use_lifo=True,
        )
        reaper.register(engine)
        conns = [await engine.connect() for _ in range(3)]
        for c in conns:
            await c.execute(text("select 1"))
        for c in conns:
            await c.close()
        before = engine.sync_engine.pool.checkedin()

        closed = await reaper.reap_once(0)

        after = engine.sync_engine.pool.checkedin()
        async with engine.connect() as c:
            value = (await c.execute(text("select 1"))).scalar()
        await engine.dispose()
        return before, closed, after, value

    assert asyncio.run(scenario()) == (3, 3, 0, 1)


def test_ttl_default_and_override(monkeypatch):
    assert reaper.idle_ttl_s() == reaper.DEFAULT_IDLE_TTL_S > 0
    monkeypatch.setenv("BOW_DB_POOL_IDLE_TTL_S", "45")
    assert reaper.idle_ttl_s() == 45


@pytest.mark.parametrize("raw", ["", "  ", "soon", "1.5", "-3"])
def test_unusable_ttl_falls_back_to_the_default(monkeypatch, raw):
    monkeypatch.setenv("BOW_DB_POOL_IDLE_TTL_S", raw)
    assert reaper.idle_ttl_s() == reaper.DEFAULT_IDLE_TTL_S


def test_zero_ttl_turns_the_reaper_off(monkeypatch, tmp_path):
    monkeypatch.setenv("BOW_DB_POOL_IDLE_TTL_S", "0")
    _engine(tmp_path, pool_size=1, max_overflow=0)

    async def scenario():
        reaper.start()
        return reaper._task

    assert asyncio.run(scenario()) is None
