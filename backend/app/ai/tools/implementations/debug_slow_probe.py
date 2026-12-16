"""debug_slow_probe — a test-only slow, backgroundable tool.

Isolates the background-run machinery (docs/design/background-tool-execution.md
§9 Loop A) from create_data: it emits structured progress each step, honours
its kill event, can fail on purpose, and writes nothing. Registered only when
``TESTING=true`` or ``BOW_ENABLE_DEBUG_TOOLS=1``; never in a normal catalog.
"""
from __future__ import annotations

import asyncio
import os
from typing import Any, AsyncIterator, Dict, Type

from pydantic import BaseModel

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.events import (
    ToolEndEvent,
    ToolEvent,
    ToolProgressEvent,
    ToolStartEvent,
)
from app.ai.tools.schemas.tool_jobs import DebugSlowProbeInput


def debug_tools_enabled() -> bool:
    return (
        os.environ.get("TESTING", "").strip().lower() == "true"
        or os.environ.get("BOW_ENABLE_DEBUG_TOOLS", "").strip().lower() in ("1", "true", "yes")
    )


class DebugSlowProbeTool(Tool):
    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="debug_slow_probe",
            description="Test-only: sleeps step_s per step for steps steps, reporting progress; fails at fail_at.",
            category="action",
            version="1.0.0",
            input_schema=DebugSlowProbeInput.model_json_schema(),
            max_retries=0,
            timeout_seconds=30,
            idempotent=False,
            is_active=debug_tools_enabled(),
            backgroundable=True,
            default_wait_s=120,
            max_background_s=1800,
            tags=["debug"],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return DebugSlowProbeInput

    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        data = DebugSlowProbeInput(**tool_input)
        kill = runtime_ctx.get("sigkill_event")
        yield ToolStartEvent(type="tool.start", payload={"steps": data.steps})
        for i in range(1, data.steps + 1):
            if data.fail_at is not None and i >= data.fail_at:
                yield ToolEndEvent(type="tool.end", payload={
                    "output": {"success": False, "error_message": f"probe failed at step {i}"},
                    "observation": {"success": False, "summary": f"probe failed at step {i}",
                                    "error": {"type": "probe_failure", "message": f"probe failed at step {i}"}},
                })
                return
            if kill is not None:
                try:
                    await asyncio.wait_for(kill.wait(), timeout=data.step_s)
                except asyncio.TimeoutError:
                    pass
                if kill.is_set():
                    yield ToolEndEvent(type="tool.end", payload={
                        "output": {"success": False, "stopped": True, "steps_done": i - 1},
                        "observation": {"success": False, "stopped": True,
                                        "summary": f"probe stopped after {i - 1} steps"},
                    })
                    return
            else:
                await asyncio.sleep(data.step_s)
            yield ToolProgressEvent(type="tool.progress", payload={
                "stage": "probing", "done": i, "total": data.steps, "unit": "steps",
                "message": f"step {i}/{data.steps}",
            })
        yield ToolEndEvent(type="tool.end", payload={
            "output": {"success": True, "summary": "probe done", "steps": data.steps},
            "observation": {"success": True, "summary": "probe done", "steps": data.steps},
        })
