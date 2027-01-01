"""MCP Tool: get_context - Returns available schemas and metadata resources."""

import json
import logging
import re
from typing import Dict, Any, List, Tuple

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.tools.mcp.base import MCPTool
from app.ai.context.builders.schema_context_builder import SchemaContextBuilder
from app.ai.context.builders.resource_context_builder import ResourceContextBuilder
from app.models.user import User
from app.models.organization import Organization
from app.models.report import Report
from app.ai.tools.mcp.instruction_scope import instruction_builder
from app.ai.utils.token_counter import count_tokens
from app.schemas.mcp import (
    ContextInstructionInfo,
    GetContextInput,
    GetContextOutput,
    DataSourceInfo,
    EntityInfo,
    TableInfo,
    ResourceInfo,
)


logger = logging.getLogger(__name__)

# 'always' instructions come with their full text up to this many chars
# (JSON-encoded, as they travel); the rest are listed as required entries for
# read_instruction. Everything else in scope is listed without text, capped at
# INSTRUCTION_CATALOG_LIMIT entries (the response says when it is capped).
INLINE_INSTRUCTIONS_BUDGET = 100_000
INSTRUCTION_CATALOG_LIMIT = 100

INSTRUCTIONS_HINT = (
    "These are the organization's rules for this report. Entries with required: true apply "
    "to every request: follow the ones whose text is shown, and read the others with "
    "read_instruction before answering. For the rest, read the ones relevant to the request "
    "with read_instruction (instruction_ids reads several at once; pass report_id). Pass the "
    "ids you read as instruction_ids to create_data / inspect_data / create_artifact / "
    "edit_artifact so the code they write follows them too."
)


async def list_report_instructions(
    db, organization, user, report, data_sources,
) -> Tuple[List[ContextInstructionInfo], int, bool]:
    """Every instruction in the report's scope: (entries, total in scope, capped)."""
    builder = instruction_builder(db, organization, user, report, data_sources)
    # on_demand=True: smart instructions are listed, never inlined — the
    # client decides what applies. A high catalog limit so the total is real.
    section = await builder.build(query=None, on_demand=True, catalog_limit=10_000)

    always = sorted(section.items, key=lambda it: (-(it.usage_count or 0), (it.title or "").lower()))
    entries: List[ContextInstructionInfo] = []
    used = 0
    for it in always:
        cost = len(json.dumps(it.text or ""))
        if used + cost <= INLINE_INSTRUCTIONS_BUDGET:
            used += cost
            entries.append(ContextInstructionInfo(
                id=it.id, title=it.title, load_mode=it.load_mode or "always", required=True,
                text=it.text or "", tables=it.table_refs or [],
            ))
            continue
        ref = builder._catalog_entry(
            inst_id=it.id, title=it.title, description=None, structured_data=None,
            text=it.text or "", table_refs=it.table_refs or [], usage_count=it.usage_count,
        )
        entries.append(ContextInstructionInfo(
            id=it.id, title=ref.title, load_mode=it.load_mode or "always", required=True,
            description=ref.description, tables=it.table_refs or [], tokens=count_tokens(it.text or ""),
        ))

    optional = [
        ContextInstructionInfo(
            id=ref.id, title=ref.title, load_mode="intelligent", required=False,
            description=ref.description, tables=ref.table_refs or [], references=ref.other_refs or [],
            tokens=ref.tokens,
        )
        for ref in section.available_instructions
    ] + [
        ContextInstructionInfo(
            id=sk.id, title=sk.title, kind="skill", load_mode="intelligent", required=False,
            description=sk.description, tables=sk.table_refs or [], references=sk.other_refs or [],
            tokens=sk.tokens,
        )
        for sk in (section.skills or [])
    ]
    total = len(entries) + len(optional)
    capped = len(optional) > INSTRUCTION_CATALOG_LIMIT
    return entries + optional[:INSTRUCTION_CATALOG_LIMIT], total, capped


def _pattern_matches(pattern: str, text: str) -> bool:
    """Regex match, falling back to a literal substring for an invalid regex —
    the behavior the table/resource filters already have."""
    try:
        return bool(re.search(pattern, text, re.IGNORECASE))
    except re.error:
        return pattern.lower() in text.lower()


