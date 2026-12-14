"""edit_artifact — the mechanical (planner-authored) artifact edit path.

Phase-3 step 1 of docs/design/artifact-iteration-and-filtering.md: the planner
authors exact find/replace edits itself; this tool contains NO LLM. It applies
the ops atomically, runs the legacy codemod and the deterministic gates
(viz-reference + params-wiring contracts), render-validates once, and persists
a new version. Any failure rejects the whole edit with a structured error the
planner can correct in its own loop — the planner IS the repair loop here.
"""

import logging
from collections import Counter
from types import SimpleNamespace
from typing import Any, AsyncIterator, Dict, List, Optional, Type

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import lazyload

from app.services.artifact_payload import partial_data_used, partial_data_warning
from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas import (
    ToolEvent,
    ToolStartEvent,
    ToolProgressEvent,
    ToolEndEvent,
)
from app.ai.tools.schemas.edit_artifact import EditArtifactInput, EditArtifactOutput
from app.ai.tools.artifact_verification import with_automatic_artifact_check
from app.ai.tools.implementations._artifact_refs import (
    migrate_positional_viz_refs, viz_reference_errors, design_errors, chart_prop_errors, raw_chart_errors, focal_point_errors, viewer_name_errors, empty_panel_errors,
    file_reference_errors, bow_file_literal_ids, normalize_file_id,
)
from app.ai.tools.implementations._artifact_files import attachable_files, FileLookupFailed
from app.models.artifact import ArtifactVersion
from app.services.artifact_service import new_version

logger = logging.getLogger(__name__)

