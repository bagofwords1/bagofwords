"""An OpenAI-compatible stream reports how long the endpoint spent writing.

The trace shows output tokens per second: tokens over the time the model was
writing. The planner cannot time that itself for these endpoints. The client
holds the opening of an answer back while a bare ``</think>`` could still turn
it into reasoning (app.ai.llm.think_tags), so the first event the planner sees
can come out long after the endpoint's first token, or only when the stream
ends. Timed from there, a short answer had no rate at all and a long one a rate
several times too high.

Contract: the usage event carries ``generation_ms``, from the first output the
endpoint sent (reasoning, text or a tool call) to the end of the stream,
whatever the client held back; and nothing when the endpoint sent no output.
"""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from app.ai.llm.clients import openai_client
from app.ai.llm.clients.openai_client import OpenAi
from app.ai.llm.types import Message, TextDeltaEvent, UsageEvent

WAIT_S = 1.5   # before the endpoint's first output
STEP_S = 0.25  # between chunks


def _chunk(content=None, reasoning=None, tool_calls=None, finish=None, usage=None):
    delta = NS(content=content, tool_calls=tool_calls, reasoning_content=reasoning, reasoning=None)
    return NS(usage=usage, choices=[NS(finish_reason=finish, delta=delta)])


def _tool(arguments, call_id="call_1", name="create_data"):
    return [NS(index=0, id=call_id, function=NS(name=name, arguments=arguments))]


async def _run(monkeypatch, chunks, model="m"):
    """The stream's events, each with the clock reading when it came out. The
    endpoint waits WAIT_S before its first chunk and STEP_S between chunks."""
    clock = {"now": 100.0}
    monkeypatch.setattr(openai_client, "_now", lambda: clock["now"])
    client = OpenAi(api_key="k", base_url="https://compat.example/v1")

    async def stream():
        for i, chunk in enumerate(chunks):
            clock["now"] += STEP_S if i else WAIT_S
            yield chunk

    client.async_client.chat.completions.create = AsyncMock(side_effect=lambda **kw: stream())
    events = [(clock["now"], e) async for e in client.inference_stream_v2(model, [Message(role="user", content="hi")])]
    await client.async_client.close()
    client.client.close()
    return events


def _generation_ms(events):
    usage = [e for _, e in events if isinstance(e, UsageEvent)]
    assert len(usage) == 1
    return usage[0].generation_ms


# Output chunks of each kind an endpoint can open with; ``model`` picks the
# hold window (0 for claude, 400 characters by default, 4000 for glm).
OUTPUTS = {
    "text": lambda n: [_chunk(content=f"word{i} ") for i in range(n)],
    "reasoning then text": lambda n: [_chunk(reasoning="hm ")] + [_chunk(content=f"word{i} ") for i in range(n - 1)],
    "tool call": lambda n: [_chunk(tool_calls=_tool('{"title": '))] + [
        _chunk(tool_calls=[NS(index=0, id=None, function=NS(name=None, arguments=f'"{i}"' if i == n - 2 else ""))])
        for i in range(n - 1)],
}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(OUTPUTS))
@pytest.mark.parametrize("model", ["claude-x", "some-model", "glm-5"])
@pytest.mark.parametrize("n", [2, 9, 40])
async def test_generation_time_runs_from_the_endpoints_first_output(monkeypatch, kind, model, n):
    usage = NS(prompt_tokens=10, completion_tokens=n, total_tokens=10 + n)
    events = await _run(monkeypatch, OUTPUTS[kind](n) + [_chunk(finish="stop", usage=usage)], model)

    # n output chunks, then the closing chunk: n steps after the first output.
    assert _generation_ms(events) == pytest.approx(n * STEP_S * 1000)


@pytest.mark.asyncio
async def test_held_text_does_not_shorten_the_generation_time(monkeypatch):
    """The case the planner's own clock gets wrong: the answer fits in the hold
    window, so its only text event comes out when the stream ends."""
    n = 12
    events = await _run(monkeypatch, OUTPUTS["text"](n) + [_chunk(finish="stop")], model="glm-5")

    first_text_at = next(at for at, e in events if isinstance(e, TextDeltaEvent))
    stream_end = events[-1][0]
    assert first_text_at == stream_end, "the whole answer was held to the end"
    assert _generation_ms(events) == pytest.approx(n * STEP_S * 1000)


@pytest.mark.asyncio
async def test_no_output_means_no_generation_time(monkeypatch):
    events = await _run(monkeypatch, [_chunk(), _chunk(finish="stop")])

    assert _generation_ms(events) is None
