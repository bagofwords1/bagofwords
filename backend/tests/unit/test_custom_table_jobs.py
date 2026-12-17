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
        self.open = False           # later calls pass while an earlier one stays held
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
        held = not self.open
        while held and not self.release.wait(0.01):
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
        source.release.set()        # no thread outlives a test that failed half-way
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
async def test_a_new_table_stopped_before_its_first_load_does_not_stay_pending(world):
    """A table is created as "pending". Stopped while its first load is still
    queued, it must say so, not look as if a load were on its way forever."""
    async with async_session_maker() as db:
        table = await db.get(ConnectionTable, world.ids.table)
        table.last_refresh_status = "pending"
        await db.commit()
    with patch.object(jobs, "CONCURRENCY", 1), patch.dict(jobs._gates, clear=True):
        gate = jobs._gate()
        await gate.acquire()
        try:
            await world.submit()
            stopped = await world.stop()
        finally:
            gate.release()
    assert stopped["status"] == "cancelled"
    table = await world.table()
    assert table.last_refresh_status == "cancelled" and "Stopped" in table.last_refresh_error


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_run_that_has_ended_is_not_started_again(world):
    """A queued job can be stopped, or failed by the sweep, while it waits
    for the table's file. Reaching its start afterwards must not turn the
    closed run back into a running one."""
    await world.submit()
    (done,) = await world.settled(1)
    async with async_session_maker() as db:
        row = await db.get(CustomTableRun, str(done.id))
        row.status, row.error = "cancelled", "Stopped."
        await db.commit()

    began = await runs.start(connection_table_id=world.ids.table, organization_id=str(done.organization_id),
                             trigger="manual", run_id=str(done.id))

    assert began == runs.CLOSED
    (after,) = await world.runs()
    assert after.status == "cancelled" and after.error == "Stopped."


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


