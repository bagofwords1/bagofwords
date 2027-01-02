"""Full agent runs started over MCP: status, progress text and results.

A run is the pair of completions ``create_completion_stream`` writes (the
user's prompt and the system answer). The system completion's id names the
run everywhere: it is ``completion_id`` in run_completion / get_completion /
stop_completion, and the ``taskId`` of an MCP task. Nothing else is stored:
the Completion row is the task.

- ``load_run`` finds a run the caller may see (their own report, in their
  organization) and refuses anything else as missing.
- ``task_status`` maps the completion's status to the MCP task statuses.
- ``ProgressText`` turns the run's live events into short progress messages.
- ``run_result`` builds the tool result once the run has ended.
"""

import asyncio
import datetime
import logging
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.completion import Completion
from app.models.organization import Organization
from app.models.report import Report
from app.models.user import User

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = {"success", "error", "stopped", "cancelled"}

# MCP task status for each completion status (2025-11-25 tasks).
_TASK_STATUS = {
    "queued": "working",
    "in_progress": "working",
    "success": "completed",
    "error": "failed",
    "stopped": "cancelled",
    "cancelled": "cancelled",
}

# How often a client should poll tasks/get, and the default task lifetime
# (the run itself is kept with the report; the ttl only bounds the task).
POLL_INTERVAL_MS = 3000
DEFAULT_TTL_MS = 60 * 60 * 1000

_TOOL_LABELS = {
    "create_data": "Querying data",
    "inspect_data": "Inspecting data",
    "describe_tables": "Reading table schemas",
    "create_artifact": "Building a dashboard",
    "edit_artifact": "Editing the dashboard",
    "read_resources": "Reading resources",
    "search_tools": "Searching tools",
    "execute_mcp": "Calling a connected tool",
    "web_fetch": "Fetching a web page",
    "send_email": "Sending an email",
    "clarify": "Asking for clarification",
    # Training runs
    "search_instructions": "Checking existing instructions",
    "create_instruction": "Drafting an instruction",
    "edit_instruction": "Revising an instruction",
    "create_eval": "Writing an eval",
    "edit_eval": "Revising an eval",
    "run_eval": "Running evals",
}


def effective_status(completion: Completion) -> str:
    """The run's status as a client should see it (a stop request ends it)."""
    if completion.sigkill is not None and completion.status == "in_progress":
        return "stopped"
    return completion.status or "in_progress"


def task_status(completion: Completion) -> str:
    return _TASK_STATUS.get(effective_status(completion), "working")


def is_finished(completion: Completion) -> bool:
    return effective_status(completion) in TERMINAL_STATUSES


def report_url(report_id: str) -> str:
    from app.settings.config import settings
    return f"{settings.bow_config.base_url}/reports/{report_id}"


def _iso(value: Optional[datetime.datetime]) -> Optional[str]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=datetime.timezone.utc)
    return value.isoformat().replace("+00:00", "Z")


async def load_run(db: AsyncSession, completion_id: str, user: User, organization: Organization) -> Optional[Completion]:
    """The system completion of a run the caller owns, or None.

    Runs live in reports their owner can write to (run_completion is
    owner-only, like the web composer), so a run is visible to the report's
    owner within the organization; any other id reads as missing. The
    single-step MCP tools (create_data, ...) record turns with model "mcp":
    they are not runs and are not tasks.
    """
    if not completion_id:
        return None
    row = (await db.execute(
        select(Completion)
        .join(Report, Report.id == Completion.report_id)
        .where(
            Completion.id == str(completion_id),
            Completion.role == "system",
            Completion.model != "mcp",
            Report.organization_id == str(organization.id),
            Report.user_id == str(user.id),
        )
    )).scalar_one_or_none()
    return row


def task_object(completion: Completion, status_message: Optional[str] = None, ttl_ms: Optional[int] = None) -> Dict[str, Any]:
    """The MCP Task for a run."""
    task: Dict[str, Any] = {
        "taskId": str(completion.id),
        "status": task_status(completion),
        "createdAt": _iso(completion.created_at),
        "lastUpdatedAt": _iso(completion.updated_at or completion.created_at),
        "ttl": ttl_ms if ttl_ms is not None else DEFAULT_TTL_MS,
        "pollInterval": POLL_INTERVAL_MS,
    }
    message = status_message
    if message is None and task["status"] == "failed":
        message = error_text(completion)
    if message:
        task["statusMessage"] = message[:500]
    return task


def error_text(completion: Completion) -> Optional[str]:
    body = completion.completion if isinstance(completion.completion, dict) else {}
    err = body.get("error")
    if isinstance(err, dict):
        return err.get("message") or err.get("code")
    if isinstance(err, str):
        return err
    if effective_status(completion) == "error":
        return body.get("content") or "The run failed."
    return None


async def latest_step(db: AsyncSession, completion_id: str) -> Optional[str]:
    """A one-line description of what the run is doing now (from its blocks)."""
    from app.models.completion_block import CompletionBlock
    block = (await db.execute(
        select(CompletionBlock)
        .where(CompletionBlock.completion_id == str(completion_id))
        .order_by(CompletionBlock.block_index.desc())
        .limit(1)
    )).scalar_one_or_none()
    if block is None:
        return None
    title = (block.title or "").strip()
    if not title:
        return None
    return f"{title} ({block.status})" if block.status else title


