"""Deleting a conversation.

"Delete" archives the report: its rows stay, it leaves every list. Deleted
singly, in bulk or with its project, it goes the same way (`retire`, then
`after_retire` once the caller committed):

- the conversation is no longer shared: link, people, groups;
- nothing starts it again: its scheduled tasks, webhooks, queued prompts,
  waits and check-ins stop;
- its published dashboards stay live, with their own link and schedule, and
  the others go with it (dashboard_lifecycle.settle_dashboards).

A deleted report can still be read by whoever could open it, but takes no more
writes (`assert_live`). What only narrows a dashboard still served from it
(unshare, unschedule) stays allowed.
"""
import asyncio
import logging
from datetime import datetime

from sqlalchemy import select, update

from app.core.scheduler import drop_job_async
from app.errors import AppError, ErrorCode
from app.models.completion import Completion
from app.models.report_share import ReportShare
from app.models.scheduled_prompt import ScheduledPrompt
from app.models.webhook import Webhook

logger = logging.getLogger(__name__)

DELETED_MESSAGE = "This report was deleted"


def is_deleted(report) -> bool:
    return report.status == "archived" or report.deleted_at is not None


def assert_live(report) -> None:
    """409 for a write to a deleted report. Call it after the access checks, so
    someone without access learns nothing about it."""
    if is_deleted(report):
        raise AppError.conflict(ErrorCode.REPORT_DELETED, DELETED_MESSAGE)


async def retire(db, reports: list) -> list[str]:
    """Archive these reports (not committed). Returns the ids of the scheduled
    jobs that go with them, for `after_retire`."""
    if not reports:
        return []
    from app.services.dashboard_lifecycle import settle_dashboards
    from app.services.scheduled_prompt_service import scheduled_prompt_service

    ids, now = [str(r.id) for r in reports], datetime.utcnow()
    for report in reports:
        report.status = "archived"
        report.conversation_share_enabled = False
        report.conversation_share_token = None
        report.conversation_visibility = "none"
    await settle_dashboards(db, ids)
    await db.execute(update(ReportShare).where(
        ReportShare.report_id.in_(ids), ReportShare.share_type == "conversation", ReportShare.deleted_at.is_(None),
    ).values(deleted_at=now).execution_options(synchronize_session=False))
    # Deleted, not only paused: a webhook nobody can reach any more must not
    # count towards the organization's limit.
    await db.execute(update(Webhook).where(
        Webhook.report_id.in_(ids), Webhook.deleted_at.is_(None),
    ).values(is_active=False, deleted_at=now).execution_options(synchronize_session=False))
    await db.execute(update(Completion).where(
        Completion.report_id.in_(ids), Completion.role == "user", Completion.status == "queued",
    ).values(status="cancelled").execution_options(synchronize_session=False))
    tasks = (await db.execute(select(ScheduledPrompt).where(
        ScheduledPrompt.report_id.in_(ids), ScheduledPrompt.deleted_at.is_(None)))).scalars().all()
    for task in tasks:
        task.deleted_at = now
    return [scheduled_prompt_service._job_id(str(task.id)) for task in tasks]


async def after_retire(db, report_ids: list, job_ids: list[str]) -> None:
    """After the commit: the jobs of what `retire` stopped. Nothing here fails
    the delete; a job left behind finds its row gone and removes itself."""
    if not report_ids:
        return
    await drop_job_async(*job_ids)
    from app.services.checkin_service import checkin_service
    from app.services.wait_service import wait_service

    try:
        await checkin_service.cancel_for_reports(db, list(report_ids))
    except Exception:
        logger.warning("Failed to cancel check-ins for deleted report(s): %s", report_ids, exc_info=True)
    try:
        await asyncio.to_thread(wait_service.cancel_waits_for_reports, list(report_ids))
    except Exception:
        logger.warning("Failed to cancel waits for deleted report(s): %s", report_ids, exc_info=True)