async def _abandon(world, *, status: str, phase: str, table_status: str, table_id: str = None) -> str:
    """A run whose worker died: its row and its table say it is in flight,
    and nothing has touched the row for longer than the stale window."""
    table_id = table_id or world.ids.table
    async with async_session_maker() as db:
        connection = await db.get(Connection, world.ids.connection)
        run = await runs.enqueue(db, connection_table_id=table_id, connection_id=world.ids.connection,
                                 organization_id=str(connection.organization_id), trigger="schedule")
        run_id = str(run.id)
        await db.commit()
        long_ago = datetime.utcnow() - timedelta(seconds=jobs.STALE_AFTER_SECONDS + 60)
        await db.execute(update(CustomTableRun).where(CustomTableRun.id == run_id)
                         .values(status=status, phase=phase, updated_at=long_ago))
        await db.execute(update(ConnectionTable).where(ConnectionTable.id == table_id)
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


async def _set_timeouts(world, *, table_minutes=None, org_minutes=None):
    """Store a cache's own refresh timeout and/or its organization's."""
    from app.models.organization_settings import OrganizationSettings

    async with async_session_maker() as db:
        table = await db.get(ConnectionTable, world.ids.table)
        if table_minutes is not None:
            table.refresh_config = {**(table.refresh_config or {}), "max_refresh_minutes": table_minutes}
        if org_minutes is not None:
            connection = await db.get(Connection, world.ids.connection)
            db.add(OrganizationSettings(organization_id=connection.organization_id,
                                        config={"custom_table_max_minutes": {"value": org_minutes}}))
        await db.commit()


async def _run_against_a_deaf_source(world, *, held_for=None):
    """Submit a refresh whose source never answers (or answers after
    `held_for` seconds) under a long deployment default, so only a cache's or
    an organization's own timeout can end it. A "minute" lasts 0.2 s here."""
    from app.data_sources.fast import limits as fast_limits

    def source_cancel(live):
        world.source.release.set()
        world.source.fail(RuntimeError("canceling statement due to user request"))

    async def release_after(seconds):
        await asyncio.to_thread(world.source.entered.wait, 10)
        await asyncio.sleep(seconds)
        world.source.release.set()

    world.source.hold(deaf=held_for is None)
    with patch.object(fast_limits, "MINUTE", 0.2), \
            patch.object(service_module.extractor, "DEFAULT_MAX_SECONDS", 3600), \
            patch.object(service_module, "LIMIT_GRACE_SECONDS", 0.0), \
            patch.object(jobs, "_cancel_at_source", source_cancel), \
            patch.object(jobs, "MAX_ATTEMPTS", 1):
        await world.submit()
        releasing = asyncio.create_task(release_after(held_for)) if held_for is not None else None
        (run,) = await world.settled(1, timeout=10)
        if releasing is not None:
            await releasing
    return run


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_caches_own_timeout_stops_its_refresh(world):
    await _set_timeouts(world, table_minutes=1)
    run = await _run_against_a_deaf_source(world)
    assert run.status == "failed"
    assert "exceeded the" in run.error and "limit" in run.error


@pytest.mark.db
@pytest.mark.asyncio
async def test_the_organizations_timeout_applies_to_a_cache_without_its_own(world):
    await _set_timeouts(world, org_minutes=1)
    run = await _run_against_a_deaf_source(world)
    assert run.status == "failed"
    assert "exceeded the" in run.error and "limit" in run.error


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_caches_own_timeout_outranks_the_organizations(world):
    """A short organization default does not cut short the one cache whose
    admin gave it longer: the source answers after 3 org "minutes"."""
    await _set_timeouts(world, org_minutes=1, table_minutes=100)
    run = await _run_against_a_deaf_source(world, held_for=0.6)
    assert run.status == "success", run.error
    assert (await world.table()).no_rows == ROWS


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
        await jobs.wait_gone(running["id"])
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
        await jobs.wait_gone(queued["id"])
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


# ── one run per table, whoever races ─────────────────────────────────────

@pytest.mark.db
@pytest.mark.asyncio
async def test_two_workers_that_both_see_no_run_queue_only_one(world):
    world.source.hold()
    first = await world.submit()
    await asyncio.to_thread(world.source.entered.wait, 10)

    real, calls = jobs._active_run, []

    async def lookup_before_the_other_commit(db, table_id):
        calls.append(table_id)
        return None if len(calls) == 1 else await real(db, table_id)

    async with async_session_maker() as db:
        connection = await db.get(Connection, world.ids.connection)
        table = await db.get(ConnectionTable, world.ids.table)
        with patch.object(jobs, "_active_run", lookup_before_the_other_commit):
            second = await world.service.submit(db, connection, table)
        # The caller's rows are still usable after the lost race.
        assert table.name == "orders_copy" and str(connection.id) == world.ids.connection

    assert second["id"] == first["id"] and second["already_running"] is True
    world.source.release.set()
    (run,) = await world.settled(1)
    assert run.status == "success" and world.source.calls == 1


@pytest.mark.db
@pytest.mark.asyncio
async def test_the_database_refuses_a_second_run_in_flight_for_a_table(world):
    from sqlalchemy.exc import IntegrityError

    await _abandon(world, status="running", phase="loading", table_status="running")
    async with async_session_maker() as db:
        connection = await db.get(Connection, world.ids.connection)
        with pytest.raises(IntegrityError):
            await runs.enqueue(db, connection_table_id=world.ids.table, connection_id=world.ids.connection,
                               organization_id=str(connection.organization_id), trigger="manual")


# ── an edit made while a refresh runs ────────────────────────────────────

NARROWER = "SELECT * FROM orders WHERE id < 100"


@pytest.mark.db
@pytest.mark.asyncio
async def test_an_edit_during_a_refresh_stops_it_and_a_refresh_of_the_new_query_follows(world):
    world.source.hold()
    await world.submit()
    await asyncio.to_thread(world.source.entered.wait, 10)

    async with async_session_maker() as db:
        await world.service.update(db, await db.get(Connection, world.ids.connection),
                                   await db.get(ConnectionTable, world.ids.table),
                                   definition_sql=NARROWER, wait=False)
    # The old run stops; only then does the source answer again.
    deadline = asyncio.get_running_loop().time() + 10
    while (await world.runs())[0].status in ("pending", "running"):
        assert asyncio.get_running_loop().time() < deadline
        await asyncio.sleep(0.02)
    world.source.release.set()

    old, new = await world.settled(2)
    assert old.status == "cancelled" and "definition changed" in old.error
    assert new.status == "success" and new.trigger == "definition" and new.row_count == 100
    table = await world.table()
    assert table.no_rows == 100 and table.last_refresh_status == "ok"


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_result_loaded_under_the_old_query_is_never_published_under_the_new_one(world):
    """The backstop: an edit this run was never told about (it could not be
    stopped in time) is caught when it comes to publish."""
    world.source.hold()
    await world.submit()
    await asyncio.to_thread(world.source.entered.wait, 10)
    async with async_session_maker() as db:
        await db.execute(update(ConnectionTable).where(ConnectionTable.id == world.ids.table)
                         .values(definition_sql=NARROWER))
        await db.commit()
    world.source.release.set()

    old, new = await world.settled(2)
    assert old.status == "cancelled" and "discarded" in old.error and old.row_count is None
    assert new.status == "success" and new.trigger == "definition" and new.row_count == 100
    table = await world.table()
    assert table.no_rows == 100 and table.definition_sql == NARROWER


# ── a refresh the caller waits for ───────────────────────────────────────

async def _waited(world, **kwargs):
    async with async_session_maker() as db:
        return await world.service.refresh_now(db, await db.get(Connection, world.ids.connection),
                                               await db.get(ConnectionTable, world.ids.table), **kwargs)


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_refresh_the_caller_waits_for_is_kept_alive_and_can_be_stopped(world):
    from fastapi import HTTPException

    world.source.hold()
    with patch.object(jobs, "HEARTBEAT_SECONDS", 0.05):
        waiting = asyncio.create_task(_waited(world))
        await asyncio.to_thread(world.source.entered.wait, 10)
        (run,) = await world.runs()
        assert jobs.is_local(str(run.id))
        await asyncio.sleep(0.4)
        (later,) = await world.runs()
        assert later.updated_at > run.updated_at          # reported alive while the source was silent
        assert (await jobs.sweep())["reaped"] == 0
        await world.stop()
        with pytest.raises(HTTPException) as stopped:
            await waiting
    assert stopped.value.status_code == 409
    (run,) = await world.settled(1)
    assert run.status == "cancelled"


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_refresh_the_caller_waits_for_raises_its_failure_and_is_not_retried(world):
    world.source.fail(ConnectionError("connection refused"))
    with pytest.raises(Exception) as failed:
        await _waited(world)
    assert "connection refused" in str(getattr(failed.value, "detail", failed.value))
    (run,) = await world.settled(1)
    assert run.status == "failed" and run.next_retry_at is None

    table = await _waited(world)
    assert table.no_rows == ROWS and table.last_refresh_status == "ok"


# ── reaping leaves the caller's session alone ────────────────────────────

@pytest.mark.db
@pytest.mark.asyncio
async def test_a_refresh_asked_for_over_a_dead_run_starts_and_the_callers_rows_stay_loaded(world):
    dead = await _abandon(world, status="running", phase="loading", table_status="running")
    async with async_session_maker() as db:
        connection = await db.get(Connection, world.ids.connection)
        table = await db.get(ConnectionTable, world.ids.table)
        queued = await world.service.submit(db, connection, table)
        assert table.name == "orders_copy" and connection.name == "Source"
    assert queued["id"] != dead and not queued.get("already_running")
    rows = await world.settled(2)
    assert {str(r.id): r.status for r in rows} == {dead: "failed", queued["id"]: "success"}


@pytest.mark.db
@pytest.mark.asyncio
async def test_one_sweep_closes_every_dead_run(world):
    async with async_session_maker() as db:
        other = ConnectionTable(connection_id=world.ids.connection, name="orders_copy_2", kind=KIND_BOW,
                                definition_sql="SELECT * FROM orders", columns=[], pks=[], fks=[])
        db.add(other)
        await db.commit()
        other_id = str(other.id)
    with patch.object(jobs, "MAX_ATTEMPTS", 1):          # no retries: count what the sweep closed
        first = await _abandon(world, status="running", phase="loading", table_status="running")
        second = await _abandon(world, status="running", phase="querying", table_status="running",
                                table_id=other_id)
        assert (await jobs.sweep())["reaped"] == 2
    async with async_session_maker() as db:
        for run_id in (first, second):
            assert (await db.get(CustomTableRun, run_id)).status == "failed"


# ── a source gone silent does not hold up the other tables ──────────────

async def _other_table(world, tmp_path) -> SimpleNamespace:
    """A cached table on another connection of the same organization."""
    database = tmp_path / "other.sqlite"
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY)")
        db.executemany("INSERT INTO orders VALUES (?)", [(i,) for i in range(ROWS)])
    async with async_session_maker() as db:
        first = await db.get(Connection, world.ids.connection)
        connection = Connection(name="Other", type="sqlite", config={"database": str(database)},
                                organization_id=first.organization_id)
        db.add(connection)
        await db.flush()
        table = ConnectionTable(connection_id=connection.id, name="other_copy", kind=KIND_BOW,
                                definition_sql="SELECT * FROM orders", columns=[], pks=[], fks=[])
        db.add(table)
        await db.commit()
        return SimpleNamespace(connection=str(connection.id), table=str(table.id))


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_run_closed_over_a_silent_source_gives_its_turn_to_the_next_table(world, tmp_path):
    """The thread a silent source holds can last hours. Its run is closed
    after seconds, and from then on it must not count against the jobs this
    process runs at a time, nor keep whoever waits for it."""
    other = await _other_table(world, tmp_path)
    world.source.hold(deaf=True)
    with patch.object(jobs, "CONCURRENCY", 1), patch.object(jobs, "MAX_ATTEMPTS", 1):
        with patch.object(service_module.extractor, "DEFAULT_MAX_SECONDS", 0.2), \
                patch.object(service_module, "LIMIT_GRACE_SECONDS", 0.0), \
                patch.object(service_module, "SOURCE_LET_GO_SECONDS", 0.2), \
                patch.object(jobs, "_cancel_at_source", lambda live: None):
            silent = await world.submit()
            (closed,) = await world.settled(1)
        assert closed.status == "failed" and "exceeded the" in closed.error
        assert jobs.is_local(silent["id"]), "its thread is still held by the source"
        await asyncio.wait_for(jobs.wait(silent["id"]), 5)          # a waiter is answered
        assert (await asyncio.wait_for(jobs.wait_ended(silent["id"]), 5)).status == "failed"

        world.source.open = True            # the other connection's source answers
        async with async_session_maker() as db:
            queued = await world.service.submit(db, await db.get(Connection, other.connection),
                                                await db.get(ConnectionTable, other.table))
        deadline = asyncio.get_running_loop().time() + 20
        while True:
            async with async_session_maker() as db:
                run = await db.get(CustomTableRun, queued["id"])
            if run.status not in ("pending", "running"):
                break
            assert asyncio.get_running_loop().time() < deadline, (run.status, run.phase)
            await asyncio.sleep(0.02)
        assert run.status == "success" and run.row_count == ROWS, "it had the only turn there is"
        assert jobs.is_local(silent["id"])

        world.source.release.set()
        await jobs.wait_gone(silent["id"])
        await jobs.wait_gone(queued["id"])


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_retry_of_a_table_whose_source_went_silent_waits_without_taking_a_turn(world, tmp_path):
    """The closed run's thread still holds the table's file. Its retry would
    take a turn and wait for that file for as long as the dead connection
    lasts; with one such table per turn, nothing else in the process would
    refresh. The retry waits outside the turns instead."""
    other = await _other_table(world, tmp_path)
    world.source.hold(deaf=True)
    with patch.object(jobs, "CONCURRENCY", 1):
        with patch.object(service_module.extractor, "DEFAULT_MAX_SECONDS", 0.2), \
                patch.object(service_module, "LIMIT_GRACE_SECONDS", 0.0), \
                patch.object(service_module, "SOURCE_LET_GO_SECONDS", 0.2), \
                patch.object(jobs, "_cancel_at_source", lambda live: None):
            silent = await world.submit()
            deadline = asyncio.get_running_loop().time() + 20
            while True:                     # closed, and its retry queued
                rows = await world.runs()
                if len(rows) == 2 and rows[0].status == "failed":
                    break
                assert asyncio.get_running_loop().time() < deadline, [(r.status, r.phase) for r in rows]
                await asyncio.sleep(0.02)
        retry = rows[1]
        assert jobs.is_local(silent["id"]), "the first run's thread is still held by the source"

        world.source.open = True            # the other connection's source answers
        async with async_session_maker() as db:
            queued = await world.service.submit(db, await db.get(Connection, other.connection),
                                                await db.get(ConnectionTable, other.table))
        deadline = asyncio.get_running_loop().time() + 20
        while True:
            async with async_session_maker() as db:
                run = await db.get(CustomTableRun, queued["id"])
            if run.status not in ("pending", "running"):
                break
            assert asyncio.get_running_loop().time() < deadline, (run.status, run.phase)
            await asyncio.sleep(0.02)
        assert run.status == "success", "the only turn was not held by the waiting retry"
        async with async_session_maker() as db:
            waiting = await db.get(CustomTableRun, str(retry.id))
        assert waiting.status == "pending" and "still held by its source" in _messages(waiting)

        world.source.release.set()          # the dead connection finally times out
        rows = await world.settled(2)
        assert rows[1].status == "success", "the retry ran once the file was let go"
        await jobs.wait_gone(silent["id"])
        await jobs.wait_gone(str(retry.id))
        await jobs.wait_gone(queued["id"])


