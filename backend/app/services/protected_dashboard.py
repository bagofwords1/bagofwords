"""Verified release definitions for the normal published document and reader-run APIs."""
import ast
import re
from uuid import UUID

from sqlalchemy import select

from app.models.entity import Entity
from app.models.query import Query
from app.models.step import Step
from app.models.visualization import Visualization
from app.schemas.param_schema import ParamSpec
from app.services import dashboard_data


def _reference(code, function):
    """Only an unmodified load of a stable entity ID may cross a reader boundary."""
    try:
        match ast.parse(code).body:
            case [ast.FunctionDef(name="generate_df", body=[ast.Return(value=call)])]:
                pass
            case [ast.FunctionDef(name="generate_df", body=[ast.Assign(targets=[ast.Name(id=a)], value=call),
                                                           ast.Return(value=ast.Name(id=b))])] if a == b:
                pass
            case _:
                return None
        match call:
            case ast.Call(func=ast.Name(id=name), args=[ast.Constant(value=ref)], keywords=[]) if name == function:
                return str(UUID(ref))
    except (TypeError, ValueError, SyntaxError, AttributeError):
        pass
    return None


def entity_reference(code):
    return _reference(code, "load_entity")


def _layout(markdown, ids):
    """Pass through the DocViewer's chart and column layout syntax only."""
    if not isinstance(markdown, str) or not isinstance(ids, list) or not ids:
        return False
    if any(not isinstance(v, str) for v in ids):
        return False
    token = r"\{\{viz:([0-9a-f-]{36})\}\}"
    if set(re.findall(token, markdown)) != set(ids):
        return False
    remaining = re.sub(token, "", markdown)
    return all(line.strip() in {"", ":::", "::: columns", "::: col"} for line in remaining.splitlines())


