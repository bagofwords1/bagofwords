"""Local decision jobs. Commit progress outside the chat transaction."""

import asyncio
import contextlib
import logging
import math
import time
from datetime import datetime, timedelta

from sqlalchemy import select, update

from app.models.model_training import ModelTrainingRun as Run
from app.services.model_training import comparisons, decision

logger = logging.getLogger(__name__)
_tasks = set()


class Stopped(Exception):
    pass


async def start(db, run):
    if run.recipe.get("revision") != decision.REVISION:
        raise ValueError("Create a fresh Qwen training draft")
    claim = await db.execute(
        update(Run).where(Run.id == run.id, Run.status == "draft").values(status="training", failure=None, started_at=datetime.utcnow())
    )
    await db.commit()
    await db.refresh(run)
    if claim.rowcount:
        task = asyncio.create_task(_work(run.id, dict(run.recipe), dict(run.metrics)))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
    return run


async def _work(run_id, recipe, metrics):
    from app.dependencies import async_session_maker

    loop = asyncio.get_running_loop()
    started = time.monotonic()
    last = 0

    async def save(**changes):
        async with async_session_maker() as db:
            result = await db.execute(
                update(Run).where(Run.id == run_id, Run.status == "training").values(metrics=dict(metrics), **changes)
            )
            await db.commit()
            if not result.rowcount:
                raise Stopped
            from app.services.model_training import notify
            await notify.finished(db, run_id, changes.get("status"), changes.get("trained_at"))

    def progress(update_metrics):
        nonlocal last
        elapsed = time.monotonic() - started
        if elapsed > recipe["max_seconds"]:
            raise ValueError("Training time limit exceeded")
        metrics.update(update_metrics)
        if recipe.get("compute_hourly_usd"):
            metrics["estimated_training_usd"] = elapsed * recipe["compute_hourly_usd"] / 3600
        if elapsed - last >= 0.5:
            last = elapsed
            asyncio.run_coroutine_threadsafe(save(), loop).result(timeout=30)

    try:
        async with async_session_maker() as db:
            rows = await db.scalar(select(Run.dataset).where(Run.id == run_id))
        head, evaluation = await asyncio.to_thread(decision.fit, rows, recipe, progress)
        metrics["_predictions"] = {"student": evaluation.pop("predictions")}
        metrics.update(evaluation=evaluation, eta_seconds=0)
        hourly = recipe.get("compute_hourly_usd")
        if hourly:
            cost = evaluation["seconds"] * hourly / 3600
            per_case = evaluation["latency_ms"] * hourly / 3600000
            metrics.update(estimated_training_usd=cost, cost_per_1000_usd=per_case * 1000)
            if metrics.get("monthly_cases") and metrics.get("baseline_cost_per_case_usd"):
                gain = metrics["baseline_cost_per_case_usd"] - per_case
                savings = gain * metrics["monthly_cases"] - cost
                metrics.update(
                    projected_monthly_savings_usd=savings,
                    projected_roi_pct=100 * savings / (cost + per_case * metrics["monthly_cases"]),
                    break_even_cases=math.ceil(cost / gain) if gain > 0 else None,
                )
        metrics, pending = comparisons.queue(metrics, recipe.get("compare_models", []))
        await save(trained_at=datetime.utcnow(), status="trained", decision_head=head)
        comparisons.launch(run_id, pending)
    except Stopped:
        return
    except Exception as exc:
        logger.warning("Decision training failed for %s (%s)", run_id, type(exc).__name__)
        with contextlib.suppress(Stopped):
            await save(
                status="failed",
                failure=str(exc)
                if isinstance(exc, ValueError)
                else "Qwen training failed. Check the worker dependencies, checkpoint and memory.",
            )


async def status(db, run, *, stop=False):
    # A worker exit must not strand a job as running forever.
    if stop or run.updated_at < datetime.utcnow() - timedelta(seconds=run.recipe["max_seconds"] + 60):
        claim = await db.execute(
            update(Run)
            .where(Run.id == run.id, Run.status == "training", True if stop else Run.updated_at == run.updated_at)
            .values(status="stopped" if stop else "failed", failure=None if stop else "Worker interrupted")
        )
        await db.commit()
        if claim.rowcount and not stop:
            from app.services.model_training import notify
            await notify.finished(db, run.id, "failed")
    await db.refresh(run)
    return run
