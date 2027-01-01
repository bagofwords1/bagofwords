from typing import Optional, Any, Dict, List

from app.services.memory_privacy import MEMORY_TOOL_NAMES

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import inspect as sa_inspect, select

from app.ai.llm.pii.display import redact_text_display, redact_grid_display, redact_deep_display
from app.models.completion_block import CompletionBlock
from app.models.plan_decision import PlanDecision
from app.models.tool_execution import ToolExecution
from app.models.widget import Widget
from app.models.step import Step
from app.models.visualization import Visualization

from app.schemas.agent_execution_schema import PlanDecisionSchema
from app.schemas.tool_execution_schema import ToolExecutionSchema
from app.schemas.completion_v2_schema import (
    CompletionBlockV2Schema,
    ToolExecutionUISchema,
    ToolExecutionDataSourceSchema,
)
from app.schemas.agent_icon import resolve_agent_icon_token
from app.schemas.widget_schema import WidgetSchema
from app.schemas.step_schema import StepSchema
from app.schemas.visualization_schema import VisualizationSchema


def _trim_none(d: Dict[str, Any]) -> Dict[str, Any]:
    """Return a shallow copy of dict without None values; recurse for dict children and lists."""
    out: Dict[str, Any] = {}
    for k, v in d.items():
        if v is None:
            continue
        if isinstance(v, dict):
            nv = _trim_none(v)
            if nv:
                out[k] = nv
        elif isinstance(v, list):
            items: List[Any] = []
            for item in v:
                if isinstance(item, dict):
                    tv = _trim_none(item)
                    if tv:
                        items.append(tv)
                elif item is not None:
                    items.append(item)
            if items:
                out[k] = items
        else:
            out[k] = v
    return out


def _extract_data_source_ids(tool_execution: ToolExecution) -> List[str]:
    """Extract unique data_source_ids from a tool execution's arguments or results."""
    ds_ids: List[str] = []

    # Check arguments_json first
    args = getattr(tool_execution, "arguments_json", None) or {}

    # tables_by_source: [{data_source_id: ..., tables: [...]}, ...]
    tables_by_source = args.get("tables_by_source")
    if isinstance(tables_by_source, list):
        for group in tables_by_source:
            if isinstance(group, dict) and group.get("data_source_id"):
                ds_ids.append(str(group["data_source_id"]))

    # Some tools use data_source_ids directly in arguments
    direct_ids = args.get("data_source_ids")
    if isinstance(direct_ids, list):
        for did in direct_ids:
            if did:
                ds_ids.append(str(did))

    # Fallback: check result_json for data_source_ids (e.g. create_instruction)
    if not ds_ids:
        result = getattr(tool_execution, "result_json", None) or {}
        result_ds_ids = result.get("data_source_ids")
        if isinstance(result_ds_ids, list):
            for did in result_ds_ids:
                if did:
                    ds_ids.append(str(did))

    return list(dict.fromkeys(ds_ids))  # unique, preserving order


async def _resolve_data_sources(
    db: AsyncSession, ds_ids: List[str]
) -> List[ToolExecutionDataSourceSchema]:
    """Look up display info for a list of DS IDs: name, first connection type,
    and the agent's resolved ``icon_token``.

    Every connection is selected, ordered the same way ``DataSource.connections``
    is, because the icon of a multi-connection agent depends on all of them (a
    notion connection gives the agent notion's logo even when it isn't first).
    The previous version selected one unordered join row, which made both the
    type and the icon depend on whichever row the database happened to return.
    """
    if not ds_ids:
        return []

    from app.models.data_source import DataSource
    from app.models.connection import Connection
    from app.models.domain_connection import domain_connection

    rows = await db.execute(
        select(
            DataSource.id,
            DataSource.name,
            DataSource.icon,
            Connection.type,
            Connection.config,
        )
        .join(domain_connection, domain_connection.c.data_source_id == DataSource.id)
        .join(Connection, Connection.id == domain_connection.c.connection_id)
        .where(DataSource.id.in_(ds_ids))
        .order_by(Connection.created_at, Connection.id)
    )

    names: Dict[str, Optional[str]] = {}
    icons: Dict[str, Optional[str]] = {}
    conns: Dict[str, List[Dict[str, Any]]] = {}
    for ds_id_raw, name, icon, conn_type, conn_config in rows:
        ds_id = str(ds_id_raw)
        names.setdefault(ds_id, name)
        icons.setdefault(ds_id, icon)
        conns.setdefault(ds_id, []).append({"type": conn_type, "config": conn_config})

    # Return in original order
    return [
        ToolExecutionDataSourceSchema(
            id=did,
            name=names[did],
            type=(conns[did][0]["type"] if conns.get(did) else None),
            icon_token=resolve_agent_icon_token(icons[did], conns.get(did)),
        )
        for did in ds_ids
        if did in names
    ]


