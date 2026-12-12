"""Tool calls streamed by an OpenAI-compatible server are kept apart.

Chat Completions streams parallel tool calls as deltas tagged with an
``index``; the first delta of a call carries its ``id``. Some compatible
servers number every parallel call 0. Keyed on the index alone, the second
call's arguments were appended to the first's: the first call was lost and
the merged buffer (``{...}{...}``) failed to parse.

Contract: every distinct call id produces its own complete tool call, with its
own arguments, whatever indexes the server put on the deltas; deltas without
an id (continuations) still belong to the call that index last started. A call
the server gave no id is closed by a delta that names a call (new id or tool
name) once its arguments are complete.
"""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from app.ai.llm.clients.openai_client import OpenAi
from app.ai.llm.types import Message, ToolUseCompleteEvent, ToolUseStartEvent


def _chunk(tool_calls=None, finish=None):
    delta = NS(content=None, tool_calls=tool_calls, reasoning_content=None, reasoning=None)
    return NS(usage=None, choices=[NS(finish_reason=finish, delta=delta)])


def _tc(index, call_id, name=None, args=""):
    return NS(index=index, id=call_id, function=NS(name=name, arguments=args))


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


def _completed(events):
    return [(e.id, e.name, e.input) for e in events if isinstance(e, ToolUseCompleteEvent)]


@pytest.mark.asyncio
@pytest.mark.parametrize("index", [0, 3])
async def test_calls_sharing_an_index_stay_separate(index):
    events = await _run([
        _chunk([_tc(index, "call_a", "create_data", '{"title": "Revenue"}')]),
        _chunk([_tc(index, "call_b", "create_data", '{"title": "Orders"}')]),
        _chunk([_tc(index, "call_c", "clarify", '{"questions": []}')]),
        _chunk(finish="tool_calls"),
    ])

    assert _completed(events) == [
        ("call_a", "create_data", {"title": "Revenue"}),
        ("call_b", "create_data", {"title": "Orders"}),
        ("call_c", "clarify", {"questions": []}),
    ]
    assert [e.id for e in events if isinstance(e, ToolUseStartEvent)] == ["call_a", "call_b", "call_c"]


@pytest.mark.asyncio
async def test_argument_fragments_follow_the_call_their_index_started():
    # The second call reuses index 0 and streams its arguments in pieces
    # without repeating the id; a later fragment for index 1 is unaffected.
    events = await _run([
        _chunk([_tc(0, "call_a", "create_data", '{"title"')]),
        _chunk([_tc(0, None, None, ': "A"}')]),
        _chunk([_tc(0, "call_b", "create_data", '{"ti')]),
        _chunk([_tc(1, "call_c", "edit_note", '{"note_id": "n1"}')]),
        _chunk([_tc(0, None, None, 'tle": "B"}')]),
        _chunk(finish="tool_calls"),
    ])

    assert _completed(events) == [
        ("call_a", "create_data", {"title": "A"}),
        ("call_b", "create_data", {"title": "B"}),
        ("call_c", "edit_note", {"note_id": "n1"}),
    ]


@pytest.mark.asyncio
async def test_an_id_repeated_on_every_delta_is_one_call():
    events = await _run([
        _chunk([_tc(0, "call_a", "create_data", '{"title": ')]),
        _chunk([_tc(0, "call_a", None, '"Revenue"}')]),
        _chunk(finish="tool_calls"),
    ])

    assert _completed(events) == [("call_a", "create_data", {"title": "Revenue"})]


@pytest.mark.asyncio
async def test_calls_without_ids_get_distinct_minted_ids():
    events = await _run([
        _chunk([_tc(0, None, "create_data", '{"title": "A"}')]),
        _chunk([_tc(1, None, "create_data", '{"title": "B"}')]),
        _chunk(finish="tool_calls"),
    ])

    done = _completed(events)
    assert [inp for _, _, inp in done] == [{"title": "A"}, {"title": "B"}]
    assert len({cid for cid, _, _ in done}) == 2 and all(cid for cid, _, _ in done)


@pytest.mark.asyncio
@pytest.mark.parametrize("second_id, second_name", [("call_b", "create_data"), ("call_b", None), (None, "clarify")])
async def test_a_call_without_an_id_is_closed_by_the_next_call_on_its_index(second_id, second_name):
    events = await _run([
        _chunk([_tc(0, None, "create_data", '{"title": ')]),
        _chunk([_tc(0, None, None, '"A"}')]),
        _chunk([_tc(0, second_id, second_name, '{"title": "B"}')]),
        _chunk(finish="tool_calls"),
    ])

    done = _completed(events)
    assert [inp for _, _, inp in done] == [{"title": "A"}, {"title": "B"}]
    assert done[0][1] == "create_data" and done[1][1] == (second_name or "")
    assert len({cid for cid, _, _ in done}) == 2


@pytest.mark.asyncio
async def test_a_name_while_arguments_are_incomplete_continues_the_call():
    events = await _run([
        _chunk([_tc(0, None, None, '{"title": ')]),
        _chunk([_tc(0, None, "create_data", '"A"}')]),
        _chunk(finish="tool_calls"),
    ])

    assert [(name, inp) for _, name, inp in _completed(events)] == [("create_data", {"title": "A"})]
