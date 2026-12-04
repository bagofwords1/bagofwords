"""The run job queue's durability rules (app/services/dashboard_run_jobs.py).

Through the service's public surface (enqueue, sweep, stop, run_job, the
runner's drain), with the chart's own run (`_execute`, the job's unit of
work: a step against a data source) replaced by a stand-in:

- a worker that stopped mid-run: its lease runs out, the job is queued again;
  past max attempts it fails as interrupted; cancelled ones end cancelled;
- nobody watching for the grace period: the job is cancelled; a tab that
  did not queue it (a reload) keeps it watched with its heartbeat, and the
  live stream of a tab that went quiet is closed;
- the connection busy: back to the queue with a backoff, not an attempt;
- cancelled while running: the result is discarded, never written;
- a chart that loads another waits for it, and is cancelled with it;
- a refresh while running: one follow-up run after it ends;
- a newer filter value from the same tab replaces the queued older one.
"""
import asyncio
import contextlib
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.dependencies import async_session_maker
from app.models.dashboard_run_job import DashboardRunJob, DashboardRunJobWatcher
from app.services import dashboard_run_jobs as jobs
from app.services import run_job_guard

pytestmark = pytest.mark.db


def _run(coro):
    return asyncio.run(coro)


async def _people():
    from app.models.organization import Organization
    from app.models.user import User

    async with async_session_maker() as db:
        org = Organization(name=f"org-{uuid.uuid4().hex[:6]}")
        user = User(name="reader", email=f"r-{uuid.uuid4().hex[:6]}@example.com", hashed_password="x")
        db.add_all([org, user])
        await db.commit()
        return str(org.id), str(user.id)


async def _queue(org_id, user_id, steps, *, trigger="open", tab="tab-1", scope_id="scope-1", priority=None, **extra):
    targets = []
    for s in steps:
        t = s if isinstance(s, dict) else {"step_id": s}
        targets.append({**t, **extra})
    async with async_session_maker() as db:
        kw = {"priority": priority} if priority else {}
        return await jobs.enqueue(db, organization_id=org_id, artifact_id=None, scope="release",
                                  scope_id=scope_id, user_id=user_id, targets=targets, trigger=trigger,
                                  tab_id=tab, **kw)


async def _job(job_id) -> DashboardRunJob:
    async with async_session_maker() as db:
        return (await db.execute(select(DashboardRunJob).where(DashboardRunJob.id == job_id)
                                 .execution_options(populate_existing=True))).scalars().one()


async def _set(job_id, **values):
    async with async_session_maker() as db:
        await db.execute(update(DashboardRunJob).where(DashboardRunJob.id == job_id).values(**values))
        await db.commit()


async def _sweep():
    async with async_session_maker() as db:
        return await jobs.sweep(db)


async def _drain():
    return await jobs.runner.drain()


@pytest.fixture
def executed(monkeypatch):
    """The chart's run, replaced: records the step, then does `behaviour`."""
    calls = []
    behaviour = {}

    async def fake_execute(db, job):
        calls.append(job.step_id)
        action = behaviour.get(job.step_id)
        if action is not None:
            return await action(db, job)
        return {"result_status": "success", "reason": None, "executed_as": "viewer", "owner": False}

    monkeypatch.setattr(jobs, "_execute", fake_execute)
    return calls, behaviour


def test_a_lease_that_ran_out_is_queued_again_then_fails_as_interrupted():
    org, user = _run(_people())
    (job,) = _run(_queue(org, user, ["s1"]))["jobs"]
    past = datetime.utcnow() - timedelta(seconds=5)
    _run(_set(job["id"], status="running", lease_owner="gone-worker", lease_expires_at=past, attempts=1))
    assert _run(_sweep())["requeued"] == 1
    row = _run(_job(job["id"]))
    assert (row.status, row.lease_owner) == ("queued", None)

    _run(_set(job["id"], status="running", lease_owner="gone-worker", lease_expires_at=past, attempts=3))
    assert _run(_sweep())["failed"] == 1
    row = _run(_job(job["id"]))
    assert (row.status, row.error_code) == ("failed", "interrupted")


def test_a_cancelled_job_whose_worker_stopped_ends_cancelled():
    org, user = _run(_people())
    (job,) = _run(_queue(org, user, ["s1"]))["jobs"]
    past = datetime.utcnow() - timedelta(seconds=5)
    _run(_set(job["id"], status="running", lease_owner="gone", lease_expires_at=past, attempts=1,
              cancel_requested_at=past, cancel_reason="viewer_stop"))
    _run(_sweep())
    assert _run(_job(job["id"])).status == "cancelled"


