"""MCP Tools: run_completion, get_completion, stop_completion.

run_completion runs Bag of Words' full agent on a prompt, the same run the
web composer starts: it plans, queries the report's agents, builds
visualizations and dashboards, and answers. A run takes seconds to minutes,
so the tool works three ways:

- a normal call that waits for the answer, reporting each step as an MCP
  progress notification (when the client sent a progressToken and accepts
  SSE), with a heartbeat during quiet stretches;
- an MCP task (tools/call with params.task): it returns at once and the
  client polls tasks/get and collects tasks/result (routes/mcp.py);
- wait=false: it returns the completion_id at once, for clients that have
  neither, which then poll get_completion.

The run's system completion id names it in all three (completion_id /
taskId). Leaving a call early never stops the run: stop_completion does.
"""

import asyncio
import logging
import time
from typing import Any, Dict, List, Literal, Optional

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.tools.mcp.base import MCPTool, report_progress
from app.ai.tools.mcp import completion_runs as runs
from app.models.organization import Organization
from app.models.user import User

logger = logging.getLogger(__name__)

# Quiet stretch after which a waiting call sends a heartbeat progress line.
HEARTBEAT_SECONDS = 10.0
# Longest a waiting run_completion follows the turns sub-agents cause before
# it hands back to get_completion polling.
SUB_AGENT_WAIT_SECONDS = 45 * 60
# Longest a get_completion call may block.
MAX_WAIT_SECONDS = 50

RUN_UI = {"ui": {"resourceUri": "ui://bagofwords/completion"}}


class RunCompletionInput(BaseModel):
    prompt: str = Field(..., min_length=1, description="The question or task for the agent, in the user's words.")
    report_id: Optional[str] = Field(
        default=None,
        description=(
            "Continue this report's conversation (from list_reports or a previous run). "
            "Omit to start a new report."
        ),
    )
    mode: Optional[Literal["chat", "training"]] = Field(
        default=None,
        description=(
            "'chat' (default) answers questions. 'training' runs BOW's training agent: it explores the data, "
            "checks existing instructions, drafts instruction changes (and evals) into a build that a person "
            "approves in BOW before anything goes live. Training needs training mode enabled for the "
            "organization and the right to manage instructions on every agent in the report; use it on a new "
            "report or one already in training mode. Omit on an existing report to keep its mode."
        ),
    )
    title: Optional[str] = Field(default=None, description="New report only: its title. Generated from the prompt if omitted.")
    agent_folder_ids: Optional[List[str]] = Field(
        default=None, description="New report only: folder ids (from browse_agents) to scope it to.",
    )
    data_source_ids: Optional[List[str]] = Field(
        default=None,
        description="New report only: agent ids (from browse_agents) to scope it to. Omit both for every agent you can use.",
    )
    model_id: Optional[str] = Field(
        default=None,
        description="Model to run on: an id or model name from list_models. Omit for the report's or your default model.",
    )
    reasoning_effort: Optional[Literal["off", "minimal", "low", "medium", "high", "xhigh", "max"]] = Field(
        default=None, description="Reasoning level, among those list_models shows for the model. Omit for the default.",
    )
    file_ids: Optional[List[str]] = Field(
        default=None, description="Files already in the report (see get_report; add one with create_file_upload) to attach to this prompt.",
    )
    response_locale: Optional[str] = Field(default=None, description="Language for the answer, e.g. 'en', 'he'. Omit to follow the prompt.")
    citations: bool = Field(
        default=False,
        description="Keep source markers in the answer. Off by default: the answer is plain markdown.",
    )
    follow_ups: Optional[bool] = Field(default=None, description="False to skip suggested follow-up questions.")
    suggest_instructions: bool = Field(default=False, description="Let the run draft instruction suggestions for admins.")
    queue_if_busy: bool = Field(
        default=False,
        description="If the report is already running, queue this prompt behind it instead of running in parallel.",
    )
    metadata: Optional[Dict[str, Any]] = Field(
        default=None, description="Free-form values to store with the prompt (e.g. your chat id). Never shown to the model.",
    )
    wait: bool = Field(
        default=True,
        description=(
            "Wait for the answer (default). False: return the completion_id at once and poll "
            "get_completion; use it when your client times out on long calls."
        ),
    )


