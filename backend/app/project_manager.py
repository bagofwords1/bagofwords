from app.models.completion import Completion
from app.models.text_widget import TextWidget
import datetime
import json
import uuid
from app.schemas.completion_schema import PromptSchema
from app.services.instruction_service import InstructionService  # noqa: F401 - kept: without it this module, imported on its own, no longer loads models (completion_feedback, connection_tool, llm_provider, rate_limit_event)
from app.models.instruction import Instruction
from app.models.widget import Widget
from app.models.step import Step
from app.models.plan import Plan
from app.models.report import Report
from sqlalchemy import select, delete, inspect
import asyncio
import logging
from app.services.table_usage_service import TableUsageService
from app.schemas.table_usage_schema import TableUsageEventCreate
from app.utils.lineage import extract_tables_from_data_model

# Agent execution tracking models
from app.models.agent_execution import AgentExecution
from app.models.plan_decision import PlanDecision
from app.models.tool_execution import ToolExecution
from app.models.context_snapshot import ContextSnapshot
from app.models.completion_block import CompletionBlock
from app.services.dashboard_layout_service import DashboardLayoutService
from app.schemas.dashboard_layout_version_schema import (
    DashboardLayoutBlocksPatch,
    BlockPositionPatch,
)
from app.services.visualization_service import VisualizationService
from app.services.query_service import QueryService
from app.schemas.visualization_schema import VisualizationCreate
from app.schemas.view_schema import ViewSchema

logger = logging.getLogger(__name__)

_DB_COMMIT_TIMEOUT_S = 35.0


def _to_json_safe(value):
    """Coerce arbitrary data to a JSON-serializable form.

    Guards Step.data (a JSON column) against file handles, DataFrames,
    numpy scalars, datetimes, bytes, etc. that would otherwise raise
    during SQLAlchemy flush — including "I/O operation on closed file"
    from lazy objects touched by json.dumps.
    """
    import json
    try:
        return json.loads(json.dumps(value, default=_json_default))
    except Exception:
        try:
            return json.loads(json.dumps(value, default=str))
        except Exception:
            return {"error": "data not JSON-serializable", "repr": str(value)[:2000]}


def _json_default(o):
    import datetime as _dt
    if isinstance(o, (_dt.datetime, _dt.date, _dt.time)):
        return o.isoformat()
    if isinstance(o, (bytes, bytearray, memoryview)):
        from app.utils.jsonable import bytes_text
        return bytes_text(o)
    for attr in ("to_dict", "tolist", "item"):
        fn = getattr(o, attr, None)
        if callable(fn):
            try:
                return fn()
            except Exception:
                pass
    return str(o)


class DBCommitTimeoutError(Exception):
    """Raised when a db.commit() or db.refresh() exceeds the allowed timeout."""
    def __init__(self, label: str = ""):
        super().__init__(f"DB operation timed out: {label}")
        self.label = label