def test_nobody_watching_cancels_after_the_grace_period():
    org, user = _run(_people())
    watched, quiet, background = (_run(_queue(org, user, [s], tab=f"tab-{s}"))["jobs"][0] for s in ("a", "b", "c"))
    _run(_set(background["id"], priority="background"))
    old = datetime.utcnow() - timedelta(seconds=jobs.UNWATCHED_GRACE_SECONDS + 5)
    for j in (watched, quiet, background):
        _run(_set(j["id"], queued_at=old))

    async def age_watcher(job_id):
        async with async_session_maker() as db:
            await db.execute(update(DashboardRunJobWatcher).where(DashboardRunJobWatcher.job_id == job_id)
                             .values(last_seen_at=old))
            await db.commit()

    _run(age_watcher(quiet["id"]))
    _run(age_watcher(background["id"]))
    assert _run(_sweep())["unwatched"] == 1
    assert _run(_job(quiet["id"])).status == "cancelled"
    assert _run(_job(quiet["id"])).cancel_reason == "unwatched"
    assert _run(_job(watched["id"])).status == "queued"
    assert _run(_job(background["id"])).status == "queued"  # nobody waits for pre-runs by design


def test_a_reloaded_tab_keeps_the_jobs_another_tab_queued_watched():
    # The tab that queued the job closed (its watcher went quiet); the page it
    # reloaded into has a new tab id and only sends heartbeats.
    org, user = _run(_people())
    (job,) = _run(_queue(org, user, ["s1"], tab="tab-old"))["jobs"]
    old = datetime.utcnow() - timedelta(seconds=jobs.UNWATCHED_GRACE_SECONDS + 5)
    _run(_set(job["id"], queued_at=old))

    async def go():
        async with async_session_maker() as db:
            await db.execute(update(DashboardRunJobWatcher).where(DashboardRunJobWatcher.job_id == job["id"])
                             .values(last_seen_at=old))
            await db.commit()
            adopted = await jobs.heartbeat(db, scope_id="scope-1", user_id=user, tab_id="tab-new")
            seen = await jobs.tab_last_seen(db, "tab-new")
        return adopted, seen

    adopted, seen = _run(go())
    assert adopted == 1 and seen is not None
    assert _run(_sweep())["unwatched"] == 0
    assert _run(_job(job["id"])).status == "queued"


def test_the_live_stream_of_a_tab_that_went_quiet_is_closed():
    # Behind the app's middleware a closed connection is never reported to the
    # route, so the hub closes a subscription its tab stopped answering.
    from app.streaming.run_job_hub import RunJobHub

    org, user = _run(_people())
    _run(_queue(org, user, ["s1"], tab="tab-live"))
    _run(_queue(org, user, ["s2"], tab="tab-gone"))
    old = datetime.utcnow() - timedelta(seconds=jobs.UNWATCHED_GRACE_SECONDS + 5)

    async def go():
        async with async_session_maker() as db:
            await db.execute(update(DashboardRunJobWatcher).where(DashboardRunJobWatcher.tab_id == "tab-gone")
                             .values(last_seen_at=old))
            await db.commit()
        hub = RunJobHub()
        live = hub.subscribe("scope-1", user, "tab-live")
        gone = hub.subscribe("scope-1", user, "tab-gone")
        nobody = hub.subscribe("scope-1", user, None)
        for sub in (live, gone, nobody):
            sub.opened_at = old  # past the moment a new stream is given to send its first heartbeat
        await hub._tick()
        if hub._task:
            hub._task.cancel()
        return live, gone, nobody, hub

    live, gone, nobody, hub = _run(go())
    assert not live.closed and gone.closed and nobody.closed
    assert hub._subs == [live]
    sent = [gone.queue.get_nowait() for _ in range(gone.queue.qsize())]
    assert sent and sent[-1] is None  # what ends its generator


def test_a_busy_connection_queues_the_job_again_with_a_backoff(executed, monkeypatch):
    calls, behaviour = executed
    org, user = _run(_people())
    (job,) = _run(_queue(org, user, ["s1"]))["jobs"]

    async def busy(db, j):
        raise run_job_guard.RunDiscarded()

    async def counts(job_id):
        return {"busy": 1}

    behaviour["s1"] = busy
    monkeypatch.setattr(jobs, "_query_rows_by_status", counts)
    _run(_drain())
    row = _run(_job(job["id"]))
    assert row.status == "queued" and row.attempts == 0
    assert row.not_before is not None and row.not_before > datetime.utcnow()
    assert calls == ["s1"]
    _run(_drain())  # not before the backoff
    assert calls == ["s1"]


