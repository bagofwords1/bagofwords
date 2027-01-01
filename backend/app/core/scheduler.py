import asyncio
import contextlib
import os
import fcntl
import socket
import time
import logging
from datetime import datetime, timezone
from apscheduler.jobstores.base import JobLookupError
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.schedulers.base import STATE_STOPPED
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError
from app.settings.database import get_shared_database_engine

logger = logging.getLogger(__name__)

# Use the process's shared synchronous engine (same pool as SessionLocal)
_engine = get_shared_database_engine()

# A job-store write refused because SQLite is locked is tried again, waiting a
# little longer each time, at most this often and never past this many seconds
# (each try may itself wait for SQLite's busy timeout).
JOB_WRITE_ATTEMPTS = 5
JOB_WRITE_BACKOFF_SECONDS = 0.1
JOB_WRITE_DEADLINE_SECONDS = 40


def _is_sqlite_lock(error: Exception) -> bool:
    message = str(getattr(error, "orig", None) or error).lower()
    return "database is locked" in message or "database table is locked" in message


def _on_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


class RetryingJobStore(SQLAlchemyJobStore):
    """The job store, writing again when SQLite is briefly locked.

    Only a locked database is retried: every other error, and a lock that
    outlasts the tries, reaches the caller. On the event loop there is no
    retry, since the wait would stop every other request (and the lock may be
    held by one of them): callers there use `put_job_async` / `drop_job_async`,
    and the scheduler's own pass is retried by ResilientAsyncIOScheduler.
    """

    def _write(self, write, *args):
        started = time.monotonic()
        for attempt in range(1, JOB_WRITE_ATTEMPTS + 1):
            try:
                return write(*args)
            except OperationalError as e:
                if (not _is_sqlite_lock(e) or attempt == JOB_WRITE_ATTEMPTS or _on_event_loop()
                        or time.monotonic() - started > JOB_WRITE_DEADLINE_SECONDS):
                    raise
                logger.warning("Job store is locked; trying again (%d/%d)", attempt, JOB_WRITE_ATTEMPTS)
                time.sleep(JOB_WRITE_BACKOFF_SECONDS * 2 ** (attempt - 1))

    def add_job(self, job):
        return self._write(super().add_job, job)

    def update_job(self, job):
        return self._write(super().update_job, job)

    def remove_job(self, job_id):
        return self._write(super().remove_job, job_id)


jobstore = RetryingJobStore(
    engine=_engine,
    tablename='apscheduler_jobs'
)

class ResilientAsyncIOScheduler(AsyncIOScheduler):
    """AsyncIOScheduler whose wakeup loop survives a failing job-store write.

    APScheduler 3.x guards ``get_due_jobs`` but not the ``update_job`` /
    ``get_next_run_time`` calls later in ``_process_jobs``. When one of them
    raises (SQLite "database is locked" under write contention, a dropped
    Postgres connection), the exception escapes ``wakeup()``, the timer is never
    re-armed, and every scheduled job in this process stops until restart,
    with nothing logged by APScheduler itself. Here a failed pass is logged
    and retried after ``jobstore_retry_interval``; a job whose next run time
    could not be saved may fire again, which scheduled jobs already tolerate
    (claim_scheduled_run).

    A pass also never waits for a job being written from another thread
    (`put_job_async`), which would stop the event loop meanwhile: it comes back
    a moment later.
    """

    _BUSY_RETRY_SECONDS = 0.5

    def _process_jobs(self):
        if not self._jobstores_lock.acquire(blocking=False):
            return self._BUSY_RETRY_SECONDS
        try:
            return super()._process_jobs()
        except Exception:
            logger.exception(
                "Scheduler pass failed; retrying in %ss", self.jobstore_retry_interval
            )
            return self.jobstore_retry_interval
        finally:
            self._jobstores_lock.release()


scheduler = ResilientAsyncIOScheduler(
    jobstores={
        'default': jobstore
    }
)



# ── writing jobs ─────────────────────────────────────────────────────────────
#
# A job mirrors a row. Commit the row first, then write the job, off the event
# loop: the job store has its own connection, so on SQLite a job written while
# the request's transaction is open waits for the lock that request holds.

def put_job(job_id: str, func, trigger, **options) -> None:
    """Add the job, or replace the one with this id."""
    if scheduler.state == STATE_STOPPED:
        # A scheduler not started yet keeps every add, replace_existing or not.
        drop_job(job_id)
    scheduler.add_job(func=func, trigger=trigger, id=job_id, replace_existing=True, **options)


