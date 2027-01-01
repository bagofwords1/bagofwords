"""Create Watch tool: proposes a watch on a result; the user starts it.

The tool makes a draft (nothing runs) and shows it as a card with the rule and
the value right now. "Start watching" on the card turns it on, so a schedule
never starts because a model decided to.
"""
import logging
from typing import Any, AsyncIterator, Dict, Optional, Type

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.create_watch import CreateWatchInput, CreateWatchOutput
from app.ai.tools.schemas.events import ToolEndEvent, ToolErrorEvent, ToolEvent, ToolStartEvent
from app.errors import AppError

logger = logging.getLogger(__name__)


def finished(output: BaseModel, summary: str) -> ToolEndEvent:
    out = output.model_dump(mode="json")
    return ToolEndEvent(type="tool.end", payload={
        "output": out, "observation": {"summary": summary, "success": bool(out["success"]), "artifacts": []}})


async def step_of(db, result_id: Optional[str], organization) -> Optional[str]:
    """The result behind a query, visualization or step id. Read access is
    checked where the query is copied (watch_query.load_source)."""
    from app.models.query import Query
    from app.models.step import Step
    from app.models.visualization import Visualization

    if not result_id:
        return None
    rid = str(result_id)
    query_id = (await db.execute(select(Visualization.query_id).join(Query, Query.id == Visualization.query_id).where(
        Visualization.id == rid, Query.organization_id == str(organization.id)))).scalar_one_or_none() or rid
    query = (await db.execute(select(Query).where(
        Query.id == str(query_id), Query.organization_id == str(organization.id)))).scalar_one_or_none()
    if query is None:
        return rid if (await db.execute(select(Step.id).join(Query, Query.id == Step.query_id).where(
            Step.id == rid, Query.organization_id == str(organization.id)))).scalar_one_or_none() else None
    if query.default_step_id:
        return str(query.default_step_id)
    step = (await db.execute(select(Step.id).where(Step.query_id == str(query.id), Step.status == "success")
                             .order_by(Step.created_at.desc()).limit(1))).scalar_one_or_none()
    return str(step) if step else None


