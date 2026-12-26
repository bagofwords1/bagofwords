"""Background tool jobs: wake on finish, stale sweep, stop and status.

A backgroundable tool call that outlived the agent's wait keeps running in the
worker that started it (app/ai/runner/background.py). This service is the part
every worker shares, through the ``tool_executions`` row:

* **wake** — when a job ends (success, error, stopped, interrupted) a one-shot
  APScheduler job ``tooljob:<tool_execution_id>`` runs ``run_tool_job_wake``,
  which starts a machine turn on the same report so the agent continues with
  the result. Modelled on ``run_eval_wake``: a cross-worker claim, and
  ``wake_on_finish`` cleared only after the wake turn exists (at least once;
  the wake text tells the agent to stop if it was already handled).
* **sweep** — a periodic job marks ``background`` rows whose heartbeat is
  older than 180 s ``interrupted`` (the worker died) and arms their wake.
* **stop / status** — the routes stamp ``stop_requested_at``; the owning
  worker sees it and stops the task. Status reads one row.

See docs/design/background-tool-execution.md §4.3, §4.6, §4.8.

NOTE: the scheduler callbacks are MODULE-LEVEL functions (APScheduler's
SQLAlchemyJobStore serializes the callable by import path).
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

_JOB_PREFIX = "tooljob:"
# A wake that finds another turn running on the report waits for it, checking
# every few seconds, up to this many times (then it is delivered anyway, as a
# concurrent machine turn, the way wait wakes always are).
_BUSY_RETRY_S = 5
_BUSY_MAX_ATTEMPTS = 120
# A wake that failed before its turn started (e.g. the database was busy).
WAKE_ERROR_RETRIES = 5
WAKE_ERROR_RETRY_S = 30
_SWEEP_JOB_ID = "tool_job_stale_sweep"

TERMINAL_JOB_STATUSES = frozenset({"success", "error", "stopped", "interrupted"})
# Arming a wake writes the scheduler's job store; on failure it is retried
# ARM_RETRIES times (1, 2, 4, 8 s apart), then left to the sweep.
ARM_RETRIES = 5
ARM_RETRY_BASE_S = 1.0
# A finished job still owing its wake this long after it ended, with no wake
# scheduled, is re-armed by the sweep (a lost arm or a lost scheduler job).
OWED_WAKE_AFTER_S = 120
INTERRUPTED_MESSAGE = "background job lost (worker restart or crash)"


def wake_job_id(tool_execution_id: str, attempt: int = 1) -> str:
    # Deterministic per job, so replace_existing collapses duplicate arms
    # (finalizer + sweep observing the same end) into one wake. A busy-report
    # retry gets its own id: the run claim is per (job id, 30 s window).
    base = f"{_JOB_PREFIX}{tool_execution_id}"
    return base if attempt <= 1 else f"{base}:{attempt}"


def arm_wake(tool_execution_id: str, *, delay_s: float = 0, attempt: int = 1, _arm_try: int = 1) -> Optional[str]:
    """Schedule the wake for a finished job. Returns the scheduler job id."""
    from app.core.scheduler import scheduler

    job_id = wake_job_id(tool_execution_id, attempt)
    run_at = _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(seconds=max(0.0, delay_s))
    try:
        scheduler.add_job(
            func=run_tool_job_wake,
            trigger="date",
            run_date=run_at,
            id=job_id,
            kwargs={"job_id": job_id, "tool_execution_id": str(tool_execution_id), "attempt": int(attempt)},
            replace_existing=True,
            misfire_grace_time=3600,  # a worker down at fire time still wakes within the hour
        )
        return job_id
    except Exception as exc:
        # Typically SQLite "database is locked" on the job store while a turn
        # holds the write lock. Retry shortly; the sweep re-arms whatever is
        # still owed after that (rearm_owed_wakes).
        logger.warning("tool job %s: could not arm wake (try %s): %s", tool_execution_id, _arm_try, exc)
        if _arm_try < ARM_RETRIES:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return None
            loop.call_later(
                ARM_RETRY_BASE_S * (2 ** (_arm_try - 1)),
                lambda: arm_wake(tool_execution_id, delay_s=delay_s, attempt=attempt, _arm_try=_arm_try + 1),
            )
        return None


async def run_tool_job_wake(job_id: str, tool_execution_id: str, attempt: int = 1) -> None:
    """APScheduler callback: deliver the finished-job wake (exactly once in
    practice, at least once guaranteed)."""
    from app.core.scheduler import claim_scheduled_run

    if not await asyncio.to_thread(claim_scheduled_run, job_id):
        return
    try:
        await deliver_wake(tool_execution_id, attempt=attempt)
    except Exception:
        # Failed before the wake turn started (the flag is still set): try
        # again a little later, a few times.
        logger.exception("tool job %s: wake failed (attempt %s)", tool_execution_id, attempt)
        if attempt < WAKE_ERROR_RETRIES:
            arm_wake(tool_execution_id, delay_s=WAKE_ERROR_RETRY_S, attempt=attempt + 1)


async def _job_snapshot(session, tool_execution_id: str) -> Optional[dict]:
    from app.models.agent_execution import AgentExecution
    from app.models.tool_execution import ToolExecution

    te = await session.get(ToolExecution, str(tool_execution_id))
    if te is None:
        return None
    ae = await session.get(AgentExecution, str(te.agent_execution_id))
    if ae is None:
        return None
    return {
        "tool_name": te.tool_name,
        "status": te.status,
        "wake_on_finish": bool(te.wake_on_finish),
        "duration_ms": te.duration_ms,
        "result_summary": te.result_summary,
        "error_message": te.error_message,
        "progress": te.progress_json if isinstance(te.progress_json, dict) else None,
        "report_id": str(ae.report_id) if ae.report_id else None,
        "user_id": str(ae.user_id) if ae.user_id else None,
        "organization_id": str(ae.organization_id) if ae.organization_id else None,
        "system_completion_id": str(ae.completion_id) if ae.completion_id else None,
    }


async def _report_busy(session, report_id: str) -> bool:
    """Another turn is running on the report right now."""
    from sqlalchemy import select
    from app.models.completion import Completion

    cutoff = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None) - _dt.timedelta(minutes=10)
    row = (await session.execute(
        select(Completion.id).where(
            Completion.report_id == str(report_id),
            Completion.role == "system",
            Completion.status == "in_progress",
            (Completion.trigger_source.is_(None)) | (Completion.trigger_source != "sub_agent"),
            Completion.updated_at >= cutoff,
        ).limit(1)
    )).first()
    return row is not None


def wake_instruction(snapshot: dict, tool_execution_id: str) -> str:
    """The hidden prompt of the wake turn. Short and constant in shape so the
    start of the prompt stays cacheable."""
    from app.ai.context.tool_time import format_tool_duration

    status = snapshot.get("status")
    duration = format_tool_duration(snapshot.get("duration_ms"))
    detail = snapshot.get("result_summary") or ""
    if status in {"error", "stopped", "interrupted"} and snapshot.get("error_message"):
        detail = f"{detail} {snapshot['error_message']}".strip()
    return (
        f"[Background tool finished] {snapshot.get('tool_name')} ({tool_execution_id}) "
        f"ended with status {status} after {duration}. {detail}\n"
        "Continue the user's request using this result. If it was already handled "
        "in the conversation, acknowledge briefly and stop."
    )


async def deliver_wake(tool_execution_id: str, *, attempt: int = 1) -> bool:
    """Create the wake turn for a finished job. Returns True when a turn ran."""
    from app.dependencies import async_session_maker
    from app.models.organization import Organization
    from app.models.report import Report
    from app.models.user import User

    # 1. Eligibility snapshot — do NOT clear the flag yet.
    async with async_session_maker() as session:
        snap = await _job_snapshot(session, tool_execution_id)
        if not snap or not snap["wake_on_finish"] or snap["status"] not in TERMINAL_JOB_STATUSES:
            return False
        if not snap["report_id"] or not snap["user_id"] or not snap["organization_id"]:
            return False
        if attempt < _BUSY_MAX_ATTEMPTS and await _report_busy(session, snap["report_id"]):
            # Queue behind the running turn (usually the one that detached
            # this job, still writing its answer).
            arm_wake(tool_execution_id, delay_s=_BUSY_RETRY_S, attempt=attempt + 1)
            return False

    # 2. The wake turn, as the user who started the job.
    async with async_session_maker() as session:
        report = await session.get(Report, snap["report_id"])
        user = await session.get(User, snap["user_id"])
        organization = await session.get(Organization, snap["organization_id"])
        dropped = (
            report is None or getattr(report, "deleted_at", None)
            or user is None or organization is None
        )
        if not dropped:
            # The job was started while the user could act. Re-check at fire
            # time, as wait and eval wakes do.
            from app.core.permission_resolver import principal_can_act_in_org
            dropped = not await principal_can_act_in_org(session, user, str(organization.id))
        if dropped:
            logger.warning("tool job %s: wake dropped (report, user or access gone)", tool_execution_id)
            await _clear_wake(session, tool_execution_id)
            return False

        from app.services.conversation_surface import parent_app_surface
        from app.services.machine_turn import run_machine_turn

        surface = await parent_app_surface(session, snap["system_completion_id"])
        summary = f"{snap['tool_name']} finished in the background ({snap['status']})"
        from app.ai.context.tool_time import format_tool_duration
        try:
            await run_machine_turn(
                session,
                report=report,
                user=user,
                organization=organization,
                summary=summary[:300],
                trigger_source="tool_job",
                message_type="tool_job_event",
                instruction=wake_instruction(snap, tool_execution_id),
                parent_completion_id=snap["system_completion_id"],
                # Structured fields for a locale-aware event strip.
                meta={
                    "tool_name": snap["tool_name"],
                    "status": snap["status"],
                    "duration_ms": snap["duration_ms"],
                    "duration": format_tool_duration(snap["duration_ms"]),
                    "tool_execution_id": str(tool_execution_id),
                },
                **surface,
            )
        except Exception:
            # The wake turn started and failed: its event strip already reads
            # "Follow-up failed". Delivered — a retry would only add another.
            logger.exception("tool job %s: wake turn failed", tool_execution_id)
            async with async_session_maker() as fresh:
                await _clear_wake(fresh, tool_execution_id)
            return False

    # 3. Delivered: only now clear the flag.
    async with async_session_maker() as session:
        await _clear_wake(session, tool_execution_id)
    return True


async def _clear_wake(session, tool_execution_id: str) -> None:
    from sqlalchemy import update
    from app.models.tool_execution import ToolExecution

    await session.execute(
        update(ToolExecution)
        .where(ToolExecution.id == str(tool_execution_id))
        .values(wake_on_finish=False)
    )
    await session.commit()


# ---------------------------------------------------------------------------
# Stale sweep
# ---------------------------------------------------------------------------

async def sweep_stale_tool_jobs(stale_after_s: Optional[int] = None) -> list[str]:
    """Mark ``background`` rows whose heartbeat is stale ``interrupted`` and
    arm their wake. Returns the ids swept. Jobs this process holds are skipped
    (they are alive: their own finalizer will end them)."""
    from sqlalchemy import select, update, or_
    from app.ai.runner.background import STALE_AFTER_S, registry
    from app.dependencies import async_session_maker
    from app.models.tool_execution import ToolExecution

    threshold = STALE_AFTER_S if stale_after_s is None else stale_after_s
    cutoff = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None) - _dt.timedelta(seconds=threshold)
    local = set(registry.running_ids())
    swept: list[str] = []
    async with async_session_maker() as session:
        rows = (await session.execute(
            select(ToolExecution.id, ToolExecution.started_at, ToolExecution.background_at).where(
                ToolExecution.status == "background",
                or_(ToolExecution.heartbeat_at.is_(None), ToolExecution.heartbeat_at < cutoff),
            )
        )).all()
        now = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)
        for row in rows:
            if str(row.id) in local:
                continue
            started = row.started_at or row.background_at
            duration = (now - started).total_seconds() * 1000.0 if started else None
            result = await session.execute(
                update(ToolExecution)
                .where(ToolExecution.id == row.id, ToolExecution.status == "background")
                .values(
                    status="interrupted",
                    success=False,
                    outcome="error",
                    outcome_source="live",
                    completed_at=now,
                    duration_ms=duration,
                    error_message=INTERRUPTED_MESSAGE,
                    result_summary=INTERRUPTED_MESSAGE,
                    wake_on_finish=True,
                )
            )
            if result.rowcount:
                swept.append(str(row.id))
        await session.commit()
    for tool_execution_id in swept:
        logger.warning("tool job %s: interrupted (stale heartbeat)", tool_execution_id)
        arm_wake(tool_execution_id)
    await rearm_owed_wakes()
    return swept


async def rearm_owed_wakes(owed_after_s: Optional[int] = None) -> list[str]:
    """Arm the wake of every finished job that still owes one and has none
    scheduled: the safety net behind "at least once" when an arm was lost
    (job store locked past its retries, worker died between finish and arm).
    Returns the ids re-armed."""
    from sqlalchemy import select
    from app.core.scheduler import scheduler
    from app.dependencies import async_session_maker
    from app.models.tool_execution import ToolExecution

    threshold = OWED_WAKE_AFTER_S if owed_after_s is None else owed_after_s
    cutoff = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None) - _dt.timedelta(seconds=threshold)
    async with async_session_maker() as session:
        ids = [str(i) for i in (await session.execute(
            select(ToolExecution.id).where(
                ToolExecution.wake_on_finish.is_(True),
                ToolExecution.status.in_(tuple(TERMINAL_JOB_STATUSES)),
                ToolExecution.completed_at.is_not(None),
                ToolExecution.completed_at < cutoff,
            )
        )).scalars().all()]
    if not ids:
        return []
    try:
        pending = {j.id for j in scheduler.get_jobs() if str(j.id).startswith(_JOB_PREFIX)}
    except Exception as exc:
        logger.warning("tool job sweep: could not list scheduled wakes: %s", exc)
        return []
    rearmed: list[str] = []
    for te_id in ids:
        base = wake_job_id(te_id)
        if any(j == base or j.startswith(base + ":") for j in pending):
            continue  # a wake is already on its way (possibly queued behind a turn)
        logger.warning("tool job %s: wake still owed with none scheduled; re-arming", te_id)
        if arm_wake(te_id):
            rearmed.append(te_id)
    return rearmed


def register_sweep(scheduler) -> None:
    """Every 60 s (and at startup, via next_run_time=now)."""
    scheduler.add_job(
        sweep_stale_tool_jobs,
        trigger="interval",
        seconds=60,
        id=_SWEEP_JOB_ID,
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=300,
        next_run_time=_dt.datetime.now(_dt.timezone.utc),
    )


# ---------------------------------------------------------------------------
# Status and stop (the routes)
# ---------------------------------------------------------------------------

def status_payload(te: Any, *, now: Optional[_dt.datetime] = None) -> dict:
    """What the card's poller and tool_job_status read. Never the full output."""
    now = now or _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)
    elapsed_ms = None
    if te.started_at:
        end = te.completed_at if te.status in TERMINAL_JOB_STATUSES and te.completed_at else now
        elapsed_ms = max(0.0, (end - te.started_at).total_seconds() * 1000.0)
    return {
        "id": str(te.id),
        "tool_name": te.tool_name,
        "status": te.status,
        "backgroundable": bool(te.backgroundable),
        "started_at": te.started_at.isoformat() + "Z" if te.started_at else None,
        "background_at": te.background_at.isoformat() + "Z" if te.background_at else None,
        "background_reason": te.background_reason,
        "completed_at": te.completed_at.isoformat() + "Z" if te.completed_at else None,
        "elapsed_ms": elapsed_ms,
        "duration_ms": te.duration_ms,
        "progress": te.progress_json if isinstance(te.progress_json, dict) else None,
        "result_summary": te.result_summary,
        "error_message": te.error_message,
        "stop_requested": te.stop_requested_at is not None,
        "background_requested": te.background_requested_at is not None,
    }


