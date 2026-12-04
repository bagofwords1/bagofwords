"""Per-worker live feed of a reader's dashboard run jobs (server-sent events).

Same pattern as report_activity_hub: one watcher task per uvicorn worker,
running only while someone is subscribed. Each tick it reads, in one indexed
query per subscribed (scope, reader), the jobs whose `updated_at` moved since
the last tick and pushes them to that subscriber's queue. The database is
the bus, so a job finished on worker 2 reaches a reader connected to worker
0, across replicas, on SQLite and PostgreSQL. The runner also wakes the hub
when a job of this worker changes, so a reader on the same worker does not
wait for the tick.

Every open stream also keeps its tab's jobs watched (dashboard_run_jobs
watchers): a stream that stays open is a tab that is still open.
"""
import asyncio
import contextlib
import logging
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)

TICK_SECONDS = 1.0
WATCH_EVERY_SECONDS = 5.0
QUEUE_MAXSIZE = 1024


class _Subscriber:
    __slots__ = ("queue", "scope_id", "user_id", "tab_id", "since", "last_watch")

    def __init__(self, scope_id: str, user_id: str, tab_id: str | None, since: datetime):
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_MAXSIZE)
        self.scope_id = scope_id
        self.user_id = user_id
        self.tab_id = tab_id
        self.since = since
        self.last_watch = 0.0


class RunJobHub:
    def __init__(self):
        self._subs: list[_Subscriber] = []
        self._task: asyncio.Task | None = None
        self._wake: asyncio.Event | None = None

    def subscribe(self, scope_id: str, user_id: str, tab_id: str | None) -> _Subscriber:
        # Look back a little: a change written while the stream connected is
        # sent rather than lost (the page also reads a snapshot on connect).
        sub = _Subscriber(str(scope_id), str(user_id), tab_id, datetime.utcnow() - timedelta(seconds=2))
        self._subs.append(sub)
        if self._task is None or self._task.done():
            self._wake = asyncio.Event()
            self._task = asyncio.create_task(self._run(), name="run-job-hub")
        return sub

    def unsubscribe(self, sub: _Subscriber) -> None:
        with contextlib.suppress(ValueError):
            self._subs.remove(sub)

    def wake(self) -> None:
        if self._wake is not None:
            self._wake.set()

    async def _run(self) -> None:
        try:
            while self._subs:
                try:
                    await self._tick()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception("run_job_hub tick failed")
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=TICK_SECONDS)
                except asyncio.TimeoutError:
                    pass
                self._wake.clear()
        finally:
            self._task = None

    async def _tick(self) -> None:
        import time

        from sqlalchemy import select
        from sqlalchemy.orm import lazyload

        from app.dependencies import async_session_maker
        from app.models.dashboard_run_job import DashboardRunJob
        from app.services import dashboard_run_jobs

        subs = list(self._subs)
        if not subs:
            return
        async with async_session_maker() as db:
            # One query for every subscription of this worker.
            keys = {(s.scope_id, s.user_id) for s in subs}
            floor = min(s.since for s in subs)
            from sqlalchemy import or_, and_
            rows = (await db.execute(
                select(DashboardRunJob).options(lazyload("*")).where(
                    DashboardRunJob.updated_at > floor,
                    or_(*[and_(DashboardRunJob.scope_id == sid, DashboardRunJob.user_id == uid) for sid, uid in keys]))
                .order_by(DashboardRunJob.updated_at)
            )).scalars().all()
            now_mono = time.monotonic()
            for sub in subs:
                mine = [r for r in rows if r.scope_id == sub.scope_id and r.user_id == sub.user_id
                        and r.updated_at > sub.since]
                for job in mine:
                    try:
                        sub.queue.put_nowait(dashboard_run_jobs.serialize(job))
                    except asyncio.QueueFull:
                        pass  # the page re-reads the snapshot on reconnect
                if mine:
                    sub.since = max(r.updated_at for r in mine)
                if sub.tab_id and now_mono - sub.last_watch >= WATCH_EVERY_SECONDS:
                    sub.last_watch = now_mono
                    await dashboard_run_jobs.heartbeat(db, scope_id=sub.scope_id, user_id=sub.user_id,
                                                       tab_id=sub.tab_id)


run_job_hub = RunJobHub()


def format_event(job: dict) -> str:
    import json

    return f"event: job\ndata: {json.dumps(job)}\n\n"
