"""Broadcast tools are offered in training conversations too.

Customer case: an admin working in a training conversation asked for a
WhatsApp broadcast; create_broadcast was filtered out by allowed_modes, so the
agent built scheduled tasks pretending to send instead.
"""
import pytest

from app.ai.tools.implementations.create_broadcast import CreateBroadcastTool
from app.ai.tools.implementations.run_broadcast import RunBroadcastTool


@pytest.mark.parametrize("tool_cls", [CreateBroadcastTool, RunBroadcastTool])
@pytest.mark.parametrize("mode", ["chat", "training"])
def test_broadcast_tools_allowed_in_mode(tool_cls, mode):
    assert mode in tool_cls().metadata.allowed_modes