# ── the time limit ───────────────────────────────────────────────────────

@pytest.mark.db
@pytest.mark.asyncio
async def test_time_spent_estimating_does_not_count_against_a_load_that_is_progressing(world):
    """The loader's limit starts when the query is sent. The outer limit used
    to start earlier, with the estimate, so a slow estimate followed by a load
    inside its own limit was cancelled while its rows were arriving."""
    import time as time_

    real_estimate = service_module.extractor.estimate

    def slow_estimate(*args, **kwargs):
        time_.sleep(0.9)
        return real_estimate(*args, **kwargs)

    async def release_after(seconds: float):
        await asyncio.to_thread(world.source.entered.wait, 10)
        await asyncio.sleep(seconds)
        world.source.release.set()

    world.source.hold()
    with patch.object(service_module.extractor, "DEFAULT_MAX_SECONDS", 1.2), \
            patch.object(service_module, "LIMIT_GRACE_SECONDS", 0.0), \
            patch.object(service_module.extractor, "estimate", slow_estimate), \
            patch.object(jobs, "MAX_ATTEMPTS", 1):
        await world.submit()
        releasing = asyncio.create_task(release_after(0.6))     # 1.5 s after the start, 0.6 s after the send
        (run,) = await world.settled(1)
        await releasing
    assert run.status == "success", run.error
    assert (await world.table()).no_rows == ROWS


