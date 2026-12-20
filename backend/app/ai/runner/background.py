"""Background tool execution: attached, detach, background.

A tool marked ``backgroundable`` (ToolMetadata) may outlive the agent's wait.
The agent runs it as an asyncio task and races that task against:

* the wait the model chose (``wait_s``; the tool's ``default_wait_s`` when the
  call omits it),
* a person's "Run in background" request (``background_requested_at`` on the
  row, or the in-process event the completion broadcast sets),
* the task finishing — then nothing changes: the result goes through the
  agent's normal path, exactly as before.

If the task is still running when the wait ends, the call *detaches*: the row
becomes ``status='background'``, the planner gets a synthetic
``running_in_background`` observation and the turn goes on. The task keeps
running in this process. When it ends, the agent's own output handlers persist
its result (step, query, visualization) as they would inline, the row is
finalized and the agent is woken on the same report
(app/services/tool_job_service.py).

This module owns the process-level registry of detached jobs and the race.
Everything that touches the agent (its handlers, its blocks) is passed in by
AgentV2 as callbacks, so the race is testable on its own.

See docs/design/background-tool-execution.md.
"""
from __future__ import annotations

import asyncio
import copy
import datetime as _dt
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional

logger = logging.getLogger(__name__)

# The attached phase stays under the runner's 300 s hard limit, so attached
# semantics are unchanged whatever the model asks for.
WAIT_S_MAX = 280
# A detached job's progress is written to its row at most this often.
PROGRESS_WRITE_INTERVAL_S = 2.0
# How often the attached waiter re-reads the row for a cross-worker
# "Run in background" stamp, and the owner re-reads it for a stop stamp.
DETACH_POLL_S = 2.0
STOP_POLL_S = 10.0
# After a stop request the tool gets this long to wind down on its own (its
# kill event is set) before its task is cancelled.
STOP_GRACE_S = 15.0
# The sweep marks a background row interrupted when its heartbeat is older.
STALE_AFTER_S = 180

WAIT_S_DESCRIPTION = (
    "Optional, 0-280: seconds to wait for this call inline. If it is still "
    "running after that, it continues in the background, you get a job_id, "
    "and you are woken when it finishes. Use 0 for work you know is long "
    "(large llm.* runs, slow warehouses, steps that took minutes before). "
    "Omit it for the default."
)


def _set_event() -> asyncio.Event:
    event = asyncio.Event()
    event.set()
    return event


def _env_disabled() -> bool:
    return os.environ.get("BOW_BACKGROUND_TOOLS", "").strip().lower() in ("0", "false", "no", "off")


def _cfg_value(org_settings: Any, key: str, default: Any) -> Any:
    try:
        cfg = org_settings.get_config(key) if org_settings is not None else None
    except Exception:
        cfg = None
    value = getattr(cfg, "value", None) if cfg is not None else None
    return default if value is None else value


def background_enabled(org_settings: Any) -> bool:
    """The org setting, unless ops turned the feature off (BOW_BACKGROUND_TOOLS=0)."""
    if _env_disabled():
        return False
    return bool(_cfg_value(org_settings, "enable_background_tools", False))


def background_caps(org_settings: Any) -> tuple[int, int]:
    """(max per report, max per org) concurrent background runs."""
    def _clamp(value: Any, low: int, high: int, default: int) -> int:
        try:
            return max(low, min(high, int(value)))
        except (TypeError, ValueError):
            return default

    per_report = _clamp(_cfg_value(org_settings, "background_tools_max_per_report", 3), 1, 20, 3)
    per_org = _clamp(_cfg_value(org_settings, "background_tools_max_per_org", 20), 1, 200, 20)
    return per_report, per_org


def with_wait_s(schema: Optional[dict]) -> dict:
    """A copy of a tool's input schema with the optional ``wait_s`` property.

    Injected at catalog-build time for backgroundable tools only; tools never
    declare it themselves.
    """
    out = copy.deepcopy(schema) if isinstance(schema, dict) else {"type": "object", "properties": {}}
    props = out.setdefault("properties", {})
    props["wait_s"] = {
        "type": "integer",
        "minimum": 0,
        "maximum": WAIT_S_MAX,
        "description": WAIT_S_DESCRIPTION,
    }
    return out