def test_a_job_cancelled_while_running_writes_nothing(executed):
    calls, behaviour = executed
    org, user = _run(_people())
    (job,) = _run(_queue(org, user, ["s1"]))["jobs"]
    written = []

    async def cancelled_midway(db, j):
        await _set(j.id, cancel_requested_at=datetime.utcnow(), cancel_reason="viewer_stop")
        await run_job_guard.check("success")  # where a result would be written
        written.append(j.step_id)
        return {"result_status": "success"}

    behaviour["s1"] = cancelled_midway
    _run(_drain())
    row = _run(_job(job["id"]))
    assert (row.status, row.cancel_reason, row.result_status) == ("cancelled", "viewer_stop", None)
    assert written == []


def test_a_running_job_cancelled_for_a_closed_tab_keeps_that_reason(executed):
    # The run is stopped the moment the cancel is asked; it reads why from its
    # own session, so the reason must already be committed (it read as the
    # reader's Stop before).
    _, behaviour = executed
    org, user = _run(_people())
    (job,) = _run(_queue(org, user, ["s1"]))["jobs"]

    async def slow(db, j):
        await asyncio.sleep(30)
        return {"result_status": "success"}

    behaviour["s1"] = slow

    async def go():
        async with async_session_maker() as db:
            assert await jobs._claim(db, job["id"])
        runner = jobs.runner
        loop, runner._loop = runner._loop, asyncio.get_running_loop()
        task = asyncio.create_task(jobs.run_job(job["id"]))
        runner._running[job["id"]] = (task, jobs.PRIORITY_INTERACTIVE)
        try:
            await asyncio.sleep(0.2)
            async with async_session_maker() as db:
                assert await jobs.request_cancel(db, await db.get(DashboardRunJob, job["id"]), "unwatched")
                await asyncio.sleep(0.3)  # the sweep goes on to other jobs before it commits
                await db.commit()
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=10)
        finally:
            runner._running.pop(job["id"], None)
            runner._loop = loop

    _run(go())
    row = _run(_job(job["id"]))
    assert (row.status, row.cancel_reason) == ("cancelled", "unwatched")


def test_a_job_stopped_on_another_worker_ends_at_once_not_when_its_lease_runs_out(executed, monkeypatch):
    # Stop is served by any worker; the job's own worker learns it from the
    # database on its next tick, every tick. Cancelling its run again while
    # the stopped run was still writing its end lost that write: the job
    # then sat "running" until its lease ran out (measured: 31 s on Power BI).
    _, behaviour = executed
    org, user = _run(_people())
    (job,) = _run(_queue(org, user, ["s1"]))["jobs"]

    async def slow(db, j):
        await asyncio.sleep(30)
        return {"result_status": "success"}

    behaviour["s1"] = slow
    real = jobs._cancel_requested

    async def slow_read(job_id):  # a database busy with the other worker's writes
        await asyncio.sleep(0.3)
        return await real(job_id)

    monkeypatch.setattr(jobs, "_cancel_requested", slow_read)

    async def go():
        async with async_session_maker() as db:
            assert await jobs._claim(db, job["id"])
        runner = jobs.runner
        loop, runner._loop = runner._loop, asyncio.get_running_loop()
        task = asyncio.create_task(jobs.run_job(job["id"]))
        runner._running[job["id"]] = (task, jobs.PRIORITY_INTERACTIVE)
        try:
            await asyncio.sleep(0.2)
            await _set(job["id"], cancel_requested_at=datetime.utcnow(), cancel_reason="viewer_stop")
            for _ in range(20):  # the owner's ticks
                async with async_session_maker() as db:
                    await runner._heartbeat(db)
                await asyncio.sleep(0.05)
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=10)
            await asyncio.sleep(0.5)
        finally:
            runner._running.pop(job["id"], None)
            runner._loop = loop

    _run(go())
    row = _run(_job(job["id"]))
    assert (row.status, row.cancel_reason) == ("cancelled", "viewer_stop")


