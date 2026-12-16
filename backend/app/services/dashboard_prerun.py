"""Scheduled pre-run of a per-reader dashboard (plan:
docs/feedback-loops/2026-12-04-dashboard-viewer-prerun.md).

A dashboard where every reader signs in to the source (Power BI with each
reader's sign-in, row-level security) shows no shared rows: each reader's
charts run as them. Its schedule therefore does not run the owner's copy for
everyone; it prepares each recent reader's own charts in the background,
with their own saved sign-in, so the dashboard opens with fresh numbers.

- Who: people who opened it within `artifact.prerun_visited_within_days`
  (dashboard_visits) and its user subscribers; subscribers first, then the
  most recent. Each must still be able to open it and have a working
  sign-in; at most the organization's `dashboard_prerun_max_people`.
- What: their charts, as background run jobs (dashboard_run_jobs,
  priority background, watcher tab PRERUN_TAB so nobody "unwatches" them),
  skipping a chart they ran within FRESH_SECONDS. A reader who opens the
  dashboard while their chart waits joins that job and moves it to the
  interactive queue.
- Until when: the next scheduled fire (at most MAX_WINDOW): charts still
  queued then are cancelled (reason window_ended).
- Record: one dashboard_refresh_runs row (trigger schedule, people_total,
  window_end_at), finished by `settle` once its last chart ends.
- The person whose rows are the release's snapshot (the publisher) is
  refreshed the usual way when they opened it recently.
- The organization setting `dashboard_prerun_with_user_signins` turns it
  off; the schedule then does what it did before.

Prepared on share too (`prepare_shared`): sharing the dashboard with new
people or groups, or approving an access request, queues the charts of just
the people it newly reaches, by the same rules (trigger `share`), so their
first open does not wait. An org-wide or public visibility names nobody and
prepares nobody.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import lazyload

from app.models.artifact import Artifact
from app.models.dashboard_refresh_run import STATUS_RUNNING, DashboardRefreshRun
from app.models.dashboard_run_job import (
    OPEN_STATUSES,
    PRIORITY_BACKGROUND,
    SCOPE_RELEASE,
    STATUS_CANCELLED,
    STATUS_QUEUED,
    STATUS_SUCCEEDED,
    TRIGGER_PRERUN,
    DashboardRunJob,
)
from app.models.dashboard_visit import DashboardVisit
from app.models.user import User

logger = logging.getLogger(__name__)

VISIT_BUMP_SECONDS = 600          # a visit is recorded at most once per 10 min per person
VISIT_RETENTION_DAYS = 90
FRESH_SECONDS = 3600              # a chart the reader ran within the hour is not run again
MIN_WINDOW = timedelta(minutes=15)
MAX_WINDOW = timedelta(hours=12)
DEFAULT_WINDOW = timedelta(hours=6)
DEFAULT_MAX_PEOPLE = 200
DEFAULT_VISITED_WITHIN_DAYS = 7

# Why a person is not prepared (counted on the run).
SKIP_NO_ACCESS = "no_access"
SKIP_NO_SIGN_IN = "no_sign_in"
SKIP_OVER_LIMIT = "over_limit"
SKIP_FRESH = "fresh"

TRIGGER_SHARE = "share"          # dashboard_refresh_runs.trigger of a pre-run started by a share


def _now() -> datetime:
    return datetime.utcnow()


# ── visits ───────────────────────────────────────────────────────────────

async def record_visit(artifact_id: str, user_id: str | None) -> None:
    """`user_id` opened the published dashboard. In a session of its own;
    never fails the page."""
    if not user_id:
        return
    from sqlalchemy.exc import IntegrityError

    from app.dependencies import async_session_maker

    now = _now()
    try:
        async with async_session_maker() as db:
            result = await db.execute(
                update(DashboardVisit)
                .where(DashboardVisit.artifact_id == str(artifact_id), DashboardVisit.user_id == str(user_id),
                       DashboardVisit.last_visited_at < now - timedelta(seconds=VISIT_BUMP_SECONDS))
                .values(last_visited_at=now, visits=DashboardVisit.visits + 1, updated_at=now)
                .execution_options(synchronize_session=False))
            if not result.rowcount:
                exists = (await db.execute(select(DashboardVisit.id).where(
                    DashboardVisit.artifact_id == str(artifact_id), DashboardVisit.user_id == str(user_id))
                )).scalar()
                if exists is None:
                    db.add(DashboardVisit(artifact_id=str(artifact_id), user_id=str(user_id),
                                          last_visited_at=now, visits=1))
            try:
                await db.commit()
            except IntegrityError:  # another tab recorded it first
                await db.rollback()
    except Exception:
        logger.warning("Dashboard %s: visit not recorded", artifact_id, exc_info=True)


async def purge_old_visits(db, days: int = VISIT_RETENTION_DAYS) -> int:
    result = await db.execute(DashboardVisit.__table__.delete().where(
        DashboardVisit.last_visited_at < _now() - timedelta(days=days)))
    await db.commit()
    return int(result.rowcount or 0)


# ── settings ─────────────────────────────────────────────────────────────

async def _org_value(db, organization_id: str, key: str, default):
    from app.models.organization import Organization

    try:
        org = await db.get(Organization, str(organization_id))
        settings = await org.get_settings(db) if org else None
        cfg = settings.get_config(key) if settings else None
        value = getattr(cfg, "value", cfg)
        if isinstance(value, dict):  # stored as {"value": ...} without the feature's name
            value = value.get("value")
        return default if value is None else value
    except Exception:
        return default


async def enabled(db, organization_id: str) -> bool:
    return bool(await _org_value(db, organization_id, "dashboard_prerun_with_user_signins", True))


async def max_people(db, organization_id: str) -> int:
    value = await _org_value(db, organization_id, "dashboard_prerun_max_people", DEFAULT_MAX_PEOPLE)
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return DEFAULT_MAX_PEOPLE


async def per_reader(db, artifact: Artifact, release) -> bool:
    """Whether readers never see the shared rows: each reader's charts run
    as them (or the snapshot is withheld from them)."""
    from app.services.dashboard_data import snapshot_shown_to_readers

    if release is None or getattr(release, "viewer_layout", None):
        return False
    return not await snapshot_shown_to_readers(db, artifact, release)


# ── who ──────────────────────────────────────────────────────────────────

async def _can_open(db, artifact: Artifact, release, user: User) -> bool:
    from app.services.bow_source_access import assert_read
    from app.services.dashboard_access import can_edit, check_visibility

    try:
        await assert_read(db, release.bow_source_access, user)
        if not await can_edit(db, artifact, user):
            await check_visibility(db, artifact, user)
        return True
    except Exception:
        return False


def _subscriber_ids(artifact: Artifact) -> list[str]:
    return [str(s.get("id")) for s in (artifact.notification_subscribers or [])
            if isinstance(s, dict) and s.get("type") == "user" and s.get("id")]


async def candidates(db, artifact: Artifact, *, now: datetime | None = None) -> list[str]:
    """User ids, in the order they are prepared: subscribers, then whoever
    opened it most recently within the window."""
    now = now or _now()
    days = int(artifact.prerun_visited_within_days or DEFAULT_VISITED_WITHIN_DAYS)
    recent = (await db.execute(
        select(DashboardVisit.user_id).where(
            DashboardVisit.artifact_id == str(artifact.id),
            DashboardVisit.last_visited_at >= now - timedelta(days=days))
        .order_by(DashboardVisit.last_visited_at.desc(), DashboardVisit.visits.desc())
    )).scalars().all()
    out: list[str] = []
    for uid in _subscriber_ids(artifact) + [str(u) for u in recent]:
        if uid not in out:
            out.append(uid)
    return out


async def select_people(db, artifact: Artifact, release, *, now: datetime | None = None,
                        limit: int | None = None, user_ids: list[str] | None = None) -> dict:
    """{"people": [(user, targets)], "holders": [user], "skipped": {reason: n}}.
    `holders`: recent visitors whose rows are the release's snapshot (they
    are refreshed, not pre-run). `user_ids`: these people instead of the
    recent readers (a share)."""
    from app.services import dashboard_runs
    from app.services.dashboard_access import holds_snapshot

    now = now or _now()
    limit = await max_people(db, str(artifact.organization_id)) if limit is None else limit
    people: list = []
    holders: list = []
    skipped: dict[str, int] = {}

    def skip(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    asked = list(dict.fromkeys(str(u) for u in user_ids)) if user_ids is not None else None
    for uid in asked if asked is not None else await candidates(db, artifact, now=now):
        user = await db.get(User, uid)
        if user is None:
            continue
        if await holds_snapshot(db, artifact, release, user):
            holders.append(user)
            continue
        if len(people) >= limit:
            skip(SKIP_OVER_LIMIT)
            continue
        if not await _can_open(db, artifact, release, user):
            skip(SKIP_NO_ACCESS)
            continue
        try:
            setup = await dashboard_runs.reader_run_setup(db, artifact, release, user)
        except Exception:
            skip(SKIP_NO_ACCESS)
            continue
        if setup.errors:
            # No saved sign-in (or it no longer works): their charts would
            # only fail. They run when the reader opens it and signs in.
            skip(SKIP_NO_SIGN_IN)
            continue
        targets, _ = await dashboard_runs.reader_job_targets(
            db, release, user, only_stale=True, fresh_after=now - timedelta(seconds=FRESH_SECONDS))
        if not targets:
            skip(SKIP_FRESH)
            continue
        people.append((user, targets))
    return {"people": people, "holders": holders, "skipped": skipped}


# ── the run ──────────────────────────────────────────────────────────────

def window_end(artifact_id: str, now: datetime | None = None) -> datetime:
    """When the pre-run's queued charts stop waiting: the schedule's next
    fire, between MIN_WINDOW and MAX_WINDOW from now."""
    now = now or _now()
    end = now + DEFAULT_WINDOW
    try:
        from app.core.scheduler import scheduler
        from app.services.dashboard_refresh import job_id

        job = scheduler.get_job(job_id(str(artifact_id)))
        nxt = getattr(job, "next_run_time", None) if job is not None else None
        if nxt is not None:
            from datetime import timezone
            end = nxt.astimezone(timezone.utc).replace(tzinfo=None) if nxt.tzinfo else nxt
    except Exception:
        pass
    return min(max(end, now + MIN_WINDOW), now + MAX_WINDOW)


async def start(db, artifact: Artifact, release, organization, *, user_ids: list[str] | None = None) -> dict:
    """Queue the recent readers' charts, or with `user_ids` the charts of
    the people a share just reached (trigger `share`). Returns {"run_id",
    "people", "charts", "skipped", "holders"} (holders: refresh them as
    usual; a share leaves them alone)."""
    from app.services import dashboard_refresh_history as history
    from app.services import dashboard_run_jobs

    now = _now()
    trigger = TRIGGER_SHARE if user_ids is not None else "schedule"
    artifact_id, organization_id, release_id = str(artifact.id), str(organization.id), str(release.id)
    chosen = await select_people(db, artifact, release, now=now, user_ids=user_ids)
    people, holders, skipped = chosen["people"], chosen["holders"], chosen["skipped"]
    if not people:
        if not holders and user_ids is None:
            await history.skipped(artifact_id=artifact_id, organization_id=organization_id, trigger=trigger,
                                  reason="no_recent_readers", release_id=release_id)
        elif user_ids is not None and skipped:
            await _audit(db, organization_id, artifact_id, 0, 0, skipped, trigger=trigger)
        return {"run_id": None, "people": 0, "charts": 0, "skipped": skipped, "holders": holders}
    end = window_end(artifact_id, now)
    run_id = await history.start(artifact_id=artifact_id, organization_id=organization_id, trigger=trigger,
                                 release_id=release_id)
    charts = 0
    queued_people = 0
    for user, targets in people:
        try:
            out = await dashboard_run_jobs.enqueue(
                db, organization_id=organization_id, artifact_id=artifact_id, scope=SCOPE_RELEASE,
                scope_id=release_id, user_id=str(user.id), targets=targets, trigger=TRIGGER_PRERUN,
                tab_id=dashboard_run_jobs.PRERUN_TAB, priority=PRIORITY_BACKGROUND, prerun_id=run_id)
        except dashboard_run_jobs.TooManyOpenJobs:
            skipped[SKIP_OVER_LIMIT] = skipped.get(SKIP_OVER_LIMIT, 0) + 1
            continue
        charts += len(out["jobs"])
        queued_people += 1
    if run_id:
        async def mark(session):
            run = await session.get(DashboardRefreshRun, run_id)
            if run is not None:
                run.people_total, run.window_end_at, run.steps_total = queued_people, end, charts
        from app.services.dashboard_refresh_history import _write
        await _write(mark)
    await _audit(db, organization_id, artifact_id, queued_people, charts, skipped, trigger=trigger)
    logger.info("dashboard_prerun.started artifact=%s trigger=%s people=%s charts=%s skipped=%s window_end=%s",
                artifact_id, trigger, queued_people, charts, skipped, end.isoformat())
    return {"run_id": run_id, "people": queued_people, "charts": charts, "skipped": skipped, "holders": holders}


async def _audit(db, organization_id: str, artifact_id: str, people: int, charts: int, skipped: dict,
                 *, trigger: str = "schedule") -> None:
    import contextlib

    from app.ee.audit.service import audit_service

    with contextlib.suppress(Exception):
        await audit_service.log(db=db, organization_id=organization_id, action="dashboard.prerun", user_id=None,
                                resource_type="artifact", resource_id=artifact_id,
                                details={"people": people, "charts": charts, "skipped": skipped,
                                         "trigger": trigger})


async def prepare_shared(artifact_id: str, user_ids: list[str]) -> None:
    """The dashboard was just shared with `user_ids` (groups expanded):
    prepare their charts now, as the schedule would, so their first open
    does not wait. In a session of its own; never fails the share."""
    if not user_ids:
        return
    from app.dependencies import async_session_maker
    from app.models.organization import Organization
    from app.services.dashboard_access import published_release
    from app.services.dashboard_refresh import _prepares_readers

    try:
        async with async_session_maker() as db:
            artifact = await db.get(Artifact, str(artifact_id))
            if artifact is None or artifact.deleted_at is not None or not await _prepares_readers(db, artifact):
                return
            organization = await db.get(Organization, str(artifact.organization_id))
            release = await published_release(db, artifact)
            if organization is None or release is None:
                return
            await start(db, artifact, release, organization, user_ids=list(user_ids))
    except Exception:
        logger.warning("Dashboard %s: share pre-run not started", artifact_id, exc_info=True)


async def settle(db) -> dict:
    """Called by the run-job sweep: cancel charts still queued after their
    pre-run's window, and finish the pre-runs whose charts all ended."""
    from app.services import dashboard_refresh_history as history
    from app.services.dashboard_run_jobs import _finish_queued

    now = _now()
    counts = {"window_ended": 0, "finished": 0}
    open_runs = (await db.execute(
        select(DashboardRefreshRun.id, DashboardRefreshRun.artifact_id, DashboardRefreshRun.window_end_at,
               DashboardRefreshRun.trigger)
        .where(DashboardRefreshRun.status == STATUS_RUNNING, DashboardRefreshRun.window_end_at.is_not(None))
    )).all()
    for run_id, artifact_id, window_end_at, trigger in open_runs:
        run_id, artifact_id = str(run_id), str(artifact_id)
        if window_end_at <= now:
            late = (await db.execute(
                select(DashboardRunJob).options(lazyload("*")).where(
                    DashboardRunJob.prerun_id == run_id, DashboardRunJob.status == STATUS_QUEUED)
            )).scalars().all()
            for job in late:
                if await _finish_queued(db, job, STATUS_CANCELLED, "window_ended"):
                    counts["window_ended"] += 1
            await db.commit()
        jobs = (await db.execute(
            select(DashboardRunJob).options(lazyload("*")).where(DashboardRunJob.prerun_id == run_id)
            .order_by(DashboardRunJob.queued_at)
            .execution_options(populate_existing=True))).scalars().all()  # rows changed by update() above
        if any(j.status in OPEN_STATUSES for j in jobs):
            continue
        latest: dict[tuple[str, str], DashboardRunJob] = {}
        tries: dict[tuple[str, str], int] = {}
        for job in jobs:
            key = (str(job.user_id), str(job.step_id))
            latest[key] = job
            tries[key] = tries.get(key, 0) + 1
        if window_end_at > now and await _retry_once(db, run_id, latest, tries):
            counts["retried"] = counts.get("retried", 0) + 1
            continue
        total = len(latest)
        succeeded = sum(1 for j in latest.values() if _refreshed(j))
        failed = total - succeeded
        status = "success" if failed == 0 else ("partial" if succeeded else "failed")
        window_ended = any(j.cancel_reason == "window_ended" for j in latest.values())
        claimed = await db.execute(update(DashboardRefreshRun).where(
            DashboardRefreshRun.id == run_id, DashboardRefreshRun.status == STATUS_RUNNING)
            .values(status=history.STATUS_FINISHING).execution_options(synchronize_session=False))
        await db.commit()
        if not claimed.rowcount:
            continue  # another worker finishes it
        await history.finish(run_id, status=status, steps_total=total, steps_succeeded=succeeded,
                             steps_failed=failed,
                             skip_reason="window_ended" if window_ended else None)
        counts["finished"] += 1
        if succeeded and trigger != TRIGGER_SHARE:  # subscribers hear of scheduled runs only
            from app.services.dashboard_refresh import tell_prerun_subscribers
            try:
                await tell_prerun_subscribers(db, artifact_id)
            except Exception:
                logger.warning("Pre-run %s: subscribers not told", run_id, exc_info=True)
        logger.info("dashboard_prerun.finished run=%s artifact=%s status=%s charts=%s succeeded=%s",
                    run_id, artifact_id, status, total, succeeded)
    return counts


