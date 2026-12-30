"""request_secret — ask the user for a password or API key the task needs.

ACTION tool. The planner sees the names of the secrets this person may use in
``<secrets>`` (app/ai/secrets.py). When a task needs one that is not there (a
site login, an API key), this tool shows the user a card with a masked input
and ends the turn with the planner's message. The value goes from the card
straight to the user's own secrets (POST /api/secrets): it never passes
through the chat, the model or this tool. The user then asks again and the
next run finds the secret under the name chosen here.
"""
import logging
from typing import Any, AsyncIterator, Dict, Type

from pydantic import BaseModel

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.events import ToolEndEvent, ToolErrorEvent, ToolEvent, ToolStartEvent
from app.ai.tools.schemas.request_secret import RequestSecretInput, RequestSecretOutput

logger = logging.getLogger(__name__)


class RequestSecretTool(Tool):
    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="request_secret",
            description=(
                "Ask the user for a secret (a password, token or API key) the task needs and that "
                "is not listed in <secrets>. Shows them a masked input; the value is saved to "
                "their own secrets and you never see it. Ends the turn with your `message`; the "
                "user saves the secret and asks again, and it is then available as "
                "{{secrets.NAME}} (or secrets: [\"NAME\"] for code). Use this instead of asking "
                "for a password or key in a message, and never when the secret is already listed."
            ),
            category="action",
            version="1.0.0",
            input_schema=RequestSecretInput.model_json_schema(),
            output_schema=RequestSecretOutput.model_json_schema(),
            max_retries=0,
            timeout_seconds=20,
            idempotent=True,
            required_permissions=[],
            tags=["secret", "credential", "password", "api key", "user-interaction"],
            allowed_modes=["chat", "training"],
            examples=[
                {
                    "input": {
                        "name": "ACME_PORTAL_PASSWORD",
                        "description": "Password for portal.acme.com",
                        "message": "I need your Acme portal password to sign in. Enter it below and ask again; I won't see it.",
                    },
                    "description": "The user asked for data behind a site login and no secret for it is listed.",
                }
            ],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return RequestSecretInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return RequestSecretOutput

    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        try:
            data = RequestSecretInput(**(tool_input or {}))
        except Exception as e:
            yield ToolErrorEvent(type="tool.error", payload={"error": f"Invalid input: {e}", "code": "INVALID_INPUT"})
            return

        yield ToolStartEvent(type="tool.start", payload={"title": data.title})

        if runtime_ctx.get("user") is None:
            msg = "There is no signed-in person in this run to ask for a secret."
            yield ToolEndEvent(type="tool.end", payload={
                "output": RequestSecretOutput(success=False, message=msg).model_dump(),
                "observation": {"summary": msg, "success": False, "artifacts": []},
            })
            return

        try:
            from app.services.secret_service import normalize_name
            name = normalize_name(data.name)
        except Exception:
            msg = ("That is not a valid secret name. Use capital letters, digits and underscores, "
                   "starting with a letter, e.g. ACME_PORTAL_PASSWORD.")
            yield ToolEndEvent(type="tool.end", payload={
                "output": RequestSecretOutput(success=False, message=msg).model_dump(),
                "observation": {"summary": msg, "success": False, "artifacts": []},
            })
            return

        secrets = runtime_ctx.get("secrets")
        if secrets is not None and secrets.has(name):
            msg = (f"A secret named {name} is available now (it may have been saved after an earlier "
                   f"attempt in this conversation was refused). Nothing was asked of the user. Retry the "
                   f"step that needed it: write {{{{secrets.{name}}}}} where the value belongs, or pass "
                   f"secrets: [\"{name}\"] for code.")
            yield ToolEndEvent(type="tool.end", payload={
                "output": RequestSecretOutput(success=False, name=name, already_available=True, message=msg).model_dump(),
                "observation": {"summary": msg, "success": False, "artifacts": []},
            })
            return

        description = " ".join(data.description.split())
        out = RequestSecretOutput(success=True, name=name, description=description, message=data.message)
        yield ToolEndEvent(type="tool.end", payload={
            "output": out.model_dump(),
            "observation": {
                "summary": f"Asked the user for the secret {name}. Waiting for them to save it and ask again.",
                "artifacts": [],
                # Nothing more can be done until the user saves it: end the
                # turn with the planner's own words (in the user's language).
                "analysis_complete": True,
                "final_answer": data.message,
            },
        })
