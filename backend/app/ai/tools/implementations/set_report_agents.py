"""set_report_agents — load agents: the one way schema enters the planner.

ACTION tool. Sets ``report.focused_data_source_ids`` (the agents whose schema
is in context). ``mode="add"`` (default) loads next to the current focus,
``mode="replace"`` keeps only the given agents. The observation is a short
acknowledgement and carries NO schema: the planner appends each newly loaded
agent's schema to the conversation once, before the next step
(AgentV2._append_loaded_agents). Selection semantics:

  - **Auto** (no manual agent selection on the report): every accessible agent
    is already in scope — the tool only writes the focus, freely.
  - **Manual** (the user picked agents): the selection is a HARD scope.
    Focusing within it is free; an agent outside it is rejected outright — the
    user widens the scope themselves from the agent selector.
  - **training**: the actor curates agents they manage — attach without
    confirmation (mirrors create_agent).

An empty list clears the focus (back to automatic selection).
"""
from typing import Any, AsyncIterator, Dict, List, Type
import logging

from pydantic import BaseModel

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.set_report_agents import (
    SetReportAgentsInput,
    SetReportAgentsOutput,
)
from app.ai.tools.schemas.events import (
    ToolEvent,
    ToolStartEvent,
    ToolEndEvent,
    ToolErrorEvent,
)

logger = logging.getLogger(__name__)


async def _table_counts(db, ds_ids: List[str]) -> Dict[str, int]:
    """Active table count per agent, for the acknowledgement line."""
    if not ds_ids:
        return {}
    try:
        from sqlalchemy import func, select
        from app.models.datasource_table import DataSourceTable
        rows = (await db.execute(
            select(DataSourceTable.datasource_id, func.count())
            .where(DataSourceTable.datasource_id.in_(ds_ids), DataSourceTable.is_active == True)  # noqa: E712
            .group_by(DataSourceTable.datasource_id)
        )).all()
        return {str(d): int(n) for d, n in rows}
    except Exception:
        logger.debug("set_report_agents: table count failed", exc_info=True)
        return {}


