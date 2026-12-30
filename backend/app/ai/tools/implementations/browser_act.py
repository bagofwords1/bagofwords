"""browser_act — interact with an element from the latest snapshot (by ref).

Actions: click, type, press, hover, select, scroll. Elements are addressed by
the ref from the most recent snapshot; a ref that no longer resolves returns a
typed `stale_ref` error so the model re-snapshots instead of blindly retrying.

Phase 1 note: this is the one *write* tool. It only operates inside a page the
allowlist already permits. A per-agent "confirm before interacting" policy is a
planned follow-up (via the ConnectionTool overlay), not wired here yet.
"""
from typing import Any, AsyncIterator, Dict, Type

from pydantic import BaseModel

from app.ai.tools.implementations._browser_policy import guard_browser_tool
from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas import ToolEvent, ToolStartEvent, ToolProgressEvent, ToolEndEvent
from app.ai.tools.schemas.browser import BrowserActInput, BrowserOutput
from app.ai.tools.implementations._browser_common import (
    ACTION_TIMEOUT_MS,
    DOWNLOAD_SETTLE_S,
    PAGE_FETCH_WAIT_S,
    build_snapshot,
    detect_block,
    collect_downloads,
    downloads_hint,
    mark_action,
    pending_file_request,
    follow_new_tab,
    session_manager,
    settle_downloads,
)

_ACTIONS = {"click", "type", "press", "hover", "select", "scroll"}


class BrowserActTool(Tool):
    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="browser_act",
            description=(
                "Interact with an element on the current browser page. `ref` is an "
                "element ref from the most recent snapshot (e.g. 'e12'). `action` is "
                "one of click, type, press, hover, select, scroll. For 'type' put the "
                "text in `text`; for 'press' put the key (e.g. 'Enter') in `text`; for "
                "'select' put the option label/value in `text`. Returns a fresh "
                "snapshot. If a ref is stale, re-run browser_snapshot and use the new ref."
            ),
            category="both",
            version="1.0.0",
            input_schema=BrowserActInput.model_json_schema(),
            output_schema=BrowserOutput.model_json_schema(),
            requires_capability="browser",
            timeout_seconds=ACTION_TIMEOUT_MS // 1000 + 20 + PAGE_FETCH_WAIT_S + 10,
            tags=["browser", "web", "act", "click", "type"],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return BrowserActInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return BrowserOutput

    def _fail(self, msg: str, code: str, **extra) -> ToolEndEvent:
        return ToolEndEvent(type="tool.end", payload={
            "output": BrowserOutput(success=False, error_message=msg, error_code=code, **extra).model_dump(),
            "observation": {"summary": msg, "success": False, "error_code": code},
        })

    @guard_browser_tool
    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        data = BrowserActInput(**tool_input)
        action = (data.action or "").strip().lower()
        yield ToolStartEvent(type="tool.start", payload={
            "title": data.title or f"{action or 'act'} on {data.ref}", "action": action, "ref": data.ref,
        })

        if action not in _ACTIONS:
            yield self._fail(f"Unknown action '{data.action}'. Use one of: {', '.join(sorted(_ACTIONS))}.", "bad_action")
            return

        s = session_manager.get(data.session_id, runtime_ctx)
        if s is None or s.page is None:
            yield self._fail("No active browser session; call browser_navigate first.", "no_session")
            return

        if s.preview:
            from app.ai.tools.implementations._artifact_browser import run_artifact_operation
            try:
                result = await run_artifact_operation(s, "act", data, runtime_ctx)
                yield ToolEndEvent(type="tool.end", payload=result)
            except Exception as e:
                from app.ai.tools.implementations._artifact_browser import artifact_operation_failure
                yield ToolEndEvent(type="tool.end", payload=await artifact_operation_failure(s, e, runtime_ctx))
            return

        page = s.page
        # A secret typed here is logged against the site it went to.
        secret_call = runtime_ctx.get("secret_call")
        if secret_call is not None and secret_call.used:
            from app.ai.secrets import CHANNEL_BROWSER, host_of
            secret_call.note((), CHANNEL_BROWSER, host_of(page.url))
        s.pending_downloads = []
        pages_before = list(s.context.pages) if s.context is not None else []
        fetches_before = mark_action(s)
        # Save files this action produces into the current turn.
        await session_manager.track_downloads(s, runtime_ctx)
        locator = page.locator(f"aria-ref={data.ref}")
        yield ToolProgressEvent(type="tool.progress", payload={"stage": action})

        try:
            if action == "click":
                await locator.click(timeout=ACTION_TIMEOUT_MS)
            elif action == "type":
                await locator.fill(data.text or "", timeout=ACTION_TIMEOUT_MS)
            elif action == "press":
                await locator.press(data.text or "Enter", timeout=ACTION_TIMEOUT_MS)
            elif action == "hover":
                await locator.hover(timeout=ACTION_TIMEOUT_MS)
            elif action == "select":
                await locator.select_option(data.text or "", timeout=ACTION_TIMEOUT_MS)
            elif action == "scroll":
                await locator.scroll_into_view_if_needed(timeout=ACTION_TIMEOUT_MS)
        except Exception as e:
            emsg = str(e)
            # A ref that no longer resolves is the dominant failure mode.
            if "aria-ref" in emsg or "resolve" in emsg.lower() or "not found" in emsg.lower() or "Timeout" in emsg:
                yield self._fail(
                    f"Ref '{data.ref}' did not resolve — the page changed. Re-run browser_snapshot and use a fresh ref.",
                    "stale_ref", session_id=s.session_id, url=page.url,
                )
                return
            yield self._fail(f"Action failed: {emsg}", "action_failed", session_id=s.session_id, url=page.url)
            return

        # Let the page settle after an interaction.
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=ACTION_TIMEOUT_MS)
        except Exception:
            pass
        # A click may hand back a file (download, or a PDF opened in a new
        # tab) or open a new page; collect the first, follow the second.
        await settle_downloads(s, wait_s=DOWNLOAD_SETTLE_S if action in ("click", "press") else 0,
                               before=fetches_before)
        new_tab = await follow_new_tab(s, pages_before)
        await collect_downloads(s, runtime_ctx)
        loading = None if s.pending_downloads else pending_file_request(s, fetches_before)
        page = s.page

        snap, truncated = await build_snapshot(page)
        blocked = await detect_block(page)
        cur_url = page.url
        title = await page.title()
        out = BrowserOutput(
            success=True, session_id=s.session_id, url=cur_url, title=title,
            snapshot=snap, truncated=truncated, blocked_reason=blocked,
            downloads=s.pending_downloads or None,
        )
        # A typed secret is blanked in every snapshot, so the field reads as
        # empty: say that it is filled, or the model tries again or gives up.
        secret_note = ""
        if secret_call is not None and secret_call.used and action == "type":
            names = ", ".join(sorted(secret_call.used))
            secret_note = (f" The secret {names} was typed into {data.ref}. The field shows as empty in "
                           "snapshots because secret values are hidden; it is filled. Continue (e.g. submit the form).")
        yield ToolEndEvent(type="tool.end", payload={
            "output": out.model_dump(),
            "observation": {
                "summary": f"{action} on {data.ref} → {cur_url}" + secret_note + (" (opened in a new tab)" if new_tab else "") + downloads_hint(s.pending_downloads)
                + (f" A request this action started ({loading[:120]}) is still loading; if it "
                   f"delivers a file, call browser_snapshot in a few seconds to collect it."
                   if loading else ""), "success": True,
                "url": cur_url, "title": title, "snapshot": snap, "blocked_reason": blocked,
                "downloads": s.pending_downloads or None,
            },
        })