class ProgressText:
    """Turns a run's live events into short, human-readable progress lines.

    Only step-level events produce a line: token and block deltas, decision
    partials and bookkeeping events return None, so a client sees a handful
    of meaningful updates instead of a firehose.
    """

    def __init__(self, report_id: str):
        self.report_id = report_id
        self.tool_count = 0
        self.visualizations = 0

    def describe(self, event: Any) -> Optional[str]:
        name = getattr(event, "event", None)
        data = getattr(event, "data", None) or {}
        if name == "completion.started":
            model = data.get("model")
            return f"Started{f' with {model}' if model else ''}"
        if name == "tool.started":
            self.tool_count += 1
            tool = data.get("tool_name") or "tool"
            label = _TOOL_LABELS.get(tool, f"Running {tool}")
            args = data.get("arguments") if isinstance(data.get("arguments"), dict) else {}
            detail = args.get("title") or args.get("name")
            return f"{label}: {detail}" if detail else label
        if name == "tool.finished":
            tool = data.get("tool_name") or "tool"
            status = (data.get("status") or "").lower()
            if status in ("error", "failed"):
                return f"{tool} failed"
            return None
        if name == "tool.error":
            tool = data.get("tool_name") or "tool"
            return f"{tool} hit an error, the agent is recovering"
        if name == "tool.confirmation":
            tool = data.get("tool_name") or "a tool"
            return (
                f"Waiting for approval of {tool}: approve or deny it in Bag of Words "
                f"({report_url(self.report_id)})"
            )
        if name == "visualization.created":
            self.visualizations += 1
            kind = ((data.get("view") or {}).get("type") or "").replace("_", " ")
            return f"Created a visualization{f' ({kind})' if kind else ''}"
        if name == "llm.fallback":
            to_model = data.get("to_model") or data.get("model")
            return f"The model failed; retrying{f' with {to_model}' if to_model else ''}"
        if name == "planner.retry":
            return f"Retrying a step (attempt {data.get('attempt', '?')})"
        if name == "completion.error":
            return f"Error: {data.get('error') or 'the run failed'}"
        if name == "report.title.updated":
            title = data.get("title")
            return f"Titled the report: {title}" if title else None
        return None


async def run_result(db: AsyncSession, completion: Completion, user: User, organization: Organization) -> Dict[str, Any]:
    """The tool result of a run: its status, answer and what it created."""
    from app.models.artifact import ArtifactVersion
    from app.ai.tools.mcp._artifact_refs import artifact_ref

    status = effective_status(completion)
    report_id = str(completion.report_id)

    # The transcript, as the report page shows it to this reader: the final
    # answer is the text written after the last tool call (the stored
    # completion body also holds the per-step narration), and visualizations
    # ride on the tool executions that created them.
    answer = ""
    visualizations: List[Dict[str, Any]] = []
    steps: List[Dict[str, Any]] = []
    try:
        from app.services.completion_service import CompletionService
        v2 = await CompletionService().get_completion_v2(db, report_id, str(completion.id), organization, user)
        blocks = sorted(v2.completion_blocks or [], key=lambda b: (b.seq if b.seq is not None else b.block_index))
        last_tool = max((i for i, b in enumerate(blocks) if b.tool_execution is not None), default=-1)
        answer = "\n\n".join(
            b.content.strip() for b in blocks[last_tool + 1:]
            if b.tool_execution is None and (b.content or "").strip()
        )
        seen = set()
        for block in blocks:
            te = block.tool_execution
            if te is None:
                continue
            steps.append({"tool": te.tool_name, "title": block.title, "status": te.status or block.status})
            for v in te.created_visualizations or []:
                if str(v.id) in seen:
                    continue
                seen.add(str(v.id))
                view = getattr(v, "view", None)
                view_type = (view or {}).get("type") if isinstance(view, dict) else getattr(view, "type", None)
                visualizations.append({
                    "id": str(v.id), "title": getattr(v, "title", None),
                    "type": view_type,
                    "query_id": str(getattr(v, "query_id", "") or "") or None,
                })
    except Exception as exc:  # the answer matters more than the extras
        logger.info("run_result: transcript unavailable for %s: %s", completion.id, type(exc).__name__)
    if not answer:
        body = completion.completion if isinstance(completion.completion, dict) else {}
        answer = body.get("content") or ""
    try:
        from app.ai.llm.pii.loader import load_redactor_for_org
        from app.dependencies import async_session_maker
        redactor = await load_redactor_for_org(str(organization.id), async_session_maker)
        if redactor and answer:
            answer = redactor.redact_display(answer)
    except Exception:
        pass

    result: Dict[str, Any] = {
        "completion_id": str(completion.id),
        "report_id": report_id,
        "status": status,
        "finished": status in TERMINAL_STATUSES,
        "model": completion.model,
        "answer": answer,
        "report_url": report_url(report_id),
        "visualizations": visualizations,
        "steps": steps,
    }
    if status == "error":
        result["error"] = error_text(completion)

    versions = (await db.execute(
        select(ArtifactVersion)
        .where(
            ArtifactVersion.completion_id == str(completion.id),
            ArtifactVersion.deleted_at.is_(None),
        )
        .order_by(ArtifactVersion.created_at)
    )).scalars().all()
    result["artifacts"] = [
        {**artifact_ref(v), "title": v.title, "mode": v.mode, "status": v.status,
         "url": f"{report_url(report_id)}?artifact={v.id}"}
        for v in versions
    ]
    if completion.follow_ups:
        result["follow_ups"] = completion.follow_ups
    training = await training_summary(db, completion, organization)
    if training is not None:
        result["training"] = training
    return result