async def resolve_data_sources_for_tool_executions(
    db: AsyncSession, tool_executions: List[Any]
) -> Dict[str, List[ToolExecutionDataSourceSchema]]:
    """Map tool-execution id -> the agents it references, in ONE query for the
    whole page.

    The per-block async serializer resolves one tool execution at a time, which a
    list endpoint can't afford; without this the list paths shipped no agents at
    all and the client was left to guess an icon from whatever else it had. Use
    this wherever blocks are serialized in bulk.
    """
    by_te: Dict[str, List[str]] = {}
    all_ids: List[str] = []
    for te in tool_executions or []:
        if te is None:
            continue
        ds_ids = _extract_data_source_ids(te)
        if ds_ids:
            by_te[str(te.id)] = ds_ids
            all_ids.extend(ds_ids)
    if not all_ids:
        return {}

    resolved = await _resolve_data_sources(db, list(dict.fromkeys(all_ids)))
    index = {ds.id: ds for ds in resolved}
    return {
        te_id: [index[did] for did in ds_ids if did in index]
        for te_id, ds_ids in by_te.items()
    }


# How many result rows to embed inline in the completions list as a preview.
# The full set is lazy-fetched per visible widget via GET /api/steps/{id}.
PREVIEW_ROWS = 20


def _preview_step_data(raw: Any) -> Dict[str, Any]:
    """Return step.data capped to a small inline preview.

    The completions list ships on every report open, on the 15s poll, and after
    every stream, so embedding the full result set (which can be megabytes per
    step) makes the payload scale with stored data. We keep the columns + the
    first PREVIEW_ROWS rows so the card paints instantly, and mark the result
    ``truncated`` so the client knows to lazy-fetch the complete set when it
    actually needs all rows (chart render, table scroll, export). Small results
    (<= PREVIEW_ROWS) ship in full and need no follow-up request.
    """
    if not isinstance(raw, dict):
        return {}
    return redact_grid_display(_cap_row_container(raw))


def _saved_query_id(step: Step) -> Optional[str]:
    """The saved query made from this Step, when it is known without IO: noted
    by the report payload's batch lookup, or already loaded with the Step."""
    state = getattr(step, "__dict__", {})
    noted = state.get("_bow_created_entity_id")
    if noted:
        return str(noted)
    entity = state.get("created_entity")
    return str(entity.id) if entity is not None and getattr(entity, "deleted_at", None) is None else None


def step_data_for_ui(step: Step) -> Dict[str, Any]:
    """Return a Step preview without loading a deferred full snapshot."""
    try:
        if "data" not in sa_inspect(step).unloaded:
            return _preview_step_data(getattr(step, "data", None))
    except Exception:
        # Detached/simple test doubles do not always expose SQLAlchemy state.
        return _preview_step_data(getattr(step, "data", None))

    summary = getattr(step, "context_summary_json", None)
    if not isinstance(summary, dict):
        return {}
    ui_preview = summary.get("ui_preview")
    if isinstance(ui_preview, dict):
        return redact_grid_display(_cap_row_container(ui_preview))
    rows = summary.get("preview_rows") if isinstance(summary.get("preview_rows"), list) else []
    columns = summary.get("columns") if isinstance(summary.get("columns"), list) else []
    info = summary.get("info") if isinstance(summary.get("info"), dict) else {}
    row_count = summary.get("row_count")
    if not isinstance(row_count, int) or isinstance(row_count, bool):
        row_count = len(rows)
    preview = {"rows": rows, "columns": columns, "info": info}
    if row_count > len(rows):
        preview.update({"truncated": True, "total_rows": row_count})
    return redact_grid_display(preview)


