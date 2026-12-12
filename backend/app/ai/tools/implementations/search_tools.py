"""``search_tools``: find tools that are not in the model's tool list.

Two kinds sit behind it, both reached with ``call_tool``:

- MCP / custom-API tools past ``tools_max``, already filtered by the run's
  agents and the user's policy (``mcp_tool_registry.build_mcp_tool_catalog``);
- deferred built-in tools, the rarely used ones the planner lists by name in
  ``<more_tools>`` (``app.ai.tools.deferred_tools``).

Offered only when such tools exist.
"""
from typing import Any, AsyncIterator, Dict, List, Type

from pydantic import BaseModel

from app.ai.tools.base import Tool
from app.ai.tools.implementations._search_mcps_query import filter_tools_by_query
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas import ToolEndEvent, ToolEvent, ToolStartEvent
from app.ai.tools.schemas.search_tools import SearchToolsInput, SearchToolsOutput


class _Entry:
    __slots__ = ("name", "description", "raw")

    def __init__(self, raw: Dict[str, Any]):
        self.raw = raw
        # Joined without empty parts: a built-in has no tool_name, and a
        # leading space would defeat anchored globs and regexes ('edit_*').
        self.name = " ".join(p for p in (raw.get("tool_name"), raw.get("name")) if p)
        self.description = " ".join(p for p in (raw.get("description"), raw.get("connection_name")) if p)


def _exact_first(matched: List[_Entry], query) -> List[_Entry]:
    """A query naming a tool exactly ('send_email') puts that tool first,
    whatever the ranking did with the description words."""
    q = (query or "").strip().lower()
    if not q:
        return matched
    exact = [e for e in matched if (e.raw.get("name") or "").lower() == q
             or (e.raw.get("tool_name") or "").lower() == q]
    return exact + [e for e in matched if e not in exact]


class SearchToolsTool(Tool):
    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="search_tools",
            description=(
                "Find tools that are not in your tool list: the built-in tools named in "
                "<more_tools> and MCP / API tools that did not fit. Search by name or description "
                "(words, a glob like 'edit_*', or a regex) and get each match's exact name and "
                "full input schema. Then call one with call_tool(name=..., arguments=...). Tools "
                "already in your tool list need no search: call those directly."
            ),
            category="research",
            version="1.0.0",
            input_schema=SearchToolsInput.model_json_schema(),
            output_schema=SearchToolsOutput.model_json_schema(),
            tags=["mcp", "tools", "discovery"],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return SearchToolsInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return SearchToolsOutput

    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        data = SearchToolsInput(**tool_input)
        yield ToolStartEvent(type="tool.start", payload={"title": data.title or "Searching tools"})

        # MCP / API tools first: the deferred built-ins are already named in
        # the prompt's <more_tools>, so they are usually searched by exact name
        # (which _exact_first puts on top); a broad query must not push the
        # user's own tools past the limit with built-ins.
        deferred = list(runtime_ctx.get("deferred_mcp_tools") or []) + list(
            runtime_ctx.get("deferred_builtin_tools") or []
        )
        entries = [_Entry(d) for d in deferred]
        matched = _exact_first(filter_tools_by_query(entries, data.query), data.query)
        shown = matched[: data.limit]
        tools = [{
            "name": e.raw["name"],
            "description": e.raw.get("description") or "",
            "connection_name": e.raw.get("connection_name") or "",
            "input_schema": e.raw.get("input_schema") or {"type": "object", "properties": {}},
            "policy": e.raw.get("policy") or "allow",
        } for e in shown]

        if not deferred:
            summary = "No tools beyond your tool list. Call the tools you have directly."
        elif len(matched) > len(shown):
            summary = (f"{len(matched)} tool(s) match; showing {len(shown)}. Narrow the query to see others. "
                       "Call one with call_tool(name=..., arguments=...).")
        else:
            summary = f"Found {len(shown)} tool(s). Call one with call_tool(name=..., arguments=...)."

        yield ToolEndEvent(
            type="tool.end",
            payload={
                "output": {"tools": tools, "total_count": len(matched)},
                "observation": {"summary": summary, "tools": tools, "success": bool(deferred)},
            },
        )
