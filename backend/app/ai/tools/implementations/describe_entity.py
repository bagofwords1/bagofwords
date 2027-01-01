"""
describe_entity tool - Describe and optionally materialize a catalog entity.

Two orthogonal flags:
- should_create: Create a tracked step/visualization from the entity
- should_rerun: Re-execute the entity's code instead of using cached data
"""

from typing import AsyncIterator, Dict, Any, Type, Optional, List

from pydantic import BaseModel
from sqlalchemy import select

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas import (
    ToolEvent,
    ToolStartEvent,
    ToolProgressEvent,
    ToolEndEvent,
)
from app.ai.tools.schemas.describe_entity import DescribeEntityInput, DescribeEntityOutput
from app.schemas.view_schema import AxisOptions
from app.core.entity_scope import offered_clause
from app.models.entity import Entity


def _utc_text(when) -> str:
    """A stored (naive UTC) time as the planner reads it."""
    return when.strftime("%Y-%m-%d %H:%M UTC") if when is not None else "an unknown time"


def _llm_may_see_data(organization_settings) -> bool:
    """The organization's allow_llm_see_data. Settings that cannot be read
    hide the data: the setting exists to keep rows and code from the LLM."""
    if not organization_settings:
        return True
    try:
        cfg = organization_settings.get_config("allow_llm_see_data")
        return bool(cfg.value) if cfg is not None else True
    except Exception:
        return False


# How many same-named entities are listed back when a name fits several.
MAX_AMBIGUOUS = 8


