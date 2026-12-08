"""A published dashboard's scheduled refresh that failed is tried again
(refretry01, decided 2026-12-08).

A scheduled refresh (dashboard_refresh.scheduled_refresh) that fails for a
reason that may pass -- a source that could not be reached, a timeout, a
busy or locked database -- is tried again after a wait, up to the
dashboard's `refresh_retries` more times; the wait starts at
`refresh_retry_delay_minutes` and doubles each time. A failure that will
not pass by waiting -- a query the source refuses, a missing sign-in, no
access -- is not retried: the owner hears of it at once, as before.

While a retry waits the dashboard holds which try it is and when it runs
(`refresh_retry_attempt`, `refresh_retry_at`); an APScheduler date job
(RETRY_PREFIX + id) runs it. The leader's keep_jobs loop puts back a job a
restart lost (`restore_missing_jobs`). Any refresh of the published
release that succeeds ends the chain (dashboard_refresh._run_and_write); so
do the next scheduled run (it starts a chain of its own), turning retries
off, and unscheduling.

The subscribers hear once per chain: of the run that succeeded, or -- the
schedule's failure notice -- when the last try failed too. Every try is a
row of the refresh history (trigger "retry", its `attempt`).

Only the refresh of the shared rows retries: a per-reader dashboard's
scheduled pre-run (dashboard_prerun) retries each reader's chart itself.
"""
import asyncio
import contextlib
import logging
import re
from datetime import datetime, timedelta

from apscheduler.jobstores.base import JobLookupError
from sqlalchemy import select, update

from app.core.scheduler import claim_scheduled_run, scheduler
from app.models.artifact import Artifact

logger = logging.getLogger(__name__)

# Not "dashboard_": dashboard_refresh.register_all_jobs removes every job
# with that prefix that is not a schedule.
RETRY_PREFIX = "dashretry_"
MAX_RETRIES = 5
MIN_DELAY_MINUTES, MAX_DELAY_MINUTES = 1, 24 * 60
DEFAULT_RETRIES, DEFAULT_DELAY_MINUTES = 3, 5
# A try that finds another refresh running waits this long and tries again.
BUSY_DELAY = timedelta(minutes=1)

# Failures that waiting will not fix: the identity is refused or must sign
# in, or the query itself is wrong.
_PERMANENT = re.compile(
    r"credential|connect your account|sign[ -]?in|log[ -]?in failed|authenticat|unauthori[sz]ed|forbidden"
    r"|permission denied|access denied|not authorized|do not have access|password|expired|\b40[13]\b"
    r"|invalid (?:api )?key|token"
    r"|syntax error|does not exist|no such (?:table|column|function)|unknown (?:column|table|identifier)"
    r"|invalid (?:identifier|column|object|query|syntax)|undefined (?:column|table|function)"
    r"|division by zero|not supported",
    re.IGNORECASE,
)
# Failures that usually pass: the source was unreachable, slow or busy.
_TRANSIENT = re.compile(
    r"time[d ]?\s*out|timeout|connection (?:refused|reset|closed|aborted|lost|error|failed)"
    r"|could not connect|couldn't connect|unable to connect|failed to connect|can(?:no|')t connect"
    r"|server closed the connection|connection to server|network|unreachable|temporar(?:y|ily)"
    r"|unavailable|too many (?:connections|requests)|rate limit|throttl|deadlock|lock wait"
    r"|database is locked|unable to open database|broken pipe|try again|\b50[234]\b|overloaded|busy"
    # The source itself is not there right now: a file on a share that is
    # down, a host that does not resolve or answer.
    r"|database (?:file )?not found|no such file or directory|name or service not known|getaddrinfo"
    r"|nodename nor servname|no route to host|host is down|max retries exceeded|can't connect to"
    r"|unexpected eof|eof occurred|ssl.*eof",
    re.IGNORECASE,
)


