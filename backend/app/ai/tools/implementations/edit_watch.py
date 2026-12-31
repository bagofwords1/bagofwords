"""Edit Watch tool: change, pause, resume or delete one of the user's own watches."""
import logging
from typing import Any, AsyncIterator, Dict, Type

from fastapi import HTTPException
from pydantic import BaseModel

from app.ai.tools.base import Tool
from app.ai.tools.implementations.create_watch import finished
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.edit_watch import EditWatchInput, EditWatchOutput
from app.ai.tools.schemas.events import ToolErrorEvent, ToolEvent, ToolStartEvent
from app.errors import AppError

logger = logging.getLogger(__name__)


class EditWatchTool(Tool):
    """Change, pause, resume or delete a watch."""

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="edit_watch",
            description=(
                "ACTION: Change, pause, resume or delete one of the user's watches (see create_watch): its rule, "
                "schedule, name, or what it does on a trip. 'Make it 900 instead', 'check every hour', 'pause the "
                "orders watch', 'stop watching this'. Take watch_id from <watches> or an earlier create_watch result. "
                "Give only what changes; a new rule is given whole. Changing the rule starts the watch over. A shared "
                "watch can be changed only by its owner."
            ),
            category="action", version="1.0.0",
            input_schema=EditWatchInput.model_json_schema(), output_schema=EditWatchOutput.model_json_schema(),
            max_retries=1, timeout_seconds=60, idempotent=False, required_permissions=["create_reports"],
            tags=["watch", "alert", "monitor", "automation", "action"],
            examples=[{"input": {"watch_id": "a1b2c3d4-0000-0000-0000-000000000000", "action": "pause"},
                       "description": "Pause a watch."}],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return EditWatchInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return EditWatchOutput

    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        from app.schemas.watch_schema import WatchUpdate
        from app.services.watch_service import watch_service
        from app.services.watch_text import rule as rule_text

        try:
            data = EditWatchInput(**tool_input)
        except Exception as e:
            yield ToolErrorEvent(type="tool.error", payload={"error": f"Invalid input: {e}", "code": "INVALID_INPUT"})
            return
        yield ToolStartEvent(type="tool.start", payload={"watch_id": data.watch_id, "action": data.action})

        db, user, report, organization = (runtime_ctx.get(k) for k in ("db", "user", "report", "organization"))

        def refused(msg: str):
            return finished(EditWatchOutput(success=False, watch_id=data.watch_id, action=data.action, error=msg), msg)

        if not db or not user or not organization:
            yield refused("Watches need an active conversation.")
            return
        try:
            if data.action == "delete":
                w = await watch_service.delete(db, data.watch_id, user, organization)
                yield finished(EditWatchOutput(success=True, watch_id=data.watch_id, title=w.title, action="delete"),
                               f"Watch '{w.title}' deleted.")
                return
            if data.action in ("pause", "resume"):
                current = await watch_service.get(db, data.watch_id, user, organization)
                if current.is_draft:
                    yield refused("It has not been started. The user starts it with 'Start watching' on its card.")
                    return
                patch: Dict[str, Any] = {"is_active": data.action == "resume"}
            else:
                patch = data.model_dump(exclude_none=True, exclude_unset=True, exclude={"watch_id", "action", "prompt", "new_session"})
                if data.prompt is not None:
                    patch.update({"action": "prompt", "prompt": {"content": data.prompt}} if data.prompt.strip()
                                 else {"action": "notify", "prompt": None})
                if data.new_session is not None:
                    patch["run_report_id"] = None if data.new_session else str(report.id) if report else None
                if patch.get("remind_every_hours") == 0:
                    patch["remind_every_hours"] = None
                if not patch:
                    yield refused("Nothing to change: give at least one field.")
                    return
            w = await watch_service.update(db, data.watch_id, WatchUpdate(**patch), user, organization)
            state = "paused" if not w.is_active and not w.is_draft else ("not started" if w.is_draft else "running")
            yield finished(
                EditWatchOutput(success=True, watch_id=str(w.id), title=w.title, action=data.action, status=state,
                                rule=w.rule, cron_schedule=w.cron_schedule, interval_minutes=w.interval_minutes),
                f"Watch '{w.title}' updated ({', '.join(patch)}). It trips on: {rule_text('en', w.rule)}. It is {state}.")
        except (AppError, HTTPException) as e:
            yield refused(f"Not changed: {getattr(e, 'message', None) or getattr(e, 'detail', None) or e}")
        except Exception as e:
            logger.exception("edit_watch failed")
            yield ToolErrorEvent(type="tool.error", payload={"error": f"Failed to change the watch: {e}", "code": "EDIT_FAILED"})