def _limit_error(*, quiet_for: float, limit: int = 1800):
    import time as time_

    now = time_.monotonic()
    run = SimpleNamespace(phase="loading", started=now - limit, last_rows_at=now - quiet_for,
                          query_sent_at=None)
    with patch.object(service_module.extractor, "DEFAULT_MAX_SECONDS", limit):
        return CustomQueryService._over_limit(run)


def test_a_query_that_was_still_loading_at_the_limit_is_not_run_again():
    """The same query meets the same limit: three more full scans of the
    source would change nothing."""
    error = _limit_error(quiet_for=2)
    assert jobs.is_retryable(error) is False
    assert jobs.plan_retry(1, error) == (None, None)


def test_a_source_that_went_silent_before_the_limit_is_tried_once_more():
    error = _limit_error(quiet_for=600)
    when, note = jobs.plan_retry(1, error)
    assert when is not None and "attempt 2 of 2" in note
    when, note = jobs.plan_retry(2, error)
    assert when is None and "no more automatic retries" in note


def test_the_loaders_own_limit_is_not_retried():
    import time as time_

    from app.data_sources.fast import loader

    limits = loader.Limits(max_rows=10, max_bytes=10, deadline=time_.monotonic() - 1, max_seconds=5)
    with pytest.raises(extractor.ExtractionAborted) as over:
        limits.check()
    assert jobs.is_retryable(over.value) is False


