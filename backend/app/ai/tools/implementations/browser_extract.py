"""browser_extract — return the readable text of the current page.

A page longer than ``max_chars`` is saved in full as a report file (the same
path execute_mcp results take) and the agent gets a preview plus the file id,
so nothing past the inline limit is lost: read_file can page through it in this
turn or a later one.
"""
import hashlib
import logging
import re
from typing import Any, AsyncIterator, Dict, List, Optional, Type

from pydantic import BaseModel

from app.ai.tools.implementations._browser_policy import guard_browser_tool
from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas import ToolEvent, ToolStartEvent, ToolEndEvent
from app.ai.tools.schemas.browser import BrowserExtractInput, BrowserOutput
from app.ai.tools.implementations._browser_common import session_manager

logger = logging.getLogger(__name__)


async def _save_full_text(text: str, url: str, title: str, runtime_ctx: Dict[str, Any]) -> Optional[Any]:
    """Save the page's full text as a report file, reusing an identical earlier save.

    Keyed on URL + content, so re-extracting an unchanged page does not write a
    second file. Returns None when saving fails: the inline preview still goes
    out, the agent just loses the overflow (the old behavior).
    """
    from app.ai.tools.implementations.execute_mcp import save_text_artifact

    # Save against the agent's own report object (same id as the verified one)
    # so read_file sees the file in this turn: the guard's report stub has no
    # files collection to register it in.
    report = runtime_ctx.get("report")
    agent_report = runtime_ctx.get("agent_report")
    if agent_report is not None and str(getattr(agent_report, "id", "")) == str(getattr(report, "id", "")):
        runtime_ctx = {**runtime_ctx, "report": agent_report}
        report = agent_report

    tag = "browser_extract:" + hashlib.sha1(f"{url}\n{text}".encode("utf-8")).hexdigest()
    user = runtime_ctx.get("user") or runtime_ctx.get("current_user")
    # Only already-loaded files: touching an unloaded report.files would lazy-load
    # outside the async greenlet.
    loaded = (getattr(report, "__dict__", {}) or {}).get("files") or []
    for f in list(runtime_ctx.get("excel_files") or []) + list(loaded):
        if getattr(f, "source_ref", None) == tag and str(getattr(f, "user_id", "")) == str(getattr(user, "id", "")):
            return f
    stem = re.sub(r"[^\w.-]+", "_", title or "page").strip("_")[:80] or "page"
    try:
        return await save_text_artifact(runtime_ctx, f"{stem}.txt", text, source_ref=tag)
    except Exception:
        logger.warning("browser_extract: could not save the full page text", exc_info=True)
        return None