async def load_job_row(db, tool_execution_id: str, *, report_id: str, organization):
    """The row, its agent execution and its report; 404 unless the row belongs
    to ``report_id`` in the caller's organization (ids from elsewhere don't leak)."""
    from fastapi import HTTPException
    from app.models.agent_execution import AgentExecution
    from app.models.report import Report
    from app.models.tool_execution import ToolExecution

    te = await db.get(ToolExecution, str(tool_execution_id))
    ae = await db.get(AgentExecution, str(te.agent_execution_id)) if te is not None else None
    report = await db.get(Report, str(ae.report_id)) if ae is not None and ae.report_id else None
    if (
        te is None or report is None
        or str(report.id) != str(report_id)
        or organization is None
        or str(report.organization_id) != str(organization.id)
        or getattr(report, "deleted_at", None)
    ):
        raise HTTPException(status_code=404, detail="Tool execution not found")
    return te, ae, report


def assert_run_owner(user, ae, report) -> None:
    """Stop and "Run in background" follow the completion stop (sigkill): the
    caller started the run or owns the report. 404 otherwise, as there."""
    from fastapi import HTTPException

    if str(user.id) not in {str(getattr(ae, "user_id", "") or ""), str(getattr(report, "user_id", "") or "")}:
        raise HTTPException(status_code=404, detail="Tool execution not found")