async def training_summary(db: AsyncSession, completion: Completion, organization: Organization) -> Optional[Dict[str, Any]]:
    """What a training run left for review, or None for a chat run.

    Training changes are collected in a draft instruction build that a person
    approves from the report in BOW; nothing is live until then.
    """
    from app.models.agent_execution import AgentExecution
    from app.models.instruction_build import InstructionBuild

    report = await db.get(Report, str(completion.report_id))
    if report is None or getattr(report, "mode", None) != "training":
        return None
    execution = (await db.execute(
        select(AgentExecution).where(AgentExecution.completion_id == str(completion.id))
    )).scalars().first()
    # The build this run created for its changes. (AgentExecution.build_id is
    # the build the run READ instructions from, usually the live main build.)
    build = None
    if execution is not None:
        build = (await db.execute(
            select(InstructionBuild)
            .where(InstructionBuild.agent_execution_id == str(execution.id))
            .order_by(InstructionBuild.created_at.desc())
        )).scalars().first()
    from app.services.instruction_service import InstructionService
    changed = await InstructionService().get_instructions_by_report(db, str(report.id), organization)
    status = getattr(build, "status", None)
    return {
        "build_id": str(build.id) if build is not None else None,
        "build_status": status,
        # Created or edited in this report's training sessions (all of its runs).
        "instructions": changed,
        "review_url": report_url(str(report.id)),
        "note": (
            "No instruction changes were drafted." if build is None and not changed else
            "Changes are a draft until a person approves the build from the report in Bag of Words. "
            "Test them first with run_eval(build_id=...)."
            if status in (None, "draft", "pending_approval") else
            f"The build is {status}."
        ),
    }


async def settled_run(db: AsyncSession, row: Completion) -> tuple:
    """Follow a run through the turns its sub-agents cause: ``(row, pending)``.

    A run that delegates ends its first turn with "started, I will report
    back"; the answer comes in the turn that runs when the sub-agents return,
    and that turn may delegate again (a workflow of steps). A caller with no
    person in the loop needs the last of those turns, not the first. ``row``
    is the latest turn reached; ``pending`` says more is still to come.
    """
    from app.models.sub_agent import SubAgentWave, WAVE_DONE, WAVE_STOPPED

    current = row
    for _ in range(100):
        if not is_finished(current):
            return current, True
        wave = (await db.execute(
            select(SubAgentWave).where(SubAgentWave.parent_completion_id == str(current.id))
            .order_by(SubAgentWave.created_at.desc()).limit(1)
        )).scalars().first()
        if wave is None or wave.status == WAVE_STOPPED:
            return current, False
        if wave.status != WAVE_DONE or not wave.fan_in_completion_id:
            return current, True
        event = await db.get(Completion, str(wave.fan_in_completion_id))
        if event is None:
            return current, False
        answer = (await db.execute(
            select(Completion).where(
                Completion.report_id == current.report_id, Completion.role == "system",
                Completion.turn_index > event.turn_index,
            ).order_by(Completion.turn_index.asc()).limit(1)
        )).scalars().first()
        if answer is None:
            return current, True
        current = answer
    return current, False


async def load_settled_run(db: AsyncSession, completion_id: str, user: User, organization: Organization) -> tuple:
    """``(row, pending)`` for a run the caller owns; ``(None, False)`` when it is not theirs."""
    row = await load_run(db, completion_id, user, organization)
    if row is None:
        return None, False
    return await settled_run(db, row)


async def wait_until_finished(
    session_factory, completion_id: str, user: User, organization: Organization,
    *, timeout: Optional[float], poll: float = 1.0,
) -> Optional[Completion]:
    """Poll the run's row (from any worker) until it ends or ``timeout`` passes.

    Returns the latest row (finished or not), or None if it is not visible.
    Each poll uses its own short session, so a long wait holds no connection.
    """
    loop = asyncio.get_running_loop()
    deadline = None if timeout is None else loop.time() + timeout
    while True:
        async with session_factory() as session:
            row, pending = await load_settled_run(session, completion_id, user, organization)
            if row is None or not pending:
                return row
            if deadline is not None and loop.time() >= deadline:
                return row
        await asyncio.sleep(poll if deadline is None else max(0.05, min(poll, deadline - loop.time())))
