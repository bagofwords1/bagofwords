"""MCP Tool: create_artifact - Generate dashboards/slides from visualizations."""

import asyncio
import logging
from typing import Dict, Any, List, Optional

from sqlalchemy import select, desc
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.services.artifact_ui import new_pages_use_ui, page_versions
from app.services.artifact_payload import row_count_fields
from app.ai.tools.implementations._artifact_parse import ParseCheckUnavailable, parse_check_with_quote_repair
from app.ai.tools.mcp.base import MCPTool
from app.errors.redact import describe_for_log
from app.ai.tools.mcp.context import build_rich_context
from app.ai.llm import LLM
from app.models.user import User
from app.models.organization import Organization
from app.ai.tools.implementations._sandbox_context import ARTIFACT_RUNTIME_VERSION
from app.services.artifact_service import new_artifact
from app.ai.tools.mcp._artifact_refs import artifact_ref, resolve_artifact
from app.models.visualization import Visualization
from app.models.query import Query
from app.schemas.mcp import MCPCreateArtifactInput, MCPCreateArtifactOutput
from app.dependencies import async_session_maker

logger = logging.getLogger(__name__)

# Maximum visualizations to include in artifact
MAX_VISUALIZATIONS = 10


class CreateArtifactMCPTool(MCPTool):
    """Create a dashboard or slide presentation from report visualizations.

    Automatically selects all successful visualizations in the report (up to 10).
    Use this after creating visualizations with create_data to compose them into
    a polished layout with KPI cards, charts, and responsive grids.
    """

    name = "create_artifact"
    read_only_hint = False
    destructive_hint = False
    counts_as_prompt = True
    description = (
        "Create a dashboard, slide presentation or written document. "
        "Dashboards and slides use all successful visualizations in the report (up to 10). "
        "Supports 'page' mode for interactive dashboards or 'slides' mode for presentations. "
        "Call create_data first to generate visualizations, then use this to compose them. "
        "For a document (report, memo, analysis) pass mode 'doc' and write it yourself in markdown. "
        "Each call makes a NEW artifact: to change an existing one, use edit_artifact with its "
        "artifact_id. The result's artifact_id stays the same across edits; version counts them."
    )

    @property
    def meta(self) -> Optional[Dict[str, Any]]:
        return {"ui": {"resourceUri": "ui://bagofwords/artifact"}}

    @property
    def input_schema(self) -> Dict[str, Any]:
        return MCPCreateArtifactInput.model_json_schema()

    async def execute(
        self,
        args: Dict[str, Any],
        db: AsyncSession,
        user: User,
        organization: Organization,
    ) -> Dict[str, Any]:
        """Execute create_artifact with auto-selected visualizations."""

        input_data = MCPCreateArtifactInput(**args)

        # Validate mode
        if input_data.mode not in ("page", "slides", "doc"):
            return MCPCreateArtifactOutput(
                report_id=input_data.report_id,
                success=False,
                error_message=f"Invalid mode '{input_data.mode}'. Must be 'page', 'slides' or 'doc'.",
            ).model_dump()
        problem = None
        if input_data.mode == "doc":
            if not (input_data.markdown or "").strip():
                problem = "A document needs its text in markdown."
            elif input_data.code is not None or input_data.resources is not None:
                problem = "code and resources are for dashboards; a document takes markdown."
        elif input_data.markdown is not None:
            problem = "markdown is for documents: pass mode 'doc' with it."
        elif not input_data.prompt.strip():
            problem = "prompt is required: describe the dashboard or presentation."
        if problem:
            return MCPCreateArtifactOutput(
                report_id=input_data.report_id, success=False, mode=input_data.mode, error_message=problem,
            ).model_dump()

        # Load report as ORM model (preserves Connection.get_credentials())
        try:
            report = await self._load_report(db, input_data.report_id, user, organization)
        except Exception as e:
            return MCPCreateArtifactOutput(
                report_id=input_data.report_id,
                success=False,
                error_message=f"Report not found: {str(e)}",
            ).model_dump()

        await self._authorize_artifact_authoring(db, user, organization, report)

        # Create tracking context
        tracking = await self._create_tracking_context(
            db, user, organization, report, self.name, args
        )

        if input_data.mode == "doc":
            return await self._create_doc(input_data, db, user, organization, report, tracking)

        # Build rich context
        rich_ctx = await build_rich_context(
            db=db,
            user=user,
            organization=organization,
            report=report,
            prompt=input_data.prompt,
            instruction_ids=input_data.instruction_ids,
        )

        # Check if we have a model
        if not rich_ctx.model:
            await self._finish_tracking(
                db, tracking, success=False,
                summary="No default LLM model configured for this organization."
            )
            return MCPCreateArtifactOutput(
                report_id=str(report.id),
                success=False,
                error_message="No default LLM model configured for this organization.",
            ).model_dump()

        if input_data.resources is not None or input_data.code is not None:
            from app.ai.tools.implementations.create_artifact import CreateArtifactTool
            runtime = {'db': db, 'user': user, 'organization': organization, 'report': report,
                'model': rich_ctx.model, 'context_hub': rich_ctx.context_hub,
                'brand_settings': rich_ctx.org_settings}
            output, observation = {}, {}
            async for event in CreateArtifactTool().run_stream({
                'prompt': input_data.prompt, 'title': input_data.title, 'mode': input_data.mode,
                'code': input_data.code, 'visualization_ids': input_data.visualization_ids,
                'resources': [r.model_dump() for r in input_data.resources or []],
            }, runtime):
                if event.type == 'tool.end':
                    output = event.payload.get('output') or {}
                    observation = event.payload.get('observation') or {}
            success = bool(output.get('artifact_id')) and output.get('success') is not False
            await self._finish_tracking(db, tracking, success=success,
                summary='Artifact authoring completed' if success else 'Artifact authoring requires repair')
            from app.settings.config import settings
            ref = {}
            if success:
                saved = await resolve_artifact(db, output.get('artifact_id'),
                                               organization_id=str(organization.id), report_id=str(report.id))
                if saved:
                    ref = artifact_ref(saved.requested)
            return MCPCreateArtifactOutput(report_id=str(report.id), success=success,
                **ref, resource_artifact_id=ref.get('artifact_id') or output.get('resource_artifact_id'),
                error_message=None if success else str(observation.get('error') or 'Artifact requires repair'),
                url=f"{settings.bow_config.base_url}/sessions/{report.id}?artifact={output.get('artifact_id')}" if success else None,
                mode=input_data.mode, visualization_ids=input_data.visualization_ids).model_dump()

        # Fetch all successful visualizations for this report
        visualizations, warnings = await self._fetch_successful_visualizations(
            db, str(report.id), rich_ctx.context_hub, limit=MAX_VISUALIZATIONS
        )

        if not visualizations:
            await self._finish_tracking(
                db, tracking, success=False,
                summary="No successful visualizations found in this report."
            )
            return MCPCreateArtifactOutput(
                report_id=str(report.id),
                success=False,
                error_message="No successful visualizations found. Create visualizations using create_data first.",
            ).model_dump()

        # Get organization settings for privacy check
        allow_llm_see_data = True
        try:
            allow_llm_see_data = rich_ctx.org_settings.get_config("allow_llm_see_data").value
        except Exception:
            allow_llm_see_data = True

        # Import the existing tool to reuse its methods
        from app.ai.tools.implementations.create_artifact import CreateArtifactTool
        artifact_tool = CreateArtifactTool()

        # Build visualization profiles
        viz_profiles = [artifact_tool._build_viz_profile(v, allow_llm_see_data) for v in visualizations]

        # Build instructions context
        instructions_context = rich_ctx.instructions_text or ""

        # Build the prompt with selection guidance
        prompt = self._build_prompt_with_selection(
            artifact_tool=artifact_tool,
            user_prompt=input_data.prompt,
            title=input_data.title,
            mode=input_data.mode,
            viz_profiles=viz_profiles,
            instructions_context=instructions_context,
            report_title=getattr(report, 'title', None),
            allow_llm_see_data=allow_llm_see_data,
        )
        # The organization's branding for a new dashboard (Settings → Branding).
        brand = artifact_tool._organization_brand(organization, rich_ctx.org_settings) if input_data.mode == "page" else None
        if brand:
            from app.services.artifact_brand import brand_prompt
            prompt += brand_prompt(brand)

        # LLM inference (non-streaming for MCP). Offloaded to a worker
        # thread because `LLM.inference` is sync and runs the pre-call
        # usage-limit check via `run_blocking`; that check raises if
        # called from inside a running event loop without `loop` set.
        llm = LLM(rich_ctx.model, usage_session_maker=async_session_maker)
        try:
            response = await asyncio.to_thread(
                llm.inference,
                prompt,
                usage_scope="mcp_create_artifact",
                usage_scope_ref_id=str(report.id),
            )
        except Exception as e:
            # A provider error can quote the prompt, which carries the client's request.
            logger.error("LLM inference failed for create_artifact: %s", describe_for_log(e))
            await self._finish_tracking(
                db, tracking, success=False,
                summary=f"Code generation failed: {str(e)}"
            )
            return MCPCreateArtifactOutput(
                report_id=str(report.id),
                success=False,
                error_message=f"Code generation failed: {str(e)}",
            ).model_dump()

        # Extract code from response
        code = artifact_tool._extract_code(response, mode=input_data.mode)

        # Build visualization IDs list
        included_viz_ids = [v["id"] for v in visualizations]

        if input_data.mode == "page":
            if new_pages_use_ui():
                from app.ai.tools.implementations._artifact_refs import normalize_page_code
                code, _ = normalize_page_code(code, ui_version=1)
                if brand:
                    from app.services.artifact_brand import stamp
                    code = stamp(code, prior_code=None, brand=brand)
            try:
                code, diagnostic = await parse_check_with_quote_repair(code)
            except ParseCheckUnavailable as exc:
                diagnostic = str(exc)
            if diagnostic:
                await self._finish_tracking(db, tracking, success=False, summary="Artifact JSX validation failed")
                return MCPCreateArtifactOutput(
                    report_id=str(report.id), success=False, error_message=diagnostic,
                ).model_dump()

        # Create Artifact record
        artifact = await new_artifact(
            db,
            report_id=str(report.id),
            user_id=str(user.id),
            organization_id=str(organization.id),
            mode=input_data.mode,
            title=input_data.title or "Dashboard",
            content={"code": code, "visualization_ids": included_viz_ids,
                     **(page_versions(ARTIFACT_RUNTIME_VERSION, None) if input_data.mode == "page" else {})},
            generation_prompt=input_data.prompt,
        )
        await db.commit()

        # Finish tracking
        await self._finish_tracking(
            db, tracking, success=True,
            summary=f"Created {input_data.mode} artifact '{input_data.title or 'Dashboard'}' with {len(visualizations)} visualizations",
            result_json={"artifact_id": str(artifact.id)},
            created_visualization_ids=included_viz_ids,
        )

        # Build URL
        from app.settings.config import settings
        base_url = settings.bow_config.base_url
        url = f"{base_url}/sessions/{report.id}?artifact={artifact.id}"

        return MCPCreateArtifactOutput(
            report_id=str(report.id),
            **artifact_ref(artifact),
            resource_artifact_id=str(artifact.artifact_id),
            success=True,
            visualization_count=len(visualizations),
            visualization_ids=included_viz_ids,
            mode=input_data.mode,
            url=url,
        ).model_dump()

    async def _create_doc(self, input_data, db, user, organization, report, tracking) -> Dict[str, Any]:
        """A document the caller wrote, saved by the in-app create_doc tool."""
        from app.ai.tools.implementations._doc_markdown import heading_outline
        from app.ai.tools.implementations.create_doc import CreateDocTool
        from app.settings.config import settings

        report_id = str(report.id)
        headings = heading_outline(input_data.markdown)
        title = input_data.title or (headings[0].lstrip("# ").strip() if headings else "") or "Document"
        output: Dict[str, Any] = {}
        async for event in CreateDocTool().run_stream(
            {"title": title, "markdown": input_data.markdown},
            {"db": db, "user": user, "organization": organization, "report": report},
        ):
            if event.type == "tool.end":
                output = event.payload.get("output") or {}
        saved = await resolve_artifact(
            db, output.get("doc_id"), organization_id=str(organization.id), report_id=report_id,
        ) if output.get("success") is not False else None
        if saved is None:
            error = str(output.get("error") or "The document could not be saved.")
            await self._finish_tracking(db, tracking, success=False, summary=error)
            return MCPCreateArtifactOutput(
                report_id=report_id, success=False, mode="doc", error_message=error,
            ).model_dump()
        # Read before tracking commits and expires the row.
        ref = artifact_ref(saved.requested)
        viz_ids = [str(v) for v in output.get("visualization_ids") or []]
        await self._finish_tracking(
            db, tracking, success=True, summary=f"Created document '{title}'",
            result_json={"artifact_id": ref["version_id"]}, created_visualization_ids=viz_ids,
        )
        return MCPCreateArtifactOutput(
            report_id=report_id, success=True, **ref, resource_artifact_id=ref["artifact_id"], mode="doc",
            visualization_count=len(viz_ids), visualization_ids=viz_ids,
            url=f"{settings.bow_config.base_url}/sessions/{report_id}?artifact={ref['version_id']}",
        ).model_dump()

    async def _fetch_successful_visualizations(
        self,
        db: AsyncSession,
        report_id: str,
        context_hub,
        limit: int = MAX_VISUALIZATIONS,
    ) -> tuple[List[Dict[str, Any]], List[str]]:
        """Fetch all successful visualizations for a report.

        Returns:
            Tuple of (visualizations list, warnings list)
        """
        visualizations: List[Dict[str, Any]] = []
        warnings: List[str] = []

        # Build query data lookup from context_hub for enrichment
        query_data_lookup: Dict[str, Dict[str, Any]] = {}
        try:
            if context_hub is not None:
                view = context_hub.get_view()
                qsec = getattr(getattr(view, 'warm', None), 'queries', None)
                items = getattr(qsec, 'items', []) if qsec else []
                for it in (items or []):
                    query_id = getattr(it, 'query_id', None)
                    if query_id:
                        query_data_lookup[str(query_id)] = {
                            "columns": list(getattr(it, 'column_names', []) or []),
                            "row_count": getattr(it, 'row_count', 0),
                            "rows": list(getattr(it, 'rows', []) or [])[:100],
                            "dataModel": getattr(it, 'data_model', None) or {},
                        }
        except Exception:
            pass

        # Fetch visualizations with eager loading of query and steps
        try:
            result = await db.execute(
                select(Visualization)
                .options(
                    selectinload(Visualization.query).selectinload(Query.default_step),
                    selectinload(Visualization.query).selectinload(Query.steps),
                )
                .where(Visualization.report_id == report_id)
                .order_by(desc(Visualization.created_at))
                .limit(limit * 2)  # Fetch more to account for filtering
                .execution_options(populate_existing=True)
            )
            all_vizs = result.scalars().all()
        except Exception as e:
            warnings.append(f"Failed to fetch visualizations: {str(e)}")
            return visualizations, warnings

        # Filter to successful visualizations and build entries
        for viz in all_vizs:
            if len(visualizations) >= limit:
                break

            # Check step status
            step_status = None
            if viz.query and viz.query.default_step:
                step_status = viz.query.default_step.status
            elif viz.query and viz.query.steps:
                step_status = viz.query.steps[-1].status if viz.query.steps else None

            if step_status != "success":
                continue

            # Build visualization entry
            view_dict = viz.view or {}
            query_id = str(viz.query_id) if viz.query_id else None
            query_data = query_data_lookup.get(query_id, {}) if query_id else {}
            step = viz.query.default_step or (viz.query.steps[-1] if viz.query.steps else None)
            counts = row_count_fields(step.data if step else None)

            ventry = {
                "id": str(viz.id),
                "title": viz.title,
                "query_id": query_id,
                "view": view_dict,
                "data_model_type": (view_dict.get("view") or {}).get("type") or view_dict.get("type"),
                "columns": query_data.get("columns", []),
                "row_count": counts["row_count"] or query_data.get("row_count", 0),
                "loaded_row_count": counts["loaded_row_count"],
                "truncated": counts["truncated"],
                "rows": query_data.get("rows", []),
                "dataModel": query_data.get("dataModel", {}),
            }
            visualizations.append(ventry)

        return visualizations, warnings

    def _build_prompt_with_selection(
        self,
        artifact_tool,
        user_prompt: str,
        title: str | None,
        mode: str,
        viz_profiles: List[Dict[str, Any]],
        instructions_context: str,
        report_title: str | None,
        allow_llm_see_data: bool,
    ) -> str:
        """Build prompt with selection guidance for auto-selected visualizations."""

        # Get the base prompt from the existing tool
        base_prompt = artifact_tool._build_prompt(
            user_prompt=user_prompt,
            title=title,
            mode=mode,
            viz_profiles=viz_profiles,
            instructions_context=instructions_context,
            report_title=report_title,
            allow_llm_see_data=allow_llm_see_data,
            messages_context="",
        )
        # The static reference moved to the system prompt for the agent path;
        # this sync MCP path sends a single prompt, so prepend it here.
        if mode == "page":
            if new_pages_use_ui():
                from app.ai.agents.planner.artifact_ui_reference import page_example
                base_prompt += page_example(user_prompt, viz_profiles)
            base_prompt = artifact_tool._build_page_system_prompt() + "\n\n" + base_prompt

        # Add selection guidance at the beginning of the design request section
        selection_guidance = f"""
**IMPORTANT - Visualization Selection:**
You have access to {len(viz_profiles)} visualizations. You do NOT need to include all of them.
Select and include ONLY those that are relevant to the user's request and create a cohesive narrative.
Focus on quality over quantity - a focused dashboard with 3-4 well-chosen visualizations is better
than a cluttered one with all {len(viz_profiles)}.
"""

        # Insert the guidance after "DESIGN REQUEST" section header
        marker = "═══════════════════════════════════════════════════════════════════════════════\nDESIGN REQUEST"
        if marker in base_prompt:
            base_prompt = base_prompt.replace(
                marker,
                marker + "\n" + selection_guidance
            )

        return base_prompt
