"""BOW help — search and read BOW's own documentation.

Read-only, in memory, over the docs shipped with this release (app.ai.bow_docs).
Where it is offered is decided in app.ai.bow_help.
"""
import asyncio
import logging
from typing import Any, AsyncIterator, Dict, List, Type

from pydantic import BaseModel, ValidationError

from app.ai.bow_docs import DocsIndex, Page, Section, load_index, snippet
from app.ai.bow_help import MODES, TOOL_NAME, describe_access
from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.bow_help import BowHelpInput, BowHelpItem, BowHelpOutput
from app.ai.tools.schemas.events import ToolEndEvent, ToolErrorEvent, ToolEvent, ToolStartEvent

logger = logging.getLogger(__name__)

MAX_RESULTS = 5
# The best results come with their text, which answers most questions in one
# call; the rest are there to be read by id.
RESULTS_WITH_TEXT = 3
MAX_RESULT_CHARS = 2_500
MAX_READ_CHARS = 9_000


def _clip(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    cut = text[:limit]
    # End on a whole line, unless that would lose most of the text.
    line = cut.rfind("\n")
    return (cut[:line] if line > limit // 2 else cut).rstrip(), True


def _section_item(section: Section, limit: int, query: str = "") -> BowHelpItem:
    text, truncated = _clip(section.text, limit)
    return BowHelpItem(
        id=section.id, title=section.title, heading=section.heading, url=section.url,
        text=text, snippet=snippet(section.text, query), truncated=truncated,
    )


def _page_item(page: Page) -> BowHelpItem:
    body = "\n\n".join(
        (f"{'###' if s.trail else '##'} {s.heading}\n\n" if s.heading else "") + s.text for s in page.sections)
    text, truncated = _clip(body, MAX_READ_CHARS)
    return BowHelpItem(
        id=page.path, title=page.title, url=page.url, text=text,
        snippet=page.description or snippet(body, ""), truncated=truncated,
    )


def look_up(index: DocsIndex, data: BowHelpInput) -> BowHelpOutput:
    items: List[BowHelpItem] = []
    not_found: List[str] = []
    for ref in data.read or []:
        page, section = index.find(ref)
        if section:
            items.append(_section_item(section, MAX_READ_CHARS))
        elif page:
            items.append(_page_item(page))
        else:
            not_found.append(ref)
    if data.query:
        seen = {i.id for i in items}
        for rank, section in enumerate(index.search(data.query, MAX_RESULTS)):
            if section.id in seen:
                continue
            item = _section_item(section, MAX_RESULT_CHARS, data.query)
            if rank >= RESULTS_WITH_TEXT:
                item.text, item.truncated = "", False
            items.append(item)
    if items:
        message = f"Found {len(items)} section{'s' if len(items) != 1 else ''} in BOW's docs"
    else:
        message = "BOW's docs have nothing on this"
    return BowHelpOutput(
        success=True, query=data.query, read=bool(data.read), items=items, not_found=not_found, message=message)


def _observation(output: BowHelpOutput, index: DocsIndex, access: Dict[str, str]) -> Dict[str, Any]:
    results = []
    for item in output.items:
        entry: Dict[str, Any] = {
            "id": item.id, "page": item.title, "url": item.url,
            **({"section": item.heading} if item.heading else {}),
        }
        if item.text:
            entry["text"] = item.text
            if item.truncated:
                entry["truncated"] = "read this id for the rest" if len(item.text) <= MAX_RESULT_CHARS else (
                    "too long to show whole: read one of its sections by id")
        else:
            entry["snippet"] = item.snippet
        results.append(entry)
    observation: Dict[str, Any] = {
        "summary": " ".join(filter(None, [f"{output.message}.", access.get("verdict")])),
        "sources": [i.id for i in output.items],
        "results": results,
    }
    long_pages = [i.id for i in output.items if i.truncated and "#" not in i.id]
    if long_pages:
        observation["sections"] = {
            path: [s.id for s in index.pages[path].sections if s.anchor] for path in long_pages}
    if output.not_found:
        observation["not_found"] = output.not_found
    if not output.items or output.not_found:
        observation["hint"] = (
            "Search again with other words, or read a page from `pages`. If none fits, tell the user the docs "
            "don't cover it; do not guess.")
        observation["pages"] = [f"{p.path}: {p.title}" for p in index.pages.values()]
    # Last, so it is what the model reads right before it answers.
    observation.update({f"user_{key}": access[key] for key in ("access", "verdict") if key in access})
    return observation


class BowHelpTool(Tool):
    """Search and read BOW's documentation."""

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name=TOOL_NAME,
            description=(
                "RESEARCH: Look up BOW's own documentation — BOW is the product this conversation runs in. Use it "
                "before answering any question about BOW itself: how to do something in it, what a feature, "
                "setting, role, connector or limit is, whether it can do something. Search with `query`; the best "
                "matches come with their text, usually enough to answer. Use `read` for a result that was cut "
                "short or came as a snippet. Link the `url` of what you used. NOT for questions about the "
                "organization's data, its business terms or its agents' instructions."
            ),
            summary="Search BOW's own documentation: how to do things in BOW, its features, settings and permissions.",
            category="research",
            version="1.0.0",
            input_schema=BowHelpInput.model_json_schema(),
            output_schema=BowHelpOutput.model_json_schema(),
            max_retries=1,
            timeout_seconds=20,
            idempotent=True,
            required_permissions=[],
            tags=["help", "docs", "search", "bow"],
            allowed_modes=list(MODES),
            digest_keys=["summary", "sources"],
            examples=[
                {"input": {"query": "connect snowflake", "wants_to": "add_connections"},
                 "description": "The user asks how to connect Snowflake"},
                {"input": {"read": ["users/roles-and-permissions"]}, "description": "Read a whole page"},
            ],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return BowHelpInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return BowHelpOutput

    async def run_stream(
        self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]
    ) -> AsyncIterator[ToolEvent]:
        try:
            data = BowHelpInput(**tool_input)
        except ValidationError as e:
            yield ToolErrorEvent(type="tool.error", payload={"error": f"Invalid input: {e}", "code": "INVALID_INPUT"})
            return
        data.query = (data.query or "").strip() or None
        data.read = [r for r in (data.read or []) if r and r.strip()] or None
        if not data.query and not data.read:
            yield ToolErrorEvent(
                type="tool.error", payload={"error": "Give `query` or `read`.", "code": "INVALID_INPUT"})
            return

        yield ToolStartEvent(type="tool.start", payload={"query": data.query, "read": data.read})
        try:
            index = await asyncio.to_thread(load_index)
            output = look_up(index, data)
            access = await describe_access(
                runtime_ctx.get("db"), runtime_ctx.get("user"), runtime_ctx.get("organization"),
                action=data.wants_to)
        except Exception:
            logger.exception("bow_help failed")
            yield ToolErrorEvent(
                type="tool.error", payload={"error": "BOW's docs could not be read.", "code": "DOCS_UNAVAILABLE"})
            return
        yield ToolEndEvent(
            type="tool.end",
            payload={"output": output.model_dump(), "observation": _observation(output, index, access)},
        )