# ── a run ends once ──────────────────────────────────────────────────────

@pytest.mark.db
@pytest.mark.asyncio
async def test_a_run_its_owner_finished_is_not_failed_by_a_late_sweep(world):
    """A stalled (not dead) owner can finish its run after the sweep judged
    it dead and before the sweep writes. The success stands: the table is
    not set to failed and no retry is planned."""
    await world.submit()
    (done,) = await world.settled(1)
    assert done.status == "success"

    assert await jobs._fail_interrupted(str(done.id), "This refresh stopped reporting.") is False
    (run,) = await world.runs()
    assert run.status == "success" and run.error is None and run.next_retry_at is None
    table = await world.table()
    assert table.last_refresh_status == "ok" and table.no_rows == ROWS


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_run_the_sweep_failed_is_not_reopened_by_its_owner(world):
    dead = await _abandon(world, status="running", phase="loading", table_status="running")
    with patch.object(jobs, "MAX_ATTEMPTS", 1):
        assert (await jobs.sweep())["reaped"] == 1
    assert await runs.finish(dead, status="success", row_count=ROWS) is False
    (run,) = await world.runs()
    assert run.status == "failed" and run.row_count is None
    assert "after the run was closed" in _messages(run)


# ── a chunked load's failure budget ──────────────────────────────────────

