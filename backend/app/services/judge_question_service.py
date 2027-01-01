"""An organization's own judge questions: who may write them and read them.

The organization's (``harness_id`` NULL) are asked about every answer and are
edited with ``manage_settings``. A harness's are asked about answers made with
that harness, next to the organization's, and are edited by its editors. Only
the people who can write questions see them: a list of what is checked helps
someone avoid the checks (app/core/decision_visibility.py).
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import AppError, ErrorCode
from app.models.harness import Harness
from app.models.judge import JudgeQuestion
from app.schemas.judge_schema import JudgeQuestionCreate, JudgeQuestions, JudgeQuestionSchema, JudgeQuestionUpdate

ORG = "default"   # the id the routes use for the organization's own questions
MAX_QUESTIONS = 10


class JudgeQuestionService:

    async def _rows(self, db: AsyncSession, organization, harness_id: Optional[str]) -> List[JudgeQuestion]:
        stmt = select(JudgeQuestion).where(
            JudgeQuestion.organization_id == str(organization.id), JudgeQuestion.deleted_at.is_(None),
            JudgeQuestion.harness_id.is_(None) if harness_id is None else JudgeQuestion.harness_id == str(harness_id))
        return list((await db.execute(
            stmt.order_by(JudgeQuestion.position, JudgeQuestion.created_at))).scalars().all())

    @staticmethod
    def _schema(row: JudgeQuestion) -> JudgeQuestionSchema:
        return JudgeQuestionSchema(id=str(row.id), source="harness" if row.harness_id else "organization",
                                   question=row.question, yes_when=row.yes_when)

    async def _harness(self, db: AsyncSession, organization, harness_id: str) -> Optional[Harness]:
        from app.services.harness_service import harness_service
        return None if harness_id == ORG else await harness_service.require(db, organization, harness_id)

    async def _can_edit(self, db: AsyncSession, organization, user, harness: Optional[Harness]) -> bool:
        from app.core.permission_resolver import resolve_permissions
        from app.services.harness_service import harness_service
        if harness is not None:
            return await harness_service.can_manage(db, organization, user, harness)
        resolved = await resolve_permissions(db, str(user.id), str(organization.id))
        return resolved.has_org_permission("manage_settings")

    async def _require_edit(self, db: AsyncSession, organization, user, harness: Optional[Harness]) -> None:
        if not await self._can_edit(db, organization, user, harness):
            raise AppError.forbidden(ErrorCode.HARNESS_FORBIDDEN, "You cannot change these judge questions.")

    async def list(self, db: AsyncSession, organization, user, harness_id: str) -> JudgeQuestions:
        from app.core.decision_visibility import may_see_decision_detail
        harness = await self._harness(db, organization, harness_id)
        can_edit = await self._can_edit(db, organization, user, harness)
        if not can_edit and not await may_see_decision_detail(db, user, organization):
            raise AppError.forbidden(ErrorCode.HARNESS_FORBIDDEN, "You cannot see these judge questions.")
        org_rows = await self._rows(db, organization, None)
        if harness is None:
            return JudgeQuestions(own=[self._schema(r) for r in org_rows], can_edit=can_edit, limit=MAX_QUESTIONS)
        own = await self._rows(db, organization, str(harness.id))
        return JudgeQuestions(own=[self._schema(r) for r in own], inherited=[self._schema(r) for r in org_rows],
                              can_edit=can_edit, limit=MAX_QUESTIONS)

    async def create(self, db: AsyncSession, organization, user, harness_id: str,
                     data: JudgeQuestionCreate) -> JudgeQuestionSchema:
        harness = await self._harness(db, organization, harness_id)
        await self._require_edit(db, organization, user, harness)
        existing = await self._rows(db, organization, str(harness.id) if harness else None)
        if len(existing) >= MAX_QUESTIONS:
            raise AppError(ErrorCode.JUDGE_QUESTION_LIMIT, f"At most {MAX_QUESTIONS} questions can be added here.",
                           status_code=422, params={"limit": MAX_QUESTIONS})
        row = JudgeQuestion(organization_id=str(organization.id), harness_id=str(harness.id) if harness else None,
                            question=data.question, yes_when=data.yes_when or None,
                            position=max((r.position or 0 for r in existing), default=-1) + 1)
        db.add(row)
        await db.commit()
        return self._schema(row)

    async def _require_row(self, db: AsyncSession, organization, user, question_id: str) -> JudgeQuestion:
        row = (await db.execute(select(JudgeQuestion).where(
            JudgeQuestion.id == str(question_id), JudgeQuestion.organization_id == str(organization.id),
            JudgeQuestion.deleted_at.is_(None)))).scalar_one_or_none()
        if row is None:
            raise AppError.not_found(ErrorCode.JUDGE_QUESTION_NOT_FOUND, "Question not found.")
        await self._require_edit(db, organization, user, await self._harness(db, organization, row.harness_id or ORG))
        return row

    async def update(self, db: AsyncSession, organization, user, question_id: str,
                     data: JudgeQuestionUpdate) -> JudgeQuestionSchema:
        """A question that now asks something else becomes a new question:
        results already stored under the old one keep saying what was asked."""
        row = await self._require_row(db, organization, user, question_id)
        sent = data.model_dump(exclude_unset=True)
        question = sent.get("question") or row.question
        yes_when = (sent["yes_when"] or None) if "yes_when" in sent else row.yes_when
        if question != row.question:
            row.deleted_at = datetime.utcnow()
            row = JudgeQuestion(organization_id=row.organization_id, harness_id=row.harness_id, position=row.position)
            db.add(row)
        row.question, row.yes_when = question, yes_when
        await db.commit()
        return self._schema(row)

    async def delete(self, db: AsyncSession, organization, user, question_id: str) -> JudgeQuestionSchema:
        row = await self._require_row(db, organization, user, question_id)
        row.deleted_at = datetime.utcnow()
        await db.commit()
        return self._schema(row)

    async def delete_for_harness(self, db: AsyncSession, organization, harness: Harness) -> None:
        """A deleted harness takes its own questions with it. No commit."""
        for row in await self._rows(db, organization, str(harness.id)):
            row.deleted_at = datetime.utcnow()


judge_question_service = JudgeQuestionService()
