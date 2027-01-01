import asyncio
import hashlib
import json
import random
import re
from collections import Counter
from datetime import UTC, datetime

from botocore.exceptions import ClientError
from fastapi import HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import aliased, defer

from app.core.permission_resolver import resolve_permissions
from app.models.agent_execution import AgentExecution, execution_exposed_agents
from app.models.completion import Completion
from app.models.data_source import DataSource
from app.models.eval import TestCase, TestSuite
from app.models.llm_model import LLMModel
from app.models.llm_provider import LLMProvider
from app.models.model_training import ModelTrainingRun
from app.models.plan_decision import PlanDecision
from app.models.report import Report
from app.services.connected_application_service import agent_ceiling
from app.models.folder import Folder
from app.services.model_training import scope, aws, benchmarks, comparisons, decision, jobs, registry, steps, tinker


async def authorize(db, org, user, ids, permission=scope.MANAGE):
    from app.services.model_training import access
    access.require(org)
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
        or not any(
            scope.permits(permissions, ids, grant)
            for grant in ([permission] if permission else [scope.TRAIN, scope.MANAGE])
        )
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
        raise HTTPException(409, "Connect Tinker on the Models page first")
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
        )
        .join(Completion, Completion.id == AgentExecution.completion_id)
        .join(head, head.id == Completion.parent_id)
        .join(PlanDecision, PlanDecision.agent_execution_id == AgentExecution.id)
        .join(Report, Report.id == AgentExecution.report_id)
        .where(
            AgentExecution.organization_id == org.id,
            AgentExecution.user_id == user.id,
            AgentExecution.is_eval_run.is_(False),
            Report.organization_id == org.id,
            Report.deleted_at.is_(None),
            Report.mode.is_distinct_from("training"),
            AgentExecution.report_id.not_in(held_back),
            AgentExecution.report_id.not_in(held_back_completions),
            AgentExecution.feedback_direction.is_distinct_from(-1),
            head.response_score >= 4,
            # Runs of the current judge must also have no open or confirmed problem,
            # and no complaint in the next message. NULL: scored by the earlier one.
            or_(AgentExecution.judge_status.is_(None), AgentExecution.judge_status.in_(("passed", "unconfirmed"))),
            or_(AgentExecution.user_reaction.is_(None), AgentExecution.user_reaction.not_in(("corrects", "frustrated"))),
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
    for execution_id, report_id, prompt, judgment, answer in (await db.execute(query)).all():
        score = ((judgment or {}).get("response") or {}).get("score")
        question = prompt.get("content") if isinstance(prompt, dict) else None
        if not isinstance(score, (int, float)) or score < 4 or not isinstance(question, str):
            continue
        if " ".join(question.casefold().split()) in held_back_prompts:
            continue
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
    agents, folders = await scope.sources(db, org, user, report, spec)
    local = spec.model_type == "decision"
    provider = None if local else await tinker.connection(db, org)
    if spec.provider_id and (not provider or spec.provider_id != provider.id):
        raise HTTPException(422, "Select a configured training provider")
    if local and (spec.harness_id or spec.base_model):
        raise ValueError("Harnesses and base selection apply to generative training")
    remote = bool(provider)
    if remote:
        cfg = tinker.configuration(provider, spec.base_model)
    elif not local:
        if spec.base_model or spec.harness_id:
            raise HTTPException(409, "Connect Tinker first")
        provider = await provider_for(db, org)
        cfg = provider.additional_config
    else:
        cfg = {}
    recipe = (
        {
            **spec.recipe.model_dump(exclude={"rank"}),
            "base_model": decision.BASE_MODEL,
            "revision": decision.REVISION,
            "learning_rate": spec.recipe.learning_rate if "learning_rate" in spec.recipe.model_fields_set else 0.001,
            "epochs": spec.recipe.epochs if "epochs" in spec.recipe.model_fields_set else 5,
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
    if provider:
        await check_privacy(org.id, provider.id, agents)
    recipe.update(model_type=spec.model_type, folder_ids=folders, selected_agent_ids=sorted(set(spec.agent_ids)))
    if remote:
        recipe.update(
            cfg,
            provider="tinker",
            method="sft",
            **await tinker.harness(db, org, user, agents, spec.harness_id or getattr(report, "harness_id", None)),
        )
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
        if remote:
            await steps.attach_actions(db, dataset)
    if remote:
        execution_ids = [r["source_execution_id"] for r in dataset if r.get("source_execution_id")]
        if execution_ids:
            contributions = await db.execute(
                select(execution_exposed_agents.c.agent_id, func.count())
                .where(
                    execution_exposed_agents.c.execution_id.in_(execution_ids),
                    execution_exposed_agents.c.agent_id.in_(agents),
                )
                .group_by(execution_exposed_agents.c.agent_id)
            )
            counts = dict(contributions.all())
            quality["source_counts"] = {a: counts.get(a, 0) for a in agents}
            sources = await db.scalars(
                select(Completion.harness_id)
                .join(AgentExecution, AgentExecution.completion_id == Completion.id)
                .where(AgentExecution.id.in_(execution_ids))
            )
            quality["other_harness"] = sum(h != recipe["harness_id"] for h in sources)
        quality["supervised_actions"] = sum(
            m["role"] == "assistant" and m.get("train", True)
            for r in dataset
            if r["split"] == "train"
            for m in r["messages"]
        )
    traced = sum(bool(r.get("source_execution_id")) for r in dataset)
    quality["sources"] = {
        k: v
        for k, v in {
            "conversations": traced,
            "query" if spec.step_id else "authored": len(dataset) - traced,
        }.items()
        if v
    }
    recipe["dataset_version"] = hashlib.sha256(
        json.dumps(dataset, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()[:12]
    sensitive = re.compile(
        r"(?i)\b(?:AKIA[A-Z0-9]{16}|(?:sk|tml)-[a-z0-9_-]{20,}|[\w.+-]+@[\w.-]+\.\w+|bearer\s+[a-z0-9._-]{12,})"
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
            else recipe["budget_usd"]
            if remote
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


async def get_run(db, org, user, run_id, *, with_dataset=False, permission=None):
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
    await authorize(db, org, user, run.agent_ids, permission)
    return run


def view(run):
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
            "started_at",
            "trained_at",
            "created_at",
            "updated_at",
        )
    }


async def check_privacy(org_id, provider_id, agents):
    """Training uploads bypass the LLM client, where PII policies redact prompts."""
    from app.ai.llm.pii.loader import load_policies_for_org, load_redactor_for_org_checked
    from app.dependencies import async_session_maker

    _, known = await load_redactor_for_org_checked(org_id, async_session_maker)
    policies = await load_policies_for_org(org_id, async_session_maker)
    if not known or (policies and policies.for_call(provider_id, tuple(agents))):
        raise HTTPException(
            409, "A PII policy covers this data, and training uploads are not redacted. Exempt the provider and agents first."
        )


async def submit(db, run):
    if run.status == "draft" and run.recipe.get("model_type") != "decision":
        await check_privacy(run.organization_id, run.provider_id, run.agent_ids)
    if run.recipe.get("provider") == "tinker":
        return await tinker.start(db, run)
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
                .values(status="training", failure=None, started_at=datetime.utcnow())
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
        if run.recipe.get("model_type") == "decision" or run.recipe.get("provider") == "tinker":
            return await jobs.status(db, run, stop=True)
        provider = await db.get(LLMProvider, run.provider_id)
        await asyncio.to_thread(aws.stop, provider, run)
        return await refresh(db, run)
    if run.status != "stopped":
        raise HTTPException(409, "Only drafts or active training jobs can be stopped")
    return run


async def refresh(db, run):
    if run.metrics.get("benchmarks"):
        return await benchmarks.scores(db, run)
    if run.status != "training":
        return run
    if run.recipe.get("model_type") == "decision" or run.recipe.get("provider") == "tinker":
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
    claim = await db.execute(
        update(ModelTrainingRun)
        .where(ModelTrainingRun.id == run.id, ModelTrainingRun.status == "training")
        .values(status=status, metrics=metrics, trained_at=datetime.utcnow() if status == "trained" else None, failure=result.get("FailureReason") if status == "failed" else None)
    )
    await db.commit()
    await db.refresh(run)
    if claim.rowcount:
        from app.services.model_training import notify
        await notify.finished(db, run.id, status, run.trained_at)
    return run


async def deploy(db, org, user, run):
    if run.recipe.get("model_type") == "decision":
        if run.status not in {"trained", "ready", "retired"}:
            raise HTTPException(409, "Train the decision model before deploying it")
        return await registry.register(db, org, run)
    await refresh(db, run)
    if run.status not in {"trained", "retired", "deploying", "ready"}:
        raise HTTPException(409, "Training must finish before deployment")
    provider = await db.get(LLMProvider, run.provider_id)
    remote = run.recipe.get("provider") == "tinker"
    if remote:
        await tinker.check_harness(db, org, user, run)
        health = await tinker.probe(provider, run)
        run.metrics = {**run.metrics, **health}
        if health["health"] != "healthy":
            run.failure = "Tinker could not serve this adapter. Check access and retry deployment."
            if run.output_model_id:
                await db.execute(update(LLMModel).where(LLMModel.id == run.output_model_id).values(is_enabled=False))
            run.status = "trained"
            await db.commit()
            return run
        await db.commit()
    if run.status != "ready":
        state = "InService" if remote else await asyncio.to_thread(aws.attach, provider, run, run.metrics["artifact"])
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
                    serving_window = (
                        run.recipe["context_window"]
                        if remote
                        else await asyncio.to_thread(aws.serving_context_window, provider)
                    )
                except ClientError:
                    serving_window = None
                existing = LLMModel(
                    id=run.id,
                    organization_id=org.id,
                    provider_id=provider.id,
                    name=run.name,
                    model_id=run.metrics["artifact"] if remote else aws.job_name(run),
                    input_cost_per_million_tokens_usd=run.recipe.get("input_rate"),
                    output_cost_per_million_tokens_usd=run.recipe.get("output_rate"),
                    is_custom=True,
                    is_enabled=True,
                    model_kind="agent",
                    is_restricted=False,
                    config={
                        "training_agent_ids": run.agent_ids,
                        "training_harness_id": run.recipe.get("harness_id"),
                        "base_model": run.recipe["base_model"],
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
            run.metrics = {**run.metrics, "deployed_at": datetime.now(UTC).isoformat()}
            run.output_model_id = existing.id
            run.status = "ready"
        await db.commit()
        await db.refresh(run)
    return run


async def enable(db, org, user, run, agent_ids, folder_ids=()):
    await authorize(db, org, user, run.agent_ids)
    members = await scope.expand(db, org, user, folder_ids, scope.MANAGE)
    if folder_ids and run.recipe.get("model_type") == "decision":
        raise HTTPException(422, "Decision routers require an agent")
    if run.status != "ready" or not (agent_ids or folder_ids) or not (members | set(agent_ids)) <= set(run.agent_ids):
        raise HTTPException(409, "Choose a ready model and an agent from its training scope")
    if run.recipe.get("provider") == "tinker":
        model = await db.get(LLMModel, run.output_model_id) if run.output_model_id else None
        if not model or not model.is_enabled or model.deleted_at or run.metrics.get("health") == "unavailable":
            raise HTTPException(409, "Enable a healthy deployment before assignment")
        await tinker.check_harness(db, org, user, run)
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
    if folder_ids:
        await db.execute(
            update(Folder).where(Folder.organization_id == org.id, Folder.id.in_(folder_ids)).values(**assignment)
        )
    await db.execute(
        update(DataSource)
        .where(DataSource.organization_id == org.id, DataSource.id.in_(agent_ids))
        .values(**assignment)
    )
    await db.commit()
    return run


async def check_defaults(db, model_id):
    from app.models.group import Group

    model = await db.get(LLMModel, model_id)
    if model and (
        model.is_default
        or model.is_small_default
        or await db.scalar(
            select(Group.id)
            .where(
                Group.organization_id == model.organization_id,
                Group.deleted_at.is_(None),
                (Group.default_llm_model_id == model_id) | (Group.small_default_llm_model_id == model_id),
            )
            .limit(1)
        )
    ):
        raise HTTPException(409, "Choose another organization or group default first")


async def undeploy(db, run):
    if run.output_model_id:
        await check_defaults(db, run.output_model_id)
    if run.status == "retired":
        return run
    if run.status not in {"ready", "retiring", "deploying", "deployment_failed"} and not (
        run.output_model_id and run.metrics.get("health") == "unavailable"
    ):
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
            update(Folder)
            .where(Folder.organization_id == run.organization_id, Folder.active_llm_model_id == run.output_model_id)
            .values(active_llm_model_id=None)
        )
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
    if run.recipe.get("provider") == "tinker" or await asyncio.to_thread(aws.detach, provider, run):
        run.status = "retired"
        run.failure = None
        await db.commit()
    return run
