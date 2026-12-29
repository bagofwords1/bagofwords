"""Compare an immutable decision test split through the same typed llm.decide path as create_data."""

import asyncio
import logging
import time
import uuid

from sqlalchemy import select, update
from sqlalchemy.orm import defer

from app.ai.code_execution.answer_store import model_fingerprint
from app.ai.code_execution.sandbox_helpers import sandbox_settings
from app.ai.code_execution.sandbox_llm import SandboxLLM
from app.models.model_training import ModelTrainingRun as Run
from app.models.organization import Organization
from app.models.report import Report
from app.models.user import User
from app.services.model_training import decision
from app.services.usage_policy_service import UsageLimitContext

logger = logging.getLogger(__name__)
_tasks = set()
TIMEOUT = 900


def public_metrics(metrics):
    # Predictions are only resolved back to examples by the author-only endpoint.
    visible = {k: v for k, v in metrics.items() if k != "_predictions"}
    if "comparisons" in visible:
        visible["comparisons"] = {
            key: {k: v for k, v in row.items() if k not in {"token", "started"}}
            for key, row in metrics["comparisons"].items()
        }
    return visible


def test_rows(run):
    return [row for row in run.dataset if row["split"] == "test"]


async def catalog(db, org, user, run):
    from app.services.model_training.service import authorize

    if (
        run.created_by != user.id
        or run.recipe.get("model_type") != "decision"
        or run.recipe.get("revision") != decision.REVISION
    ):
        raise ValueError("Only the decision training author can request a comparison")
    await authorize(db, org, user, run.agent_ids, "train_models")
    from app.services.model_training import scope

    report = await db.get(Report, run.report_id) if run.report_id else None
    if (
        not report
        or report.deleted_at
        or report.organization_id != org.id
        or report.mode != "training"
        or not await scope.includes(db, org, user, report, run.agent_ids, scope.TRAIN)
    ):
        raise ValueError("Focus the original Train session on the training agents")
    settings = sandbox_settings(await org.get_settings(db))
    if not settings.llm:
        raise ValueError("Enable LLM functions in code for model comparisons")
    if run.metrics["samples"]["test"] > settings.max_llm_values_background:
        raise ValueError("Test set exceeds the organization’s background LLM value limit")
    helper = SandboxLLM(
        organization_id=org.id,
        user_id=user.id,
        report_id=run.report_id,
        step_id=run.recipe.get("step_id"),
        cache_days=settings.llm_cache_days,
        max_values_background=settings.max_llm_values_background,
        can_background=True,
    )
    models = [
        m
        for m in (await helper.catalog()).usable
        if m.kind == "chat" or (m.provider != decision.PROVIDER and "choice" in m.question_types)
    ]
    return helper, models


def resolve(models, requested):
    selected = {}
    for name in requested:
        key = name.strip().casefold()
        matches = [m for m in models if m.record_id == name]
        if not matches:
            matches = [m for m in models if key in (m.model_id.casefold(), m.name.casefold())]
        if not matches and len(key) >= 4:
            matches = [m for m in models if key in m.name.casefold() or key in m.model_id.casefold()]
        if len(matches) != 1:
            options = ", ".join(f"{m.name} ({m.record_id})" for m in (matches or models)[:20])
            raise ValueError(f"Choose an available, unambiguous comparison model. Options: {options}")
        m = matches[0]
        selected[m.record_id] = m
    return list(selected.values())


def descriptor(m):
    return {
        "id": m.record_id,
        "name": m.name,
        "model_id": m.model_id,
        "provider": m.provider,
        "fingerprint": model_fingerprint(m.row),
    }


def estimated_tokens(run):
    # Preview only. Account for repeated question text, input fields and short JSON answers.
    from app.ai.code_execution.sandbox_llm import chat_batches, value_text

    items = [(i, value_text(row["inputs"])) for i, row in enumerate(test_rows(run))]
    overhead = len(run.recipe["question"]) + sum(map(len, run.metrics["labels"])) + 600
    batches = sum(len(chat_batches(items[i : i + decision.BATCH])) for i in range(0, len(items), decision.BATCH))
    chars = sum(len(v) + 24 for _, v in items) + batches * overhead
    return chars / 4, len(items) * 16


def estimate(tokens, model):
    rin, rout = model.row.get_input_cost_rate(), model.row.get_output_cost_rate()
    if rin is None or rout is None or model.kind != "chat":
        return None
    return (rin * tokens[0] + rout * tokens[1]) / 1_000_000


def queue(metrics, models):
    comparisons = dict(metrics.get("comparisons", {}))
    pending = []
    for model in models:
        row = dict(model)
        previous = comparisons.get(row["id"], {})
        if previous.get("fingerprint") == row["fingerprint"] and previous.get("status") == "complete":
            continue
        row.update(status="queued", token=uuid.uuid4().hex, started=time.time())
        comparisons[row["id"]] = row
        pending.append(row)
    return {**metrics, "comparisons": comparisons}, pending


def active(metrics):
    return any(item["status"] in ("queued", "running") for item in metrics.get("comparisons", {}).values())


def expire(metrics):
    rows = metrics.get("comparisons", {})
    if active(metrics) and all(
        time.time() - r["started"] > TIMEOUT + 60 for r in rows.values() if r["status"] in ("queued", "running")
    ):
        return {
            **metrics,
            "comparisons": {
                k: ({**r, "status": "failed"} if r["status"] in ("queued", "running") else r) for k, r in rows.items()
            },
        }
    return metrics