def _cap_row_container(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Return a shallow row-container preview without scanning later rows."""
    rows = raw.get("rows")
    if not isinstance(rows, list):
        return raw

    info = raw.get("info") if isinstance(raw.get("info"), dict) else {}
    declared_total = raw.get("total_rows")
    if not isinstance(declared_total, int) or isinstance(declared_total, bool):
        declared_total = info.get("total_rows")
    if not isinstance(declared_total, int) or isinstance(declared_total, bool):
        declared_total = len(rows)

    should_truncate = (
        bool(raw.get("truncated"))
        or len(rows) > PREVIEW_ROWS
        or declared_total > len(rows)
    )
    if not should_truncate:
        return raw

    preview = dict(raw)
    preview["rows"] = rows[:PREVIEW_ROWS]
    preview["truncated"] = True
    preview["total_rows"] = max(declared_total, len(rows))
    return preview


def project_tool_result_for_ui(raw: Any) -> Any:
    """Build the bounded tool-result shape used by report read endpoints.

    Tool outputs such as ``write_csv`` can duplicate a complete Step dataset in
    ``result_json.data.rows``. The Step remains the canonical result and is
    independently fetchable, so timeline/summary endpoints keep only the first
    few rows needed to paint a card. All non-row metadata remains unchanged.

    The projection is deliberately shallow: it never copies or redacts rows
    after the preview boundary, keeping CPU and memory bounded as well as the
    HTTP response.
    """
    if not isinstance(raw, dict):
        return raw

    projected = dict(raw)
    # Legacy create_data stored a second complete result here. Created Step
    # previews already cover it and existing UI contracts never consume it.
    projected.pop("widget_data", None)

    if isinstance(projected.get("rows"), list):
        projected = _cap_row_container(projected)

    for key in ("data", "data_preview"):
        value = projected.get(key)
        if isinstance(value, dict):
            projected[key] = _cap_row_container(value)

    nested_results = projected.get("results")
    if isinstance(nested_results, list):
        projected["results"] = [
            project_tool_result_for_ui(item) if isinstance(item, dict) else item
            for item in nested_results
        ]

    return projected


def _tool_execution_schema_data(tool_execution: ToolExecution) -> Dict[str, Any]:
    """Read ORM scalar fields without deep-copying the original result JSON."""
    data = {
        field: getattr(tool_execution, field, None)
        for field in ToolExecutionSchema.model_fields
        if field != "result_json"
    }
    from app.core.code_visibility import (
        code_visible_now,
        redact_tool_arguments,
        redact_tool_result,
        redact_tool_timings,
    )

    _code_ok = code_visible_now()
    _tool = getattr(tool_execution, "tool_name", None)

    # Per-query timing telemetry embeds the executed statement verbatim, so it
    # is a code surface in its own right — found by diffing an admin's payload
    # against a restricted viewer's against a live stack, not by reading code.
    data["sub_timings_json"] = redact_tool_timings(
        data.get("sub_timings_json"), _code_ok, _tool
    )

    # The tool CALL carries code too (e.g. write_csv's `arguments_json.code`),
    # which the UI reads as a fallback — redacting only the result would leave
    # the same source one key away.
    data["arguments_json"] = redact_tool_arguments(
        data.get("arguments_json"), _code_ok, _tool
    )
    # Order matters: project (bound rows) → PII-redact → code-redact. The code
    # gate runs last so it also covers anything the projection copied forward.
    data["result_json"] = redact_tool_result(
        redact_deep_display(
            project_tool_result_for_ui(getattr(tool_execution, "result_json", None))
        ),
        _code_ok,
        _tool,
    )
    if _tool in MEMORY_TOOL_NAMES:
        data = redact_memory_tool_payload(data)
    # A decision step's questions, scores and model are for the people who
    # write the rules; the conversation gets the public projection.
    if getattr(tool_execution, "kind", None) == "decision":
        from app.core.decision_visibility import decision_detail_visible, public_result
        if not decision_detail_visible():
            if (data.get("result_json") or {}).get("decision") == "custom":
                data["result_summary"] = None
            data["result_json"] = public_result(data.get("result_json"))
    return data


# User memory is private to its owner. Report/timeline/trace payloads carry
# only the tool's status line and success flag — never entry text, handles,
# tags or search results; details live in the owner's profile and the
# owner-only memory section of the trace.


def redact_memory_tool_payload(data: Dict[str, Any]) -> Dict[str, Any]:
    args = data.get("arguments_json") if isinstance(data.get("arguments_json"), dict) else {}
    result = data.get("result_json") if isinstance(data.get("result_json"), dict) else {}
    data["arguments_json"] = {"title": args.get("title")} if args.get("title") else {}
    data["result_json"] = {"success": result.get("success")} if "success" in result else {}
    return data


def serialize_block_v2_sync(
    block: CompletionBlock,
    plan_decision: Optional[PlanDecision] = None,
    tool_execution: Optional[ToolExecution] = None,
    created_widget: Optional[Widget] = None,
    widget_last_step: Optional[Step] = None,
    created_step: Optional[Step] = None,
    created_visualizations: Optional[List[Visualization]] = None,
    data_sources: Optional[List[ToolExecutionDataSourceSchema]] = None,
) -> CompletionBlockV2Schema:
    """Serialize a CompletionBlock to the v2 UI schema using pre-loaded data.
    
    This is the optimized version that accepts all related objects pre-loaded
    to avoid N+1 queries.
    """
    # Map to schemas
    pd_schema = PlanDecisionSchema.from_orm(plan_decision) if plan_decision else None
    if pd_schema is not None and pd_schema.action_name in MEMORY_TOOL_NAMES and pd_schema.action_args_json:
        # The decision echoes the tool call's arguments — same privacy rule.
        _title = pd_schema.action_args_json.get("title") if isinstance(pd_schema.action_args_json, dict) else None
        pd_schema.action_args_json = {"title": _title} if _title else {}
    te_schema: Optional[ToolExecutionUISchema] = None
    
    if tool_execution:
        # Build the UI projection before Pydantic validation. Calling
        # ToolExecutionSchema.model_dump() first would deep-copy the complete
        # stored row set even though only a preview is sent to the browser.
        te_data = _tool_execution_schema_data(tool_execution)
        # Read-time tolerance: rows persisted BEFORE the write-side sanitizer
        # existed can carry lone surrogates (e.g. pypdf output) that crash
        # JSONResponse's utf-8 encode — scrubbing here keeps old reports
        # loadable without a data migration.
        from app.utils.json_sanitize import sanitize_json_strings
        te_data = sanitize_json_strings(te_data)

        # Build widget schema with last_step if provided.
        # NOTE: the full result set (step.data) is intentionally capped to a
        # small preview here — it can be megabytes per step and this list ships
        # the last N completions on every open, poll, and post-stream refresh.
        # The card paints from the inline preview; the client lazy-fetches the
        # complete set per visible widget via GET /api/steps/{id} when a result
        # is marked ``truncated`` (see ToolWidgetPreview / the report page's
        # step-data hydration). data_model + view (the small chart/column
        # config) always stay inline so the preview can lay out immediately.
        created_widget_schema: Optional[WidgetSchema] = None
        if created_widget:
            last_step_schema: Optional[StepSchema] = None
            if widget_last_step:
                step_dict = {
                    **widget_last_step.__dict__,
                    "data_model": getattr(widget_last_step, "data_model", None) or {},
                    "data": step_data_for_ui(widget_last_step),
                }
                last_step_schema = StepSchema.model_validate(step_dict)
            created_widget_schema = WidgetSchema.from_orm(created_widget).copy(update={"last_step": last_step_schema})

        # Build step schema if provided (rows capped to a preview — see note above)
        created_step_schema: Optional[StepSchema] = None
        if created_step:
            step_dict = {
                **created_step.__dict__,
                "data_model": getattr(created_step, "data_model", None) or {},
                "data": step_data_for_ui(created_step),
                "created_entity_id": _saved_query_id(created_step),
            }
            created_step_schema = StepSchema.model_validate(step_dict)

        # Build visualizations list
        created_visualizations_schemas: list[VisualizationSchema] = []
        if created_visualizations:
            for vobj in created_visualizations:
                try:
                    created_visualizations_schemas.append(VisualizationSchema.from_orm(vobj))
                except Exception:
                    continue

        # Build the UI schema, attaching created artifacts
        te_schema = ToolExecutionUISchema(
            **te_data,
            created_widget=created_widget_schema,
            created_step=created_step_schema,
            created_visualizations=created_visualizations_schemas or None,
            data_sources=data_sources or None,
        )

    # seq primarily comes from decision.seq if available. Standalone tool blocks
    # (e.g. native web search) have no plan_decision, so derive an ordering seq
    # from block_index (= base_seq*100 ± offset) — this keeps web search cards
    # sorted relative to the turn's answer block instead of falling to the end.
    if plan_decision is not None:
        seq = plan_decision.seq
    elif getattr(block, "block_index", None) is not None:
        seq = block.block_index // 100
    else:
        seq = None

    # Phase tag flows from the plan_decision (the harness tags its decisions)
    phase = getattr(plan_decision, "phase", None) if plan_decision is not None else None

    return CompletionBlockV2Schema(
        id=str(block.id),
        completion_id=str(block.completion_id),
        agent_execution_id=str(block.agent_execution_id) if block.agent_execution_id else None,
        seq=seq,
        block_index=block.block_index,
        loop_index=block.loop_index,
        phase=phase,
        title=block.title,
        status=block.status,
        icon=block.icon,
        content=redact_text_display(block.content),
        reasoning=redact_text_display(block.reasoning),
        plan_decision=pd_schema,
        tool_execution=te_schema,
        artifact_changes=None,
        started_at=block.started_at,
        completed_at=block.completed_at,
        duration_ms=getattr(block, 'duration_ms', None),
        created_at=block.created_at,
        updated_at=block.updated_at,
    )


async def serialize_block_v2(db: AsyncSession, block: CompletionBlock) -> CompletionBlockV2Schema:
    """Serialize a CompletionBlock to the v2 UI schema with joined decision/tool info.

    Note: For efficiency, prefer serialize_block_v2_sync with pre-loaded objects.
    This helper performs fetches by ID for backward compatibility.
    """
    # Fetch linked decision and tool execution if present
    plan_decision: Optional[PlanDecision] = None
    tool_execution: Optional[ToolExecution] = None
    created_widget: Optional[Widget] = None
    widget_last_step: Optional[Step] = None
    created_step: Optional[Step] = None
    created_visualizations: List[Visualization] = []

    if getattr(block, "plan_decision_id", None):
        plan_decision = await db.get(PlanDecision, block.plan_decision_id)
    if getattr(block, "tool_execution_id", None):
        tool_execution = await db.get(ToolExecution, block.tool_execution_id)

    if tool_execution:
        if getattr(tool_execution, "created_widget_id", None):
            created_widget = await db.get(Widget, tool_execution.created_widget_id)
            if created_widget:
                # Fetch last step for the widget
                last_step_result = await db.execute(
                    select(Step).filter(Step.widget_id == created_widget.id).order_by(Step.created_at.desc()).limit(1)
                )
                widget_last_step = last_step_result.scalar_one_or_none()

        if getattr(tool_execution, "created_step_id", None):
            created_step = await db.get(Step, tool_execution.created_step_id)

        # Visualizations list from artifact refs (supports multiple)
        try:
            refs = getattr(tool_execution, 'artifact_refs_json', None) or {}
            vis_ids = refs.get('visualizations') or []
            for vid in vis_ids:
                try:
                    vobj = await db.get(Visualization, str(vid))
                    if vobj is not None:
                        created_visualizations.append(vobj)
                except Exception:
                    continue
        except Exception:
            pass

    # Resolve data sources referenced by tool arguments
    resolved_data_sources: Optional[List[ToolExecutionDataSourceSchema]] = None
    if tool_execution:
        ds_ids = _extract_data_source_ids(tool_execution)
        if ds_ids:
            resolved_data_sources = await _resolve_data_sources(db, ds_ids)

    # A tool paused for review is not linked to its block yet; the watch
    # stream (reload, second tab) must still show the review card.
    review = None
    try:
        if tool_execution is None and getattr(block, "status", None) == "in_progress" and getattr(block, "plan_decision_id", None):
            tool_execution = (await running_tools_by_block(db, [block])).get(str(block.id))
            unlinked = True
        else:
            unlinked = False
        if tool_execution is not None and tool_execution.status in RUNNING_TOOL_STATUSES:
            from app.services.tool_confirmation_service import review_states_for_running_tools
            review = (await review_states_for_running_tools(
                db, [(str(tool_execution.id), str(block.completion_id), tool_execution.tool_name)]
            )).get(str(tool_execution.id))
        if unlinked and review is None:
            tool_execution = None
    except Exception:
        review = None

    schema = serialize_block_v2_sync(
        block=block,
        plan_decision=plan_decision,
        tool_execution=tool_execution,
        created_widget=created_widget,
        widget_last_step=widget_last_step,
        created_step=created_step,
        created_visualizations=created_visualizations or None,
        data_sources=resolved_data_sources,
    )
    apply_review_state(schema.tool_execution, review)
    return schema


RUNNING_TOOL_STATUSES = ("in_progress", "running")

# block_index = decision seq * 100 + the call's position in the decision
# (ProjectManager.upsert_block_for_decision).
BLOCK_INDEX_SLOTS = 100


async def running_tools_by_block(db, blocks) -> Dict[str, Any]:
    """Tool executions still running for in-progress blocks, by block id.

    A decision block is only linked to its tool execution when the tool
    finishes, so a running tool — e.g. one paused for its owner's review — was
    invisible to every reader: a reload lost the approval card and a shared
    conversation showed a bare "Designing…" line. The execution row exists from
    the start (keyed by plan decision), so read paths look it up from there.
    One decision can hold several calls, each with its own block: they are
    paired by position in the turn (``action_index``, the last two digits of
    ``block_index``), so an earlier call waiting for approval is not hidden by
    the calls queued behind it. Read-only: the block itself is not modified.
    """
    from sqlalchemy import select
    from app.models.tool_execution import ToolExecution

    pending = {
        (str(b.plan_decision_id), (b.block_index or 0) % BLOCK_INDEX_SLOTS): str(b.id)
        for b in blocks
        if not getattr(b, "tool_execution_id", None)
        and getattr(b, "plan_decision_id", None)
        and getattr(b, "status", None) == "in_progress"
    }
    if not pending:
        return {}
    rows = (await db.execute(
        select(ToolExecution)
        .where(
            ToolExecution.plan_decision_id.in_({decision_id for decision_id, _ in pending}),
            ToolExecution.status.in_(RUNNING_TOOL_STATUSES),
        )
        .order_by(ToolExecution.created_at)
    )).scalars().all()
    out: Dict[str, Any] = {}
    for te in rows:
        # No action_index (rows older than the column): the decision's only call.
        block_id = pending.get((str(te.plan_decision_id), te.action_index or 0))
        if block_id:
            out[block_id] = te
    return out


def block_tool_execution(b, te_map, running_by_block):
    if getattr(b, "tool_execution_id", None):
        return te_map.get(b.tool_execution_id)
    return (running_by_block or {}).get(str(b.id))


def running_tool_keys(blocks, te_map, running_by_block=None) -> list:
    """(tool_execution_id, system_completion_id, tool_name) for running tools."""
    keys = []
    for b in blocks:
        te = block_tool_execution(b, te_map, running_by_block)
        if te is not None and te.status in RUNNING_TOOL_STATUSES:
            keys.append((str(te.id), str(b.completion_id), te.tool_name))
    return keys


def apply_review_state(te_schema, review: Optional[Dict[str, Any]]) -> None:
    """Attach a running tool's review state; a pending one carries the
    confirmation payload so the owner's approval card renders after reload."""
    if te_schema is None or not review:
        return
    from app.services.tool_confirmation_service import confirmation_payload

    te_schema.review_state = review["state"]
    if review["state"] == "pending":
        te_schema.confirmation = confirmation_payload(review["row"], review.get("connection_name"))
        te_schema.progress_stage = "awaiting_confirmation"

