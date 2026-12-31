"""Output-token limit on Bedrock requests.

A limit is always sent: with none, Bedrock stops some models after 1-2K tokens.
It is large enough for thinking plus a long reply, and falls back to one every
model accepts when a model refuses it. An admin's own limit is never changed.
"""
import asyncio

import pytest
from botocore.exceptions import ClientError

from app.ai.llm.clients import bedrock_client
from app.ai.llm.clients.bedrock_client import BedrockClient
from app.ai.llm.reasoning import _effort_to_thinking_config
from app.ai.llm.types import Message, MessageStopEvent

OPUS = "global.anthropic.claude-opus-5-6"
BUDGET_CLAUDE = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
NOVA = "amazon.nova-pro-v1:0"
ENV = "BOW_BEDROCK_MAX_TOKENS"
LIMIT_ERROR = "The maximum tokens you requested exceeds the model limit of {}."


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.setattr(bedrock_client, "_SMALL_OUTPUT_MODELS", set())


class _Runtime:
    """Refuses a limit above ``cap`` the way Bedrock does."""

    def __init__(self, cap=None, message=LIMIT_ERROR, code="ValidationException"):
        self.cap, self.message, self.code, self.limits = cap, message, code, []

    def _take(self, kwargs):
        limit = kwargs["inferenceConfig"]["maxTokens"]
        self.limits.append(limit)
        if self.cap is not None and limit > self.cap:
            raise ClientError({"Error": {"Code": self.code, "Message": self.message.format(self.cap)}}, "ConverseStream")

    def converse_stream(self, **kwargs):
        self._take(kwargs)
        return {"stream": [{"messageStop": {"stopReason": "end_turn"}}]}

    def converse(self, **kwargs):
        self._take(kwargs)
        return {"output": {"message": {"content": [{"text": "ok"}]}}}


def _client(runtime):
    client = object.__new__(BedrockClient)
    client.client = runtime
    return client


def _stream(runtime, model_id, effort=None):
    async def run():
        return [e async for e in _client(runtime).inference_stream_v2(
            model_id, [Message(role="user", content="hi")],
            thinking=_effort_to_thinking_config(effort, model_id),
        )]

    events = asyncio.run(run())
    assert any(isinstance(e, MessageStopEvent) for e in events)
    return runtime.limits


@pytest.mark.parametrize("value", ["", "not-a-number", "-5", "0"])
def test_an_invalid_override_behaves_as_unset(monkeypatch, value):
    unset = _stream(_Runtime(), OPUS)
    monkeypatch.setenv(ENV, value)
    assert _stream(_Runtime(), OPUS) == unset


def test_streaming_gets_more_room_than_a_one_shot_call():
    runtime = _Runtime()
    _client(runtime).inference(OPUS, "hi")
    assert _stream(_Runtime(), OPUS)[0] > runtime.limits[0]


def test_deepest_efforts_get_more_room():
    assert _stream(_Runtime(), OPUS, "max")[0] > _stream(_Runtime(), OPUS, "high")[0]


@pytest.mark.parametrize("effort", ["low", "high", "max"])
def test_limit_exceeds_a_thinking_budget(effort):
    """Bedrock rejects a request whose limit does not exceed the budget."""
    budget = _effort_to_thinking_config(effort, BUDGET_CLAUDE)["budget_tokens"]
    # Also on the retry after a refusal, which starts from a smaller limit.
    for runtime in (_Runtime(), _Runtime(cap=max(budget + 5000, 10000))):
        assert _stream(runtime, BUDGET_CLAUDE, effort)[-1] > budget


def test_a_refused_limit_falls_back_and_is_remembered():
    limits = _stream(_Runtime(cap=10000), NOVA)
    assert len(limits) == 2 and limits[1] <= 10000
    assert _stream(_Runtime(cap=10000), NOVA) == limits[1:]


def test_a_full_context_window_falls_back_without_shrinking_later_calls():
    first = _stream(_Runtime(cap=10000, message="maximum context length is {} tokens"), OPUS)
    assert len(first) == 2
    assert _stream(_Runtime(), OPUS) == first[:1]


@pytest.mark.parametrize("code,message", [
    ("ThrottlingException", "Too many tokens, please wait"),
    ("ValidationException", "The provided model identifier is invalid"),
])
def test_other_errors_are_not_retried(code, message):
    runtime = _Runtime(cap=0, code=code, message=message)
    with pytest.raises(ClientError):
        _stream(runtime, OPUS)
    assert len(runtime.limits) == 1


@pytest.mark.parametrize("model_id", [OPUS, NOVA])
def test_admin_limit_is_sent_as_is(monkeypatch, model_id):
    monkeypatch.setenv(ENV, "20000")
    assert _stream(_Runtime(), model_id) == [20000]
    runtime = _Runtime(cap=10000)
    with pytest.raises(ClientError):
        _stream(runtime, model_id)
    assert runtime.limits == [20000]
    one_shot = _Runtime()
    _client(one_shot).inference(model_id, "hi")
    assert one_shot.limits == [20000]
