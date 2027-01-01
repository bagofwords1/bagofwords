"""Enforce browser authorization at entry and at the evidence boundary."""
from functools import wraps
import logging
from urllib.parse import urlsplit

from app.ai.tools.schemas import ToolEndEvent
from app.ai.tools.schemas.browser import BrowserOutput
from app.ai.tools.implementations._browser_common import browser_connections, session_manager, url_matches_patterns
from app.services.artifact_verification_policy import require_browser_access

logger = logging.getLogger(__name__)


class _SessionScopeError(PermissionError):
    pass


class _PageOutsideAllowlist(PermissionError):
    pass


def guard_browser_tool(run_stream):
    @wraps(run_stream)
    async def guarded(self, tool_input, runtime_ctx):
        # Validate before interpreting IDs, and never mutate the agent's shared ctx.
        data = self.input_model(**tool_input)
        ctx = dict(runtime_ctx)
        # The check below swaps ctx["report"] for a verified stub without the
        # loaded files; tools that save report files need the agent's own object.
        ctx["agent_report"] = runtime_ctx.get("report")
        artifact_id = getattr(data, "artifact_id", None)
        session_id = getattr(data, "session_id", None)

        async def check(*, returning=False):
            nonlocal artifact_id
            try:
                session = session_manager.get(session_id, ctx, strict=True) if session_id else None
            except PermissionError as exc:
                raise _SessionScopeError from exc
            if session and session.preview:
                if getattr(data, "url", None):
                    raise _SessionScopeError
                artifact_id = session.preview.artifact["id"]
            policy = await require_browser_access(ctx, artifact_id)
            if not artifact_id:
                ctx["report"] = policy.report
                if session:
                    # The session belongs to one connection; it keeps working
                    # only while that connection is still attached.
                    attached = browser_connections(ctx)
                    conn = next((c for c in attached if c.id == session.connection_id), None)
                    if conn is None and not session.connection_id:
                        # A session that was not opened for a particular
                        # connection follows the report's first one.
                        conn = attached[0] if attached else None
                    if conn is None:
                        raise PermissionError("The browser connection is no longer attached to this report")
                    session.patterns, session.allow_downloads = list(conn.patterns), conn.allow_downloads
                    # URL navigation can recover from a blocked/failed page;
                    # reading that page or returning its evidence cannot.
                    reads_current_page = returning or self.metadata.name != "browser_navigate"
                    if (reads_current_page and session.page and session.page.url != "about:blank"
                            and not url_matches_patterns(session.page.url, session.patterns)):
                        # A redirect can land outside the allowlist. Keep credentials,
                        # paths and query tokens out of the tool observation.
                        page = urlsplit(session.page.url)
                        host = page.hostname if page.scheme in ("http", "https") else None
                        destination = f" on {host}" if host else ""
                        raise _PageOutsideAllowlist(
                            f"The page{destination} is outside this browser connection's allowed URLs. "
                            "Check the final destination after redirects against the connection's allowlist."
                        )

        try:
            await check()
            async for event in run_stream(self, tool_input, ctx):
                if event.type == "tool.end":
                    # Re-resolve the new session too, including navigation failures.
                    session_id = (event.payload.get("output") or {}).get("session_id") or session_id
                    await check(returning=True)
                yield event
        except Exception as exc:
            if not isinstance(exc, PermissionError):
                logger.warning("Browser operation or access check failed", exc_info=True)
            if not isinstance(exc, _SessionScopeError):
                await session_manager.close_preview(ctx)
                if session_id:
                    session = session_manager.get(session_id, ctx)
                    if session:
                        await session_manager._close(session_id)
            denied = isinstance(exc, PermissionError)
            message = ("Browser access is restricted by the current organization policy or report access."
                       if denied else "Browser access could not be verified. Retry verification.")
            code = "preview_restricted" if denied else "preview_unavailable"
            if isinstance(exc, _SessionScopeError):
                message = "This browser session cannot be used in the current scope."
                code = "session_scope_mismatch"
            elif isinstance(exc, _PageOutsideAllowlist):
                message = str(exc)
                code = "not_allowed"
            output = BrowserOutput(success=False, error_message=message,
                                   error_code=code).model_dump()
            yield ToolEndEvent(type="tool.end", payload={"output": output,
                "observation": {"success": False, "summary": message}})
    return guarded
