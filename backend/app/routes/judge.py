"""The live judge: the questions an organization adds to it, and its models.

`harness_id` is a harness, or "default" for the organization's own questions.
`view_reports` is the baseline every member holds; who may read or change
questions depends on the harness and is checked in judge_question_service.
"""
from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import current_user
from app.core.permissions_decorator import requires_permission
from app.dependencies import get_async_db, get_current_organization
from app.ee.audit.service import audit_service
from app.models.organization import Organization
from app.models.user import User
from app.schemas.judge_schema import (
    JudgeModels, JudgeQuestionCreate, JudgeQuestions, JudgeQuestionSchema, JudgeQuestionUpdate,
)
from app.services import run_judge_service
from app.services.judge_question_service import judge_question_service

router = APIRouter(tags=["judge"])


async def _audit(db, organization, user, action: str, question: JudgeQuestionSchema, request: Request):
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action=action, user_id=user.id, resource_type="judge_question",
            resource_id=question.id, details={"question": question.question, "source": question.source},
            request=request)
    except Exception:
        pass


@router.get("/judge/models", response_model=JudgeModels)
@requires_permission("manage_settings")
async def list_judge_models(
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    return await run_judge_service.model_choices(db, organization)


@router.get("/harnesses/{harness_id}/judge-questions", response_model=JudgeQuestions)
@requires_permission("view_reports")
async def list_judge_questions(
    harness_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    return await judge_question_service.list(db, organization, current_user, harness_id.strip())


@router.post("/harnesses/{harness_id}/judge-questions", response_model=JudgeQuestionSchema)
@requires_permission("view_reports")
async def create_judge_question(
    harness_id: str,
    data: JudgeQuestionCreate,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    created = await judge_question_service.create(db, organization, current_user, harness_id.strip(), data)
    await _audit(db, organization, current_user, "judge.question_created", created, request)
    return created


@router.put("/judge/questions/{question_id}", response_model=JudgeQuestionSchema)
@requires_permission("view_reports")
async def update_judge_question(
    question_id: str,
    data: JudgeQuestionUpdate,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    updated = await judge_question_service.update(db, organization, current_user, question_id.strip(), data)
    await _audit(db, organization, current_user, "judge.question_updated", updated, request)
    return updated


@router.delete("/judge/questions/{question_id}")
@requires_permission("view_reports")
async def delete_judge_question(
    question_id: str,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    deleted = await judge_question_service.delete(db, organization, current_user, question_id.strip())
    await _audit(db, organization, current_user, "judge.question_deleted", deleted, request)
    return {"success": True}
