"""Reasoning that leaks into an OpenAI-compatible text stream stays out of the answer.

Reasoning models behind vLLM-style endpoints return reasoning in
``reasoning_content`` and the answer in ``content`` — when the server's
reasoning parser does its job. Seen live (Nemotron 3.5 Super): after a short
reasoning delta, the model's planning arrived as content ending in a bare
``</think>`` (its chat template opens ``<think>`` in the prompt), and the user
read a paragraph of planning plus the tag as the answer.

Contract, whatever way the chunks split the tags:
- visible text never contains ``<think>`` / ``</think>``;
- text before a bare ``</think>`` that arrives within the opening hold window
  (with or without a reasoning field) and text inside ``<think>...</think>``
  arrive as reasoning, not text;
- past that bounded window the answer streams as it comes, also after a
  reasoning field, and text already shown is never turned into reasoning;
- families whose reasoning has no ``<think>`` tag (gpt-oss, Gemma 4 send it in
  the reasoning field) stream their answer from the first character;
- text with no tags is delivered unchanged.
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


async def _run_timed(chunks, model="m"):
    """Events paired with how many chunks the endpoint had sent when each came out."""
    client = OpenAi(api_key="k", base_url="https://compat.example/v1")
    sent = 0

    async def stream():
        nonlocal sent
        for c in chunks:
            sent += 1
            yield c

    client.async_client.chat.completions.create = AsyncMock(side_effect=lambda **kw: stream())
    events = [(sent, e) async for e in client.inference_stream_v2(model, [Message(role="user", content="hi")])]
    await client.async_client.close()
    client.client.close()
    return events


async def _run(chunks, model="m"):
    return [e for _, e in await _run_timed(chunks, model)]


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


# A long answer: well past any hold window, in small chunks.
LONG_ANSWER = " ".join(f"Row {i}: revenue grew {i % 17}% over the prior period." for i in range(60))


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["openai/gpt-oss-120b", "google/gemma-4-31B-it", "m"])
@pytest.mark.parametrize("with_reasoning", [False, True])
async def test_answer_streams_before_the_response_ends(model, with_reasoning):
    content = [_chunk(content=p) for p in _split(LONG_ANSWER, 8)]
    chunks = ([_chunk(reasoning="The user wants growth per row.")] if with_reasoning else []) + content + [_chunk(finish="stop")]
    events = await _run_timed(chunks, model)

    assert _text([e for _, e in events]) == LONG_ANSWER
    first_text_at = next(sent for sent, e in events if isinstance(e, TextDeltaEvent))
    # The first visible text leaves while most of the answer is still to come,
    # and the rest arrives in many deltas, not one block at the end.
    assert first_text_at < len(chunks) // 2
    assert sum(isinstance(e, TextDeltaEvent) for _, e in events) > len(content) // 2


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["openai/gpt-oss-120b", "gpt-oss-20b", "google/gemma-4-31B-it"])
async def test_a_short_answer_streams_at_once_for_models_without_think_tags(model):
    parts = ["Brazil ", "leads with ", "$190.10, ", "then Canada."]
    events = await _run_timed(
        [_chunk(reasoning="Sum the totals by country.")] + [_chunk(content=p) for p in parts] + [_chunk(finish="stop")],
        model,
    )
    texts = [(sent, e.text) for sent, e in events if isinstance(e, TextDeltaEvent)]
    # Each piece leaves as soon as it arrives (chunk 1 is the reasoning).
    assert texts == [(i + 2, p) for i, p in enumerate(parts)]


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [1, 5, 1000])
async def test_bare_close_tag_without_reasoning_field_moves_the_leak_to_reasoning(size):
    body = PLAN + "</think>" + ANSWER
    events = await _run([_chunk(content=p) for p in _split(body, size)] + [_chunk(finish="stop")])

    assert _text(events) == ANSWER
    assert _reasoning(events) == PLAN


@pytest.mark.asyncio
async def test_long_leak_is_caught_for_think_template_models():
    # The live Nemotron leak was ~3.2k characters of planning before </think>.
    plan = (PLAN + "\n\n") * 25
    events = await _run(
        [_chunk(reasoning="Short reasoning. ")]
        + [_chunk(content=p) for p in _split(plan + "</think>" + ANSWER, 16)]
        + [_chunk(finish="stop")],
        model="nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B",
    )
    assert _text(events) == ANSWER
    assert plan in _reasoning(events)


@pytest.mark.asyncio
@pytest.mark.parametrize("with_reasoning", [False, True])
async def test_close_tag_inside_a_streamed_answer_keeps_the_answer(with_reasoning):
    # The answer itself mentions the tag, after it has started streaming.
    tail = " Models close their reasoning with </think> before answering."
    chunks = ([_chunk(reasoning="Explain the tags.")] if with_reasoning else []) + [
        _chunk(content=p) for p in _split(LONG_ANSWER + tail, 9)
    ] + [_chunk(finish="stop")]
    events = await _run(chunks)

    assert _text(events) == LONG_ANSWER + tail.replace("</think>", "")
    assert _reasoning(events) == ("Explain the tags." if with_reasoning else "")
