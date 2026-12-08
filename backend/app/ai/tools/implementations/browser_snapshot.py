"""browser_snapshot — re-read the current page as an accessibility tree with refs."""
from typing import Any, AsyncIterator, Dict, Type

from pydantic import BaseModel

from app.ai.tools.implementations._browser_policy import guard_browser_tool
from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas import ToolEvent, ToolStartEvent, ToolEndEvent
from app.ai.tools.schemas.browser import BrowserSnapshotInput, BrowserOutput
from app.ai.tools.implementations._browser_common import (
    build_snapshot,
    collect_downloads,
    detect_block,
    downloads_hint,
    session_manager,
    settle_downloads,
)


class BrowserSnapshotTool(Tool):
    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="browser_snapshot",
            description=(
                "Re-read the current browser page as an accessibility tree where "
                "every interactive element has a ref (e.g. [ref=e12]). Call this "
                "after a browser_act that changed the page — refs from an older "
                "snapshot are invalid once the page navigates or its DOM changes. "
                "It also saves and lists (under 'downloads') files that finished "
                "arriving since the last browser step, e.g. a slow download."
            ),
            category="both",
            version="1.0.0",
            input_schema=BrowserSnapshotInput.model_json_schema(),
            output_schema=BrowserOutput.model_json_schema(),
            requires_capability="browser",
            timeout_seconds=30,
            idempotent=True,
            tags=["browser", "web", "snapshot"],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return BrowserSnapshotInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return BrowserOutput

    @guard_browser_tool
    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        data = BrowserSnapshotInput(**tool_input)
        yield ToolStartEvent(type="tool.start", payload={"title": data.title or "Reading the page"})

        s = session_manager.get(data.session_id, runtime_ctx)
        if s is None or s.page is None:
            yield ToolEndEvent(type="tool.end", payload={
                "output": BrowserOutput(success=False, error_message="No active browser session; call browser_navigate first.", error_code="no_session").model_dump(),
                "observation": {"summary": "No active browser session.", "success": False},
            })
            return

        if s.preview:
            from app.ai.tools.implementations._artifact_browser import run_artifact_operation
            try:
                result = await run_artifact_operation(s, "snapshot", data, runtime_ctx)
                yield ToolEndEvent(type="tool.end", payload=result)
            except Exception as e:
                from app.ai.tools.implementations._artifact_browser import artifact_operation_failure
                yield ToolEndEvent(type="tool.end", payload=await artifact_operation_failure(s, e, runtime_ctx))
            return

        # Files that arrived since the last browser step (a slow download
        # finishing after the click returned) are saved and reported here.
        s.pending_downloads = []
        await session_manager.track_downloads(s, runtime_ctx)
        await settle_downloads(s, wait_s=0)
        downloads = await collect_downloads(s, runtime_ctx)
        snap, truncated = await build_snapshot(s.page, full=data.full, max_chars=data.max_chars)
        blocked = await detect_block(s.page)
        cur_url = s.page.url
        title = await s.page.title()
        out = BrowserOutput(success=True, session_id=s.session_id, url=cur_url, title=title,
                            snapshot=snap, truncated=truncated, blocked_reason=blocked,
                            downloads=downloads or None)
        yield ToolEndEvent(type="tool.end", payload={
            "output": out.model_dump(),
            "observation": {"summary": f"Snapshot of {cur_url}." + downloads_hint(downloads), "success": True,
                            "url": cur_url, "title": title, "snapshot": snap, "blocked_reason": blocked,
                            "downloads": downloads or None},
        })
