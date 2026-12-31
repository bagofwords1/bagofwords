"""A SageMaker reply that was cut off must not look like a finished one."""
import asyncio
import io
import json

import pytest

from app.ai.llm.clients.sagemaker_client import SageMakerClient
from app.ai.llm.types import Message, MessageStopEvent, ToolUseCompleteEvent, ToolUseStartEvent


def _client(finish_reason, content=None, arguments=()):
    message = {"content": content, "tool_calls": [
        {"id": f"c{i}", "function": {"name": "lookup", "arguments": a}} for i, a in enumerate(arguments)
    ]}

    class Runtime:
        def invoke_endpoint(self, **_):
            return {"Body": io.BytesIO(json.dumps(
                {"choices": [{"message": message, "finish_reason": finish_reason}]}
            ).encode())}

    client = object.__new__(SageMakerClient)
    client.endpoint, client.runtime = "endpoint", Runtime()
    return client


def _events(client):
    async def run():
        return [e async for e in client.inference_stream_v2("m", [Message(role="user", content="hi")])]
    return asyncio.run(run())


def _of(events, kind):
    return [e for e in events if isinstance(e, kind)]


@pytest.mark.parametrize("finish_reason,arguments,expected", [
    ("stop", (), "end_turn"),
    (None, (), "end_turn"),
    ("tool_calls", ('{"q": "a"}',), "tool_use"),
    ("stop", ('{"q": "a"}',), "tool_use"),
    (None, ('{"q": "a"}',), "tool_use"),
    ("length", (), "max_tokens"),
    ("length", ('{"q": "a"}',), "max_tokens"),
    ("content_filter", (), "other"),
])
def test_stop_reason_follows_the_endpoint(finish_reason, arguments, expected):
    stop = _of(_events(_client(finish_reason, "text", arguments)), MessageStopEvent)[0]
    assert (stop.stop_reason, stop.raw_stop_reason) == (expected, finish_reason)


def test_a_call_cut_mid_arguments_is_left_unfinished():
    events = _events(_client("length", arguments=('{"q": "a"}', '{"q": "sel')))
    assert [e.id for e in _of(events, ToolUseStartEvent)] == ["c0", "c1"]
    assert [e.id for e in _of(events, ToolUseCompleteEvent)] == ["c0"]


def test_malformed_arguments_in_a_finished_reply_still_raise():
    with pytest.raises(json.JSONDecodeError):
        _events(_client("tool_calls", arguments=('{"q": "sel',)))


def test_a_bounded_text_call_raises_when_cut_off():
    async def run(limit):
        return [t async for t in _client("length", "half").inference_stream("m", "hi", max_output_tokens=limit)]

    assert asyncio.run(run(None)) == ["half"]
    with pytest.raises(ValueError, match="output limit"):
        asyncio.run(run(10))