def _refreshed(job: DashboardRunJob) -> bool:
    """The chart's query ran and its rows were written (a job that ended
    without an exception may still hold the query's error)."""
    return job.status == STATUS_SUCCEEDED and (job.result_status or "success") == "success"


# Failures a second try cannot fix: the reader's sign-in or access.
_NO_RETRY = {"credentials_required", "no_access"}


async def _retry_once(db, run_id: str, latest: dict, tries: dict) -> bool:
    """Nobody waits on a pre-run, so a chart that failed (a source that
    dropped the connection: measured on Power BI, "Connection reset by
    peer") is tried once more before the run is counted. Returns whether
    any was queued again."""
    from app.services import dashboard_run_jobs

    again: dict[str, list[DashboardRunJob]] = {}
    for key, job in latest.items():
        if tries[key] > 1 or _refreshed(job) or job.status not in (STATUS_SUCCEEDED, "failed"):
            continue
        if (job.error_code or "") in _NO_RETRY:
            continue
        again.setdefault(str(job.user_id), []).append(job)
    queued = False
    for user_id, failed in again.items():
        first = failed[0]
        try:
            out = await dashboard_run_jobs.enqueue(
                db, organization_id=str(first.organization_id), artifact_id=first.artifact_id, scope=first.scope,
                scope_id=str(first.scope_id), user_id=user_id,
                targets=[{"step_id": str(j.step_id), "query_id": j.query_id,
                          "params_fingerprint": j.params_fingerprint, "request_params": j.request_params}
                         for j in failed],
                trigger=TRIGGER_PRERUN, tab_id=dashboard_run_jobs.PRERUN_TAB, priority=PRIORITY_BACKGROUND,
                prerun_id=run_id)
        except dashboard_run_jobs.TooManyOpenJobs:
            continue
        queued = queued or bool(out["jobs"])
        logger.info("dashboard_prerun.retry run=%s user=%s charts=%s", run_id, user_id, len(failed))
    return queued