class ProjectManager:

    def __init__(self) -> None:
        self.logger = logging.getLogger(__name__)
        self.table_usage_service = TableUsageService()
        self.visualization_service = VisualizationService()
        self.query_service = QueryService()

    async def _commit_with_timeout(self, db, label: str = "commit") -> None:
        _max_lock_retries = 3
        for _attempt in range(_max_lock_retries + 1):
            try:
                await asyncio.wait_for(db.commit(), timeout=_DB_COMMIT_TIMEOUT_S)
                return
            except asyncio.TimeoutError:
                self.logger.error(
                    f"DB commit timed out after {_DB_COMMIT_TIMEOUT_S}s in [{label}]; rolling back"
                )
                try:
                    await asyncio.wait_for(db.rollback(), timeout=2.0)
                except Exception:
                    pass
                raise DBCommitTimeoutError(label)
            except Exception as e:
                if "database is locked" in str(e).lower() and _attempt < _max_lock_retries:
                    _backoff = 2 ** _attempt  # 1s, 2s, 4s
                    self.logger.warning(
                        f"SQLite locked in [{label}] (attempt {_attempt + 1}/{_max_lock_retries}), retrying in {_backoff}s"
                    )
                    await asyncio.sleep(_backoff)
                    continue
                raise

    async def _refresh_with_timeout(self, db, obj, label: str = "refresh") -> None:
        # Best-effort. The post-insert/update refresh is redundant on our models:
        # id + created_at/updated_at are client-side defaults (set at flush) and
        # sessions use expire_on_commit=False, so `obj` already carries every
        # column value after commit — there is nothing new to reload. Under
        # concurrent write contention (e.g. the background rebuild task racing
        # the main loop on Postgres, or SQLite lock waits) this refresh SELECT
        # can raise InvalidRequestError ("Could not refresh instance") or be
        # cancelled by the timeout; previously that aborted the entire agent run
        # and left empty/orphaned blocks & plan_decisions, and the cancelled op
        # poisoned the session so the rebuild then stalled on held locks. Since
        # the object is already complete, log and continue instead of raising.
        from sqlalchemy.exc import InvalidRequestError
        try:
            await asyncio.wait_for(db.refresh(obj), timeout=_DB_COMMIT_TIMEOUT_S)
        except asyncio.TimeoutError:
            self.logger.warning(
                f"DB refresh timed out in [{label}]; continuing (refresh is redundant)"
            )
        except InvalidRequestError as e:
            self.logger.warning(
                f"DB refresh skipped in [{label}] ({e}); continuing with committed object"
            )
        except Exception as e:
            self.logger.warning(
                f"DB refresh failed in [{label}] ({type(e).__name__}: {e}); continuing"
            )

    async def emit_step_usage(
        self,
        db,
        report: Report,
        step: Step,
        *,
        data_model: dict | None = None,
        tables_by_source: list[dict] | None = None,
        executed_queries: list | None = None,
        success: bool | None = None,
        user_id: str | None = None,
        user_role: str | None = None,
    ) -> int:
        """Record a finished step's table AND column usage.

        Columns come from the step's executed queries (parsed against the
        agent's catalog: SQL via sqlglot, search DSL envelopes via the DSL
        walker), merged with the data-model lineage. Each table gets one
        ``TableUsageEvent`` per step (its ``columns`` list is the validated
        set); the column stats of every newly recorded event are then written
        in one batched upsert. ``success`` defaults to the step's status.
        Best-effort: never raises. Returns the number of column rows written.
        """
        from app.services.column_usage_service import ColumnUsageService

        try:
            ok = (step.status == "success") if success is None else bool(success)
            report_ds_ids = [str(ds.id) for ds in (getattr(report, 'data_sources', []) or [])]
            tbs_ds_ids = [str(g.get("data_source_id")) for g in (tables_by_source or [])
                          if isinstance(g, dict) and g.get("data_source_id")]
            lineage_entries = []
            try:
                lineage_entries = await extract_tables_from_data_model(db, data_model or {}, report_ds_ids)
            except Exception as e:
                self.logger.warning(f"emit_step_usage lineage failed: {e}")
            lineage = {e["datasource_table_id"]: e.get("columns") or [] for e in lineage_entries
                       if e.get("datasource_table_id")}
            col_service = ColumnUsageService()
            columns_by_table = {}
            try:
                columns_by_table = await col_service.columns_for_step(
                    db, list(dict.fromkeys(tbs_ds_ids + report_ds_ids)), executed_queries or [], lineage,
                )
            except Exception as e:
                self.logger.warning(f"emit_step_usage column extraction failed: {e}")

            recorded: list[str] = []
            recorded += await self.emit_table_usage(
                db, report, step, data_model or {}, user_id=user_id, user_role=user_role,
                success=ok, columns_by_table=columns_by_table, lineage_entries=lineage_entries,
            )
            # Tables the executed SQL read that neither the data model nor
            # tables_by_source names (a join the result columns omit).
            extra = [
                {"data_source_id": u.data_source_id, "tables": [u.table_name]}
                for key, u in columns_by_table.items() if key not in recorded
            ]
            recorded += await self.emit_table_usage_from_tables_by_source(
                db, report, step, list(tables_by_source or []) + extra, user_id=user_id,
                user_role=user_role, source_type="sql", success=ok, columns_by_table=columns_by_table,
            )
            fresh = [columns_by_table[k] for k in dict.fromkeys(recorded) if k in columns_by_table]
            if not fresh:
                return 0
            return await col_service.record_step_usage(
                db, org_id=str(report.organization_id), usages=fresh, success=ok, user_role=user_role,
            )
        except Exception as e:
            # No session-wide rollback here: on the agent's shared single-writer
            # session it would discard other pending writes. The stats upsert
            # runs in its own savepoint (ColumnUsageService._upsert).
            self.logger.warning(f"emit_step_usage failed: {e}")
            return 0

    @staticmethod
    def _event_columns(table_id, columns_by_table, fallback) -> list:
        usage = (columns_by_table or {}).get(str(table_id)) if table_id else None
        if usage is not None:
            return sorted(usage.columns)
        return list(fallback or [])

    async def emit_table_usage(self, db, report: Report, step: Step, data_model: dict, user_id: str | None = None, user_role: str | None = None, source_type: str | None = None, *, success: bool | None = None, columns_by_table: dict | None = None, lineage_entries: list | None = None) -> list[str]:
        """TableUsageEvents from the step's data-model lineage. Returns the
        DataSourceTable ids whose event was newly recorded."""
        recorded: list[str] = []
        try:
            report_ds_ids = [str(ds.id) for ds in (getattr(report, 'data_sources', []) or [])]
            if lineage_entries is None:
                lineage_entries = await extract_tables_from_data_model(db, data_model, report_ds_ids)
            for entry in lineage_entries:
                ds_id = entry.get("datasource_id") or (report_ds_ids[0] if len(report_ds_ids) == 1 else None)
                table_name = entry.get("table_name")
                if not ds_id or not table_name:
                    continue
                table_fqn = table_name.lower()
                table_id = entry.get("datasource_table_id")
                payload = TableUsageEventCreate(
                    org_id=str(report.organization_id),
                    report_id=str(report.id),
                    data_source_id=ds_id,
                    step_id=str(step.id),
                    user_id=user_id,
                    table_fqn=table_fqn,
                    datasource_table_id=table_id,
                    source_type=source_type or "sql",
                    columns=self._event_columns(table_id, columns_by_table, entry.get("columns")),
                    success=(step.status == "success") if success is None else bool(success),
                    user_role=user_role,
                    role_weight=None,
                )
                if await self.table_usage_service.record_usage_event(db=db, payload=payload) and table_id:
                    recorded.append(str(table_id))
        except Exception as e:
            self.logger.warning(f"emit_table_usage failed: {e}")
        return recorded

    async def emit_table_usage_from_tables_by_source(self, db, report: Report, step: Step, tables_by_source: list[dict] | None, user_id: str | None = None, user_role: str | None = None, source_type: str | None = "sql", *, success: bool | None = None, columns_by_table: dict | None = None) -> list[str]:
        """Fallback emission when Step.data_model has no columns.

        Uses tool_input.tables_by_source to emit TableUsageEvent rows and upsert TableStats.
        - Skips entries without a resolvable data_source_id (unless the report has exactly one DS).
        - Looks up datasource_table_id for enrichment when possible.
        Returns the DataSourceTable ids whose event was newly recorded.
        """
        recorded: list[str] = []
        try:
            if not tables_by_source or not isinstance(tables_by_source, list) or step is None:
                return recorded

            # Determine single-DS fallback if applicable
            report_ds_ids = [str(ds.id) for ds in (getattr(report, 'data_sources', []) or [])]

            # Local import to avoid broader import side-effects
            from sqlalchemy import select as _select, func as _func
            from app.models.datasource_table import DataSourceTable

            for group in tables_by_source:
                if not isinstance(group, dict):
                    continue
                ds_id = group.get("data_source_id")
                if str(ds_id).startswith("builtin:"):
                    continue  # virtual source has no DataSource FK
                tables = group.get("tables") or []

                # Fallback to the sole report DS when not specified
                if not ds_id and len(report_ds_ids) == 1:
                    ds_id = report_ds_ids[0]
                if not ds_id:
                    # Cannot validate/access without a concrete data source id
                    continue

                for t in tables:
                    if not isinstance(t, str):
                        continue
                    table_name = t.strip()
                    if not table_name:
                        continue

                    # Resolve datasource_table_id when present in catalog
                    ds_table_id = None
                    resolved_fqn = table_name.lower()
                    try:
                        table_lower = table_name.lower()
                        stmt = _select(DataSourceTable.id, DataSourceTable.name).where(
                            DataSourceTable.datasource_id == ds_id,
                            (
                                (_func.lower(DataSourceTable.name) == table_lower)
                                | (_func.lower(DataSourceTable.name).like(f'%.{table_lower}'))
                            )
                        )
                        rows = (await db.execute(stmt)).all()
                        # An exact name wins; otherwise only an unambiguous suffix match.
                        exact = [r for r in rows if str(r[1] or "").lower() == table_lower]
                        row = exact[0] if len(exact) == 1 else (rows[0] if len(rows) == 1 else None)
                        if row:
                            ds_table_id = str(row[0])
                            # Prefer the canonical name from catalog (often includes schema, e.g., 'public.customer')
                            resolved_fqn = str(row[1] or resolved_fqn).lower()
                    except Exception:
                        ds_table_id = None

                    payload = TableUsageEventCreate(
                        org_id=str(report.organization_id),
                        report_id=str(report.id),
                        data_source_id=ds_id,
                        step_id=str(step.id),
                        user_id=user_id,
                        table_fqn=resolved_fqn,
                        datasource_table_id=ds_table_id,
                        source_type=source_type or "sql",
                        columns=self._event_columns(ds_table_id, columns_by_table, []),
                        success=(step.status == "success") if success is None else bool(success),
                        user_role=user_role,
                        role_weight=None,
                    )
                    if await self.table_usage_service.record_usage_event(db=db, payload=payload) and ds_table_id:
                        recorded.append(ds_table_id)
        except Exception as e:
            self.logger.warning(f"emit_table_usage_from_tables_by_source failed: {e}")
        return recorded

    async def create_error_completion(self, db, head_completion, error):
        error_completion = Completion(model=head_completion.model,completion={"content": error, "error": True},
            prompt=None,
            status="error",
            parent_id=head_completion.id,
            message_type="error",
            role="system",
            report_id=head_completion.report_id if head_completion.report_id else None,
            widget_id=head_completion.widget_id if head_completion.widget_id else None,
            external_platform=head_completion.external_platform,
            external_user_id=head_completion.external_user_id
        )

        db.add(error_completion)
        await db.commit()
        await db.refresh(error_completion)
        return error_completion

    async def create_message(self, db, report, message=None, status="in_progress", reasoning=None, completion=None, widget=None, role="system", step=None, external_platform=None, external_user_id=None):
        completion_message = PromptSchema(content="", reasoning="")
        if message is not None:
            completion_message.content = message
        if reasoning is not None:
            completion_message.reasoning = reasoning     

        completion_message = completion_message.dict()

        new_completion = Completion(
            completion=completion_message,
            model="gpt4o",
            status=status,
            turn_index=0,
            parent_id=completion.id if completion else None,
            message_type="ai_completion",
            role=role,
            report_id=report.id,  # Assuming 'report' is an instance of the Report model
            widget_id=widget.id if widget else None,   # or pass a widget ID if available
            step_id=step.id if step else None,
            external_platform=external_platform,
            external_user_id=external_user_id
        )

        db.add(new_completion)
        await db.commit()
        await db.refresh(new_completion)

        return new_completion
    
    async def update_completion_with_step(self, db, completion, step):
        completion.step_id = step.id
        db.add(completion)
        await db.commit()
        await db.refresh(completion)
        return completion

    async def update_completion_with_widget(self, db, completion, widget):
        completion.widget_id = widget.id
        db.add(completion)
        await db.commit()
        await db.refresh(completion)
        return completion
    
    async def update_message(self, db, completion, message=None, reasoning=None):
        from sqlalchemy.orm.attributes import flag_modified
        new_completion = {'content': message, 'reasoning': reasoning}
        if isinstance(completion.completion, dict):
            new_completion = {**completion.completion, **new_completion}
        completion.completion = new_completion
        flag_modified(completion, 'completion')
        db.add(completion)
        await db.commit()
        await db.refresh(completion)
        return completion
    
    async def create_widget(self, db, report, title):
        # LEGACY (widget-based): deprecated in favor of Query + Visualization
        widget = Widget(
            title=title,
            report_id=report.id,
            status="draft",
            x=0,
            y=0,
            width=5,
            height=9,
            slug=title.lower().replace(" ", "-")
        )

        db.add(widget)
        await db.commit()
        await db.refresh(widget)

        return widget

    # ==============================
    # Query / Visualization helpers (new)
    # ==============================

    async def create_query_v2(self, db, report, title: str, organization_id: str | None = None, user_id: str | None = None):
        try:
            from app.schemas.query_schema import QueryCreate
            payload = QueryCreate(title=title, report_id=str(report.id))
            # Use provided IDs or fall back to report attributes (for ORM models)
            org_id = organization_id or str(getattr(report, 'organization_id', None))
            usr_id = user_id or str(getattr(report, 'user_id', None)) if hasattr(report, 'user_id') else None
            q = await self.query_service.create_query(db, payload, organization_id=org_id, user_id=usr_id)
            return q
        except Exception as e:
            self.logger.warning(f"create_query_v2 failed: {e}")
            raise

    async def create_visualization_v2(self, db, report_id: str, query_id: str, title: str, view: dict | ViewSchema | None = None, status: str = "draft"):
        try:
            payload = VisualizationCreate(
                title=title or "",
                status=status or "draft",
                report_id=str(report_id),
                query_id=str(query_id),
                view=(view if isinstance(view, ViewSchema) else ViewSchema(**(view or {})))
            )
            v = await self.visualization_service.create(db, payload)
            return v
        except Exception as e:
            self.logger.warning(f"create_visualization_v2 failed: {e}")
            raise

    async def set_visualization_status(self, db, visualization, status: str):
        try:
            from app.schemas.visualization_schema import VisualizationUpdate
            patch = VisualizationUpdate(status=status)
            v = await self.visualization_service.update(db, str(visualization.id), patch)
            return v
        except Exception as e:
            self.logger.warning(f"set_visualization_status failed: {e}")
            # A failed flush (e.g. sqlite 'database is locked') poisons the
            # shared session: every later operation raises PendingRollbackError
            # and takes the whole agent iteration down with it. Swallowing the
            # error is only safe if the session is usable again — roll back
            # when the transaction is actually dead (mirrors the guard in
            # agent_v2's crash handler; an unnecessary rollback would expire
            # live instances).
            try:
                if not db.is_active:
                    await db.rollback()
            except Exception:
                pass
            return visualization

    async def set_query_default_step_if_empty(self, db, query, step_id: str):
        try:
            # Direct update to avoid service cross-deps
            from sqlalchemy import update as _update
            if not getattr(query, 'default_step_id', None):
                await db.execute(
                    _update(type(query)).where(type(query).id == str(query.id)).values(default_step_id=str(step_id))
                )
                await db.commit()
                # Refresh so the in-memory object reflects the DB state
                # (prevents stale default_step_id when other tools query this object)
                await db.refresh(query)
        except Exception:
            pass

    def derive_encoding_from_data_model(self, data_model: dict | None) -> dict | None:
        try:
            if not isinstance(data_model, dict):
                return None
            series = data_model.get("series") or []
            if isinstance(series, list) and len(series) > 0 and isinstance(series[0], dict):
                first = series[0]
                category = first.get("key")
                if not category:
                    return None
                if len(series) == 1:
                    enc = {"category": str(category)}
                    if first.get("value"):
                        enc["value"] = str(first.get("value"))
                    if first.get("name"):
                        enc["name"] = str(first.get("name"))
                    return enc
                multi = {"category": str(category), "series": []}
                for s in series:
                    if not isinstance(s, dict):
                        continue
                    name = s.get("name")
                    val = s.get("value")
                    item = {}
                    if name is not None:
                        item["name"] = str(name)
                    if val is not None:
                        item["value"] = str(val)
                    if item:
                        multi["series"].append(item)
                return multi
            return None
        except Exception:
            return None
    
    async def create_step(self, db, title, widget, step_type):
        step = Step(
            title=title,
            slug=title.lower().replace(" ", "-"),
            type=step_type,
            widget_id=widget.id,
            code="",
            data={},
            data_model={},
            status="draft"
        )

        db.add(step)
        await db.commit()
        await db.refresh(step)

        return step
    
    async def update_step_with_code(self, db, step, code):
        step.code = code
        db.add(step)
        await db.commit()
        await db.refresh(step)
        return step

    async def update_query_parameters(self, db, step, parameters, applied_params=None):
        """Persist declared ParamSpec dicts onto the step's Query and the
        resolved default values onto the Step itself.

        The Query is updated with a Core UPDATE, never by dirtying the ORM
        object: Query.default_step_id and Step.query_id reference each other,
        so a Query and a Step dirty in the same flush is a circular
        dependency ("Circular dependency detected" at commit)."""
        await self._stage_query_parameters(db, step, parameters, applied_params)
        await db.commit()
        await db.refresh(step)
        return step

    async def _stage_query_parameters(self, db, step, parameters, applied_params=None):
        """Stage (no commit) declared ParamSpecs on the step's Query (Core
        UPDATE, see update_query_parameters) and resolved values on the Step."""
        step.applied_params = applied_params or None
        db.add(step)
        if getattr(step, "query_id", None):
            from sqlalchemy import update as _update, select as _select
            from app.models.query import Query as _Query
            specs = list(parameters or [])
            # Agent-declared options_source refs name the source query loosely
            # (its title, usually — the model rarely holds the UUID).
            # Canonicalize to the real query id within the report; a ref
            # nothing matches is dropped so the UI never renders a dead link.
            try:
                row = (await db.execute(
                    _select(_Query.report_id).where(_Query.id == str(step.query_id))
                )).first()
                if row and row[0]:
                    from app.services.query_service import resolve_options_source_refs
                    specs = await resolve_options_source_refs(
                        db, str(row[0]), specs, exclude_query_id=str(step.query_id)
                    )
            except Exception:
                pass
            await db.execute(
                _update(_Query)
                .where(_Query.id == str(step.query_id))
                .values(parameters=specs or None)
            )
    
    async def finalize_tool_step(
        self, db, step, *, code, data, data_model=None, parameters=None,
        applied_params=None, status="success", organization_id=None, source_files=None,
    ):
        """Persist a finished tool's step in ONE commit, without refresh.

        Replaces update_step_with_data_model + update_step_with_code +
        update_step_with_data + update_query_parameters + update_step_status on
        the agent path: each of those committed and then refreshed the step,
        and a refresh reloads its whole eager graph (query -> report -> widgets
        -> steps, decrypting step data) — ~270 statements per create_data where
        one UPDATE does. Sessions use expire_on_commit=False, so the in-memory
        step already holds what was written.

        Same fallback as update_step_with_data: if the commit fails, the error
        is persisted as the step's data and the rest of the write is retried.
        """
        if data_model is not None:
            step.data_model = data_model
        step.code = code
        step.source_files = source_files
        from app.services.viewer_data_policy import withhold_step_storage
        withheld = await withhold_step_storage(db, step, organization_id=organization_id)
        step.data = {} if withheld else _to_json_safe(data)
        step.status = status
        step.status_reason = None
        db.add(step)
        try:
            if parameters:
                # Savepoint: a failed parameter write must not take the step's
                # data down with it (it used to be a separate commit).
                try:
                    async with db.begin_nested():
                        await self._stage_query_parameters(db, step, parameters, applied_params)
                except Exception:
                    logging.getLogger(__name__).exception(
                        "finalize_tool_step: staging parameters failed for step %s", getattr(step, "id", None)
                    )
            await db.commit()
        except Exception as exc:
            await db.rollback()
            logging.getLogger(__name__).exception(
                "finalize_tool_step failed for step %s; persisting error payload",
                getattr(step, "id", None),
            )
            if data_model is not None:
                step.data_model = data_model
            step.code = code
            step.source_files = source_files
            step.data = {} if withheld else {"error": f"failed to persist data: {type(exc).__name__}: {exc}"}
            step.status = status
            step.status_reason = None
            db.add(step)
            try:
                await db.commit()
            except Exception:
                await db.rollback()
                raise
        return step

    async def finalize_visualization(self, db, visualization, view: dict | ViewSchema, status: str):
        """Set a visualization's final view and status in one commit, without
        the get + refresh of VisualizationService.update (both load the
        report graph through Visualization.report/query)."""
        try:
            from app.schemas.visualization_schema import VisualizationUpdate
            patch = VisualizationUpdate(
                view=(view if isinstance(view, ViewSchema) else ViewSchema(**(view or {}))),
                status=status,
            )
            visualization.view = patch.view.model_dump(exclude_none=True) if hasattr(patch.view, "model_dump") else patch.view
            visualization.status = patch.status
            db.add(visualization)
            await db.commit()
        except Exception as e:
            self.logger.warning(f"finalize_visualization failed: {e}")
            try:
                if not db.is_active:
                    await db.rollback()
            except Exception:
                pass
        return visualization

    async def create_query_step_visualization(
        self, db, report, title: str, *, step_type: str = "chart",
        initial_data_model: dict | None = None, viz_view: dict | None = None,
        viz_status: str = "draft", create_visualization: bool = True,
        organization_id: str | None = None, user_id: str | None = None,
    ):
        """Create a tool's Query (with its anchor Widget), first Step (set as
        the query's default) and draft Visualization in ONE transaction.

        Was create_query_v2 + create_step_for_query + set_query_default_step_if_empty
        + create_visualization_v2: four commits, each followed by a refresh that
        reloads the report graph, all awaited before code generation starts.
        IDs are client-side, so they are available after flush without a
        refresh. Returns (query, step, visualization|None).
        """
        from app.models.step import Step
        from app.models.visualization import Visualization
        from app.schemas.query_schema import QueryCreate
        from sqlalchemy import update as _update
        from sqlalchemy.orm.attributes import set_committed_value
        import uuid as _uuid

        org_id = organization_id or str(getattr(report, "organization_id", None))
        usr_id = user_id or (str(getattr(report, "user_id", None)) if hasattr(report, "user_id") else None)
        try:
            query = await self.query_service.create_query(
                db, QueryCreate(title=title, report_id=str(report.id)),
                organization_id=org_id, user_id=usr_id, commit=False,
            )
            step = Step(
                title=title,
                slug=f"step-{_uuid.uuid4().hex[:8]}",
                type=step_type,
                widget_id=getattr(query, "widget_id", None),
                query_id=str(query.id),
                code="",
                data={},
                data_model=initial_data_model or {},
                status="draft",
            )
            db.add(step)
            await db.flush()
            # Query.default_step_id <-> Step.query_id reference each other: set
            # the default with a Core UPDATE (as set_query_default_step_if_empty
            # does) and mirror it in memory without dirtying the Query.
            await db.execute(
                _update(type(query)).where(type(query).id == str(query.id)).values(default_step_id=str(step.id))
            )
            set_committed_value(query, "default_step_id", str(step.id))
            visualization = None
            if create_visualization:
                payload = VisualizationCreate(
                    title=title or "", status=viz_status or "draft",
                    report_id=str(report.id), query_id=str(query.id),
                    view=ViewSchema(**(viz_view or {})),
                )
                visualization = Visualization(
                    title=payload.title,
                    status=payload.status,
                    report_id=str(payload.report_id),
                    query_id=str(payload.query_id),
                    view=(payload.view.model_dump(exclude_none=True) if hasattr(payload.view, "model_dump") else payload.view) or {},
                )
                db.add(visualization)
            await db.commit()
            return query, step, visualization
        except Exception as e:
            self.logger.warning(f"create_query_step_visualization failed: {e}")
            try:
                await db.rollback()
            except Exception:
                pass
            raise

    async def update_step_with_data(self, db, step, data, *, organization_id=None):
        from app.services.viewer_data_policy import withhold_step_storage
        withheld = await withhold_step_storage(db, step, organization_id=organization_id)
        safe_data = {} if withheld else _to_json_safe(data)
        try:
            step.data = safe_data
            db.add(step)
            await db.commit()
        except Exception as exc:
            await db.rollback()
            logging.getLogger(__name__).exception(
                "update_step_with_data failed for step %s; persisting error payload",
                getattr(step, "id", None),
            )
            step.data = {} if withheld else {"error": f"failed to persist data: {type(exc).__name__}: {exc}"}
            db.add(step)
            try:
                await db.commit()
            except Exception:
                await db.rollback()
                raise
        await db.refresh(step)
        return step
    
    async def update_step_with_data_model(self, db, step, data_model, refresh: bool = True):
        # LEGACY path still used to persist Step.data_model; preferred flow sets Query+Visualization
        step.data_model = data_model
        db.add(step)
        await db.commit()
        if refresh:
            await db.refresh(step)
        return step

    async def ensure_step_default_view(self, db, step, theme_name: str | None = None, theme_overrides: dict | None = None):
        """Persist a minimal default view if none exists. Keep backend generic; frontend registry handles specifics."""
        try:
            existing_view = getattr(step, "view", None)
        except Exception:
            existing_view = None

        if existing_view and isinstance(existing_view, dict) and len(existing_view.keys()) > 0:
            return step

        # Minimal default; component-specific defaults live in the frontend
        default_view = { "theme": theme_name or "default" }
        if theme_overrides and isinstance(theme_overrides, dict) and theme_overrides:
            default_view["style"] = theme_overrides

        step.view = default_view
        db.add(step)
        await db.commit()
        await db.refresh(step)
        return step
    
    async def update_step_status(self, db, step, status, status_reason=None, refresh: bool = True):
        step.status = status
        step.status_reason = status_reason
        db.add(step)
        await db.commit()
        if refresh:
            await db.refresh(step)
        return step

    async def create_step_for_query(self, db, query, title: str, step_type: str, initial_data_model: dict | None = None):
        from app.models.step import Step
        import uuid as _uuid
        step = Step(
            title=title,
            slug=f"step-{_uuid.uuid4().hex[:8]}",
            type=step_type,
            widget_id=getattr(query, 'widget_id', None),
            query_id=str(query.id),
            code="",
            data={},
            data_model=initial_data_model or {},
            status="draft",
        )
        db.add(step)
        await db.commit()
        await db.refresh(step)
        return step
    
    async def update_widget_position_and_size(self, db, widget_id, x, y, width, height):
        # LEGACY (widget-based): deprecated in favor of visualization blocks in layout
        widget = await db.get(Widget, widget_id)
        widget.x = x
        widget.y = y
        widget.width = width
        widget.height = height
        widget.status = "published"

        db.add(widget)
        await db.commit()
        await db.refresh(widget)
        return widget
    
    async def create_text_widget(self, db, content, x, y, width, height, report_id):
        text_widget = TextWidget(
            content=content,
            x=x,
            y=y,
            width=width,
            height=height,
            report_id=report_id
        )

        db.add(text_widget)
        await db.commit()
        await db.refresh(text_widget)

        return text_widget
    
    async def delete_text_widgets_for_report(self, db, report_id):
        """Deletes all TextWidget entries associated with a given report_id."""
        stmt = delete(TextWidget).where(TextWidget.report_id == report_id)
        await db.execute(stmt)
        await db.commit()
        # No object to refresh after deletion
        logger.info(f"Deleted existing text widgets for report {report_id}") # Optional logging

    async def append_block_to_active_dashboard_layout(self, db, report_id: str, block: dict):
        """Append or update a block in the active dashboard layout for the report.
        - For widget blocks, position existing widgets
        - For text_widget blocks, create a TextWidget if needed, then position it
        """
        try:
            layout_svc = DashboardLayoutService()
            # Ensure there is an active layout (will create minimal if missing)
            await layout_svc.get_or_create_active_layout(db, report_id)

            btype = (block or {}).get("type")
            x = int((block or {}).get("x", 0))
            y = int((block or {}).get("y", 0))
            width = int((block or {}).get("width", 6))
            height = int((block or {}).get("height", 6))

            patch = None
            if btype == "widget":
                wid = (block or {}).get("widget_id") or (block or {}).get("id")
                if wid:
                    # Pass through view_overrides if any
                    vov = (block or {}).get("view_overrides")
                    patch = BlockPositionPatch(
                        type="widget",
                        widget_id=str(wid),
                        x=x, y=y, width=width, height=height,
                        view_overrides=vov,
                    )
            elif btype == "text_widget":
                text_widget_id = (block or {}).get("text_widget_id")
                # Try to reuse an existing text widget with same content/geometry to avoid duplicates
                if not text_widget_id:
                    content = (block or {}).get("content", "")
                    try:
                        from sqlalchemy import select as _select
                        existing = await db.execute(
                            _select(TextWidget).where(
                                TextWidget.report_id == report_id,
                                TextWidget.content == content,
                                TextWidget.x == x,
                                TextWidget.y == y,
                                TextWidget.width == width,
                                TextWidget.height == height,
                            )
                        )
                        existing_tw = existing.scalars().first()
                    except Exception:
                        existing_tw = None
                    if existing_tw:
                        text_widget_id = str(existing_tw.id)
                    else:
                        tw = await self.create_text_widget(db, content, x, y, width, height, report_id)
                        text_widget_id = str(tw.id)
                if text_widget_id:
                    vov = (block or {}).get("view_overrides")
                    patch = BlockPositionPatch(
                        type="text_widget",
                        text_widget_id=text_widget_id,
                        x=x, y=y, width=width, height=height,
                        view_overrides=vov,
                    )

            # Visualization blocks (new, preferred)
            if patch is None and btype == "visualization":
                viz_id = (block or {}).get("visualization_id") or (block or {}).get("id")
                if viz_id:
                    vov = (block or {}).get("view_overrides")
                    patch = BlockPositionPatch(
                        type="visualization",
                        visualization_id=str(viz_id),
                        x=x, y=y, width=width, height=height,
                        view_overrides=vov,
                    )

            # Inline text blocks (AI-generated, no DB reference)
            if patch is None and btype == "text":
                content = (block or {}).get("content", "")
                variant = (block or {}).get("variant")
                vov = (block or {}).get("view_overrides")
                patch = BlockPositionPatch(
                    type="text",
                    content=content,
                    variant=variant,
                    x=x, y=y, width=width, height=height,
                    view_overrides=vov,
                )

            # Card blocks with children
            if patch is None and btype == "card":
                chrome = (block or {}).get("chrome")
                children = (block or {}).get("children", [])
                vov = (block or {}).get("view_overrides")
                patch = BlockPositionPatch(
                    type="card",
                    chrome=chrome,
                    children=children,
                    x=x, y=y, width=width, height=height,
                    view_overrides=vov,
                )

            # Column layout blocks
            if patch is None and btype == "column_layout":
                columns = (block or {}).get("columns", [])
                vov = (block or {}).get("view_overrides")
                patch = BlockPositionPatch(
                    type="column_layout",
                    columns=columns,
                    x=x, y=y, width=width, height=height,
                    view_overrides=vov,
                )

            if patch is None:
                return None

            updated = await layout_svc.patch_active_layout_blocks(
                db, report_id, DashboardLayoutBlocksPatch(blocks=[patch])
            )
            return updated
        except Exception as e:
            self.logger.warning(f"append_block_to_active_dashboard_layout failed: {e}")
            return None

    async def get_active_dashboard_layout_blocks(self, db, report_id: str) -> list[dict]:
        """Return blocks for the active dashboard layout (or empty list)."""
        try:
            layout_svc = DashboardLayoutService()
            layout = await layout_svc.get_or_create_active_layout(db, report_id)
            return list(getattr(layout, "blocks", []) or [])
        except Exception as e:
            self.logger.warning(f"get_active_dashboard_layout_blocks failed: {e}")
            return []

    async def clear_active_layout_blocks(self, db, report_id: str):
        """Clear all blocks from the active dashboard layout (for fresh dashboard generation)."""
        try:
            layout_svc = DashboardLayoutService()
            layout = await layout_svc.get_or_create_active_layout(db, report_id)
            # Clear blocks by updating with empty array
            from sqlalchemy import update
            from app.models.dashboard_layout_version import DashboardLayoutVersion
            await db.execute(
                update(DashboardLayoutVersion)
                .where(DashboardLayoutVersion.id == layout.id)
                .values(blocks=[])
            )
            await db.commit()
            self.logger.info(f"Cleared blocks for layout {layout.id} in report {report_id}")
        except Exception as e:
            self.logger.warning(f"clear_active_layout_blocks failed: {e}")

    async def update_visualization_view(self, db, visualization, view: dict | ViewSchema):
        try:
            from app.schemas.visualization_schema import VisualizationUpdate
            patch = VisualizationUpdate(view=(view if isinstance(view, ViewSchema) else ViewSchema(**(view or {}))))
            from app.services.visualization_service import VisualizationService as _VS
            vs = _VS()
            updated = await vs.update(db, str(visualization.id), patch)
            return updated
        except Exception as e:
            self.logger.warning(f"update_visualization_view failed: {e}")
            return visualization
    
    async def update_report_title(self, db, report, title):
        # Instead of merging, let's fetch a fresh instance.
        # lazyload("*") avoids Report's lazy="selectin" cascade — only .title is touched.
        from sqlalchemy.orm import lazyload
        stmt = select(Report).where(Report.id == report.id).options(lazyload("*"))
        report = (await db.execute(stmt)).scalar_one()
        
        # Update the title
        report.title = title
        
        # Explicitly mark as modified
        db.add(report)
        await db.commit()
        await db.refresh(report)
        return report
    
    async def create_plan(self, db, report, content, completion):
        plan = Plan(
            content=content,
            completion_id=completion.id,
            report_id=report.id,
            organization_id=report.organization_id,
            user_id=completion.user_id
        )

        db.add(plan)
        await db.commit()
        await db.refresh(plan)

        return plan
    
    async def update_plan(self, db, plan, content):
        plan.content = content
        db.add(plan)
        await db.commit()
        await db.refresh(plan)
        return plan
    

    async def update_completion_status(self, db, completion, status):
        completion.status = status
        db.add(completion)
        await db.commit()
        await db.refresh(completion)
        return completion
        
    async def update_completion_scores(self, db, completion, instructions_score=None, context_score=None, reasoning=None):
        """Update instructions/context scores (+ judge rationale) for a completion.

        Scores go to the queryable scalar columns; the judge's combined
        rationale is merged into judge_json under the instructions/context keys.
        """
        if instructions_score is not None:
            completion.instructions_effectiveness = instructions_score
        if context_score is not None:
            completion.context_effectiveness = context_score

        judge = dict(completion.judge_json or {})
        if instructions_score is not None:
            judge["instructions"] = {"score": instructions_score, "reasoning": reasoning or ""}
        if context_score is not None:
            judge["context"] = {"score": context_score, "reasoning": reasoning or ""}
        completion.judge_json = judge  # reassign so SQLAlchemy detects the JSON change

        db.add(completion)
        await db.commit()
        await db.refresh(completion)
        from app.services.diagnosis.rollup import refresh_for_completion
        await refresh_for_completion(db, str(completion.id))
        return completion

    async def update_completion_response_score(self, db, completion, response_score, reasoning=None, answered=None):
        """Update response score (+ judge rationale) for a completion.

        ``answered`` (answered | partial | unanswered) feeds the run's outcome
        in monitoring; None when the judge did not run or did not say."""
        completion.response_score = response_score

        judge = dict(completion.judge_json or {})
        judge["response"] = {"score": response_score, "reasoning": reasoning or ""}
        if answered:
            judge["response"]["answered"] = answered
        completion.judge_json = judge  # reassign so SQLAlchemy detects the JSON change

        db.add(completion)
        await db.commit()
        await db.refresh(completion)
        from app.services.diagnosis.rollup import refresh_for_completion
        await refresh_for_completion(db, str(completion.id))
        # Surface a Review item when the judge scored this answer low (<3/5).
        # Cheap-guarded inside the emitter; never fatal to scoring.
        try:
            from app.services.review_producers import emit_low_confidence_for_completion
            await emit_low_confidence_for_completion(db, completion)
        except Exception as e:  # noqa: BLE001
            self.logger.warning("review: emit_low_confidence failed for completion %s: %s", completion.id, e)
        return completion

    async def create_instruction_from_draft(
        self,
        db,
        organization,
        text: str,
        title: str | None = None,
        category: str = "general",
        agent_execution_id: str = None,
        trigger_reason: str = None,
        ai_source: str | None = None,
        user_id: str | None = None,
        build = None,  # Optional InstructionBuild to add instruction to
    ) -> Instruction:
        """
        Create a single draft instruction owned by the system (user_id=None).

        Args:
            title: Optional short title for the instruction (UPPERCASE format recommended)
            build: Optional InstructionBuild to add this instruction to (for batching)
        """
        try:
            clean_text = (text or "").strip()
            if not clean_text:
                raise ValueError("Instruction text cannot be empty")

            instruction = Instruction(
                text=clean_text,
                title=title,
                status="draft",
                category=category or "general",
                user_id=user_id,
                global_status="suggested",
                is_seen=True,
                agent_execution_id=agent_execution_id,
                trigger_reason=trigger_reason,
                ai_source=ai_source,
                organization_id=str(organization.id),
                source_type='ai',  # Mark as AI-generated
            )
            db.add(instruction)
            await db.commit()
            await db.refresh(instruction)
            
            # === Build System Integration ===
            if build:
                try:
                    from app.services.instruction_version_service import InstructionVersionService
                    from app.services.build_service import BuildService
                    
                    version_service = InstructionVersionService()
                    build_service = BuildService()
                    
                    # Create version for this instruction
                    version = await version_service.create_version(
                        db, instruction, user_id=user_id
                    )
                    instruction.current_version_id = version.id
                    
                    # Add to the build
                    await build_service.add_to_build(
                        db, build.id, instruction.id, version.id
                    )
                    await db.commit()
                    
                    self.logger.debug(f"Added AI instruction {instruction.id} to build {build.id}")
                except Exception as build_error:
                    self.logger.warning(f"Failed to add instruction to build: {build_error}")
                    # Don't fail the instruction creation

            return instruction
        except Exception as e:
            self.logger.warning(f"create_instruction_from_draft failed: {e}")
            raise

    # ==============================
    # Agent Execution Tracking Methods
    # ==============================

    async def start_agent_execution(self, db, completion_id, organization_id=None, user_id=None, report_id=None, config_json=None, build_id=None, is_eval_run=False):
        """Start tracking an agent execution run.

        ``is_eval_run`` should be ``True`` when the execution is spawned by
        ``TestRunService`` to evaluate a test case. The ``run_eval`` tool
        reads this from runtime context and refuses to start a nested run.
        """
        from app.settings.config import settings

        execution = AgentExecution(
            completion_id=completion_id,
            organization_id=organization_id,
            user_id=user_id,
            report_id=report_id,
            status='in_progress',
            started_at=datetime.datetime.utcnow(),
            config_json=config_json or {},
            bow_version=settings.PROJECT_VERSION,
            build_id=build_id,
            is_eval_run=bool(is_eval_run),
        )
        # A conversation that already read a private connection stays private:
        # its context carries that content into this run.
        from app.services.private_content import inherits_private
        execution.content_private = await inherits_private(db, report_id=report_id)
        db.add(execution)
        await db.commit()
        await db.refresh(execution)
        return execution

    async def save_plan_decision(self, db, agent_execution, seq, loop_index, plan_type=None,
                               analysis_complete=False, reasoning=None, assistant=None,
                               final_answer=None, action_name=None, action_args_json=None,
                               metrics_json=None, context_snapshot_id=None, phase=None,
                               tool_intents=None):
        """Upsert a decision and optionally stage its tool intents atomically.

        The normal agent path already commits each final decision before tool
        dispatch. Inserting the intent rows in that same transaction makes a
        later hard process death recoverable without adding a commit or any
        latency to the planner/tool boundary.
        """
        stmt = select(PlanDecision).where(
            PlanDecision.agent_execution_id == agent_execution.id,
            PlanDecision.seq == seq,
        )
        existing = (await db.execute(stmt)).scalar_one_or_none()

        if existing:
            existing.loop_index = loop_index
            existing.plan_type = plan_type
            existing.analysis_complete = analysis_complete
            existing.reasoning = reasoning
            existing.assistant = assistant
            existing.final_answer = final_answer
            existing.action_name = action_name
            existing.action_args_json = action_args_json
            existing.metrics_json = metrics_json
            existing.context_snapshot_id = context_snapshot_id
            existing.phase = phase
            db.add(existing)
            staged_tools = await self._stage_tool_intents(
                db, agent_execution, existing, tool_intents or []
            )
            await self._commit_with_timeout(db, "save_plan_decision.update")
            await self._refresh_with_timeout(db, existing, "save_plan_decision.update")
            for tool_execution in staged_tools:
                try:
                    db.expunge(tool_execution)
                except Exception:
                    pass
            existing.durable_tool_executions = staged_tools
            return existing

        decision = PlanDecision(
            id=str(uuid.uuid4()),
            agent_execution_id=agent_execution.id,
            seq=seq,
            loop_index=loop_index,
            plan_type=plan_type,
            analysis_complete=analysis_complete,
            reasoning=reasoning,
            assistant=assistant,
            final_answer=final_answer,
            action_name=action_name,
            action_args_json=action_args_json,
            metrics_json=metrics_json,
            context_snapshot_id=context_snapshot_id,
            phase=phase,
        )
        db.add(decision)
        staged_tools = await self._stage_tool_intents(
            db, agent_execution, decision, tool_intents or [], assume_new=True
        )
        await self._commit_with_timeout(db, "save_plan_decision.insert")
        await self._refresh_with_timeout(db, decision, "save_plan_decision.insert")
        for tool_execution in staged_tools:
            try:
                db.expunge(tool_execution)
            except Exception:
                pass
        decision.durable_tool_executions = staged_tools
        return decision

    async def _stage_tool_intents(
        self, db, agent_execution, plan_decision, tool_intents, *, assume_new=False
    ):
        """Add missing intent rows to the decision's current transaction.

        ``tool_intents`` is ordered exactly as the provider emitted the calls.
        The unique (decision, action_index) key makes a decision-save retry
        idempotent while preserving parallel-call order.
        """
        if not tool_intents:
            return []

        existing_by_index = {}
        if not assume_new:
            rows = await db.execute(
                select(ToolExecution).where(
                    ToolExecution.plan_decision_id == str(plan_decision.id),
                    ToolExecution.action_index.is_not(None),
                )
            )
            existing_by_index = {
                int(row.action_index): row for row in rows.scalars().all()
            }

        staged = []
        for index, intent in enumerate(tool_intents):
            existing = existing_by_index.get(index)
            if existing is not None:
                staged.append(existing)
                continue
            arguments = intent.get("arguments") if isinstance(intent, dict) else {}
            tool_execution = ToolExecution(
                id=str(uuid.uuid4()),
                agent_execution_id=str(agent_execution.id),
                plan_decision_id=str(plan_decision.id),
                provider_call_id=(intent.get("id") if isinstance(intent, dict) else None),
                provider_name=(intent.get("provider") if isinstance(intent, dict) else None),
                provider_signature=(intent.get("signature") if isinstance(intent, dict) else None),
                action_index=index,
                tool_name=(intent.get("name") if isinstance(intent, dict) else "unknown_tool"),
                tool_action=(intent.get("type") if isinstance(intent, dict) else "tool_call"),
                trigger=(intent.get("trigger") if isinstance(intent, dict) else None),
                arguments_json=arguments if isinstance(arguments, dict) else {},
                status="in_progress",
                started_at=datetime.datetime.utcnow(),
            )
            db.add(tool_execution)
            staged.append(tool_execution)
        return staged

    async def start_tool_execution(self, db, agent_execution, plan_decision_id, tool_name,
                                  tool_action, arguments_json, attempt_number=1, max_retries=0,
                                  provider_call_id=None, provider_name=None,
                                  provider_signature=None, action_index=None,
                                  persist_before_dispatch=True, kind=None, trigger=None):
        """Persist a tool intent before its side effect is dispatched.

        The high-frequency planner path stages intents in the decision commit
        via :meth:`save_plan_decision`; this standalone path is for service
        calls that have no enclosing decision transaction.

        ``persist_before_dispatch=False`` is reserved for retrospective events
        (for example, a native provider search result that is only observable
        after the provider has already executed it). Those callers immediately
        finish the transient row, preserving the historical single-commit path.
        """
        tool_exec = ToolExecution(
            id=str(uuid.uuid4()),
            agent_execution_id=agent_execution.id,
            plan_decision_id=plan_decision_id,
            provider_call_id=provider_call_id,
            provider_name=provider_name,
            provider_signature=provider_signature,
            action_index=action_index,
            tool_name=tool_name,
            tool_action=tool_action,
            kind=kind,
            trigger=trigger,
            arguments_json=arguments_json,
            status='in_progress',
            started_at=datetime.datetime.utcnow(),
            attempt_number=attempt_number,
            max_retries=max_retries,
        )
        if persist_before_dispatch:
            db.add(tool_exec)
            await self._commit_with_timeout(db, "start_tool_execution")
            await self._refresh_with_timeout(db, tool_exec, "start_tool_execution")
            # The result may be committed by a short-lived background session.
            # Detaching avoids ever binding this instance to two AsyncSessions.
            try:
                db.expunge(tool_exec)
            except Exception:
                pass
        return tool_exec

    @staticmethod
    def _snapshot_tool_context(
        tool_execution,
        result_json,
        observation: dict | None = None,
    ) -> None:
        """Capture the bounded model-visible result without database I/O."""
        try:
            from app.ai.persisted_summary import build_tool_context_summary

            summary = build_tool_context_summary(
                tool_execution.tool_name,
                result_json,
                observation=observation,
            )
            if summary is not None:
                tool_execution.context_summary_json = summary
        except Exception:
            # The canonical result remains authoritative; context projection is
            # best-effort and must never fail a tool completion.
            logging.getLogger(__name__).warning(
                "tool context summary projection failed",
                exc_info=True,
            )

    @staticmethod
    def _configure_finished_tool_execution(
        tool_execution,
        result_model=None,
        summary: str | None = None,
        created_widget_id: str | None = None,
        created_step_id: str | None = None,
        created_visualization_ids: list[str] | None = None,
        error_message: str | None = None,
        success: bool = True,
        sub_timings_json: dict | None = None,
        context_snapshot_id: str | None = None,
        token_usage_json: dict | None = None,
        observation: dict | None = None,
    ):
        """Mutate an in-memory ToolExecution to its finished state (no DB I/O).

        Used by the agent loop to set fields synchronously so downstream
        sync code (e.g. tool.finished SSE) can read final values like
        duration_ms, while the actual DB INSERT is performed in a
        background task. Mirrors the field-setting half of
        :meth:`finish_tool_execution`.
        """
        # Normalize result_model -> dict (mirrors finish_tool_execution_from_models)
        if result_model and hasattr(result_model, 'model_dump'):
            result_json = result_model.model_dump()
        elif isinstance(result_model, dict):
            try:
                json.dumps(result_model, default=str)
                result_json = result_model
            except Exception:
                result_json = {"summary": summary or ""}
        else:
            result_json = None

        status = 'success' if success else 'error'
        tool_execution.status = status
        tool_execution.success = success
        tool_execution.completed_at = datetime.datetime.utcnow()
        if tool_execution.started_at:
            tool_execution.duration_ms = (
                tool_execution.completed_at - tool_execution.started_at
            ).total_seconds() * 1000.0
        tool_execution.result_summary = summary
        if result_json is not None and created_visualization_ids and isinstance(result_json, dict):
            result_json = {**result_json, "created_visualization_ids": created_visualization_ids}
        tool_execution.result_json = result_json
        tool_execution.created_widget_id = created_widget_id
        tool_execution.created_step_id = created_step_id
        try:
            if created_visualization_ids:
                refs = tool_execution.artifact_refs_json or {}
                vis_list = list(refs.get('visualizations') or [])
                for vid in created_visualization_ids:
                    if vid and vid not in vis_list:
                        vis_list.append(vid)
                refs['visualizations'] = vis_list
                tool_execution.artifact_refs_json = refs
        except Exception:
            pass
        tool_execution.error_message = error_message
        tool_execution.token_usage_json = token_usage_json
        ProjectManager._snapshot_tool_context(
            tool_execution,
            result_json,
            observation=observation,
        )
        tool_execution.context_snapshot_id = context_snapshot_id
        tool_execution.sub_timings_json = sub_timings_json
        return tool_execution

    async def commit_finished_tool_execution(self, db, tool_execution):
        """Commit a pre-configured ToolExecution by INSERT-or-UPDATE.

        Pairs with :meth:`_configure_finished_tool_execution` to support
        the agent loop's split sync-mutate / async-commit pattern. The
        ToolExecution is added to the supplied (background) session and
        committed there.
        """
        # Staged intents are explicitly detached after their decision commit,
        # so attaching them here emits one UPDATE without merge's read-before-
        # write SELECT. Retrospective provider events are transient and emit
        # one INSERT through the same path.
        persisted_tool = self._attach_tool_execution(db, tool_execution)
        await self._commit_with_timeout(db, "commit_finished_tool_execution")
        return persisted_tool

    async def commit_tool_and_attach_block(self, db, completion, agent_execution, tool_execution, block_id: str | None = None):
        """Atomically UPDATE a finished ToolExecution and attach its block.
        CompletionBlock (FK + status + title + duration) in a single transaction.

        Replaces the older two-commit pattern (commit_finished_tool_execution
        then upsert_block_for_tool) which could leave block.tool_execution_id
        NULL if the second commit failed: the block would render empty on
        every subsequent GET. Both writes now land or roll back together.

        block_id: when provided, look up the target block by its primary key
        instead of (agent_execution_id, plan_decision_id). The fallback
        lookup-by-plan_decision_id was unique under one-tool-per-turn, but
        the multi-tool dispatch path emits N blocks per plan_decision; pass
        the per-action block id to disambiguate.
        """
        # Pre-assign id so legacy callers that did not stage an intent remain
        # compatible. New planner calls always find the pre-dispatch row here.
        if not getattr(tool_execution, "id", None):
            tool_execution.id = str(uuid.uuid4())
        # See commit_finished_tool_execution: a detached staged intent updates
        # in place and a legacy transient record inserts, both without a
        # read-before-write SELECT.
        persisted_tool = self._attach_tool_execution(db, tool_execution)

        block = None
        if block_id:
            stmt = select(CompletionBlock).where(CompletionBlock.id == block_id)
            existing = (await db.execute(stmt)).scalar_one_or_none()
        elif persisted_tool.plan_decision_id:
            stmt = select(CompletionBlock).where(
                CompletionBlock.agent_execution_id == agent_execution.id,
                CompletionBlock.plan_decision_id == persisted_tool.plan_decision_id,
            )
            existing = (await db.execute(stmt)).scalar_one_or_none()
        else:
            existing = None
        if existing is not None:
            existing.tool_execution_id = str(persisted_tool.id)
            existing.title = f"{existing.title.split(' →')[0]} → {persisted_tool.tool_name}"
            if persisted_tool.status == 'success':
                existing.status = 'completed'
            elif persisted_tool.status == 'background':
                # Detached (docs/design/background-tool-execution.md): the
                # block's job of showing the call is done; the card renders
                # the run's state from tool_execution.status.
                existing.status = 'completed'
            elif persisted_tool.status == 'error':
                existing.status = 'error'
            else:
                existing.status = 'in_progress'
            existing.completed_at = persisted_tool.completed_at
            if existing.started_at and existing.completed_at:
                existing.duration_ms = (existing.completed_at - existing.started_at).total_seconds() * 1000.0
            db.add(existing)
            block = existing

        await self._commit_with_timeout(db, "commit_tool_and_attach_block")
        if block is not None:
            await self._refresh_with_timeout(db, block, "commit_tool_and_attach_block.block")
        return block

    @staticmethod
    def _attach_tool_execution(db, tool_execution):
        """Attach an intent without a read-before-write database round trip.

        The normal path receives a detached staged row. A long-lived session
        may already have loaded the same identity for UI/audit work, though;
        update that in-map instance instead of issuing ``merge()`` (which
        SELECTs) or trying to attach a duplicate identity.
        """
        identity_key = db.sync_session.identity_key(
            ToolExecution,
            (str(tool_execution.id),),
        )
        persisted = db.sync_session.identity_map.get(identity_key)
        if persisted is None or persisted is tool_execution:
            db.add(tool_execution)
            return tool_execution

        for field in (
            "tool_name", "tool_action", "arguments_json", "status", "success",
            "started_at", "completed_at", "duration_ms", "attempt_number",
            "max_retries", "token_usage_json", "sub_timings_json",
            "result_summary", "result_json", "context_summary_json",
            "artifact_refs_json",
            "created_widget_id", "created_step_id", "context_snapshot_id",
            "error_message", "provider_call_id", "provider_name",
            "provider_signature", "action_index",
        ):
            setattr(persisted, field, getattr(tool_execution, field, None))
        return persisted

    async def insert_standalone_tool_block(self, db, completion, agent_execution, tool_execution,
                                           loop_index: int, title: str, icon: str = "🔧",
                                           block_index: int | None = None):
        """Insert a CompletionBlock that renders a tool execution on its own
        (source_type='tool_execution', no plan_decision). Used for provider-
        executed tools like native web search that aren't planner tool_calls.

        block_index: explicit ordering key. When omitted, derived from a fresh
        seq. Callers that want the block to sort relative to a sibling decision
        block (e.g. web searches just before the answer) pass it directly."""
        if block_index is None:
            seq = await self.next_seq(db, agent_execution)
            block_index = int((seq or 0) * 100)
        block = CompletionBlock(
            completion_id=str(completion.id),
            agent_execution_id=str(agent_execution.id),
            source_type='tool_execution',
            plan_decision_id=None,
            tool_execution_id=str(tool_execution.id),
            block_index=int(block_index),
            loop_index=loop_index,
            title=title,
            status='completed' if getattr(tool_execution, 'success', False) else 'error',
            icon=icon,
            content=None,
            reasoning=None,
            started_at=getattr(tool_execution, 'started_at', None),
            completed_at=getattr(tool_execution, 'completed_at', None),
        )
        db.add(block)
        await self._commit_with_timeout(db, "insert_standalone_tool_block")
        await self._refresh_with_timeout(db, block, "insert_standalone_tool_block")
        return block

    async def finish_tool_execution(self, db, tool_execution, status, success, result_summary=None,
                                   result_json=None, created_widget_id=None, created_step_id=None, created_visualization_ids: list[str] | None = None,
                                   error_message=None, token_usage_json=None, context_snapshot_id=None,
                                   sub_timings_json=None, observation: dict | None = None):
        """Finish tracking a tool execution."""
        tool_execution.status = status
        tool_execution.success = success
        tool_execution.completed_at = datetime.datetime.utcnow()
        if tool_execution.started_at:
            tool_execution.duration_ms = (tool_execution.completed_at - tool_execution.started_at).total_seconds() * 1000.0
        tool_execution.result_summary = result_summary
        # Merge created_visualization_ids into result_json for context builder access
        if result_json is not None and created_visualization_ids:
            if isinstance(result_json, dict):
                result_json = {**result_json, "created_visualization_ids": created_visualization_ids}
        tool_execution.result_json = result_json
        tool_execution.created_widget_id = created_widget_id
        tool_execution.created_step_id = created_step_id
        # Merge created visualization ids into artifact_refs_json (list-based)
        try:
            if created_visualization_ids:
                refs = tool_execution.artifact_refs_json or {}
                vis_list = list(refs.get('visualizations') or [])
                for vid in created_visualization_ids:
                    if vid and vid not in vis_list:
                        vis_list.append(vid)
                refs['visualizations'] = vis_list
                tool_execution.artifact_refs_json = refs
        except Exception:
            pass
        tool_execution.error_message = error_message
        tool_execution.token_usage_json = token_usage_json
        self._snapshot_tool_context(
            tool_execution,
            result_json,
            observation=observation,
        )
        tool_execution.context_snapshot_id = context_snapshot_id
        tool_execution.sub_timings_json = sub_timings_json
        persisted_tool = self._attach_tool_execution(db, tool_execution)
        await self._commit_with_timeout(db, "finish_tool_execution")
        await self._refresh_with_timeout(db, persisted_tool, "finish_tool_execution")
        return persisted_tool

    # Pydantic-friendly helpers
    async def save_plan_decision_from_model(self, db, agent_execution, seq: int, loop_index: int,
                                           planner_decision_model, context_snapshot_id: str | None = None,
                                           phase: str | None = None,
                                           persist_tool_intents: bool = False,
                                           max_tool_intents: int | None = None):
        to_dict = planner_decision_model.model_dump() if hasattr(planner_decision_model, 'model_dump') else dict(planner_decision_model)
        action = to_dict.get('action') or {}
        actions = list(to_dict.get('actions') or [])
        if not actions and action:
            actions = [action]
        if max_tool_intents is not None:
            actions = actions[:max(max_tool_intents, 0)]
        metrics = to_dict.get('metrics') or None
        return await self.save_plan_decision(
            db,
            agent_execution=agent_execution,
            seq=seq,
            loop_index=loop_index,
            plan_type=to_dict.get('plan_type'),
            analysis_complete=bool(to_dict.get('analysis_complete', False)),
            reasoning=to_dict.get('reasoning_message'),
            assistant=to_dict.get('assistant_message'),
            final_answer=to_dict.get('final_answer'),
            action_name=(action.get('name') if isinstance(action, dict) else getattr(action, 'name', None)),
            action_args_json=(action.get('arguments') if isinstance(action, dict) else getattr(action, 'arguments', None)),
            metrics_json=(metrics.model_dump() if hasattr(metrics, 'model_dump') else metrics),
            context_snapshot_id=context_snapshot_id,
            phase=phase,
            tool_intents=(actions if persist_tool_intents else None),
        )

    async def save_plan_decision_with_retry(
        self, db, agent_execution, seq, loop_index,
        plan_type=None, analysis_complete=False, reasoning=None, assistant=None,
        final_answer=None, action_name=None, action_args_json=None,
        metrics_json=None, context_snapshot_id=None,
        _retry_delay_s: float = 0.25,
    ):
        """Call save_plan_decision with one retry on timeout or connection errors."""
        from sqlalchemy.exc import OperationalError, DisconnectionError
        _retryable = (DBCommitTimeoutError, OperationalError, DisconnectionError)
        kwargs = dict(
            agent_execution=agent_execution, seq=seq, loop_index=loop_index,
            plan_type=plan_type, analysis_complete=analysis_complete,
            reasoning=reasoning, assistant=assistant, final_answer=final_answer,
            action_name=action_name, action_args_json=action_args_json,
            metrics_json=metrics_json, context_snapshot_id=context_snapshot_id,
        )
        try:
            return await self.save_plan_decision(db, **kwargs)
        except _retryable as exc:
            self.logger.warning(
                f"save_plan_decision failed ({exc!r}), retrying once after {_retry_delay_s}s"
            )
            await asyncio.sleep(_retry_delay_s)
            return await self.save_plan_decision(db, **kwargs)

    async def start_tool_execution_from_models(self, db, agent_execution, plan_decision_id: str | None,
                                              tool_name: str, tool_action: str | None, tool_input_model,
                                              attempt_number: int = 1, max_retries: int = 0,
                                              provider_call_id: str | None = None,
                                              provider_name: str | None = None,
                                              provider_signature: str | None = None,
                                              action_index: int | None = None):
        args = tool_input_model.model_dump() if hasattr(tool_input_model, 'model_dump') else dict(tool_input_model)
        return await self.start_tool_execution(
            db,
            agent_execution=agent_execution,
            plan_decision_id=plan_decision_id,
            tool_name=tool_name,
            tool_action=tool_action,
            arguments_json=args,
            attempt_number=attempt_number,
            max_retries=max_retries,
            provider_call_id=provider_call_id,
            provider_name=provider_name,
            provider_signature=provider_signature,
            action_index=action_index,
        )

    async def finish_tool_execution_from_models(self, db, tool_execution,
                                               result_model=None,
                                               summary: str | None = None,
                                               created_widget_id: str | None = None,
                                               created_step_id: str | None = None,
                                               created_visualization_ids: list[str] | None = None,
                                               error_message: str | None = None,
                                               context_snapshot_id: str | None = None,
                                               success: bool = True,
                                               sub_timings_json: dict | None = None,
                                               observation: dict | None = None):
        # Handle result_model appropriately
        if result_model and hasattr(result_model, 'model_dump'):
            # Pydantic model - convert to dict
            result_json = result_model.model_dump()
        elif result_model is not None:
            # Regular dict - make sure it's JSON-serializable
            import json
            try:
                # Test if it can be serialized to JSON
                json.dumps(result_model, default=str)
                result_json = result_model
            except (TypeError, ValueError) as e:
                # If serialization fails, create a safe version
                result_json = {
                    "error": "Failed to serialize tool output",
                    "message": str(e),
                    "safe_summary": str(result_model)[:1000] + "..." if len(str(result_model)) > 1000 else str(result_model)
                }
        else:
            result_json = None
            
        status = 'success' if success else 'error'
        return await self.finish_tool_execution(
            db,
            tool_execution=tool_execution,
            status=status,
            success=success,
            result_summary=summary,
            result_json=result_json,
            created_widget_id=created_widget_id,
            created_step_id=created_step_id,
            created_visualization_ids=created_visualization_ids,
            error_message=error_message,
            context_snapshot_id=context_snapshot_id,
            sub_timings_json=sub_timings_json,
            observation=observation,
        )

    async def save_context_snapshot(self, db, agent_execution, kind, context_view_json, 
                                   prompt_text=None, prompt_tokens=None):
        """Save a context snapshot."""
        import json
        from datetime import datetime
        
        # Custom JSON encoder for datetime objects
        def json_encoder(obj):
            if isinstance(obj, datetime):
                return obj.isoformat()
            raise TypeError(f"Object of type {type(obj)} is not JSON serializable")
        
        # Ensure JSON serialization works by converting to string and back
        if isinstance(context_view_json, dict):
            json_str = json.dumps(context_view_json, default=json_encoder)
            context_view_json = json.loads(json_str)
        
        snapshot = ContextSnapshot(
            agent_execution_id=agent_execution.id,
            kind=kind,
            context_view_json=context_view_json,
            prompt_text=prompt_text,
            prompt_tokens=str(prompt_tokens) if prompt_tokens else None,
        )
        db.add(snapshot)
        await db.commit()
        # No refresh: callers use the (client-side) id, and a refresh re-read
        # the whole snapshot JSON right after writing it.
        return snapshot

    async def finish_agent_execution(self, db, agent_execution, status, first_token_ms=None,
                                    thinking_ms=None, token_usage_json=None, error_json=None):
        """Finish an agent execution run."""
        # If metrics are not provided, derive them from PlanDecision rows
        if first_token_ms is None or thinking_ms is None or token_usage_json is None:
            try:
                from sqlalchemy import select
                from app.models.plan_decision import PlanDecision

                prompt_total = 0
                completion_total = 0
                total_tokens_total = 0
                derived_first_token_ms = None
                derived_thinking_ms = None

                stmt = select(PlanDecision).where(PlanDecision.agent_execution_id == str(agent_execution.id)).order_by(PlanDecision.seq.asc())
                rows = (await db.execute(stmt)).scalars().all()
                for pd in rows:
                    metrics = getattr(pd, 'metrics_json', None) or {}
                    token_usage = metrics.get('token_usage') or {}
                    try:
                        prompt_total += int(token_usage.get('prompt_tokens') or 0)
                        completion_total += int(token_usage.get('completion_tokens') or 0)
                        total_tokens_total += int(token_usage.get('total_tokens') or 0)
                    except Exception:
                        pass
                    if derived_first_token_ms is None:
                        ft = metrics.get('first_token_ms')
                        if isinstance(ft, (int, float)):
                            derived_first_token_ms = float(ft)
                    tm = metrics.get('thinking_ms')
                    if isinstance(tm, (int, float)):
                        derived_thinking_ms = float(tm)

                if token_usage_json is None and (prompt_total or completion_total or total_tokens_total):
                    token_usage_json = {
                        'prompt_tokens': prompt_total,
                        'completion_tokens': completion_total,
                        'total_tokens': total_tokens_total or (prompt_total + completion_total),
                    }
                if first_token_ms is None:
                    first_token_ms = derived_first_token_ms
                if thinking_ms is None:
                    thinking_ms = derived_thinking_ms
            except Exception:
                pass

        agent_execution.status = status
        agent_execution.completed_at = datetime.datetime.utcnow()
        if agent_execution.started_at:
            agent_execution.total_duration_ms = (agent_execution.completed_at - agent_execution.started_at).total_seconds() * 1000.0
        agent_execution.first_token_ms = first_token_ms
        agent_execution.thinking_ms = thinking_ms
        agent_execution.token_usage_json = token_usage_json
        agent_execution.error_json = error_json
        db.add(agent_execution)
        await db.commit()
        await db.refresh(agent_execution)
        # Diagnosis rollup: denormalise what the explorer filters on, now that
        # every tool call and (attributed) usage record for the run exists.
        from app.services.diagnosis.rollup import refresh_after_run
        await refresh_after_run(db, str(agent_execution.id))
        return agent_execution

    async def next_seq(self, db, agent_execution):
        """Get next sequence number for streaming events.
        
        This is in-memory only - no DB commit per call for streaming performance.
        The latest_seq will be persisted when the agent execution completes.

        The live counter is a plain (unmapped) attribute on the instance: a
        rollback of the shared session expires `latest_seq`, and reading an
        expired column lazy-loads — MissingGreenlet under AsyncSession — and
        would also rewind the counter to the last committed value (duplicate
        SSE seqs). Neither can happen to an unmapped attribute.
        """
        seq = agent_execution.__dict__.get("_stream_seq")
        if seq is None:
            # Seed from the loaded column value without triggering a load.
            seq = inspect(agent_execution).dict.get("latest_seq") or 0
        seq += 1
        agent_execution._stream_seq = seq
        agent_execution.latest_seq = seq
        return seq

    # ==============================
    # Completion Blocks (Timeline Projection)
    # ==============================

    async def upsert_block_for_decision(self, db, completion, agent_execution, plan_decision: PlanDecision, preferred_id: str | None = None, force_insert: bool = False, tool_index: int = 0, tool_execution_id: str | None = None):
        """Create or update a render-ready block for a plan decision.

        preferred_id: if no existing block is found, create with this ID so the
        frontend's pre-emitted placeholder block.upsert stays consistent.

        force_insert: when True, skip the (agent_execution_id, loop_index,
        source_type='decision') upsert lookup and always insert a fresh
        block. Used by the multi-tool agent path where one planner turn
        produces multiple sequential tool blocks under the same loop_index
        — each needs its own block keyed by its own plan_decision_id.

        tool_index: sub-index within the decision (0..N-1) used to
        derive a stable block_index that orders multi-tool sub-blocks under
        their parent decision. With one-tool-per-turn this stays 0 and is
        a no-op for ordering.

        tool_execution_id: optionally pre-assign the FK to tool_executions
        at insert time. Avoids a transient (NULL tool_execution_id, same
        plan_decision_id) duplicate when fanning out N tools in a single
        turn — the unique constraint treats NULLs as distinct so it is not
        a hard collision today, but pre-assigning keeps the row coherent
        from creation.
        """
        # Determine ordering and presentation. seq*100 leaves 100 sub-slots
        # per decision for multi-tool sub-blocks (tool_index 0..99). Old
        # rows that used seq*10 still order correctly within their own
        # agent_execution since we never mix old/new ids for the same run.
        block_index = int((plan_decision.seq or 0) * 100 + (tool_index or 0))
        title = f"Planning ({plan_decision.plan_type or 'unknown'})"
        status = 'completed' if plan_decision.analysis_complete else 'in_progress'
        icon = '🧠'
        # Project content rules:
        # - If analysis is complete: prefer final_answer, fall back to assistant
        # - If analysis is not complete: surface assistant text so the UI isn't stuck on "Thinking"
        # - Multi-tool sub-blocks (tool_index >= 1) carry NO content/reasoning:
        #   the decision has ONE assistant message and it belongs to the primary
        #   block — copying it onto every sub-block renders the same sentence
        #   above each tool card and duplicates it in the rebuilt transcript.
        if plan_decision.analysis_complete:
            content = plan_decision.final_answer or plan_decision.assistant or None
        else:
            content = plan_decision.assistant or None
        reasoning = plan_decision.reasoning or None
        if tool_index and tool_index > 0:
            content = None
            reasoning = None

        # Try to find an existing block for this loop iteration. Skip the
        # lookup when force_insert is True so multi-tool sub-decisions get
        # their own distinct block instead of stomping on the primary one.
        if force_insert:
            existing = None
        else:
            stmt = select(CompletionBlock).where(
                CompletionBlock.agent_execution_id == agent_execution.id,
                CompletionBlock.loop_index == plan_decision.loop_index,
                CompletionBlock.source_type == 'decision',
            )
            existing = (await db.execute(stmt)).scalar_one_or_none()

        if existing:
            # Update existing block with latest decision info
            existing.plan_decision_id = str(plan_decision.id)  # Update to latest decision ID
            existing.block_index = block_index
            existing.loop_index = plan_decision.loop_index
            existing.title = title
            existing.status = status
            existing.icon = icon
            existing.content = content
            existing.reasoning = reasoning
            if plan_decision.analysis_complete and not existing.completed_at:
                existing.completed_at = datetime.datetime.utcnow()
            db.add(existing)
            await self._commit_with_timeout(db, "upsert_block_for_decision.update")
            await self._refresh_with_timeout(db, existing, "upsert_block_for_decision.update")
            return existing

        block_kwargs = dict(
            completion_id=str(completion.id),
            agent_execution_id=str(agent_execution.id),
            source_type='decision',
            plan_decision_id=str(plan_decision.id),
            tool_execution_id=tool_execution_id,
            block_index=block_index,
            loop_index=plan_decision.loop_index,
            title=title,
            status=status,
            icon=icon,
            content=content,
            reasoning=reasoning,
            started_at=plan_decision.created_at,
            completed_at=plan_decision.updated_at if plan_decision.analysis_complete else None,
        )
        if preferred_id:
            block_kwargs['id'] = preferred_id
        block = CompletionBlock(**block_kwargs)
        db.add(block)
        await self._commit_with_timeout(db, "upsert_block_for_decision.insert")
        await self._refresh_with_timeout(db, block, "upsert_block_for_decision.insert")
        return block

    async def upsert_block_for_tool(self, db, completion, agent_execution, tool_execution: ToolExecution):
        """Update existing decision block with tool execution data."""
        # Find the block for the related decision
        if not tool_execution.plan_decision_id:
            return None  # No decision to update
            
        # Find the decision block for this plan_decision_id to update with tool info
        stmt = select(CompletionBlock).where(
            CompletionBlock.agent_execution_id == agent_execution.id,
            CompletionBlock.plan_decision_id == tool_execution.plan_decision_id,
        )
        existing = (await db.execute(stmt)).scalar_one_or_none()
        
        if not existing:
            return None  # No decision block to update
            
        # Update block with tool execution info
        existing.tool_execution_id = str(tool_execution.id)
        existing.title = f"{existing.title.split(' →')[0]} → {tool_execution.tool_name}"
        # Normalize status values for blocks
        if tool_execution.status == 'success':
            existing.status = 'completed'
        elif tool_execution.status == 'error':
            existing.status = 'error'
        else:
            existing.status = 'in_progress'
        existing.completed_at = tool_execution.completed_at
        if existing.started_at and existing.completed_at:
            existing.duration_ms = (existing.completed_at - existing.started_at).total_seconds() * 1000.0

        db.add(existing)
        await self._commit_with_timeout(db, "upsert_block_for_tool")
        await self._refresh_with_timeout(db, existing, "upsert_block_for_tool")
        return existing

    async def rebuild_completion_from_blocks(self, db, completion, agent_execution):
        """Recompose transcript content/reasoning from stored blocks."""
        stmt = select(CompletionBlock).where(
            CompletionBlock.completion_id == completion.id
        ).order_by(CompletionBlock.block_index)
        blocks = (await db.execute(stmt)).scalars().all()

        content_parts = []
        reasoning_parts = []
        for b in blocks:
            if b.content:
                status_suffix = ' ✓' if b.status == 'completed' else ' ⏳' if b.status == 'in_progress' else ' ✗'
                content_parts.append(f"**{b.icon} {b.title}{status_suffix}**\n{b.content}")
            if b.reasoning:
                reasoning_parts.append(b.reasoning)

        # Ensure dict
        base = completion.completion if isinstance(completion.completion, dict) else {}
        content = '\n\n'.join(content_parts)
        # A failed turn's content is what the reader is told went wrong; the
        # partial text it streamed before that stays in its blocks.
        failure = base.get('error')
        if completion.status == 'error' and isinstance(failure, dict) and failure.get('message'):
            content = failure['message']
        completion.completion = {
            **base,
            'content': content,
            'reasoning': ' | '.join(reasoning_parts[-3:]) if reasoning_parts else base.get('reasoning') if isinstance(base, dict) else None,
        }
        db.add(completion)
        await self._commit_with_timeout(db, "rebuild_completion_from_blocks")
        await self._refresh_with_timeout(db, completion, "rebuild_completion_from_blocks")
        return completion

    async def mark_error_on_latest_block(self, db, agent_execution, error_message: str | None = None):
        """Mark the latest decision block as error and append error message to its content."""
        from datetime import datetime
        stmt = select(CompletionBlock).where(
            CompletionBlock.agent_execution_id == agent_execution.id
        ).order_by(CompletionBlock.block_index.desc())
        block = (await db.execute(stmt)).scalar_one_or_none()
        if not block:
            return None
        block.status = 'error'
        if error_message:
            base = block.content or ''
            suffix = f"\n\nError: {error_message}"
            block.content = (base + suffix) if suffix not in base else base
        if not block.completed_at:
            block.completed_at = datetime.utcnow()
        db.add(block)
        await db.commit()
        await db.refresh(block)
        return block