class CreateWatchTool(Tool):
    """Propose a watch on a result of this conversation."""

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="create_watch",
            description=(
                "ACTION: Set up a WATCH: a query checked on a schedule that tells the user (or runs a prompt) only WHEN "
                "its result matches a simple rule. Use this when the user wants to hear about a condition: 'tell me "
                "when orders drop below 1,000', 'alert me if the import is late', 'watch this number', 'investigate "
                "if refunds spike', 'watch the match rate every 2 minutes and check why if it goes below 0.6' (give "
                "`prompt` when they want work done on a trip).\n\n"
                "Not for work that repeats whatever the data says ('every Monday email me the numbers'): that is "
                "create_scheduled_task. A watch costs no model run per check, so prefer it for conditions.\n\n"
                "It watches an existing result: pass the query_id or viz_id of a create_data result as result_id. If no "
                "result has the number yet, call create_data first. The query must stay current by itself: use "
                "relative dates (today, last 7 days), not fixed ones, unless the user asked for a fixed date (then set "
                "keep_fixed_dates).\n\n"
                "The rule is column + condition + value, on exact column names. The tool only proposes: the user sees "
                "a card and presses Start watching. Never say that the watch is running."
            ),
            category="action", version="1.0.0",
            input_schema=CreateWatchInput.model_json_schema(), output_schema=CreateWatchOutput.model_json_schema(),
            max_retries=1, timeout_seconds=300, idempotent=False, required_permissions=["create_reports"],
            tags=["watch", "alert", "monitor", "automation", "action"],
            examples=[{
                "input": {"title": "Daily orders", "result_id": "a1b2c3d4-0000-0000-0000-000000000000",
                          "rule": {"rows": "latest", "conditions": [
                              {"column": "orders", "type": "number", "op": "lt", "value": 1000}]},
                          "cron_schedule": "0 8 * * *"},
                "description": "Tell me when the latest day has fewer than 1,000 orders.",
            }],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return CreateWatchInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return CreateWatchOutput

    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        from app.schemas.watch_schema import WatchCreate, WatchPreviewRequest
        from app.services.watch_service import conversation_of, watch_service

        try:
            data = CreateWatchInput(**tool_input)
        except Exception as e:
            yield ToolErrorEvent(type="tool.error", payload={"error": f"Invalid input: {e}", "code": "INVALID_INPUT"})
            return
        yield ToolStartEvent(type="tool.start", payload={"title": data.title})

        db, user, report, organization = (runtime_ctx.get(k) for k in ("db", "user", "report", "organization"))

        def refused(msg: str, **extra) -> ToolEndEvent:
            return finished(CreateWatchOutput(success=False, title=data.title, error=msg, **extra), msg)

        if not db or not user or not report or not organization:
            yield refused("Watches need an active conversation.")
            return
        try:
            if data.entity_id:
                source = {"entity_id": data.entity_id}
            else:
                step_id = await step_of(db, data.result_id, organization)
                if step_id is None:
                    yield refused("No result with that id. Pass the query_id or viz_id of a create_data result.")
                    return
                source = {"step_id": step_id}
            seen = await watch_service.preview(db, WatchPreviewRequest(**source, rule=data.rule), user, organization)
            columns = ", ".join(f"{c['name']} ({c['type']})" for c in seen["columns"])
            if seen["error"]:
                yield refused(f"Not created: {seen['error']['message'] or seen['error']['code']}"
                              + (f" The result's columns: {columns}." if columns else ""))
                return
            types = {c["name"]: c["type"] for c in seen["columns"]}
            # A column without values yet has no type to disagree with.
            untyped = {c["name"] for c in seen["columns"] if c["empty"]}
            wrong = [c for c in data.rule.conditions if c.column not in untyped and types.get(c.column) != c.type]
            if wrong:
                yield refused(f"Not created: '{wrong[0].column}' is a {types.get(wrong[0].column)} column. "
                              f"The result's columns: {columns}.")
                return
            if seen["fixed_dates"] and not data.keep_fixed_dates:
                yield refused("Not created: the query uses fixed dates (" + ", ".join(seen["fixed_dates"]) + "), so its "
                              "result may stop following today. If the user asked for exactly these dates, call "
                              "create_watch again with keep_fixed_dates=true. Otherwise re-create the data with dates "
                              "relative to today and call create_watch with the new result.", fixed_dates=seen["fixed_dates"])
                return
            agents = [str(d.id) for d in (getattr(report, "data_sources", None) or [])]
            here = None if data.new_session or not data.prompt else await conversation_of(
                db, str(report.id), user.id, organization.id)
            w = await watch_service.create(db, WatchCreate(
                **source, title=data.title, rule=data.rule, trip_after=data.trip_after,
                cron_schedule=data.cron_schedule, interval_minutes=data.interval_minutes,
                action="prompt" if data.prompt else "notify", prompt={"content": data.prompt} if data.prompt else None,
                agent_ids=agents if data.prompt else [], notify_on_normal=data.notify_on_normal,
                remind_every_hours=data.remind_every_hours, run_report_id=str(here.id) if here is not None else None,
            ), user, organization, draft=True)
            from app.services.watch_text import rule as rule_text
            from app.services.watch_text import value as value_text
            result = seen["result"] or {}
            settings = runtime_ctx.get("settings")
            cfg = settings.get_config("allow_llm_see_data") if settings is not None else None
            now = "" if getattr(cfg, "value", cfg) is False else (
                f" Now: {value_text('en', result.get('value'))}"
                + (", which already matches the rule." if result.get("matched") else "."))
            # The card shows the figure; the rows behind it have no reader here.
            value = {k: v for k, v in (result.get("value") or {}).items() if k != "rows"} or None
            yield finished(
                CreateWatchOutput(
                    success=True, watch_id=str(w.id), title=w.title, rule=w.rule, value=value,
                    matched=result.get("matched"), cron_schedule=w.cron_schedule, interval_minutes=w.interval_minutes,
                    action=w.action, prompt=data.prompt, trip_after=w.trip_after, notify_on_normal=w.notify_on_normal,
                    remind_every_hours=w.remind_every_hours, fixed_dates=seen["fixed_dates"]),
                f"Watch '{w.title}' proposed (watch_id: {w.id}), trips on: {rule_text('en', w.rule)}.{now} It is NOT "
                "running: the user starts it with 'Start watching' on the card.")
        except (AppError, HTTPException) as e:
            yield refused(f"Not created: {getattr(e, 'message', None) or getattr(e, 'detail', None) or e}")
        except Exception as e:
            logger.exception("create_watch failed")
            yield ToolErrorEvent(type="tool.error", payload={"error": f"Failed to create the watch: {e}", "code": "CREATE_FAILED"})
