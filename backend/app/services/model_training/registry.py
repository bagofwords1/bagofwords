"""Bind one immutable trained head to a scoped, explicit llm.decide model."""

import asyncio

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import defer

from app.models.llm_model import LLMModel
from app.models.llm_provider import LLMProvider
from app.models.model_training import ModelTrainingRun
from app.services.model_training import decision


async def register(db, org, run):
    if not run.decision_head or run.decision_head.get("revision") != decision.REVISION:
        raise ValueError("Create a fresh Qwen training draft")
    provider_query = select(LLMProvider).where(
        LLMProvider.organization_id == org.id,
        LLMProvider.provider_type == decision.PROVIDER,
        LLMProvider.deleted_at.is_(None),
    )
    provider = await db.scalar(provider_query)
    if not provider:
        try:
            async with db.begin_nested():
                provider = LLMProvider(
                    organization_id=org.id,
                    provider_type=decision.PROVIDER,
                    name="BOW · Qwen",
                    is_enabled=True,
                    use_preset_credentials=False,
                )
                db.add(provider)
                await db.flush()
        except IntegrityError:
            provider = await db.scalar(provider_query)
    if not provider or not provider.is_enabled:
        raise ValueError("The local decision provider is unavailable")
    model = await db.get(LLMModel, run.id)
    if not model:
        labels = run.decision_head["classes"]
        types = ["choice"]
        if set(labels) == {"True", "False"}:
            types.append("predicate")
        if all(label.lstrip("-").isdecimal() and label.isascii() for label in labels):
            types.append("score")
        model = LLMModel(
            id=run.id,
            organization_id=org.id,
            provider_id=provider.id,
            name=run.name,
            model_id="bow-decision-" + run.id,
            model_kind="decision",
            is_custom=True,
            is_restricted=True,
            context_window_tokens=2048,
            config={
                "training_agent_ids": run.agent_ids,
                "question_types": types,
                "max_questions": 1,
                "input_columns": run.recipe["input_columns"],
                "question": run.recipe["question"],
                "labels": labels,
            },
        )
        try:
            async with db.begin_nested():
                db.add(model)
                await db.flush()
        except IntegrityError:
            model = await db.get(LLMModel, run.id)
    if not model or model.provider_id != provider.id or model.deleted_at:
        raise ValueError("Decision model unavailable")
    model.is_enabled = True
    run.status = "ready"
    run.output_model_id = model.id
    await db.commit()
    await db.refresh(run)
    return run


async def authorized(db, org, user, report_id, model_id, *, load=False):
    from fastapi import HTTPException

    from app.models.report import Report
    from app.services.model_training.service import authorize

    if org is None or user is None or not report_id:
        return None
    from app.services.model_training import access
    if not access.enabled(org.settings):
        return None
    report = await db.get(Report, report_id)
    if not report or report.organization_id != org.id:
        return None
    query = (
        select(ModelTrainingRun)
        .join(LLMModel, LLMModel.id == ModelTrainingRun.output_model_id)
        .join(LLMProvider, LLMModel.provider_id == LLMProvider.id)
        .where(
            ModelTrainingRun.id == model_id,
            ModelTrainingRun.organization_id == org.id,
            ModelTrainingRun.status == "ready",
            ModelTrainingRun.deleted_at.is_(None),
            LLMModel.id == model_id,
            LLMModel.organization_id == org.id,
            LLMModel.is_enabled.is_(True),
            LLMModel.deleted_at.is_(None),
            LLMProvider.organization_id == org.id,
            LLMProvider.provider_type == decision.PROVIDER,
            LLMProvider.is_enabled.is_(True),
            LLMProvider.deleted_at.is_(None),
        )
        .options(defer(ModelTrainingRun.dataset))
    )
    if not load:
        query = query.options(defer(ModelTrainingRun.decision_head))
    run = await db.scalar(query)
    if not run:
        return None
    try:
        from app.core.permission_resolver import resolve_permissions
        from app.services.model_training import scope

        await authorize(db, org, user, run.agent_ids, permission=None)
        rights = await resolve_permissions(db, user.id, org.id)
        grant = scope.TRAIN if scope.permits(rights, run.agent_ids, scope.TRAIN) else scope.MANAGE
        if not await scope.includes(db, org, user, report, run.agent_ids, grant):
            return None
    except HTTPException:
        return None
    return run


async def resolve(helper, model_id, questions, values):
    from app.ai.code_execution.sandbox_llm import SandboxLLMError
    from app.dependencies import async_session_maker
    from app.models.organization import Organization
    from app.models.user import User

    async with async_session_maker() as db:
        org = await db.get(Organization, helper.organization_id)
        user = await db.get(User, helper.user_id) if helper.user_id else None
        run = await authorized(db, org, user, helper.report_id, model_id, load=True)
        if run is None:
            raise SandboxLLMError("The trained model is no longer available in this agent scope")
        if len(questions) != 1:
            raise SandboxLLMError("Ask the one question trained for this model")
        try:
            decision.validate_call(run.decision_head, run.recipe, next(iter(questions.values())), values)
        except ValueError as exc:
            raise SandboxLLMError(str(exc)) from exc
        return run.decision_head


async def score(head, questions, values, missing, on_answer, progress):
    from app.ai.code_execution.sandbox_llm import SandboxLLMError, question_decision_answer

    name, question = next(iter(questions.items()))
    indices = list(missing)
    for start in range(0, len(indices), decision.BATCH):
        batch = indices[start : start + decision.BATCH]
        try:
            result = await asyncio.to_thread(decision.probabilities, head, [values[i] for i in batch])
        except ValueError as exc:
            raise SandboxLLMError(str(exc)) from exc
        progress.requests += 1
        for i, probs in zip(batch, result, strict=True):
            scores = dict(zip(head["classes"], probs.tolist(), strict=True))
            raw = {
                "type": question["type"],
                "choice": max(scores, key=scores.get),
                "probability": scores.get("True"),
                "probabilities": [
                    {"value": int(k) - question["low"] if question["type"] == "score" else k, "probability": v}
                    for k, v in scores.items()
                ],
            }
            on_answer(i, name, question_decision_answer(question, raw))
            progress.advance()
    return progress.requests
