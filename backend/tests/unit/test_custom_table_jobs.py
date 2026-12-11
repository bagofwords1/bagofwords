"""A custom table's refresh as a job: queued, stoppable, watched, retried.

Each test drives the real service against a real SQLite source and the
harness database. The one thing faked is the moment the source answers
(`Source`): held, failed or left alone, which is what a slow, dropped or
healthy source looks like from here.
"""
import asyncio
import sqlite3
import threading
import uuid
from contextlib import closing
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy import select, update

from app.data_sources.fast import artifacts, extractor
from app.dependencies import async_session_maker
from app.models.connection import Connection
from app.models.connection_table import KIND_BOW, ConnectionTable
from app.models.custom_table_run import CustomTableRun
from app.models.organization import Organization
from app.services import custom_query_service as service_module
from app.services import custom_table_jobs as jobs
from app.services import custom_table_runs as runs
from app.services.custom_query_service import CustomQueryService

ROWS = 300


class Source:
    """Stands where the source's answer arrives. `hold()` keeps the next
    extraction waiting (it still stops when the run is told to, as the loader
    does between batches); `fail(error, times)` makes it raise."""

    def __init__(self):
        self.real = extractor.extract_to_artifact
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.errors: list = []
        self.deaf = False
        self.calls = 0

    def hold(self, deaf: bool = False):
        self.entered.clear()
        self.release.clear()
        self.deaf = deaf

    def fail(self, error: Exception, times: int = 1):
        self.errors = [error] * times

    def __call__(self, *args, **kwargs):
        self.calls += 1
        self.entered.set()
        should_abort = kwargs.get("should_abort")
        while not self.release.wait(0.01):
            if not self.deaf and should_abort is not None and should_abort():
                raise extractor.ExtractionAborted("Refresh was cancelled before it completed")
        if self.errors:
            raise self.errors.pop(0)
        return self.real(*args, **kwargs)


@pytest_asyncio.fixture
async def world(tmp_path, db_backend):
    database = tmp_path / "source.sqlite"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY)")
        db.executemany("INSERT INTO orders VALUES (?)", [(i,) for i in range(ROWS)])
    source = Source()
    with patch.object(artifacts, "_ARTIFACT_ROOT", tmp_path / "fast"), \
            patch.object(service_module.extractor, "extract_to_artifact", source), \
            patch.object(jobs, "RETRY_DELAYS", (0.01, 0.01)), \
            patch.object(jobs, "MAX_ATTEMPTS", 3), \
            patch.object(jobs, "STOP_POLL_SECONDS", 0.05), \
            patch.object(jobs, "PENDING_POLL_SECONDS", 0.05):
        async with async_session_maker() as db:
            org = Organization(name=f"Jobs {uuid.uuid4().hex[:8]}")
            db.add(org)
            await db.flush()
            connection = Connection(name="Source", type="sqlite", config={"database": str(database)},
                                    organization_id=org.id)
            db.add(connection)
            await db.flush()
            table = ConnectionTable(connection_id=connection.id, name="orders_copy", kind=KIND_BOW,
                                    definition_sql="SELECT * FROM orders", columns=[], pks=[], fks=[])
            db.add(table)
            await db.commit()
            ids = SimpleNamespace(connection=str(connection.id), table=str(table.id))
        service = CustomQueryService()

        async def submit(**kwargs) -> dict:
            async with async_session_maker() as db:
                return await service.submit(db, await db.get(Connection, ids.connection),
                                            await db.get(ConnectionTable, ids.table), **kwargs)

        async def stop() -> dict:
            async with async_session_maker() as db:
                return await service.stop(db, await db.get(ConnectionTable, ids.table))

        async def table_row() -> ConnectionTable:
            async with async_session_maker() as db:
                return await db.get(ConnectionTable, ids.table)

        async def run_rows() -> list:
            async with async_session_maker() as db:
                return list((await db.execute(
                    select(CustomTableRun).where(CustomTableRun.connection_table_id == ids.table)
                    .order_by(CustomTableRun.started_at, CustomTableRun.attempt)
                )).scalars())

        async def settled(count: int, timeout: float = 20.0) -> list:
            """The table's runs once there are `count` and none is in flight."""
            deadline = asyncio.get_running_loop().time() + timeout
            while True:
                rows = await run_rows()
                if len(rows) >= count and all(r.status not in ("pending", "running") for r in rows):
                    return rows
                assert asyncio.get_running_loop().time() < deadline, [(r.status, r.error) for r in rows]
                await asyncio.sleep(0.02)

        yield SimpleNamespace(ids=ids, source=source, submit=submit, stop=stop, table=table_row,
                              runs=run_rows, settled=settled, service=service)
        await jobs.shutdown(timeout=5)


