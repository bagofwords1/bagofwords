"""Stop Eval Run Tool — tear down an in-progress TestRun.

Thin wrapper over ``TestRunService.stop_run`` (the same path as the UI's
stop button and ``POST /api/tests/runs/{id}/stop``). Use when the user
asks to stop a run, or when a background run is superseded (e.g. the
instructions changed again and the old run's verdict no longer matters).
Stopping a wake-armed run still fires one final wake reporting the
stopped status.
"""
from typing import Any, AsyncIterator, Dict, Type
import logging

from pydantic import BaseModel
from sqlalchemy import select

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.events import (
    ToolEvent,
    ToolStartEvent,
    ToolEndEvent,
    ToolErrorEvent,
)
from app.ai.tools.schemas.stop_eval_run import StopEvalRunInput, StopEvalRunOutput
from app.core.eval_scope import eval_authority
from app.errors import reason_text

logger = logging.getLogger(__name__)


class StopEvalRunTool(Tool):
    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="stop_eval_run",
            description=(
                "ACTION: Stop an in-progress eval TestRun. In-flight cases are "
                "marked errored ('Stopped by user') and the run finalizes as "
                "'stopped'. Use when the user asks to stop a run or when a "
                "background run is superseded. Already-terminal runs are "
                "returned unchanged. Find run ids with get_eval_runs."
            ),
            category="action",
            version="1.0.0",
            input_schema=StopEvalRunInput.model_json_schema(),
            output_schema=StopEvalRunOutput.model_json_schema(),
            max_retries=0,
            timeout_seconds=30,
            idempotent=True,
            required_permissions=["manage_evals"],
            tags=["eval", "run", "stop"],
            allowed_modes=["training"],
            examples=[
                {
                    "input": {"run_id": "<run-uuid>"},
                    "description": "User said 'stop that eval run'",
                },
            ],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return StopEvalRunInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return StopEvalRunOutput

    async def run_stream(
        self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]
    ) -> AsyncIterator[ToolEvent]:
        try:
            data = StopEvalRunInput(**tool_input)
        except Exception as e:
            yield ToolErrorEvent(
                type="tool.error",
                payload={"error": f"Invalid input: {e}", "code": "INVALID_INPUT"},
            )
            return

        yield ToolStartEvent(type="tool.start", payload={"run_id": data.run_id})

        db = runtime_ctx.get("db")
        organization = runtime_ctx.get("organization")
        user = runtime_ctx.get("user")
        if not all([db, organization, user]):
            yield ToolErrorEvent(
                type="tool.error",
                payload={"error": "Missing required runtime context (db, organization, user)", "code": "MISSING_CONTEXT"},
            )
            return

        try:
            # Admission: a grant on any agent, folder or the organization. What
            # the caller may then see or change is decided per case.
            authority = await eval_authority(db, str(user.id), str(organization.id))
            if not authority.any:
                yield ToolErrorEvent(
                    type="tool.error",
                    payload={"error": "Missing manage_evals permission", "code": "PERMISSION_DENIED"},
                )
                return

            from app.services.test_run_service import TestRunService

            # Stopping takes what reading the run does: every case in it.
            from app.models.eval import TestResult
            from app.routes.test import run_reader
            may_read = await run_reader(db, user, organization)
            if not await may_read((await db.scalars(
                    select(TestResult).where(TestResult.run_id == str(data.run_id)))).all()):
                yield ToolErrorEvent(
                    type="tool.error",
                    payload={"error": "Missing manage_evals permission", "code": "PERMISSION_DENIED"},
                )
                return

            try:
                run = await TestRunService().stop_run(db, str(organization.id), user, str(data.run_id))
            except Exception as stop_err:
                detail = reason_text(stop_err)
                output = StopEvalRunOutput(
                    success=False,
                    run_id=str(data.run_id),
                    rejected_reason="stop_failed",
                    message=str(detail),
                )
                yield ToolEndEvent(
                    type="tool.end",
                    payload={
                        "output": output.model_dump(),
                        "observation": {"summary": f"stop_eval_run rejected: {detail}", "artifacts": []},
                    },
                )
                return

            summary = dict(run.summary_json or {})
            output = StopEvalRunOutput(
                success=True,
                run_id=str(run.id),
                status=run.status,
                total=int(summary.get("total") or 0),
                passed=int(summary.get("passed") or 0),
                failed=int(summary.get("failed") or 0),
                errors=int(summary.get("errors") or 0),
                stopped=int(summary.get("stopped") or 0),
                unchecked=int(summary.get("unchecked") or 0),
                message=f"Run {run.id} is now '{run.status}'.",
            )
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": output.model_dump(),
                    "observation": {
                        "summary": output.message,
                        "artifacts": [
                            {"type": "eval_run", "run_id": str(run.id), "status": run.status}
                        ],
                    },
                },
            )
        except Exception as e:
            logger.exception(f"stop_eval_run failed: {e}")
            yield ToolErrorEvent(
                type="tool.error",
                payload={"error": f"Stop failed: {e}", "code": "STOP_FAILED"},
            )