# ── the settings dialog's estimate ───────────────────────────────────────

async def estimate(db, artifact: Artifact, *, visited_within_days: int | None = None) -> dict:
    """What a scheduled run would prepare now: {"per_reader", "people",
    "charts_each", "query_seconds", "enabled", "max_people"}. Counted without
    checking each person's sign-in (that needs their credentials)."""
    from app.services.dashboard_access import published_release
    from app.services.dashboard_runs import reader_targets

    release = await published_release(db, artifact)
    org_id = str(artifact.organization_id)
    out = {"per_reader": False, "people": 0, "charts_each": 0, "query_seconds": None,
           "enabled": await enabled(db, org_id), "max_people": await max_people(db, org_id)}
    if release is None or not await per_reader(db, artifact, release):
        return out
    out["per_reader"] = True
    if visited_within_days:
        artifact.prerun_visited_within_days = visited_within_days  # read only; never committed
    ids = await candidates(db, artifact)
    owner = str(artifact.owner_id) if artifact.owner_id else None
    publisher = str(release.published_by) if release.published_by else None
    people = [u for u in ids if u not in (owner, publisher)]
    out["people"] = min(len(people), out["max_people"])
    targets, _ = await reader_targets(db, release)
    out["charts_each"] = len(targets)
    # How long a reader's charts took lately (their own runs, last 30 days).
    since = _now() - timedelta(days=30)
    dialect = (await db.connection()).dialect.name
    avg = (await db.execute(
        select(func.avg(func.julianday(DashboardRunJob.finished_at) - func.julianday(DashboardRunJob.started_at)))
        .where(DashboardRunJob.artifact_id == str(artifact.id), DashboardRunJob.status == STATUS_SUCCEEDED,
               DashboardRunJob.started_at.is_not(None), DashboardRunJob.finished_at >= since)
    )).scalar() if dialect == "sqlite" else (await db.execute(
        select(func.avg(func.extract("epoch", DashboardRunJob.finished_at - DashboardRunJob.started_at)))
        .where(DashboardRunJob.artifact_id == str(artifact.id), DashboardRunJob.status == STATUS_SUCCEEDED,
               DashboardRunJob.started_at.is_not(None), DashboardRunJob.finished_at >= since)
    )).scalar()
    if avg is not None:
        per_chart = float(avg) * (86400 if dialect == "sqlite" else 1)
        out["query_seconds"] = int(round(per_chart * out["charts_each"] * out["people"]))
    return out
