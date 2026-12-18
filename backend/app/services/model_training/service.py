import asyncio
import hashlib
import json
import random
import re
from collections import Counter
from datetime import UTC

from botocore.exceptions import ClientError
from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased, defer

from app.core.permission_resolver import resolve_permissions
from app.models.agent_execution import AgentExecution, execution_exposed_agents
from app.models.completion import Completion
from app.models.context_snapshot import ContextSnapshot
from app.models.data_source import DataSource
from app.models.eval import TestCase, TestSuite
from app.models.llm_model import LLMModel
from app.models.llm_provider import LLMProvider
from app.models.model_training import ModelTrainingRun
from app.models.plan_decision import PlanDecision
from app.services.connected_application_service import agent_ceiling
from app.services.model_training import aws, baselines, comparisons, decision, jobs, registry, steps

HEAD_EPOCHS, HEAD_PATIENCE, HEAD_RATES = 300, 25, [0.001, 0.003, 0.01]


async def authorize(db, org, user, ids, permission="manage"):
    ids = set(map(str, ids))
    valid = set(
        (
            await db.scalars(
                select(DataSource.id).where(
                    DataSource.organization_id == org.id, DataSource.deleted_at.is_(None), DataSource.id.in_(ids)
                )
            )
        ).all()
    )
    ceiling = await agent_ceiling(db, org.id)
    permissions = await resolve_permissions(db, str(user.id), str(org.id))
    if (
        not ids
        or (ceiling is not None and not ids.issubset(ceiling))
        or valid != ids
        or not all(permissions.has_resource_permission("data_source", i, permission) for i in ids)
    ):
        raise HTTPException(403, "Access required for every selected agent")


async def provider_for(db, org):
    provider = (
        (
            await db.scalars(
                select(LLMProvider)
                .where(
                    LLMProvider.organization_id == org.id,
                    LLMProvider.provider_type == "sagemaker",
                    LLMProvider.deleted_at.is_(None),
                    LLMProvider.is_enabled.is_(True),
                )
                .order_by(LLMProvider.created_at)
                .limit(1)
            )
        )
        .unique()
        .first()
    )
    if provider is None:
        raise HTTPException(409, "Configure SageMaker on the Models page first")
    return provider


async def reviewed_examples(db, org, user, agents, *, execution_ids=None):
    exposure = execution_exposed_agents
    head = aliased(Completion)
    held_back = (
        select(AgentExecution.report_id)
        .join(TestCase, TestCase.source_agent_execution_id == AgentExecution.id)
        .where(AgentExecution.organization_id == org.id, AgentExecution.report_id.is_not(None))
    )
    # Authored evals can also have completion provenance or copy a prompt without a trace link.
    held_back_completions = select(Completion.report_id).join(TestCase, TestCase.source_completion_id == Completion.id)
    held_back_prompts = {
        " ".join(str(prompt.get("content") or "").casefold().split())
        for prompt in await db.scalars(
            select(TestCase.prompt_json).join(TestSuite).where(TestSuite.organization_id == org.id)
        )
        if isinstance(prompt, dict)
    }
    query = (
        select(
            AgentExecution.id,
            AgentExecution.report_id,
            head.prompt,
            head.judge_json,
            func.coalesce(func.nullif(PlanDecision.final_answer, ""), PlanDecision.assistant),
            ContextSnapshot.prompt_text,
        )
        .join(Completion, Completion.id == AgentExecution.completion_id)
        .join(head, head.id == Completion.parent_id)
        .join(PlanDecision, PlanDecision.agent_execution_id == AgentExecution.id)
        .outerjoin(ContextSnapshot, ContextSnapshot.id == PlanDecision.context_snapshot_id)
        .where(
            AgentExecution.organization_id == org.id,
            AgentExecution.user_id == user.id,
            AgentExecution.is_eval_run.is_(False),
            AgentExecution.report_id.not_in(held_back),
            AgentExecution.report_id.not_in(held_back_completions),
            AgentExecution.feedback_direction.is_distinct_from(-1),
            head.response_score >= 4,
            AgentExecution.status == "success",
            PlanDecision.analysis_complete.is_(True),
            PlanDecision.phase.is_(None),
            select(exposure.c.execution_id)
            .where(exposure.c.execution_id == AgentExecution.id, exposure.c.agent_id.in_(agents))
            .exists(),
            ~select(exposure.c.execution_id)
            .where(exposure.c.execution_id == AgentExecution.id, exposure.c.agent_id.not_in(agents))
            .exists(),
        )
        .order_by(AgentExecution.created_at.desc())
    )
    query = query.where(AgentExecution.id.in_(execution_ids)) if execution_ids is not None else query.limit(500)
    rows = []
    for execution_id, report_id, prompt, judgment, answer, context in (await db.execute(query)).all():
        score = ((judgment or {}).get("response") or {}).get("score")
        question = prompt.get("content") if isinstance(prompt, dict) else None
        if not isinstance(score, (int, float)) or score < 4 or not isinstance(question, str):
            continue
        if " ".join(question.casefold().split()) in held_back_prompts:
            continue
        if execution_ids is None and context and context.strip() != question.strip():
            question += "\n" + context
        rows.append((str(report_id), question, answer, str(execution_id)))
    return rows