def pop_wait_s(tool_input: Any) -> Optional[int]:
    """Take ``wait_s`` out of the call's arguments (the tool never sees it).

    Returns the clamped value, or None when the call did not set it.
    """
    if not isinstance(tool_input, dict) or "wait_s" not in tool_input:
        return None
    raw = tool_input.pop("wait_s")
    try:
        return max(0, min(WAIT_S_MAX, int(raw)))
    except (TypeError, ValueError):
        return None


def effective_wait_s(requested: Optional[int], spec: Any) -> int:
    default = getattr(spec, "default_wait_s", 120) or 0
    value = default if requested is None else requested
    return max(0, min(WAIT_S_MAX, int(value)))


def utcnow() -> _dt.datetime:
    # Naive UTC, like the tool_executions timestamp columns.
    return _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)


@dataclass
class BackgroundJob:
    """One backgroundable call, from start to finalize."""

    tool_execution_id: str
    tool_name: str
    report_id: Optional[str] = None
    organization_id: Optional[str] = None
    # Set by the job's stop path, read by the tool as its sigkill event.
    kill_event: asyncio.Event = field(default_factory=asyncio.Event)
    # Set by the "Run in background" request (in-process fast path).
    detach_event: asyncio.Event = field(default_factory=asyncio.Event)
    # Set once the turn persisted its view of the row (status=background), so
    # the finalizer's write can't be overwritten by it.
    handoff_done: asyncio.Event = field(default_factory=asyncio.Event)
    # Set while the call may detach. A tool with detach_after_setup starts it
    # cleared and sets it once its setup no longer touches the agent's session.
    detach_safe: asyncio.Event = field(default_factory=_set_event)
    # Persistence events (query/step/visualization rows) that arrived while
    # the turn that started the job was still running: they write through the
    # turn's session, so they wait for the turn to end (replayed in order).
    deferred_events: list = field(default_factory=list)
    started_monotonic: float = field(default_factory=time.monotonic)
    detached: bool = False
    detached_at: Optional[_dt.datetime] = None
    background_reason: Optional[str] = None
    stop_requested: bool = False
    last_progress: Optional[dict] = None
    last_event_monotonic: float = field(default_factory=time.monotonic)
    _last_progress_write: float = 0.0
    task: Optional[asyncio.Task] = None
    finisher: Optional[asyncio.Task] = None

    def elapsed_s(self) -> int:
        return int(time.monotonic() - self.started_monotonic)

    def note_event(self, event: Any) -> Optional[dict]:
        """Record liveness and structured progress from a tool event.

        Returns the payload when it carries progress worth storing.
        """
        self.last_event_monotonic = time.monotonic()
        if not isinstance(event, dict):
            try:
                event = event.model_dump()
            except Exception:
                return None
        if event.get("type") != "tool.progress":
            return None
        payload = event.get("payload") or {}
        if not isinstance(payload, dict):
            return None
        progress = {k: payload[k] for k in ("done", "total", "unit", "message", "stage") if k in payload}
        if progress:
            # Heartbeats keep the last structured counts; they only refresh time.
            if self.last_progress and "done" not in progress:
                merged = dict(self.last_progress)
                merged.update({k: v for k, v in progress.items() if k in ("message", "stage")})
                progress = merged
            self.last_progress = progress
        return progress or None

    def progress_write_due(self) -> bool:
        now = time.monotonic()
        if now - self._last_progress_write >= PROGRESS_WRITE_INTERVAL_S:
            self._last_progress_write = now
            return True
        return False