def focus_on_query(text: str, query: Optional[str], max_chars: int) -> Optional[str]:
    """The passages of `text` that mention the query's words, in page order,
    within `max_chars`; None when the query names nothing on the page.

    A long page's first `max_chars` are usually navigation and boilerplate;
    when the caller says what it is looking for, the inline text is spent on
    the lines that mention it (best matches first, each with its neighbours
    for context) instead of on the top of the page."""
    terms = list(dict.fromkeys(t for t in re.findall(r"\w+", (query or "").lower()) if len(t) > 1))
    if not terms:
        return None
    # Whole words on non-empty lines: "90" must not match "190", and a blank
    # line is not context.
    lines = [line for line in text.splitlines() if line.strip()]
    words = [set(re.findall(r"\w+", line.lower())) for line in lines]
    score = {i: sum(t in words[i] for t in terms) for i in range(len(lines))}
    hits = sorted((i for i, n in score.items() if n), key=lambda i: (-score[i], i))
    if not hits:
        return None
    kept: Dict[int, str] = {}
    budget = max_chars
    for i in hits:
        for j in (i, i - 1, i + 1):
            if j in kept or not 0 <= j < len(lines) or budget <= 0:
                continue
            piece = lines[j]
            if len(piece) + 1 > budget:
                if j != i:
                    continue
                # One very long line (a page without line breaks): keep a
                # window around the first matching word.
                at = min((piece.lower().find(t) for t in terms if t in words[j]), default=0)
                start = max(0, at - budget // 4)
                piece = ("… " if start else "") + piece[start:start + max(1, budget - 4)] + " …"
            kept[j] = piece
            budget -= len(piece) + 1
    out: List[str] = []
    prev = None
    for j in sorted(kept):
        if prev is not None and j != prev + 1:
            out.append("…")
        out.append(kept[j])
        prev = j
    return "\n".join(out)


class BrowserExtractTool(Tool):
    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="browser_extract",
            description=(
                "Return the readable text content of the current browser page — use "
                "this to actually read an article/table/report after navigating, "
                "when you want the content rather than the interactive structure "
                "that browser_snapshot gives. A page longer than max_chars is "
                "saved in full to a file (text_file_id) you read with read_file; "
                "pass query to get the passages about a topic inline instead of "
                "the top of such a page."
            ),
            category="both",
            version="1.0.0",
            input_schema=BrowserExtractInput.model_json_schema(),
            output_schema=BrowserOutput.model_json_schema(),
            requires_capability="browser",
            timeout_seconds=30,
            idempotent=True,
            tags=["browser", "web", "extract", "read"],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return BrowserExtractInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return BrowserOutput

    @guard_browser_tool
    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        data = BrowserExtractInput(**tool_input)
        yield ToolStartEvent(type="tool.start", payload={"title": data.title or "Reading page text"})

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
                result = await run_artifact_operation(s, "extract", data, runtime_ctx)
                yield ToolEndEvent(type="tool.end", payload=result)
            except Exception as e:
                from app.ai.tools.implementations._artifact_browser import artifact_operation_failure
                yield ToolEndEvent(type="tool.end", payload=await artifact_operation_failure(s, e, runtime_ctx))
            return

        try:
            text = await s.page.locator("body").inner_text(timeout=5000)
        except Exception:
            text = ""
        cur_url = s.page.url
        title = await s.page.title()
        total_chars = len(text)
        truncated = total_chars > data.max_chars
        saved = await _save_full_text(text, cur_url, title, runtime_ctx) if truncated else None
        file_id = str(saved.id) if saved is not None else None
        file_name = getattr(saved, "filename", None)
        focused = focus_on_query(text, data.query, data.max_chars) if truncated else None
        if focused is not None:
            text = focused + "\n… (only the passages matching the query)"
        elif truncated:
            text = text[:data.max_chars] + "\n… (truncated)"

        summary = f"Extracted {total_chars} chars from {cur_url}"
        if focused is not None:
            summary += f"; the passages mentioning {data.query!r} are inline, not the whole page."
            if file_id:
                summary += (
                    f" The FULL text is saved as {file_name}, file_id={file_id}: read it with"
                    f" read_file(file_id='{file_id}') when the passages are not enough."
                )
        elif file_id:
            if data.query:
                summary += f"; nothing on the page mentions {data.query!r}"
            summary += (
                f"; the first {data.max_chars} are inline and the FULL text is saved as {file_name},"
                f" file_id={file_id}. Read the rest with read_file(file_id='{file_id}', offset={data.max_chars})"
                " and page with next_cursor — do not re-extract or answer from the preview alone."
            )
        elif truncated:
            summary += f"; only the first {data.max_chars} are shown (the full text could not be saved)."

        out = BrowserOutput(success=True, session_id=s.session_id, url=cur_url, title=title,
                            text=text, truncated=truncated, total_chars=total_chars,
                            text_file_id=file_id, text_file_name=file_name)
        observation = {"summary": summary, "success": True,
                       "url": cur_url, "title": title, "text": text, "truncated": truncated,
                       "total_chars": total_chars}
        if file_id:
            observation.update(text_file_id=file_id, text_file_name=file_name)
        yield ToolEndEvent(type="tool.end", payload={"output": out.model_dump(), "observation": observation})
