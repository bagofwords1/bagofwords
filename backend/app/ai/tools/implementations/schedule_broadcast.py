"""schedule_broadcast — set, change or remove the schedule of a broadcast.

The schedule lives on the broadcast (what the Broadcast panel's Schedule
control saves): each fire writes the messages and waits for someone to
approve them, unless the broadcast may send its scheduled runs without
approval (a checkbox in the panel, where the org allows it). Before this tool the agent had no way to do that, and asked to
"schedule it every Thursday" it made a create_scheduled_task — a separate
task the broadcast panel does not know about.

Nothing is sent and no samples are written here.
"""
from __future__ import annotations

import logging
from typing import Any, AsyncIterator, Dict, Optional, Type

from pydantic import BaseModel

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.broadcast import ScheduleBroadcastInput, ScheduleBroadcastOutput
from app.ai.tools.schemas.events import ToolEndEvent, ToolErrorEvent, ToolEvent, ToolStartEvent

logger = logging.getLogger(__name__)

TOOL_NAME = "schedule_broadcast"


def cron_problem(cron: str) -> Optional[str]:
    """Why a broadcast cron is refused, or None. Same floor as scheduled tasks:
    five fields and a single-number minute (at most hourly)."""
    from app.ai.tools.implementations.create_scheduled_task import _minute_field_is_single_value
    if not _minute_field_is_single_value(cron):
        return ("Invalid schedule: use a 5-field cron with a single-number minute (e.g. '0 18 * * 4' for "
                "Thursdays at 18:00). Schedules more frequent than hourly are not allowed.")
    return None


async def apply_schedule(db, b, user, cron: Optional[str], mode: str) -> Dict[str, Any]:
    """Save the schedule on the broadcast; return what the agent should know."""
    from app.services.broadcast_service import broadcast_service as svc
    b = await svc.set_schedule(db, b, user, cron=cron, mode=mode)
    sc = await svc.schedule_of(db, b)
    return {"broadcast": b, "schedule": sc, "auto_send": await svc.auto_send_on(db, b)}


def describe(title: str, sc: Optional[Dict[str, Any]], auto_send: bool = False) -> str:
    if not sc:
        return f"The schedule of “{title}” was removed. Nothing will be sent automatically."
    how = ("reruns its saved queries on fresh data" if sc.get("mode") != "agent"
           else "has the agent redo the analysis")
    # Runs the agent redoes go through run_broadcast, which always waits.
    if auto_send and sc.get("mode") != "agent":
        then = ("writes the messages and sends them without approval, once the current version of the broadcast "
                "has been approved. A run still waits for approval if it looks different from the last send, falls "
                "outside the send window, or needs a second approver.")
    else:
        then = "writes the messages and waits for someone to approve them; nothing is sent without approval."
    return (f"“{title}” is scheduled ({sc['cron']}, in the organization's timezone). Each run {how}, {then} "
            f"The schedule shows in the Broadcast panel. Do not also create a scheduled task for it.")


class ScheduleBroadcastTool(Tool):

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name=TOOL_NAME,
            description=(
                "ACTION: schedule an existing broadcast to run again on a calendar ('every Thursday at 18:00', "
                "'monthly on the 10th'), change its schedule, or remove it (cron null). The schedule is saved on "
                "the broadcast itself and shows in its panel; each scheduled run writes the messages and waits "
                "for approval, unless the Broadcast panel is set to send scheduled runs without it (you can't "
                "change that setting). Use this — not create_scheduled_task — whenever the user wants a broadcast (one "
                "listed in <broadcasts>) sent on a schedule. Nothing is sent now and no samples are written."
            ),
            category="action",
            version="1.0.0",
            input_schema=ScheduleBroadcastInput.model_json_schema(),
            output_schema=ScheduleBroadcastOutput.model_json_schema(),
            max_retries=0,
            timeout_seconds=30,
            idempotent=True,
            required_permissions=["create_broadcasts"],
            allowed_modes=["chat"],
            tags=["broadcast", "scheduling"],
            examples=[
                {"input": {"broadcast_id": "<id from <broadcasts>>", "cron": "0 18 * * 4", "mode": "saved"},
                 "description": "Every Thursday at 18:00, rerunning the saved queries."},
                {"input": {"broadcast_id": "<id>", "cron": None},
                 "description": "Stop sending it on a schedule."},
            ],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return ScheduleBroadcastInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return ScheduleBroadcastOutput

    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        try:
            spec = ScheduleBroadcastInput(**(tool_input or {}))
        except Exception as e:
            yield ToolErrorEvent(type="tool.error", payload={"error": f"Invalid input: {e}", "code": "INVALID_INPUT"})
            return
        yield ToolStartEvent(type="tool.start", payload={"broadcast_id": spec.broadcast_id, "cron": spec.cron})
        db, organization, user = runtime_ctx.get("db"), runtime_ctx.get("organization"), runtime_ctx.get("user")
        out = ScheduleBroadcastOutput(success=False, broadcast_id=spec.broadcast_id, cron=spec.cron, mode=spec.mode)

        def end(summary: str):
            out.message = summary
            return ToolEndEvent(type="tool.end", payload={"output": out.model_dump(), "observation": {
                "summary": summary, "success": out.success, "artifacts": []}})

        cron = (spec.cron or "").strip() or None
        if cron and (problem := cron_problem(cron)):
            yield end(problem)
            return
        from app.errors import AppError
        from app.services.broadcast_service import broadcast_service as svc
        try:
            b = await svc.get(db, spec.broadcast_id, organization.id)
            res = await apply_schedule(db, b, user, cron, spec.mode)
        except AppError as e:
            yield end(f"Could not schedule the broadcast: {getattr(e, 'message', e)}")
            return
        except Exception as e:  # noqa: BLE001
            logger.exception("schedule_broadcast failed")
            yield end(f"Could not schedule the broadcast: {e}")
            return
        sc = res["schedule"]
        out.success = True
        out.cron, out.mode = (sc or {}).get("cron"), (sc or {}).get("mode")
        yield end(describe(res["broadcast"].title, sc, res["auto_send"]))
