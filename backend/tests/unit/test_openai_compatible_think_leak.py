"""Reasoning that leaks into an OpenAI-compatible text stream stays out of the answer.

Reasoning models behind vLLM-style endpoints return reasoning in
``reasoning_content`` and the answer in ``content`` — when the server's
reasoning parser does its job. Seen live (Nemotron 3.5 Super): after a short
reasoning delta, the model's planning arrived as content ending in a bare
``</think>`` (its chat template opens ``<think>`` in the prompt), and the user
read a paragraph of planning plus the tag as the answer.

Contract, whatever way the chunks split the tags:
- visible text never contains ``<think>`` / ``</think>``;
- text before a bare ``</think>`` and inside ``<think>...</think>`` arrives as
  reasoning, not text, when the response reasons;
- text with no tags is delivered unchanged, and a response that never reasons
  streams it as it comes.
"""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from app.ai.llm.clients.openai_client import OpenAi
from app.ai.llm.types import (
    Message,
    ReasoningCompleteEvent,
    ReasoningDeltaEvent,
    TextDeltaEvent,
    ToolUseCompleteEvent,
    ToolUseStartEvent,
)

PLAN = "The dropdown is empty. Let me create a countries query first.\n\nActually, simpler: read it from the viz."
ANSWER = "The country dropdown shows no options yet — I'll add a countries query."


def _chunk(content=None, reasoning=None, tool_calls=None, finish=None):
    delta = NS(content=content, tool_calls=tool_calls, reasoning_content=reasoning, reasoning=None)
    return NS(usage=None, choices=[NS(finish_reason=finish, delta=delta)])


def _split(text, size):
    return [text[i:i + size] for i in range(0, len(text), size)]


async def _run(chunks):
    client = OpenAi(api_key="k", base_url="https://compat.example/v1")

    async def stream():
        for c in chunks:
            yield c

    client.async_client.chat.completions.create = AsyncMock(side_effect=lambda **kw: stream())
    events = [e async for e in client.inference_stream_v2("m", [Message(role="user", content="hi")])]
    await client.async_client.close()
    client.client.close()
    return events


def _text(events):
    return "".join(e.text for e in events if isinstance(e, TextDeltaEvent))


def _reasoning(events):
    return "".join(e.text for e in events if isinstance(e, ReasoningDeltaEvent))


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [1, 3, 7, 1000])
async def test_bare_close_tag_after_reasoning_moves_the_leak_to_reasoning(size):
    body = PLAN + "</think>" + ANSWER
    events = await _run(
        [_chunk(reasoning="Short reasoning. ")]
        + [_chunk(content=part) for part in _split(body, size)]
        + [_chunk(finish="stop")]
    )

    assert _text(events) == ANSWER
    assert _reasoning(events) == "Short reasoning. " + PLAN
    # Reasoning is closed exactly once, before the answer.
    kinds = [type(e) for e in events if isinstance(e, (ReasoningCompleteEvent, TextDeltaEvent))]
    assert kinds[0] is ReasoningCompleteEvent and kinds.count(ReasoningCompleteEvent) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [1, 4, 1000])
async def test_explicit_think_block_in_content_is_reasoning(size):
    body = "<think>" + PLAN + "</think>\n" + ANSWER
    events = await _run([_chunk(content=p) for p in _split(body, size)] + [_chunk(finish="stop")])

    assert _text(events) == "\n" + ANSWER
    assert _reasoning(events) == PLAN


@pytest.mark.asyncio
async def test_leak_before_a_tool_call_does_not_reach_the_text():
    tool = NS(index=0, id="call_1", function=NS(name="create_data", arguments='{"title": "Countries"}'))
    events = await _run([
        _chunk(reasoning="Thinking."),
        _chunk(content=PLAN + "</th"),
        _chunk(content="ink>" + ANSWER),
        _chunk(tool_calls=[tool]),
        _chunk(finish="tool_calls"),
    ])

    assert _text(events) == ANSWER
    assert PLAN in _reasoning(events)
    order = [type(e) for e in events if isinstance(e, (TextDeltaEvent, ToolUseStartEvent, ToolUseCompleteEvent))]
    assert order.index(TextDeltaEvent) < order.index(ToolUseStartEvent)


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [ANSWER, "Use a < b and x <thin crust> pizza", "ends with <", "שלום </"])
async def test_text_without_tags_is_unchanged(answer):
    for with_reasoning in (False, True):
        chunks = ([_chunk(reasoning="r")] if with_reasoning else []) + [
            _chunk(content=p) for p in _split(answer, 2)
        ] + [_chunk(finish="stop")]
        events = await _run(chunks)
        assert _text(events) == answer


@pytest.mark.asyncio
async def test_text_streams_as_it_comes_when_the_response_does_not_reason():
    parts = ["Revenue ", "grew ", "12%."]
    events = await _run([_chunk(content=p) for p in parts] + [_chunk(finish="stop")])
    assert [e.text for e in events if isinstance(e, TextDeltaEvent)] == parts