def split_examples(rows):
    groups = {}
    seen = set()
    for group, prompt, answer, execution in rows:
        if not prompt or not answer or len(prompt) > 12000 or len(answer) > 12000:
            continue
        key = " ".join(prompt.casefold().split())
        if key in seen:
            continue
        seen.add(key)
        groups.setdefault(group, []).append(
            {
                "source_execution_id": execution,
                "messages": [{"role": "user", "content": prompt}, {"role": "assistant", "content": answer}],
            }
        )
    keys = sorted(groups)
    if len(keys) < 3:
        raise HTTPException(422, "Provide at least three distinct conversations or authored examples")
    random.Random(17).shuffle(keys)
    size = max(1, len(keys) // 10)
    return [
        dict(row, split="test" if i < size else "validation" if i < 2 * size else "train")
        for i, k in enumerate(keys)
        for row in groups[k]
    ]


async def prepare(db, org, user, report, spec):
    agents = sorted(set(spec.agent_ids or report.focused_data_source_ids or []))
    await authorize(db, org, user, agents)
    if not set(agents).issubset(set(report.focused_data_source_ids or [])):
        raise HTTPException(422, "Focus the training conversation on the selected agents first")
    local = spec.model_type == "decision"
    provider = None if local else await provider_for(db, org)
    cfg = {} if local else provider.additional_config
    recipe = (
        {
            "max_seconds": spec.recipe.max_seconds,
            "engine": spec.engine,
            "base_model": decision.BASE_MODEL if spec.engine == "qwen" else "Hashed words · logistic regression",
            "revision": decision.REVISION if spec.engine == "qwen" else None,
            # The LoRA recipe caps epochs at 5, which leaves a head underfit.
            # An explicit recipe value is still honored for older callers.
            "max_epochs": spec.max_epochs
            or (spec.recipe.epochs if "epochs" in spec.recipe.model_fields_set else HEAD_EPOCHS),
            "patience": spec.patience or HEAD_PATIENCE,
            "learning_rates": spec.learning_rates
            or ([spec.recipe.learning_rate] if "learning_rate" in spec.recipe.model_fields_set else HEAD_RATES),
            "compute_hourly_usd": spec.compute_hourly_usd,
            "question": spec.question or spec.target_column,
        }
        if local
        else {
            **spec.recipe.model_dump(),
            "base_model": cfg["base_model"],
            "revision": cfg["revision"],
            "context_window": cfg.get("context_window", 2048),
        }
    )
    recipe["model_type"] = spec.model_type
    quality = {}
    if spec.step_id:
        rows, access = await steps.read_rows(db, org, user, report, spec.step_id, agents)
        if (
            access
            and not spec.run_id_column
            and (access.get("scope_ids") is None or not set(access["scope_ids"]).issubset(agents))
        ):
            raise HTTPException(403, "Choose a Step scoped to the selected agents")
        if access and not spec.run_id_column:
            # Eval cases are held out by run and report. A query that dropped
            # both columns cannot be checked, so it is refused, not trusted.
            if not all(isinstance(r.get("run_id"), str) or isinstance(r.get("report_id"), str) for r in rows):
                raise ValueError(
                    "This Step reads BOW history without run_id or report_id, so eval cases cannot be held out. "
                    "Keep one of them in create_data."
                )
            eligible_rows = await steps.reserve_evals(db, org, rows)
            quality["reserved_evals"] = len(rows) - len(eligible_rows)
            rows = eligible_rows
        if spec.run_id_column:
            ids = [row.get(spec.run_id_column) for row in rows]
            if not all(isinstance(value, str) and value for value in ids):
                raise ValueError("Select a column of execution IDs")
            eligible = await reviewed_examples(db, org, user, agents, execution_ids=ids)
            dataset = await steps.trajectories(db, rows, spec.run_id_column, eligible)
        else:
            if local:
                missing = sum(r.get(spec.target_column) is None for r in rows)
                if missing:
                    raise ValueError(
                        f"{missing} of {len(rows)} rows lack a target. Retry labeling, correct or exclude them in create_data."
                    )
            dataset = steps.from_rows(rows, spec)
            if local:
                labels = Counter(r["label"] for r in dataset)
                if not 2 <= len(labels) <= 64:
                    raise ValueError("Choose a target containing 2–64 labels")
                quality.update(
                    labels=dict(labels),
                    coverage={
                        key: sum(key in row for row in dataset)
                        for key, column in (("teacher", spec.teacher_column), ("baseline", spec.baseline_column))
                        if column
                    },
                    duplicates=len(rows) - len(dataset),
                    low_confidence=sum(r.get("confidence", 1) < 0.8 for r in dataset),
                    missing_train_labels=sorted(set(labels) - {r["label"] for r in dataset if r["split"] == "train"}),
                )
                recipe.update(
                    spec.model_dump(include={"confidence_column", "teacher_column", "baseline_column", "label_source"})
                )
                recipe["primary_metric"] = baselines.primary_metric(labels)
                if spec.engine == "qwen":
                    # Said at the draft, so nobody waits on a job that cannot start.
                    quality["engine_ready"] = decision.available()
                    counts = await asyncio.to_thread(decision.token_counts, [r["inputs"] for r in dataset])
                    if counts is None:
                        quality["length_check"] = "unavailable"
                    else:
                        over = sum(c > decision.LIMIT for c in counts)
                        if over:
                            raise ValueError(
                                f"{over} of {len(counts)} examples exceed {decision.LIMIT} tokens "
                                f"(longest {max(counts)}). Select shorter evidence in create_data."
                            )
                        quality["tokens"] = {"max": max(counts), "mean": sum(counts) / len(counts)}
                if not quality["missing_train_labels"]:
                    quality["baselines"] = await asyncio.to_thread(baselines.evaluate, dataset)
        recipe.update(
            spec.model_dump(
                include={
                    "step_id",
                    "input_columns",
                    "target_column",
                    "group_column",
                    "messages_column",
                    "run_id_column",
                }
            )
        )
    else:
        pairs = await reviewed_examples(db, org, user, agents) if spec.include_reviewed_traces is not False else []
        for sample in spec.examples:
            pairs.append((hashlib.sha256(sample.question.encode()).hexdigest(), sample.question, sample.answer, None))
        dataset = split_examples(pairs)
    recipe["dataset_version"] = hashlib.sha256(
        json.dumps(dataset, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()[:12]
    sensitive = re.compile(
        r"(?i)\b(?:AKIA[A-Z0-9]{16}|sk-[a-z0-9_-]{20,}|[\w.+-]+@[\w.-]+\.\w+|bearer\s+[a-z0-9._-]{12,})"
    )
    quality["flagged"] = sum(bool(sensitive.search(json.dumps(r, ensure_ascii=False))) for r in dataset)
    run = ModelTrainingRun(
        organization_id=org.id,
        report_id=report.id,
        created_by=user.id,
        provider_id=provider.id if provider else None,
        name=spec.name,
        agent_ids=agents,
        recipe=recipe,
        dataset=dataset,
        status="draft",
        metrics={
            **quality,
            "samples": dict(Counter(r["split"] for r in dataset)),
            "max_training_usd": (
                spec.compute_hourly_usd * recipe["max_seconds"] / 3600 if spec.compute_hourly_usd else None
            )
            if local
            else cfg["training_hourly_usd"] * recipe["max_seconds"] / 3600,
            "monthly_cases": spec.monthly_cases,
            "baseline_cost_per_case_usd": spec.baseline_cost_per_case_usd,
            "endpoint_hourly_usd": cfg.get("endpoint_hourly_usd"),
            "training_hourly_usd": cfg.get("training_hourly_usd"),
        },
    )
    if spec.compare_models:
        _, models = await comparisons.catalog(db, org, user, run)
        selected = comparisons.resolve(models, spec.compare_models)
        tokens = comparisons.estimated_tokens(run)
        run.recipe = {**run.recipe, "compare_models": [comparisons.descriptor(m) for m in selected]}
        run.metrics = {
            **run.metrics,
            "comparison_estimates": [
                {"id": m.record_id, "name": m.name, "estimated_usd": comparisons.estimate(tokens, m)} for m in selected
            ],
        }
    db.add(run)
    await db.commit()
    await db.refresh(run)
    return run


async def get_run(db, org, user, run_id, *, with_dataset=False):
    run = await db.scalar(
        select(ModelTrainingRun)
        .options(*([] if with_dataset else [defer(ModelTrainingRun.dataset)]))
        .where(
            ModelTrainingRun.organization_id == org.id,
            ModelTrainingRun.id == run_id,
            ModelTrainingRun.deleted_at.is_(None),
        )
    )
    if run is None:
        raise HTTPException(404, "Training run unavailable")
    await authorize(db, org, user, run.agent_ids)
    return run


def gate(run):
    """The deployment verdict for a finished run, or None while there is nothing to judge."""
    if run.status in ("draft", "submitting", "training", "failed", "stopped"):
        return None
    return {**baselines.verdict(run.recipe, run.metrics), "override": run.metrics.get("gate_override")}


async def require_gate(db, user, run, action, reason):
    """Refuse to ship a run that did not earn it, unless someone owns the decision in writing."""
    verdict = gate(run) or {"passed": False, "reason": "not_evaluated"}
    if verdict["passed"] or verdict.get("override"):
        return
    if not reason:
        raise HTTPException(
            409,
            f"This model did not pass its baseline check ({verdict['reason']}). "
            "Report the comparison to the user. To proceed anyway they must give a reason: pass it as override_reason.",
        )
    from datetime import datetime

    run.metrics = {
        **run.metrics,
        "gate_override": {
            "user_id": str(user.id),
            "reason": reason,
            "action": action,
            "verdict": verdict["reason"],
            "at": datetime.now(UTC).isoformat(),
        },
    }
    await db.commit()
    await db.refresh(run)


def view(run):
    return {
        "gate": gate(run),
        **_view(run),
    }


def _view(run):
    return {
        k: comparisons.public_metrics(comparisons.expire(run.metrics)) if k == "metrics" else getattr(run, k)
        for k in (
            "id",
            "name",
            "report_id",
            "agent_ids",
            "status",
            "recipe",
            "metrics",
            "failure",
            "output_model_id",
            "created_at",
            "updated_at",
        )
    }


async def submit(db, run):
    if run.recipe.get("model_type") == "decision":
        if run.status != "draft":
            return run
        if run.metrics.get("missing_train_labels"):
            raise ValueError("Collect more examples for labels missing from the training split")
        return await jobs.start(db, run)
    provider = await db.get(LLMProvider, run.provider_id)
    if run.status in ("draft", "submitting"):
        await db.execute(
            update(ModelTrainingRun)
            .where(ModelTrainingRun.id == run.id, ModelTrainingRun.status == "draft")
            .values(status="submitting")
        )
        await db.commit()
        await db.refresh(run)
        if run.status == "submitting":
            await db.refresh(run, ["dataset"])
            try:
                await asyncio.to_thread(aws.submit, provider, run)
            except ClientError as error:
                # An explicit rejection before admission is safe to retry from the draft.
                code = error.response["Error"]["Code"]
                if code in {"ResourceLimitExceeded", "AccessDeniedException", "AccessDenied", "ValidationException"}:
                    await db.execute(
                        update(ModelTrainingRun)
                        .where(ModelTrainingRun.id == run.id, ModelTrainingRun.status == "submitting")
                        .values(status="draft", failure=code)
                    )
                    await db.commit()
                raise
            await db.execute(
                update(ModelTrainingRun)
                .where(ModelTrainingRun.id == run.id, ModelTrainingRun.status == "submitting")
                .values(status="training", failure=None)
            )
            await db.commit()
            await db.refresh(run)
    return run


async def cancel(db, run):
    if run.status == "draft":
        await db.execute(
            update(ModelTrainingRun)
            .where(ModelTrainingRun.id == run.id, ModelTrainingRun.status == "draft")
            .values(status="stopped")
        )
        await db.commit()
        await db.refresh(run)
    if run.status == "training":
        if run.recipe.get("model_type") == "decision":
            return await jobs.status(db, run, stop=True)
        provider = await db.get(LLMProvider, run.provider_id)
        await asyncio.to_thread(aws.stop, provider, run)
        return await refresh(db, run)
    if run.status != "stopped":
        raise HTTPException(409, "Only drafts or active training jobs can be stopped")
    return run


async def refresh(db, run):
    if run.status != "training":
        return run
    if run.recipe.get("model_type") == "decision":
        return await jobs.status(db, run)
    provider = await db.get(LLMProvider, run.provider_id)
    result, points, evaluation = await asyncio.to_thread(aws.progress, provider, run)
    state = result["TrainingJobStatus"]
    status = {"Completed": "trained", "Failed": "failed", "Stopped": "stopped"}.get(state, "training")
    metrics = {
        **run.metrics,
        "phase": result["SecondaryStatus"],
        "curve": points,
        "billable_seconds": result.get("BillableTimeInSeconds"),
        "artifact": result.get("ModelArtifacts", {}).get("S3ModelArtifacts"),
    }
    if evaluation:
        metrics["evaluation"] = evaluation
    if result.get("BillableTimeInSeconds") or result.get("TrainingStartTime"):
        from datetime import datetime

        seconds = (
            result.get("BillableTimeInSeconds") or (datetime.now(UTC) - result["TrainingStartTime"]).total_seconds()
        )
        metrics["estimated_training_usd"] = max(0, seconds) * metrics["training_hourly_usd"] / 3600
    if status == "trained":
        try:
            fleet_hourly = await asyncio.to_thread(aws.hosting_rate, provider)
        except (ClientError, ValueError):
            fleet_hourly = None
        if fleet_hourly:
            metrics.update(endpoint_hourly_usd=fleet_hourly, endpoint_rate_source="AWS Price List")
    if metrics.get("monthly_cases") and metrics.get("baseline_cost_per_case_usd"):
        current = metrics["monthly_cases"] * metrics["baseline_cost_per_case_usd"]
        projected = 730 * metrics["endpoint_hourly_usd"] + metrics.get("estimated_training_usd", 0)
        metrics["projected_monthly_savings_usd"] = current - projected
        metrics["projected_roi_pct"] = (current - projected) / projected * 100
    await db.execute(
        update(ModelTrainingRun)
        .where(ModelTrainingRun.id == run.id, ModelTrainingRun.status == "training")
        .values(status=status, metrics=metrics, failure=result.get("FailureReason") if status == "failed" else None)
    )
    await db.commit()
    await db.refresh(run)
    return run


async def deploy(db, org, user, run, override_reason=None):
    if run.recipe.get("model_type") == "decision":
        if run.status not in {"trained", "ready", "retired"}:
            raise HTTPException(409, "Train the decision model before deploying it")
        if run.status != "ready":
            await require_gate(db, user, run, "deploy", override_reason)
        return await registry.register(db, org, run)
    await refresh(db, run)
    if run.status not in {"trained", "retired", "deploying", "ready"}:
        raise HTTPException(409, "Training must finish before deployment")
    if run.status in {"trained", "retired"}:
        # Polling an in-flight deployment must not ask the question twice.
        await require_gate(db, user, run, "deploy", override_reason)
    provider = await db.get(LLMProvider, run.provider_id)
    if run.status != "ready":
        state = await asyncio.to_thread(aws.attach, provider, run, run.metrics["artifact"])
        if state == "Failed":
            run.status = "deployment_failed"
            run.failure = "SageMaker could not load this adapter. Undeploy it before retrying."
            await db.commit()
            await db.refresh(run)
            return run
        run.failure = None
        if state != "InService":
            await db.execute(
                update(ModelTrainingRun)
                .where(ModelTrainingRun.id == run.id, ModelTrainingRun.status.in_(["trained", "retired"]))
                .values(status="deploying")
            )
        else:
            # One durable runtime identity per run, including simultaneous pollers.
            existing = await db.get(LLMModel, run.id)
            if existing is None:
                try:
                    serving_window = await asyncio.to_thread(aws.serving_context_window, provider)
                except ClientError:
                    serving_window = None
                existing = LLMModel(
                    id=run.id,
                    organization_id=org.id,
                    provider_id=provider.id,
                    name=run.name,
                    model_id=aws.job_name(run),
                    is_custom=True,
                    is_enabled=True,
                    model_kind="agent",
                    is_restricted=True,
                    config={
                        "training_agent_ids": run.agent_ids,
                        "routing_hint": "Preferred specialist for the selected agent.",
                    },
                    context_window_tokens=serving_window or run.recipe["context_window"],
                )
                try:
                    async with db.begin_nested():
                        db.add(existing)
                        await db.flush()
                except IntegrityError:
                    existing = await db.get(LLMModel, run.id)
                    if existing is None:
                        raise
            existing.is_enabled = True
            run.output_model_id = existing.id
            run.status = "ready"
        await db.commit()
        await db.refresh(run)
    return run


async def enable(db, org, user, run, agent_ids, override_reason=None):
    await authorize(db, org, user, run.agent_ids)
    if run.status != "ready" or not agent_ids or not set(agent_ids).issubset(run.agent_ids):
        raise HTTPException(409, "Choose a ready model and an agent from its training scope")
    # Enabling changes the model for everyone who uses the agent.
    await require_gate(db, user, run, "enable", override_reason)
    assignment = {"active_llm_model_id": run.output_model_id}
    if run.recipe.get("model_type") == "decision":
        if len(run.agent_ids) != 1 or run.recipe["input_columns"] != ["prompt"]:
            raise HTTPException(422, "A router needs a single agent and one prompt input")
        from app.ai.model_router import resolve_routing_candidates

        candidates = await resolve_routing_candidates(db, org, user)
        if not set(run.decision_head["classes"]).issubset({model.model_id for model in candidates}):
            raise HTTPException(422, "Router labels must match eligible model IDs")
        assignment = {"active_router_run_id": run.id}
    elif not run.output_model_id:
        raise HTTPException(409, "Deploy the adapter before enabling it")
    await db.execute(
        update(DataSource)
        .where(DataSource.organization_id == org.id, DataSource.id.in_(agent_ids))
        .values(**assignment)
    )
    await db.commit()
    return run


async def undeploy(db, run):
    if run.status == "retired":
        return run
    if run.status not in {"ready", "retiring", "deploying", "deployment_failed"}:
        raise HTTPException(409, "This run has no deployed adapter")
    if run.recipe.get("model_type") == "decision":
        await db.execute(
            update(DataSource)
            .where(DataSource.organization_id == run.organization_id, DataSource.active_router_run_id == run.id)
            .values(active_router_run_id=None)
        )
        if run.output_model_id:
            await db.execute(update(LLMModel).where(LLMModel.id == run.output_model_id).values(is_enabled=False))
        run.status = "retired"
        await db.commit()
        return run
    # Stop routing before requesting asynchronous removal. A replaced assignment
    # belongs to another model and survives this version's retirement.
    run.status = "retiring"
    if run.output_model_id:
        await db.execute(
            update(DataSource)
            .where(
                DataSource.organization_id == run.organization_id, DataSource.active_llm_model_id == run.output_model_id
            )
            .values(active_llm_model_id=None)
        )
        await db.execute(update(LLMModel).where(LLMModel.id == run.output_model_id).values(is_enabled=False))
    await db.commit()
    provider = await db.get(LLMProvider, run.provider_id)
    if await asyncio.to_thread(aws.detach, provider, run):
        run.status = "retired"
        run.failure = None
        await db.commit()
    return run
