"""run_broadcast — run an existing broadcast again (docs/design/broadcasts-plan.md §7).

Used by scheduled tasks in "rerun the agent" mode: the agent redoes the
analysis, then calls this with the new recipients step. Every draft is
written and checked, and the run waits for a person with send permission to
approve it (they are notified). It never sends on its own.
"""
from __future__ import annotations

import logging
from typing import Any, AsyncIterator, Dict, Type

from pydantic import BaseModel

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.broadcast import CreateBroadcastOutput, RunBroadcastInput
from app.ai.tools.schemas.events import ToolEndEvent, ToolErrorEvent, ToolEvent, ToolStartEvent

logger = logging.getLogger(__name__)


class RunBroadcastTool(Tool):

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="run_broadcast",
            description=(
                "ACTION: run an existing broadcast again, optionally from a new create_data step with the same "
                "columns (pass recipients_step_id). All drafts are written and checked; the run then waits for a "
                "person to approve it (they are notified). Use when a scheduled task asks you to redo a broadcast."
            ),
            category="action",
            version="1.0.0",
            input_schema=RunBroadcastInput.model_json_schema(),
            output_schema=CreateBroadcastOutput.model_json_schema(),
            max_retries=0,
            timeout_seconds=900,
            idempotent=False,
            required_permissions=["create_broadcasts"],
            allowed_modes=["chat", "training"],
            tags=["broadcast"],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return RunBroadcastInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return CreateBroadcastOutput

    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        try:
            spec = RunBroadcastInput(**(tool_input or {}))
        except Exception as e:
            yield ToolErrorEvent(type="tool.error", payload={"error": f"Invalid input: {e}", "code": "INVALID_INPUT"})
            return
        yield ToolStartEvent(type="tool.start", payload={"broadcast_id": spec.broadcast_id})
        db, organization, user = runtime_ctx.get("db"), runtime_ctx.get("organization"), runtime_ctx.get("user")
        from app.errors import AppError
        from app.models.broadcast import RUN_WAITING_APPROVAL
        from app.services.broadcast_service import PENDING_TTL, _now, broadcast_service as svc
        out = CreateBroadcastOutput(success=False, status="failed", broadcast_id=spec.broadcast_id)
        try:
            b = await svc.get(db, spec.broadcast_id, organization.id)
            new_step = spec.recipients_step_id
            if new_step:
                # Same leniency as create_broadcast: a query/visualization id
                # or a prefix of the table's ids works; a miss lists the tables.
                from app.ai.tools.implementations._broadcast_steps import (
                    describe_tables, load_report_tables, resolve_ref)
                tables = await load_report_tables(db, str(b.report_id))
                resolved = resolve_ref(new_step, tables)
                if resolved is None:
                    yield ToolEndEvent(type="tool.end", payload={"output": out.model_dump(), "observation": {
                        "summary": f"Could not run the broadcast: '{new_step}' is not a table in this conversation. "
                                   + describe_tables(tables, b.key_column), "artifacts": []}})
                    return
                new_step = resolved
            if new_step and new_step != b.recipients_step_id:
                b = await svc.update(db, organization, b, user, {"recipients_step_id": new_step})
            else:
                await svc.require_role(db, b, user, "edit")
            run = await svc.start_run(db, b, user, trigger="tool", write_all=True)
            run.status = RUN_WAITING_APPROVAL
            run.expires_at = _now() + PENDING_TTL
            await db.commit()
            await svc._notify_approvers(db, b, run, title=f"“{b.title}” is ready to send to {run.to_send} people")
        except AppError as e:
            yield ToolEndEvent(type="tool.end", payload={"output": out.model_dump(), "observation": {
                "summary": f"Could not run the broadcast: {e.message}", "artifacts": []}})
            return
        out.success, out.status, out.run_id = True, "waiting_approval", run.id
        out.to_send, out.skipped, out.unreachable, out.failed = run.to_send, run.skipped, run.unreachable, run.failed
        changed = "; ".join(w["text"] for w in (run.warnings or []))
        summary = (f"{run.written} messages written for “{b.title}” ({run.failed} could not be written, {run.skipped} skipped, "
                   f"{run.unreachable} unreachable). It waits for approval; approvers were notified. Nothing was sent."
                   + (f" Different from the last send: {changed}." if changed else ""))
        out.message = summary
        yield ToolEndEvent(type="tool.end", payload={"output": out.model_dump(), "observation": {"summary": summary, "artifacts": []}})