async def request_stop(db, te) -> dict:
    """Stamp the stop. The owner worker stops the task within ~10 s (at once
    when it is this worker); the wake still fires so the agent knows."""
    from fastapi import HTTPException
    from app.ai.runner.background import registry

    if te.status not in ("background", "in_progress") or not te.backgroundable:
        raise HTTPException(status_code=409, detail="This step is not running in the background")
    if te.stop_requested_at is None:
        te.stop_requested_at = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)
        await db.commit()
    registry.request_stop(str(te.id))
    return status_payload(te)


async def run_is_interactive(db, ae) -> bool:
    """A person started the run in the app and is watching it: not a
    scheduled, webhook, eval or machine turn, not a chat platform."""
    from app.models.completion import Completion

    system = await db.get(Completion, str(ae.completion_id)) if ae is not None else None
    if system is None:
        return False
    head = await db.get(Completion, str(system.parent_id)) if system.parent_id else system
    if head is None:
        return False
    for row in (head, system):
        if (
            getattr(row, "trigger_source", None)
            or getattr(row, "webhook_id", None)
            or getattr(row, "scheduled_prompt_id", None)
            or getattr(row, "external_platform", None)
        ):
            return False
    prompt = head.prompt if isinstance(head.prompt, dict) else {}
    return prompt.get("platform") in (None, "", "web")


async def request_background(db, te, ae=None) -> dict:
    """Stamp a person's "Run in background". The waiting runner detaches
    within ~2 s (at once when it is this worker)."""
    from fastapi import HTTPException
    from app.ai.runner.background import registry

    if not te.backgroundable or te.status != "in_progress":
        raise HTTPException(status_code=409, detail="This step cannot be moved to the background")
    if not await run_is_interactive(db, ae):
        raise HTTPException(status_code=409, detail="Only a run started in the app can be moved to the background")
    if te.background_requested_at is None:
        te.background_requested_at = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)
        await db.commit()
    registry.request_detach(str(te.id))
    return status_payload(te)