def _messages(run) -> str:
    return "\n".join(e["message"] for e in run.events or [])


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_refresh_is_queued_at_once_and_loads_on_its_own(world):
    world.source.hold()
    queued = await world.submit()
    assert queued["status"] == "pending" and queued["phase"] == "queued"
    assert (await world.table()).artifact_path is None      # answered before any row moved

    world.source.release.set()
    (run,) = await world.settled(1)
    table = await world.table()
    assert run.status == "success" and str(run.id) == queued["id"]
    assert table.last_refresh_status == "ok" and table.no_rows == ROWS


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_table_has_one_refresh_in_flight_whoever_asks(world):
    world.source.hold()
    first = await world.submit()
    await asyncio.to_thread(world.source.entered.wait, 10)
    second = await world.submit(full=True)
    assert second["id"] == first["id"] and second["already_running"] is True

    world.source.release.set()
    assert len(await world.settled(1)) == 1


@pytest.mark.db
@pytest.mark.asyncio
async def test_the_log_says_what_the_run_did_step_by_step(world):
    await world.submit()
    (run,) = await world.settled(1)
    said = _messages(run)
    for step in ("Queued", "Connecting to the source", "Query sent to the source", "Publishing", "Done:"):
        assert step in said, said
    assert said.index("Queued") < said.index("Connecting") < said.index("Query sent") < said.index("Done:")


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_stop_ends_the_run_and_keeps_the_previous_data(world):
    await world.submit()
    await world.settled(1)
    served = (await world.table()).artifact_path

    world.source.hold()
    running = await world.submit()
    await asyncio.to_thread(world.source.entered.wait, 10)
    stopped = await world.stop()
    assert stopped["id"] == running["id"] and stopped["status"] == "cancelled"

    table = await world.table()
    assert table.artifact_path == served and table.no_rows == ROWS
    assert table.last_refresh_status == "cancelled" and "Stopped" in table.last_refresh_error
    runs_ = await world.settled(2)
    assert runs_[-1].next_retry_at is None, "a person's Stop is never retried"


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_stop_reaches_a_run_that_is_still_queued(world):
    with patch.object(jobs, "CONCURRENCY", 1), patch.dict(jobs._gates, clear=True):
        world.source.hold()
        gate = jobs._gate()
        await gate.acquire()                # every slot taken: the run stays queued
        try:
            queued = await world.submit()
            stopped = await world.stop()
        finally:
            gate.release()
    assert stopped["id"] == queued["id"] and stopped["status"] == "cancelled"
    assert world.source.calls == 0, "a run stopped while queued never reaches the source"
    assert (await world.table()).last_refresh_status != "running"


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_stop_with_nothing_in_flight_stops_nothing(world):
    assert await world.stop() is None


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_dropped_connection_is_retried_and_the_retry_is_its_own_run(world):
    world.source.fail(ConnectionError("server closed the connection unexpectedly"))
    await world.submit()
    first, second = await world.settled(2)
    assert first.status == "failed" and "ConnectionError" in first.error
    assert "Trying again" in _messages(first)
    assert second.status == "success" and second.trigger == "retry"
    assert second.attempt == 2 and second.retry_of_run_id == str(first.id)
    assert first.next_retry_at is None, "the retry was claimed when it started"
    assert (await world.table()).no_rows == ROWS


@pytest.mark.db
@pytest.mark.asyncio
async def test_retries_stop_after_the_last_attempt(world):
    world.source.fail(ConnectionError("connection refused"), times=10)
    await world.submit()
    rows = await world.settled(jobs.MAX_ATTEMPTS)
    await asyncio.sleep(0.1)
    rows = await world.runs()
    assert [r.attempt for r in rows] == list(range(1, jobs.MAX_ATTEMPTS + 1))
    assert all(r.status == "failed" for r in rows) and rows[-1].next_retry_at is None
    assert "no more automatic retries" in _messages(rows[-1])
    assert (await world.table()).last_refresh_status == "error"


