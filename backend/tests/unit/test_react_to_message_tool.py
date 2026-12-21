"""The agent's own WhatsApp reaction (react_to_message).

Offered on WhatsApp only; lands on the message that started the run; ends the
turn only when the reaction really arrived and is the whole reply.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.ai.agent_v2 import hold_batched_reaction
from app.ai.registry import ToolRegistry
from app.ai.tools.implementations.react_to_message import ReactToMessageTool
from app.ai.tools.schemas.react_to_message import REACTION_EMOJI


class _Session:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _ctx(**completion):
    fields = {"external_platform": "whatsapp", "external_channel_id": "15550001111",
              "external_message_ts": "wamid.Q1", **completion}
    return {
        "system_completion": SimpleNamespace(**fields),
        "report": SimpleNamespace(external_platform_id="plat-1"),
        "organization": SimpleNamespace(id="org-1"),
        "session_maker": _Session,
    }


async def _react(tool_input, ctx=None, accepted=True):
    adapter = SimpleNamespace(add_reaction=AsyncMock(return_value=accepted))
    with patch("app.services.outbound_platform.resolve_outbound_platform", new=AsyncMock(return_value=object())), \
         patch("app.services.platform_adapters.adapter_factory.PlatformAdapterFactory.create_adapter",
               return_value=adapter):
        events = [e async for e in ReactToMessageTool().run_stream(tool_input, ctx or _ctx())]
    return events[-1], adapter


@pytest.mark.parametrize("platform,offered", [
    ("whatsapp", True), ("slack", False), ("teams", False), ("google_chat", False), ("excel", False), (None, False),
])
def test_offered_on_whatsapp_only(platform, offered):
    catalog = ToolRegistry().get_catalog_for_plan_type("action", mode="chat", platform=platform)
    assert ("react_to_message" in {t["name"] for t in catalog}) is offered


@pytest.mark.asyncio
@pytest.mark.parametrize("reaction", sorted(REACTION_EMOJI))
@pytest.mark.parametrize("is_full_reply", [True, False])
async def test_reacts_to_the_users_message_and_ends_only_a_full_reply(reaction, is_full_reply):
    end, adapter = await _react({"reaction": reaction, "is_full_reply": is_full_reply})

    chat, message, emoji = adapter.add_reaction.await_args.args
    assert (chat, message, emoji) == ("15550001111", "wamid.Q1", REACTION_EMOJI[reaction])
    assert end.payload["output"]["success"] is True
    assert end.payload["output"]["emoji"] == emoji
    assert bool(end.payload["observation"].get("analysis_complete")) is is_full_reply


@pytest.mark.asyncio
@pytest.mark.parametrize("ctx,accepted", [
    (_ctx(), False),                              # WhatsApp said no
    (_ctx(external_message_ts=None), True),       # a turn nobody's message started
    (_ctx(external_platform="slack"), True),
])
async def test_a_reaction_that_did_not_arrive_never_ends_the_turn(ctx, accepted):
    """The user would be left with nothing."""
    end, _ = await _react({"reaction": "check", "is_full_reply": True}, ctx, accepted)

    assert end.payload["output"]["success"] is False
    assert end.payload["output"]["error"]
    assert not end.payload["observation"].get("analysis_complete")


def test_a_reaction_batched_with_other_calls_does_not_end_the_turn():
    """Their results haven't been read: ending would drop the answer."""
    def reaction():
        return {"tool_name": "react_to_message", "observation": {"success": True, "analysis_complete": True}}

    alone = [reaction()]
    hold_batched_reaction(alone)
    assert alone[0]["observation"]["analysis_complete"] is True

    other = {"tool_name": "clarify", "observation": {"analysis_complete": True}}
    batch = [reaction(), other]
    hold_batched_reaction(batch)
    assert not batch[0]["observation"].get("analysis_complete")
    assert other["observation"]["analysis_complete"] is True
