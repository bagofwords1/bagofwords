from typing import Optional, List, Tuple
from types import SimpleNamespace
import asyncio
import copy
import logging
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import delete, select, func
from sqlalchemy.orm import lazyload, selectinload
from datetime import datetime

from app.models.query import Query
from app.models.widget import Widget
from app.models.report import Report
from app.models.data_source import DataSource
from app.models.user import User
from app.models.step import Step
from app.schemas.query_schema import QueryCreate, QuerySchema, QueryRunRequest
from app.schemas.step_schema import StepSchema
from app.schemas.param_schema import ParamSpec, parse_param_specs
from app.ai.code_execution.code_execution import StreamingCodeExecutor
from app.ai.code_execution.query_params import (
    ParamError,
    check_declarations_vs_code,
    params_fingerprint,
    resolve_param_values,
    verify_identity_binds_in_queries,
)
from app.dependencies import async_session_maker
from app.services.usage_policy_service import UsageLimitContext
from app.errors.redact import describe_for_log
from app.services.row_owner import query_report_id, step_report_id
from app.services.step_files import files_for_code, step_source_files

logger = logging.getLogger(__name__)


async def flush_usage(usage_context: Optional[UsageLimitContext]) -> None:
    """Persist a run's buffered data-plane metering (queries/bytes are
    enqueued by the execute_query wrapper, not written synchronously).

    Called from a `finally`: a failure is logged with the run's usage source
    and the error's type and frames, never raised, so it cannot mask the run's
    own result or error. Never the error's text: a failed insert quotes the
    usage event's bound values, and its metadata carries the rendered SQL."""
    if usage_context is None:
        return
    try:
        await usage_context.flush()
    except Exception as e:
        logger.warning(
            "Usage metering for source %s was not persisted: %s",
            getattr(usage_context, "source", None), describe_for_log(e),
        )


def _report_execution_loads():
    """Loader options for the report graph a code run needs, eagerly.

    Every caller builds ds_clients through
    DataSourceService.construct_clients, which reads
    `data_source.connections` (and skips the inactive ones) synchronously.
    The top-level lazyload("*") that keeps this projection narrow also
    cancels DataSource.connections' own lazy="selectin" default, so that
    read becomes lazy IO inside a coroutine -> MissingGreenlet. Load the
    connections here, columns only, the same way report_service does for
    the rerun paths.
    """
    return (
        lazyload("*"),
        selectinload(Report.data_sources).options(
            lazyload("*"),
            selectinload(DataSource.connections).options(lazyload("*")),
        ),
        selectinload(Report.files).options(lazyload("*")),
    )


def _enrich_step_schema(step_orm, step_schema: StepSchema) -> StepSchema:
    """Enrich StepSchema with relationship data from ORM"""
    if hasattr(step_orm, 'created_entity') and step_orm.created_entity:
        step_schema.created_entity_id = str(step_orm.created_entity.id)
    return step_schema


def param_specs_diff(old: list | None, new: list | None) -> Optional[dict]:
    """Structured diff between two declared ParamSpec lists, or None when
    equivalent. Feeds the QUERY_PARAMS_CHANGED session event so the agent
    learns about hand edits its context would otherwise never see."""
    _FIELDS = ("type", "source", "label", "default", "required", "identity_binding", "options", "options_source")
    old_by = {p.get("name"): p for p in (old or []) if isinstance(p, dict) and p.get("name")}
    new_by = {p.get("name"): p for p in (new or []) if isinstance(p, dict) and p.get("name")}
    added = [n for n in new_by if n not in old_by]
    removed = [n for n in old_by if n not in new_by]
    changed = []
    for name in new_by:
        if name not in old_by:
            continue
        for f in _FIELDS:
            ov, nv = old_by[name].get(f), new_by[name].get(f)
            if ov != nv:
                changed.append({"name": name, "field": f, "from": ov, "to": nv})
    if not (added or removed or changed):
        return None
    return {"added": added, "removed": removed, "changed": changed}


async def resolve_options_source_refs(
    db: AsyncSession, report_id: str, parameters: list, *, exclude_query_id: str | None = None
) -> list:
    """Canonicalize loose options_source query references to real query ids.

    The agent declares a param's options_source before it can know the source
    query's UUID, so the ref is usually the query's TITLE (sometimes an id it
    read from context). Resolve within the report: exact id → exact title
    (case-insensitive) → title contains. An unresolvable ref — or one pointing
    at the consuming query itself — drops the options_source rather than
    persisting a dead link the UI would render as an empty control.
    """
    out = []
    for p in parameters or []:
        src = p.get("options_source") if isinstance(p, dict) else None
        if not isinstance(src, dict):
            out.append(p)
            continue
        ref = str(src.get("query_id") or "").strip()
        resolved: Optional[str] = None
        if ref and report_id:
            from sqlalchemy import func
            row = (await db.execute(
                select(Query.id).where(Query.report_id == str(report_id), Query.id == ref)
            )).first()
            if row is None:
                row = (await db.execute(
                    select(Query.id).where(
                        Query.report_id == str(report_id),
                        func.lower(Query.title) == ref.lower(),
                    )
                )).first()
            if row is None:
                row = (await db.execute(
                    select(Query.id).where(
                        Query.report_id == str(report_id),
                        Query.title.ilike(f"%{ref}%"),
                    ).limit(1)
                )).first()
            if row is not None:
                resolved = str(row[0])
        if resolved is None or (exclude_query_id and resolved == str(exclude_query_id)):
            out.append({**p, "options_source": None})
        else:
            out.append({**p, "options_source": {**src, "query_id": resolved}})
    return out


def _no_access_code(status_reason):
    """'no_access' / 'credentials_required' when a viewer run's reason is one
    of the classified causes."""
    from app.services.access_errors import viewer_error_code
    return viewer_error_code("error", status_reason)