class DescribeEntityTool(Tool):
    """Tool to describe a catalog entity and optionally create a visualization from it."""

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="describe_entity",
            description=(
                "Load a saved query (catalog entity) by name or ID — no code generation.\n\n"
                "**Research mode** (default): Returns SQL code, columns, and sample data. "
                "Use for research, investigation, understanding how something was built, "
                "or as a reference before writing similar code.\n\n"
                "**Create mode** (should_create=True): Materializes the entity as a tracked "
                "query + visualization in this report. Use when the user wants an existing "
                "entity displayed or refreshed rather than something new built.\n\n"
                "**Parameters**: when the entity lists <parameters> in <entities>, pass the "
                "values the user asked for in `params` ({name: value}); the saved code runs "
                "with them and the result keeps those controls for the viewer. Omitted "
                "parameters use their defaults.\n\n"
                "Prefer this over create_data whenever a published entity already answers the "
                "ask as-is or with different parameter values — it skips code generation "
                "entirely. Use create_data (with load_entity) only when the entity's rows must "
                "be transformed or combined with other data."
            ),
            category="research",
            version="1.0.0",
            input_schema=DescribeEntityInput.model_json_schema(),
            output_schema=DescribeEntityOutput.model_json_schema(),
            max_retries=0,
            timeout_seconds=60,
            idempotent=True,
            is_active=True,
            required_permissions=[],
            tags=["entity", "catalog", "research", "reuse", "template"],
            observation_policy="on_trigger",
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return DescribeEntityInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return DescribeEntityOutput

    async def _find_entities(self, db, organization_id: str, name_or_id: str, viewer_id: Optional[str] = None,
                             attached_ids: Optional[set] = None) -> List[Entity]:
        """Find the entity by ID, slug or title: one entity, none, or the
        several the name fits equally well.

        A title is not unique: two agents can each have an "Invoices list".
        Entities of the agents attached to this conversation (`attached_ids`,
        data source ids) win over the rest of the organization; when several
        still match, all of them are returned for the caller to list, never
        one picked arbitrarily.
        """
        from sqlalchemy.orm import lazyload, load_only, selectinload

        from app.models.data_source import DataSource

        attached = {str(i) for i in (attached_ids or ())}

        async def rows_for(conditions, limit: int) -> List[Entity]:
            result = await db.execute(
                select(Entity)
                .options(selectinload(Entity.data_sources))
                .where(
                    *conditions,
                    Entity.organization_id == organization_id,
                    offered_clause(Entity, viewer_id),
                    Entity.deleted_at == None,
                )
                .order_by(Entity.updated_at.desc(), Entity.id)
                .limit(limit)
            )
            return list(result.scalars().all())

        async def matching(*conditions, limit: int = MAX_AMBIGUOUS + 1) -> List[Entity]:
            # The conversation's own agents are asked first, in the query: a
            # preference applied to the newest few rows would miss an entity
            # of this conversation that is older than its namesakes.
            if attached:
                here = await rows_for(
                    (*conditions, Entity.data_sources.any(DataSource.id.in_(attached))), limit)
                if here:
                    return here
            return await rows_for(conditions, limit)

        from app.services.entity_former_names import find_by_former_name, named, on_agents, usable_by

        async def called(*where) -> List[Entity]:
            """The entities of that slug or title. Among several, one the
            viewer may not use is no choice, and is not named to them."""
            found = list((await db.execute(
                select(Entity)
                .options(lazyload("*"), load_only(Entity.id), selectinload(Entity.data_sources))
                .where(named(name_or_id), *where, Entity.organization_id == organization_id,
                       offered_clause(Entity, viewer_id), Entity.deleted_at == None)
                .order_by(Entity.updated_at.desc(), Entity.id)
            )).scalars().all())
            if len(found) > 1:
                found = await usable_by(db, organization_id, viewer_id, found) or found[:1]
            ids = [str(e.id) for e in found[:MAX_AMBIGUOUS + 1]]
            return await rows_for((Entity.id.in_(ids),), len(ids)) if ids else []

        # A name given exactly (id, slug, title) that fits several entities is
        # reported as ambiguous: any of them could be the one meant. Slug and
        # title are one question: "Revenue" is also the slug of another
        # agent's "Revenue", which must not win over this conversation's.
        rows = await matching(Entity.id == name_or_id)
        if rows:
            return rows
        if attached:
            # As load_entity reads it: a name an entity of this conversation
            # used to have, before a namesake elsewhere.
            rows = await called(on_agents(attached))
            if not rows:
                former = await find_by_former_name(db, str(organization_id), name_or_id, where=(on_agents(attached),))
                rows = await rows_for((Entity.id == str(former.id),), 1) if former is not None else []
            if rows:
                return rows
        rows = await called()
        if rows:
            return rows

        # A name the saved query used to have: load_entity still reads it by
        # that name, so describing it by that name finds it too (with the
        # same visibility rules, through its id).
        renamed = await find_by_former_name(db, str(organization_id), name_or_id)
        if renamed is not None:
            rows = await matching(Entity.id == str(renamed.id))
            if rows:
                return rows

        # A loose name is a search, not a reference: the best match is
        # returned (title before slug before description), as before, rather
        # than a failure for every word that several descriptions mention.
        like_pattern = f"%{name_or_id}%"
        for column in (Entity.title, Entity.slug, Entity.description):
            rows = await matching(column.ilike(like_pattern), limit=1)
            if rows:
                return rows
        return []

    async def _check_user_access(self, db, entity: Entity, user) -> tuple[bool, str]:
        """Check if user has access to all data sources attached to the entity.
        
        Returns:
            (has_access: bool, error_message: str)
        """
        if not user:
            return False, "No user context available"

        if not entity.data_sources:
            # No data sources attached - access granted
            return True, ""

        from app.core.permission_resolver import user_can_access_data_source

        inaccessible_ds: List[str] = []
        org_id = str(entity.organization_id)
        for ds in entity.data_sources:
            if not await user_can_access_data_source(db, str(user.id), org_id, ds):
                inaccessible_ds.append(ds.name or str(ds.id))

        if inaccessible_ds:
            return False, f"Access denied: no permission for data source(s): {', '.join(inaccessible_ds)}"

        return True, ""

    def _build_data_profile(
        self,
        data: Dict[str, Any],
        allow_llm_see_data: bool,
    ) -> Dict[str, Any]:
        """Build a data profile from entity data (similar to create_data's _build_viz_profile)."""
        if not data or not isinstance(data, dict):
            return {"row_count": 0, "column_count": 0, "columns": []}

        info = data.get("info", {}) if isinstance(data, dict) else {}
        column_info = info.get("column_info") or {}
        rows = data.get("rows", [])
        columns = data.get("columns", [])

        cols: List[Dict[str, Any]] = []
        for name, meta in (column_info.items() if isinstance(column_info, dict) else []):
            cols.append({
                "name": name,
                "dtype": meta.get("dtype"),
                "non_null_count": meta.get("non_null_count"),
                "unique_count": meta.get("unique_count"),
                "null_count": meta.get("null_count"),
                "min": meta.get("min"),
                "max": meta.get("max"),
            })

        # If column_info is empty but we have columns list, build from that
        if not cols and columns:
            for col in columns:
                col_name = col.get("field") if isinstance(col, dict) else str(col)
                cols.append({"name": col_name, "dtype": None})

        profile: Dict[str, Any] = {
            "row_count": info.get("total_rows") or len(rows),
            "column_count": info.get("total_columns") or len(cols),
            "columns": cols,
        }

        if allow_llm_see_data:
            # Add sample rows for better context
            profile["head_rows"] = rows[:5] if rows else []

        return profile

    async def run_stream(
        self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]
    ) -> AsyncIterator[ToolEvent]:
        data = DescribeEntityInput(**tool_input)

        yield ToolStartEvent(type="tool.start", payload={"name_or_id": data.name_or_id})
        yield ToolProgressEvent(type="tool.progress", payload={"stage": "finding_entity"})

        # Get context
        context_hub = runtime_ctx.get("context_hub")
        db = context_hub.db if context_hub else runtime_ctx.get("db")
        organization = context_hub.organization if context_hub else runtime_ctx.get("organization")
        organization_settings = runtime_ctx.get("settings")

        if not db or not organization:
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": DescribeEntityOutput(
                        success=False,
                        errors=["Missing database or organization context"],
                    ).model_dump(),
                    "observation": {
                        "summary": "Failed to describe entity: missing context",
                        "error": {"type": "context_error", "message": "Missing db or organization"},
                    },
                },
            )
            return

        # Find the entity
        _viewer = context_hub.user if context_hub else runtime_ctx.get("user")
        attached_ids = {str(ds.id) for ds in (getattr(context_hub, "data_sources", None) or [])}
        matches = await self._find_entities(
            db, str(organization.id), data.name_or_id, getattr(_viewer, "id", None), attached_ids)

        if len(matches) > 1:
            # Several entities carry this name: say which, so the next call
            # names one by id instead of this one failing or guessing.
            shown = matches[:MAX_AMBIGUOUS]
            options = [
                {"id": str(e.id), "title": e.title,
                 "agents": [ds.name for ds in (e.data_sources or []) if ds.name]}
                for e in shown
            ]
            listing = "; ".join(
                f"{o['title']} (id={o['id']}" + (f", agent: {', '.join(o['agents'])}" if o["agents"] else "") + ")"
                for o in options)
            more = " (more exist; use a more specific name)" if len(matches) > MAX_AMBIGUOUS else ""
            message = (f"{len(shown)} entities match '{data.name_or_id}'{more}. "
                       f"Call describe_entity again with the id of the one you mean: {listing}")
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": DescribeEntityOutput(success=False, errors=[message]).model_dump(),
                    "observation": {
                        "summary": message,
                        "error": {"type": "ambiguous", "message": message, "matches": options},
                    },
                },
            )
            return

        entity = matches[0] if matches else None

        if not entity:
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": DescribeEntityOutput(
                        success=False,
                        errors=[f"Entity not found: {data.name_or_id}"],
                    ).model_dump(),
                    "observation": {
                        "summary": f"Entity not found: {data.name_or_id}",
                        "error": {"type": "not_found", "message": f"No entity matching '{data.name_or_id}'"},
                    },
                },
            )
            return

        yield ToolProgressEvent(
            type="tool.progress",
            payload={"stage": "entity_found", "entity_id": str(entity.id), "title": entity.title, "timing": False},
        )

        # Check user access to entity's data sources
        yield ToolProgressEvent(type="tool.progress", payload={"stage": "checking_access"})
        user = context_hub.user if context_hub else runtime_ctx.get("user")
        has_access, access_error = await self._check_user_access(db, entity, user)

        if not has_access:
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": DescribeEntityOutput(
                        success=False,
                        entity_id=str(entity.id),
                        title=entity.title,
                        errors=[access_error],
                    ).model_dump(),
                    "observation": {
                        "summary": f"Access denied to entity '{entity.title}'",
                        "error": {"type": "access_denied", "message": access_error},
                    },
                },
            )
            return

        # Determine data source: cached or re-executed. The cached snapshot is
        # resolved through the viewer-data policy: on a user-scoped
        # (user_required/RLS) source it is the OWNER's row slice — any other
        # reader gets no cached rows and the tool re-executes under THEIR
        # credentials instead.
        from app.services.viewer_data_policy import entity_data_withheld, entity_has_company_policy
        snapshot_withheld = await entity_data_withheld(db, entity, user)
        entity_data = {} if snapshot_withheld else (entity.data or {})
        execution_log = None
        errors: List[str] = []
        declared_params = list(getattr(entity, "parameters", None) or []) or None
        # The values the served rows were produced with: the shared
        # snapshot's own record until a run below replaces it.
        applied_params = dict(getattr(entity, "applied_params", None) or {}) or None
        # When the served rows were produced, and whether they were reused.
        data_as_of = getattr(entity, "last_refreshed_at", None)
        from_cache = False
        request_values = dict(data.params or {})
        # What the output and the observation report about the entity.
        allow_llm_see_data = _llm_may_see_data(organization_settings)
        from app.services.protected_entity_read import display_code, public_parameter_specs
        described = {
            "entity_id": str(entity.id), "entity_type": entity.type, "title": entity.title,
            "description": entity.description, "code": await display_code(db, entity, user),
            "agent_ids": [str(ds.id) for ds in entity.data_sources or []],
        }

        if snapshot_withheld and await entity_has_company_policy(db, entity):
            declared_params = public_parameter_specs(declared_params) or None
            applied_params = None

        # A live saved query (app.services.entity_live) is run on every read
        # — reused only within its max age — never served from the snapshot.
        # One that never ran has none to serve and is run too.
        from app.services.entity_live import runs_on_read
        live = runs_on_read(entity)

        if request_values or data.should_rerun or snapshot_withheld or live:
            # Viewer-mode run of the SAVED code: defaults <- the requested
            # values <- this user's identity bindings, cached per (entity,
            # user, values). No code generation anywhere on this path; a
            # repeat with the same values is served from the cache.
            yield ToolProgressEvent(type="tool.progress", payload={"stage": "code_execution"})
            snapshot = entity_data
            from app.services.entity_service import CallerTransactionLost, EntityService
            try:
                if not (entity.code or "").strip():
                    errors.append("Entity has no code to execute")
                else:
                    run = await EntityService().run_entity_for_user(
                        db, entity, organization, user, request_values,
                        force_refresh=bool(data.should_rerun),
                    )
                    entity_data = run["data"] or {}
                    applied_params = dict(run["applied_params"] or {}) or None
                    data_as_of, from_cache = run.get("ran_at"), bool(run.get("cached"))
                    execution_log = (
                        "served from the per-user cache" if run.get("cached")
                        else "executed the entity's saved code"
                    )
            except CallerTransactionLost:
                # The agent's own writes are gone with its transaction: it
                # cannot go on as if only this run had failed.
                raise
            except Exception as e:
                errors.append(f"Code execution failed: {str(e)}")
                # Fall back to cached data — but never to a snapshot the
                # policy withholds from this reader, never to a snapshot
                # that answers different parameter values than asked, and
                # never for a live query, whose stored rows are not current.
                entity_data = {} if (request_values or live) else snapshot

        # UI card keeps the compact column profile; the PLANNER gets the same
        # budgeted preview create_data/read_query emit — small results (an
        # options list, a lookup) come through whole instead of 5 head rows,
        # so the planner never needs a second read_query to see them.
        data_profile = self._build_data_profile(entity_data, allow_llm_see_data)
        from app.ai.data_preview import build_data_preview, clamp_stats, gate_stats_for_privacy, with_column_sums
        data_preview = build_data_preview(entity_data or {}, allow_llm_see_data=allow_llm_see_data)
        _info = (entity_data or {}).get("info", {}) or {}
        stats = clamp_stats(_info) if allow_llm_see_data else clamp_stats(gate_stats_for_privacy(_info))

        # If should_create, create step and visualization
        step_id = None
        data_model = None
        view = None

        # A run that failed (bad parameter values, no client, broken code)
        # must not materialize: the orchestrator creates the query/step on
        # the progress event below, and a step with no data would sit in the
        # chat as an empty card while the planner retries.
        if data.should_create and not errors:
            yield ToolProgressEvent(type="tool.progress", payload={"stage": "creating_visualization"})

            try:
                # Import here to avoid circular imports
                from app.ai.tools.implementations.create_data import (
                    build_view_from_data_model,
                    _infer_palette_theme,
                )

                # Use entity's stored data_model and view if available
                stored_data_model = entity.original_data_model or {}
                stored_view = entity.view or {}

                # Determine chart type from stored data_model or default to table
                chart_type = stored_data_model.get("type") or stored_view.get("type") or "table"
                data_model = {
                    "type": chart_type,
                    "series": stored_data_model.get("series", []),
                }
                if stored_data_model.get("group_by"):
                    data_model["group_by"] = stored_data_model["group_by"]

                # Build view schema
                palette_theme = _infer_palette_theme(runtime_ctx) or "default"
                available_columns = [c.get("name") for c in data_profile.get("columns", []) if c.get("name")]
                view_schema = build_view_from_data_model(
                    data_model, title=entity.title, palette_theme=palette_theme, available_columns=available_columns
                )
                stored_inner = stored_view.get("view") if isinstance(stored_view.get("view"), dict) else stored_view
                # A reused entity keeps its saved category labels. Views saved
                # with no axisX were drawn with every label, the old default.
                if view_schema is not None and getattr(view_schema.view, "type", None) in ("bar_chart", "line_chart", "area_chart"):
                    stored_axis = stored_inner.get("axisX")
                    view_schema.view.axisX = (
                        AxisOptions.model_validate(stored_axis) if isinstance(stored_axis, dict)
                        else AxisOptions(rotate=45, interval=0)
                    )
                    # The value axis (its number format) and the zoom window
                    # are the saved chart's too, not the rebuild's defaults.
                    stored_y = stored_inner.get("axisY")
                    view_schema.view.axisY = (
                        AxisOptions.model_validate(stored_y) if isinstance(stored_y, dict)
                        else AxisOptions(show=True, rotate=0, interval=0)
                    )
                    view_schema.view.showDataZoom = bool(stored_inner.get("showDataZoom", False))
                # A reused entity keeps its saved line shape. Views saved before
                # `smooth` was stored were drawn curved, the old default.
                if view_schema is not None and getattr(view_schema.view, "type", None) in ("line_chart", "area_chart"):
                    stored_smooth = stored_inner.get("smooth")
                    view_schema.view.smooth = stored_smooth if isinstance(stored_smooth, bool) else True
                view = view_schema.model_dump(exclude_none=True) if view_schema else stored_view

                # Emit progress for step creation
                yield ToolProgressEvent(
                    type="tool.progress",
                    payload={
                        "stage": "data_model_type_determined",
                        "data_model_type": chart_type,
                        "query_title": entity.title,
                        "entity_id": str(entity.id),
                        "timing": False,
                    },
                )

                # Get current step ID if available (step creation handled by orchestrator)
                step_id = runtime_ctx.get("current_step_id")

            except Exception as e:
                errors.append(f"Failed to create visualization: {str(e)}")

        # Build output
        # Success only if no errors occurred - having cached data doesn't mean the operation succeeded
        output = DescribeEntityOutput(
            success=len(errors) == 0,
            entity_id=described["entity_id"],
            entity_type=described["entity_type"],
            title=described["title"],
            agent_ids=described["agent_ids"],
            description=described["description"],
            code=described["code"] if allow_llm_see_data else "[code hidden]",
            data_profile=data_profile,
            data_preview=data_preview,
            stats=stats,
            step_id=step_id,
            data_model=data_model,
            view=view,
            parameters=declared_params,
            applied_params=applied_params,
            execution_log=execution_log,
            errors=errors,
        ).model_dump()

        # Add full data for step creation if should_create
        if data.should_create and not errors:
            output["data"] = entity_data
            # The step persists the REAL code regardless of the LLM-facing
            # redaction below: the created query must be re-runnable.
            output["code"] = described["code"]

        # Build observation
        summary_parts = [f"Described entity '{described['title']}' (type={described['entity_type']})"]
        # Rows reused from an earlier run carry their time: the answer must
        # not present them as current.
        if errors:
            # Nothing below happened: say what failed first, never that a
            # visualization was created.
            summary_parts = [f"Could not use entity '{described['title']}': {errors[0][:300]}"]
            if data.should_create:
                summary_parts.append("no visualization was created")
            if (entity_data or {}).get("rows"):
                summary_parts.append(f"the rows shown are the stored ones from {_utc_text(data_as_of)}")
        elif request_values:
            summary_parts.append(
                "ran with parameters " + ", ".join(f"{k}={v!r}" for k, v in (applied_params or {}).items())
            )
        elif data.should_rerun:
            summary_parts.append("re-executed code")
        elif live and not from_cache:
            summary_parts.append("ran live (current data)")
        if from_cache and not errors:
            summary_parts.append(f"result reused from a run at {_utc_text(data_as_of)}")
        if data.should_create and not errors:
            summary_parts.append("created visualization")

        observation: Dict[str, Any] = {
            "summary": ", ".join(summary_parts) + ".",
            "entity_id": described["entity_id"],
            "entity_type": described["entity_type"],
            "title": described["title"],
            "description": described["description"][:200] if described["description"] else None,
            "data_preview": with_column_sums(data_preview, entity_data, call_id=runtime_ctx.get("tool_call_id")),
            "stats": stats,
            "analysis_complete": False,
            "final_answer": None,
        }

        if live:
            observation["live"] = True
        if data_as_of is not None and (not errors or (entity_data or {}).get("rows")):
            observation["data_as_of"] = _utc_text(data_as_of)
            if from_cache:
                observation["reused_result"] = (
                    "These rows come from an earlier run. Call again with should_rerun=true for current data."
                )
        if declared_params:
            observation["parameters"] = [
                {k: p.get(k) for k in ("name", "type", "source", "default", "required") if k in p}
                for p in declared_params if isinstance(p, dict)
            ]
        if applied_params:
            observation["applied_params"] = applied_params

        if data.should_create:
            observation["data_model"] = data_model
            observation["view"] = view
            if step_id:
                observation["step_id"] = step_id

        if errors:
            observation["errors"] = errors
            # The planner and the run's trace read a call without `error` as
            # a success.
            observation["success"] = False
            observation["error"] = {"type": "entity_run_failed", "message": "; ".join(errors)[:1000]}

        yield ToolEndEvent(
            type="tool.end",
            payload={
                "output": output,
                "observation": observation,
            },
        )