async def _fail_a_chunked_load(world, *, attempt: int, error: BaseException, interrupted: bool = False) -> int:
    """Record `error` for a run that was loading in windows; how many
    failures the load has counted against it afterwards."""
    async with async_session_maker() as db:
        connection = await db.get(Connection, world.ids.connection)
        table = await db.get(ConnectionTable, world.ids.table)
        table.refresh_state = {"load": {"windows": [], "failures": 0}}
        row = await runs.enqueue(db, connection_table_id=world.ids.table, connection_id=world.ids.connection,
                                 organization_id=str(connection.organization_id), trigger="schedule",
                                 attempt=attempt)
        await db.commit()
        run = SimpleNamespace(
            db=db, cq=table, run_id=str(row.id), job={"retry": True}, attempt=attempt, load={"windows": []},
            failure_recorded=False, timed_out=False, phase="loading", secrets=[], name=table.name,
            rows_read=0, rendered_query=None, note=lambda *a, **k: None, take_events=lambda: [],
            chunk_log=lambda: None)
        with patch.object(jobs, "arm_retry", lambda *a, **k: None):
            await world.service._record_failure(run, error, interrupted=interrupted)
    return int((await world.table()).refresh_state["load"]["failures"])


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_failure_that_will_be_retried_does_not_count_against_a_chunked_load(world):
    """Three counted failures discard every window already loaded. The
    attempts of one short outage are one failure, counted when they end."""
    dropped = ConnectionError("server closed the connection unexpectedly")
    assert await _fail_a_chunked_load(world, attempt=1, error=dropped) == 0
    assert await _fail_a_chunked_load(world, attempt=jobs.MAX_ATTEMPTS, error=dropped) == 1
    assert await _fail_a_chunked_load(world, attempt=1, error=RuntimeError("syntax error at or near FROM")) == 1


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_server_restart_never_counts_against_a_chunked_load(world):
    stopped = ConnectionError("The server stopped before this refresh could finish.")
    assert await _fail_a_chunked_load(world, attempt=jobs.MAX_ATTEMPTS, error=stopped, interrupted=True) == 0


# ── a caller who waits is told what happened to their refresh ────────────

@pytest.mark.db
@pytest.mark.asyncio
async def test_a_turn_left_to_another_server_is_not_an_error_and_not_a_stopped_run(world):
    with patch.object(CustomQueryService, "_decide", lambda self, run: "defer"), \
            patch.object(CustomQueryService, "_schedule_resume", lambda self, *a, **k: None):
        table = await _waited(world)
    assert table is not None
    assert await world.runs() == [], "nothing ran here and nobody stopped anything"


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_caller_waiting_through_someone_elses_edit_gets_the_new_tables_refresh(world):
    """Their run was discarded because another person changed the query
    under it. Nobody stopped it: they are answered by the run that follows."""
    world.source.hold()
    waiting = asyncio.create_task(_waited(world))
    await asyncio.to_thread(world.source.entered.wait, 10)
    async with async_session_maker() as db:
        await db.execute(update(ConnectionTable).where(ConnectionTable.id == world.ids.table)
                         .values(definition_sql=NARROWER))
        await db.commit()
    world.source.release.set()

    table = await asyncio.wait_for(waiting, 20)
    assert table.no_rows == 100 and table.last_refresh_status == "ok"
    old, new = await world.settled(2)
    assert old.status == "cancelled" and "discarded" in old.error
    assert new.status == "success" and new.row_count == 100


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
