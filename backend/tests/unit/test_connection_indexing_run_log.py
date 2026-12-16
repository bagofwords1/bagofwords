"""What an indexing run records about itself: enough to tell, afterwards and
from the product alone, why it exists and what happened to it.

Two support cases started this. A run that never got to start was reported as
"the server most likely ran out of memory" with a one-line log; a crawl that
failed after two hours said only "catalog discovery incomplete", the reason
being in a server log the admin could not reach.

The contract pinned here:
  - a run's log begins when it is queued, so a run that never starts still
    has a log, and is described as never started rather than as crashed;
  - a run that stops reporting mid-way says in which stage;
  - a log that outgrows its cap keeps how the run began and every problem it
    reported, and says how much was left out;
  - a part of the catalog that could not be read is reported with the reason,
    with credentials masked;
  - each run records what triggered it and who;
  - the history of a scope is bounded without touching other scopes, the
    newest runs, or a run in flight.
"""
from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import main  # noqa: F401 — registers all mappers
from app.data_sources.clients.discovery import (
    DiscoveryClient, IncompleteDiscoveryError, require_complete_discovery,
)
from app.models.base import BaseSchema
from app.models.connection import Connection
from app.models.connection_indexing import ConnectionIndexing, ConnectionIndexingStatus
from app.models.organization import Organization
from app.services import connection_indexing_service as cis
from app.services.connection_indexing_service import ConnectionIndexingService

COMPLETED = ConnectionIndexingStatus.COMPLETED.value
FAILED = ConnectionIndexingStatus.FAILED.value


@pytest_asyncio.fixture
async def env(tmp_path, monkeypatch):
    url = f"sqlite+aiosqlite:///{tmp_path / 'indexing.db'}"
    engine = create_async_engine(url)
    async with engine.begin() as conn:
        await conn.run_sync(BaseSchema.metadata.create_all)
    monkeypatch.setattr(
        "app.settings.database.create_async_database_engine_for_indexing",
        lambda: create_async_engine(url),
    )
    monkeypatch.setattr(cis, "_indexing_gate", None)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as db:
        org = Organization(name="o")
        db.add(org)
        await db.flush()
        connection = Connection(
            name="lake", type="trino", config={}, is_active=True,
            auth_policy="system_only", organization_id=str(org.id),
        )
        db.add(connection)
        await db.commit()
    yield maker, connection
    await engine.dispose()


async def _row(maker, indexing_id) -> ConnectionIndexing:
    async with maker() as db:
        return await db.get(ConnectionIndexing, indexing_id)


def _long_ago() -> datetime:
    return datetime.utcnow() - timedelta(seconds=cis._STALE_AFTER_SECONDS + 600)


def _messages(row) -> list:
    return [e["message"] for e in (row.events_json or [])]


# ---------- a run that never started / stopped mid-way ---------- #


@pytest.mark.asyncio
async def test_a_queued_run_whose_worker_went_away_is_reported_as_never_started(env):
    maker, connection = env
    svc = ConnectionIndexingService()
    async with maker() as db:
        queued = await svc.start(db=db, connection=connection, kick_off=False)
        # The process that queued it is gone: nothing touches the row again.
        row = await db.get(ConnectionIndexing, queued.id)
        row.updated_at = _long_ago()
        await db.commit()
        latest = await svc.get_latest(db, str(connection.id))

    assert latest.status == FAILED
    assert "never started" in latest.error
    # It read nothing, so it did not "run out of memory" reading it.
    assert "ran out of memory" not in latest.error
    log = _messages(latest)
    assert log[0].startswith("Queued"), log
    # The reason is the log's last line too — the log is what gets sent on.
    assert log[-1] == latest.error
    assert latest.events_json[-1]["level"] == "error"


@pytest.mark.asyncio
async def test_a_run_that_stops_reporting_mid_way_says_in_which_stage(env):
    maker, connection = env
    svc = ConnectionIndexingService()
    async with maker() as db:
        db.add(ConnectionIndexing(
            connection_id=str(connection.id), status=ConnectionIndexingStatus.RUNNING.value,
            phase="reading_columns", started_at=_long_ago(), updated_at=_long_ago(),
        ))
        await db.commit()
        latest = await svc.get_latest(db, str(connection.id))

    assert latest.status == FAILED
    assert "reading columns" in latest.error
    assert "never started" not in latest.error
    assert _messages(latest)[-1] == latest.error


