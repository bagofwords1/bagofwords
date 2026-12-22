"""react_to_message — an emoji reaction on the user's WhatsApp message.

The agent decides when a reaction says it better than a text ("thanks!" → 👍).
It always lands on the message that started the run, so the model never handles
message ids. ``is_full_reply`` ends the run without another model call.

Status signals (still working, failed) are not the agent's job: those stay in
code — see app/services/platform_adapters/whatsapp_typing.py and
app/models/completion_block.py.
"""
import logging
from collections.abc import AsyncIterator
from typing import Any

from pydantic import BaseModel, ValidationError

from app.ai.tools.base import Tool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.events import ToolEndEvent, ToolErrorEvent, ToolEvent, ToolStartEvent
from app.ai.tools.schemas.react_to_message import (
    REACTION_EMOJI,
    ReactToMessageInput,
    ReactToMessageOutput,
)

logger = logging.getLogger(__name__)


class ReactToMessageTool(Tool):

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="react_to_message",
            description=(
                "ACTION: React to the user's latest message with one emoji, the way people do in chat. "
                "Use it to show you are on a request that takes real work (eyes, together with your first "
                "tool call), or in place of a filler message: a thank-you, a compliment, or an instruction "
                "you have just carried out and have nothing to add to. Not on every message: skip quick "
                "questions, and never react AND say the same thing in words."
            ),
            category="action",
            version="1.0.0",
            input_schema=ReactToMessageInput.model_json_schema(),
            output_schema=ReactToMessageOutput.model_json_schema(),
            max_retries=0,
            timeout_seconds=40,
            idempotent=True,
            allowed_modes=["chat", "training"],
            allowed_platforms=["whatsapp"],
            tags=["whatsapp", "reaction", "emoji"],
        )

    @property
    def input_model(self) -> type[BaseModel]:
        return ReactToMessageInput

    @property
    def output_model(self) -> type[BaseModel]:
        return ReactToMessageOutput

    async def run_stream(self, tool_input: dict[str, Any], runtime_ctx: dict[str, Any]) -> AsyncIterator[ToolEvent]:
        try:
            data = ReactToMessageInput(**(tool_input or {}))
        except ValidationError as e:
            yield ToolErrorEvent(type="tool.error", payload={"message": f"Invalid input: {e}", "code": "INVALID_INPUT"})
            return
        emoji = REACTION_EMOJI[data.reaction]
        yield ToolStartEvent(type="tool.start", payload={"reaction": data.reaction, "emoji": emoji})

        error = await self._react(runtime_ctx, emoji)
        output = ReactToMessageOutput(
            success=error is None, reaction=data.reaction, emoji=emoji,
            is_full_reply=data.is_full_reply, error=error,
        )
        if error:
            # Never ends the run: the user has seen nothing yet.
            observation = {"summary": f"{error} Reply in text instead.", "success": False}
        else:
            observation = {"summary": f"Reacted {emoji} to the user's message.", "success": True}
            if data.is_full_reply:
                observation["analysis_complete"] = True
        yield ToolEndEvent(type="tool.end", payload={
            "output": output.model_dump(exclude_none=True),
            "observation": observation,
        })

    @staticmethod
    async def _react(runtime_ctx: dict[str, Any], emoji: str) -> str | None:
        """Send the reaction; returns what went wrong, or None."""
        completion = runtime_ctx.get("system_completion")
        chat_id = getattr(completion, "external_channel_id", None)
        message_id = getattr(completion, "external_message_ts", None)
        report = runtime_ctx.get("report")
        organization = runtime_ctx.get("organization")
        if getattr(completion, "external_platform", None) != "whatsapp" or not (chat_id and message_id):
            return "There is no WhatsApp message to react to in this turn."
        if report is None or organization is None:
            return "The WhatsApp conversation could not be resolved."

        from app.dependencies import async_session_maker
        from app.services.outbound_platform import resolve_outbound_platform
        from app.services.platform_adapters import whatsapp_typing
        from app.services.platform_adapters.adapter_factory import PlatformAdapterFactory
        try:
            # Own session: the run's is shared with other tools of the batch.
            async with (runtime_ctx.get("session_maker") or async_session_maker)() as db:
                platform = await resolve_outbound_platform(
                    db, str(organization.id), "whatsapp", getattr(report, "external_platform_id", None),
                )
                if platform is None:
                    return "WhatsApp is not connected."
                adapter = PlatformAdapterFactory.create_adapter(platform)
            await whatsapp_typing.claim_reaction(message_id)
            if await adapter.add_reaction(chat_id, message_id, emoji):
                return None
        except Exception:
            logger.exception("react_to_message failed")
        return "WhatsApp did not accept the reaction."
