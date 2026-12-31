"""Output-token limit on Bedrock requests.

Streaming requests send no maxTokens unless the admin set one, so every model
family gets its own maximum. A fixed number cut off replies of models that
allow far more. One-shot calls stay bounded: they send nothing back until done.
"""
import asyncio

import pytest

from app.ai.llm.clients.bedrock_client import BedrockClient
from app.ai.llm.reasoning import _effort_to_thinking_config
from app.ai.llm.types import Message

MODELS = [
    "global.anthropic.claude-opus-5-6",
    "us.anthropic.claude-sonnet-4-5-20250929-v1:0",
    "amazon.nova-pro-v1:0",
    "meta.llama3-3-70b-instruct-v1:0",
]
ENV = "BOW_BEDROCK_MAX_TOKENS"


class _Runtime:
    def converse_stream(self, **kwargs):
        self.sent = kwargs
        return {"stream": [{"messageStop": {"stopReason": "end_turn"}}]}

    def converse(self, **kwargs):
        self.sent = kwargs
        return {"output": {"message": {"content": [{"text": "ok"}]}}}


def _client():
    client = object.__new__(BedrockClient)
    client.client = _Runtime()
    return client


def _streamed_limit(model_id, effort=None):
    client = _client()

    async def run():
        async for _ in client.inference_stream_v2(
            model_id, [Message(role="user", content="hi")],
            thinking=_effort_to_thinking_config(effort, model_id),
        ):
            pass

    asyncio.run(run())
    return client.client.sent.get("inferenceConfig", {}).get("maxTokens")


@pytest.mark.parametrize("value", [None, "", "not-a-number", "-5", "0"])
@pytest.mark.parametrize("model_id", MODELS)
def test_streaming_sends_no_limit_without_a_valid_override(monkeypatch, model_id, value):
    monkeypatch.delenv(ENV, raising=False)
    if value is not None:
        monkeypatch.setenv(ENV, value)
    assert _streamed_limit(model_id) is None


@pytest.mark.parametrize("effort", ["low", "high", "max"])
@pytest.mark.parametrize("model_id", MODELS[:2])
def test_thinking_adds_no_limit(monkeypatch, model_id, effort):
    monkeypatch.delenv(ENV, raising=False)
    assert _streamed_limit(model_id, effort) is None


@pytest.mark.parametrize("model_id", MODELS)
def test_override_applies_to_every_model(monkeypatch, model_id):
    monkeypatch.setenv(ENV, "20000")
    assert _streamed_limit(model_id) == 20000


def test_override_is_raised_above_a_thinking_budget(monkeypatch):
    """Bedrock rejects a request whose limit does not exceed the budget."""
    monkeypatch.setenv(ENV, "1000")
    model_id = MODELS[1]
    budget = _effort_to_thinking_config("high", model_id)["budget_tokens"]
    assert _streamed_limit(model_id, "high") > budget


def test_one_shot_calls_stay_bounded(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    client = _client()
    client.inference(MODELS[0], "hi")
    assert client.client.sent["inferenceConfig"]["maxTokens"] > 0
    monkeypatch.setenv(ENV, "20000")
    client.inference(MODELS[0], "hi")
    assert client.client.sent["inferenceConfig"]["maxTokens"] == 20000