class SetReportAgentsTool(Tool):
    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="set_report_agents",
            description=(
                "ACTION: Load agents (data sources) for this report. Their tables/tools "
                "schema is added to your context at the next step; the other agents stay "
                "listed in the thin <available_agents> roster. Use after search_agents to "
                "load the agent(s) you'll work with — mode=add (default) keeps the agents "
                "already loaded, mode=replace keeps only these. An empty list clears the "
                "focus (revert to automatic selection). When the user has manually selected agents on this report, "
                "that selection is a hard scope: agents outside it are rejected — if "
                "the task needs another agent, tell the user to add it from the agent "
                "selector. In training mode this attaches agents you manage without "
                "asking."
            ),
            category="action",
            version="2.0.0",
            input_schema=SetReportAgentsInput.model_json_schema(),
            output_schema=SetReportAgentsOutput.model_json_schema(),
            max_retries=1,
            timeout_seconds=20,
            idempotent=False,
            required_permissions=[],
            tags=["agent", "data_source", "focus"],
            allowed_modes=["chat", "training"],
            examples=[
                {"input": {"agent_ids": ["<agent-id>"], "reason": "Need order-level revenue tables",
                           "title": "Focusing on the Sales agent"},
                 "description": "Focus a single agent found via search_agents."},
                {"input": {"agent_ids": []}, "description": "Clear the focus."},
            ],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return SetReportAgentsInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return SetReportAgentsOutput

    async def run_stream(
        self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]
    ) -> AsyncIterator[ToolEvent]:
        try:
            data = SetReportAgentsInput(**(tool_input or {}))
        except Exception as e:
            yield ToolErrorEvent(type="tool.error", payload={"error": f"Invalid input: {e}", "code": "INVALID_INPUT"})
            return

        yield ToolStartEvent(type="tool.start", payload={
            "agent_ids": data.agent_ids, "mode": data.mode, "reason": data.reason, "title": data.title,
        })

        db = runtime_ctx.get("db")
        organization = runtime_ctx.get("organization")
        user = runtime_ctx.get("user")
        report = runtime_ctx.get("report")
        mode = runtime_ctx.get("mode") or "chat"
        if not all([db, organization, report]):
            yield ToolErrorEvent(type="tool.error", payload={"error": "set_report_agents requires an active report.", "code": "MISSING_CONTEXT"})
            return

        try:
            from app.ai.tools.implementations.agent_focus_common import (
                report_selection_is_auto,
                user_can_focus_agent,
            )
            from app.models.data_source import DataSource
            from sqlalchemy import select

            requested = [str(x) for x in (data.agent_ids or [])]

            # Clear focus.
            if not requested:
                report.focused_data_source_ids = None
                db.add(report)
                await db.commit()
                msg = "Cleared the agent focus — back to automatic selection."
                out = SetReportAgentsOutput(success=True, focused_agent_ids=[], focused_agent_names=[], message=msg)
                yield ToolEndEvent(type="tool.end", payload={"output": out.model_dump(),
                                    "observation": {"summary": msg, "artifacts": []}})
                return

            is_auto = report_selection_is_auto(report)
            attached_by_id = {str(ds.id): ds for ds in (report.data_sources or [])}
            from app.ai.tools.implementations.agent_focus_common import signin_required_ids, resolve_candidate_agents
            folder_scoped = bool(getattr(report, "agent_folder_id", None))
            if folder_scoped:
                candidates, _, _ = await resolve_candidate_agents(db, organization, user, report, mode)
                attached_by_id = {str(ds.id): ds for ds in candidates}
                # Folder rules commonly name an agent. Resolve exact, unique names
                # only inside the already-authorized roster. Persist stable IDs.
                by_name = {}
                for ds in candidates:
                    by_name.setdefault(ds.name, []).append(str(ds.id))
                requested = [by_name[key][0] if key not in attached_by_id and len(by_name.get(key, [])) == 1 else key
                             for key in requested]

            valid: List[Any] = []          # (ds, needs_attach)
            rejected: List[str] = []
            out_of_scope: List[str] = []
            for did in requested:
                ds = attached_by_id.get(did)
                if ds is not None:
                    if mode == "training" and not folder_scoped and not await user_can_focus_agent(db, organization, user, did, mode):
                        rejected.append(did)
                        continue
                    valid.append((ds, False))
                    continue
                # Not in the report's selection. A MANUAL selection is a hard
                # scope in chat/deep — never attach beyond it.
                if folder_scoped or not is_auto:
                    rejected.append(did)
                    out_of_scope.append(did)
                    continue
                from sqlalchemy.orm import selectinload
                ds = (await db.execute(
                    select(DataSource)
                    .options(selectinload(DataSource.connections))
                    .where(
                        DataSource.id == did,
                        DataSource.organization_id == str(organization.id),
                    )
                )).scalar_one_or_none()
                if ds is None or not await user_can_focus_agent(db, organization, user, did, mode):
                    rejected.append(did)
                    continue
                # Under Auto the agent is already in scope (resolution covers
                # it) — attaching would silently convert Auto into a manual
                # pin. Only training reports actually attach.
                valid.append((ds, mode == "training"))

            _scope_note = (
                "outside the user's selected agents — a manual selection is a hard "
                "scope; work with the selected agents, or tell the user to add the "
                "agent from the agent selector"
            )
            if not valid:
                if out_of_scope:
                    reason = _scope_note
                elif rejected:
                    reason = "not found / not permitted"
                else:
                    reason = "no ids given"
                msg = f"None of the requested agents could be focused ({reason})."
                out = SetReportAgentsOutput(success=False, rejected_ids=rejected, message=msg)
                yield ToolEndEvent(type="tool.end", payload={"output": out.model_dump(),
                                    "observation": {"summary": msg, "success": False, "artifacts": []}})
                return

            # Connectors (each person's own accounts/tools) are never focused or
            # attached as agents — they are already available whenever the user
            # is connected. Drop them so the focus stays an agent choice.
            from app.services.data_source_kind import is_connector
            _conn = [ds for ds, _ in valid if is_connector(ds)]
            if _conn:
                valid = [(ds, na) for ds, na in valid if not is_connector(ds)]
                rejected.extend([str(ds.id) for ds in _conn])
                if not valid:
                    msg = (
                        f"{', '.join(getattr(ds, 'name', str(ds.id)) for ds in _conn)} "
                        "is a connector, not an agent: its tools are already available "
                        "whenever the user is connected — call them directly."
                    )
                    out = SetReportAgentsOutput(success=False, rejected_ids=rejected, message=msg)
                    yield ToolEndEvent(type="tool.end", payload={"output": out.model_dump(),
                                        "observation": {"summary": msg, "success": False, "artifacts": []}})
                    return

            # Sign-in gate: an agent the user hasn't connected yet (user_required
            # auth, e.g. PowerBI OBO) would fail every query — don't focus it;
            # point the model at the user's Connect flow instead.
            _need = await signin_required_ids(db, [ds for ds, _ in valid], user)
            if _need:
                blocked = [getattr(ds, "name", str(ds.id)) for ds, _ in valid if str(ds.id) in _need]
                valid = [(ds, na) for ds, na in valid if str(ds.id) not in _need]
                rejected.extend([str(i) for i in _need])
                if not valid:
                    msg = (
                        f"Agent(s) {', '.join(blocked)} require the user to sign in first "
                        "(Connect from the agent selector). Tell the user to connect, then retry."
                    )
                    out = SetReportAgentsOutput(success=False, rejected_ids=rejected, message=msg)
                    yield ToolEndEvent(type="tool.end", payload={"output": out.model_dump(),
                                        "observation": {"summary": msg, "success": False, "artifacts": []}})
                    return

            # Apply: attach what needs attaching (training only), then set the focus.
            valid_ids: List[str] = []
            valid_names: List[str] = []
            added_names: List[str] = []
            for ds, needs_attach in valid:
                if needs_attach:
                    try:
                        report.data_sources.append(ds)
                        added_names.append(getattr(ds, "name", "") or str(ds.id))
                    except Exception:
                        logger.exception("set_report_agents: attach failed for %s", ds.id)
                        rejected.append(str(ds.id))
                        continue
                valid_ids.append(str(ds.id))
                valid_names.append(getattr(ds, "name", "") or str(ds.id))

            previous = [str(x) for x in (getattr(report, "focused_data_source_ids", None) or [])]
            if data.mode == "add":
                final_ids = list(dict.fromkeys(previous + valid_ids))
            else:
                final_ids = list(valid_ids)
            report.focused_data_source_ids = final_ids
            db.add(report)
            await db.commit()
            from app.ai.tools.implementations.agent_focus_common import note_agents_chosen
            note_agents_chosen(runtime_ctx, valid_ids)
            # The run's working set follows a replace: agents dropped here stop
            # counting as loaded (instruction scope, focus key, next turn).
            loaded = runtime_ctx.get("loaded_agent_ids")
            if data.mode == "replace" and isinstance(loaded, set):
                loaded.intersection_update(final_ids)

            sizes = await _table_counts(db, valid_ids)
            names = ", ".join(
                f"{n} ({sizes[i]} tables)" if sizes.get(i) else n for i, n in zip(valid_ids, valid_names)
            )
            new_ids = [i for i in valid_ids if i not in previous]
            dropped = [i for i in previous if i not in final_ids] if data.mode == "replace" else []
            dropped_note = ""
            if dropped:
                # By name, for the reader of the run's steps. Names come from
                # the run's own agents; one that left its scope is only counted.
                own = {str(ds.id): getattr(ds, "name", "") or ""
                       for ds in [*(runtime_ctx.get("run_agents") or []), *(report.data_sources or [])]}
                named = [own[i] for i in dropped if own.get(i)]
                unnamed = len(dropped) - len(named)
                dropped_note = "Dropped " + ", ".join(
                    named + ([f"{unnamed} more agent(s)" if named else f"{unnamed} agent(s)"] if unnamed else [])
                ) + " from the focus. "
            msg = (
                f"Loaded {len(valid_ids)} agent(s): {names}. "
                + ("Their schema is added to your context at the next step. " if new_ids else
                   "Already loaded — their schema is in your context. ")
                + dropped_note
            ).strip()
            if out_of_scope:
                msg += f" Rejected {len(out_of_scope)} id(s) {_scope_note}."
            elif rejected:
                msg += f" Skipped {len(rejected)} id(s) that weren't found or permitted."
            out = SetReportAgentsOutput(
                success=True, focused_agent_ids=valid_ids, focused_agent_names=valid_names,
                added_agent_names=added_names, rejected_ids=rejected, message=msg,
            )
            summary = msg
            yield ToolEndEvent(type="tool.end", payload={"output": out.model_dump(),
                                "observation": {"summary": summary, "artifacts": [
                                    {"type": "agent_focus_set", "focused": valid_ids, "names": valid_names}]}})
        except Exception as e:
            logger.exception(f"set_report_agents failed: {e}")
            try:
                await db.rollback()
            except Exception:
                pass
            yield ToolErrorEvent(type="tool.error", payload={"error": f"Failed to set focus: {e}", "code": "SET_FOCUS_FAILED"})
