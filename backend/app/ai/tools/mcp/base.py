"""Base class for MCP tools."""

import datetime
import logging
from abc import ABC, abstractmethod
from contextvars import ContextVar
from typing import Awaitable, Callable, Dict, Any, List, Optional, TypedDict, Union

from sqlalchemy import select, and_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from fastapi import HTTPException

from app.models.user import User
from app.models.organization import Organization
from app.models.report import Report
from app.models.data_source import DataSource
from app.models.completion import Completion
from app.models.agent_execution import AgentExecution
from app.models.external_platform import ExternalPlatform
from app.models.external_user_mapping import ExternalUserMapping
from app.models.completion_block import CompletionBlock

logger = logging.getLogger(__name__)

# The JSON-RPC id of the /api/mcp request being handled. Set by the route
# (bind_jsonrpc_id) for each request, read when a tool records its turn, so a
# stored turn and its log lines name the request that made it. A ContextVar
# rather than an execute() argument: every tool's signature stays as it is,
# and work started in a fresh context (the queued-prompt drain) sees None.
_jsonrpc_id: ContextVar[Optional[Union[str, int]]] = ContextVar("bow_mcp_jsonrpc_id", default=None)

JSONRPC_ID_MAX_CHARS = 64

# Where a running tool reports progress. The route binds a sink for each
# tools/call that streams (SSE) and carries a progressToken; the sink turns
# report_progress() calls into notifications/progress. Unbound (plain JSON
# calls, tasks, tests) report_progress is a no-op.
ProgressSink = Callable[[str, Optional[float], Optional[float]], Awaitable[None]]
_progress_sink: ContextVar[Optional[ProgressSink]] = ContextVar("bow_mcp_progress_sink", default=None)


def bind_progress_sink(sink: Optional[ProgressSink]):
    """Bind (or clear) the progress sink for this request; returns the reset token."""
    return _progress_sink.set(sink)


async def report_progress(message: str, progress: Optional[float] = None, total: Optional[float] = None) -> None:
    """Tell the MCP client what the tool is doing now. Never raises."""
    sink = _progress_sink.get()
    if sink is None or not message:
        return
    try:
        await sink(message, progress, total)
    except Exception:  # a dropped client must not fail the tool
        logger.debug("MCP progress sink failed", exc_info=True)


def bind_jsonrpc_id(request_id: Any) -> Optional[Union[str, int]]:
    """Bind this request's JSON-RPC id and return the form that may be stored
    and logged. The client chooses the id and config_json is not encrypted,
    so only a str (its first 64 characters) or an int (64-bit) is kept;
    anything else is None. A str must also encode as UTF-8 and be printable:
    a lone surrogate (valid JSON) would break rendering the stored turn, and
    control characters would reach the logs raw."""
    value: Optional[Union[str, int]] = None
    if isinstance(request_id, str):
        capped = request_id[:JSONRPC_ID_MAX_CHARS]
        try:
            capped.encode("utf-8")
        except UnicodeEncodeError:
            capped = None
        if capped is not None and capped.isprintable():
            value = capped
    elif isinstance(request_id, int) and not isinstance(request_id, bool) \
            and -(2 ** 63) <= request_id < 2 ** 63:
        value = request_id
    _jsonrpc_id.set(value)
    return value


class TrackingContext(TypedDict):
    """Context returned by _create_tracking_context for tracking MCP tool execution."""
    platform: ExternalPlatform
    head_completion: Completion
    system_completion: Completion
    agent_execution: AgentExecution


