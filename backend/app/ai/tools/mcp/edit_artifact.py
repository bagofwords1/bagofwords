"""MCP Tool: edit_artifact - Surgically edit an existing dashboard/artifact."""

import asyncio
import logging
from typing import Dict, Any, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.services.artifact_payload import row_count_fields
from app.ai.tools.implementations._artifact_parse import ParseCheckUnavailable, parse_check_with_quote_repair
from app.ai.tools.mcp.base import MCPTool
from app.errors.redact import describe_for_log
from app.ai.tools.mcp.context import build_rich_context
from app.ai.llm import LLM
from app.models.user import User
from app.models.organization import Organization
from app.services.artifact_service import new_version
from app.ai.tools.mcp._artifact_refs import artifact_ref, resolve_artifact
from app.models.visualization import Visualization
from app.models.query import Query
from app.schemas.mcp import MCPEditArtifactInput, MCPEditArtifactOutput
from app.dependencies import async_session_maker

logger = logging.getLogger(__name__)


class EditArtifactMCPTool(MCPTool):
    """Surgically edit an existing dashboard or artifact.

    Loads the existing code and applies targeted search/replace diffs based on
    the user's instruction. Falls back to full rewrite if the diff cannot be applied.
    """

    name = "edit_artifact"
    # Saves a new version; the earlier ones stay.
    read_only_hint = False
    destructive_hint = False
    counts_as_prompt = True
    description = (
        "Edit an existing dashboard, slide deck or document by applying targeted changes. "
        "Preserves the existing design and only modifies what is requested. "
        "Use this instead of create_artifact when you want to modify an existing artifact. "
        "Pass the artifact_id from create_artifact, get_artifact or a previous edit: it stays the "
        "same across edits, and the edit always applies to the artifact's latest version. "
        "A document takes edits to its markdown, or a full replacement in markdown. "
        "Each successful edit saves a new version and returns its version number."
    )

    @property
    def meta(self) -> Optional[Dict[str, Any]]:
        return {"ui": {"resourceUri": "ui://bagofwords/artifact"}}

    @property
    def input_schema(self) -> Dict[str, Any]:
        return MCPEditArtifactInput.model_json_schema()

    async def _validated_edit(self, input_data, edits, db, user, organization, report, artifact):
        parent_id, report_id = str(artifact.artifact_id), str(report.id)
        from app.ai.tools.implementations.edit_artifact import EditArtifactTool as ValidatedEdit
        runtime = {'db': db, 'user': user, 'organization': organization, 'report': report}
        output, observation = {}, {}
        async for event in ValidatedEdit().run_stream({
            # The resolved latest version: the caller may have named the artifact
            # or an older version of it.
            'artifact_id': str(artifact.id), 'edits': edits,
            'expected_latest_version': input_data.expected_latest_version,
            'visualization_ids': input_data.visualization_ids, 'title': input_data.title,
        }, runtime):
            if event.type == 'tool.end':
                output = event.payload.get('output') or {}
                observation = event.payload.get('observation') or {}
        from app.settings.config import settings
        success = output.get('success') is True
        obs_error = observation.get('error')
        conflict = isinstance(obs_error, dict) and obs_error.get('type') == 'version_conflict'
        error_text = output.get('error') or (obs_error.get('message') if isinstance(obs_error, dict) else obs_error)
        return MCPEditArtifactOutput(report_id=report_id, success=success,
            artifact_id=parent_id, resource_artifact_id=parent_id,
            version=output.get('version') if success else None,
            version_id=output.get('artifact_id') if success else None,
            based_on_version=artifact.version, diff_applied=success,
            conflict=True if (conflict and not success) else None,
            latest_version=artifact.version if (conflict and not success) else None,
            latest_code=(artifact.content or {}).get('code') if (conflict and not success) else None,
            error_message=None if success else str(error_text or 'Edit requires repair'),
            url=f"{settings.bow_config.base_url}/sessions/{report_id}?artifact={output.get('artifact_id')}" if success else None).model_dump()

    async def _edit_doc(self, input_data, db, user, organization, report, artifact) -> Dict[str, Any]:
        """Edit a document's markdown with the in-app edit_doc tool."""
        from app.ai.tools.implementations.edit_doc import EditDocTool
        from app.settings.config import settings

        report_id, parent_id, based_on = str(report.id), str(artifact.artifact_id), artifact.version

        def failed(message: str) -> Dict[str, Any]:
            return MCPEditArtifactOutput(
                report_id=report_id, artifact_id=parent_id, resource_artifact_id=parent_id,
                success=False, error_message=message,
            ).model_dump()

        has_markdown = bool((input_data.markdown or "").strip())
        rename_only = bool(input_data.title) and not (
            input_data.edits or input_data.edit_instruction or input_data.markdown is not None)
        if bool(input_data.edits) == has_markdown and not rename_only:
            return failed("For a document pass either edits (find/replace on its markdown, see get_artifact) "
                          "or markdown (the full new text), or only a new title. edit_instruction does not apply.")
        tool_input = {"doc_id": str(artifact.id), "title": input_data.title}
        if input_data.edits:
            if any(set(e) != {"find", "replace"} for e in input_data.edits):
                return failed("Each edit needs exactly 'find' and 'replace'.")
            tool_input["edits"] = input_data.edits
        else:
            tool_input["markdown"] = (artifact.content or {}).get("markdown") if rename_only else input_data.markdown

        tracking = await self._create_tracking_context(
            db, user, organization, report, self.name, {"title": input_data.title or artifact.title},
        )
        output: Dict[str, Any] = {}
        async for event in EditDocTool().run_stream(
            tool_input, {"db": db, "user": user, "organization": organization, "report": report},
        ):
            if event.type == "tool.end":
                output = event.payload.get("output") or {}
        success = output.get("success") is True
        error = None if success else str(output.get("error") or "The document could not be edited.")
        await self._finish_tracking(
            db, tracking, success=success, summary=error or f"Edited document (version {output.get('version')})",
            result_json={"artifact_id": output["doc_id"]} if success else None,
        )
        if not success:
            return failed(error)
        return MCPEditArtifactOutput(
            report_id=report_id, artifact_id=parent_id, resource_artifact_id=parent_id, success=True,
            version=output.get("version"), version_id=output.get("doc_id"), based_on_version=based_on,
            diff_applied=bool(output.get("diff_applied")),
            url=f"{settings.bow_config.base_url}/sessions/{report_id}?artifact={output.get('doc_id')}",
        ).model_dump()

    async def execute(
        self,
        args: Dict[str, Any],
        db: AsyncSession,
        user: User,
        organization: Organization,
    ) -> Dict[str, Any]:
        """Execute edit_artifact with diff-based editing."""

        input_data = MCPEditArtifactInput(**args)

        # Load report
        try:
            report = await self._load_report(db, input_data.report_id, user, organization)
        except Exception as e:
            return MCPEditArtifactOutput(
                report_id=input_data.report_id,
                success=False,
                error_message=f"Report not found: {str(e)}",
            ).model_dump()

        await self._authorize_artifact_authoring(db, user, organization, report)

        # Resolve the artifact (its stable id, or any of its version ids) to the
        # latest version of this conversation: an edit always builds on it.
        try:
            resolved = await resolve_artifact(
                db, input_data.artifact_id,
                organization_id=str(organization.id), report_id=str(report.id),
            )
        except Exception as e:
            return MCPEditArtifactOutput(
                report_id=input_data.report_id,
                success=False,
                error_message=f"Failed to load artifact: {str(e)}",
            ).model_dump()

        if not resolved:
            return MCPEditArtifactOutput(
                report_id=input_data.report_id,
                success=False,
                error_message=f"Artifact {input_data.artifact_id} not found.",
            ).model_dump()

        artifact = resolved.latest
        if (input_data.expected_latest_version is not None
                and input_data.expected_latest_version != artifact.version):
            return MCPEditArtifactOutput(
                report_id=str(report.id),
                **artifact_ref(artifact),
                resource_artifact_id=str(artifact.artifact_id),
                success=False,
                conflict=True,
                latest_version=artifact.version,
                latest_code=(artifact.content or {}).get("code"),
                latest_markdown=(artifact.content or {}).get("markdown") if artifact.mode == "doc" else None,
                error_message=(
                    f"The artifact is at version {artifact.version}, not "
                    f"{input_data.expected_latest_version}. Nothing was changed: build the edit on "
                    f"{'latest_markdown' if artifact.mode == 'doc' else 'latest_code'} and retry with expected_latest_version={artifact.version}."
                ),
            ).model_dump()
        rebased_note = (
            f"You named version {resolved.requested.version}; the edit was applied to the latest "
            f"version {artifact.version}, which keeps every earlier edit."
            if resolved.named_older_version else None
        )

        if artifact.mode == "doc":
            result = await self._edit_doc(input_data, db, user, organization, report, artifact)
            result["note"] = result.get("note") or rebased_note
            return result
        if input_data.markdown is not None:
            return MCPEditArtifactOutput(
                report_id=str(report.id), artifact_id=str(artifact.artifact_id), success=False,
                error_message="markdown is for documents. Pass edits or edit_instruction for this artifact.",
            ).model_dump()

        # Extract existing code and viz IDs
        content = artifact.content or {}
        existing_code = content.get("code", "")
        existing_viz_ids = content.get("visualization_ids", [])

        if not existing_code:
            return MCPEditArtifactOutput(
                report_id=input_data.report_id,
                artifact_id=str(artifact.artifact_id),
                success=False,
                error_message="Artifact has no code to edit.",
            ).model_dump()

        if input_data.edits is not None:
            result = await self._validated_edit(input_data, input_data.edits, db, user, organization, report, artifact)
            result['note'] = result.get('note') or rebased_note
            return result
        if not input_data.edit_instruction.strip():
            return MCPEditArtifactOutput(report_id=str(report.id),success=False,
                error_message='Supply edits or an edit instruction.').model_dump()

        # Create tracking context
        tracking = await self._create_tracking_context(
            db, user, organization, report, self.name, args
        )

        # Build rich context
        rich_ctx = await build_rich_context(
            db=db,
            user=user,
            organization=organization,
            report=report,
            prompt=input_data.edit_instruction,
            instruction_ids=input_data.instruction_ids,
        )

        if not rich_ctx.model:
            await self._finish_tracking(
                db, tracking, success=False,
                summary="No default LLM model configured for this organization."
            )
            return MCPEditArtifactOutput(
                report_id=str(report.id),
                artifact_id=str(artifact.artifact_id),
                success=False,
                error_message="No default LLM model configured for this organization.",
            ).model_dump()

        # Merge viz IDs
        # A miscopied id is matched to the visualization of this report it
        # nearly spells (see _viz_ids).
        from app.ai.tools.implementations._viz_ids import resolve_visualization_ids
        merged_viz_ids = list(existing_viz_ids)
        added = await resolve_visualization_ids(db, str(report.id), input_data.visualization_ids)
        for vid in added.ids:
            if vid not in merged_viz_ids:
                merged_viz_ids.append(vid)

        # Fetch visualizations
        visualizations: List[Dict[str, Any]] = []
        try:
            viz_result = await db.execute(
                select(Visualization)
                .options(
                    selectinload(Visualization.query).selectinload(Query.default_step),
                    selectinload(Visualization.query).selectinload(Query.steps),
                )
                .where(
                    Visualization.id.in_(merged_viz_ids),
                    # Caller-supplied ids may only pull from this report.
                    Visualization.report_id == str(report.id),
                )
                .execution_options(populate_existing=True)
            )
            fetched_vizs = {str(v.id): v for v in viz_result.scalars().all()}
        except Exception as e:
            # A DB error carries the caller-supplied ids as bound parameters.
            logger.error("Failed to fetch visualizations for edit_artifact MCP: %s", describe_for_log(e))
            fetched_vizs = {}

        for viz_id in merged_viz_ids:
            viz = fetched_vizs.get(viz_id)
            if not viz:
                continue

            step = None
            if viz.query and viz.query.default_step:
                step = viz.query.default_step
            elif viz.query and viz.query.steps:
                step = viz.query.steps[-1] if viz.query.steps else None

            if not step or step.status != "success":
                continue

            step_data = step.data if step else {}
            rows = (step_data.get("rows") or [])[:100] if step_data else []
            raw_columns = step_data.get("columns") or [] if step_data else []
            data_model = step.data_model if step else {}

            view_dict = viz.view or {}
            ventry = {
                "id": str(viz.id),
                "title": viz.title,
                "query_id": str(viz.query_id) if viz.query_id else None,
                "view": view_dict,
                "data_model_type": (view_dict.get("view") or {}).get("type") or view_dict.get("type"),
                "columns": raw_columns,
                **row_count_fields(step_data),
                "rows": rows,
                "dataModel": data_model or {},
            }
            visualizations.append(ventry)

        # Import shared tools
        from app.ai.tools.implementations.create_artifact import CreateArtifactTool
        from app.ai.tools.implementations.edit_artifact_legacy import EditArtifactTool, apply_search_replace_diff

        artifact_tool = CreateArtifactTool()
        edit_tool = EditArtifactTool()

        # Get privacy setting
        allow_llm_see_data = True
        try:
            allow_llm_see_data = rich_ctx.org_settings.get_config("allow_llm_see_data").value
        except Exception:
            allow_llm_see_data = True

        # Build viz profiles (truncated for edit)
        viz_profiles = [artifact_tool._build_viz_profile(v, allow_llm_see_data) for v in visualizations]
        for profile in viz_profiles:
            if "sample_rows" in profile:
                profile["sample_rows"] = profile["sample_rows"][:3]

        # Build edit prompt
        instructions_context = rich_ctx.instructions_text or ""
        prompt = edit_tool._build_edit_prompt(
            existing_code=existing_code,
            edit_prompt=input_data.edit_instruction,
            mode=artifact.mode,
            viz_profiles=viz_profiles,
            instructions_context=instructions_context,
            report_title=getattr(report, 'title', None),
        )
        # The static reference (sandbox docs, diff output format) moved to the
        # system prompt for the agent path; this sync MCP path sends a single
        # prompt, so prepend it here.
        if artifact.mode == "page":
            prompt = edit_tool._build_edit_system_prompt() + "\n\n" + prompt

        if content.get('sdk_version') == 1:
            from app.ai.agents.planner.artifact_sdk_reference import ARTIFACT_SDK_REFERENCE
            from app.services.artifact_resource_service import ArtifactResources
            import json
            resource_service = await ArtifactResources.open(db, str(artifact.artifact_id), user, str(organization.id))
            prompt += '\n\n' + ARTIFACT_SDK_REFERENCE + '\nExisting definitions:\n' + json.dumps(await resource_service.definitions())

        # LLM inference (non-streaming for MCP). Offloaded to a worker
        # thread because `LLM.inference` is sync and runs the pre-call
        # usage-limit check via `run_blocking`; that check raises if
        # called from inside a running event loop without `loop` set.
        llm = LLM(rich_ctx.model, usage_session_maker=async_session_maker)
        try:
            response = await asyncio.to_thread(
                llm.inference,
                prompt,
                usage_scope="mcp_edit_artifact",
                usage_scope_ref_id=str(report.id),
            )
        except Exception as e:
            # A provider error can quote the prompt, which carries the client's request.
            logger.error("LLM inference failed for edit_artifact MCP: %s", describe_for_log(e))
            await self._finish_tracking(
                db, tracking, success=False,
                summary=f"Code edit generation failed: {str(e)}"
            )
            return MCPEditArtifactOutput(
                report_id=str(report.id),
                artifact_id=str(artifact.artifact_id),
                success=False,
                error_message=f"Code edit generation failed: {str(e)}",
            ).model_dump()

        # Apply the diff
        new_code, diff_applied, num_blocks, _failure_details = apply_search_replace_diff(existing_code, response)

        if num_blocks == 0:
            # No diff blocks — try full rewrite fallback
            extracted = artifact_tool._extract_code(response, mode=artifact.mode)
            if extracted and extracted != response.strip():
                new_code = extracted
                diff_applied = False
            else:
                new_code = existing_code
                diff_applied = False
        elif not diff_applied:
            extracted = artifact_tool._extract_code(response, mode=artifact.mode)
            if extracted and extracted != response.strip():
                new_code = extracted

        if content.get('sdk_version') == 1:
            result = await self._validated_edit(input_data, [{'find': existing_code, 'replace': new_code}],
                db, user, organization, report, artifact)
            await self._finish_tracking(db, tracking, success=result['success'],
                summary='Artifact edit validated' if result['success'] else 'Artifact edit requires repair')
            result['note'] = result.get('note') or rebased_note
            return result

        if artifact.mode == "page":
            try:
                new_code, diagnostic = await parse_check_with_quote_repair(new_code)
            except ParseCheckUnavailable as exc:
                diagnostic = str(exc)
            if diagnostic:
                await self._finish_tracking(db, tracking, success=False, summary="Artifact JSX validation failed")
                return MCPEditArtifactOutput(
                    report_id=str(report.id), success=False, error_message=diagnostic,
                ).model_dump()

        # Create a NEW artifact record (preserves version history for frontend dropdown)
        new_title = input_data.title or artifact.title
        included_viz_ids = [v["id"] for v in visualizations]
        new_artifact = await new_version(
            db,
            artifact,
            user_id=str(user.id),
            title=new_title,
            content={**content, "code": new_code, "visualization_ids": included_viz_ids},
            generation_prompt=input_data.edit_instruction,
        )
        await db.commit()
        version_number = new_artifact.version

        # Finish tracking
        summary = f"Edited artifact '{new_title}' (v{version_number})"
        if diff_applied:
            summary += f" — applied {num_blocks} surgical edit(s)"
        else:
            summary += " — fell back to full rewrite"

        await self._finish_tracking(
            db, tracking, success=True,
            summary=summary,
            result_json={"artifact_id": str(new_artifact.id), "version": version_number},
            created_visualization_ids=included_viz_ids,
        )

        # Build URL
        from app.settings.config import settings
        base_url = settings.bow_config.base_url
        url = f"{base_url}/sessions/{report.id}?artifact={new_artifact.id}"

        return MCPEditArtifactOutput(
            report_id=str(report.id),
            **artifact_ref(new_artifact),
            based_on_version=artifact.version,
            resource_artifact_id=str(artifact.artifact_id),
            success=True,
            diff_applied=diff_applied,
            note=rebased_note,
            url=url,
        ).model_dump()