# ---------- the log's cap ---------- #


def _event(i, level="info", message=None):
    return {"ts": f"2026-01-01T00:00:{i % 60:02d}Z", "level": level, "phase": "schemas",
            "message": message or f"progress {i}", "done": i, "total": 5000}


def test_a_short_log_is_left_alone():
    events = [_event(i) for i in range(cis._EVENT_LOG_MAX)]
    assert cis._trim_events(list(events)) == events


def test_a_long_log_keeps_its_start_its_problems_and_its_end():
    total = cis._EVENT_LOG_MAX * 25
    events = [_event(0, message="Queued"), _event(1, message="Indexing started (worker pid 19)")]
    problems = set()
    for i in range(2, total):
        if i % 97 == 0:
            events.append(_event(i, "warn", f"Skipped schema {i}: metastore timeout"))
            problems.add(events[-1]["message"])
        else:
            events.append(_event(i))
    events.append(_event(total, "error", "Indexing failed while reading the catalog"))

    kept = cis._trim_events(list(events))
    messages = [e["message"] for e in kept]

    assert len(kept) <= cis._EVENT_LOG_MAX
    # How the run began — which worker, in particular — is not pushed out.
    assert messages[:2] == ["Queued", "Indexing started (worker pid 19)"]
    # Every skipped schema is still named, and so is how the run ended.
    assert problems <= set(messages)
    assert messages[-1] == "Indexing failed while reading the catalog"
    # Still in the order things happened.
    order = [events.index(e) for e in kept if "omitted" not in e]
    assert order == sorted(order)
    # What was left out is counted, once, where the gap is.
    (marker,) = [e for e in kept if e.get("omitted")]
    assert marker["omitted"] == len(events) - (len(kept) - 1)
    assert f"{marker['omitted']:,}" in marker["message"]


def test_the_count_of_omitted_lines_survives_repeated_trimming():
    """The log is trimmed on every write, not once at the end."""
    log, written = [], 0
    for i in range(cis._EVENT_LOG_MAX * 4):
        log = cis._trim_events(log + [_event(i)])
        written += 1
    markers = [e for e in log if e.get("omitted")]
    assert len(markers) == 1
    assert markers[0]["omitted"] + (len(log) - 1) == written
    assert log[0]["message"] == "progress 0" and log[-1]["message"] == f"progress {written - 1}"


def test_more_problems_than_the_log_holds_keeps_the_latest_and_stays_within_the_cap():
    events = [_event(i, "warn", f"Skipped schema {i}") for i in range(cis._EVENT_LOG_MAX * 3)]
    kept = cis._trim_events(list(events))
    assert len(kept) <= cis._EVENT_LOG_MAX
    assert kept[-1]["message"] == events[-1]["message"]


# ---------- the reason a catalog could not be read ---------- #


class _Source(DiscoveryClient):
    pass


def test_an_incomplete_discovery_carries_the_reason_with_credentials_masked():
    source = _Source()
    source.reset_discovery()
    try:
        raise ConnectionError("HTTP 401 from https://svc:S3cr3t-Pw@coordinator.corp:8443/v1/statement")
    except ConnectionError as exc:
        source.mark_discovery_incomplete("trino catalog", exc)

    with pytest.raises(IncompleteDiscoveryError) as err:
        require_complete_discovery(source, [])
    message = str(err.value)
    assert "trino catalog" in message
    assert "401" in message and "coordinator.corp" in message
    assert "S3cr3t-Pw" not in message


def test_the_same_failure_reported_twice_is_named_once():
    source = _Source()
    source.reset_discovery()
    for _ in range(3):
        source.mark_discovery_incomplete("hive catalog", RuntimeError("metastore unavailable"))
    with pytest.raises(IncompleteDiscoveryError) as err:
        require_complete_discovery(source, [])
    assert str(err.value).count("metastore unavailable") == 1


def test_a_scope_without_a_reason_still_blocks_publication():
    source = _Source()
    source.reset_discovery()
    source.mark_discovery_incomplete("druid catalog")
    with pytest.raises(IncompleteDiscoveryError) as err:
        require_complete_discovery(source, [])
    assert "druid catalog" in str(err.value)


# ---------- what triggered a run ---------- #