async def request(db, org, user, run, names):
    if run.status not in ("trained", "ready", "retired") or run.recipe.get("revision") != decision.REVISION:
        raise ValueError("Compare a completed Qwen decision model")
    _, models = await catalog(db, org, user, run)
    selected = resolve(models, names)
    metrics = expire(run.metrics)
    if active(metrics):
        if all(m.record_id in metrics["comparisons"] for m in selected):
            return run
        raise ValueError("Wait for the current comparisons to finish")
    metrics, pending = queue(metrics, [descriptor(m) for m in selected])
    if not pending:
        return run
    # Claim once even if two chat turns submit simultaneously.
    result = await db.execute(
        update(Run).where(Run.id == run.id, Run.updated_at == run.updated_at).values(metrics=metrics)
    )
    await db.commit()
    await db.refresh(run)
    if result.rowcount:
        launch(run.id, pending)
    elif not all(m.record_id in run.metrics.get("comparisons", {}) for m in selected):
        raise ValueError("The run changed. Refresh before comparing again.")
    return run


def launch(run_id, pending):
    if pending:
        task = asyncio.create_task(_work(run_id, pending))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)


def score(labels, student, answers):
    answered = sum(x is not None for x in answers)
    correct = sum(a == b for a, b in zip(labels, answers, strict=True))
    classes = set(labels) | (set(answers) - {None})
    f1 = [
        2 * sum(a == b == c for a, b in zip(labels, answers, strict=True)) / (labels.count(c) + answers.count(c))
        for c in classes
    ]
    return {
        "correct": correct,
        "total": len(labels),
        "answered": answered,
        "macro_f1": sum(f1) / len(f1),
        "disagreements": sum(a is not None and a != b for a, b in zip(answers, student, strict=True)),
    }


async def _save(run_id, item, predictions=None, **changes):
    from app.dependencies import async_session_maker

    async with async_session_maker() as db:
        record = await db.scalar(
            select(Run)
            .where(Run.id == run_id, Run.deleted_at.is_(None))
            .options(defer(Run.dataset), defer(Run.decision_head))
            .with_for_update()
        )
        if not record:
            return False
        metrics = record.metrics
        rows = dict(metrics["comparisons"])
        current = rows[item["id"]]
        if current["token"] != item["token"] or current["status"] not in ("queued", "running"):
            return False
        rows[item["id"]] = {**current, **changes}
        if predictions:
            metrics = {**metrics, "_predictions": {**metrics.get("_predictions", {}), **predictions}}
        record.metrics = {**metrics, "comparisons": rows}
        await db.commit()
        return True


async def _compare(run_id, item):
    from app.dependencies import async_session_maker

    async with async_session_maker() as db:
        run = await db.get(Run, run_id)
        org = await db.get(Organization, run.organization_id)
        user = await db.get(User, run.created_by)
        helper, models = await catalog(db, org, user, run)
        model = next(m for m in models if m.record_id == item["id"])
        if model_fingerprint(model.row) != item["fingerprint"]:
            raise ValueError("Model version changed")
        rows = test_rows(run)
        values = [r["inputs"] for r in rows]
        labels = [r["label"] for r in rows]
        classes = run.decision_head["classes"]
        student = run.metrics.get("_predictions", {}).get("student")
        head = run.decision_head
        # classify is the single-choice form of llm.decide and shares its cache.
        # A flat index -> label response also works with small chat models.
        question = {"instructions": run.recipe["question"], "labels": classes}
        own_cost = run.metrics.get("cost_per_1000_usd")
        volume = run.metrics.get("monthly_cases")
        helper.usage_context = UsageLimitContext(
            organization_id=org.id,
            user_id=user.id,
            source="model_training",
            source_ref_id=run_id,
            session_maker=async_session_maker,
        )
    if not student:  # Runs trained before predictions were retained.
        student = []
        for i in range(0, len(values), decision.BATCH):
            probs = await asyncio.to_thread(decision.probabilities, head, values[i : i + decision.BATCH])
            student.extend(classes[k] for k in probs.argmax(1))
    answers = []
    try:
        # Match the student's evaluation batch size. Smaller responses also
        # reduce dropped labels on instruction-tuned models.
        last_write = 0
        for i in range(0, len(values), decision.BATCH):
            result = await helper.acall(
                "classify",
                {"model": item["id"], "values": values[i : i + decision.BATCH], "spec": question},
            )
            answers.extend((a or {}).get("a") for a in result["answers"])
            if time.monotonic() - last_write > 1:
                if not await _save(run_id, item, processed=len(answers)):
                    return
                last_write = time.monotonic()
    finally:
        await helper.drain()
        await helper.usage_context.flush()
    summary = score(labels, student, answers)
    sent = helper.values_sent
    priced = (
        model.row.get_input_cost_rate() is not None
        and model.row.get_output_cost_rate() is not None
        and helper.input_tokens > 0
    )
    cost = helper.est_cost_usd if priced else None
    rate = cost * 1000 / sent if sent and priced else None
    full_coverage = summary["answered"] == summary["total"]
    savings = (
        (rate - own_cost) * volume / 1000
        if full_coverage and rate is not None and own_cost is not None and volume
        else None
    )
    await _save(
        run_id,
        item,
        predictions={"student": student, item["id"]: answers},
        **summary,
        status="complete" if summary["answered"] else "failed",
        processed=len(answers),
        cached=helper.cache_hits,
        latency_ms=1000 * helper.send_seconds / sent if sent else None,
        estimated_usd=cost,
        cost_per_1000_usd=rate,
        projected_monthly_savings_usd=savings,
    )


async def _work(run_id, pending):
    deadline = asyncio.get_running_loop().time() + TIMEOUT
    for item in pending:
        try:
            if await _save(run_id, item, status="running"):
                async with asyncio.timeout_at(deadline):
                    await _compare(run_id, item)
        except Exception as exc:
            logger.warning("Comparison failed for run %s (%s)", run_id, type(exc).__name__)
            await _save(run_id, item, status="failed")
