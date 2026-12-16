"""MCP Tool: inspect_data - Quick data inspection with auto-discovery."""

import asyncio
import logging
from typing import Dict, Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.tools.mcp.base import MCPTool
from app.ee.audit.tool_audit import _truncate_queries

_logger = logging.getLogger(__name__)
from app.ai.tools.mcp.context import build_rich_context
from app.ai.agents.coder.coder import Coder
from app.ai.code_execution.code_execution import StreamingCodeExecutor
from app.ai.tools.implementations.inspect_data import InspectDataTool
from app.ai.schemas.codegen import CodeGenRequest
from app.ai.prompt_formatters import build_codegen_context
from app.models.user import User
from app.models.organization import Organization
from app.models.report import Report
from app.schemas.mcp import MCPInspectDataInput, MCPInspectDataOutput
from app.dependencies import async_session_maker
from app.services.usage_policy_service import UsageLimitContext


class InspectDataMCPTool(MCPTool):
    """Quick, ephemeral data inspection for exploration and debugging.
    
    Use to understand data structure, check column values, sample rows, or validate 
    assumptions before calling create_data. Results are not persisted as visualizations.
    Tables are auto-discovered from the prompt if not explicitly provided.
    """
    
    name = "inspect_data"
    counts_as_prompt = True
    read_only_hint = True
    description = (
        "Quick data inspection for exploration and debugging. "
        "Use to preview data (head/tail), check column types, understand structure, "
        "or validate assumptions before creating a final visualization. "
        "Results are logged but not saved as persistent visualizations. "
        "Use create_data for results that should be tracked and shared. "
        "Tables are auto-discovered from prompt if not provided."
        "Returns only a sample of 3 rows of data for each table!"
    )
    
    @property
    def input_schema(self) -> Dict[str, Any]:
        return MCPInspectDataInput.model_json_schema()
    
    async def execute(
        self, 
        args: Dict[str, Any], 
        db: AsyncSession,
        user: User,
        organization: Organization,
    ) -> Dict[str, Any]:
        """Execute data inspection with auto-discovery."""
        
        input_data = MCPInspectDataInput(**args)
        
        # Get or create MCP platform first (for external_platform_id)
        platform = await self._get_or_create_mcp_platform(db, organization)

        # Load report as ORM model (preserves Connection.get_credentials())
        report = await self._load_report(db, input_data.report_id, user, organization)
        
        # Update report with external_platform_id if not set (direct DB update)
        if not report.external_platform:
            await db.execute(
                update(Report)
                .where(Report.id == str(report.id))
                .values(external_platform_id=str(platform.id))
            )
            await db.flush()
        
        # Create tracking context
        tracking = await self._create_tracking_context(
            db, user, organization, report, self.name, args
        )
        
        # Build rich context (shared context preparation)
        rich_ctx = await build_rich_context(
            db=db,
            user=user,
            organization=organization,
            report=report,
            prompt=input_data.prompt,
            explicit_tables=input_data.tables,
            instruction_ids=input_data.instruction_ids,
        )
        
        # Check if LLM is allowed to see data
        allow_llm_see_data = True
        try:
            cfg = rich_ctx.org_settings.get_config("allow_llm_see_data")
            allow_llm_see_data = bool(cfg.value) if cfg else True
        except Exception:
            pass
        
        if not allow_llm_see_data:
            try:
                from app.ee.audit.service import audit_service
                await audit_service.log(
                    db=db,
                    organization_id=str(organization.id),
                    action="tool.access_blocked_by_policy",
                    user_id=str(user.id),
                    resource_type="report",
                    resource_id=str(report.id),
                    details={"tool": "mcp.inspect_data", "policy": "allow_llm_see_data"},
                )
            except Exception:
                pass
            await self._finish_tracking(
                db, tracking, success=False,
                summary="Data inspection is disabled. The 'Allow LLM to see data' setting is turned off."
            )
            return MCPInspectDataOutput(
                report_id=str(report.id),
                success=False,
                execution_log="",
                error_message="Data inspection is disabled. The 'Allow LLM to see data' setting is turned off for this organization.",
            ).model_dump()
        
        # Check if we have a model
        if not rich_ctx.model:
            await self._finish_tracking(
                db, tracking, success=False,
                summary="No default LLM model configured for this organization."
            )
            return MCPInspectDataOutput(
                report_id=str(report.id),
                success=False,
                execution_log="",
                error_message="No default LLM model configured for this organization.",
            ).model_dump()
        
        # Check if we have connected data sources
        if not rich_ctx.ds_clients:
            try:
                from app.ee.audit.service import audit_service
                await audit_service.log(
                    db=db,
                    organization_id=str(organization.id),
                    action="tool.data_query_failed",
                    user_id=str(user.id),
                    resource_type="report",
                    resource_id=str(report.id),
                    details={"tool": "mcp.inspect_data", "error_type": "no_data_sources"},
                )
            except Exception:
                pass
            await self._finish_tracking(
                db, tracking, success=False,
                summary=rich_ctx.no_sources_message()
            )
            return MCPInspectDataOutput(
                report_id=str(report.id),
                success=False,
                execution_log="",
                error_message=rich_ctx.no_sources_message(),
            ).model_dump()
        
        # Build codegen context using the rich context
        runtime_ctx = {
            "settings": rich_ctx.org_settings,
            "context_hub": rich_ctx.context_hub,
            "ds_clients": rich_ctx.ds_clients,
            "excel_files": [],
            "context_view": rich_ctx.context_hub.get_view(),
        }
        
        codegen_context = await build_codegen_context(
            runtime_ctx=runtime_ctx,
            user_prompt=input_data.prompt,
            interpreted_prompt=input_data.prompt,
            schemas_excerpt=rich_ctx.schemas_excerpt,
            tables_by_source=rich_ctx.tables_by_source,
        )
        
        # Setup Coder and Executor
        usage_ctx = UsageLimitContext(
            organization_id=str(organization.id),
            user_id=str(user.id),
            source="mcp.inspect_data",
            source_ref_id=str(report.id),
            session_maker=async_session_maker,
        )
        coder = Coder(
            model=rich_ctx.model,
            organization_settings=rich_ctx.org_settings,
            context_hub=rich_ctx.context_hub,
            usage_session_maker=async_session_maker,
            usage_context=usage_ctx,
        )
        
        streamer = StreamingCodeExecutor(
            organization_settings=rich_ctx.org_settings,
            logger=None,
            context_hub=rich_ctx.context_hub,
            usage_context=usage_ctx,
        )
        
        # Wrap generate_inspection_code
        async def _inspection_generator_fn(**kwargs):
            return await coder.generate_inspection_code(**kwargs)

        # Execute inspection
        output_log = ""
        generated_code = ""
        success = False
        execution_error = None
        executed_queries = []

        sigkill_event = asyncio.Event()

        # One retry: error feedback in the prompt lets a second attempt
        # self-correct (e.g. after a sandbox violation).
        async for e in streamer.generate_and_execute_stream_v2(
            request=CodeGenRequest(context=codegen_context),
            ds_clients=rich_ctx.ds_clients,
            excel_files=[],
            code_generator_fn=_inspection_generator_fn,
            sigkill_event=sigkill_event,
            printed_output_is_result=True,
        ):
            if e["type"] == "stdout":
                payload = e["payload"]
                if isinstance(payload, str):
                    output_log += payload + "\n"
                else:
                    output_log += (payload.get("message") or "") + "\n"
            elif e["type"] == "security_violation":
                _vtype = e["payload"].get("violation_type", "unknown")
                _action = "security.unsafe_code_blocked" if _vtype == "unsafe_python" else "security.unsafe_sql_blocked"
                try:
                    from app.ee.audit.service import audit_service
                    await audit_service.log(
                        db=db,
                        organization_id=str(organization.id),
                        action=_action,
                        user_id=str(user.id),
                        resource_type="report",
                        resource_id=str(report.id),
                        details={
                            "tool": "mcp.inspect_data",
                            "violation_type": _vtype,
                            "message": e["payload"].get("message", "")[:300],
                            "code_snippet": e["payload"].get("code_snippet", "")[:300],
                        },
                    )
                except Exception:
                    _logger.debug("MCP inspect_data security audit failed", exc_info=True)
            elif e["type"] == "done":
                success = True
                generated_code = e["payload"].get("code") or ""
                executed_queries = e["payload"].get("executed_queries") or []
                if e["payload"].get("errors"):
                    success = False
                    execution_error = str(e["payload"]["errors"])
                final_attempt_log = e["payload"].get("execution_log") or ""
                if success:
                    # The successful run's own output, not the retry
                    # feedback streamed before it (see InspectDataTool).
                    output_log = final_attempt_log or InspectDataTool._frame_preview(e["payload"].get("df"))
                elif final_attempt_log and final_attempt_log not in output_log:
                    output_log += final_attempt_log

        # Persist buffered data-plane metering (queries/bytes are enqueued by
        # the execute_query wrapper, not written synchronously).
        try:
            await usage_ctx.flush()
        except Exception:
            _logger.debug("mcp.inspect_data usage flush failed", exc_info=True)

        # Audit: success or failure
        try:
            from app.ee.audit.service import audit_service
            _tables = [t for g in (rich_ctx.tables_by_source or []) for t in (g.get("tables") or [])]
            _ds_ids = list({str(g.get("data_source_id")) for g in (rich_ctx.tables_by_source or []) if g.get("data_source_id")})
            if success:
                await audit_service.log(
                    db=db,
                    organization_id=str(organization.id),
                    action="tool.data_queried",
                    user_id=str(user.id),
                    resource_type="report",
                    resource_id=str(report.id),
                    details={
                        "tool": "mcp.inspect_data",
                        "data_source_ids": _ds_ids,
                        "tables_accessed": _tables,
                        "executed_queries": list(executed_queries or []),
                    },
                )
            else:
                await audit_service.log(
                    db=db,
                    organization_id=str(organization.id),
                    action="tool.data_query_failed",
                    user_id=str(user.id),
                    resource_type="report",
                    resource_id=str(report.id),
                    details={
                        "tool": "mcp.inspect_data",
                        "error_type": "execution_failure",
                        "error_message": (execution_error or "")[:300],
                        "data_source_ids": _ds_ids,
                        "tables_requested": _tables,
                    },
                )
        except Exception:
            _logger.debug("MCP inspect_data audit failed", exc_info=True)

        # Finish tracking
        summary = "Data inspection completed successfully" if success else f"Data inspection failed: {execution_error or 'Unknown error'}"
        await self._finish_tracking(
            db, tracking, success=success,
            summary=summary,
            result_json={"output_length": len(output_log)} if success else None,
        )
        
        from app.settings.config import settings
        base_url = settings.bow_config.base_url
        
        output = MCPInspectDataOutput(
            report_id=str(report.id),
            success=success,
            execution_log=output_log[:10000] if output_log else "No output produced.",
            error_message=execution_error,
            url=f"{base_url}/reports/{report.id}",
        )
        
        return output.model_dump()
