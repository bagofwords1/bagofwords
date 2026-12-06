"""Per-tile, durable chart runs for dashboard readers.

Opening or refreshing a dashboard used to run every chart in one blocking
request: one slow chart held up all the others, and a closed tab, a dropped
connection or a restarted worker lost the charts not run yet. Here each
(reader, chart, filter values) is a row in `dashboard_run_jobs`
(app/models/dashboard_run_job.py), run by a runner in every backend worker;
the page follows the rows (GET snapshot + server-sent events, polling as the
fallback) and shows each chart as soon as its own run ends.

Rules (docs/feedback-loops/2026-12-04-dashboard-per-tile-loading.md):

- Single flight: one open job per (step, reader, filter values). A reload, a
  second tab or a Refresh joins the open job; it never starts a second one.
- Refresh while a chart runs: one follow-up run at most, and only when the
  data changed after the running one started.
- Refresh cooldown: a chart that finished less than the cooldown ago is not
  run again by Refresh.
- Per-reader cap on open jobs across dashboards.
- Watchers: the tabs waiting for a job. A job nobody watched for
  UNWATCHED_GRACE_SECONDS is cancelled (a closed tab); a newer filter value
  removes the asking tab from the older value's job and stops it when
  nobody else waits for it and the connection can stop it.
- Stop: the reader's open jobs on the dashboard are cancelled; finished
  charts keep their results. A cancelled job never writes a result
  (run_job_guard).
- Connection busy: the job goes back to the queue with a back-off, and the
  reader keeps their previous values meanwhile.
- A worker that stops mid-run: its leases run out and the sweep queues the
  job again (up to max_attempts).

Every state change is logged (logger "app.dashboard_run_jobs"), and every
query a job sends is recorded in `query_executions` with its run_job_id.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, Iterable

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.orm import lazyload

from app.models.dashboard_run_job import (
    OPEN_STATUSES,
    PRIORITY_BACKGROUND,
    PRIORITY_INTERACTIVE,
    SCOPE_RELEASE,
    SCOPE_REPORT,
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_QUEUED,
    STATUS_RUNNING,
    STATUS_SUCCEEDED,
    STATUS_SUPERSEDED,
    TERMINAL_STATUSES,
    TRIGGER_FILTER,
    TRIGGER_FOLLOW_UP,
    TRIGGER_REFRESH,
    DashboardRunJob,
    DashboardRunJobWatcher,
)

logger = logging.getLogger("app.dashboard_run_jobs")

LEASE_SECONDS = 30
HEARTBEAT_SECONDS = 2.0
TICK_SECONDS = 1.0
# Readers' queued jobs looked at per claim (each reader's oldest few).
MAX_CLAIM_CANDIDATES = 400
UNWATCHED_GRACE_SECONDS = 30
BUSY_BACKOFF_SECONDS = (2, 5, 10, 20, 30)
DEFAULT_REFRESH_COOLDOWN_SECONDS = 60
DEFAULT_MAX_OPEN_JOBS_PER_USER = 50
ERROR_LIMIT = 2000
# A pre-run (Plan 2) waits for its jobs permanently.
PRERUN_TAB = "prerun"


def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name) or default)
        return value if value > 0 else default
    except ValueError:
        return default


def interactive_slots() -> int:
    """Jobs one worker runs at once for readers who are waiting. Leaves the
    rest of the execution threads (8 per worker) to chat and agents."""
    return _env_int("BOW_RUN_JOB_INTERACTIVE_SLOTS", 4)


def background_slots() -> int:
    return _env_int("BOW_RUN_JOB_BACKGROUND_SLOTS", 2)


def inline_mode() -> bool:
    """Run jobs inside the request that queued them (tests). The rows,
    watchers, guards and history are the same; only the runner is skipped."""
    return (os.environ.get("BOW_RUN_JOBS_INLINE") or "").lower() in ("1", "true", "yes")


class TooManyOpenJobs(Exception):
    def __init__(self, retry_after: int, limit: int):
        super().__init__(f"Too many chart updates in progress (limit {limit})")
        self.retry_after = retry_after
        self.limit = limit


def _now() -> datetime:
    return datetime.utcnow()


def _worker() -> str:
    from app.data_sources.query_executions import worker_id

    return worker_id()


def _log(event: str, job: Any, **fields: Any) -> None:
    parts = [f"run_job.{event}", f"job={getattr(job, 'id', job)}"]
    for key in ("scope", "scope_id", "step_id", "user_id", "trigger", "status"):
        value = getattr(job, key, None)
        if value is not None and key not in fields:
            parts.append(f"{key}={value}")
    parts += [f"{k}={v}" for k, v in fields.items() if v is not None]
    logger.info(" ".join(parts))


# ── settings ─────────────────────────────────────────────────────────────

async def _org_setting(db, organization_id: str, key: str, default: int) -> int:
    try:
        from app.models.organization import Organization

        org = await db.get(Organization, str(organization_id))
        settings = await org.get_settings(db) if org else None
        cfg = settings.get_config(key) if settings else None
        value = getattr(cfg, "value", cfg)
        if isinstance(value, (int, float)) and value > 0:
            return int(value)
    except Exception:
        pass
    return default


# ── serialization ────────────────────────────────────────────────────────

def serialize(job: DashboardRunJob) -> dict:
    return {
        "id": str(job.id),
        "scope": job.scope,
        "scope_id": str(job.scope_id),
        "step_id": str(job.step_id),
        "user_id": str(job.user_id),
        "executed_as": job.executed_as,
        "query_id": str(job.query_id) if job.query_id else None,
        "params_fingerprint": job.params_fingerprint or "",
        "status": job.status,
        "trigger": job.trigger,
        "priority": job.priority,
        "result_status": job.result_status,
        "error_code": job.error_code,
        "error": job.error,
        "cancel_reason": job.cancel_reason,
        "rows": job.rows,
        "attempts": job.attempts,
        "rerun_after": bool(job.rerun_after),
        "queued_at": job.queued_at.isoformat() if job.queued_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
    }


# ── watchers ─────────────────────────────────────────────────────────────

def _insert(db, model):
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    return insert(model)


async def watch(db, job_id: str, tab_id: str | None) -> None:
    if not tab_id:
        return
    import uuid

    now = _now()
    stmt = _insert(db, DashboardRunJobWatcher).values(
        id=str(uuid.uuid4()), job_id=str(job_id), tab_id=str(tab_id)[:64], last_seen_at=now,
        created_at=now, updated_at=now)
    stmt = stmt.on_conflict_do_update(index_elements=["job_id", "tab_id"],
                                      set_={"last_seen_at": now, "updated_at": now})
    await db.execute(stmt)


async def heartbeat(db, *, scope_id: str, user_id: str, tab_id: str | None) -> int:
    """The tab is still open: every open job of this reader on this scope is
    still wanted, and this tab watches it. A tab that did not queue a job
    (a reload, a second tab) adopts it here, so closing the tab that queued
    it does not cancel what another open tab still shows. Returns how many."""
    if not tab_id:
        return 0
    open_ids = (await db.execute(select(DashboardRunJob.id).where(
        DashboardRunJob.scope_id == str(scope_id), DashboardRunJob.user_id == str(user_id),
        DashboardRunJob.status.in_(OPEN_STATUSES)))).scalars().all()
    for job_id in open_ids:
        await watch(db, job_id, tab_id)
    await db.commit()
    return len(open_ids)


async def tab_last_seen(db, tab_id: str) -> datetime | None:
    """When this tab last said it was open (its heartbeat), if ever."""
    return (await db.execute(select(func.max(DashboardRunJobWatcher.last_seen_at)).where(
        DashboardRunJobWatcher.tab_id == str(tab_id)[:64]))).scalar()


async def _live_watchers(db, job_id: str, *, excluding_tab: str | None = None) -> int:
    floor = _now() - timedelta(seconds=UNWATCHED_GRACE_SECONDS)
    stmt = select(func.count(DashboardRunJobWatcher.id)).where(
        DashboardRunJobWatcher.job_id == str(job_id),
        or_(DashboardRunJobWatcher.last_seen_at >= floor, DashboardRunJobWatcher.tab_id == PRERUN_TAB))
    if excluding_tab:
        stmt = stmt.where(DashboardRunJobWatcher.tab_id != str(excluding_tab)[:64])
    return int((await db.execute(stmt)).scalar() or 0)


# ── enqueue ──────────────────────────────────────────────────────────────

async def _open_job(db, step_id: str, user_id: str, fingerprint: str) -> DashboardRunJob | None:
    return (await db.execute(
        select(DashboardRunJob).options(lazyload("*")).where(
            DashboardRunJob.step_id == str(step_id), DashboardRunJob.user_id == str(user_id),
            DashboardRunJob.params_fingerprint == (fingerprint or ""),
            DashboardRunJob.status.in_(OPEN_STATUSES))
        .execution_options(populate_existing=True)
    )).scalars().first()


async def enqueue(db, *, organization_id: str, artifact_id: str | None, scope: str, scope_id: str,
                  user_id: str, targets: list[dict], trigger: str, tab_id: str | None,
                  priority: str = PRIORITY_INTERACTIVE, prerun_id: str | None = None) -> dict:
    """Queue `targets` for one reader; join open jobs for the same work.

    Each target: {step_id, query_id?, depends_on: [step_id], params_fingerprint?,
    request_params?, floor?: datetime (when the chart's data last changed)}.
    Returns {"jobs": [...], "skipped": [{step_id, reason, retry_after}]}.
    Raises TooManyOpenJobs when the reader is over the cap."""
    import uuid

    now = _now()
    cooldown = await _org_setting(db, organization_id, "dashboard_refresh_cooldown_seconds",
                                  DEFAULT_REFRESH_COOLDOWN_SECONDS)
    cap = await _org_setting(db, organization_id, "max_open_dashboard_jobs_per_user",
                             DEFAULT_MAX_OPEN_JOBS_PER_USER)
    open_count = int((await db.execute(
        select(func.count(DashboardRunJob.id)).where(
            DashboardRunJob.user_id == str(user_id), DashboardRunJob.status.in_(OPEN_STATUSES))
    )).scalar() or 0)

    jobs: list[DashboardRunJob] = []
    skipped: list[dict] = []
    job_for_step: dict[str, str] = {}
    created: list[DashboardRunJob] = []
    for target in targets:
        step_id = str(target["step_id"])
        fingerprint = target.get("params_fingerprint") or ""
        existing = await _open_job(db, step_id, user_id, fingerprint)
        if existing is not None:
            await watch(db, existing.id, tab_id)
            if (priority == PRIORITY_INTERACTIVE and existing.priority != PRIORITY_INTERACTIVE
                    and existing.status == STATUS_QUEUED):
                # The reader opened it while the schedule's run of this chart
                # still waits: it is theirs now, ahead of the background queue.
                existing.priority = PRIORITY_INTERACTIVE
                _log("promoted", existing)
            floor = target.get("floor")
            if (trigger == TRIGGER_REFRESH and existing.status == STATUS_RUNNING and not existing.rerun_after
                    and floor is not None and existing.started_at is not None and floor > existing.started_at):
                existing.rerun_after = True
                _log("follow_up_requested", existing)
            jobs.append(existing)
            job_for_step[step_id] = str(existing.id)
            continue
        if trigger == TRIGGER_REFRESH and cooldown:
            last = (await db.execute(
                select(DashboardRunJob.finished_at).where(
                    DashboardRunJob.step_id == step_id, DashboardRunJob.user_id == str(user_id),
                    DashboardRunJob.params_fingerprint == fingerprint,
                    DashboardRunJob.status == STATUS_SUCCEEDED)
                .order_by(DashboardRunJob.finished_at.desc()).limit(1)
            )).scalar()
            if last is not None and last > now - timedelta(seconds=cooldown):
                retry_after = max(1, int((last + timedelta(seconds=cooldown) - now).total_seconds()))
                skipped.append({"step_id": step_id, "reason": "cooldown", "retry_after": retry_after})
                continue
        if open_count >= cap:
            await db.rollback()
            raise TooManyOpenJobs(retry_after=10, limit=cap)
        depends = [job_for_step[str(d)] for d in (target.get("depends_on") or []) if str(d) in job_for_step]
        job_id = str(uuid.uuid4())
        values = dict(
            id=job_id, organization_id=str(organization_id), artifact_id=str(artifact_id) if artifact_id else None,
            scope=scope, scope_id=str(scope_id), step_id=step_id,
            query_id=str(target["query_id"]) if target.get("query_id") else None,
            user_id=str(user_id), params_fingerprint=fingerprint,
            trigger=trigger, priority=priority, status=STATUS_QUEUED, depends_on=depends or None,
            rerun_after=False, attempts=0, max_attempts=3, requested_by_tab=str(tab_id)[:64] if tab_id else None,
            prerun_id=str(prerun_id) if prerun_id else None,
            queued_at=now, created_at=now, updated_at=now,
        )
        stmt = _insert(db, DashboardRunJob).values(**values).on_conflict_do_nothing(
            index_elements=["step_id", "user_id", "params_fingerprint"],
            index_where=text("status IN ('queued', 'running')"))
        result = await db.execute(stmt)
        job = await _open_job(db, step_id, user_id, fingerprint)
        if job is None:  # finished between the insert and the read: nothing to wait for
            continue
        if result.rowcount and str(job.id) == job_id:
            if target.get("request_params") is not None:
                job.request_params = target.get("request_params")
            open_count += 1
            created.append(job)
        await watch(db, job.id, tab_id)
        jobs.append(job)
        job_for_step[step_id] = str(job.id)

    if trigger == TRIGGER_FILTER and tab_id:
        for job in list(created) + [j for j in jobs if j not in created]:
            await _supersede_older_values(db, job, tab_id)
    await db.commit()
    for job in created:
        _log("queued", job, depends_on=len(job.depends_on or []) or None)
    if created:
        runner.wake()
    return {"jobs": [serialize(j) for j in jobs], "skipped": skipped}


async def _supersede_older_values(db, job: DashboardRunJob, tab_id: str) -> None:
    """A newer filter value for the chart, from this tab: the older values'
    jobs this tab asked for are not wanted by it any more."""
    older = (await db.execute(
        select(DashboardRunJob).options(lazyload("*")).where(
            DashboardRunJob.step_id == job.step_id, DashboardRunJob.user_id == job.user_id,
            DashboardRunJob.params_fingerprint != job.params_fingerprint,
            DashboardRunJob.status.in_(OPEN_STATUSES))
    )).scalars().all()
    for other in older:
        await db.execute(DashboardRunJobWatcher.__table__.delete().where(
            DashboardRunJobWatcher.job_id == other.id, DashboardRunJobWatcher.tab_id == str(tab_id)[:64]))
        if await _live_watchers(db, other.id):
            continue  # another tab (or a pre-run) still waits for that value
        if other.status == STATUS_QUEUED:
            await _finish_queued(db, other, STATUS_SUPERSEDED, "superseded_filter")
        else:
            # Running: stopped only where the connection can stop it;
            # otherwise it finishes and its result is kept for that value.
            await request_cancel(db, other, "superseded_filter", only_if_killable=True)


# ── cancel ───────────────────────────────────────────────────────────────

async def _finish_queued(db, job: DashboardRunJob, status: str, reason: str, by_user_id: str | None = None) -> bool:
    now = _now()
    result = await db.execute(
        update(DashboardRunJob).where(DashboardRunJob.id == job.id, DashboardRunJob.status == STATUS_QUEUED)
        .values(status=status, cancel_reason=reason, cancelled_by_user_id=by_user_id, finished_at=now,
                updated_at=now)
        .execution_options(synchronize_session=False))
    if result.rowcount:
        _log("cancelled", job, reason=reason, status=status)
        await _cancel_dependents(db, job.id, reason="dependency_cancelled")
        return True
    return False


async def _cancel_dependents(db, job_id: str, *, reason: str) -> None:
    """Queued jobs that load this one's step: they cannot run without it.
    Only the same reader's jobs on the same dashboard can depend on it."""
    owner = (await db.execute(select(DashboardRunJob.scope_id, DashboardRunJob.user_id)
                              .where(DashboardRunJob.id == str(job_id)))).first()
    if owner is None:
        return
    rows = (await db.execute(
        select(DashboardRunJob).options(lazyload("*")).where(
            DashboardRunJob.scope_id == owner[0], DashboardRunJob.user_id == owner[1],
            DashboardRunJob.status == STATUS_QUEUED, DashboardRunJob.depends_on.isnot(None))
    )).scalars().all()
    for dep in rows:
        if str(job_id) in [str(x) for x in (dep.depends_on or [])]:
            await _finish_queued(db, dep, STATUS_CANCELLED, reason)


async def _job_queries_killable(db, job_id: str) -> bool:
    from app.models.query_execution import QueryExecution

    rows = (await db.execute(
        select(QueryExecution.killable, QueryExecution.status).where(
            QueryExecution.run_job_id == str(job_id), QueryExecution.status.in_(("queued", "running")))
    )).all()
    return all(bool(k) or s == "queued" for k, s in rows)


async def _kill_job_queries(db, job_id: str, by_user_id: str | None) -> int:
    """Ask the source to stop the job's live queries (the connection admin's
    kill, app/services/query_execution_service.kill_query, without the
    permission check: the job's own reader or the system stops its own)."""
    from app.data_sources import query_executions
    from app.models.query_execution import QueryExecution

    now = _now()
    live = (await db.execute(
        select(QueryExecution.id, QueryExecution.killable, QueryExecution.status).where(
            QueryExecution.run_job_id == str(job_id), QueryExecution.status.in_(("queued", "running")),
            QueryExecution.kill_requested_at.is_(None))
    )).all()
    killed = 0
    for qid, killable, status in live:
        if not killable and status != "queued":
            continue
        await db.execute(update(QueryExecution).where(
            QueryExecution.id == qid, QueryExecution.kill_requested_at.is_(None),
            QueryExecution.status.in_(("queued", "running")))
            .values(kill_requested_at=now, killed_by_user_id=by_user_id, updated_at=now)
            .execution_options(synchronize_session=False))
        query_executions.request_kill_local(str(qid))
        killed += 1
    return killed


async def request_cancel(db, job: DashboardRunJob, reason: str, *, by_user_id: str | None = None,
                         only_if_killable: bool = False) -> bool:
    """Cancel one job. Queued: never starts. Running: its queries are stopped
    at the source where the connection can stop them, the runner stops
    waiting at once, and the result -- if the source still returns one -- is
    discarded. Returns whether the job was cancelled."""
    if job.status == STATUS_QUEUED:
        return await _finish_queued(db, job, STATUS_CANCELLED, reason, by_user_id)
    if job.status != STATUS_RUNNING or job.cancel_requested_at is not None:
        return False
    if only_if_killable and not await _job_queries_killable(db, job.id):
        _log("cancel_declined", job, reason=reason, why="connection_cannot_stop")
        return False
    now = _now()
    await db.execute(update(DashboardRunJob).where(DashboardRunJob.id == job.id,
                                                   DashboardRunJob.status == STATUS_RUNNING)
                     .values(cancel_requested_at=now, cancel_reason=reason, cancelled_by_user_id=by_user_id,
                             updated_at=now)
                     .execution_options(synchronize_session=False))
    killed = await _kill_job_queries(db, job.id, by_user_id)
    # Committed before the run is stopped: the stopped run reads why from its
    # own session (a closed tab must not read as the reader's Stop).
    await db.commit()
    _log("cancel_requested", job, reason=reason, queries_stopped=killed)
    runner.cancel_local(str(job.id))
    await _cancel_dependents(db, job.id, reason="dependency_cancelled")
    return True


async def stop(db, *, scope_id: str, user_id: str, by_user_id: str | None = None) -> dict:
    """The reader's Stop: every open job of theirs on this dashboard."""
    jobs = (await db.execute(
        select(DashboardRunJob).options(lazyload("*")).where(
            DashboardRunJob.scope_id == str(scope_id), DashboardRunJob.user_id == str(user_id),
            DashboardRunJob.status.in_(OPEN_STATUSES),
            DashboardRunJob.priority == PRIORITY_INTERACTIVE)
        .order_by(DashboardRunJob.queued_at)
    )).scalars().all()
    stopped = 0
    for job in jobs:
        if await request_cancel(db, job, "viewer_stop", by_user_id=by_user_id or str(user_id)):
            stopped += 1
    await db.commit()
    return {"stopped": stopped}


# ── read ─────────────────────────────────────────────────────────────────

async def snapshot(db, *, scope_id: str, user_id: str, since: datetime | None = None) -> list[dict]:
    """The reader's jobs on this scope the page needs: every open one, and
    the newest ended one per (chart, filter values) of the last day."""
    floor = _now() - timedelta(days=1)
    stmt = select(DashboardRunJob).options(lazyload("*")).where(
        DashboardRunJob.scope_id == str(scope_id), DashboardRunJob.user_id == str(user_id),
        or_(DashboardRunJob.status.in_(OPEN_STATUSES), DashboardRunJob.queued_at >= floor))
    if since is not None:
        stmt = stmt.where(DashboardRunJob.updated_at > since)
    rows = (await db.execute(stmt.order_by(DashboardRunJob.queued_at.desc()))).scalars().all()
    seen: set[tuple] = set()
    out: list[dict] = []
    for job in rows:
        key = (job.step_id, job.params_fingerprint)
        if job.status not in OPEN_STATUSES and key in seen:
            continue
        seen.add(key)
        out.append(serialize(job))
    return out


async def history(db, *, artifact_id: str | None = None, scope_id: str | None = None,
                  user_id: str | None = None, limit: int = 100, before: datetime | None = None) -> list[dict]:
    """Ended and open jobs, newest first, with who ran them and the queries
    each sent (query_executions)."""
    from app.models.query_execution import QueryExecution
    from app.models.step import Step
    from app.models.user import User

    stmt = select(DashboardRunJob).options(lazyload("*"))
    if artifact_id:
        stmt = stmt.where(DashboardRunJob.artifact_id == str(artifact_id))
    if scope_id:
        stmt = stmt.where(DashboardRunJob.scope_id == str(scope_id))
    if user_id:
        stmt = stmt.where(DashboardRunJob.user_id == str(user_id))
    if before is not None:
        stmt = stmt.where(DashboardRunJob.queued_at < before)
    jobs = (await db.execute(stmt.order_by(DashboardRunJob.queued_at.desc()).limit(max(1, min(limit, 500)))))\
        .scalars().all()
    if not jobs:
        return []
    ids = [str(j.id) for j in jobs]
    users = {str(u.id): u for u in (await db.execute(
        select(User).options(lazyload("*")).where(User.id.in_({str(j.user_id) for j in jobs}))
    )).scalars().all()}
    titles = dict((await db.execute(
        select(Step.id, Step.title).where(Step.id.in_({str(j.step_id) for j in jobs}))
    )).all())
    # A query whose worker died mid-run stays `running` with an expired
    # lease: shown `stale`, as the query log shows it.
    from app.services.query_execution_service import effective_status

    now = _now()
    queries: dict[str, list[dict]] = {}
    for q in (await db.execute(
        select(QueryExecution).options(lazyload("*")).where(QueryExecution.run_job_id.in_(ids))
        .order_by(QueryExecution.queued_at)
    )).scalars().all():
        queries.setdefault(str(q.run_job_id), []).append({
            "id": str(q.id), "connection_id": str(q.connection_id), "status": effective_status(q, now),
            "queued_ms": q.queued_ms, "duration_ms": q.duration_ms, "rows": q.rows,
            "cancel_outcome": q.cancel_outcome,
        })
    out = []
    for job in jobs:
        item = serialize(job)
        user = users.get(str(job.user_id))
        item["user"] = {"id": str(job.user_id), "name": getattr(user, "name", None),
                        "email": getattr(user, "email", None)} if user else {"id": str(job.user_id)}
        item["chart"] = titles.get(str(job.step_id))
        item["duration_ms"] = (int((job.finished_at - job.started_at).total_seconds() * 1000)
                               if job.finished_at and job.started_at else None)
        item["wait_ms"] = (int(((job.started_at or job.finished_at) - job.queued_at).total_seconds() * 1000)
                           if (job.started_at or job.finished_at) and job.queued_at else None)
        item["queries"] = queries.get(str(job.id), [])
        out.append(item)
    return out


# ── run one job ──────────────────────────────────────────────────────────

class _Superseded(Exception):
    pass


def _error_code(reason: str | None, exc: BaseException | None = None) -> str:
    from app.services.access_errors import (CREDENTIALS_REQUIRED_REASON, NO_ACCESS_REASON, is_access_denied,
                                            needs_credentials)

    text_ = reason or (str(exc) if exc else "")
    if (exc is not None and needs_credentials(exc)) or text_ == CREDENTIALS_REQUIRED_REASON:
        return "credentials_required"
    if text_ == NO_ACCESS_REASON or is_access_denied(text_):
        return "no_access"
    low = text_.lower()
    if "timed out" in low or "timeout" in low:
        return "timeout"
    if "connection" in low and ("refused" in low or "unavailable" in low or "could not" in low):
        return "connection_failed"
    return "error"


async def _query_rows_by_status(job_id: str) -> dict[str, int]:
    from app.dependencies import async_session_maker
    from app.models.query_execution import QueryExecution

    async with async_session_maker() as s:
        rows = (await s.execute(
            select(QueryExecution.status, QueryExecution.killed_by_user_id, func.count(QueryExecution.id))
            .where(QueryExecution.run_job_id == str(job_id))
            .group_by(QueryExecution.status, QueryExecution.killed_by_user_id)
        )).all()
    out: dict[str, int] = {}
    for status, killed_by, count in rows:
        out[status] = out.get(status, 0) + int(count)
        if status == "cancelled" and killed_by:
            out["killed_by_someone"] = out.get("killed_by_someone", 0) + int(count)
    return out


async def _cancel_requested(job_id: str) -> tuple[bool, str | None]:
    from app.dependencies import async_session_maker

    async with async_session_maker() as s:
        row = (await s.execute(select(DashboardRunJob.cancel_requested_at, DashboardRunJob.cancel_reason)
                               .where(DashboardRunJob.id == str(job_id)))).first()
    return (row is not None and row[0] is not None), (row[1] if row else None)


def _make_guard(job_id: str):
    async def guard(status: str | None) -> bool:
        cancelled, _ = await _cancel_requested(job_id)
        if cancelled:
            return True
        if status == "error":
            counts = await _query_rows_by_status(job_id)
            # Busy: queued again. Stopped by an administrator: cancelled.
            if counts.get("busy") or counts.get("killed_by_someone"):
                return True
        return False
    return guard


async def _rows_of(db, job: DashboardRunJob, owner: bool) -> int | None:
    from app.models.step import Step
    from app.models.step_user_result import StepUserResult

    try:
        if owner:
            data = (await db.execute(select(Step.data).where(Step.id == job.step_id))).scalar()
        else:
            data = (await db.execute(select(StepUserResult.data).where(
                StepUserResult.step_id == job.step_id, StepUserResult.user_id == job.user_id)
                .order_by(StepUserResult.last_run_at.desc().nullslast()).limit(1))).scalar()
        info = (data or {}).get("info") or {}
        total = info.get("total_rows")
        return int(total) if total is not None else len((data or {}).get("rows") or [])
    except Exception:
        return None


async def _viewer_row_status(db, job: DashboardRunJob) -> tuple[str | None, str | None]:
    from app.models.step_user_result import StepUserResult

    row = (await db.execute(select(StepUserResult.status, StepUserResult.status_reason).where(
        StepUserResult.step_id == job.step_id, StepUserResult.user_id == job.user_id)
        .order_by(StepUserResult.last_run_at.desc().nullslast()).limit(1)
        .execution_options(populate_existing=True))).first()
    return (row[0], row[1]) if row else (None, None)


async def _execute(db, job: DashboardRunJob) -> dict:
    """Run the job's chart once. Returns {result_status, reason, executed_as,
    credential_user_id, owner}. Raises RunDiscarded / _Superseded."""
    from app.models.user import User

    user = await db.get(User, str(job.user_id))
    if user is None:
        raise _Superseded("reader gone")
    if job.scope == SCOPE_RELEASE:
        from app.models.artifact import Artifact
        from app.models.artifact_release import ArtifactRelease
        from app.services import dashboard_runs

        artifact = await db.get(Artifact, str(job.artifact_id))
        release = await db.get(ArtifactRelease, str(job.scope_id))
        if (artifact is None or release is None or artifact.deleted_at is not None
                or str(artifact.published_release_id or "") != str(release.id)):
            raise _Superseded("release_replaced")
        if job.trigger == TRIGGER_FILTER:
            from app.models.query import Query

            query = await db.get(Query, str(job.query_id))
            request = SimpleNamespace(params=job.request_params or {}, force_refresh=True, run_as_user_id=None)
            out = await dashboard_runs.filter_run(db, artifact, release, query, user, request, remember_selection=False)
            return {"result_status": out.get("status"), "reason": out.get("error"), "owner": False}
        setup = await dashboard_runs.reader_run_setup(db, artifact, release, user)
        status = await dashboard_runs.run_one_copy(db, artifact, release, user, job.step_id, setup=setup,
                                                   request_params=job.request_params)
        _, reason = await _viewer_row_status(db, job)
        return {"result_status": status, "reason": reason if status == "error" else None,
                "executed_as": setup.identity, "credential_user_id": str(setup.credential_user.id),
                "source_errors": setup.errors, "owner": False}
    if job.scope == SCOPE_REPORT:
        from app.models.organization import Organization
        from app.models.report import Report
        from app.services.report_service import ReportService

        report = await db.get(Report, str(job.scope_id))
        if report is None or report.deleted_at is not None:
            raise _Superseded("report_gone")
        service = ReportService()
        if str(report.user_id) == str(user.id):
            organization = await db.get(Organization, str(report.organization_id))
            await service.run_owner_step(db, str(report.id), job.step_id, user, organization)
            return {"result_status": "success", "reason": None, "executed_as": "owner",
                    "credential_user_id": str(user.id), "owner": True}
        out = await service.run_viewer_step(db, str(report.id), job.step_id, user)
        return {"result_status": out["status"], "reason": out["reason"], "executed_as": out["executed_as"],
                "credential_user_id": out["credential_user_id"], "source_errors": out["data_source_errors"],
                "owner": False}
    raise _Superseded(f"unknown scope {job.scope}")


async def run_job(job_id: str) -> str:
    """Run a claimed (status running, leased by this worker) job to its end.
    Returns the final status."""
    from app.data_sources import query_executions
    from app.dependencies import async_session_maker
    from app.services import run_job_guard

    started = time.monotonic()
    outcome: dict = {}
    final: dict[str, Any] = {}
    token = run_job_guard.set_guard(_make_guard(job_id))
    try:
        async with async_session_maker() as db:
            job = await db.get(DashboardRunJob, str(job_id))
            if job is None:
                return STATUS_FAILED
            _log("started", job, attempt=job.attempts)
            try:
                with query_executions.attribution(run_job_id=str(job_id), interactive=True):
                    outcome = await _execute(db, job)
                if outcome.get("result_status") == "error":
                    counts = await _query_rows_by_status(job_id)
                    if counts.get("busy"):
                        raise run_job_guard.RunDiscarded()
                final = {"status": STATUS_SUCCEEDED, "result_status": outcome.get("result_status"),
                         "error": (outcome.get("reason") or None),
                         "error_code": _error_code(outcome.get("reason")) if outcome.get("result_status") == "error"
                         else None,
                         "executed_as": outcome.get("executed_as"),
                         "credential_user_id": outcome.get("credential_user_id"),
                         "rows": await _rows_of(db, job, bool(outcome.get("owner")))
                         if outcome.get("result_status") == "success" else None}
            except run_job_guard.RunDiscarded:
                await db.rollback()
                final = await _discarded_outcome(job_id)
            except _Superseded as e:
                await db.rollback()
                final = {"status": STATUS_SUPERSEDED, "cancel_reason": str(e)[:40]}
            except asyncio.CancelledError:
                with contextlib.suppress(Exception):
                    await db.rollback()
                cancelled, reason = await _cancel_requested(job_id)
                final = {"status": STATUS_CANCELLED, "cancel_reason": reason or "stopped"}
                raise
            except Exception as e:  # infrastructural: the run could not even record an error
                with contextlib.suppress(Exception):
                    await db.rollback()
                reason = str(getattr(e, "detail", None) or e)[:ERROR_LIMIT] or e.__class__.__name__
                logger.warning("run_job.error job=%s %s", job_id, reason)
                final = {"status": STATUS_SUCCEEDED, "result_status": "error", "error": reason,
                         "error_code": _error_code(reason, e)}
    finally:
        run_job_guard.reset_guard(token)
        if final:
            # Shielded: a run stopped from outside still records its end.
            await asyncio.shield(_finalize(job_id, final, int((time.monotonic() - started) * 1000)))
    return final.get("status", STATUS_FAILED)


async def _discarded_outcome(job_id: str) -> dict:
    cancelled, reason = await _cancel_requested(job_id)
    if cancelled:
        return {"status": STATUS_CANCELLED, "cancel_reason": reason or "stopped"}
    counts = await _query_rows_by_status(job_id)
    if counts.get("killed_by_someone"):
        return {"status": STATUS_CANCELLED, "cancel_reason": "admin_kill", "error_code": "cancelled_by_admin",
                "error": "Stopped by an administrator"}
    return {"status": STATUS_QUEUED, "busy": int(counts.get("busy") or 1)}


async def _finalize(job_id: str, final: dict, duration_ms: int) -> None:
    from app.dependencies import async_session_maker

    now = _now()
    async with async_session_maker() as db:
        job = await db.get(DashboardRunJob, str(job_id))
        if job is None:
            return
        if final.get("busy"):
            # Connection busy: back to the queue, not counted as an attempt.
            # Back off with how often the connection was busy for this job.
            wait = BUSY_BACKOFF_SECONDS[min(int(final["busy"]) - 1, len(BUSY_BACKOFF_SECONDS) - 1)]
            await db.execute(update(DashboardRunJob).where(DashboardRunJob.id == job.id).values(
                status=STATUS_QUEUED, attempts=max(job.attempts - 1, 0), lease_owner=None, lease_expires_at=None,
                started_at=None, not_before=now + timedelta(seconds=wait), updated_at=now))
            await db.commit()
            _log("requeued", job, reason="connection_busy", retry_in_s=wait)
            runner.wake()
            return
        values = {"status": final["status"], "finished_at": now, "lease_owner": None, "lease_expires_at": None,
                  "updated_at": now}
        for key in ("result_status", "error", "error_code", "executed_as", "credential_user_id", "rows",
                    "cancel_reason"):
            if key in final:
                values[key] = (final[key][:ERROR_LIMIT] if isinstance(final[key], str) and key == "error"
                               else final[key])
        await db.execute(update(DashboardRunJob).where(DashboardRunJob.id == job.id).values(**values))
        await db.commit()
        _log("finished", job, status=final["status"], result=final.get("result_status"),
             error_code=final.get("error_code"), cancel_reason=final.get("cancel_reason"), duration_ms=duration_ms)
        if final["status"] == STATUS_CANCELLED:
            await _cancel_dependents(db, job.id, reason="dependency_cancelled")
            await db.commit()
        if final["status"] == STATUS_SUCCEEDED and job.rerun_after:
            await _follow_up(db, job)


async def _follow_up(db, job: DashboardRunJob) -> None:
    watchers = (await db.execute(select(DashboardRunJobWatcher.tab_id).where(
        DashboardRunJobWatcher.job_id == job.id))).scalars().all()
    out = await enqueue(db, organization_id=job.organization_id, artifact_id=job.artifact_id, scope=job.scope,
                        scope_id=job.scope_id, user_id=job.user_id,
                        targets=[{"step_id": job.step_id, "query_id": job.query_id,
                                  "params_fingerprint": job.params_fingerprint,
                                  "request_params": job.request_params}],
                        trigger=TRIGGER_FOLLOW_UP, tab_id=None, priority=job.priority,
                        # The run it belongs to (a pre-run, an owner's Run) ends after it.
                        prerun_id=job.prerun_id)
    for item in out["jobs"]:
        for tab in watchers:
            await watch(db, item["id"], tab)
    await db.commit()


# ── the runner ───────────────────────────────────────────────────────────

async def _claim(db, job_id: str) -> bool:
    now = _now()
    result = await db.execute(
        update(DashboardRunJob).where(DashboardRunJob.id == str(job_id), DashboardRunJob.status == STATUS_QUEUED)
        .values(status=STATUS_RUNNING, lease_owner=_worker(), lease_expires_at=now + timedelta(seconds=LEASE_SECONDS),
                started_at=now, attempts=DashboardRunJob.attempts + 1, updated_at=now)
        .execution_options(synchronize_session=False))
    await db.commit()
    return bool(result.rowcount)


async def _claimable(db, priority: str, limit: int) -> list[DashboardRunJob]:
    """The next jobs to start, shared fairly between readers: each free slot
    goes to the reader with the fewest charts running now (every worker
    counted), oldest queued first. In queue order alone, the first reader to
    open a slow dashboard took every slot and the next one waited for all
    of their charts (measured on Power BI: 19 s before a chart started)."""
    now = _now()
    claimable = and_(DashboardRunJob.status == STATUS_QUEUED, DashboardRunJob.priority == priority,
                     or_(DashboardRunJob.not_before.is_(None), DashboardRunJob.not_before <= now))
    # The oldest few of each reader (more than the slots: some wait on a chart they load).
    per_reader = max(limit * 2, 4)
    ranked = select(DashboardRunJob.id, func.row_number().over(
        partition_by=DashboardRunJob.user_id, order_by=DashboardRunJob.queued_at).label("n")
    ).where(claimable).subquery()
    rows = (await db.execute(
        select(DashboardRunJob).options(lazyload("*"))
        .join(ranked, ranked.c.id == DashboardRunJob.id).where(ranked.c.n <= per_reader)
        .order_by(DashboardRunJob.queued_at).limit(MAX_CLAIM_CANDIDATES)
    )).scalars().all()
    if not rows:
        return []
    dep_ids = {str(d) for r in rows for d in (r.depends_on or [])}
    dep_status = dict((await db.execute(select(DashboardRunJob.id, DashboardRunJob.status)
                                        .where(DashboardRunJob.id.in_(dep_ids)))).all()) if dep_ids else {}
    queues: dict[str, list[DashboardRunJob]] = {}
    for row in rows:
        deps = [dep_status.get(str(d)) for d in (row.depends_on or [])]
        if any(s in OPEN_STATUSES for s in deps):
            continue  # waits for what it loads
        queues.setdefault(str(row.user_id), []).append(row)
    if not queues:
        return []
    running = dict((await db.execute(
        select(DashboardRunJob.user_id, func.count()).where(
            DashboardRunJob.status == STATUS_RUNNING, DashboardRunJob.priority == priority,
            DashboardRunJob.user_id.in_(list(queues)))
        .group_by(DashboardRunJob.user_id))).all())
    load = {u: int(running.get(u, 0)) for u in queues}
    out: list[DashboardRunJob] = []
    while len(out) < limit and queues:
        user = min(queues, key=lambda u: (load[u], queues[u][0].queued_at))
        out.append(queues[user].pop(0))
        load[user] += 1
        if not queues[user]:
            del queues[user]
    return out


async def sweep(db) -> dict:
    """Leases that ran out (a worker stopped mid-run) and jobs nobody watches."""
    now = _now()
    counts = {"requeued": 0, "failed": 0, "unwatched": 0, "cancelled": 0}
    expired = (await db.execute(
        select(DashboardRunJob).options(lazyload("*")).where(
            DashboardRunJob.status == STATUS_RUNNING, DashboardRunJob.lease_expires_at < now)
    )).scalars().all()
    for job in expired:
        if job.id in runner.local_ids():
            continue
        if job.cancel_requested_at is not None:
            values = {"status": STATUS_CANCELLED, "finished_at": now}
            counts["cancelled"] += 1
        elif job.attempts >= job.max_attempts:
            values = {"status": STATUS_FAILED, "finished_at": now, "result_status": "error",
                      "error_code": "interrupted", "error": "The run was interrupted too many times"}
            counts["failed"] += 1
        else:
            values = {"status": STATUS_QUEUED, "started_at": None}
            counts["requeued"] += 1
        result = await db.execute(update(DashboardRunJob).where(
            DashboardRunJob.id == job.id, DashboardRunJob.status == STATUS_RUNNING,
            DashboardRunJob.lease_expires_at < now)
            .values(lease_owner=None, lease_expires_at=None, updated_at=now, **values)
            .execution_options(synchronize_session=False))
        if result.rowcount:
            _log("lease_expired", job, outcome=values["status"], previous_owner=job.lease_owner)
    await db.commit()

    # Nobody watching: interactive jobs whose every tab went quiet.
    floor = now - timedelta(seconds=UNWATCHED_GRACE_SECONDS)
    fresh = select(DashboardRunJobWatcher.job_id).where(
        or_(DashboardRunJobWatcher.last_seen_at >= floor, DashboardRunJobWatcher.tab_id == PRERUN_TAB))
    quiet = (await db.execute(
        select(DashboardRunJob).options(lazyload("*")).where(
            DashboardRunJob.status.in_(OPEN_STATUSES), DashboardRunJob.priority == PRIORITY_INTERACTIVE,
            DashboardRunJob.cancel_requested_at.is_(None), DashboardRunJob.queued_at < floor,
            DashboardRunJob.id.notin_(fresh))
    )).scalars().all()
    for job in quiet:
        if await request_cancel(db, job, "unwatched"):
            counts["unwatched"] += 1
    await db.commit()

    # Scheduled pre-runs: their window, and their end.
    from app.services import dashboard_prerun
    counts.update(await dashboard_prerun.settle(db))
    # The owner's Run of a conversation's dashboard: its refresh history row.
    from app.services import dashboard_owner_run
    counts.update(await dashboard_owner_run.settle(db))
    return counts


class _Runner:
    """One per worker process: claims queued jobs and runs them, renews their
    leases, stops them when cancelled, and sweeps leases that ran out."""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._running: dict[str, tuple[asyncio.Task, str]] = {}
        self._cancel_sent: set[str] = set()
        self._wake: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._last_sweep = 0.0

    def local_ids(self) -> set[str]:
        return set(self._running)

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        if inline_mode() or (os.environ.get("BOW_RUN_JOBS_DISABLED") or "").lower() in ("1", "true", "yes"):
            return
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._task = asyncio.create_task(self._main(), name="dashboard-run-jobs")
        logger.info("run_job.runner_started worker=%s interactive_slots=%s background_slots=%s",
                    _worker(), interactive_slots(), background_slots())

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
        # Running jobs keep their lease until it runs out; the sweep (any
        # worker) then queues them again.
        for job_task, _ in list(self._running.values()):
            job_task.cancel()

    def wake(self) -> None:
        with contextlib.suppress(Exception):
            from app.streaming.run_job_hub import run_job_hub
            run_job_hub.wake()
        if self._wake is not None and self._loop is not None:
            with contextlib.suppress(RuntimeError):
                self._loop.call_soon_threadsafe(self._wake.set)

    def cancel_local(self, job_id: str) -> None:
        """Stop a run of this worker, once: the heartbeat asks again on every
        tick while the job is still here, and a second cancel would land in
        the stopped run's own end (its final write), leaving the job
        "running" until its lease ran out."""
        job_id = str(job_id)
        entry = self._running.get(job_id)
        if entry is None or self._loop is None or job_id in self._cancel_sent:
            return
        self._cancel_sent.add(job_id)
        with contextlib.suppress(RuntimeError):
            self._loop.call_soon_threadsafe(entry[0].cancel)

    async def _main(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("run_job.runner_tick_failed")
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=TICK_SECONDS)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def tick(self) -> None:
        from app.dependencies import async_session_maker

        async with async_session_maker() as db:
            await self._heartbeat(db)
            if time.monotonic() - self._last_sweep >= TICK_SECONDS * 2:
                self._last_sweep = time.monotonic()
                await sweep(db)
            for priority, slots in ((PRIORITY_INTERACTIVE, interactive_slots()),
                                    (PRIORITY_BACKGROUND, background_slots())):
                free = slots - sum(1 for _, p in self._running.values() if p == priority)
                if free <= 0:
                    continue
                for job in await _claimable(db, priority, free):
                    if await _claim(db, job.id):
                        self._spawn(str(job.id), priority)

    def _spawn(self, job_id: str, priority: str) -> None:
        task = asyncio.create_task(self._run(job_id), name=f"run-job-{job_id}")
        self._running[job_id] = (task, priority)

    async def _run(self, job_id: str) -> None:
        try:
            await run_job(job_id)
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("run_job.crashed job=%s", job_id)
        finally:
            self._running.pop(job_id, None)
            self._cancel_sent.discard(job_id)
            self.wake()

    async def _heartbeat(self, db) -> None:
        """Renew this worker's leases and stop jobs cancelled elsewhere."""
        if not self._running:
            return
        now = _now()
        ids = list(self._running)
        await db.execute(update(DashboardRunJob).where(
            DashboardRunJob.id.in_(ids), DashboardRunJob.status == STATUS_RUNNING,
            DashboardRunJob.lease_owner == _worker())
            .values(lease_expires_at=now + timedelta(seconds=LEASE_SECONDS))
            .execution_options(synchronize_session=False))
        await db.commit()
        cancelled = (await db.execute(select(DashboardRunJob.id).where(
            DashboardRunJob.id.in_(ids), DashboardRunJob.cancel_requested_at.isnot(None)))).scalars().all()
        for job_id in cancelled:
            self.cancel_local(str(job_id))

    async def drain(self, *, max_jobs: int = 1000) -> int:
        """Run every claimable job now, one after another, in this task
        (inline mode and tests). Returns how many ran."""
        from app.dependencies import async_session_maker

        ran = 0
        while ran < max_jobs:
            async with async_session_maker() as db:
                batch = await _claimable(db, PRIORITY_INTERACTIVE, 1) or await _claimable(db, PRIORITY_BACKGROUND, 1)
                if not batch or not await _claim(db, batch[0].id):
                    return ran
            await run_job(str(batch[0].id))
            ran += 1
        return ran


runner = _Runner()


def open_step_ids(jobs: Iterable[dict]) -> set[str]:
    return {j["step_id"] for j in jobs if j["status"] in OPEN_STATUSES}


__all__ = [
    "enqueue", "heartbeat", "tab_last_seen", "watch", "request_cancel", "stop", "snapshot", "history", "run_job", "sweep",
    "runner", "TooManyOpenJobs", "serialize", "SCOPE_RELEASE", "SCOPE_REPORT", "TERMINAL_STATUSES",
]