def drop_job(job_id: str) -> None:
    """Remove the job; one that is not there is fine."""
    with contextlib.suppress(JobLookupError):
        scheduler.remove_job(job_id=job_id)


async def put_job_async(job_id: str, func, trigger, **options) -> bool:
    """`put_job` for a request whose row is already committed. A store that
    refuses is logged (False), not raised: the row is what counts, and the
    leader's periodic check puts the job right."""
    return await write_jobs_async(put_job, job_id, func, trigger, **options)


async def drop_job_async(*job_ids: str) -> bool:
    """`drop_job` for a request whose rows are already committed; see
    `put_job_async`."""
    ok = True
    for job_id in job_ids:
        ok = await write_jobs_async(drop_job, job_id) and ok
    return ok


async def write_jobs_async(write, job_id: str, *args, **kwargs) -> bool:
    try:
        await asyncio.to_thread(write, job_id, *args, **kwargs)
        return True
    except Exception:
        logger.exception("Scheduled job %s was not written; the periodic check will correct it", job_id)
        return False


# ── cron ─────────────────────────────────────────────────────────────────────

_CRON_DOW_NUM_TO_NAME = {
    '0': 'sun', '1': 'mon', '2': 'tue', '3': 'wed',
    '4': 'thu', '5': 'fri', '6': 'sat', '7': 'sun',
}


def cron_dow_to_apscheduler(dow: str) -> str:
    """Translate a standard-cron day-of-week field into APScheduler's naming.

    Standard cron numbers weekdays 0=Sun..6=Sat (7=Sun too). APScheduler's
    numeric ``day_of_week`` instead uses 0=Mon..6=Sun, so feeding a standard
    cron number straight in shifts every weekday by one (e.g. Sunday '0' would
    fire Monday). We map numbers to APScheduler's unambiguous weekday NAMES
    (sun..sat) so the schedule means the same day in both conventions.

    Handles '*', comma lists ('0,6'), ranges ('1-5'); leaves names and step
    expressions ('*/2') untouched. APScheduler's week starts on Monday and it
    refuses a range that crosses the week's end, so a range from Sunday ('0-6')
    becomes 'sun,mon-sat'. The stored cron string is unchanged — this only
    adjusts the value handed to APScheduler at registration time.
    """
    if not dow or dow == '*' or '/' in dow:
        return dow

    def _map(token: str) -> str:
        t = token.strip().lower()
        return _CRON_DOW_NUM_TO_NAME.get(t, t)

    def _part(token: str) -> str:
        if '-' in token:
            first, last = (_map(t) for t in token.split('-', 1))
            if first == 'sun' and last != 'sun' and last in _CRON_DOW_NUM_TO_NAME.values():
                return f"sun,mon-{last}"
            return f"{first}-{last}"
        return _map(token)

    return ','.join(_part(t) for t in dow.split(','))


INVALID_CRON = "Invalid cron schedule"


def is_unschedule(expression) -> bool:
    """The values clients send for "no schedule"."""
    return not expression or (
        isinstance(expression, str) and expression.strip().lower() in {"", "none", "null", "false"})


def cron_fields(expression) -> dict | None:
    """APScheduler's cron arguments for a stored cron; None for no schedule.
    ValueError when it is not a cron.

    A 6-field cron saved before `validate_cron` refused them keeps running, at
    its minute: the leading seconds field is dropped. The fields themselves are
    not checked here (CronTrigger does that).
    """
    if is_unschedule(expression):
        return None
    parts = str(expression).split()
    if len(parts) == 6:
        parts = parts[1:]
    if len(parts) != 5:
        raise ValueError(INVALID_CRON)
    minute, hour, day, month, day_of_week = parts
    return {'minute': minute, 'hour': hour, 'day': day, 'month': month,
            'day_of_week': cron_dow_to_apscheduler(day_of_week)}


def validate_cron(expression) -> dict | None:
    """The one check for a cron someone sends, run before anything is saved:
    five fields (nothing below a minute), each in range, and a date that comes
    (February 31 never does). Returns `cron_fields`; None to unschedule.
    ValueError otherwise."""
    if is_unschedule(expression):
        return None
    if len(str(expression).split()) != 5:
        raise ValueError(INVALID_CRON)
    fields = cron_fields(expression)
    try:
        trigger = CronTrigger(**fields, timezone=timezone.utc)
        comes = trigger.get_next_fire_time(None, datetime.now(timezone.utc)) is not None
    except (ValueError, TypeError, AttributeError) as e:
        raise ValueError(INVALID_CRON) from e
    if not comes:
        raise ValueError(INVALID_CRON)
    return fields