class GetCompletionInput(BaseModel):
    completion_id: str = Field(..., description="The completion_id from run_completion.")
    wait_seconds: int = Field(
        default=0, ge=0, le=MAX_WAIT_SECONDS,
        description=f"Block up to this many seconds (max {MAX_WAIT_SECONDS}) for the run to finish.",
    )


class StopCompletionInput(BaseModel):
    completion_id: str = Field(..., description="The completion_id of the run to stop.")


async def _resolve_model_id(db: AsyncSession, organization: Organization, user: User, ref: Optional[str]) -> Optional[str]:
    """The database id of the model ``ref`` names (an id or a model name)."""
    if not ref:
        return None
    from app.services.llm_service import LLMService
    models = await LLMService().get_models(db, organization, user, is_enabled=True, kind="chat")
    for m in models:
        if str(m.id) == ref:
            return str(m.id)
    for m in models:
        if (m.model_id or "").lower() == ref.lower() or (m.name or "").lower() == ref.lower():
            return str(m.id)
    raise ValueError(f"Model '{ref}' is not available to you. Use list_models to see the models you can use.")


class RunCompletionTool(MCPTool):
    name = "run_completion"
    # What the agent does to other systems goes through its own approvals.
    read_only_hint = False
    destructive_hint = False
    counts_as_prompt = True
    task_support = "optional"
    description = (
        "Ask Bag of Words' analyst agent a question or give it a task, end to end: it plans, "
        "queries the data, builds charts or dashboards and answers. Use it for anything that "
        "needs analysis; it may take a few minutes. Starts a new report unless report_id is given "
        "(pass it to continue a conversation). Model, agents and folders are optional: by default "
        "it uses your default model and every agent you can access; call list_models or "
        "browse_agents only when the user names one. The result has the answer, the charts and "
        "dashboards it created (artifact_id for edit_artifact) and a link to the report."
    )

    @property
    def meta(self) -> Optional[Dict[str, Any]]:
        return RUN_UI

    @property
    def input_schema(self) -> Dict[str, Any]:
        return RunCompletionInput.model_json_schema()

    def result_is_error(self, result: Any) -> bool:
        return isinstance(result, dict) and result.get("status") == "error"

    async def _start(self, data: RunCompletionInput, db: AsyncSession, user: User, organization: Organization):
        """Create the report if needed and start the run. Returns (handle_or_receipt, report_id)."""
        from app.schemas.completion_v2_schema import CompletionCreate, PromptSchema
        from app.services.completion_service import CompletionService

        if data.report_id:
            report = await self._load_report(db, data.report_id, user, organization)
            report_id = str(report.id)
            report_mode = getattr(report, "mode", None) or "chat"
            # A report's mode is set (and permission-checked) when it is created
            # or switched in BOW, not per message: refuse rather than quietly
            # running the other kind of turn.
            if data.mode and data.mode != report_mode:
                raise ValueError(
                    f"This report is in {report_mode} mode. Start a {data.mode} run on a new report "
                    "(omit report_id), or switch the report's mode in Bag of Words."
                )
            mode = report_mode
        else:
            from app.ai.tools.mcp.create_report import CreateReportTool
            title = data.title or (data.prompt.strip().splitlines()[0][:80] if data.prompt.strip() else "MCP run")
            mode = data.mode or "chat"
            report_args = {"title": title, "agent_folder_ids": data.agent_folder_ids or [],
                           "data_source_ids": data.data_source_ids or []}
            if mode == "training":
                report_args["mode"] = "training"
            created = await CreateReportTool().execute(report_args, db, user, organization)
            report_id = created["report_id"]
            await db.commit()

        try:
            from app.services.obo_recovery_service import recover_report_connections
            await recover_report_connections(db, user, organization, report_id)
        except Exception:
            logger.debug("run_completion: connection recovery skipped", exc_info=True)

        model_db_id = await _resolve_model_id(db, organization, user, data.model_id)
        prompt = PromptSchema(
            content=data.prompt,
            model_id=model_db_id,
            reasoning_effort=data.reasoning_effort,
            file_ids=data.file_ids,
            response_locale=data.response_locale,
            metadata=data.metadata,
            citations=data.citations,
            follow_ups=data.follow_ups,
            suggest_instructions=data.suggest_instructions,
            platform="mcp",
            mode=mode,
        )
        handle = await CompletionService().create_completion_stream(
            db, report_id, CompletionCreate(prompt=prompt, queue_if_busy=data.queue_if_busy),
            user, organization,
            # The MCP route already counted this call (counts_as_prompt).
            count_as_user_prompt=False,
            return_handle=True,
        )
        return handle, report_id

    @staticmethod
    def _queued_result(receipt: Any, report_id: str) -> Dict[str, Any]:
        system = getattr(receipt, "completions", None) or []
        queued_id = None
        for c in system:
            if getattr(c, "role", None) == "user":
                queued_id = str(c.id)
        return {
            "status": "queued",
            "finished": False,
            "report_id": report_id,
            "queued_prompt_id": queued_id,
            "report_url": runs.report_url(report_id),
            "message": "The report is busy; the prompt is queued and runs when the current run finishes.",
        }

    async def execute(self, args: Dict[str, Any], db: AsyncSession, user: User, organization: Organization) -> Dict[str, Any]:
        data = RunCompletionInput(**args)
        try:
            handle, report_id = await self._start(data, db, user, organization)
        except (ValueError, HTTPException) as exc:
            detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
            return {"status": "error", "finished": True, "error": str(detail)}

        from app.services.completion_service import CompletionRunHandle
        if not isinstance(handle, CompletionRunHandle):
            return self._queued_result(handle, report_id)

        completion_id = handle.system_completion_id
        if not data.wait:
            return {
                "completion_id": completion_id,
                "report_id": report_id,
                "status": "in_progress",
                "finished": False,
                "model": handle.model_id,
                "report_url": runs.report_url(report_id),
                "message": "Running. Poll get_completion with this completion_id (wait_seconds up to 50).",
            }

        from app.dependencies import async_session_maker
        try:
            await self._relay_progress(handle)
        except asyncio.CancelledError:
            # The client cancelled this call (notifications/cancelled): it no
            # longer wants the run, so stop it. A dropped connection does not
            # get here; that run goes on and get_completion can pick it up.
            async with async_session_maker() as session:
                await stop_run(session, completion_id, user, organization)
            raise

        # The first turn may only have launched sub-agents: wait for the turns
        # their results cause, so the caller gets the answer and not "started,
        # I will report back". Progress lines keep the call alive meanwhile.
        started = time.monotonic()
        while True:
            await runs.wait_until_finished(
                async_session_maker, completion_id, user, organization, timeout=HEARTBEAT_SECONDS)
            async with async_session_maker() as session:
                row, pending = await runs.load_settled_run(session, completion_id, user, organization)
                if row is None:
                    return {"status": "error", "finished": True, "error": "The run is no longer available."}
                if not pending or time.monotonic() - started > SUB_AGENT_WAIT_SECONDS:
                    result = await runs.run_result(session, row, user, organization)
                    if pending:
                        result.update({
                            "finished": False, "completion_id": completion_id,
                            "message": "Sub-agents are still working. Poll get_completion with this completion_id.",
                        })
                    return result
            try:
                await report_progress(f"Sub-agents are working ({int(time.monotonic() - started)}s)")
            except asyncio.CancelledError:
                async with async_session_maker() as session:
                    await stop_run(session, completion_id, user, organization)
                raise

    async def _relay_progress(self, handle) -> None:
        """Turn the run's live events into progress lines until it ends."""
        from app.streaming.completion_stream import CompletionEventQueue, HEARTBEAT, STREAM_DONE

        text = runs.ProgressText(handle.report_id)
        started = time.monotonic()
        last = f"Started with {handle.model_id}"
        await report_progress(last)
        while True:
            item = await CompletionEventQueue.next_event(handle.events, timeout=HEARTBEAT_SECONDS)
            if item is STREAM_DONE:
                break
            if item is HEARTBEAT:
                elapsed = int(time.monotonic() - started)
                await report_progress(f"Still working ({elapsed}s): {last}")
                continue
            line = text.describe(item)
            if line:
                last = line
                await report_progress(line)
        await report_progress("Finished, collecting the result")

    async def start_task(self, args: Dict[str, Any], db: AsyncSession, user: User, organization: Organization) -> Dict[str, Any]:
        data = RunCompletionInput(**args)
        handle, report_id = await self._start(data, db, user, organization)
        from app.services.completion_service import CompletionRunHandle
        if not isinstance(handle, CompletionRunHandle):
            raise ValueError("The report is busy and the prompt was queued; queued prompts cannot run as tasks.")
        from app.dependencies import async_session_maker
        async with async_session_maker() as session:
            row = await runs.load_run(session, handle.system_completion_id, user, organization)
            return runs.task_object(row, status_message=f"Started with {handle.model_id}")