class BackgroundToolRegistry:
    """Detached and attached backgroundable calls of THIS process.

    Keeps a strong reference to each job's task (and through its closures to
    the agent), so a detached job is not garbage-collected after the turn that
    started it ends.
    """

    def __init__(self) -> None:
        self._jobs: dict[str, BackgroundJob] = {}

    def add(self, job: BackgroundJob) -> None:
        self._jobs[str(job.tool_execution_id)] = job

    def get(self, tool_execution_id: str) -> Optional[BackgroundJob]:
        return self._jobs.get(str(tool_execution_id))

    def remove(self, tool_execution_id: str) -> None:
        self._jobs.pop(str(tool_execution_id), None)

    def request_detach(self, tool_execution_id: str) -> bool:
        job = self.get(tool_execution_id)
        if job is None or job.detached:
            return False
        job.detach_event.set()
        return True

    def request_stop(self, tool_execution_id: str) -> bool:
        job = self.get(tool_execution_id)
        if job is None:
            return False
        job.stop_requested = True
        job.kill_event.set()
        return True

    def running_ids(self) -> list[str]:
        return list(self._jobs)


registry = BackgroundToolRegistry()


# ---------------------------------------------------------------------------
# Row helpers (fresh sessions only: never the agent's long-lived session)
# ---------------------------------------------------------------------------

async def read_row_flags(session_maker, tool_execution_id: str) -> dict:
    """Detach / stop stamps on the row, for the cross-worker pollers."""
    from sqlalchemy import select
    from app.models.tool_execution import ToolExecution

    async with session_maker() as db:
        row = (await db.execute(
            select(
                ToolExecution.background_requested_at,
                ToolExecution.stop_requested_at,
                ToolExecution.status,
            ).where(ToolExecution.id == str(tool_execution_id))
        )).first()
    if row is None:
        return {}
    return {
        "background_requested_at": row.background_requested_at,
        "stop_requested_at": row.stop_requested_at,
        "status": row.status,
    }


async def write_row(session_maker, tool_execution_id: str, **values: Any) -> bool:
    """UPDATE the row by id in a short-lived session. Best effort, retried on
    SQLite lock contention (a turn may be writing at the same moment)."""
    from sqlalchemy import update
    from app.models.tool_execution import ToolExecution

    if "status" in values and "outcome" not in values:
        # A Core UPDATE skips the model's outcome hook: classify here.
        from app.services.step_outcome import classify, returned_rows
        outcome = classify(values.get("status"), values.get("success"),
                           values.get("result_json"), values.get("error_message"))
        if outcome is not None:
            values = {**values, "outcome": outcome, "outcome_source": "live",
                      "returned_rows": returned_rows(outcome, values.get("result_json"))}
    delay = 0.25
    for attempt in range(5):
        try:
            async with session_maker() as db:
                await db.execute(
                    update(ToolExecution)
                    .where(ToolExecution.id == str(tool_execution_id))
                    .values(**values)
                )
                await db.commit()
            return True
        except Exception as exc:
            if "locked" in str(exc).lower() and attempt < 4:
                await asyncio.sleep(delay)
                delay = min(delay * 2, 2.0)
                continue
            logger.warning("background: row update for %s failed: %r", tool_execution_id, exc)
            return False
    return False


async def count_background(session_maker, *, report_id: Optional[str], organization_id: Optional[str]) -> tuple[int, int]:
    """How many rows are in the background now, for this report and org."""
    from sqlalchemy import func, select
    from app.models.agent_execution import AgentExecution
    from app.models.tool_execution import ToolExecution

    async with session_maker() as db:
        base = (
            select(func.count(ToolExecution.id))
            .join(AgentExecution, AgentExecution.id == ToolExecution.agent_execution_id)
            .where(ToolExecution.status == "background")
        )
        per_report = 0
        if report_id:
            per_report = (await db.execute(base.where(AgentExecution.report_id == str(report_id)))).scalar() or 0
        per_org = 0
        if organization_id:
            per_org = (await db.execute(base.where(AgentExecution.organization_id == str(organization_id)))).scalar() or 0
    return int(per_report), int(per_org)


# ---------------------------------------------------------------------------
# The race
# ---------------------------------------------------------------------------

DetachHook = Callable[[BackgroundJob, str], Awaitable[dict]]