class EditArtifactTool(Tool):
    """Mechanical find/replace edits on a page or slides artifact — no inner LLM."""

    def __init__(self):
        from app.ai.tools.implementations.create_artifact import CreateArtifactTool
        self._create_tool = CreateArtifactTool()

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="edit_artifact",
            description=(
                "Apply exact find/replace edits YOU author to a page or slides artifact — mechanical, no second "
                "model, atomic. Use when the current artifact code is in your context (from read_artifact "
                "this turn, or a create/edit result) and the change is precise: text, labels, colors, "
                "classNames, values, deleting/adding a self-contained section. Each `find` must match the "
                "code exactly once. The tool enforces the viz-reference and params-wiring contracts and "
                "render-validates before persisting; on any failure NOTHING is applied and the error tells "
                "you exactly what to correct — fix the ops and call again. If the current code is not in your "
                "context, call read_artifact first. For a from-scratch redesign, author new source and call "
                "create_artifact with `code`. To show a file the artifact does not have yet (a new logo, for example), add its "
                "<BowFile id=\"...\" /> in the ops AND pass its id in `file_ids`; to stop showing one (a replaced logo), delete its <BowFile> and pass its id in `remove_file_ids`, so viewers can no longer open it, through this or any earlier version of the artifact. For slides, ops edit the python-pptx script; "
                "validation = the script executes and saves a deck."
            ),
            category="action",
            version="1.0.0",
            input_schema=EditArtifactInput.model_json_schema(),
            output_schema=EditArtifactOutput.model_json_schema(),
            max_retries=1,
            timeout_seconds=120,
            idempotent=False,
            required_permissions=[],
            is_active=True,
            tags=["artifact", "dashboard", "edit"],
            allowed_modes=["chat", "training"],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return EditArtifactInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return EditArtifactOutput

    def _fail(self, artifact, error_type: str, message: str, extra: Optional[Dict[str, Any]] = None) -> ToolEndEvent:
        obs: Dict[str, Any] = {
            "summary": f"edit_artifact rejected for '{getattr(artifact, 'title', None) or 'artifact'}': {message} The artifact was NOT modified.",
            "error": {"type": error_type, "message": message, **(extra or {})},
        }
        if artifact is not None:
            obs["artifact_id"] = str(artifact.id)
            obs["version"] = artifact.version
        return ToolEndEvent(
            type="tool.end",
            payload={
                "output": {
                    "success": False,
                    "artifact_id": str(artifact.id) if artifact is not None else "",
                    "error": message,
                },
                "observation": obs,
            },
        )

    @with_automatic_artifact_check
    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        data = EditArtifactInput(**tool_input)
        yield ToolStartEvent(type="tool.start", payload={"title": "Apply artifact edit"})

        db = runtime_ctx.get("db")
        report = runtime_ctx.get("report")
        user = runtime_ctx.get("user")

        # Not db.get(): read_report may have left a load_only-partial instance
        # of this row in the session's identity map, and get() would return it
        # as-is — first .content/.report_id access then lazy-loads and raises
        # MissingGreenlet under async. A real SELECT fills the missing columns.
        artifact = (await db.execute(
            select(ArtifactVersion)
            .options(lazyload("*"))
            .where(
                ArtifactVersion.id == str(data.artifact_id),
                ArtifactVersion.deleted_at.is_(None),
            )
        )).scalar_one_or_none()
        if artifact is None or (report is not None and str(artifact.report_id) != str(report.id)):
            yield self._fail(None, "not_found", f"Artifact {data.artifact_id} not found in this report.")
            return
        if artifact.mode not in ("page", "slides"):
            yield self._fail(artifact, "wrong_mode", f"edit_artifact supports page and slides artifacts (this one is '{artifact.mode}') — use edit_doc for documents.")
            return

        content = artifact.content or {}
        code = content.get("code", "") or ""
        existing_viz_ids = [str(v) for v in (content.get("visualization_ids") or [])]
        if not code.strip():
            yield self._fail(artifact, "no_code", "Artifact has no code to edit.")
            return

        # Legacy upgrade first (page only), so planner-authored finds written
        # against vizById-style code match, and the persisted version is
        # id-keyed. Slides scripts address the injected `visualizations` list —
        # no codemod applies.
        if artifact.mode == "page":
            code, migrations = migrate_positional_viz_refs(code, existing_viz_ids)
            if migrations:
                logger.info(f"edit_artifact: migrated {migrations} positional viz reference(s) for {artifact.id}")

        # Apply ops atomically: validate every op against the WORKING code in
        # order; the first failure rejects the whole batch.
        yield ToolProgressEvent(type="tool.progress", payload={"stage": "applying_edits", "ops": len(data.edits)})
        from app.ai.tools.implementations.edit_artifact_legacy import _find_closest_match

        # Ids the model miscopied are matched to the visualization they
        # nearly spell: new ones among this report's, removed ones among the
        # artifact's own. A new id that names nothing fails here, with the
        # ids that would work, instead of being saved as a dead reference.
        from app.ai.tools.implementations._viz_ids import (
            apply_id_corrections, correct_code_viz_refs, ensure_available, resolve_visualization_ids,
        )
        _report_id = str(artifact.report_id) if artifact.report_id else None
        added = await resolve_visualization_ids(db, _report_id, data.visualization_ids)
        dropped = await resolve_visualization_ids(
            db, _report_id, data.remove_visualization_ids, pool=existing_viz_ids,
        )
        if added.unresolved:
            problem = " ".join(added.unresolved_messages())
            yield self._fail(
                artifact, "visualization_not_found", problem,
                {
                    "visualization_ids": added.unresolved,
                    "available_visualizations": await ensure_available(db, _report_id, added),
                    "remediation": added.remediation(),
                },
            )
            return
        id_notes = added.correction_notes() + dropped.correction_notes()

        # Merge viz ids: (existing − removed) + new — same semantics as edit_artifact.
        removed = set(dropped.ids)
        merged_viz_ids = [v for v in existing_viz_ids if v not in removed]
        for vid in added.ids:
            if vid not in merged_viz_ids and vid not in removed:
                merged_viz_ids.append(vid)

        working = code
        for i, op in enumerate(data.edits):
            # New code carries the same miscopied id as the id list did.
            find, replace = op.find, apply_id_corrections(op.replace, added.corrections)
            # The agent may quote code it saw before the working copy was
            # migrated (older context still binding positionally), so run the
            # same codemod over the op. `find` describes the stored code →
            # the stored order; `replace` is new code that will run against
            # the SAVED order → the merged list.
            if artifact.mode == "page":
                find, _ = migrate_positional_viz_refs(find, existing_viz_ids)
                replace, _ = migrate_positional_viz_refs(replace, merged_viz_ids)
            occurrences = working.count(find)
            # The codemod judges strings/comments per line, so a `find` cut
            # from mid-line can be migrated where the full stored line was
            # not (or vice versa) — fall back to the agent's verbatim text.
            if occurrences == 0 and find != op.find and working.count(op.find) == 1:
                find, occurrences = op.find, 1
            if occurrences == 1:
                working = working.replace(find, replace, 1)
                continue
            if occurrences == 0:
                closest = _find_closest_match(find, working)
                hint = f" Closest match in current code:\n---\n{closest}\n---" if closest else ""
                yield self._fail(
                    artifact, "op_no_match",
                    f"Edit op {i + 1}/{len(data.edits)}: `find` text not found in the current code (match is exact, whitespace included).{hint}",
                    {"op_index": i, "closest_match": closest},
                )
            else:
                yield self._fail(
                    artifact, "op_ambiguous",
                    f"Edit op {i + 1}/{len(data.edits)}: `find` text occurs {occurrences} times — extend it with surrounding context until unique.",
                    {"op_index": i, "occurrences": occurrences},
                )
            return
        new_code = working
        if artifact.mode == "page":
            # The id list can be right while the new code carries the slip.
            new_code = correct_code_viz_refs(new_code, merged_viz_ids)
            # Deterministic repairs (module statements, names wrongly taken
            # from React): each removes something that cannot work in the
            # page runtime, so working code is left byte-for-byte.
            from app.ai.tools.implementations._artifact_refs import normalize_page_code
            new_code, _repair_notes = normalize_page_code(
                new_code, ui_version=content.get("ui_version"), previous_code=code,
            )
            id_notes.extend(_repair_notes)

        # Embedded files: existing, minus removals, plus new. Ids are compared
        # normalised. Every requested id must resolve; the same answer for
        # missing, forbidden and wrong-type ids reveals nothing about files
        # this user can't see.
        merged_files: List[Dict[str, Any]] = [f for f in content.get("files") or [] if isinstance(f, dict)]
        previously_attached = {str(f.get("id")) for f in merged_files}
        removed_file_ids = {normalize_file_id(f) for f in data.remove_file_ids or [] if str(f or "").strip()}
        if removed_file_ids:
            merged_files = [f for f in merged_files if normalize_file_id(f.get("id")) not in removed_file_ids]
        attached_ids = {normalize_file_id(f.get("id")) for f in merged_files}
        requested_file_ids = [
            fid for fid in dict.fromkeys(normalize_file_id(f) for f in data.file_ids or [] if str(f or "").strip())
            if fid not in attached_ids
        ]
        if requested_file_ids:
            try:
                attachable = await attachable_files(
                    db, user=user, report=report, organization=runtime_ctx.get("organization"), file_ids=requested_file_ids,
                )
            except FileLookupFailed:
                yield self._fail(
                    artifact, "file_lookup_failed",
                    "Could not look up the requested files (a temporary error). Nothing was applied.",
                    {"file_ids": requested_file_ids, "remediation": "Call edit_artifact again with the same arguments."},
                )
                return
            refused = [fid for fid in requested_file_ids if fid not in attachable]
            if refused:
                yield self._fail(
                    artifact, "file_not_attachable",
                    f"Cannot attach file {refused[0]}: it does not exist, you cannot access it, or it is not an image or PDF.",
                    {"file_ids": refused, "remediation": "Pass only ids of images or PDFs from the conversation's files."},
                )
                return
            merged_files.extend(attachable[fid] for fid in requested_file_ids)
            attached_ids.update(requested_file_ids)

        # A <BowFile> for a file that isn't attached renders "File not found"
        # while the render check still passes. References that were already
        # broken before this edit are left alone, so an unrelated edit isn't
        # blocked by them; a file removed in this edit must lose its tag too.
        if artifact.mode == "page":
            already_broken = bow_file_literal_ids(code) - previously_attached
            file_errors = file_reference_errors(new_code, {"files": merged_files}, ignore_ids=already_broken)
            if file_errors:
                unattached = sorted(bow_file_literal_ids(new_code) - {str(f.get("id")) for f in merged_files} - already_broken)
                removed_but_shown = [fid for fid in unattached if normalize_file_id(fid) in removed_file_ids]
                yield self._fail(
                    artifact, "file_not_attached", file_errors[0],
                    {"file_ids": unattached, "remediation": (
                        "Delete the <BowFile> tags for the files you are removing."
                        if removed_but_shown else
                        "Call edit_artifact again with the same edits and this id in `file_ids`."
                    )},
                )
                return

        # Validation payload straight from the shared payload builder, against
        # the MERGED viz set; enrich with declared params for the wiring gate.
        yield ToolProgressEvent(type="tool.progress", payload={"stage": "validating"})
        from app.services.artifact_payload import collect_artifact_payload
        shim = SimpleNamespace(
            report_id=artifact.report_id,
            content={
                "visualization_ids": merged_viz_ids,
                "files": merged_files,
                "runtime_version": content.get("runtime_version"),
                "ui_version": content.get("ui_version"),
            },
        )
        artifact_data = await collect_artifact_payload(db, shim)
        if artifact_data is None:
            yield self._fail(artifact, "no_report", "The artifact's report no longer exists.")
            return
        if content.get('sdk_version') == 1:
            from app.models.artifact_resource import ArtifactResource
            definitions = (await db.execute(select(ArtifactResource.definition).where(
                ArtifactResource.artifact_id == artifact.artifact_id,
                ArtifactResource.deleted_at.is_(None)))).scalars()
            artifact_data['_fixture_resources'] = [
                {k: d[k] for k in ('name', 'kind', 'fields')} for d in definitions
            ]

        # collect_artifact_payload mirrors the live client and appends the
        # report's OTHER visualizations as stragglers after the listed ones.
        # The contracts apply to the artifact's own viz set only — gate and
        # validate against exactly merged_viz_ids.
        _wanted = set(merged_viz_ids)
        artifact_data["visualizations"] = [
            v for v in (artifact_data.get("visualizations") or []) if str(v.get("id")) in _wanted
        ]
        try:
            from app.models.query import Query
            for ventry in artifact_data.get("visualizations") or []:
                qid = ventry.get("query_id")
                q = await db.get(Query, qid) if qid else None
                ventry["parameters"] = list(getattr(q, "parameters", None) or []) if q else []
        except Exception:
            pass

        screenshot_b64: Optional[str] = None
        render_errors: List[str] = []
        known_charts: List[str] = []
        _pptx_tmp = None

        if artifact.mode == "slides":
            # Mechanical validation for slides: the edited script must execute
            # and save a deck. No LLM repair — planner fixes and retries.
            import tempfile as _tempfile
            from pathlib import Path as _Path
            from app.ai.tools.implementations._artifact_images import load_image_bytes
            _pptx_tmp = _Path(_tempfile.mkstemp(suffix=".pptx")[1])
            _pptx_tmp.unlink(missing_ok=True)
            report_data = {
                "id": str(report.id) if report else None,
                "title": getattr(report, "title", None) if report else None,
                "theme": getattr(report, "theme", None) if report else None,
            }
            _pptx_res = None
            async for _item in self._create_tool._execute_and_repair_pptx(
                new_code,
                artifact_data.get("visualizations") or [],
                report_data,
                _pptx_tmp,
                await load_image_bytes(db, merged_files),
                runtime_ctx,
                max_repairs=0,
            ):
                if isinstance(_item, dict):
                    _pptx_res = _item
                else:
                    yield _item
            if not _pptx_res or not _pptx_res.get("ok"):
                yield self._fail(
                    artifact, "pptx_execution_failed",
                    f"The edited slides script fails to execute: {(_pptx_res or {}).get('error') or 'unknown error'}",
                    {"remediation": "Fix the ops so the python-pptx script runs (it must call prs.save(_pptx_output_path)) and call edit_artifact again."},
                )
                return
        else:
            from app.ai.tools.implementations._artifact_parse import ParseCheckUnavailable, parse_check_with_quote_repair
            try:
                new_code, _parse_err = await parse_check_with_quote_repair(new_code)
            except ParseCheckUnavailable as exc:
                yield self._fail(artifact, "validation_unavailable", str(exc),
                                 {"remediation": "Restore the server JSX compiler and retry the edit."})
                return
            if _parse_err is not None:
                yield self._fail(
                    artifact, "parse_error",
                    f"The edited code has a syntax error: {_parse_err}",
                    {"remediation": "Fix the ops so the resulting code parses (check the exact line/col above) and call edit_artifact again. Nothing was applied."},
                )
                return

            # Deterministic gates — hard, no repair (the planner corrects and retries).
            gate_errors: List[str] = viz_reference_errors(new_code, artifact_data)
            gate_errors += self._create_tool.params_wiring_errors(new_code, artifact_data, previous_code=code, previous_visualization_ids=existing_viz_ids)
            gate_errors += design_errors(new_code, artifact_data)
            gate_errors += chart_prop_errors(new_code, artifact_data, previous_code=code)
            gate_errors += raw_chart_errors(new_code, artifact_data, previous_code=code)
            gate_errors += empty_panel_errors(new_code, artifact_data, previous_code=code)
            gate_errors += viewer_name_errors(new_code, artifact_data, previous_code=code)
            _hc = runtime_ctx.get("head_completion")
            gate_errors += focal_point_errors(new_code, artifact_data, previous_code=code, once_key=str(getattr(_hc, "id", "") or "") or None)
            if gate_errors:
                yield self._fail(
                    artifact, "contract_errors",
                    f"{len(gate_errors)} contract error(s); first: {gate_errors[0]}",
                    {"errors": gate_errors, "remediation": "Correct the ops to resolve each error and call edit_artifact again."},
                )
                return

            # One render validation pass — no in-tool repair.
            try:
                html = self._create_tool._build_thumbnail_html(artifact_data, new_code, mode="page")
                screenshot_b64, render_errors = await self._create_tool._take_preview_screenshot(html)
                # Charts the page already got wrong don't block this edit (they
                # stay in render_errors, reported as a note); the ones it breaks
                # do (no in-tool repair here: the planner fixes them).
                chart_cache: Dict[str, Any] = {}
                gating, known_charts = await self._create_tool._split_known_chart_errors(
                    render_errors, artifact_data, code, chart_cache, previous_render_errors=artifact.render_errors)
                fatal = self._create_tool.fatal_render_errors(gating)
                if fatal:
                    from app.ai.tools.implementations._artifact_refs import render_error_hint
                    _fix_hint = render_error_hint(fatal[0])
                    _maybe_old = (fatal == self._create_tool.chart_render_errors(fatal)
                                  and chart_cache.get("baseline", Counter()) is None)
                    yield self._fail(
                        artifact, "render_failed",
                        f"The edited code fails to render: {fatal[0]}"
                        + (self._create_tool.CHART_BASELINE_MISSING_NOTE if _maybe_old else ""),
                        {"render_errors": render_errors,
                         # In render_errors too, but not why the edit failed.
                         **({"known_chart_errors": known_charts} if known_charts else {}),
                         "remediation": (
                            (f"{_fix_hint} " if _fix_hint else "")
                            + "Fix the ops to resolve the render error and retry.")},
                    )
                    return
            except Exception as e:
                logger.error(f"edit_artifact: render check unavailable, saving WITHOUT a render check: {e}")

        # Persist as the next version (stored rows are never rewritten).
        yield ToolProgressEvent(type="tool.progress", payload={"stage": "saving_artifact"})
        ops_summary = "; ".join(
            (op.find[:60].replace("\n", " ") + " → " + op.replace[:60].replace("\n", " ")) for op in data.edits[:5]
        )
        prev_spec = artifact.generation_prompt or ""
        new_content: Dict[str, Any] = {"code": new_code, "visualization_ids": merged_viz_ids}
        if merged_files:
            new_content["files"] = merged_files
        # Files this edit detached. The access checks treat a file as revoked
        # for this artifact (every version, not just this one) once a version
        # detaches it, until a later version attaches it again.
        detached_now = sorted(fid for fid in removed_file_ids if fid in {normalize_file_id(i) for i in previously_attached})
        if detached_now:
            new_content["detached_file_ids"] = detached_now
        # The runtime generation travels with the row: a legacy artifact stays
        # legacy across edits (its code was written for that look); a themed
        # one stays themed.
        for key in ("runtime_version", "ui_version"):
            if key in content:
                new_content[key] = content[key]
        if 'sdk_version' in content:
            from app.services.artifact_resource_service import code_requirements
            new_content['sdk_version'] = content['sdk_version']
            # Recomputed, not copied: an edit may start using a resource added
            # since the last build, and publication must check that one too.
            new_content['resource_requirements'] = await code_requirements(
                db, artifact.artifact_id, new_code, content.get('resource_requirements'))
        if data.expected_latest_version is not None:
            from app.models.artifact import Artifact
            from sqlalchemy import update, func
            from datetime import datetime
            await db.execute(update(Artifact).where(Artifact.id == artifact.artifact_id).values(updated_at=datetime.utcnow()))
            latest = await latest_version_in_conversation(db, artifact)
            # The version the user has open in the editor is a deliberate
            # starting point (collab01): building on it is not a conflict.
            head = runtime_ctx.get("head_completion")
            head_prompt = (getattr(head, "prompt", None) or {}) if head is not None else {}
            chosen = isinstance(head_prompt, dict) and str(head_prompt.get("artifact_version_id") or "") == str(artifact.id)
            if chosen and data.expected_latest_version == artifact.version:
                latest = artifact.version
            if latest != data.expected_latest_version:
                yield self._fail(artifact, 'version_conflict', 'A newer UI version exists. Read it before editing.', {'latest_version': latest})
                return
        new_artifact = await new_version(
            db,
            artifact,
            user_id=str(user.id) if user else None,
            title=data.title or None,
            content=new_content,
        )
        # The accumulated spec names the version that was actually minted —
        # the factory owns the number, so it is read back, never predicted.
        version_number = new_artifact.version
        new_artifact.generation_prompt = (
            f"{prev_spec}\n+ Edit (v{version_number}): [mechanical] {ops_summary}".strip()
        )
        if screenshot_b64 or render_errors:
            new_artifact.screenshot_base64 = screenshot_b64
            new_artifact.render_errors = self._create_tool.stored_render_errors(render_errors) or None
        db.add(new_artifact)
        await db.commit()

        # Slides: move the validated deck under the new version's id and
        # render previews (a preview failure only costs the preview).
        if artifact.mode == "slides" and _pptx_tmp is not None:
            import shutil as _shutil
            from pathlib import Path as _Path
            uploads_dir = _Path(__file__).parent.parent.parent.parent.parent / "uploads" / "pptx"
            uploads_dir.mkdir(parents=True, exist_ok=True)
            out_path = uploads_dir / f"{new_artifact.id}.pptx"
            _shutil.move(str(_pptx_tmp), str(out_path))
            from app.services import storage
            await storage.apersist(out_path)
            new_artifact.pptx_path = str(out_path)
            try:
                from app.ai.code_execution.pptx_executor import PptxPreviewService
                PptxPreviewService(logger=logger).generate_previews(
                    pptx_path=out_path, artifact_id=str(new_artifact.id)
                )
            except Exception as e:
                logger.warning(f"edit_artifact: preview generation failed (deck still downloadable): {e}")
            db.add(new_artifact)
            await db.commit()
            await db.refresh(new_artifact)

        from app.ai.tools.implementations._sandbox_context import ANON_PREVIEW_NOTE, STATIC_PREVIEW_NOTE
        review_images = {}
        allow_screenshot = True
        settings = runtime_ctx.get("settings")
        if settings is not None:
            try:
                allow_screenshot = settings.get_config("allow_llm_see_data").value
            except Exception:
                pass
        if screenshot_b64 and allow_screenshot and getattr(runtime_ctx.get("model"), "supports_vision", False):
            review_images["images"] = [{"data": screenshot_b64, "media_type": "image/png", "source_type": "base64"}]
            review_images["preview_note"] = ANON_PREVIEW_NOTE + " " + STATIC_PREVIEW_NOTE

        from app.ai.tools.artifact_verification import build_artifact_verification_hint
        from app.services.artifact_verification_policy import artifact_verification_available
        verification_hint = build_artifact_verification_hint(
            artifact_id=str(new_artifact.id), version=new_artifact.version,
            mode=new_artifact.mode, code=new_code, previous_code=code,
            parameters=[p for v in artifact_data.get("visualizations", []) for p in v.get("parameters", []) or []],
            available=await artifact_verification_available(runtime_ctx, str(new_artifact.id)),
        )

        # An edit can add a cut dataset, so the planner hears about it here too.
        partial_data = partial_data_used(artifact_data.get("visualizations", []), new_code) if artifact.mode == "page" else []

        # False when a page was saved without being rendered (no usable
        # browser on this server): the chat card and the model are told.
        render_checked = bool(screenshot_b64) if artifact.mode == "page" else None
        yield ToolEndEvent(
            type="tool.end",
            payload={
                "output": {
                    "success": True,
                    "verification_hint": verification_hint,
                    "artifact_id": str(new_artifact.id),
                    "resource_artifact_id": str(new_artifact.artifact_id),
                    "title": new_artifact.title,
                    "mode": new_artifact.mode,
                    "version": new_artifact.version,
                    "applied_ops": len(data.edits),
                    # Mechanical ops are surgical by definition — lets the UI
                    # card show the same Diff badge as historical edits.
                    "diff_applied": True,
                    "code": new_code,
                    **({"render_checked": render_checked} if render_checked is not None else {}),
                },
                "observation": {
                    **review_images,
                    "verification_hint": verification_hint,
                    "summary": (
                        f"Applied {len(data.edits)} mechanical edit(s) to artifact '{new_artifact.title}' — now v{version_number}. "
                        "Contracts verified. "
                        + ("Render validated. " if render_checked is not False else self._create_tool.RENDER_UNCHECKED_NOTE.strip() + " ")
                        + (self._create_tool.known_chart_errors_note(known_charts) + " " if known_charts else "")
                        + "".join(e + " " for e in render_errors if e.startswith("[ui-layout] "))
                        + partial_data_warning(partial_data)
                        + ("Review the attached static screenshot within the visual-refinement budget; it cannot certify interactions." if review_images else "")
                    ),
                    "artifact_id": str(new_artifact.id),
                    "resource_artifact_id": str(new_artifact.artifact_id),
                    "mode": new_artifact.mode,
                    "version": new_artifact.version,
                    "diff_applied": True,
                    "applied_ops": len(data.edits),
                    **({"render_checked": False} if render_checked is False else {}),
                    **({"known_chart_errors": known_charts} if known_charts else {}),
                    **({"warnings": id_notes} if id_notes else {}),
                },
            },
        )


# Shared legacy helpers re-exported for compat (tests, MCP wrapper).
from app.ai.tools.implementations.edit_artifact_legacy import (  # noqa: E402,F401
    apply_search_replace_diff,
    build_pinned_decisions,
    _find_closest_match as _find_closest_match_legacy,
)


async def latest_version_in_conversation(db, version) -> int | None:
    """The newest version number this conversation made of `version`'s
    dashboard -- the guard's "newer than what you read". Other editors'
    conversations (collab01) add versions of the same dashboard that this
    one never read and does not build on; they are not a conflict."""
    from sqlalchemy import func, select

    return await db.scalar(select(func.max(ArtifactVersion.version)).where(
        ArtifactVersion.artifact_id == version.artifact_id,
        ArtifactVersion.report_id == version.report_id))