class GetCompletionTool(MCPTool):
    name = "get_completion"
    read_only_hint = True
    description = (
        "Check a run started with run_completion: its status, what it is doing now, and once it "
        "has finished its answer, charts and dashboards. Pass wait_seconds to block until it "
        f"finishes (up to {MAX_WAIT_SECONDS}s per call); call again while finished is false."
    )

    @property
    def meta(self) -> Optional[Dict[str, Any]]:
        return RUN_UI

    @property
    def input_schema(self) -> Dict[str, Any]:
        return GetCompletionInput.model_json_schema()

    def result_is_error(self, result: Any) -> bool:
        return isinstance(result, dict) and (result.get("status") == "error" or result.get("found") is False)

    async def execute(self, args: Dict[str, Any], db: AsyncSession, user: User, organization: Organization) -> Dict[str, Any]:
        data = GetCompletionInput(**args)
        from app.dependencies import async_session_maker
        row = await runs.wait_until_finished(
            async_session_maker, data.completion_id, user, organization,
            timeout=float(data.wait_seconds),
        )
        if row is None:
            # Unknown, someone else's, or not a run: one answer for all three.
            return {"found": False, "error": f"No run {data.completion_id} that you started. "
                    "Use the completion_id that run_completion returned."}
        async with async_session_maker() as session:
            row, pending = await runs.load_settled_run(session, data.completion_id, user, organization)
            if runs.is_finished(row) and not pending:
                return await runs.run_result(session, row, user, organization)
            return {
                "completion_id": str(data.completion_id),
                "report_id": str(row.report_id),
                "status": runs.effective_status(row),
                "finished": False,
                "model": row.model,
                "current_step": await runs.latest_step(session, str(row.id)),
                "report_url": runs.report_url(str(row.report_id)),
            }