async def run_attached(
    job: BackgroundJob,
    work: Awaitable[dict],
    *,
    wait_s: int,
    session_maker=None,
    on_detach: DetachHook,
    agent_sigkill: Optional[asyncio.Event] = None,
) -> dict:
    """Run ``work`` (the ToolRunner call) attached for up to ``wait_s``.

    Returns the tool's result when it ends in time. Otherwise detaches —
    ``on_detach(job, reason)`` returns the synthetic result the planner sees —
    and leaves the task running (the caller arranges its finalization).

    While attached, the agent's own stop (``agent_sigkill``) is passed to the
    tool through ``job.kill_event``; once detached, it no longer reaches it.
    """
    job.task = asyncio.ensure_future(work)
    registry.add(job)

    bridge: Optional[asyncio.Task] = None
    if agent_sigkill is not None:
        async def _bridge():
            await agent_sigkill.wait()
            if not job.detached:
                job.kill_event.set()
        bridge = asyncio.create_task(_bridge(), name=f"bgtool.sigkill_bridge:{job.tool_execution_id}")

    deadline = time.monotonic() + max(0, wait_s)
    reason: Optional[str] = None
    try:
        while True:
            if job.task.done():
                registry.remove(job.tool_execution_id)
                return job.task.result()
            # A stop of the turn while attached: wait for the tool to wind
            # down on its own (today's behaviour), never detach it.
            if job.kill_event.is_set():
                await asyncio.wait({job.task}, timeout=DETACH_POLL_S)
                continue
            remaining = deadline - time.monotonic()
            due = "user" if job.detach_event.is_set() else ("wait_elapsed" if remaining <= 0 else None)
            if due is not None:
                if job.detach_safe.is_set():
                    reason = due
                    break
                # Still in its setup (on the agent's session): stay attached
                # until the tool says it may leave, or ends.
                ready = asyncio.ensure_future(job.detach_safe.wait())
                try:
                    await asyncio.wait({job.task, ready}, timeout=DETACH_POLL_S,
                                       return_when=asyncio.FIRST_COMPLETED)
                finally:
                    if not ready.done():
                        ready.cancel()
                continue
            waiters = {job.task, asyncio.ensure_future(job.detach_event.wait())}
            try:
                await asyncio.wait(
                    waiters, timeout=min(remaining, DETACH_POLL_S),
                    return_when=asyncio.FIRST_COMPLETED,
                )
            finally:
                for w in waiters:
                    if w is not job.task and not w.done():
                        w.cancel()
            if job.task.done() or job.detach_event.is_set() or job.kill_event.is_set():
                continue
            # Cross-worker "Run in background": the button may have reached
            # another worker, which can only stamp the row.
            if session_maker is not None:
                try:
                    flags = await read_row_flags(session_maker, job.tool_execution_id)
                except Exception:
                    flags = {}
                if flags.get("background_requested_at") is not None:
                    job.detach_event.set()
    finally:
        if bridge is not None:
            bridge.cancel()

    if job.task.done():
        registry.remove(job.tool_execution_id)
        return job.task.result()
    job.detached = True
    job.detached_at = utcnow()
    job.background_reason = reason
    try:
        return await on_detach(job, reason)
    except Exception:
        # The task keeps running even if the hand-off failed; the planner gets
        # a plain note instead of the full synthetic observation.
        logger.exception("background: detach hand-off failed for %s", job.tool_execution_id)
        return detached_result(job, tool_name=job.tool_name, title=None)