def retryable(failure) -> bool:
    """Whether a refresh that failed with `failure` (a RunFailure, or any
    message) may succeed if tried again later. A missing sign-in, a refusal
    or an expired secret: never. A timeout, an unreachable or busy source:
    yes. Otherwise: yes when a source could not be reached (the run stopped
    connecting), no when a query failed -- a query the source refuses fails
    the same way next time."""
    from app.services.access_errors import is_access_denied, needs_credentials

    if not failure:
        return False
    reason = str(getattr(failure, "reason", None) or failure)
    if needs_credentials(reason) or is_access_denied(reason) or _PERMANENT.search(reason):
        return False
    if _TRANSIENT.search(reason):
        return True
    return getattr(failure, "stage", None) == "connect"


def clamp_retries(value) -> int:
    return max(0, min(MAX_RETRIES, int(value if value is not None else DEFAULT_RETRIES)))


def clamp_delay(value) -> int:
    return max(MIN_DELAY_MINUTES, min(MAX_DELAY_MINUTES, int(value or DEFAULT_DELAY_MINUTES)))


def delay_before(attempt: int, base_minutes: int) -> timedelta:
    """The wait before try `attempt` (1: the first retry): the base, doubled
    for each try before it, at most a day."""
    minutes = clamp_delay(base_minutes) * (2 ** max(0, attempt - 1))
    return timedelta(minutes=min(minutes, MAX_DELAY_MINUTES))


# ── the job ──────────────────────────────────────────────────────────────

def job_id(artifact_id: str) -> str:
    return f"{RETRY_PREFIX}{artifact_id}"


def remove_job(artifact_id: str) -> None:
    with contextlib.suppress(JobLookupError):
        scheduler.remove_job(job_id(artifact_id))


def register_job(artifact_id: str, at: datetime) -> None:
    """The retry's job at `at` (naive UTC, as the dashboard stores it)."""
    from datetime import timezone

    run_at = max(at, datetime.utcnow() + timedelta(seconds=2)).replace(tzinfo=timezone.utc)
    # Removed first, as a schedule's job is: a scheduler not started yet keeps
    # every add, replace_existing or not.
    remove_job(artifact_id)
    scheduler.add_job(func=retry_refresh, trigger="date", run_date=run_at, id=job_id(artifact_id),
                      args=[str(artifact_id)], replace_existing=True, misfire_grace_time=None)


async def restore_missing_jobs() -> None:
    """On the leader (dashboard_refresh.keep_jobs): a waiting retry whose job
    a restart lost gets it back; a due one runs now."""
    from app.dependencies import async_session_maker

    async with async_session_maker() as db:
        rows = (await db.execute(select(Artifact.id, Artifact.refresh_retry_at).where(
            Artifact.refresh_retry_at.isnot(None), Artifact.deleted_at.is_(None)))).all()
    for artifact_id, at in rows:
        if scheduler.get_job(job_id(str(artifact_id))) is None:
            try:
                register_job(str(artifact_id), at)
                logger.info("Dashboard %s: missing refresh retry job restored", artifact_id)
            except Exception:
                logger.warning("Dashboard %s: refresh retry job not restored", artifact_id, exc_info=True)


# ── the chain ────────────────────────────────────────────────────────────

def clear_on(artifact: Artifact) -> None:
    """No retry waits (the caller commits, then calls `remove_job`)."""
    artifact.refresh_retry_attempt, artifact.refresh_retry_at = 0, None


async def cancel(db, artifact_id: str) -> None:
    """No retry waits for this dashboard, now (its own commit)."""
    await db.execute(update(Artifact).where(Artifact.id == str(artifact_id), or_retry_waiting())
                     .values(refresh_retry_attempt=0, refresh_retry_at=None))
    await db.commit()
    remove_job(str(artifact_id))


def or_retry_waiting():
    from sqlalchemy import or_

    return or_(Artifact.refresh_retry_at.isnot(None), Artifact.refresh_retry_attempt != 0)


