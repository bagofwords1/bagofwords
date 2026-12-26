"""Search Saved Queries Tool — find saved queries (catalog entities).

The prompt shows the saved queries that share a word with the ask and an index
of the others by title. This is how the agent looks further: by description,
with a pattern, or past the end of the index. It names saved queries only;
code and rows come from describe_entity.

Scope and access are those of the index (EntityContextBuilder.catalog_rows):
the agents in play, and nothing describe_entity would refuse.
"""

import logging
import re
from typing import Any, AsyncIterator, Dict, List, Type

from pydantic import BaseModel

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.events import (
    ToolEndEvent,
    ToolErrorEvent,
    ToolEvent,
    ToolStartEvent,
)
from app.ai.tools.schemas.search_saved_queries import (
    SavedQueryAgent,
    SavedQueryParameter,
    SearchSavedQueriesInput,
    SearchSavedQueriesItem,
    SearchSavedQueriesOutput,
)

logger = logging.getLogger(__name__)

# "*", "**", ".*", "%": everything.
_MATCH_ALL = re.compile(r"[*%]+|\^?\.[*+]\$?")
_DESCRIPTION_CHARS = 300
_LISTING_DESCRIPTION_CHARS = 120
_OPTIONS_SHOWN = 20


def _parameters(specs) -> List[SavedQueryParameter]:
    out: List[SavedQueryParameter] = []
    for spec in specs or []:
        if not isinstance(spec, dict) or not spec.get("name"):
            continue
        options = spec.get("options")
        out.append(SavedQueryParameter(
            name=str(spec["name"]),
            type=str(spec["type"]) if spec.get("type") else None,
            required=bool(spec.get("required")),
            options=[str(o.get("value") if isinstance(o, dict) else o) for o in options[:_OPTIONS_SHOWN]]
            if isinstance(options, list) else [],
        ))
    return out