_LEADER_LOCK_FD = None


def try_acquire_scheduler_leader() -> bool:
    """Return True if this process wins the scheduler leader lock.

    Multi-worker uvicorn deployments otherwise run every scheduled job N
    times (once per worker), which is what turns warmup jobs into resource
    storms at customer sites. The lock is held for the lifetime of the
    process — a crashed leader releases the flock and the next worker to
    start wins on its next startup.

    Override via BOW_SCHEDULER_LEADER=1 to force-enable (useful when running
    a dedicated scheduler sidecar) or BOW_SCHEDULER_DISABLED=1 to opt out.
    """
    if os.environ.get("BOW_SCHEDULER_DISABLED") == "1":
        return False
    if os.environ.get("BOW_SCHEDULER_LEADER") == "1":
        return True

    global _LEADER_LOCK_FD
    lock_path = os.environ.get("BOW_SCHEDULER_LOCK_PATH", "/tmp/bow-scheduler.lock")
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _LEADER_LOCK_FD = fd  # keep fd alive for process lifetime
        return True
    except (OSError, BlockingIOError):
        return False


# Dedup window for scheduled-run claims, in seconds. A single scheduled fire
# may be executed by every uvicorn worker (and every replica) because all of
# them run an AsyncIOScheduler against the SAME shared job store — APScheduler
# 3.x does not coordinate execution across schedulers. We make execution
# idempotent by having each fire atomically *claim* its run row; only the
# winner proceeds, the rest skip. The claim key buckets the wall-clock fire
# time to this window so the near-simultaneous fires across workers (which are
# milliseconds apart) collapse to one key, while genuinely distinct fires never
# do. Every BoW schedule is cron-based (≥60s between fires) and the global
# maintenance jobs run hourly/daily, so a 30s window has a comfortable >=2x
# margin over the minimum real interval while dwarfing cross-worker jitter.
SCHEDULED_RUN_CLAIM_WINDOW_SECONDS = 30


def claim_scheduled_run(job_id: str, window_seconds: int = SCHEDULED_RUN_CLAIM_WINDOW_SECONDS) -> bool:
    """Atomically claim a scheduled fire so exactly one worker executes it.

    Returns True if THIS process won the claim (and must run the job body),
    False if another worker already claimed this fire (and we must skip).

    Coordination lives in the shared application database, so this is correct
    across uvicorn workers AND across replicas/containers/pods — unlike the
    per-host file lock above. The unique constraint on
    (job_id, run_bucket) is the arbiter: the first INSERT wins, concurrent
    INSERTs for the same bucket raise IntegrityError and lose.

    Fail-open: if the claim table is missing or the DB errors, we return True
    so the job still runs (better an occasional duplicate than a silently
    dropped scheduled run). This keeps the change safe to deploy ahead of the
    migration and resilient to transient DB hiccups.

    Synchronous on purpose (one tiny INSERT); async callers should off-load it
    with ``await asyncio.to_thread(claim_scheduled_run, job_id)`` so the event
    loop is never blocked.
    """
    bucket = int(time.time() // window_seconds * window_seconds)
    claimant = f"{socket.gethostname()}:{os.getpid()}"
    try:
        with _engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO scheduled_job_runs (job_id, run_bucket, claimed_by, claimed_at) "
                    "VALUES (:jid, :bucket, :by, :at)"
                ),
                {"jid": job_id, "bucket": bucket, "by": claimant, "at": datetime.utcnow()},
            )
    except IntegrityError:
        logger.info("Scheduled run %s @bucket %s already claimed — skipping in %s", job_id, bucket, claimant)
        return False
    except Exception as e:  # table missing / transient DB error -> fail open
        logger.warning("claim_scheduled_run(%s) failed open (%s): %s", job_id, type(e).__name__, e)
        return True

    # Won the claim. Opportunistically prune this job's old claim rows so the
    # table stays bounded (one row per fire would otherwise grow forever).
    try:
        cutoff = bucket - 7 * 24 * 3600
        with _engine.begin() as conn:
            conn.execute(
                text("DELETE FROM scheduled_job_runs WHERE job_id = :jid AND run_bucket < :cutoff"),
                {"jid": job_id, "cutoff": cutoff},
            )
    except Exception:
        pass
    return True