class StopCompletionTool(MCPTool):
    name = "stop_completion"
    read_only_hint = False
    destructive_hint = True
    description = (
        "Stop a run started with run_completion. What it produced so far stays in the report."
    )

    @property
    def input_schema(self) -> Dict[str, Any]:
        return StopCompletionInput.model_json_schema()

    def result_is_error(self, result: Any) -> bool:
        return isinstance(result, dict) and result.get("found") is False

    async def execute(self, args: Dict[str, Any], db: AsyncSession, user: User, organization: Organization) -> Dict[str, Any]:
        data = StopCompletionInput(**args)
        return await stop_run(db, data.completion_id, user, organization)


async def stop_run(db: AsyncSession, completion_id: str, user: User, organization: Organization) -> Dict[str, Any]:
    """Stop a run the caller owns. Shared by stop_completion and tasks/cancel."""
    row = await runs.load_run(db, completion_id, user, organization)
    if row is None:
        return {"stopped": False, "found": False,
                "error": f"No run {completion_id} that you started."}
    if runs.is_finished(row):
        return {"stopped": False, "completion_id": str(row.id), "status": runs.effective_status(row),
                "message": "The run had already finished."}
    from app.services.completion_service import CompletionService
    await CompletionService().update_completion_sigkill(db, str(row.id), user, organization)
    return {"stopped": True, "completion_id": str(row.id), "status": "stopped",
            "report_url": runs.report_url(str(row.report_id))}