def _clip(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def render_line(item: SearchSavedQueriesItem, *, listing: bool) -> str:
    """One saved query as the model reads it."""
    line = f"- {_clip(item.title, 160) or '(untitled)'} (id={item.id}"
    if item.agents:
        line += f"; agent: {', '.join(a.name for a in item.agents)}"
    line += ")"
    if item.description:
        line += f" — {_clip(item.description, _LISTING_DESCRIPTION_CHARS if listing else _DESCRIPTION_CHARS)}"
    if item.parameters:
        params = []
        for p in item.parameters:
            notes = [] if listing else [n for n in (
                p.type, "required" if p.required else None,
                f"one of: {', '.join(p.options)}" if p.options else None) if n]
            params.append(p.name + (f" ({'; '.join(notes)})" if notes else ""))
        line += f"\n    params: {', '.join(params)}"
    return line


class SearchSavedQueriesTool(Tool):
    """Search or list the saved queries of the agents in play."""

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="search_saved_queries",
            description=(
                "RESEARCH: Search or list saved queries (catalog entities): the reviewed definitions "
                "the organization keeps on this conversation's agents. Use it when none of the saved "
                "queries in <entities> clearly answers the ask but one may exist under other words or "
                "in a description, when <saved_query_index> shows fewer than its total, or when the "
                "user asks what saved queries there are (query [\"*\"] lists them all, in pages). "
                "Returns title, id, description, parameters and agents, no code or rows: load the one "
                "that fits with describe_entity."
            ),
            category="research",
            version="1.0.0",
            input_schema=SearchSavedQueriesInput.model_json_schema(),
            output_schema=SearchSavedQueriesOutput.model_json_schema(),
            max_retries=1,
            timeout_seconds=20,
            idempotent=True,
            is_active=True,
            required_permissions=[],
            tags=["entity", "catalog", "search", "reuse"],
            observation_policy="on_trigger",
            examples=[
                {"input": {"query": ["churn", "attrition", "customer.*(lost|left)"]},
                 "description": "Find a saved definition of churn, whatever it is called."},
                {"input": {"query": ["*"]}, "description": "List every saved query."},
            ],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return SearchSavedQueriesInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return SearchSavedQueriesOutput

    async def run_stream(
        self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]
    ) -> AsyncIterator[ToolEvent]:
        try:
            data = SearchSavedQueriesInput(**(tool_input or {}))
        except Exception as e:
            yield ToolErrorEvent(type="tool.error", payload={"error": f"Invalid input: {e}", "code": "INVALID_INPUT"})
            return

        yield ToolStartEvent(type="tool.start", payload={
            "query": data.query, "data_source_ids": data.data_source_ids,
            "limit": data.limit, "offset": data.offset,
        })

        hub = runtime_ctx.get("context_hub")
        db = hub.db if hub else runtime_ctx.get("db")
        organization = hub.organization if hub else runtime_ctx.get("organization")
        user = hub.user if hub else runtime_ctx.get("user")
        report = runtime_ctx.get("report") or getattr(hub, "report", None)
        if not all([db, organization, user]):
            yield ToolErrorEvent(type="tool.error", payload={
                "error": "Missing required runtime context (db, organization, user)", "code": "MISSING_CONTEXT"})
            return

        try:
            output, listing = await self._search(data, db, organization, user, report, hub)
        except Exception as e:
            logger.exception("search_saved_queries failed")
            yield ToolErrorEvent(type="tool.error", payload={"error": f"Search failed: {e}", "code": "SEARCH_FAILED"})
            return

        summary = "\n".join([output.message or "", *(render_line(i, listing=listing) for i in output.saved_queries)])
        end = output.offset + len(output.saved_queries)
        if output.saved_queries and end < output.total:
            summary += f"\n{output.total - end} more: pass offset={end} for the next page."
        yield ToolEndEvent(type="tool.end", payload={
            "output": output.model_dump(),
            "observation": {
                "summary": summary,
                "artifacts": [{
                    "type": "saved_query_search_result",
                    "count": len(output.saved_queries),
                    "total": output.total,
                }],
            },
        })

    @staticmethod
    async def _search(data, db, organization, user, report, hub) -> tuple[SearchSavedQueriesOutput, bool]:
        """``(output, listing)``; listing: everything was asked for."""
        from app.ai.context.builders.entity_context_builder import EntityContextBuilder
        from app.ai.tools.implementations.search_agents import compile_query_patterns

        scope = list((hub._run_agent_ids() if hub else None)
                     or [str(ds.id) for ds in (getattr(report, "data_sources", None) or [])])
        if data.data_source_ids:
            wanted = [i for i in scope if i in set(data.data_source_ids)]
            if not wanted:
                return SearchSavedQueriesOutput(
                    success=False,
                    message="None of those data_source_ids is an agent of this conversation. "
                            "Omit them to search every agent in it.",
                ), False
            scope = wanted

        rows = await EntityContextBuilder(db, organization, report=None, user=user).catalog_rows(
            data_source_ids=scope) if scope else []

        queries = data.query or []
        listing = not queries or any(_MATCH_ALL.fullmatch(q) for q in queries)
        if listing:
            found = sorted(rows, key=lambda r: (r.title.casefold(), r.id))
        else:
            # One pattern list per term, so its plural and regex variants
            # count once. Every pattern runs in bounded time.
            terms = [p for p in (compile_query_patterns([q]) for q in queries) if p]
            scored = []
            for r in rows:
                rest = "\n".join([r.description, r.slug, *r.former_names])
                score = sum(
                    3 if any(p.search(r.title) for p in term)
                    else 1 if any(p.search(rest) for p in term) else 0
                    for term in terms
                )
                if score:
                    scored.append((score, r))
            found = [r for _, r in sorted(scored, key=lambda s: -s[0])]

        page = found[data.offset: data.offset + data.limit]
        specs = {r.id: r.parameter_specs for r in page}
        if any(specs.values()):
            from app.services.viewer_data_policy import org_has_company_policy
            if await org_has_company_policy(db, organization.id):
                from app.services.protected_entity_read import public_parameter_specs
                specs = {i: public_parameter_specs(s) for i, s in specs.items()}

        if not rows:
            message = "The agents in this conversation have no saved queries."
        elif not found:
            message = (f"None of the {len(rows)} saved queries matches {queries}. Try other words, "
                       "or query [\"*\"] to list them.")
        elif not page:
            message = f"Offset {data.offset} is past the last of {len(found)} saved queries."
        else:
            first = data.offset + 1
            shown = f"{first}-{data.offset + len(page)} of {len(found)}"
            message = (f"Saved queries {shown}:" if listing
                       else f"Saved queries matching {queries}, best first, {shown} (searched {len(rows)}):")
        return SearchSavedQueriesOutput(
            success=True,
            saved_queries=[
                SearchSavedQueriesItem(
                    id=r.id, title=r.title, type=r.type or None, description=r.description or None,
                    parameters=_parameters(specs[r.id]),
                    agents=[SavedQueryAgent(id=i, name=n) for i, n in r.agents.items()],
                )
                for r in page
            ],
            total=len(found), offset=data.offset, catalog_total=len(rows), message=message,
        ), listing