async def plan_next(db, artifact_id: str, *, tried: int, failure) -> datetime | None:
    """After try `tried` (0: the scheduled run) failed with `failure`: the
    next try, when the failure may pass and the dashboard has one left --
    stored and its job registered; when. None (and nothing waits) when the
    chain ends here: the caller tells of the failure."""
    artifact = await db.get(Artifact, str(artifact_id))
    if artifact is None or artifact.deleted_at is not None or not artifact.published_release_id:
        return None
    retries = clamp_retries(artifact.refresh_retries)
    if tried >= retries or not retryable(failure):
        if artifact.refresh_retry_at is not None or artifact.refresh_retry_attempt:
            await cancel(db, artifact_id)
        return None
    attempt = tried + 1
    at = datetime.utcnow() + delay_before(attempt, artifact.refresh_retry_delay_minutes)
    artifact.refresh_retry_attempt, artifact.refresh_retry_at = attempt, at
    await db.commit()
    try:
        register_job(str(artifact_id), at)
    except Exception:
        # The leader's keep_jobs loop registers it from the stored time.
        logger.warning("Dashboard %s: refresh retry job not registered", artifact_id, exc_info=True)
    logger.info("Dashboard %s: refresh retry %d of %d at %s", artifact_id, attempt, retries, at.isoformat())
    return at


async def retry_refresh(artifact_id: str) -> None:
    """The retry's job: one worker runs it; the dashboard's refresh, as the
    scheduled run would, with what follows its outcome."""
    from app.dependencies import async_session_maker
    from app.models.organization import Organization
    from app.models.user import User
    from app.services import dashboard_refresh
    from app.services import dashboard_refresh_history as history

    async with async_session_maker() as db:
        artifact = await db.get(Artifact, str(artifact_id))
        if artifact is None or artifact.deleted_at is not None or artifact.refresh_retry_at is None:
            remove_job(str(artifact_id))
            return
        attempt = int(artifact.refresh_retry_attempt or 1)
        if not await asyncio.to_thread(claim_scheduled_run, f"{job_id(artifact_id)}_{attempt}", 60):
            return
        organization_id = str(artifact.organization_id)
        if not artifact.published_release_id or not artifact.cron_schedule:
            await cancel(db, artifact_id)  # unpublished or unscheduled meanwhile: nothing to retry
            return
        if await history.published_refresh_running(db, str(artifact_id)):
            # Someone's Refresh is running: its outcome may end the chain.
            artifact.refresh_retry_at = datetime.utcnow() + BUSY_DELAY
            await db.commit()
            register_job(str(artifact_id), artifact.refresh_retry_at)
            return
        # Running: nothing waits now (a restart does not run it twice).
        artifact.refresh_retry_at = None
        await db.commit()
        organization = await db.get(Organization, organization_id)
        runner = await dashboard_refresh.refresh_identity(db, artifact)
        if runner is None or organization is None:
            await cancel(db, artifact_id)
            await history.skipped(artifact_id=str(artifact_id), organization_id=organization_id,
                                  trigger="retry", reason="no_runner", attempt=attempt)
            return
        runner_id = str(runner.id)
        title = await dashboard_refresh._schedule_title(db, artifact)
        subscribers = artifact.notification_subscribers
        result = await dashboard_refresh.refresh(db, artifact, runner, organization, trigger="retry",
                                                 thumbnail=True, attempt=attempt)
        runner, organization = await db.get(User, runner_id), await db.get(Organization, organization_id)
        if result["status"] == "success":
            if subscribers:
                await dashboard_refresh._tell_subscribers(db, str(artifact_id), title, subscribers, organization)
        elif result["status"] == "failed":
            if await plan_next(db, str(artifact_id), tried=attempt, failure=result.get("failure")) is None:
                await dashboard_refresh._tell_failure(db, str(artifact_id), title, runner, organization,
                                                      subscribers, result["error"])
        elif result["reason"] == "publishing":
            # A publish is running: this try waits for it.
            await db.execute(update(Artifact).where(Artifact.id == str(artifact_id))
                             .values(refresh_retry_at=datetime.utcnow() + BUSY_DELAY))
            await db.commit()
            register_job(str(artifact_id), datetime.utcnow() + BUSY_DELAY)
        else:
            await cancel(db, artifact_id)  # replaced or not published: the chain ends
