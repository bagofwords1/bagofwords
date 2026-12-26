"""A person's answer to an instruction the overfit check rejected.

Whoever can open the conversation may answer, as with the Accept / Reject
buttons on staged instructions: the authority that counts is over the
instruction's scope, and the service checks it.
"""
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import current_user
from app.core.permissions_decorator import requires_permission
from app.dependencies import get_async_db, get_current_organization
from app.ee.audit.service import audit_service
from app.models.organization import Organization
from app.models.report import Report
from app.models.user import User
from app.services import tool_job_service
from app.services.instruction_override_service import resolve_rejected_instruction

router = APIRouter(tags=["instructions"])


class RejectedInstructionAnswer(BaseModel):
    action: Literal["accept", "dismiss"]


@router.post("/api/reports/{report_id}/tool_executions/{tool_execution_id}/rejected_instruction")
@requires_permission("view_reports", model=Report, owner_only=True)
async def answer_rejected_instruction(
    report_id: str,
    tool_execution_id: str,
    body: RejectedInstructionAnswer,
    request: Request,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db),
):
    """Accept (create and publish) or dismiss an instruction rejected as overfit."""
    te, _ae, _report = await tool_job_service.load_job_row(
        db, tool_execution_id, report_id=report_id, organization=organization,
    )
    answer = await resolve_rejected_instruction(
        db, te, action=body.action, organization=organization, current_user=current_user,
    )
    try:
        await audit_service.log(
            db=db, organization_id=organization.id,
            action=f"instruction.overfit_{answer['state']}",
            user_id=current_user.id, resource_type="instruction",
            resource_id=answer["instruction_id"],
            details={"tool_execution_id": tool_execution_id, "report_id": report_id}, request=request,
        )
    except Exception:
        pass
    return answer
