import logging
from datetime import datetime
from app.models.step import Step

from app.schemas.step_schema import StepCreate, StepSchema
from app.models.widget import Widget
import uuid
import pandas as pd
from sqlalchemy.orm import lazyload, selectinload

from app.models.completion import Completion
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from typing import Optional
from app.models.report import Report
from app.services.exec_context import ExecContext
from app.services.row_owner import step_report_id
from app.models.user import User

logger = logging.getLogger(__name__)




class StepService:

    def __init__(self):
        pass

    async def get_step_by_id(self, db: AsyncSession, step_id: str):
        result = await db.execute(
            select(Step).options(
                selectinload(Step.widget)
                .selectinload(Widget.report)
                .selectinload(Report.data_sources),
                selectinload(Step.widget)
                .selectinload(Widget.report)
                .selectinload(Report.files)
            ).filter(Step.id == step_id)
        )
        step = result.scalar_one_or_none()
        return step

    async def export_step_authorized(
        self, db: AsyncSession, step_id: str, current_user: User, organization
    ) -> tuple[pd.DataFrame, Step]:
        """Authorize and resolve a step export for a specific user.

        The raw export route historically had NO object-level check — any
        authenticated user could pull any step's rows by id (IDOR). Gate it
        like the read surface: the step's report must be in the caller's org
        and visible to them (owner / org-admin / artifact visibility), and the
        rows they get are what resolve_step_data grants — their own run, the
        shared snapshot, or (withheld) a 403. Never the raw creator snapshot
        for a strict-mode viewer.
        """
        from app.errors import AppError, ErrorCode
        from app.services.viewer_data_policy import resolve_step_data

        step = await self.get_step_by_id(db, step_id)
        if not step:
            raise AppError.not_found(ErrorCode.REPORT_NOT_FOUND, "Step not found")

        report = await self._step_report(db, step)
        if report is None or str(report.organization_id) != str(organization.id):
            # Cross-org / orphan / a published dashboard's copy → indistinguishable from not-found.
            raise AppError.not_found(ErrorCode.REPORT_NOT_FOUND, "Step not found")

        await self._authorize_report_view(db, report, current_user, organization)

        resolution = await resolve_step_data(db, step, report, current_user)
        if resolution.withheld:
            raise AppError.forbidden(
                ErrorCode.ACCESS_DENIED,
                "This dashboard shows data based on your access — run it to export your own data",
            )
        return self._df_from_step_data(resolution.data), step

    async def get_step_authorized(self, db: AsyncSession, step_id: str, current_user: User, organization):
        """Load a step for display, with the same gate as export: the step's
        report must be in the caller's org and viewable by them. A non-owner
        gets the viewer data policy, same as the query read path: their own
        rows (or none when the snapshot is withheld), no code when withheld,
        and applied_params without the creator's identity-derived values.
        Returns a StepSchema; the Step row itself is never modified."""
        from app.errors import AppError, ErrorCode
        from app.models.query import Query
        from app.schemas.step_schema import StepSchema
        from app.services.viewer_data_policy import resolve_step_data, redact_applied_params

        step = await self.get_step_by_id(db, step_id)
        report = await self._step_report(db, step) if step else None
        if report is None or str(report.organization_id) != str(organization.id):
            raise AppError.not_found(ErrorCode.REPORT_NOT_FOUND, "Step not found")
        await self._authorize_report_view(db, report, current_user, organization)

        schema = StepSchema.from_orm(step)
        if str(report.user_id) == str(current_user.id):
            return schema

        resolution = await resolve_step_data(db, step, report, current_user)
        parameters = (await db.execute(
            select(Query.parameters).where(Query.id == step.query_id)
        )).scalar_one_or_none() if step.query_id else None
        update = {
            "data": resolution.data,
            "viewer_result": resolution.viewer_result,
            "snapshot_withheld": resolution.withheld,
            # Same boundary as data/code: the snapshot's params carry the
            # creator's identity, not this reader's.
            "applied_params": redact_applied_params(
                getattr(step, "applied_params", None), parameters, withheld=resolution.withheld,
            ),
        }
        if resolution.withheld:
            # No code either — SQL leaks schema/table/filter details.
            update["code"] = ""
        return schema.model_copy(update=update)

    async def _authorize_report_view(self, db: AsyncSession, report, current_user: User, organization) -> None:
        """Raise unless current_user may view `report` (owner / org full-admin /
        artifact visibility). Mirrors the artifact GET gate."""
        from app.errors import AppError, ErrorCode
        from app.core.permission_resolver import resolve_permissions, FULL_ADMIN
        from app.services.report_service import ReportService

        if current_user is not None and str(report.user_id) == str(current_user.id):
            return
        # Org full-admins keep read-any (same bypass as the permissions decorator).
        if current_user is not None:
            resolved = await resolve_permissions(db, str(current_user.id), str(organization.id))
            if FULL_ADMIN in resolved.org_permissions:
                # Except a report that used someone else's private connection.
                from app.services import private_content
                if not await private_content.admin_read_blocked(db, report.id, current_user):
                    return
        try:
            await ReportService()._check_visibility(db, report, 'artifact_visibility', current_user)
        except Exception:
            raise AppError.forbidden(ErrorCode.ACCESS_DENIED, "You don't have access to this report")

    def _df_from_step_data(self, data) -> pd.DataFrame:
        if not data or 'rows' not in data or 'columns' not in data:
            return pd.DataFrame()
        rows = data.get('rows', [])
        columns = data.get('columns', [])
        if not rows or not columns:
            return pd.DataFrame()
        headers = [col.get('headerName', col.get('field', '')) for col in columns if 'field' in col]
        fields = [col['field'] for col in columns if 'field' in col]
        return pd.DataFrame([[row.get(f) for f in fields] for row in rows], columns=headers)

    async def export_step_to_csv(self, db: AsyncSession, step_id: str) -> tuple[pd.DataFrame, Step]:
        step = await self.get_step_by_id(db, step_id)
        if not step:
            raise ValueError(f"Step {step_id} not found")

        return self.data_to_dataframe(step.data), step

    @staticmethod
    def data_to_dataframe(data: Optional[dict]) -> pd.DataFrame:
        """A step payload ({rows, columns}) as the export DataFrame."""
        if not data or 'rows' not in data or 'columns' not in data:
            return pd.DataFrame()

        rows = data.get('rows', [])
        columns = data.get('columns', [])

        if not rows or not columns:
            return pd.DataFrame()

        headers = [col.get('headerName', col.get('field', '')) for col in columns if 'field' in col]
        fields = [col['field'] for col in columns if 'field' in col]

        data_for_df = []
        for row in rows:
            data_for_df.append([row.get(field) for field in fields])

        return pd.DataFrame(data_for_df, columns=headers)

    async def create_step(self, db: AsyncSession, widget_id: str, completion_id: str) -> StepSchema:

        widget = await db.execute(select(Widget).filter(Widget.id == widget_id))
        widget = widget.scalar_one_or_none()
        if not widget:
            raise ValueError("Widget not found")
        

        # code_context = self._build_code_context(completion)
        completion = await db.execute(select(Completion).filter(Completion.id == completion_id))
        completion = completion.scalar_one_or_none()
        if not completion:
            raise ValueError("Completion not found")
        
        # Ensure the completion is fully loaded
        if completion.report is None:
            await db.refresh(completion)  # Refresh to load the report if it's lazy-loaded
        
        step_data = StepCreate(
            prompt=completion.prompt["content"],
            widget_id=widget.id,
            code="hello world",
            title="Step {uuid}".format(uuid=uuid.uuid4().hex[:4]),
            slug="step-{uuid}".format(uuid=uuid.uuid4().hex[:4]),
            status="published",
            data={"key": "value"},
            type="table",
            data_model={"key": "value"},
        )

        try:
            step = Step(**step_data.dict())
            
            db.add(step)
            await db.commit()
            await db.refresh(step)

        except Exception as e:
            logger.info(f"Error creating Step object: {e}")
            raise
        
        step_schema = StepSchema.from_orm(step)

        return step_schema
    
    async def _load_step_for_rerun(
        self,
        db: AsyncSession,
        step_id: str,
        report: Optional[Report] = None,
    ) -> tuple[Step, Report]:
        """Load a step (and its report) for re-execution."""
        if report is not None:
            result = await db.execute(
                select(Step)
                .options(
                    lazyload("*"),
                    # lazyload("*") cancels the mapper's lazy="selectin" on
                    # Step.query too, and param resolution needs
                    # query.parameters — an async lazy load here would raise
                    # MissingGreenlet. Load it explicitly, columns only.
                    selectinload(Step.query).options(lazyload("*")),
                )
                .filter(Step.id == step_id)
            )
            step = result.scalar_one_or_none()
        else:
            step = await self.get_step_by_id(db, step_id)
        if not step:
            raise ValueError("Step not found")

        if report is None:
            report = await self._step_report(db, step)
        if not report:
            raise ValueError("Report not found")
        return step, report

    async def _step_report(self, db: AsyncSession, step: Step) -> Optional[Report]:
        """The conversation a step belongs to; None for a published dashboard's
        copy or an orphan (app/services/row_owner.py). get_step_by_id already
        loaded the widget's report, so this is usually an identity-map hit."""
        rid = await step_report_id(db, step)
        return await db.get(Report, rid) if rid else None

    def _step_param_specs(self, step: Step) -> list:
        """The param specs the step's query declares; [] when it declares none.

        Parsed from Query.parameters, which _load_step_for_rerun loads
        explicitly — a lazy load here would raise MissingGreenlet.
        """
        from app.schemas.param_schema import parse_param_specs

        query = getattr(step, "query", None)
        return parse_param_specs(getattr(query, "parameters", None) if query else None)

    async def _resolve_step_params(
        self,
        db: AsyncSession,
        step: Step,
        stored: Optional[dict],
        run_user: Optional[User],
        organization_id: Optional[str],
        specs: Optional[list] = None,
    ) -> dict:
        """Resolve the param values a saved step must re-execute with.

        `stored` is what the step (or the viewer's own result row) last ran
        with. It is NOT replayed verbatim:

        - identity-sourced params are stripped and re-derived from the user
          running *now*, so a rerun can never execute under a borrowed
          identity. resolve_param_values also rejects a submitted value for
          an identity param outright (ParamError), so passing them through
          would fail besides being unsafe.
        - unknown names (a param dropped from the query since the last run)
          are stripped; resolve_param_values rejects those too.

        Everything else — defaults, coercion, required checks — is the same
        resolver the interactive run uses, so both paths agree by
        construction.
        """
        from app.ai.code_execution.query_params import resolve_param_values

        if specs is None:
            specs = self._step_param_specs(step)
        if not specs:
            return {}

        by_name = {s.name: s for s in specs}
        submitted = {
            k: v for k, v in (stored or {}).items()
            if k in by_name and by_name[k].source != "identity"
        }

        if run_user is not None and organization_id:
            from app.services.rls_identity_service import resolve_identity
            identity = await resolve_identity(db, run_user, str(organization_id))
        else:
            from app.data_sources.fast.rls import ANONYMOUS
            identity = ANONYMOUS

        return resolve_param_values(specs, submitted, identity)

    async def full_step_frame(self, db, report, step_id, organization, user, *, settings=None, db_clients=None):
        """Re-execute a report Step as its current reader when stored rows are capped."""
        from app.models.report import Report
        from app.services.exec_context import ExecContext
        from sqlalchemy import select
        from sqlalchemy.orm import selectinload

        full_report = (await db.execute(
            select(Report).options(selectinload(Report.data_sources), selectinload(Report.files))
            .where(Report.id == str(report.id), Report.organization_id == organization.id)
        )).scalar_one()
        step, _ = await self._load_step_for_rerun(db, step_id, report=full_report)
        specs = self._step_param_specs(step)
        params = await self._resolve_step_params(
            db, step, getattr(step, "applied_params", None), user, str(organization.id), specs)
        ctx = ExecContext.from_report(
            full_report, credential_user=user, organization=organization, organization_settings=settings)
        return await self._execute_step_code(
            db, step, ctx, db_clients=db_clients, params=params, param_specs=specs, return_raw_df=True)

    async def _execute_step_code(
        self,
        db: AsyncSession,
        step: Step,
        ctx: ExecContext,
        db_clients: Optional[dict] = None,
        params: Optional[dict] = None,
        param_specs: Optional[list] = None,
        return_raw_df: bool = False,
        captured_queries: Optional[list] = None,
        enforce_llm_access: bool = False,
    ) -> dict:
        """Execute a step's saved code and return the formatted result frame.

        `captured_queries`, when given, receives every statement the run
        executed (a Publish records the tables its steps read from them).

        Everything the run needs beyond the step comes from `ctx` (see
        app/services/exec_context.py), never from a Report: a published
        dashboard's copies have none. Callers that run a conversation's step
        build it with ExecContext.from_report.

        ``return_raw_df`` returns the executed DataFrame itself (not capped or
        formatted) — for callers that page through the full result, such as
        read_query's offset/limit reads past the saved snapshot.

        Pure execution — persists nothing. `ctx.credential_user` decides whose
        data-source credentials are used when `db_clients` isn't prebuilt.
        `params` are the resolved parameter values the saved code declares;
        callers resolve them via _resolve_step_params. Omitting them makes
        the executor inject {}, which is NOT "run with defaults" — code that
        subscripts params raises KeyError on an empty dict.

        `param_specs` enables the identity-bind check: when the query declares
        an identity param, the executed SQL is captured and verified to carry
        the resolved value, exactly as run_query_viewer does. Saved code that
        lost its identity predicate (a regenerated step, a hand-edited query)
        would otherwise serve one identity's rows to another reader. Raises
        ParamError rather than returning unscoped rows.
        """
        if db_clients is None:
            # Build db_clients using construct_clients for multi-connection support.
            # Run as the user who triggered the rerun so user_required connections use
            # their credentials (or admin → system-cred fallback). Background
            # callers that pass no user still get None here (handled in case B).
            from app.services.data_source_service import DataSourceService
            ds_service = DataSourceService()
            db_clients = {}
            for data_source in ctx.data_sources:
                # Row-level security filters for whose result this is: the
                # user load_step/load_entity resolve as below (a viewer's or
                # reader's run), else the credential user.
                ds_clients = await ds_service.construct_clients(
                    db, data_source, current_user=ctx.credential_user,
                    row_filter_user=ctx.loadables_user or ctx.credential_user,
                )
                db_clients.update(ds_clients)

        code = step.code
        from app.services.step_files import files_for_code
        excel_files = await files_for_code(db, step, code, ctx.files, lambda: ctx.data_sources)

        # Pre-resolve any load_step()/load_entity() refs in the saved code.
        from app.ai.code_execution.loadables import resolve_loadables_for_code, load_step_settings
        org = await ctx.organization(db)

        # Resolve org settings first: they gate load_step and (below) the row
        # limit. Without them format_df_for_widget falls back to a hardcoded
        # 1000-row cap regardless of the configured limit.
        org_settings = await ctx.settings(db)
        _ls_enabled, _ = load_step_settings(org_settings)
        # load_step and the bow client are scoped to the context's
        # conversation (ctx.report) or published release (ctx.release).
        loadables = await resolve_loadables_for_code(
            db, org, ctx.report, ctx.loadables_user or ctx.credential_user, code, enable_load_step=_ls_enabled,
            release=ctx.release, fresh_rows=getattr(ctx, "fresh_rows", None),
        )
        from app.ai.code_execution.code_execution import StreamingCodeExecutor
        from app.data_sources.clients.bow_client import install_bow_client
        await install_bow_client(db, org, ctx.credential_user, ctx.report, db_clients, release=ctx.release)
        from app.ai.code_execution.sandbox_helpers import build_sandbox_helpers, llm_scope_for
        executor = StreamingCodeExecutor(
            organization_settings=org_settings,
            sandbox_helpers=build_sandbox_helpers(
                org_settings, ctx.data_sources, rerun=True,
                llm_scope=llm_scope_for(org, ctx.loadables_user or ctx.credential_user, ctx.report, step,
                                     enforce=enforce_llm_access),
            ),
        )

        # Execution is fully synchronous (DB drivers + pandas):
        # execute_code_async runs it on the bounded code-exec pool (same cap
        # and contextvar propagation as the agent path), and the result
        # formatting — also pandas-heavy for large frames — goes off-loop too.
        import asyncio
        # Only capture when there is an identity bind to verify — the capture
        # holds every rendered statement the step runs, so it is not free.
        identity_specs = [
            s for s in (param_specs or []) if getattr(s, "source", None) == "identity"
        ]
        if captured_queries is None and identity_specs:
            captured_queries = []
        # Query tag (app/data_sources/query_tag.py): the step is always this
        # one; the kind of run is whatever the caller already said (a
        # scheduled refresh, the agent's read_query), else a plain step run.
        from app.data_sources.query_tag import query_tag_defaults, query_tag_scope
        _credential_user_id = getattr(getattr(ctx, "credential_user", None), "id", None)
        with query_tag_defaults(
            source="step_run",
            org_id=getattr(org, "id", None),
            user_id=_credential_user_id,
            report_id=getattr(ctx.report, "id", None),
            query_id=getattr(step, "query_id", None),
            release_id=getattr(ctx.release, "id", None),
        ), query_tag_scope(step_id=getattr(step, "id", None)):
            df, output_log, _ = await executor.execute_code_async(
                code=code, ds_clients=db_clients, excel_files=excel_files, loadables=loadables,
                params=params, captured_queries=captured_queries,
            )
        if identity_specs:
            from app.ai.code_execution.query_params import (
                ParamError,
                verify_identity_binds_in_queries,
            )
            identity_err = verify_identity_binds_in_queries(
                captured_queries or [], params or {}, identity_specs
            )
            if identity_err:
                raise ParamError(identity_err)
        if return_raw_df:
            return df
        df = await asyncio.to_thread(executor.format_df_for_widget, df)
        return df

    async def rerun_step(
        self,
        db: AsyncSession,
        step_id: str,
        current_user: Optional[User] = None,
        report: Optional[Report] = None,
        db_clients: Optional[dict] = None,
        organization=None,
        organization_settings=None,
        code_override: Optional[str] = None,
    ):
        """Re-execute a step's saved code and persist the result in place.

        A report-level rerun passes `report` (with data_sources/files loaded),
        prebuilt `db_clients`, and the org context so N steps don't each
        re-hydrate the report graph, re-construct data-source clients, and
        re-read organization settings.

        `code_override` runs code the step does not carry yet, and is committed
        with the result only if the run succeeds. Fork hydration is the caller:
        a fork of a delegated source is created with no code precisely so the
        forker cannot read SQL for data they may have no access to, and the
        code becomes theirs only once their own credentials have executed it.
        Assigning it here rather than passing it down means the single commit
        below persists code and data together, and an execution failure — which
        raises before that commit — leaves the step with neither. Callers must
        roll back on failure so the in-memory assignment cannot ride out on a
        later commit in the same session.
        """
        step, report = await self._load_step_for_rerun(db, step_id, report)
        if code_override is not None:
            step.code = code_override

        # The values this step last ran with, re-resolved for whoever is
        # rerunning now. A refresh keeps the filter the dashboard is showing
        # rather than silently resetting it to the declared defaults.
        specs = self._step_param_specs(step)
        params = await self._resolve_step_params(
            db, step,
            stored=step.applied_params,
            run_user=current_user,
            organization_id=getattr(report, "organization_id", None),
            specs=specs,
        )

        ctx = ExecContext.from_report(
            report, credential_user=current_user,
            organization=organization, organization_settings=organization_settings,
        )
        # Readers' results written while this runs are newer than its rows.
        started = datetime.utcnow()
        df = await self._execute_step_code(
            db, step, ctx, db_clients=db_clients, params=params, param_specs=specs,
            # Code this caller supplies runs `llm` under their own model access.
            enforce_llm_access=code_override is not None,
        )

        # A run job that was cancelled meanwhile writes nothing.
        from app.services import run_job_guard
        await run_job_guard.check("success")
        # Update existing step instead of creating new one
        from app.services.viewer_data_policy import org_has_company_policy
        step.data = {} if await org_has_company_policy(db, report.organization_id) else df
        # Record what this run actually executed with, not what the previous
        # one did: resolution fills in defaults, drops params the query no
        # longer declares, and re-derives identity values. applied_params is
        # read back as "the values this run executed with" (read_query,
        # report_service) and seeds the NEXT rerun's resolution, so leaving
        # the stale dict in place lets both drift. Mirrors the entity refresh
        # path (entity_service.run_entity_with_update).
        step.applied_params = dict(params) if params else None

        # The shared snapshot changed — per-viewer cached results for this
        # step are now stale. Kept, marked stale: a reader whose snapshot is
        # withheld sees their old values while their own run is on its way;
        # a stale result is never served as fresh (resolve_step_data).
        from sqlalchemy import update as sa_update
        from app.models.step_user_result import StepUserResult
        from sqlalchemy import or_
        await db.execute(sa_update(StepUserResult).where(StepUserResult.step_id == str(step_id),
                                                         StepUserResult.stale_at.is_(None),
                                                         or_(StepUserResult.last_run_at.is_(None),
                                                             StepUserResult.last_run_at < started))
                         .values(stale_at=datetime.utcnow()))

        await db.commit()
        await db.refresh(step)

        return StepSchema.from_orm(step)

    async def run_step_to_user_result(
        self,
        db: AsyncSession,
        step_id: str,
        run_user: User,
        credential_user: User,
        executed_as: str,
        report: Optional[Report] = None,
        db_clients: Optional[dict] = None,
        organization=None,
        organization_settings=None,
    ):
        """Re-execute a step's saved code for a shared-artifact viewer.

        The result is persisted to the viewer's own StepUserResult row —
        never to the shared Step.data snapshot — so one viewer's run cannot
        change what the owner or other viewers see. `credential_user` decides
        whose data-source credentials execute the query ('viewer' mode: the
        viewer; 'creator' mode: the report owner); `run_user` is always the
        viewer the result row belongs to. Execution errors are persisted on
        the row (status='error') instead of raised, so the viewer sees why
        their run failed.
        """
        from app.ai.code_execution.query_params import params_fingerprint
        from app.models.step_user_result import StepUserResult

        step, report = await self._load_step_for_rerun(db, step_id, report)
        from app.services.bow_source_access import report_access, assert_read
        access = await report_access(db, report.id)
        await assert_read(db, access, run_user, owner_id=report.user_id)
        if access:
            credential_user = run_user
            executed_as = "viewer"

        # What this viewer last ran this step with. They may hold one row per
        # parameter combination (the table's unique key includes the
        # fingerprint), so take their most recent — that is the slice the
        # dashboard is showing them — and fall back to the shared snapshot's
        # values for a viewer who has never run it themselves.
        prior = (await db.execute(
            select(StepUserResult)
            # Columns only. StepUserResult.step and .user are lazy="selectin",
            # and Step.query is too, so an unqualified select fans out to
            # three extra round trips per step — and pulls Step.data, an
            # encrypted blob, just to read applied_params off this row.
            .options(lazyload("*"))
            .where(
                StepUserResult.step_id == str(step_id),
                StepUserResult.user_id == str(run_user.id),
                # A refresh's stale row is not what they last chose for the
                # chart as it is now (its parameters may have changed).
                StepUserResult.stale_at.is_(None),
            )
            .order_by(StepUserResult.last_run_at.desc().nullslast())
            .limit(1)
        )).scalars().first()
        stored = (prior.applied_params if prior is not None else None)
        if stored is None:
            stored = step.applied_params

        # Identity params always bind the VIEWER, in both share modes —
        # `credential_user` decides only whose credentials reach the data
        # source. 'creator' mode is the personalization tier: the owner's
        # connection runs the query, the caller's identity scopes it. This
        # mirrors run_query_viewer (query_service), which resolves identity
        # from the caller regardless of credential mode; binding it to the
        # owner here would make the same dashboard return different rows
        # depending on whether the viewer moved a filter or hit refresh.
        identity_user = run_user

        params: dict = {}
        status = 'success'
        status_reason = None
        data = None
        specs = self._step_param_specs(step)
        try:
            params = await self._resolve_step_params(
                db, step,
                stored=stored,
                run_user=identity_user,
                organization_id=getattr(report, "organization_id", None),
                specs=specs,
            )
            ctx = ExecContext.from_report(
                report, credential_user=credential_user,
                organization=organization, organization_settings=organization_settings,
            )
            # The result is run_user's: what the code loads (load_step,
            # load_entity) resolves as them, and row-level security filters
            # for them when the clients are built here, even when the owner's
            # credentials run it -- as ExecContext.from_release(reader=...)
            # does for a published dashboard.
            ctx.loadables_user = run_user
            data = await self._execute_step_code(
                db, step, ctx, db_clients=db_clients, params=params, param_specs=specs,
            )
        except Exception as e:
            # Includes ParamError from resolution AND from the identity-bind
            # check: the viewer gets the reason on their row rather than the
            # whole report rerun aborting — and, for a failed bind check, no
            # data, which is the point. The row then lands in the no-params
            # slot, which is where a run that never resolved values belongs.
            status = 'error'
            status_reason = str(e)[:2000] or e.__class__.__name__
            # A provider refusing this viewer one dataset is not an error to
            # show verbatim: it would read "HTTP 401" instead of "no access",
            # and the response body it carries can name the refused model.
            from app.services.access_errors import (CREDENTIALS_REQUIRED_REASON, NO_ACCESS_REASON,
                                                    is_access_denied, needs_credentials)
            if is_access_denied(status_reason):
                status_reason = NO_ACCESS_REASON
            # A reader who must sign in first: one fixed sentence, never the
            # client's key or the provider's message.
            elif needs_credentials(e):
                status_reason = CREDENTIALS_REQUIRED_REASON

        # Write to the slot for THIS parameter combination. The unique key is
        # (step_id, user_id, params_fingerprint); a lookup that ignores the
        # fingerprint raises MultipleResultsFound as soon as the viewer holds
        # more than one combination.
        fingerprint = params_fingerprint(params)
        from app.services.viewer_result_store import store_viewer_result
        return await store_viewer_result(
            db, step_id=str(step_id), user_id=str(run_user.id),
            organization_id=str(report.organization_id), report_id=str(report.id),
            params_fingerprint=fingerprint, status=status,
            status_reason=status_reason, data=data, executed_as=executed_as,
            applied_params=dict(params) if params else None,
            last_run_at=datetime.utcnow(),
        )

    async def get_steps_by_widget(self, db: AsyncSession, widget_id: str):
        steps = await db.execute(select(Step).filter(Step.widget_id == widget_id))
        steps = steps.scalars().all()
        return steps
