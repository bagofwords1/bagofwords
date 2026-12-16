"""Background tool runs: status, stop, and "Run in background".

docs/design/background-tool-execution.md §4.5, §4.6, §4.8. The state lives on
the ``tool_executions`` row, so any worker can answer; the worker that holds a
job acts on the stamps these routes write.

Access mirrors the completion stop (``POST /api/completions/{id}/sigkill``):
``create_reports``, a report in the caller's organization, and the caller
started the run or owns the report (404 otherwise, so ids don't leak). Reading
status needs only view access to the report.
"""
from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import current_user
from app.core.permissions_decorator import requires_permission
from app.dependencies import get_async_db, get_current_organization
from app.models.organization import Organization
from app.models.report import Report
from app.models.user import User
from app.services import tool_job_service

router = APIRouter(tags=["tool_jobs"])


@router.get("/api/reports/{report_id}/tool_executions/{tool_execution_id}/status")
@requires_permission("view_reports", model=Report, owner_only=True)
async def get_tool_job_status(
    report_id: str,
    tool_execution_id: str,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """One row's run state (no blocks, no result): the card polls this every
    3 s while the step runs in the background."""
    te, _ae, _report = await tool_job_service.load_job_row(
        db, tool_execution_id, report_id=report_id, organization=organization,
    )
    return tool_job_service.status_payload(te)


@router.post("/api/reports/{report_id}/tool_executions/{tool_execution_id}/stop")
@requires_permission("create_reports")
async def stop_tool_job(
    report_id: str,
    tool_execution_id: str,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Stop a step running in the background. The agent is still woken, with
    status ``stopped``. 409 when the step is not running in the background."""
    te, ae, report = await tool_job_service.load_job_row(
        db, tool_execution_id, report_id=report_id, organization=organization,
    )
    tool_job_service.assert_run_owner(current_user, ae, report)
    return await tool_job_service.request_stop(db, te)


@router.post("/api/reports/{report_id}/tool_executions/{tool_execution_id}/background")
@requires_permission("create_reports")
async def move_tool_job_to_background(
    report_id: str,
    tool_execution_id: str,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """A person's "Run in background": the running step detaches within ~2 s
    and the turn goes on. 409 when the step is not backgroundable or not
    running inline."""
    te, ae, report = await tool_job_service.load_job_row(
        db, tool_execution_id, report_id=report_id, organization=organization,
    )
    tool_job_service.assert_run_owner(current_user, ae, report)
    return await tool_job_service.request_background(db, te, ae)
