"""The scheduler keeps running after a job-store write fails.

APScheduler 3.x lets an exception from ``jobstore.update_job`` escape
``wakeup()``; the timer is then never re-armed and every scheduled job in the
process stops silently. Seen live as SQLite "database is locked" under write
contention (docs/feedback-loops/audit-log-streams.md). The job store boundary is
the only thing stubbed; the scheduler runs for real on the test's event loop.
"""
from __future__ import annotations

import asyncio
import sqlite3
import time
from datetime import datetime, timezone

import pytest
from apscheduler.job import Job
from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError

from app.core import scheduler as scheduler_module
from app.core.scheduler import ResilientAsyncIOScheduler, RetryingJobStore


class _FlakyStore(MemoryJobStore):
    def __init__(self, failures: int):
        super().__init__()
        self.failures = failures

    def update_job(self, job):
        if self.failures:
            self.failures -= 1
            raise RuntimeError("database is locked")
        return super().update_job(job)


async def _runs_after_a_store_failure(scheduler_cls) -> int:
    runs = []
    store = _FlakyStore(failures=1)
    sched = scheduler_cls(jobstores={"default": store}, jobstore_retry_interval=0.2)
    sched.add_job(lambda: runs.append(time.monotonic()), "interval", seconds=0.1, id="tick",
                  max_instances=1, coalesce=True, misfire_grace_time=5)
    sched.start()
    try:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and len(runs) < 4:
            await asyncio.sleep(0.05)
    finally:
        sched.shutdown(wait=False)
    return len(runs)


@pytest.mark.asyncio
async def test_scheduler_keeps_firing_after_a_failed_job_store_update():
    assert await _runs_after_a_store_failure(ResilientAsyncIOScheduler) >= 4


@pytest.mark.asyncio
async def test_plain_apscheduler_stops_after_the_same_failure():
    # Documents the upstream behaviour the subclass exists for; if APScheduler
    # starts guarding update_job itself, this flips and the subclass can go.
    assert await _runs_after_a_store_failure(AsyncIOScheduler) <= 1


# ── a locked SQLite job store ────────────────────────────────────────────────

def _noop():
    pass


@pytest.fixture
def locked_store(tmp_path):
    """A job store with one job, on a SQLite file another connection has locked.
    Yields (store, job, release)."""
    url = f"sqlite:///{tmp_path / 'jobs.db'}"
    engine = create_engine(url, connect_args={"timeout": 0})
    store = RetryingJobStore(engine=engine)
    sched = AsyncIOScheduler(jobstores={"default": store}, timezone="UTC")
    store.start(sched, "default")
    job = Job(sched, id="kept", func=_noop, args=(), kwargs={}, trigger=IntervalTrigger(hours=1, timezone="UTC"),
              executor="default", misfire_grace_time=1, coalesce=True, max_instances=1,
              next_run_time=datetime.now(timezone.utc))
    store.add_job(job)
    other = sqlite3.connect(tmp_path / "jobs.db", isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    yield store, job, lambda: other.in_transaction and other.execute("ROLLBACK")
    other.close()
    engine.dispose()


def test_job_is_removed_once_a_brief_lock_clears(locked_store, monkeypatch):
    store, job, release = locked_store
    # The clock is the boundary: the other writer finishes while we wait.
    monkeypatch.setattr(scheduler_module.time, "sleep", lambda _s: release())
    store.remove_job(job.id)
    assert store.lookup_job(job.id) is None


def test_a_lock_that_stays_is_reported(locked_store, monkeypatch):
    store, job, release = locked_store
    waits = []
    monkeypatch.setattr(scheduler_module.time, "sleep", waits.append)
    with pytest.raises(OperationalError):
        store.remove_job(job.id)
    assert 0 < len(waits) < 20
    release()
    assert store.lookup_job(job.id) is not None


@pytest.mark.asyncio
async def test_a_job_write_never_waits_on_the_event_loop(locked_store, monkeypatch):
    store, job, _release = locked_store
    waits = []
    monkeypatch.setattr(scheduler_module.time, "sleep", waits.append)
    with pytest.raises(OperationalError):
        store.remove_job(job.id)
    assert waits == []