class GetContextTool(MCPTool):
    """Get available data sources, tables, and metadata resources.
    
    Use this tool to understand what data is available before running queries.
    Returns schemas ranked by usage and relevance.
    """
    
    name = "get_context"
    read_only_hint = True
    description = (
        "Get available data sources, tables, metadata resources, the organization's saved "
        "queries (agreed metric/model definitions) and the instructions that apply in this "
        "report ('always' rules with their text; the rest listed for read_instruction). "
        "Useful for searching or explaining metadata. "
        "Optionally filter by regex patterns. Authorized agent managers also see builtin:bow "
        "tables bow.runs, bow.tool_calls and bow.judge_checks for usage, historical prompts, and execution analysis "
        "through create_data, scoped to their management permissions; organization admins also see "
        "bow.artifacts (published dashboards, their sharing and views). "
        "Agents may also expose external tools (MCP servers / custom APIs), listed here by name only — "
        "call list_agent_tools to get their full input schemas before invoking them with execute_mcp."
    )
    
    @property
    def input_schema(self) -> Dict[str, Any]:
        return GetContextInput.model_json_schema()
    
    async def execute(
        self, 
        args: Dict[str, Any], 
        db: AsyncSession,
        user: User,
        organization: Organization,
    ) -> Dict[str, Any]:
        """Get context with schemas and resources."""
        
        input_data = GetContextInput(**args)
        
        # Get or create MCP platform first (for external_platform_id)
        platform = await self._get_or_create_mcp_platform(db, organization)

        # Load report as ORM model (preserves Connection.get_credentials())
        report = await self._load_report(db, input_data.report_id, user, organization)
        from app.services.data_source_service import DataSourceService
        ds_service = DataSourceService()
        # First, restrict to data sources THIS user is allowed to see — the
        # report's attachments are not re-checked elsewhere, so without this a
        # private source on a shared report would leak its schema to a non-member.
        visible = await ds_service.filter_user_visible_data_sources(
            db, report.data_sources, user, organization
        )
        # Then exclude user_required data sources this user can't query (no creds,
        # no system fallback) so the agent doesn't advertise sources that 403.
        data_sources, _skipped = await ds_service.filter_user_usable_data_sources(db, visible, user)
        # Report what was left out and why, so the client can tell the user to
        # sign in (or that a connection is down) instead of answering without it.
        from app.ai.tools.implementations.agent_focus_common import (
            agent_is_unreachable, agent_unreachable_since, format_since,
        )
        from app.schemas.mcp import UnavailableAgentInfo
        _usable_ids = {str(d.id) for d in data_sources}
        unavailable_agents = [
            UnavailableAgentInfo(
                id=str(d.id), name=d.name, reason="sign_in_required",
                action="The user must connect their own account to this agent in Bag of Words (agent selector, Connect), then retry.",
            )
            for d in visible if str(d.id) not in _usable_ids
        ] + [
            UnavailableAgentInfo(
                id=str(d.id), name=d.name, reason="unreachable",
                action="Its connection is unreachable right now; an admin needs to check it.",
                since=format_since(agent_unreachable_since(d)),
            )
            for d in data_sources if agent_is_unreachable(d)
        ]
        
        # Update report with external_platform_id if not set (direct DB update)
        if not report.external_platform:
            await db.execute(
                update(Report)
                .where(Report.id == str(report.id))
                .values(external_platform_id=str(platform.id))
            )
            await db.flush()
        
        # Create tracking context (ReportSchema has .id so this works)
        tracking = await self._create_tracking_context(
            db, user, organization, report, self.name, args
        )
        
        # Build schema context
        schema_builder = SchemaContextBuilder(db, data_sources, organization, report, user, include_bow_history=True)
        schemas = await schema_builder.build(
            with_stats=True,
            top_k=20,
            name_patterns=input_data.patterns,
        )
        
        # Build resource context
        resource_builder = ResourceContextBuilder(db, data_sources, organization, {})
        resources_section = await resource_builder.build()
        
        # Fetch each agent's MCP / custom-API tools (name + description only —
        # mirrors the internal <mcp_tools> block; full schemas come from
        # list_agent_tools) so external clients know what execute_mcp can run.
        from app.services.connection_tool_gateway import ConnectionToolGateway
        from app.schemas.mcp import ToolInfo
        tools_by_ds: Dict[str, List[ToolInfo]] = {}
        try:
            gateway_tools = await ConnectionToolGateway().list_tools(
                db, organization, data_source_ids=[str(d.id) for d in data_sources]
            )
            for gt in gateway_tools:
                if input_data.patterns:
                    searchable = f"{gt.name} {gt.description or ''}"
                    matched = False
                    for pattern in input_data.patterns:
                        try:
                            if re.search(pattern, searchable, re.IGNORECASE):
                                matched = True
                                break
                        except re.error:
                            if pattern.lower() in searchable.lower():
                                matched = True
                                break
                    if not matched:
                        continue
                tools_by_ds.setdefault(gt.data_source_id, []).append(
                    ToolInfo(
                        name=gt.name,
                        description=gt.description,
                        connection_name=gt.connection_name,
                        connection_type=gt.connection_type,
                        policy=gt.policy,
                    )
                )
        except Exception:
            tools_by_ds = {}

        # Convert schemas to output format
        from app.services.folder_service import visible_agent_paths
        paths = await visible_agent_paths(db, organization, user, data_sources)
        data_sources_output: List[DataSourceInfo] = []
        for ds in schemas.data_sources:
            tables: List[TableInfo] = []
            for table in ds.tables:
                columns = [col.name for col in (table.columns or [])]
                description = None
                if table.metadata_json:
                    description = table.metadata_json.get("description")
                tables.append(TableInfo(
                    name=table.name,
                    columns=columns,
                    description=description,
                    referenced_instructions_count=getattr(table, 'referenced_instructions_count', None),
                ))
            
            data_sources_output.append(DataSourceInfo(
                id=str(ds.info.id),
                name=ds.info.name,
                folder_path=paths.get(str(ds.info.id)),
                type=ds.info.type,
                tables=tables,
                tools=tools_by_ds.get(str(ds.info.id), []),
            ))
        
        # Convert resources to output format
        resources_output: List[ResourceInfo] = []
        if resources_section and resources_section.repositories:
            for repo in resources_section.repositories:
                for resource in (repo.resources or []):
                    # Filter by patterns if provided
                    if input_data.patterns:
                        match = False
                        searchable = f"{resource.get('name', '')} {resource.get('description', '')}"
                        for pattern in input_data.patterns:
                            try:
                                if re.search(pattern, searchable, re.IGNORECASE):
                                    match = True
                                    break
                            except re.error:
                                # Invalid regex, try literal match
                                if pattern.lower() in searchable.lower():
                                    match = True
                                    break
                        if not match:
                            continue
                    
                    resources_output.append(ResourceInfo(
                        name=resource.get("name", ""),
                        resource_type=resource.get("resource_type", ""),
                        description=resource.get("description"),
                    ))
        
        # Published saved queries on these agents, by name only: an external
        # client that is never shown them writes its own definition of a term
        # the org has already agreed on. Full code and rows come from
        # describe_entity.
        from app.ai.context.builders.entity_context_builder import EntityContextBuilder
        from app.ai.tools.mcp.entities import entity_agent_names
        entities_output: List[EntityInfo] = []
        try:
            ds_ids = [str(d.id) for d in data_sources]
            if ds_ids:
                ent_builder = EntityContextBuilder(db, organization, report=report, user=user)
                found = await ent_builder.load_entities(
                    keywords=[], top_k=20, require_source_assoc=True, data_source_ids=ds_ids,
                )
                for e in found:
                    if input_data.patterns:
                        searchable = f"{e.title} {e.description or ''}"
                        if not any(
                            _pattern_matches(pattern, searchable) for pattern in input_data.patterns
                        ):
                            continue
                    entities_output.append(EntityInfo(
                        id=str(e.id),
                        slug=getattr(e, "slug", None),
                        type=e.type,
                        title=e.title,
                        description=e.description or None,
                        agents=entity_agent_names(e),
                        parameters=[
                            str(p.get("name")) for p in (getattr(e, "parameters", None) or [])
                            if isinstance(p, dict) and p.get("name")
                        ],
                    ))
        except Exception:
            logger.exception("get_context: listing saved queries failed")
            entities_output = []

        entities_hint = (
            "Saved queries above are the organization's agreed definitions. Before writing a "
            "query for a business term one of them covers, call describe_entity for its code "
            "and reuse it instead of writing your own definition."
            if entities_output else None
        )

        # Tools are listed by name only here. Point the client at list_agent_tools
        # for their full input schemas before calling execute_mcp.
        has_tools = any(ds.tools for ds in data_sources_output)
        tools_hint = (
            "Some agents expose tools (listed by name above). Call list_agent_tools "
            "with the agent's data_source_id to get their full input schemas, then "
            "invoke them with execute_mcp."
            if has_tools else None
        )

        # Instructions in scope. Not narrowed by `patterns`: those filter
        # tables and resources, and a rule can apply without naming either.
        instructions_output: List[ContextInstructionInfo] = []
        instructions_total, instructions_truncated = 0, False
        try:
            instructions_output, instructions_total, instructions_truncated = await list_report_instructions(
                db, organization, user, report, data_sources,
            )
        except Exception:
            logger.exception("get_context: listing instructions failed")

        scope = None
        try:
            from app.ai.tools.mcp.create_report import report_scope
            scope = await report_scope(db, organization, user, report)
            scope["effective_agent_ids"] = [str(d.id) for d in data_sources]
            from app.ai.tools.mcp.create_report import missing_folder_rules, missing_folder_rules_hint
            missing = await missing_folder_rules(db, organization, user, report, data_sources)
            if missing:
                scope["missing_folder_rules"] = missing
                scope["missing_folder_rules_hint"] = missing_folder_rules_hint(missing)
        except Exception:
            logger.exception("get_context: describing the report scope failed")

        output = GetContextOutput(
            report_id=str(report.id),
            scope=scope,
            data_sources=data_sources_output,
            unavailable_agents=unavailable_agents,
            resources=resources_output,
            entities=entities_output,
            instructions=instructions_output,
            instructions_total=instructions_total,
            instructions_truncated=instructions_truncated,
            instructions_hint=INSTRUCTIONS_HINT if instructions_output else None,
            tools_hint=tools_hint,
            entities_hint=entities_hint,
        )
        
        # Finish tracking
        total_tables = sum(len(ds.tables) for ds in data_sources_output)
        await self._finish_tracking(
            db, tracking, success=True,
            summary=f"Retrieved context: {len(data_sources_output)} data sources, {total_tables} tables, {len(resources_output)} resources, {len(entities_output)} saved queries",
            result_json={
                "data_source_count": len(data_sources_output),
                "table_count": total_tables,
                "resource_count": len(resources_output),
                "entity_count": len(entities_output),
            },
        )
        
        return output.model_dump()