@pytest.mark.db
@pytest.mark.asyncio
async def test_an_error_that_would_repeat_is_not_retried_and_says_where_it_failed(world):
    world.source.fail(RuntimeError('password authentication failed for user "bow"'))
    await world.submit()
    (run,) = await world.settled(1)
    await asyncio.sleep(0.1)
    assert len(await world.runs()) == 1 and run.next_retry_at is None
    assert run.status == "failed"
    assert "while waiting for the source to answer" in run.error and "RuntimeError" in run.error
    assert (await world.table()).last_refresh_error == run.error


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_new_refresh_replaces_the_retry_that_was_waiting(world):
    with patch.object(jobs, "RETRY_DELAYS", (3600.0, 3600.0)):
        world.source.fail(ConnectionError("connection reset by peer"))
        await world.submit()
        (failed,) = await world.settled(1)
        assert failed.next_retry_at is not None
        await world.submit()
        rows = await world.settled(2)
    assert rows[0].next_retry_at is None and rows[1].status == "success" and rows[1].attempt == 1


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_stop_calls_off_a_retry_that_is_waiting(world):
    with patch.object(jobs, "RETRY_DELAYS", (3600.0, 3600.0)):
        world.source.fail(ConnectionError("connection reset by peer"))
        await world.submit()
        await world.settled(1)
        stopped = await world.stop()
    assert stopped is not None and stopped["next_retry_at"] is None
    assert (await world.runs())[0].next_retry_at is None


async def _abandon(world, *, status: str, phase: str, table_status: str) -> str:
    """A run whose worker died: its row and its table say it is in flight,
    and nothing has touched the row for longer than the stale window."""
    async with async_session_maker() as db:
        connection = await db.get(Connection, world.ids.connection)
        run = await runs.enqueue(db, connection_table_id=world.ids.table, connection_id=world.ids.connection,
                                 organization_id=str(connection.organization_id), trigger="schedule")
        run_id = str(run.id)
        await db.commit()
        long_ago = datetime.utcnow() - timedelta(seconds=jobs.STALE_AFTER_SECONDS + 60)
        await db.execute(update(CustomTableRun).where(CustomTableRun.id == run_id)
                         .values(status=status, phase=phase, updated_at=long_ago))
        await db.execute(update(ConnectionTable).where(ConnectionTable.id == world.ids.table)
                         .values(last_refresh_status=table_status))
        await db.commit()
    return run_id


@pytest.mark.db
@pytest.mark.asyncio
@pytest.mark.parametrize("status,phase,says", [
    ("running", "loading", "stopped reporting"),
    ("pending", "queued", "never started"),
])
async def test_a_run_whose_worker_died_is_failed_honestly_and_tried_again(world, status, phase, says):
    dead = await _abandon(world, status=status, phase=phase, table_status="running")
    outcome = await jobs.sweep()
    assert outcome["reaped"] == 1

    rows = await world.settled(2)
    first = next(r for r in rows if str(r.id) == dead)
    assert first.status == "failed" and says in first.error
    assert (phase == "loading") == ("while loading rows" in first.error)
    retry = next(r for r in rows if str(r.id) != dead)
    assert retry.status == "success" and retry.retry_of_run_id == dead
    table = await world.table()
    assert table.last_refresh_status == "ok" and table.no_rows == ROWS


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_dead_run_no_longer_leaves_its_table_running(world):
    with patch.object(jobs, "MAX_ATTEMPTS", 1):          # no retry: read what the sweep alone left
        await _abandon(world, status="running", phase="querying", table_status="running")
        await jobs.sweep()
    table = await world.table()
    assert table.last_refresh_status == "error"
    assert "stopped reporting" in table.last_refresh_error


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_live_run_is_not_reaped(world):
    world.source.hold()
    await world.submit()
    await asyncio.to_thread(world.source.entered.wait, 10)
    assert (await jobs.sweep())["reaped"] == 0
    world.source.release.set()
    (run,) = await world.settled(1)
    assert run.status == "success"


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_query_the_source_never_answers_is_stopped_at_the_limit(world):
    def source_cancel(live):
        world.source.release.set()          # the source dropping the query
        world.source.fail(RuntimeError("canceling statement due to user request"))

    world.source.hold(deaf=True)            # no batch ever arrives: nothing polls the abort flag
    with patch.object(service_module.extractor, "DEFAULT_MAX_SECONDS", 0.2), \
            patch.object(service_module, "LIMIT_GRACE_SECONDS", 0.0), \
            patch.object(jobs, "_cancel_at_source", source_cancel), \
            patch.object(jobs, "MAX_ATTEMPTS", 1):
        await world.submit()
        (run,) = await world.settled(1)
    assert run.status == "failed"
    assert "exceeded the" in run.error and "limit" in run.error
    assert "canceling statement" not in run.error, "the cancellation is not the cause"


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_stop_closes_the_run_even_when_the_source_never_lets_go(world):
    """A source gone silent (a dropped route) never answers the cancel and
    its driver keeps the thread. The run still ends as stopped within
    seconds; it is not left "running" until the connection times out."""
    await world.submit()
    await world.settled(1)
    served = (await world.table()).artifact_path

    world.source.hold(deaf=True)
    with patch.object(service_module, "SOURCE_LET_GO_SECONDS", 0.2), \
            patch.object(jobs, "_cancel_at_source", lambda live: None):
        running = await world.submit()
        await asyncio.to_thread(world.source.entered.wait, 10)
        stopped = await world.stop()
        assert stopped["id"] == running["id"] and stopped["status"] == "cancelled"
        assert not world.source.release.is_set(), "the thread is still held by the source"
        closed = (await world.settled(2))[-1]
        assert "has not answered the request to stop" in _messages(closed)
        table = await world.table()
        assert table.last_refresh_status == "cancelled" and table.artifact_path == served

        world.source.release.set()          # hours later, the connection times out
        await jobs.wait(running["id"])
    runs_ = await world.settled(2)
    assert [r.status for r in runs_] == ["success", "cancelled"], "what the thread did afterwards changes nothing"
    table = await world.table()
    assert table.artifact_path == served and table.no_rows == ROWS


