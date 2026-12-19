"""browser_navigate — open (or reuse) the report's browser session at a URL."""
from typing import Any, AsyncIterator, Dict, Optional, Type

from pydantic import BaseModel

from app.ai.tools.implementations._browser_policy import guard_browser_tool
from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas import ToolEvent, ToolStartEvent, ToolProgressEvent, ToolEndEvent
from app.ai.tools.schemas.browser import BrowserNavigateInput, BrowserOutput
from app.ai.tools.implementations._browser_common import (
    NAV_TIMEOUT_MS,
    build_snapshot,
    capture_displayed_file,
    collect_downloads,
    detect_block,
    downloads_hint,
    browser_connections,
    connection_for_url,
    is_download_navigation_error,
    session_manager,
    settle_downloads,
)


class BrowserNavigateTool(Tool):
    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="browser_navigate",
            description=(
                "Open a web page in a real browser and return an accessibility "
                "snapshot of it. Use this to start a browsing task or to move to a "
                "new URL. The URL must be within the browser connection's allowlist. "
                "Returns a session_id — pass it to browser_snapshot / browser_act / "
                "browser_extract / browser_vision to keep working in the same page. "
                "Files the page hands over (a download, a PDF opened in a new tab, "
                "a file URL) are saved to the conversation and listed under "
                "'downloads' with a file_id: read a document (PDF, Word) with "
                "read_file, a spreadsheet with inspect_data, and call attach_file "
                "with those file_ids (no connection_id) to keep the file in the "
                "report. To verify an internal data app, "
                "pass artifact_id instead of url: this opens its real viewer and "
                "parameter bridge without a browser connector. Returns initial "
                "snapshot, declared parameters, and automatic runtime/query evidence. "
                "In an artifact preview every bow.* call is exercised and reported in "
                "evidence.sdk_calls (failures also in evidence.errors): records, files, "
                "bow.ai and bow.conversations run simulated (no model, no writes) but "
                "against the real conversation policy, so click through the app's main "
                "flow (start a conversation, send a question) to verify it; a refused "
                "call shows the same error code the live app would get."
            ),
            category="both",
            version="1.0.0",
            input_schema=BrowserNavigateInput.model_json_schema(),
            output_schema=BrowserOutput.model_json_schema(),
            requires_capability="browser",
            timeout_seconds=NAV_TIMEOUT_MS // 1000 + 20 + 10,
            tags=["browser", "web", "navigate"],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return BrowserNavigateInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return BrowserOutput

    def _fail(self, msg: str, code: str, **extra) -> ToolEndEvent:
        return ToolEndEvent(type="tool.end", payload={
            "output": BrowserOutput(success=False, error_message=msg, error_code=code, **extra).model_dump(),
            "observation": {"summary": msg, "success": False},
        })

    @guard_browser_tool
    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        data = BrowserNavigateInput(**tool_input)
        yield ToolStartEvent(type="tool.start", payload={"title": data.title or ("Verifying app interactions" if data.artifact_id else f"Opening {data.url}"), "url": data.url})

        if data.artifact_id:
            from app.ai.tools.implementations._artifact_browser import navigate_artifact
            try:
                result = await navigate_artifact(data, runtime_ctx)
                yield ToolEndEvent(type="tool.end", payload=result)
            except Exception as e:
                yield self._fail(str(e)[:1500], "preview_restricted" if isinstance(e, PermissionError) else "preview_unavailable")
            return

        if data.session_id:
            try:
                prior = session_manager.get(data.session_id, runtime_ctx, strict=True)
                if prior is not None and prior.preview:
                    raise PermissionError("Internal previews cannot navigate external URLs")
            except PermissionError:
                yield self._fail("This session cannot be used for URL navigation", "session_scope_mismatch")
                return

        connections = browser_connections(runtime_ctx)
        if not connections:
            yield self._fail("No browser connection is attached to this report.", "no_connection")
            return

        if data.url and data.url.strip().lower().startswith(("blob:", "data:")):
            # A blob: URL names an object held in memory by the tab that made
            # it; no other browser (including this one) can open it, so this
            # is not an allowlist question.
            yield self._fail(
                f"{data.url[:120]} is a temporary in-page URL ({data.url.split(':', 1)[0]}:) that only "
                f"exists inside the browser tab that created it, so it cannot be opened directly. "
                f"Open the page that offers the file with browser_navigate, then click its "
                f"download/open control with browser_act: files it produces are saved to the "
                f"report and listed under 'downloads'.",
                "unsupported_url", url=data.url,
            )
            return

        # Each connection is its own target: the URL is opened by the
        # connection that allows it, with that connection's identity.
        conn = connection_for_url(connections, data.url)
        if conn is None:
            patterns = [p for c in connections for p in c.patterns]
            allowed = "; ".join(patterns[:15]) if patterns else "(none configured)"
            yield self._fail(
                f"{data.url} is outside this browser connection's allowed URLs. "
                f"You may only open URLs matching one of these patterns: {allowed}. "
                f"Retry browser_navigate with a URL that matches, or tell the user the "
                f"page they want is not in the allowlist.",
                "not_allowed", url=data.url, blocked_reason="allowlist",
            )
            return

        yield ToolProgressEvent(type="tool.progress", payload={"stage": "launching"})
        try:
            s = await session_manager.open(
                str(runtime_ctx["report"].id), list(conn.patterns), conn.allow_downloads,
                runtime_ctx=runtime_ctx, connection=conn, viewport=data.viewport,
            )
            await session_manager.track_downloads(s, runtime_ctx)
        except Exception as e:
            yield self._fail(f"Could not start the browser: {e}", "launch_failed")
            return

        yield ToolProgressEvent(type="tool.progress", payload={"stage": "navigating"})
        s.pending_downloads = []
        try:
            resp = await s.page.goto(data.url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            status = resp.status if resp else None
        except Exception as e:
            if not is_download_navigation_error(e):
                yield self._fail(f"Navigation failed: {e}", "nav_failed", session_id=s.session_id, url=data.url)
                return
            # The URL is a file (e.g. a PDF), not a page: it was downloaded.
            await settle_downloads(s)
            await collect_downloads(s, runtime_ctx)
            if not s.pending_downloads:
                msg = (
                    "The URL is a file download, but downloads are disabled for this browser connection."
                    if not s.allow_downloads else
                    f"The URL is a file download, but saving it failed: {e}"
                )
                yield self._fail(msg, "download_failed", session_id=s.session_id, url=data.url)
                return
            names = ", ".join(d["filename"] for d in s.pending_downloads)
            out = BrowserOutput(success=True, session_id=s.session_id, url=data.url, downloads=s.pending_downloads)
            yield ToolEndEvent(type="tool.end", payload={
                "output": out.model_dump(),
                "observation": {
                    "summary": f"Downloaded {names} from {data.url}." + downloads_hint(s.pending_downloads), "success": True,
                    "url": data.url, "downloads": s.pending_downloads, "session_id": s.session_id,
                },
            })
            return
        await settle_downloads(s, wait_s=0)
        await capture_displayed_file(s, s.page)
        await collect_downloads(s, runtime_ctx)

        snap, truncated = await build_snapshot(s.page)
        blocked = await detect_block(s.page)
        cur_url = s.page.url
        title = await s.page.title()

        summary = f"Opened {cur_url}"
        if status:
            summary += f" ({status})"
        if blocked:
            summary += f" — blocked: {blocked}"
        summary += downloads_hint(s.pending_downloads)

        out = BrowserOutput(
            success=True, session_id=s.session_id, url=cur_url, title=title,
            snapshot=snap, truncated=truncated, blocked_reason=blocked,
            downloads=s.pending_downloads or None,
        )
        yield ToolEndEvent(type="tool.end", payload={
            "output": out.model_dump(),
            "observation": {
                "summary": summary, "success": True, "url": cur_url, "title": title,
                "snapshot": snap, "blocked_reason": blocked,
                "downloads": s.pending_downloads or None,
                "session_id": s.session_id,
            },
        })
