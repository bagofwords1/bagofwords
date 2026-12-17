"""tool_job_status — read a background run's state (read-only, on demand).

The counterpart of Codex's ``write_stdin`` poll, used only when the agent
wants to look: it is woken when a background job ends anyway. Scoped to the
current report; returns status, elapsed time and progress, never the output.
docs/design/background-tool-execution.md §4.4.
"""
from __future__ import annotations

import datetime as _dt
from typing import Any, AsyncIterator, Dict, Type

from pydantic import BaseModel

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.events import ToolEndEvent, ToolEvent, ToolStartEvent
from app.ai.tools.schemas.tool_jobs import ToolJobStatusInput, ToolJobStatusOutput


class ToolJobStatusTool(Tool):
    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="tool_job_status",
            description=(
                "Read the state of a step running in the background (a job_id from a "
                "running_in_background result): status, elapsed time and progress. You are "
                "woken when it finishes anyway, so call this only if you need to check now. "
                "Never re-run a call that is running in the background."
            ),
            category="research",
            version="1.0.0",
            input_schema=ToolJobStatusInput.model_json_schema(),
            output_schema=ToolJobStatusOutput.model_json_schema(),
            max_retries=0,
            timeout_seconds=10,
            idempotent=True,
            tags=["background", "status"],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return ToolJobStatusInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return ToolJobStatusOutput

    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        data = ToolJobStatusInput(**tool_input)
        yield ToolStartEvent(type="tool.start", payload={"job_id": data.job_id})
        out = await self._read(data.job_id, runtime_ctx)
        if out.success:
            summary = f"{out.tool_name} is {out.status} ({out.elapsed_s or 0}s)"
            if out.progress and out.progress.get("total"):
                summary += f", {int(out.progress.get('done') or 0):,}/{int(out.progress['total']):,}"
        else:
            summary = out.error or "No such background job on this report."
        observation = {**out.model_dump(exclude_none=True), "summary": summary}
        yield ToolEndEvent(type="tool.end", payload={"output": out.model_dump(), "observation": observation})

    @staticmethod
    async def _read(job_id: str, runtime_ctx: Dict[str, Any]) -> ToolJobStatusOutput:
        from sqlalchemy import select
        from app.models.agent_execution import AgentExecution
        from app.models.tool_execution import ToolExecution

        report = runtime_ctx.get("report")
        maker = runtime_ctx.get("read_session_maker") or runtime_ctx.get("session_maker")
        if report is None or maker is None:
            return ToolJobStatusOutput(success=False, job_id=job_id, error="No report context.")
        async with maker() as db:
            row = (await db.execute(
                select(ToolExecution)
                .join(AgentExecution, AgentExecution.id == ToolExecution.agent_execution_id)
                .where(ToolExecution.id == str(job_id), AgentExecution.report_id == str(report.id))
            )).scalar_one_or_none()
            if row is None:
                return ToolJobStatusOutput(success=False, job_id=job_id, error="No such background job on this report.")
            end = row.completed_at or _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)
            elapsed = int((end - row.started_at).total_seconds()) if row.started_at else None
            return ToolJobStatusOutput(
                success=True,
                job_id=str(row.id),
                tool_name=row.tool_name,
                status=row.status,
                elapsed_s=elapsed,
                progress=row.progress_json if isinstance(row.progress_json, dict) else None,
                result_summary=row.result_summary if row.status != "background" else None,
                error=row.error_message,
            )
