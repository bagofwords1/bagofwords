"""The owner's Run of a conversation's dashboard, as a row of its refresh
history (refhist01).

Since the owner's Run queues one run job per chart (POST /reports/{id}/runs,
trigger "refresh") instead of the one blocking POST /reports/{id}/rerun, it
left no row in Settings -> Refreshes. It is one again: `start` opens a
"manual" row naming who ran it, the jobs it queues carry the row's id
(DashboardRunJob.prerun_id, as a scheduled pre-run's do), and `settle`
(the run-job sweep) finishes the row once all of them ended.

A reader's run writes their own rows, never the dashboard's: no row.
"""
import logging

from sqlalchemy import delete, select, update
from sqlalchemy.orm import lazyload

from app.models.dashboard_refresh_run import STATUS_RUNNING, DashboardRefreshRun
from app.models.dashboard_run_job import OPEN_STATUSES, STATUS_SUCCEEDED, DashboardRunJob

logger = logging.getLogger(__name__)

TRIGGER = "manual"


async def start(db, report, artifact_id: str | None, user) -> str | None:
    """The row of the owner's Run of the dashboard `artifact_id` (else the
    conversation's newest), or None when there is no dashboard or the row
    could not be written."""
    from app.services import dashboard_refresh_history as history

    try:
        dashboard = await history.dashboard_of_rerun(db, str(report.id), artifact_id)
    except Exception:
        logger.warning("Refresh history: no dashboard resolved for report %s", report.id, exc_info=True)
        return None
    if dashboard is None:
        return None
    return await history.start(artifact_id=dashboard[0], organization_id=dashboard[1], trigger=TRIGGER,
                               run_as_user_id=str(user.id), triggered_by_user_id=str(user.id),
                               report_id=str(report.id))


async def queued(run_id: str | None, charts: int) -> None:
    """How many charts the Run queued. None queued (every chart already
    running, or in its cooldown): nothing ran, so no row."""
    from app.services.dashboard_refresh_history import _write

    if not run_id:
        return

    async def work(session):
        if charts:
            await session.execute(update(DashboardRefreshRun).where(DashboardRefreshRun.id == run_id)
                                  .values(steps_total=charts))
        else:
            await session.execute(delete(DashboardRefreshRun).where(DashboardRefreshRun.id == run_id))

    try:
        await _write(work)
    except Exception:
        logger.warning("Refresh history row %s not updated", run_id, exc_info=True)


def _refreshed(job: DashboardRunJob) -> bool:
    return job.status == STATUS_SUCCEEDED and (job.result_status or "success") == "success"


async def settle(db) -> dict:
    """Finish the owner's Runs whose charts all ended (the run-job sweep)."""
    from app.services import dashboard_refresh_history as history

    finished = 0
    open_runs = (await db.execute(
        select(DashboardRefreshRun.id).where(
            DashboardRefreshRun.status == STATUS_RUNNING, DashboardRefreshRun.trigger == TRIGGER,
            DashboardRefreshRun.report_id.is_not(None), DashboardRefreshRun.window_end_at.is_(None))
    )).scalars().all()
    for run_id in open_runs:
        run_id = str(run_id)
        jobs = (await db.execute(
            select(DashboardRunJob).options(lazyload("*")).where(DashboardRunJob.prerun_id == run_id)
            .order_by(DashboardRunJob.queued_at).execution_options(populate_existing=True)
        )).scalars().all()
        # No job: a Run through the blocking /rerun, which finishes its own row.
        if not jobs or any(j.status in OPEN_STATUSES for j in jobs):
            continue
        succeeded = sum(1 for j in jobs if _refreshed(j))
        failed = len(jobs) - succeeded
        status, _ = history.draft_outcome(len(jobs), succeeded, failed)
        first_error = next((j.error for j in jobs if not _refreshed(j) and j.error), None)
        claimed = await db.execute(update(DashboardRefreshRun).where(
            DashboardRefreshRun.id == run_id, DashboardRefreshRun.status == STATUS_RUNNING)
            .values(status="finishing").execution_options(synchronize_session=False))
        await db.commit()
        if not claimed.rowcount:
            continue  # another worker finishes it
        await history.finish(run_id, status=status, steps_total=len(jobs), steps_succeeded=succeeded,
                             steps_failed=failed, error=first_error)
        finished += 1
    return {"owner_runs_finished": finished}