async def watch_detached(
    job: BackgroundJob,
    *,
    session_maker,
    stop_poll_s: Optional[float] = None,
    stop_grace_s: Optional[float] = None,
    on_poll: Optional[Callable[[], Awaitable[Any]]] = None,
) -> tuple[Optional[dict], Optional[BaseException]]:
    """Wait for a detached task, honouring stop stamps from any worker.

    ``on_poll`` runs at each poll while the task is alive (the agent refreshes
    the row's heartbeat there: this process holds the job, so it is alive even
    when the tool is quiet; the runner's idle limit catches a stuck tool).

    Returns ``(result, error)``: the ToolRunner result, or the exception that
    ended the task (CancelledError when a stop had to cancel it).
    """
    poll = STOP_POLL_S if stop_poll_s is None else stop_poll_s
    grace = STOP_GRACE_S if stop_grace_s is None else stop_grace_s
    task = job.task
    assert task is not None
    stop_deadline: Optional[float] = None
    while not task.done():
        timeout = poll
        if stop_deadline is not None:
            timeout = max(0.05, min(poll, stop_deadline - time.monotonic()))
        done, _ = await asyncio.wait({task}, timeout=timeout)
        if done:
            break
        if stop_deadline is not None:
            if time.monotonic() >= stop_deadline:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                break
            continue
        if on_poll is not None:
            try:
                await on_poll()
            except Exception:
                logger.debug("background: poll hook failed", exc_info=True)
        if not job.stop_requested and session_maker is not None:
            try:
                flags = await read_row_flags(session_maker, job.tool_execution_id)
            except Exception:
                flags = {}
            if flags.get("stop_requested_at") is not None:
                job.stop_requested = True
        if job.stop_requested:
            job.kill_event.set()
            stop_deadline = time.monotonic() + grace
    try:
        return task.result(), None
    except BaseException as exc:  # CancelledError included
        return None, exc


def detached_result(job: BackgroundJob, *, tool_name: str, title: Optional[str]) -> dict:
    """The synthetic result the planner gets at detach (design §4.4)."""
    elapsed = job.elapsed_s()
    progress = dict(job.last_progress or {})
    progress.pop("stage", None)
    label = f"{tool_name} '{title}'" if title else tool_name
    parts = []
    if progress.get("total"):
        parts.append(f"{int(progress.get('done') or 0):,}/{int(progress['total']):,} {progress.get('unit') or ''}".strip())
    from app.ai.context.tool_time import format_tool_duration
    parts.append(format_tool_duration(elapsed * 1000))
    if job.background_reason == "user":
        lead = f"The user moved {label} to the background ({', '.join(parts)})."
    else:
        lead = f"{label} is still running ({', '.join(parts)})."
    summary = f"{lead} It continues in the background; you will be woken when it finishes."
    observation = {
        "success": True,
        "status": "running_in_background",
        "job_id": str(job.tool_execution_id),
        "elapsed_s": elapsed,
        "background_reason": job.background_reason,
        "summary": summary,
        "guidance": (
            "Do independent work, or end the turn and tell the user. Do not re-run "
            "this call. Use tool_job_status(job_id) only if you need to check."
        ),
    }
    if progress:
        observation["progress"] = progress
    output = {
        "success": True,
        "status": "running_in_background",
        "job_id": str(job.tool_execution_id),
        "summary": summary,
    }
    return {"observation": observation, "output": output, "detached": True}


HEARTBEAT_INTERVAL_S = 30.0


async def with_heartbeat(agen, interval_s: float = HEARTBEAT_INTERVAL_S):
    """Re-yield `agen`'s items; when it stays silent for `interval_s`, yield
    ``{"type": "heartbeat", "elapsed_s": n}`` (n since the wrapper started).

    A long query in a backgroundable tool emits nothing for minutes. The
    heartbeat keeps the runner's idle timer and the row's ``heartbeat_at``
    alive. The pending ``__anext__`` is never cancelled by a tick, so no item
    is lost.
    """
    started = time.monotonic()
    it = agen.__aiter__()
    pending = None
    try:
        while True:
            if pending is None:
                pending = asyncio.ensure_future(it.__anext__())
            done, _ = await asyncio.wait({pending}, timeout=interval_s)
            if not done:
                yield {"type": "heartbeat", "elapsed_s": int(time.monotonic() - started)}
                continue
            task, pending = pending, None
            try:
                item = task.result()
            except StopAsyncIteration:
                return
            yield item
    finally:
        if pending is not None and not pending.done():
            pending.cancel()
            try:
                await pending
            except BaseException:
                pass
        aclose = getattr(it, "aclose", None)
        if aclose is not None:
            try:
                await aclose()
            except Exception:
                pass