@pytest.mark.db
@pytest.mark.asyncio
async def test_the_limit_closes_the_run_even_when_the_source_never_lets_go(world):
    world.source.hold(deaf=True)
    with patch.object(service_module.extractor, "DEFAULT_MAX_SECONDS", 0.2), \
            patch.object(service_module, "LIMIT_GRACE_SECONDS", 0.0), \
            patch.object(service_module, "SOURCE_LET_GO_SECONDS", 0.2), \
            patch.object(jobs, "_cancel_at_source", lambda live: None), \
            patch.object(jobs, "MAX_ATTEMPTS", 1):
        queued = await world.submit()
        (run,) = await world.settled(1)
        assert run.status == "failed" and "exceeded the" in run.error
        assert not world.source.release.is_set()
        world.source.release.set()
        await jobs.wait(queued["id"])
    (run,) = await world.settled(1)
    assert run.status == "failed", "closed once; the thread ending later does not reopen or overwrite it"


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_direct_refresh_still_runs_to_the_end_and_is_never_retried(world):
    world.source.fail(ConnectionError("connection refused"))
    async with async_session_maker() as db:
        with pytest.raises(Exception):
            await world.service.refresh(db, await db.get(Connection, world.ids.connection),
                                        await db.get(ConnectionTable, world.ids.table))
    (run,) = await world.settled(1)
    assert run.status == "failed" and run.next_retry_at is None


# ── pure rules ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("error,again", [
    (ConnectionError("server closed the connection unexpectedly"), True),
    (TimeoutError("timed out"), True),
    (RuntimeError("Communication link failure (08S01)"), True),
    (RuntimeError('password authentication failed for user "x"'), False),
    (RuntimeError("Login failed for user 'sa'"), False),
    (RuntimeError('relation "shop.orders" does not exist'), False),
    (RuntimeError("Invalid object name 'shop.orders'"), False),
    (RuntimeError("permission denied for table orders"), False),
    (RuntimeError("syntax error at or near FROM"), False),
    (extractor.ExtractionRefused("over the row limit"), False),
    (extractor.ExtractionAborted("Query returned more than the 5,000,000-row limit"), False),
    (ValueError("could not convert string to float"), False),
])
def test_only_failures_that_may_pass_are_tried_again(error, again):
    assert jobs.is_retryable(error) is again


def test_a_wrapped_driver_error_is_read_through_to_its_cause():
    try:
        try:
            raise ConnectionResetError("connection reset by peer")
        except ConnectionResetError as cause:
            raise RuntimeError("query failed") from cause
    except RuntimeError as wrapped:
        assert jobs.is_retryable(wrapped) is True


def test_the_error_an_admin_reads_never_carries_the_connections_secrets():
    run = SimpleNamespace(phase="connecting", secrets=["s3cr3t-Pa55word"])
    error = RuntimeError("could not connect: postgresql://bow:s3cr3t-Pa55word@db:5432/shop refused")
    text = CustomQueryService._failure_text(run, error)
    assert "s3cr3t-Pa55word" not in text
    assert "while connecting to the source" in text and "RuntimeError" in text


def test_a_long_log_keeps_its_start_and_its_problems():
    events = [runs.event("Queued (worker a pid 1)")]
    events += [runs.event(f"Loaded {i:,} rows so far.") for i in range(1, 2000)]
    events.insert(700, runs.event("The source dropped the connection.", "error"))
    kept = runs.trim_events(events)
    said = [e["message"] for e in kept]
    assert len(kept) <= runs.MAX_EVENTS
    assert said[0].startswith("Queued") and "The source dropped the connection." in said
    assert said[-1] == "Loaded 1,999 rows so far."
    assert any("left out" in m for m in said)