@pytest.mark.asyncio
@pytest.mark.parametrize("trigger", cis.INDEXING_TRIGGERS)
async def test_a_run_records_what_triggered_it_and_who(env, trigger):
    maker, connection = env
    async with maker() as db:
        row = await ConnectionIndexingService().start(
            db=db, connection=connection, kick_off=False, trigger=trigger, triggered_by="user-1",
        )
    stored = await _row(maker, row.id)
    assert stored.trigger_source == trigger
    assert stored.triggered_by_user_id == "user-1"
    # Who started a run is not whose catalog it indexes.
    assert stored.user_id is None


@pytest.mark.asyncio
async def test_joining_a_run_in_flight_does_not_rewrite_who_started_it(env):
    maker, connection = env
    svc = ConnectionIndexingService()
    async with maker() as db:
        first = await svc.start(db=db, connection=connection, kick_off=False,
                                trigger="schedule")
        again = await svc.start(db=db, connection=connection, kick_off=False,
                                trigger="manual", triggered_by="user-2")
    assert str(again.id) == str(first.id)
    stored = await _row(maker, first.id)
    assert stored.trigger_source == "schedule" and stored.triggered_by_user_id is None


@pytest.mark.asyncio
async def test_an_unknown_trigger_is_not_recorded_as_a_new_kind(env):
    maker, connection = env
    async with maker() as db:
        row = await ConnectionIndexingService().start(
            db=db, connection=connection, kick_off=False, trigger="whatever")
    assert (await _row(maker, row.id)).trigger_source is None


# ---------- history retention ---------- #


async def _seed_finished(maker, connection, count, *, user_id=None, newest_age_days=0, step_days=0.0):
    """`count` finished runs, the newest `newest_age_days` old, each
    `step_days` older than the one after it. Returns their ids, newest first."""
    ids = []
    async with maker() as db:
        for i in range(count):
            created = datetime.utcnow() - timedelta(days=newest_age_days + i * step_days, minutes=i + 1)
            row = ConnectionIndexing(
                connection_id=str(connection.id), user_id=user_id, status=COMPLETED,
                created_at=created, updated_at=created, started_at=created, finished_at=created,
            )
            db.add(row)
            await db.flush()
            ids.append(str(row.id))
        await db.commit()
    return ids


async def _ids(maker, connection, user_id=None):
    async with maker() as db:
        rows = (await db.execute(
            select(ConnectionIndexing.id).where(
                ConnectionIndexing.connection_id == str(connection.id),
                ConnectionIndexing.user_id.is_(None) if user_id is None
                else ConnectionIndexing.user_id == user_id,
            )
        )).scalars().all()
    return {str(r) for r in rows}


@pytest.mark.asyncio
async def test_history_keeps_the_newest_runs_of_the_scope_and_drops_the_rest(env):
    maker, connection = env
    seeded = await _seed_finished(maker, connection, cis._HISTORY_KEEP_RUNS + 15)
    someone = await _seed_finished(maker, connection, 3, user_id="user-9")

    async with maker() as db:
        new = await ConnectionIndexingService().start(db=db, connection=connection, kick_off=False)

    kept = await _ids(maker, connection)
    assert kept == set(seeded[:cis._HISTORY_KEEP_RUNS]) | {str(new.id)}
    # Another scope's history is its own.
    assert await _ids(maker, connection, "user-9") == set(someone)


@pytest.mark.asyncio
async def test_old_runs_are_dropped_but_never_the_last_few(env):
    """A connection indexed once a year still shows its last runs."""
    maker, connection = env
    ancient = await _seed_finished(
        maker, connection, cis._HISTORY_KEEP_ALWAYS + 4,
        newest_age_days=cis._HISTORY_KEEP_DAYS + 30, step_days=1,
    )
    async with maker() as db:
        new = await ConnectionIndexingService().start(db=db, connection=connection, kick_off=False)
    assert await _ids(maker, connection) == set(ancient[:cis._HISTORY_KEEP_ALWAYS]) | {str(new.id)}


@pytest.mark.asyncio
async def test_recent_runs_within_the_limits_are_all_kept(env):
    maker, connection = env
    seeded = await _seed_finished(maker, connection, 12, step_days=2)
    async with maker() as db:
        new = await ConnectionIndexingService().start(db=db, connection=connection, kick_off=False)
    assert await _ids(maker, connection) == set(seeded) | {str(new.id)}