async def prepare(db, artifact, release, *, draft_reader=None):
    """Publish only structural chart references and immutable source/definition bindings."""
    from app.services.dashboard_runs import release_data_sources
    from app.services.protected_entity_read import resolve_read
    from app.ai.code_execution.query_params import ParamError
    from app.models.user import User

    if artifact.mode != "doc":
        return None
    content = release.content or {}
    ids = content.get("visualization_ids") or []
    markdown = content.get("markdown") or ""
    if not _layout(markdown, ids):
        return None
    if draft_reader is None:
        viz_scope = Visualization.artifact_release_id == release.id
        query_scope = Query.artifact_release_id == release.id
    else:
        viz_scope = (Visualization.report_id == release.report_id) & Visualization.artifact_release_id.is_(None)
        query_scope = (Query.report_id == release.report_id) & Query.artifact_release_id.is_(None)
    rows = (await db.execute(select(Visualization, Query, Step)
        .join(Query, Query.id == Visualization.query_id).join(Step, Step.id == Query.default_step_id)
        .where(Visualization.id.in_(ids), viz_scope, query_scope, Step.query_id == Query.id,
               Visualization.deleted_at.is_(None), Query.deleted_at.is_(None), Step.deleted_at.is_(None))
    )).unique().all()
    if {str(v.id) for v, _, _ in rows} != set(ids):
        return None
    if draft_reader is None:
        sources = await release_data_sources(db, release)
    else:
        from sqlalchemy.orm import selectinload
        from app.models.report import Report
        report = await db.scalar(select(Report).options(selectinload(Report.data_sources)).where(
            Report.id == release.report_id, Report.organization_id == artifact.organization_id))
        if report is None:
            return None
        from app.services.bow_source_access import assert_read, report_access
        await assert_read(db, await report_access(db, report.id), draft_reader)
        sources = report.data_sources
    release_source_ids = {str(source.id) for source in sources}
    publisher = draft_reader or await db.get(User, release.published_by)
    from app.services.dashboard_runs import _needed_query_ids
    from app.services.identity_taint import release_step_lookup
    from app.services.entity_service import EntityService

    layout = []
    for viz, query, step in rows:
        view = viz.view or {}
        config = view.get("view") or view
        kind = config.get("type") or "table"
        if kind not in {"table", "bar_chart", "area_chart", "line_chart", "pie_chart", "scatter_plot", "metric_card"}:
            return None
        if config.get("defaultFilters"):
            return None
        fields = {k: config[k] for k in ("x", "y", "category", "value", "groupBy") if config.get(k)}
        for value in fields.values():
            if not all(isinstance(v, str) and re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", v)
                       for v in (value if isinstance(value, list) else [value])):
                return None
        layout.append({"viz": str(viz.id), "query": str(query.id), "kind": kind, "fields": fields})

    if draft_reader is None:
        needed = await _needed_query_ids(db, release)
    else:
        needed = {str(query.id) for _, query, _ in rows}
        # Include only explicitly reached option queries and steps in this conversation.
        pending = set(needed)
        while pending:
            qid = pending.pop()
            item = (await db.execute(select(Query.parameters, Step.code).join(Step, Step.id == Query.default_step_id)
                .where(query_scope, Query.id == qid, Step.query_id == Query.id))).first()
            if not item:
                return None
            linked = {p["options_source"]["query_id"] for p in item.parameters or [] if p.get("options_source")}
            upstream = _reference(item.code, "load_step")
            if upstream:
                parent = await db.scalar(select(Query.id).where(query_scope, Query.default_step_id == upstream))
                if not parent:
                    return None
                linked.add(str(parent))
            pending.update(linked - needed)
            needed.update(linked)

    definitions = (await db.execute(select(Query, Step).join(Step, Step.id == Query.default_step_id)
        .where(Query.id.in_(needed), query_scope,
               Step.query_id == Query.id, Query.deleted_at.is_(None), Step.deleted_at.is_(None))
    )).unique().all()
    if len(definitions) != len(needed):
        return None
    lookup = ({str(s.id): s for _, s in definitions}.get if draft_reader is not None else
              await release_step_lookup(db, str(release.id)))
    recipes = {}
    for query, step in definitions:
        if not step.code or step.status != "success":
            return None
        qid = str(query.id)
        specs = [ParamSpec.model_validate(p) for p in EntityService.validate_param_specs(query.parameters)]
        if any(spec.options or spec.default is not None for spec in specs):
            return None  # Published constants can contain another member's values.
        ref = entity_reference(step.code)
        upstream = _reference(step.code, "load_step")
        recipe = {"step": str(step.id), "params": [s.model_dump(exclude_none=True) for s in specs]}
        if upstream:
            parent = lookup(upstream)
            if not parent or str(parent.query_id) not in needed or specs:
                return None
            recipe["upstream"] = str(parent.query_id)
        elif ref:
            entity = await db.get(Entity, ref)
            if (not entity or entity.organization_id != artifact.organization_id or entity.deleted_at
                    or entity.status != "published" or not entity.protected_read
                    or entity.protected_read.get("data_source_id") not in release_source_ids):
                return None
            if {s.name for s in specs} != {p["name"] for p in (entity.parameters or [])}:
                return None
            recipe.update(entity=ref, binding=entity.protected_read)
        else:
            try:
                _, _, binding = await resolve_read(db, sources, publisher, step.code,
                                                   parameter_names=[s.name for s in specs])
            except ParamError:
                return None
            recipe["binding"] = binding
        recipes[qid] = recipe
    return {"markdown": markdown, "charts": layout, "queries": recipes, "source_ids": sorted(release_source_ids)}


