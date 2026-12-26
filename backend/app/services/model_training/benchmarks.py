"""Compare a deployed candidate and optional baselines on existing, scoped agent evals."""

import hashlib
from collections import Counter

from fastapi import HTTPException
from sqlalchemy import select

from app.core.eval_scope import can_edit_case, eval_agent_scope
from app.models.agent_execution import AgentExecution
from app.models.eval import TestCase, TestResult, TestRun, TestSuite
from app.models.llm_model import LLMModel
from app.services.model_training import tinker


async def launch(db, org, user, run, case_ids, baselines):
    from app.services.test_run_service import TestRunService

    if run.status != "ready" or run.recipe.get("provider") != "tinker":
        raise HTTPException(409, "Deploy the candidate before running agent evals")
    await tinker.check_harness(db, org, user, run)
    authority = await eval_agent_scope(db, str(user.id), str(org.id))
    cases = (
        await db.scalars(
            select(TestCase)
            .join(TestSuite)
            .where(
                TestSuite.organization_id == org.id,
                TestCase.id.in_(case_ids),
                TestCase.deleted_at.is_(None),
                TestCase.status == "active",
            )
        )
    ).all()
    if len(cases) != len(set(case_ids)) or any(
        not can_edit_case(c, *authority)
        or not c.data_source_ids_json
        or c.fixtures_json
        or not set(c.data_source_ids_json).issubset(run.agent_ids)
        for c in cases
    ):
        raise HTTPException(403, "Select active evals scoped to the training agents")
    service = TestRunService()
    models = [await db.get(LLMModel, run.output_model_id)]
    for ref in dict.fromkeys(baselines):
        model = await service.completions.llm_service.get_model_by_id(db, org, user, ref)
        if not model or model.model_kind != "chat" or not model.is_enabled or model.deleted_at:
            raise HTTPException(422, "Choose accessible chat model record IDs")
        models.append(model)
    if not models[0] or not models[0].is_enabled:
        raise HTTPException(409, "The candidate is disabled")
    build = None
    entries = []
    for model in models:
        identity = hashlib.sha256(f"{run.id}:{model.id}:{run.recipe['harness_version']}".encode()).hexdigest()[:20]
        evaluation, _ = await service.create_and_execute_background(
            db,
            org,
            user,
            case_ids=case_ids,
            trigger_reason="training-" + identity,
            build_id=build,
            benchmark_model_id=model.id,
            benchmark_harness_id=run.recipe["harness_id"],
        )
        build = evaluation.build_id
        entries.append(
            dict(
                name=model.name,
                eval_run_id=evaluation.id,
                model_id=model.model_id,
                build_id=build,
                total=len(cases),
                status="in_progress",
            )
        )
        run.metrics = {**run.metrics, "benchmarks": list(entries)}
        await db.commit()
    return run


async def scores(db, run):
    entries = run.metrics.get("benchmarks")
    if not entries or all(e.get("settled") for e in entries):
        return run
    metrics = dict(run.metrics)
    results = []
    for entry in entries:
        evaluation = await db.get(TestRun, entry["eval_run_id"])
        if evaluation is None:
            results.append({**entry, "status": "error", "settled": True})
            continue
        rows = (
            await db.execute(
                select(
                    TestResult.status,
                    AgentExecution.primary_model_id,
                    AgentExecution.status.label("execution_status"),
                    AgentExecution.cost_is_partial,
                    AgentExecution.total_cost_usd,
                    AgentExecution.total_duration_ms,
                    AgentExecution.completion_tokens,
                )
                .outerjoin(AgentExecution, TestResult.agent_execution_id == AgentExecution.id)
                .where(TestResult.run_id == evaluation.id)
            )
        ).all()
        # The eval watcher can finish before the execution rollup publishes the
        # planner identity and token usage. Revisit on the next status poll.
        pending = evaluation.status == "in_progress" or any(r.execution_status == "in_progress" for r in rows)
        measured = [r for r in rows if r.primary_model_id == entry["model_id"] and r.execution_status != "in_progress"]
        counts = Counter(r.status for r in measured)
        seconds = sum(r.total_duration_ms or 0 for r in measured) / 1000
        cost = sum(r.total_cost_usd or 0 for r in measured)
        results.append(
            dict(
                entry,
                status="in_progress" if pending else evaluation.status,
                settled=not pending,
                passed=counts["pass"],
                failed=counts["fail"],
                errors=counts["error"],
                verified=len(measured),
                cost_usd=cost if cost and not any(r.cost_is_partial for r in measured) else None,
                seconds=seconds,
                tokens_per_second=sum(r.completion_tokens or 0 for r in measured) / seconds if seconds else None,
            )
        )
    metrics["benchmarks"] = results
    candidate = results[0]
    if candidate["status"] != "in_progress" and candidate["verified"] == candidate["total"] and candidate.get("cost_usd"):
        unit = candidate["cost_usd"] / candidate["total"]
        metrics["cost_per_1000_usd"] = unit * 1000
        volume, baseline = metrics.get("monthly_cases"), metrics.get("baseline_cost_per_case_usd")
        if volume and baseline:
            projected = unit * volume + metrics.get("estimated_training_usd", 0)
            savings = baseline * volume - projected
            metrics.update(projected_monthly_savings_usd=savings, projected_roi_pct=100 * savings / projected)
    if run.metrics != metrics:
        run.metrics = metrics
        await db.commit()
    return run
