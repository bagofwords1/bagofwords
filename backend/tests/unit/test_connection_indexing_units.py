"""Which run may continue an interrupted one — and whose work it may take.

An interrupted run's finished units are only ever continued by a later run of
the SAME crawl: same connection, same scope (the org-shared run, or one user's
own run), same connection settings, within the resume window. A run whose
worker died (restart, OOM) is resumable once it is reaped.
"""
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import main  # noqa: F401 — registers all mappers
from app.models.base import BaseSchema
from app.models.connection import Connection
from app.models.connection_indexing import (
    ConnectionIndexing,
    ConnectionIndexingStatus,  # noqa: F401 - registers SQLAlchemy models
    ConnectionIndexingUnit,
)
from app.models.organization import Organization
from app.services import connection_indexing_service as cis
from app.services import indexing_units
from app.services.connection_indexing_service import ConnectionIndexingService


@pytest_asyncio.fixture
async def env(tmp_path, monkeypatch):
    url = f"sqlite+aiosqlite:///{tmp_path / 'indexing.db'}"
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(BaseSchema.metadata.create_all)
    monkeypatch.setattr(cis, "_indexing_gate", None)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as db:
        org = Organization(name="o")
        db.add(org)
        await db.flush()
        connection = Connection(
            name="warehouse", type="sqlite", config={"database": "/data/a.db"}, is_active=True,
            auth_policy="user_required", organization_id=str(org.id),
        )
        db.add(connection)
        await db.commit()
    yield maker, connection
    await engine.dispose()


async def _interrupted_run(db, connection, *, user_id=None, status="failed", units=3,
                           ended_ago=timedelta(minutes=5), fingerprint=None):
    ended = datetime.utcnow() - ended_ago
    row = ConnectionIndexing(
        connection_id=str(connection.id), user_id=user_id, status=status,
        finished_at=ended if status != "running" else None, updated_at=ended,
        fingerprint=fingerprint or indexing_units.crawl_fingerprint(connection, user_id),
    )
    db.add(row)
    await db.flush()
    for i in range(units):
        db.add(ConnectionIndexingUnit(
            indexing_id=str(row.id), connection_id=str(connection.id), user_id=user_id,
            unit_key=f"table:t{i}", payload={"name": f"t{i}", "columns": [], "pks": [], "fks": []},
        ))
    await db.commit()
    return row


async def _units(db, indexing_id) -> int:
    return (await db.execute(select(func.count(ConnectionIndexingUnit.id)).where(
        ConnectionIndexingUnit.indexing_id == str(indexing_id)))).scalar()


@pytest.mark.asyncio
async def test_run_whose_worker_died_is_continued_after_it_is_reaped(env):
    maker, connection = env
    svc = ConnectionIndexingService()
    async with maker() as db:
        dead = await _interrupted_run(
            db, connection, status="running", units=4,
            ended_ago=timedelta(seconds=cis._STALE_AFTER_SECONDS + 60),
        )
        reaped = await svc.get_latest(db, str(connection.id))
        assert reaped.status == "failed"
        assert (reaped.stats_json or {}).get("units_saved") == 4

        nxt = await svc.start(db=db, connection=connection, kick_off=False)
        assert nxt.resumed_from_id == str(dead.id)
        assert nxt.attempt == 2
        assert await _units(db, nxt.id) == 4
        assert await _units(db, dead.id) == 0


@pytest.mark.asyncio
async def test_units_never_cross_scopes(env):
    maker, connection = env
    svc = ConnectionIndexingService()
    async with maker() as db:
        alice = await _interrupted_run(db, connection, user_id="user-a", status="cancelled")

        for other_scope in ("user-b", None):
            run = await svc.start(db=db, connection=connection, user_id=other_scope, kick_off=False)
            assert run.resumed_from_id is None
            assert await _units(db, run.id) == 0
            run.status = "completed"
            await db.commit()
        assert await _units(db, alice.id) == 3

        own = await svc.start(db=db, connection=connection, user_id="user-a", kick_off=False)
        assert own.resumed_from_id == str(alice.id)
        assert await _units(db, own.id) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["settings_changed", "too_old", "forced", "completed_since"])
async def test_no_resume_when_the_crawl_is_not_the_same_or_too_old(env, why):
    maker, connection = env
    svc = ConnectionIndexingService()
    async with maker() as db:
        old = await _interrupted_run(
            db, connection,
            ended_ago=timedelta(seconds=indexing_units.RESUME_TTL_SECONDS + 60) if why == "too_old"
            else timedelta(minutes=5),
        )
        if why == "settings_changed":
            connection.config = {"database": "/data/b.db"}
            await db.commit()
        if why == "completed_since":
            db.add(ConnectionIndexing(connection_id=str(connection.id), status="completed",
                                      finished_at=datetime.utcnow()))
            await db.commit()

        run = await svc.start(db=db, connection=connection, kick_off=False, resume=(why != "forced"))
        assert run.resumed_from_id is None
        assert await _units(db, run.id) == 0
        # Nothing can continue the old run any more: its units are gone.
        assert await _units(db, old.id) == 0


@pytest.mark.asyncio
async def test_a_failed_resume_lookup_keeps_the_saved_work(env, monkeypatch):
    maker, connection = env
    svc = ConnectionIndexingService()

    async def broken(*_a, **_k):
        raise RuntimeError("database hiccup")

    async with maker() as db:
        old = await _interrupted_run(db, connection)
        monkeypatch.setattr(indexing_units, "find_resumable", broken)
        run = await svc.start(db=db, connection=connection, kick_off=False)
        assert run.resumed_from_id is None
        assert await _units(db, old.id) == 3  # not deleted on a failed lookup


@pytest.mark.asyncio
async def test_late_writes_from_a_run_already_continued_are_dropped(env):
    """A stopped run's worker can still be flushing (another worker served the
    stop) after a new run took its units over. Those rows would never be
    adopted; they must not be written."""
    import asyncio

    maker, connection = env
    svc = ConnectionIndexingService()
    async with maker() as db:
        old = await _interrupted_run(db, connection, status="cancelled")
        new = await svc.start(db=db, connection=connection, kick_off=False)
        assert new.resumed_from_id == str(old.id)

    sink = indexing_units.IndexingUnitSink(
        asyncio.get_running_loop(), maker,
        indexing_id=str(old.id), connection_id=str(connection.id), user_id=None,
    )
    sink.put("table:late", {"name": "late"})
    await sink.aflush()
    async with maker() as db:
        assert await _units(db, old.id) == 0
        assert await _units(db, new.id) == 3
    assert sink.dropped == 1