async def query_rows(db, artifact, release, reader, *, query_id=None, values=None):
    from app.models.organization import Organization
    from app.services.dashboard_runs import release_data_sources, run_identity, needs_input_frame
    from app.services.entity_service import EntityService
    from app.services.protected_entity_read import ProtectedReadUnavailable, resolve_read, execute_read
    from app.ai.code_execution.query_params import ParamError, missing_required_inputs, resolve_param_values
    from app.services.query_service import QueryService
    from app.data_sources.query_tag import query_tag_defaults

    draft_plan = getattr(release, "_verified_draft_layout", None)
    org = await db.get(Organization, artifact.organization_id if draft_plan else release.organization_id)
    if not draft_plan:
        _, credential_user = await run_identity(db, artifact, release, reader, refuse_strangers=True)
        if credential_user.id != reader.id:
            raise dashboard_data.not_found()
    plan = draft_plan or release.viewer_layout
    recipes = plan["queries"]
    identity = await QueryService()._resolve_identity_for(db, reader, str(org.id))
    sources = (await EntityService()._org_data_sources(db, org, plan["source_ids"]) if draft_plan else
               await release_data_sources(db, release))
    # This cache lives only for the duration of this authenticated HTTP request.
    results = {}
    visiting = set()

    async def run(qid):
        if qid in results:
            return results[qid]
        if qid not in recipes or qid in visiting:
            raise dashboard_data.not_found()
        visiting.add(qid)
        recipe = recipes[qid]
        try:
            result = await evaluate(qid, recipe)
        except ProtectedReadUnavailable:
            # No field names, option declarations or previous rows leave a withheld query.
            result = {"id": qid, "title": "", "parameters": [], "visualizations": [],
                      "default_step_id": recipe["step"], "default_step": {
                          "id": recipe["step"], "title": "", "type": "table", "status": "error",
                          "data": {"columns": [], "rows": []}, "data_model": {},
                          "snapshot_withheld": True, "applied_params": {}}}
        finally:
            visiting.remove(qid)
        results[qid] = result
        return result

    async def evaluate(qid, recipe):
        specs = [ParamSpec.model_validate(p) for p in recipe["params"]]
        supplied = (values or {}) if qid == query_id else {}
        missing = missing_required_inputs(specs, supplied)
        public_params = []
        for spec in specs:
            public = spec.model_dump(exclude={"identity_binding", "label", "description", "options", "default"},
                                     exclude_none=True)
            if spec.options_source:
                options = spec.options_source
                options_result = await run(options.query_id)
                grid = options_result["default_step"]["data"]
                visible = {c["field"] for c in grid.get("columns", [])}
                if any(c and c not in visible for c in (options.value_column, options.label_column)):
                    raise ProtectedReadUnavailable()
                if spec.strict_options and spec.name in supplied:
                    allowed = [row[options.value_column] for row in grid["rows"]]
                    if supplied[spec.name] not in allowed:
                        raise ParamError("Unknown option")
            public_params.append(public)
        resolved = {}
        if missing:
            data = needs_input_frame(None, missing)
        else:
            resolved = resolve_param_values(specs, supplied, identity)
            if recipe.get("upstream"):
                source = await run(recipe["upstream"])
                if source["default_step"]["snapshot_withheld"]:
                    raise ProtectedReadUnavailable()
                data = source["default_step"]["data"]
            elif recipe.get("entity"):
                service = EntityService()
                entity = await service.get_entity(db, recipe["entity"], org, reader)
                if (not entity or entity.deleted_at or entity.status != "published"
                        or entity.protected_read != recipe["binding"]):
                    raise dashboard_data.not_found()
                result = await service.run_entity_for_user(db, entity, org, reader, supplied)
                data = result["data"]
            else:
                step = await db.get(Step, recipe["step"])
                client, sql, _ = await resolve_read(db, sources, reader, step.code, pinned=recipe["binding"],
                                                   parameter_names=resolved)
                with query_tag_defaults(source="dashboard_viewer_run", org_id=str(org.id),
                                        user_id=str(reader.id), query_id=qid, step_id=recipe["step"]):
                    data = await execute_read(client, sql, resolved)
        visible = {c["field"] for c in data.get("columns", [])}
        visualizations = []
        for chart in plan["charts"]:
            if chart["query"] != qid:
                continue
            fields = chart["fields"]
            if not missing and any(c not in visible for field in fields.values()
                                   for c in (field if isinstance(field, list) else [field])):
                raise ProtectedReadUnavailable()
            view = {"type": chart["kind"], **fields} if not missing else {"type": "table"}
            visualizations.append({"id": chart["viz"], "title": "", "view": {"type": view["type"], "view": view}})
        return {"id": qid, "title": "", "parameters": public_params, "visualizations": visualizations,
                  "default_step_id": recipe["step"], "default_step": {
                      "id": recipe["step"], "title": "", "type": "table", "status": "success", "data": data,
                      "data_model": {}, "snapshot_withheld": False,
                      "applied_params": {k: v for k, v in resolved.items() if k in supplied}}}
    try:
        return [await run(qid) for qid in ([str(query_id)] if query_id is not None else recipes)]
    except ValueError:
        raise dashboard_data.not_found() from None