class MCPTool(ABC):
    """Base class for MCP tools.
    
    MCP tools are exposed via the /mcp API to external LLMs like Claude and Cursor.
    They receive authenticated user/organization context and can call internal services.
    """
    
    name: str
    description: str

    @property
    def required_ds_permission(self) -> Optional[str]:
        """DS-level permission required to call this tool.

        If set, the tool is hidden from ``tools/list`` for users who don't
        hold this permission on at least one data source. Override in subclasses
        that should be restricted to org managers / DS managers.
        """
        return None

    # MCP tool annotation hints (spec: annotations.readOnlyHint /
    # destructiveHint). Clients — including BOW itself connecting to another
    # BOW — use them to decide which tools need approval. None = not declared.
    # Every tool declares read_only_hint, and one that writes also declares
    # destructive_hint: clients decide from them what to ask the user about.
    read_only_hint: Optional[bool] = None
    destructive_hint: Optional[bool] = None

    # A call runs BOW's own agent/LLM on the caller's behalf (a prompt by
    # another name), so it counts toward the per-user prompt rate limit
    # (AI settings → prompt_rate_limit_per_*). Enforced in routes/mcp.py.
    counts_as_prompt: bool = False

    # MCP tasks (2025-11-25): "optional" lets a client run the call as a
    # task (tools/call with params.task); the tool then implements
    # start_task(). None (the default) = "forbidden", not advertised.
    task_support: Optional[str] = None

    async def start_task(self, args: Dict[str, Any], db: AsyncSession, user: User,
                         organization: Organization) -> Dict[str, Any]:
        """Start the call as an MCP task and return its Task object."""
        raise NotImplementedError

    def result_is_error(self, result: Any) -> bool:
        """Whether a result the tool returned (not raised) is a failure: the
        route sets isError from it. Default False, as before."""
        return False

    @property
    def meta(self) -> Optional[Dict[str, Any]]:
        """Optional _meta field for the tool schema (e.g. UI resource hints).

        Override in subclasses to attach metadata like MCP Apps resourceUri.
        """
        return None

    @property
    def visibility(self) -> List[str]:
        """Tool visibility scopes. Default is visible to both model and app.

        Override with ["app"] for app-only tools hidden from the LLM.
        """
        return ["model", "app"]

    @property
    def is_available(self) -> bool:
        """Whether this tool is usable in the current deployment.

        Tools whose backing capability isn't configured (e.g. send_email when
        SMTP is absent) override this to False so they're excluded from
        ``tools/list`` rather than advertised and always failing.
        """
        return True

    @property
    @abstractmethod
    def input_schema(self) -> Dict[str, Any]:
        """JSON Schema for tool input arguments."""
        pass
    
    @abstractmethod
    async def execute(
        self, 
        args: Dict[str, Any], 
        db: AsyncSession,
        user: User,
        organization: Organization,
    ) -> Dict[str, Any]:
        """Execute the tool with authenticated context.
        
        Args:
            args: Tool arguments from the MCP client
            db: Database session
            user: Authenticated user (from API key)
            organization: User's organization (from API key)
            
        Returns:
            Tool result as a dictionary
        """
        pass
    
    def to_schema(self) -> Dict[str, Any]:
        """Convert tool to MCP schema format.

        Merges ``visibility`` into ``_meta.ui`` so MCP Apps hosts (Claude Desktop,
        Cursor, etc.) know which tools are callable by the app iframe.
        Per the ext-apps spec, ``_meta.ui.visibility`` controls this:
        - ``["model", "app"]`` — default, callable by both LLM and app
        - ``["app"]`` — app-only, hidden from the LLM
        """
        schema: Dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
        }
        if self.required_ds_permission:
            schema["required_ds_permission"] = self.required_ds_permission
        # Build _meta: start from subclass meta, then ensure ui.visibility is set
        meta = dict(self.meta) if self.meta else {}
        ui = dict(meta.get("ui", {})) if meta.get("ui") else {}
        ui["visibility"] = self.visibility
        meta["ui"] = ui
        # Add legacy flat key for backward compatibility with older hosts
        # (Claude Desktop, etc.) — mirrors registerAppTool from ext-apps SDK.
        if ui.get("resourceUri"):
            meta["ui/resourceUri"] = ui["resourceUri"]
        schema["_meta"] = meta
        annotations = {}
        if self.read_only_hint is not None:
            annotations["readOnlyHint"] = self.read_only_hint
        if self.destructive_hint is not None:
            annotations["destructiveHint"] = self.destructive_hint
        if annotations:
            schema["annotations"] = annotations
        if self.task_support:
            schema["execution"] = {"taskSupport": self.task_support}
        return schema
    
    # ==================== Report Loading ====================

    async def _load_report(
        self,
        db: AsyncSession,
        report_id: str,
        user: User,
        organization: Organization,
    ) -> Report:
        """Load a report the caller owns, with data sources and connections eagerly loaded.

        Every MCP tool that takes a report_id writes into that report (tracking
        completions, queries, artifacts), so this mirrors the web app's
        ``create_reports`` + ``owner_only`` rule: the report must be in the
        caller's organization and owned by the caller. Anything else is a 404
        so a foreign id is indistinguishable from a missing one.

        This loads the Report directly as an ORM object (not a Pydantic schema)
        so that Connection objects retain their get_credentials() /
        decrypt_credentials() methods needed by construct_clients().
        """
        result = await db.execute(
            select(Report)
            .options(
                selectinload(Report.data_sources).selectinload(DataSource.connections),
            )
            .filter(
                Report.id == report_id,
                Report.organization_id == str(organization.id),
                Report.user_id == str(user.id),
            )
        )
        report = result.unique().scalar_one_or_none()
        if not report:
            raise HTTPException(status_code=404, detail="Report not found")
        from app.services.bow_source_access import assert_read
        await assert_read(db, report.bow_source_access, user, owner_id=report.user_id)
        from app.services.folder_service import can_read_folder_output
        if not await can_read_folder_output(db, report, user):
            raise HTTPException(404, "Report not found")
        if report.agent_folder_id:
            from app.ai.tools.implementations.agent_focus_common import resolve_run_agents, scope_report_to_run_agents
            from app.services.folder_service import record_output_scope
            from app.services.folder_knowledge import record_knowledge_scope
            agents = await resolve_run_agents(db, organization, user, report)
            scope_report_to_run_agents(report, agents)
            await record_output_scope(db, report.id, [a.id for a in agents])
            await record_knowledge_scope(db, report, organization, user)
        return report

    async def _authorize_artifact_authoring(self, db, user, organization, report):
        """Authorize before building any source/model context for artifact writes."""
        if (str(report.organization_id) != str(organization.id)
                or str(report.user_id) != str(user.id)
                or report.deleted_at is not None or report.status == 'archived'):
            raise HTTPException(status_code=404, detail='Report not found or access denied')
        from app.core.permissions_decorator import require_org_permission
        await require_org_permission(db, str(user.id), str(organization.id), 'update_reports')

    async def _assert_can_view_report(
        self,
        db: AsyncSession,
        report_id: Optional[str],
        user: User,
        organization: Organization,
    ) -> bool:
        """Read-only gate for objects that hang off a report (visualizations,
        artifacts): the report must be in the caller's organization and visible
        to the caller under the same artifact-visibility rules as the web app."""
        if not report_id:
            return False
        from sqlalchemy.orm import lazyload
        report = (await db.execute(
            select(Report).options(lazyload("*")).where(
                Report.id == str(report_id),
                Report.organization_id == str(organization.id),
            )
        )).scalar_one_or_none()
        if report is None:
            return False
        from app.services.report_service import ReportService
        try:
            await ReportService()._check_visibility(db, report, 'artifact_visibility', user)
        except Exception:
            return False
        return True

    # ==================== Tracking Helpers ====================
    
    async def _get_or_create_mcp_platform(
        self, 
        db: AsyncSession, 
        organization: Organization
    ) -> ExternalPlatform:
        """Get or create the MCP ExternalPlatform for an organization (lazy creation).
        
        Called on first MCP API call to create the platform record that enables
        report tracking and icon display.
        """
        from app.services.external_platform_service import ExternalPlatformService
        
        service = ExternalPlatformService()
        try:
            platform = await service.get_platform_by_type(db, str(organization.id), "mcp")
        except Exception:
            platform = None
        
        if not platform:
            platform = ExternalPlatform(
                organization_id=str(organization.id),
                platform_type="mcp",
                platform_config={"name": "MCP Integration", "auto_created": True},
                is_active=True,
            )
            db.add(platform)
            await db.flush()
        
        return platform
    
    async def _ensure_mcp_user_mapping(
        self, 
        db: AsyncSession, 
        user: User, 
        organization: Organization,
        platform: ExternalPlatform
    ) -> None:
        """Create ExternalUserMapping for MCP if not exists.
        
        This enables the MCP icon to appear in the Members page for users
        who have made MCP API calls.
        """
        # Match the DB unique constraint (organization_id, platform_type,
        # external_user_id) so we don't miss rows tied to a different
        # platform_id for the same logical MCP user.
        external_user_id = f"mcp_{user.id}"
        stmt = select(ExternalUserMapping).where(
            and_(
                ExternalUserMapping.organization_id == str(organization.id),
                ExternalUserMapping.platform_type == "mcp",
                ExternalUserMapping.external_user_id == external_user_id,
            )
        )
        existing = (await db.execute(stmt)).scalar_one_or_none()
        if existing:
            return

        mapping = ExternalUserMapping(
            organization_id=str(organization.id),
            app_user_id=str(user.id),
            platform_id=str(platform.id),
            platform_type="mcp",
            external_user_id=external_user_id,
            external_email=user.email,
            external_name=user.name,
            is_verified=True,
        )
        # SAVEPOINT so a concurrent insert losing the race doesn't poison
        # the outer transaction.
        db.add(mapping)
        try:
            async with db.begin_nested():
                await db.flush([mapping])
        except IntegrityError:
            # A concurrent request inserted the row first. Expunge the
            # pending object so a later flush doesn't retry the INSERT.
            db.expunge(mapping)
    
    async def _create_tracking_context(
        self,
        db: AsyncSession,
        user: User,
        organization: Organization,
        report: Report,
        tool_name: str,
        args: Dict[str, Any],
    ) -> TrackingContext:
        """Create full tracking context: Platform, Completions, AgentExecution.
        
        This creates the audit trail for MCP tool calls so they appear in the
        report's conversation history.
        
        Returns:
            TrackingContext with platform, completions, and agent_execution
        """
        from app.settings.config import settings
        
        # Get or create MCP platform
        platform = await self._get_or_create_mcp_platform(db, organization)
        
        # Ensure user mapping exists
        await self._ensure_mcp_user_mapping(db, user, organization, platform)
        
        # Create head completion (user message)
        prompt_content = args.get("prompt", "") or args.get("title", "") or f"{tool_name} call"
        head_completion = Completion(
            prompt={"content": f"{tool_name}: {prompt_content}"},
            completion={},
            status="success",
            model="mcp",
            role="user",
            message_type="user_prompt",
            report_id=str(report.id),
            user_id=str(user.id),
            external_platform="mcp",
        )
        db.add(head_completion)
        await db.flush()
        
        # Create system completion (AI response)
        system_completion = Completion(
            prompt={},
            completion={},
            status="in_progress",
            model="mcp",
            role="system",
            message_type="ai_completion",
            parent_id=str(head_completion.id),
            report_id=str(report.id),
            user_id=str(user.id),
            external_platform="mcp",
        )
        db.add(system_completion)
        await db.flush()
        
        # Create AgentExecution
        agent_execution = AgentExecution(
            completion_id=str(system_completion.id),
            organization_id=str(organization.id),
            user_id=str(user.id),
            report_id=str(report.id),
            status="in_progress",
            started_at=datetime.datetime.utcnow(),
            config_json={"source": "mcp", "tool": tool_name, "jsonrpc_id": _jsonrpc_id.get()},
            bow_version=settings.PROJECT_VERSION,
        )
        from app.services.private_content import inherits_private
        agent_execution.content_private = await inherits_private(db, report_id=str(report.id))
        db.add(agent_execution)
        await db.flush()
        
        return TrackingContext(
            platform=platform,
            head_completion=head_completion,
            system_completion=system_completion,
            agent_execution=agent_execution,
        )
    
    async def _finish_tracking(
        self,
        db: AsyncSession,
        tracking: TrackingContext,
        success: bool,
        summary: str,
        result_json: Optional[Dict[str, Any]] = None,
        created_step_id: Optional[str] = None,
        created_visualization_ids: Optional[list] = None,
    ) -> None:
        """Finish tracking: create ToolExecution, CompletionBlock, update completion status.
        
        Args:
            db: Database session
            tracking: TrackingContext from _create_tracking_context
            success: Whether the tool execution succeeded
            summary: Summary message for the completion
            result_json: Optional result data to store
            created_step_id: Optional step ID if one was created
            created_visualization_ids: Optional list of visualization IDs
        """
        from app.models.tool_execution import ToolExecution
        
        agent_execution = tracking["agent_execution"]
        system_completion = tracking["system_completion"]
        now = datetime.datetime.utcnow()
        from app.services.private_content import note_report_agents
        await note_report_agents(db, agent_execution.id, agent_execution.report_id)
        
        # Create ToolExecution record
        tool_execution = ToolExecution(
            agent_execution_id=str(agent_execution.id),
            plan_decision_id=None,  # MCP doesn't use plan decisions
            tool_name=self.name,
            tool_action=self.name,
            arguments_json={},
            status="success" if success else "error",
            success=success,
            started_at=agent_execution.started_at,
            completed_at=now,
            result_summary=summary[:500] if summary else None,
            result_json=result_json,
            created_step_id=created_step_id,
            artifact_refs_json={"visualizations": created_visualization_ids} if created_visualization_ids else None,
        )
        db.add(tool_execution)
        await db.flush()  # Flush to get tool_execution.id
        
        # Create CompletionBlock linking system_completion to tool_execution
        # This is required for the UI to display the tool execution in the report
        completion_block = CompletionBlock(
            completion_id=str(system_completion.id),
            agent_execution_id=str(agent_execution.id),
            source_type="tool",
            tool_execution_id=str(tool_execution.id),
            block_index=1,
            title=self.name,
            status="success" if success else "error",
            icon="🔧",
            content=summary[:1000] if summary else None,
            started_at=agent_execution.started_at,
            completed_at=now,
        )
        db.add(completion_block)
        
        # Update agent execution
        agent_execution.status = "completed" if success else "error"
        agent_execution.completed_at = now
        
        # Update system completion
        system_completion.status = "success" if success else "error"
        system_completion.completion = {"content": summary}
        report_id = str(system_completion.report_id)
        system_completion_id = str(system_completion.id)
        agent_execution_id = str(agent_execution.id)
        jsonrpc_id = (agent_execution.config_json or {}).get("jsonrpc_id")

        await db.commit()
        # Pairs the client's request id (reused across its connections) with
        # the durable AgentExecution id. The id was capped when it was bound.
        logger.info(
            "MCP turn %s (tool %r) for request id=%r ended: %s",
            agent_execution_id, self.name, jsonrpc_id, "success" if success else "error",
        )
        # Diagnosis rollup, as finish_agent_execution does for agent-loop runs.
        from app.services.diagnosis.rollup import refresh_after_run
        await refresh_after_run(db, str(agent_execution.id))

        # An in-app prompt sent with queue_if_busy may be waiting behind this
        # turn. Dispatch the report's queue as the end of an in-app run does;
        # its policy drains only after a successful turn. Spawned, so the MCP
        # response does not wait on the queue claim; the dispatcher opens its
        # own session and starts the queued run as a task of its own.
        # In an empty context: the queued prompt was sent in BOW, by its own
        # author, so this request's context variables (the OAuth app origin,
        # the audit context, code visibility, usage attribution) must not
        # carry over to its run. The dispatcher loads the queued prompt, its
        # author and the report from the database, and sets the run's code
        # visibility from the author's permissions.
        import contextvars

        from app.core.fire_and_forget import spawn
        from app.services.completion_service import CompletionService
        spawn(
            CompletionService().start_next_queued_if_idle(report_id, system_completion_id),
            context=contextvars.Context(),
        )