class QueryService:

    def __init__(self) -> None:
        pass

    # ------------------------------------------------------------------
    # Parameter helpers
    # ------------------------------------------------------------------

    async def _report_data_sources(self, db: AsyncSession, report, organization_id: Optional[str]):
        """Data sources whose clients a query run should construct.

        Prefer the report's own association; fall back to the org's active
        data sources — chat-created reports don't associate data sources with
        the report row (the agent works org-level), and generated code
        addresses clients by "<data source name>:<connection>" keys, so
        constructing the org set resolves the same keys."""
        ds_list = list(getattr(report, "data_sources", None) or [])
        if ds_list:
            return ds_list
        org_id = organization_id or getattr(report, "organization_id", None)
        if not org_id:
            return []
        from app.models.data_source import DataSource
        # Model-default loader options: construct_clients touches relationship
        # attributes (connections/credentials), which must arrive eagerly —
        # lazy attribute IO dies in async.
        stmt = select(DataSource).where(
            DataSource.organization_id == str(org_id),
            DataSource.deleted_at.is_(None),
        )
        return list((await db.execute(stmt)).scalars().unique().all())

    async def _resolve_identity_for(self, db: AsyncSession, user, organization_id: Optional[str]):
        """Full identity resolution (email, groups, profile attributes) via the
        single rls_identity_service authority. ANONYMOUS when no user."""
        from app.services.rls_identity_service import resolve_identity
        if user is None or not organization_id:
            from app.data_sources.fast.rls import ANONYMOUS
            return ANONYMOUS
        return await resolve_identity(db, user, str(organization_id))

    async def _resolve_run_as_user(
        self,
        db: AsyncSession,
        query: Query,
        caller: Optional[User],
        organization_id: Optional[str],
        run_as_user_id: Optional[str],
    ) -> Optional[User]:
        """'View as' authorization: only the report owner or an org admin may
        resolve identity params as another member. Returns the target User or
        raises ParamError."""
        if not run_as_user_id or (caller and str(run_as_user_id) == str(caller.id)):
            return None
        if caller is None:
            raise ParamError("view-as requires an authenticated caller")
        allowed = False
        if getattr(query, "report_id", None):
            owner_row = (await db.execute(
                select(Report.user_id).where(Report.id == str(query.report_id))
            )).first()
            if owner_row and str(owner_row[0]) == str(caller.id):
                allowed = True
        if not allowed and organization_id:
            from app.models.membership import Membership
            m = (await db.execute(
                select(Membership).where(
                    Membership.user_id == str(caller.id),
                    Membership.organization_id == str(organization_id),
                    Membership.deleted_at.is_(None),
                )
            )).scalars().first()
            if m and str(getattr(m, "role", "")) in ("admin", "owner"):
                allowed = True
        if not allowed:
            raise ParamError("view-as is limited to the report owner or an org admin")
        target = await db.get(User, str(run_as_user_id))
        if target is None:
            raise ParamError("view-as target user not found")
        # Target must be a member of the same org.
        if organization_id:
            from app.models.membership import Membership
            tm = (await db.execute(
                select(Membership.id).where(
                    Membership.user_id == str(target.id),
                    Membership.organization_id == str(organization_id),
                    Membership.deleted_at.is_(None),
                )
            )).first()
            if tm is None:
                raise ParamError("view-as target is not a member of this organization")
        return target

    async def _resolve_params_for_run(
        self,
        db: AsyncSession,
        specs: list[ParamSpec],
        request_params: Optional[dict],
        run_user: Optional[User],
        organization_id: Optional[str],
    ) -> dict:
        if not specs:
            if request_params:
                raise ParamError(
                    "this query declares no parameters but values were submitted"
                )
            return {}
        identity = await self._resolve_identity_for(db, run_user, organization_id)
        return resolve_param_values(specs, request_params, identity)

    async def create_query(
        self,
        db: AsyncSession,
        payload: QueryCreate,
        organization_id: Optional[str],
        user_id: Optional[str],
        commit: bool = True,
    ) -> Query:
        """Create a Query. If widget_id is not provided, create a widget under the given report_id.

        Note: For now, a Query always anchors to a Widget to avoid orphan Steps. If neither
        widget_id nor report_id is provided, this will raise a ValueError.

        commit=False only flushes (no commit, no refresh), for callers that
        create the query's step/visualization in the same transaction.
        """
        widget_id = payload.widget_id
        report_id = payload.report_id

        if not widget_id and not report_id:
            raise ValueError("widget_id or report_id is required to create a query")

        if not widget_id:
            # Validate report exists before creating a widget
            # Only the id is needed; don't pull Report's selectin graph.
            stmt = select(Report.id).where(Report.id == str(report_id))
            found_report_id = (await db.execute(stmt)).scalar_one_or_none()
            if found_report_id is None:
                raise ValueError("Report not found for creating widget")

            # Create a lightweight widget to anchor steps
            import uuid
            slug = str(uuid.uuid4())

            w = Widget(
                title=payload.title,
                slug=slug,
                report_id=str(found_report_id),
                status="draft",
            )
            db.add(w)
            await db.flush()
            widget_id = str(w.id)

        from app.services.bow_source_access import report_access
        bow_access = await report_access(db, report_id)
        q = Query(
            source_refs=[{"id": "builtin:bow", "version": 1}] if bow_access else None,
            title=payload.title,
            description=getattr(payload, "description", None),
            report_id=report_id,
            widget_id=widget_id,
            organization_id=organization_id,
            user_id=user_id,
            default_step_id=None,
        )
        db.add(q)
        if not commit:
            await db.flush()
            return q
        await db.commit()
        await db.refresh(q)
        return q

    async def get_query(
        self,
        db: AsyncSession,
        query_id: str,
        organization_id: Optional[str] = None,
    ) -> Optional[Query]:
        """Fetch a Query by id, scoped to the caller's organization.

        When ``organization_id`` is provided the read is constrained to that
        org so a query owned by a different organization is never returned
        (defense in depth — the route decorator also enforces this binding).
        """
        stmt = (
            select(Query)
            .options(
                lazyload("*"),
                selectinload(Query.visualizations).options(lazyload("*")),
                selectinload(Query.default_step).options(
                    lazyload("*"),
                    selectinload(Step.created_entity).options(lazyload("*")),
                ),
            )
            .where(Query.id == str(query_id))
            .where(Query.deleted_at.is_(None))
        )
        if organization_id:
            stmt = stmt.where(Query.organization_id == str(organization_id))
        return (await db.execute(stmt)).scalar_one_or_none()

    async def list_queries(
        self,
        db: AsyncSession,
        report_id: Optional[str] = None,
        artifact_id: Optional[str] = None,
        organization_id: Optional[str] = None,
    ) -> List[Query]:
        """List queries, optionally filtered by report_id, artifact_id, and/or organization_id.

        If artifact_id is provided, only returns queries for visualizations used by that artifact.
        """
        stmt = select(Query).options(
            lazyload("*"),
            selectinload(Query.visualizations).options(lazyload("*")),
            selectinload(Query.default_step).options(
                lazyload("*"),
                selectinload(Step.created_entity).options(lazyload("*")),
            ),
        ).where(Query.deleted_at.is_(None), Query.artifact_release_id.is_(None))
        if report_id:
            stmt = stmt.where(Query.report_id == str(report_id))
        if organization_id:
            stmt = stmt.where(Query.organization_id == str(organization_id))

        # If artifact_id provided, filter to only queries used by that artifact
        if artifact_id:
            from app.models.artifact import ArtifactVersion
            from app.models.visualization import Visualization

            artifact_result = await db.execute(
                select(ArtifactVersion.content).where(
                    ArtifactVersion.id == artifact_id,
                    ArtifactVersion.deleted_at.is_(None)
                )
            )
            artifact_content = artifact_result.scalar_one_or_none()
            if artifact_content:
                visualization_ids = artifact_content.get("visualization_ids", [])
                if visualization_ids:
                    # Get query_ids from visualizations
                    viz_result = await db.execute(
                        select(Visualization.query_id).where(Visualization.id.in_(visualization_ids))
                    )
                    query_ids_filter = [row[0] for row in viz_result.all() if row[0]]
                    if query_ids_filter:
                        stmt = stmt.where(Query.id.in_(query_ids_filter))
                    else:
                        # No matching queries, return empty
                        return []
                else:
                    # No visualization_ids in artifact, return empty
                    return []

        res = await db.execute(stmt)
        return res.scalars().all()

    async def get_last_runs(
        self,
        db: AsyncSession,
        query_ids: List[str],
    ) -> dict:
        """Latest executed step (success or error) per query, as
        ``{query_id: {status, status_reason, ran_at}}``.

        ``default_step`` cannot answer "when did this last run and did it
        work" — it only repoints on success, so a failing latest run stays
        hidden behind the last good one. Order by ``updated_at`` because a
        rerun mutates the existing step row in place instead of creating a
        new one. Draft steps never executed, so they are excluded.
        """
        if not query_ids:
            return {}
        rn = func.row_number().over(
            partition_by=Step.query_id,
            order_by=Step.updated_at.desc(),
        ).label("rn")
        sub = (
            select(
                Step.query_id,
                Step.status,
                Step.status_reason,
                Step.updated_at,
                rn,
            )
            .where(
                Step.query_id.in_([str(qid) for qid in query_ids]),
                Step.deleted_at.is_(None),
                Step.status.in_(("success", "error")),
            )
            .subquery()
        )
        rows = (await db.execute(select(sub).where(sub.c.rn == 1))).all()
        return {
            str(row.query_id): {
                "status": row.status,
                "status_reason": row.status_reason,
                "ran_at": row.updated_at,
            }
            for row in rows
        }

    async def delete_query(
        self,
        db: AsyncSession,
        query_id: str,
        organization_id: Optional[str] = None,
    ) -> bool:
        """Soft-delete a query and its visualizations.

        The artifact's ``content.visualization_ids`` is left untouched:
        list_queries resolves ids through live visualizations, so the
        deleted query's data simply stops appearing.
        """
        q = await self.get_query(db, query_id, organization_id=organization_id)
        if not q:
            return False
        now = datetime.utcnow()
        q.deleted_at = now
        for viz in (q.visualizations or []):
            viz.deleted_at = now
        await db.commit()
        return True

    async def run_existing_step(
        self,
        db: AsyncSession,
        step_id: str,
        current_user: Optional[User] = None,
        organization_id: Optional[str] = None,
    ) -> dict:
        """Execute code for an existing step and persist result, mirroring StepService.rerun_step.

        The step is bound to the caller's organization (via its widget's
        report) before any execution so a step owned by a different
        organization cannot be rerun. Raises ValueError on a cross-org or
        missing step, which the route surfaces as 404.
        """
        # Lazy import to avoid circular dependency at module load time
        from app.services.step_service import StepService
        step_service = StepService()
        if organization_id:
            step = await step_service.get_step_by_id(db, step_id)
            if step is None:
                raise ValueError("Step not found")
            rid = await step_report_id(db, step)
            report_org = await db.scalar(select(Report.organization_id).where(Report.id == rid)) if rid else None
            if report_org is None or str(report_org) != str(organization_id):
                raise ValueError("Step not found")
        step_schema = await step_service.rerun_step(db, step_id, current_user=current_user)
        return step_schema.model_dump()

    async def run_query_new_step(
        self,
        db: AsyncSession,
        query_id: str,
        request: QueryRunRequest,
        organization_id: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> Tuple[dict, str]:
        """Create a new Step under the query's widget, execute provided code, persist, and return step schema + step_id.

        This mirrors a lightweight fork-run flow: new step (draft) -> execute -> persist data.
        """
        if not (request.code or "").strip():
            raise ValueError("code is required for a builder run")
        # Load query & widget (scoped to the caller's org)
        q = await self.get_query(db, query_id, organization_id=organization_id)
        loadables = None  # set when the code runs; names its saved queries
        if not q:
            raise ValueError("Query not found")
        # The conversation, through the query's widget as always. Resolved
        # before anything is written: a query outside any conversation (a
        # published dashboard's copy) is not a builder target.
        report_id = await query_report_id(db, q, widget_first=True)
        if not report_id:
            raise ValueError("Report not found for step's widget")

        run_user_for_params = await db.get(User, user_id) if user_id else None

        # Parameter declarations: an explicit `parameters` list on the request
        # replaces the query's declared set (builder save from the Params
        # panel); otherwise the existing declarations apply. Declarations and
        # code must stay consistent — a declared-but-dead param would render a
        # control that does nothing.
        if request.parameters is not None:
            new_specs = [ParamSpec.model_validate(p) for p in (request.parameters or [])]
            names = [s.name for s in new_specs]
            dupes = sorted({n for n in names if names.count(n) > 1})
            if dupes:
                raise ParamError(f"duplicate parameter name(s): {', '.join(dupes)}")
            consistency = check_declarations_vs_code(request.code or "", new_specs)
            if consistency:
                raise ParamError("; ".join(consistency))
            await self._validate_options_sources(db, q, new_specs)
            prev_params = list(getattr(q, "parameters", None) or [])
            q.parameters = [s.model_dump() for s in new_specs]
            db.add(q)
            await db.commit()
            await db.refresh(q)
            specs = new_specs
            # Hand edits to declarations are invisible to the agent otherwise
            # (its context still holds the tool output that declared the old
            # set) — record a context-only session event. Agent-side saves
            # don't pass through here (they persist via update_query_parameters).
            diff = param_specs_diff(prev_params, q.parameters)
            if diff and getattr(q, "report_id", None):
                try:
                    from types import SimpleNamespace as _NS
                    from app.services.session_event_service import SessionEventService
                    from app.ai.context.session_events import QUERY_PARAMS_CHANGED
                    await SessionEventService.emit_safe(
                        db, report=_NS(id=str(q.report_id)), kind=QUERY_PARAMS_CHANGED,
                        user=run_user_for_params,
                        meta={"query_id": str(q.id), "query_title": q.title, **diff},
                        target_type="query", target_id=str(q.id),
                    )
                except Exception:
                    pass
        else:
            specs = parse_param_specs(getattr(q, "parameters", None))

        resolved_params = await self._resolve_params_for_run(
            db, specs, request.params, run_user_for_params, organization_id
        )

        # Create a new step under the widget
        from app.models.step import Step
        import uuid
        title = (request.title or q.title or "Untitled Query").strip()
        slug = f"step-{str(uuid.uuid4())[:8]}"

        # Clone previous step's data_model (and type) if available
        previous_step = None
        try:
            if getattr(q, "default_step_id", None):
                previous_step = await db.get(Step, str(q.default_step_id))
            if previous_step is None:
                prev_stmt = (
                    select(Step)
                    .where(Step.widget_id == str(q.widget_id))
                    .order_by(Step.created_at.desc())
                )
                res_prev = await db.execute(prev_stmt)
                previous_step = res_prev.scalars().first()
        except Exception:
            previous_step = None

        cloned_data_model = {}
        cloned_type: Optional[str] = None
        if previous_step is not None:
            try:
                cloned_data_model = copy.deepcopy(getattr(previous_step, "data_model", {}) or {})
            except Exception:
                cloned_data_model = (getattr(previous_step, "data_model", {}) or {})
            cloned_type = getattr(previous_step, "type", None)

        step = Step(
            title=title,
            slug=slug,
            status="draft",
            prompt="",
            code=request.code or "",
            description="",
            type=request.type or cloned_type or "table",
            data_model=(request.data_model or cloned_data_model or {}),
            widget_id=str(q.widget_id),
            query_id=str(q.id),
            applied_params=(resolved_params or None),
            # An edit of the previous code reads the files that code was given.
            source_files=await step_source_files(db, previous_step),
        )
        db.add(step)
        await db.commit()
        await db.refresh(step)
        try:

            # Execute code — load the report graph explicitly (lazy attribute
            # access on widget.report dies in async for freshly created widgets).
            report = (await db.execute(
                select(Report).options(*_report_execution_loads()).where(Report.id == report_id)
            )).scalar_one_or_none()
            if not report:
                raise ValueError("Report not found for step's widget")

            # Build ds_clients using construct_clients for multi-connection support.
            # Run as the user who triggered the run so user_required connections use
            # their credentials (or admin → system-cred fallback).
            from app.services.data_source_service import DataSourceService
            ds_service = DataSourceService()
            run_user = await db.get(User, user_id) if user_id else None
            ds_clients = {}
            run_sources = await self._report_data_sources(db, report, organization_id)
            for ds in run_sources:
                try:
                    ds_conns = await ds_service.construct_clients(db, ds, current_user=run_user)
                    ds_clients.update(ds_conns)
                except Exception:
                    continue
            # Pre-resolve any load_step()/load_entity() refs in the saved code so
            # reruns of code that reuses prior results keep working.
            from app.ai.code_execution.loadables import resolve_loadables_for_code, load_step_settings
            from app.models.organization import Organization
            org = await db.get(Organization, str(organization_id or report.organization_id)) if (organization_id or getattr(report, "organization_id", None)) else None
            usage_context = self._usage_context(organization_id, user_id, source="query_run", source_ref_id=query_id)
            from app.services.viewer_data_policy import report_has_company_policy
            company_filtered = await report_has_company_policy(db, report.id, report.organization_id)
            # Pass organization_settings so widget serialization honors the org's
            # limit_row_count instead of falling back to the hardcoded 1000-row cap.
            org_settings = await org.get_settings(db) if org else None
            _ls_enabled, _ = load_step_settings(org_settings)
            loadables = await resolve_loadables_for_code(
                db, org, report, run_user, step.code, enable_load_step=_ls_enabled
            )
            from app.data_sources.clients.bow_client import install_bow_client
            await install_bow_client(db, org, run_user, report, ds_clients)
            from app.ai.code_execution.sandbox_helpers import build_sandbox_helpers, llm_scope_for
            executor = StreamingCodeExecutor(organization_settings=org_settings, usage_context=usage_context,
                                             sandbox_helpers=build_sandbox_helpers(org_settings, run_sources, rerun=True,
                                                                                   llm_scope=llm_scope_for(org, run_user, report, step)))
            try:
                captured_queries: list = []
                excel_files = await files_for_code(db, step, step.code, report.files, run_sources)
                exec_df, execution_log, _ = await executor.execute_code_async(
                    code=step.code,
                    ds_clients=ds_clients,
                    excel_files=excel_files,
                    loadables=loadables,
                    captured_queries=captured_queries,
                    params=resolved_params,
                )
                identity_err = verify_identity_binds_in_queries(
                    captured_queries, resolved_params, specs
                )
                if identity_err:
                    raise ParamError(identity_err)
                df = executor.format_df_for_widget(exec_df)
                # Persist results on the new step
                step.data = {} if company_filtered else df
                step.status = "success"
            except Exception as e:
                # Mark step as error and surface message to client
                step.status = "error"
                try:
                    step.status_reason = str(e)
                except Exception:
                    step.status_reason = "Execution failed"
            finally:
                db.add(step)
                await db.commit()
                await db.refresh(step)
                await flush_usage(usage_context)

        except asyncio.CancelledError:
            # The user stopped this save (query_run_service): it leaves no
            # step behind, not even the draft created above.
            await self._discard_stopped_step(db, step)
            raise

        # If this save originated from a tool execution, update it to point to the latest step
        try:
            if getattr(request, "tool_execution_id", None):
                from app.models.tool_execution import ToolExecution  # lazy import to avoid circulars at import time
                te = await db.get(ToolExecution, str(request.tool_execution_id))
                # Only a tool execution of this query's own report is updated.
                if te is not None:
                    from app.models.agent_execution import AgentExecution
                    from app.models.completion import Completion
                    ae = await db.get(AgentExecution, str(te.agent_execution_id))
                    te_report_id = ae.report_id if ae is not None else None
                    if ae is not None and not te_report_id:
                        te_report_id = (await db.execute(
                            select(Completion.report_id).where(Completion.id == ae.completion_id)
                        )).scalar_one_or_none()
                    if not te_report_id or str(te_report_id) != str(report_id):
                        te = None
                if te is not None:
                    te.created_step_id = str(step.id)
                    if not getattr(te, "created_widget_id", None):
                        te.created_widget_id = str(q.widget_id)
                    db.add(te)
                    await db.commit()
                    await db.refresh(te)
        except Exception:
            # best-effort; do not block the main response on TE update
            pass

        # If execution succeeded, set this step as the query's default step
        if step.status == "success":
            try:
                # Refresh query instance to ensure it's attached
                await db.refresh(q)
                q.default_step_id = str(step.id)
                db.add(q)
                await db.commit()
                await db.refresh(q)
            except Exception:
                # If we fail to update default step, do not block the main response
                pass

        step_schema = _enrich_step_schema(step, StepSchema.from_orm(step))
        if company_filtered and step.status == "success":
            step_schema.data = df
        step_dict = step_schema.model_dump() if hasattr(step_schema, 'model_dump') else step_schema.dict()
        # The saved queries the code read (load_entity), for the editor to name;
        # the route lifts this off the step.
        step_dict["saved_queries"] = list(getattr(loadables, "saved_queries", None) or [])
        return (QuerySchema.model_validate(q).model_dump(), step_dict)

    @staticmethod
    async def _discard_stopped_step(db: AsyncSession, step: Step) -> None:
        """Delete the draft step of a save the user stopped. Best effort: the
        session may be unusable after the cancellation, then a fresh one does it."""
        step_id = str(step.id)
        try:
            await db.rollback()
            await db.execute(delete(Step).where(Step.id == step_id))
            await db.commit()
            return
        except Exception:
            logger.debug("Discarding stopped step %s on the request session failed", step_id, exc_info=True)
        try:
            async with async_session_maker() as fresh:
                await fresh.execute(delete(Step).where(Step.id == step_id))
                await fresh.commit()
        except Exception:
            logger.warning("Could not discard the draft step %s of a stopped save", step_id, exc_info=True)

    async def run_query_viewer(
        self,
        db: AsyncSession,
        query_id: str,
        request: QueryRunRequest,
        organization_id: Optional[str] = None,
        user_id: Optional[str] = None,
        reader_credentials: bool = False,
    ) -> dict:
        """Viewer-execute: run the query's default step code with param values.

        `reader_credentials` (collab01's draft page): always the caller's own
        credentials, whatever the conversation's sharing mode says -- an
        editor previewing another editor's version runs it as themselves.

        Creates NO new Step. The result is cached per
        (step, viewer, params_fingerprint) on step_user_results, so a repeat
        request with the same values never re-executes. Identity params are
        resolved server-side from the caller's session (or the audited
        view-as target); identity-locked values submitted by the client are
        rejected upstream in resolve_param_values.
        """
        q = await self.get_query(db, query_id, organization_id=organization_id)
        if not q:
            raise ValueError("Query not found")

        # Resolve the default step (the version dashboards render).
        step = None
        if q.default_step_id:
            step = await db.get(Step, str(q.default_step_id))
        if step is None:
            res = await db.execute(
                select(Step)
                .where(Step.widget_id == str(q.widget_id), Step.status == "success")
                .order_by(Step.created_at.desc())
            )
            step = res.scalars().first()
        if step is None or not (step.code or "").strip():
            raise ValueError("Query has no runnable step")
        # Refused before the cached-result shortcut below: a step outside any
        # conversation (a published dashboard's copy) is not run or served here.
        step_report = await step_report_id(db, step)
        if step_report is None:
            raise ValueError("Report not found for step's widget")

        caller = await db.get(User, user_id) if user_id else None
        if caller is None:
            raise ParamError("viewer run requires an authenticated user")

        specs = parse_param_specs(getattr(q, "parameters", None))

        # View-as: identity params resolve as the target member; results are
        # cached under the CALLER's user_id so the target's own cache is never
        # touched by a preview.
        run_as = await self._resolve_run_as_user(
            db, q, caller, organization_id, request.run_as_user_id
        )
        identity_user = run_as or caller

        identity = await self._resolve_identity_for(db, identity_user, organization_id)
        resolved = resolve_param_values(specs, request.params, identity)
        fingerprint = params_fingerprint(resolved)
        if run_as is not None:
            # Distinct cache slot per impersonated identity, still keyed to
            # the caller.
            fingerprint = params_fingerprint({**resolved, "__view_as__": str(run_as.id)})

        from datetime import datetime as _dt

        from app.services.viewer_result_store import find_viewer_result
        from app.services.viewer_data_policy import report_has_company_policy
        company_filtered = await report_has_company_policy(db, step_report, organization_id)
        if company_filtered and specs:
            # Persisted parameter defaults and option labels can contain the publisher's data.
            raise ValueError("Stored parameters are unavailable on a company-filtered report")
        existing = None if company_filtered else await find_viewer_result(
            db, step_id=step.id, user_id=caller.id, params_fingerprint=fingerprint)

        # Freshness: a cached slice is stale once the step OR any loadable
        # upstream (load_step/load_entity dependency) has refreshed past it.
        step_updated = getattr(step, "updated_at", None)
        try:
            from app.services.identity_taint import step_identity_scope
            _, upstream_refresh = await step_identity_scope(db, step)
        except Exception:
            upstream_refresh = None
        freshness_floor = step_updated
        if upstream_refresh is not None and (
            freshness_floor is None or upstream_refresh > freshness_floor
        ):
            freshness_floor = upstream_refresh
        cache_fresh = (
            existing is not None
            and existing.status == "success"
            and getattr(existing, "stale_at", None) is None  # marked stale by a refresh
            and not request.force_refresh
            and (
                freshness_floor is None
                or existing.last_run_at is None
                or existing.last_run_at >= freshness_floor
            )
        )
        # Whether the report runs on a row-filtered relation: asked by the
        # cache check below and by the choice of credentials, of the same
        # sources (report_run_data_source_ids, the report-wide rule -- it holds
        # this step's), and resolved at most once for this run.
        reads_rls: list[bool] = []

        async def report_reads_rls() -> bool:
            if not reads_rls:
                from app.services.viewer_data_policy import _any_rls_relation, report_run_data_source_ids
                reads_rls.append(await _any_rls_relation(
                    db, await report_run_data_source_ids(db, str(step_report))))
            return reads_rls[0]

        if cache_fresh and existing.executed_as == "creator":
            # A result run under the owner's credentials on a report that
            # reads a row-filtered relation is the owner's slice: run again.
            cache_fresh = not await report_reads_rls()
        from app.services.bow_source_access import assert_read_report, report_access
        bow_report_id = await query_report_id(db, q)
        bow_access = await report_access(db, bow_report_id)
        await assert_read_report(db, bow_report_id, caller)
        if cache_fresh and not bow_access:
            return {
                "data": existing.data or {},
                "applied_params": resolved,
                "cached": True,
                "status": "success",
                "step_id": str(step.id),
            }

        # Execute the default step's code with the resolved values, as the
        # caller (their credentials on user-scoped connections). Load the
        # report graph explicitly — lazy attribute access dies in async.
        report = (await db.execute(
            select(Report).options(*_report_execution_loads()).where(Report.id == step_report)
        )).scalar_one_or_none()
        if report is None:
            raise ValueError("Report not found for step's widget")

        # Whose CREDENTIALS execute: mirror the viewer-rerun policy.
        # 'creator' share mode runs under the report owner's credentials (the
        # personalization tier: identity params still bind the CALLER); RLS
        # relations force viewer credentials; owners always run as themselves.
        credential_user = caller
        identity_mode = report.shared_run_identity if report.shared_run_identity in ('viewer', 'creator') else 'viewer'
        if reader_credentials:
            identity_mode = 'viewer'
        if identity_mode == 'creator' and str(caller.id) != str(report.user_id) and not bow_access:
            if await report_reads_rls():
                identity_mode = 'viewer'
        if identity_mode == 'creator' and str(caller.id) != str(report.user_id) and not bow_access:
            from app.models.membership import Membership
            member = (await db.execute(
                select(Membership.id).where(
                    Membership.user_id == str(caller.id),
                    Membership.organization_id == str(report.organization_id),
                    Membership.deleted_at.is_(None),
                ).limit(1)
            )).first()
            if member is not None:
                owner = await db.get(User, str(report.user_id))
                if owner is not None:
                    credential_user = owner

        from app.services.data_source_service import DataSourceService
        ds_service = DataSourceService()
        ds_clients = {}
        ds_errors = []
        run_sources = await self._report_data_sources(db, report, organization_id)
        for ds in run_sources:
            try:
                # Each connection builds on its own: a viewer missing one
                # connection's credential still gets its sibling connections.
                # Row-level security filters for the caller, whoever's
                # credentials run (View-as keeps filtering for the caller).
                ds_conns = await ds_service.construct_clients(
                    db, ds, current_user=credential_user, connection_errors=[],
                    row_filter_user=caller,
                )
                ds_clients.update(ds_conns)
            except Exception as e:
                ds_errors.append(str(getattr(e, "detail", None) or e))
                from app.services.access_errors import needs_credentials
                if needs_credentials(e):
                    ds_clients.update(getattr(e, "unavailable_clients", None) or {})
                continue
        if not ds_clients and ds_errors:
            raise ParamError("; ".join(ds_errors[:2]))

        from app.ai.code_execution.loadables import resolve_loadables_for_code, load_step_settings
        from app.models.organization import Organization
        org = await db.get(Organization, str(organization_id or report.organization_id)) \
            if (organization_id or getattr(report, "organization_id", None)) else None
        org_settings = await org.get_settings(db) if org else None
        _ls_enabled, _ = load_step_settings(org_settings)
        loadables = await resolve_loadables_for_code(
            db, org, report, caller, step.code, enable_load_step=_ls_enabled
        )
        usage_context = self._usage_context(
            organization_id, str(caller.id), source="query_viewer_run", source_ref_id=query_id
        )
        from app.data_sources.clients.bow_client import install_bow_client
        await install_bow_client(db, org, caller, report, ds_clients)
        from app.ai.code_execution.sandbox_helpers import build_sandbox_helpers, llm_scope_for
        executor = StreamingCodeExecutor(
            organization_settings=org_settings, usage_context=usage_context,
            sandbox_helpers=build_sandbox_helpers(org_settings, run_sources, rerun=True,
                                                                               llm_scope=llm_scope_for(org, caller, report, step)),
        )
        captured_queries: list = []
        try:
            code = step.code
            if company_filtered:
                from app.data_sources.fabric_company_rls import shared_query_code
                from app.services.protected_dashboard import entity_reference
                ref = entity_reference(code)
                if ref and ref in getattr(loadables, "protected_entities", {}):
                    code = f"def generate_df(ds_clients, excel_files):\n    return load_entity({ref!r})"
                else:
                    code = shared_query_code(code, ds_clients)
            exec_df, execution_log, _ = await executor.execute_code_async(
                code=code,
                ds_clients=ds_clients,
                excel_files=await files_for_code(db, step, code, report.files, run_sources),
                loadables=loadables,
                captured_queries=captured_queries,
                params=resolved,
            )
            identity_err = verify_identity_binds_in_queries(
                captured_queries, resolved, specs
            )
            if identity_err:
                raise ParamError(identity_err)
            df = executor.format_df_for_widget(exec_df)
            status, status_reason = "success", None
        except ParamError:
            raise
        except Exception as e:
            df, status, status_reason = None, "error", str(e)
            # Same treatment as the dashboard's viewer run: a per-dataset
            # refusal becomes "no access", never the provider's raw text.
            from app.services.access_errors import (CREDENTIALS_REQUIRED_REASON, NO_ACCESS_REASON,
                                                    is_access_denied, needs_credentials)
            if is_access_denied(status_reason):
                status_reason = NO_ACCESS_REASON
            elif needs_credentials(e):
                status_reason = CREDENTIALS_REQUIRED_REASON
        finally:
            await flush_usage(usage_context)

        # Upsert the per-viewer cached result. Errors are not cached — a
        # failed run must not pin a viewer to an error until force_refresh.
        if status == "success":
            if not company_filtered:
                from app.services.viewer_result_store import store_viewer_result
                await store_viewer_result(
                    db, step_id=str(step.id), user_id=str(caller.id),
                    organization_id=str(organization_id or report.organization_id),
                    report_id=str(report.id), params_fingerprint=fingerprint,
                    status="success", status_reason=None, data=df,
                    applied_params=dict(resolved) if resolved else None,
                    executed_as="creator" if str(credential_user.id) != str(caller.id) else "viewer",
                    last_run_at=_dt.utcnow(),
                )
            return {
                "data": df or {},
                "applied_params": resolved,
                "cached": False,
                "status": "success",
                "step_id": str(step.id),
            }
        return {
            "data": {},
            "applied_params": resolved,
            "cached": False,
            "status": "error",
            "error": status_reason,
            "error_code": _no_access_code(status_reason),
            "step_id": str(step.id),
        }

    async def get_default_step_for_query(
        self,
        db: AsyncSession,
        query_id: str,
        organization_id: Optional[str] = None,
        viewer_user_id: Optional[str] = None,
    ) -> Optional[StepSchema]:
        """Return the default step for a query, or a reasonable fallback.

        Priority:
        1) Query.default_step_id
        2) Latest successful step by widget
        3) Latest step by widget

        served_steps.served_steps mirrors this resolution so report reruns
        and the viewer policy see exactly what dashboards render — keep them in
        sync.

        Scoped to the caller's organization: a query owned by a different
        org returns None (and the route decorator returns 404 first).

        When `viewer_user_id` is set and that user is not the report owner,
        a per-viewer result row (step_user_results, written by the shared-
        artifact "Run" flow) overlays the shared Step.data snapshot.
        """
        q = await self.get_query(db, query_id, organization_id=organization_id)
        if not q:
            return None

        from app.models.step import Step

        step = None
        # If default_step_id is set, use it
        if q.default_step_id:
            stmt = select(Step).where(Step.id == str(q.default_step_id))
            res = await db.execute(stmt)
            step = res.scalar_one_or_none()
        if step is None and not q.default_step_id:
            # Latest successful step for the widget
            stmt_success = (
                select(Step)
                .where(Step.widget_id == str(q.widget_id), Step.status == "success")
                .order_by(Step.created_at.desc())
            )
            res_success = await db.execute(stmt_success)
            step = res_success.scalars().first()
            if step is None:
                # Fallback: latest step
                stmt_latest = (
                    select(Step)
                    .where(Step.widget_id == str(q.widget_id))
                    .order_by(Step.created_at.desc())
                )
                res_latest = await db.execute(stmt_latest)
                step = res_latest.scalars().first()
        if step is None:
            return None

        schema = _enrich_step_schema(step, StepSchema.from_orm(step))
        schema = await self._overlay_viewer_result(db, q, step, schema, viewer_user_id)
        return schema

    async def _validate_options_sources(self, db: AsyncSession, q: Query, specs) -> None:
        """Validate options_source references on save.

        The source must be another query in the SAME report (the filter-space
        pattern: 'Genres' feeds the genre control of 'Albums by Genre'), and
        the named columns must exist in its default-step result when one has
        run. A broken reference saved silently would render an empty control
        that looks like a data bug.
        """
        for spec in specs:
            src = getattr(spec, "options_source", None)
            if src is None:
                continue
            if str(src.query_id) == str(q.id):
                raise ParamError(
                    f"param '{spec.name}': options_source must reference a different "
                    "query — a control cannot take its choices from the query it filters"
                )
            row = (await db.execute(
                select(Query).options(
                    lazyload("*"),
                    selectinload(Query.default_step).options(lazyload("*")),
                ).where(
                    Query.id == str(src.query_id),
                    Query.report_id == str(q.report_id),
                )
            )).scalar_one_or_none()
            if row is None:
                raise ParamError(
                    f"param '{spec.name}': options_source query {src.query_id} "
                    "not found in this report"
                )
            step = getattr(row, "default_step", None)
            data = (getattr(step, "data", None) or {}) if step is not None else {}
            cols = {
                str(c.get("field") or c.get("headerName") or "")
                for c in (data.get("columns") or []) if isinstance(c, dict)
            }
            if cols:
                for col in filter(None, (src.value_column, src.label_column)):
                    if col not in cols:
                        raise ParamError(
                            f"param '{spec.name}': column '{col}' not found in "
                            f"options query '{row.title}' (has: {', '.join(sorted(cols))})"
                        )

    async def annotate_credential_scope(
        self,
        db: AsyncSession,
        q: Query,
        schema,
        memo: Optional[dict] = None,
    ):
        """Set schema.credential_scoped: does this query's report read a
        user-scoped (delegated) connection? The View-as UI keys its "identity
        params only — source rows still run with your credentials" note off
        this. Pass one `memo` dict across a whole list to collapse repeat
        report/org lookups."""
        report_id = await query_report_id(db, q)
        if not report_id:
            return schema
        memo = memo if memo is not None else {}
        org_key = f"org:{report_id}"
        if org_key not in memo:
            row = (await db.execute(
                select(Report.organization_id).where(Report.id == str(report_id))
            )).first()
            memo[org_key] = str(row[0]) if row and row[0] else None
        step = getattr(q, "default_step", None)
        code = getattr(step, "code", None) if step is not None else None
        from app.services.viewer_data_policy import sources_credential_scoped
        schema.credential_scoped = await sources_credential_scoped(
            db, str(report_id), fallback_org_id=memo[org_key], code=code, memo=memo,
        )
        return schema

    async def overlay_viewer_on_query_schema(
        self,
        db: AsyncSession,
        q: Query,
        schema,
        viewer_user_id: Optional[str],
    ):
        """Apply the per-viewer step-data policy to a QuerySchema's embedded
        default_step before it is returned.

        list_queries / get_query serialize the query's default_step
        (lazy="selectin") straight from the ORM, which carries the shared
        Step.data snapshot. A non-owner reading a report whose snapshot is
        credential-differentiated (viewer-identity on a user-scoped source, or
        an RLS relation) must get their own result or nothing — never the
        creator's rows. Reuse the single resolve_step_data authority via
        _overlay_viewer_result; it is a no-op for owners and plain reports.
        """
        step_schema = getattr(schema, "default_step", None)
        if step_schema is None or getattr(q, "default_step", None) is None:
            return schema
        schema.default_step = await self._overlay_viewer_result(
            db, q, q.default_step, step_schema, viewer_user_id
        )
        return schema

    async def _overlay_viewer_result(
        self,
        db: AsyncSession,
        q: Query,
        step,
        schema: StepSchema,
        viewer_user_id: Optional[str],
    ) -> StepSchema:
        """Overlay a non-owner viewer's own step result over the shared
        snapshot, via the single resolve_step_data authority."""
        if not viewer_user_id:
            return schema
        report_id = await query_report_id(db, q)
        if report_id is None:
            # A published dashboard's copy, or an orphan: no conversation whose
            # policy could grant the snapshot, so nothing is served.
            schema.viewer_result = None
            schema.data = {}
            schema.snapshot_withheld = True
            schema.applied_params = None
            schema.code = ""
            return schema

        owner_row = (await db.execute(
            select(Report.user_id, Report.shared_run_identity, Report.organization_id)
            .where(Report.id == str(report_id))
        )).first()
        if not owner_row or str(owner_row[0]) == str(viewer_user_id):
            return schema

        # Minimal report context for the accessor (avoids re-loading the row).
        # organization_id must travel too: the withholding policy's org-level
        # fallback (DS-less chat reports) keys off it.
        report_ctx = SimpleNamespace(
            id=str(report_id), user_id=str(owner_row[0]), shared_run_identity=owner_row[1],
            organization_id=str(owner_row[2]) if owner_row[2] else None,
        )
        viewer = SimpleNamespace(id=str(viewer_user_id))
        from app.services.viewer_data_policy import resolve_step_data
        resolution = await resolve_step_data(db, step, report_ctx, viewer)

        schema.viewer_result = resolution.viewer_result
        schema.data = resolution.data
        schema.snapshot_withheld = resolution.withheld
        # Same boundary as data/code: applied_params carries the identity the
        # snapshot was materialized under, which is not this accessor's.
        from app.services.viewer_data_policy import redact_applied_params
        schema.applied_params = redact_applied_params(
            getattr(step, "applied_params", None),
            getattr(q, "parameters", None),
            withheld=resolution.withheld,
        )
        if resolution.withheld:
            # No code either — SQL leaks schema/table/filter details.
            schema.code = ""
        return schema

    async def preview_query_code(
        self,
        db: AsyncSession,
        query_id: str,
        request: QueryRunRequest,
        organization_id: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> dict:
        """Execute provided code in the context of the query's widget/report without persisting a step."""
        # This path needs the widget's report plus its execution inputs. Keep
        # the general query read projection narrow, and opt into only that
        # relationship graph here so async code never falls back to lazy IO.
        stmt = select(Query).options(lazyload("*")).where(Query.id == str(query_id))
        if organization_id:
            stmt = stmt.where(Query.organization_id == str(organization_id))
        q = (await db.execute(stmt)).scalar_one_or_none()
        if not q:
            raise ValueError("Query not found")

        rid = await query_report_id(db, q, widget_first=True)
        report = (await db.execute(
            select(Report).options(*_report_execution_loads()).where(Report.id == rid)
        )).scalar_one_or_none() if rid else None
        if not report:
            raise ValueError("Report not found for query's widget")

        # Build ds_clients using construct_clients for multi-connection support.
        # Run as the user who triggered the preview so user_required connections
        # use their credentials (or admin → system-cred fallback).
        from app.services.data_source_service import DataSourceService
        ds_service = DataSourceService()
        run_user = await db.get(User, user_id) if user_id else None
        ds_clients = {}
        run_sources = await self._report_data_sources(db, report, organization_id)
        for ds in run_sources:
            try:
                ds_conns = await ds_service.construct_clients(db, ds, current_user=run_user)
                ds_clients.update(ds_conns)
            except Exception:
                continue
        usage_context = self._usage_context(organization_id, user_id, source="query_preview", source_ref_id=query_id)
        # Pass organization_settings so widget serialization honors the org's
        # limit_row_count instead of falling back to the hardcoded 1000-row cap.
        from app.models.organization import Organization
        org = await db.get(Organization, str(organization_id or report.organization_id)) if (organization_id or getattr(report, "organization_id", None)) else None
        org_settings = await org.get_settings(db) if org else None
        from app.data_sources.clients.bow_client import install_bow_client
        await install_bow_client(db, org, run_user, report, ds_clients)
        from app.ai.code_execution.sandbox_helpers import build_sandbox_helpers, llm_scope_for
        executor = StreamingCodeExecutor(organization_settings=org_settings, usage_context=usage_context,
                                         sandbox_helpers=build_sandbox_helpers(org_settings, run_sources, rerun=True,
                                                                               llm_scope=llm_scope_for(org, run_user, report, None, enforce=True)))

        # Params: an explicit declarations list on the request is validated
        # against the code (same rule as a builder save); otherwise the
        # query's stored declarations apply.
        if request.parameters is not None:
            preview_specs = [ParamSpec.model_validate(p) for p in (request.parameters or [])]
            consistency = check_declarations_vs_code(request.code or "", preview_specs)
            if consistency:
                raise ParamError("; ".join(consistency))
        else:
            preview_specs = parse_param_specs(getattr(q, "parameters", None))
        resolved_params = await self._resolve_params_for_run(
            db, preview_specs, request.params, run_user, organization_id
        )

        # Resolve load_step()/load_entity() refs the way a save does, so a run
        # of code that reads a saved query works and names it.
        from app.ai.code_execution.loadables import resolve_loadables_for_code, load_step_settings
        _ls_enabled, _ = load_step_settings(org_settings)
        loadables = await resolve_loadables_for_code(
            db, org, report, run_user, request.code or "", enable_load_step=_ls_enabled
        )
        saved_queries = list(getattr(loadables, "saved_queries", None) or [])

        try:
            saved_step = await db.get(Step, str(q.default_step_id)) if q.default_step_id else None
            excel_files = await files_for_code(db, saved_step, request.code, report.files, run_sources)
            exec_df, execution_log, _ = await executor.execute_code_async(
                code=request.code or "",
                ds_clients=ds_clients,
                excel_files=excel_files,
                loadables=loadables,
                params=resolved_params,
            )
            df = executor.format_df_for_widget(exec_df)
            return {"preview": df, "execution_log": execution_log, "applied_params": resolved_params,
                    "saved_queries": saved_queries}
        except Exception as e:
            # Surface error to client for preview display
            return {"preview": None, "error": str(e), "saved_queries": saved_queries}
        finally:
            await flush_usage(usage_context)

    def _usage_context(
        self,
        organization_id: Optional[str],
        user_id: Optional[str],
        *,
        source: str,
        source_ref_id: Optional[str] = None,
    ) -> Optional[UsageLimitContext]:
        if not organization_id or not user_id:
            return None
        return UsageLimitContext(
            organization_id=str(organization_id),
            user_id=str(user_id),
            source=source,
            source_ref_id=source_ref_id,
            session_maker=async_session_maker,
        )