def test_free_slots_go_to_the_reader_with_the_fewest_charts_running(executed):
    # Two readers open the same slow dashboard a moment apart: the second
    # must not wait for all of the first one's charts.
    org, first = _run(_people())
    _, second = _run(_people())
    a = _run(_queue(org, first, [f"a{i}" for i in range(9)]))["jobs"]
    b = _run(_queue(org, second, [f"b{i}" for i in range(9)], tab="tab-2"))["jobs"]
    for i, j in enumerate(a + b):  # in queue order: all of the first reader's charts first
        _run(_set(j["id"], queued_at=datetime.utcnow() - timedelta(seconds=100 - i)))

    async def pick(limit):
        async with async_session_maker() as db:
            return [str(j.user_id) for j in await jobs._claimable(db, jobs.PRIORITY_INTERACTIVE, limit)]

    assert sorted(_run(pick(4))) == sorted([first, first, second, second])
    # The first reader already runs 3: the next slots go to the second.
    for j in a[:3]:
        _run(_set(j["id"], status="running"))
    assert _run(pick(3)) == [second, second, second]


def test_a_chart_that_loads_another_waits_for_it_and_is_cancelled_with_it(executed):
    calls, _ = executed
    org, user = _run(_people())
    out = _run(_queue(org, user, [{"step_id": "base"}, {"step_id": "derived", "depends_on": ["base"]}]))
    base, derived = out["jobs"]
    assert derived["id"] != base["id"]
    _run(_set(derived["id"], queued_at=datetime.utcnow() - timedelta(seconds=10)))  # older, still waits
    _run(_drain())
    assert calls == ["base", "derived"]

    out = _run(_queue(org, user, [{"step_id": "base"}, {"step_id": "derived", "depends_on": ["base"]}],
                      scope_id="scope-2"))
    base, derived = out["jobs"]

    async def stop():
        async with async_session_maker() as db:
            return await jobs.stop(db, scope_id="scope-2", user_id=user, by_user_id=user)

    _run(stop())
    assert _run(_job(derived["id"])).status == "cancelled"


def test_a_refresh_while_running_runs_once_more_after(executed):
    calls, behaviour = executed
    org, user = _run(_people())
    (job,) = _run(_queue(org, user, ["s1"]))["jobs"]
    started = datetime.utcnow() - timedelta(seconds=30)
    _run(_set(job["id"], status="running", started_at=started, lease_owner=jobs._worker(),
              lease_expires_at=datetime.utcnow() + timedelta(seconds=30)))
    again = _run(_queue(org, user, [{"step_id": "s1", "floor": datetime.utcnow()}], trigger="refresh"))
    assert [j["id"] for j in again["jobs"]] == [job["id"]]
    assert _run(_job(job["id"])).rerun_after is True
    # Ten more clicks: still that one job, one follow-up.
    for _ in range(10):
        _run(_queue(org, user, [{"step_id": "s1", "floor": datetime.utcnow()}], trigger="refresh"))
    _run(jobs.run_job(job["id"]))
    open_jobs = _run(_open("s1", user))
    assert len(open_jobs) == 1 and open_jobs[0].trigger == "follow_up"


async def _open(step_id, user_id):
    async with async_session_maker() as db:
        return (await db.execute(select(DashboardRunJob).where(
            DashboardRunJob.step_id == step_id, DashboardRunJob.user_id == user_id,
            DashboardRunJob.status.in_(("queued", "running"))))).scalars().all()


def test_a_newer_filter_value_replaces_the_older_one_from_the_same_tab():
    org, user = _run(_people())
    (old,) = _run(_queue(org, user, ["s1"], trigger="filter", params_fingerprint="fp-a"))["jobs"]
    (kept_elsewhere,) = _run(_queue(org, user, ["s2"], trigger="filter", params_fingerprint="fp-a",
                                    tab="tab-1"))["jobs"]
    _run(_queue(org, user, ["s2"], trigger="filter", params_fingerprint="fp-a", tab="tab-2"))  # another tab
    _run(_queue(org, user, ["s1"], trigger="filter", params_fingerprint="fp-b"))
    _run(_queue(org, user, ["s2"], trigger="filter", params_fingerprint="fp-b"))
    old_row = _run(_job(old["id"]))
    assert (old_row.status, old_row.cancel_reason) == ("superseded", "superseded_filter")
    assert _run(_job(kept_elsewhere["id"])).status == "queued"  # tab-2 still wants fp-a


def test_the_same_work_is_one_open_job():
    org, user = _run(_people())
    first = _run(_queue(org, user, ["s1"], tab="a"))["jobs"][0]
    second = _run(_queue(org, user, ["s1"], tab="b"))["jobs"][0]
    assert first["id"] == second["id"]
    assert len(_run(_open("s1", user))) == 1
