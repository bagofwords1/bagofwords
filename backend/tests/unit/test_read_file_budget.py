"""How much of a file read the model sees, and what a later turn still has.

Contract, for any script and model size:
- a read that fits the model's context is shown whole;
- one that does not says so, gives the real length, and continues without
  losing a character, whichever unit the source counts offsets in;
- what a rendered result carries is never cut again by the transcript;
- reads of one step share a budget;
- the next turn replays what the model saw; the browser is not sent it.
"""
from __future__ import annotations

import json
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.ai.context.parts import Outcome, estimate_tokens
from app.ai.context.durable_transcript import _result_content
from app.ai.context.hidden_data import hide_data_for_replay
from app.ai.context.result_parts import split_views
from app.ai.context.transcript import MAX_RESULT_CHARS
from app.ai.persisted_summary import (
    UI_FILE_PREVIEW_CHARS,
    build_tool_context_summary,
    for_ui,
    tool_context_for_replay,
)
from app.ai.tools.implementations._read_budget import MIN_SHOWN_CHARS, STEP_LEDGER_KEY
from app.ai.tools.implementations.read_file import ReadFileTool
from app.data_sources.clients.base import Capability
from app.data_sources.clients.network_dir_client import NetworkDirClient

_RESOLVE = "app.ai.tools.implementations.read_file.resolve_file_client"
SCRIPTS = {
    "latin": "The greenhouse bench number {i} holds seedlings.\n",
    "hebrew": "שולחן חממה מספר {i} מכיל שתילים.\n",
    "cjk": "温室的第{i}号长凳上有幼苗。\n",
    "escaped": 'bench "{i}"\t\\"quoted\\"\n',
}


def _text(script: str, chars: int) -> str:
    lines, size, i = [], 0, 0
    while size < chars:
        line = SCRIPTS[script].format(i=i)
        lines.append(line)
        size, i = size + len(line), i + 1
    return "".join(lines)


def _ctx(window: int, **extra) -> dict:
    return {"model": SimpleNamespace(context_window_tokens=window, supports_vision=False), **extra}


def _whole_file_client(payload):
    client = MagicMock()
    client.capabilities = {Capability.READ_FILE}
    client.aread_file = AsyncMock(return_value=payload)
    return client


async def _read(client, inputs, ctx):
    with patch(_RESOLVE, new=AsyncMock(return_value=(client, None))):
        events = [e async for e in ReadFileTool().run_stream({"connection_id": "C1", **inputs}, ctx)]
    payload = events[-1].payload
    assert payload["output"]["success"], payload["output"]
    return payload["output"], payload["observation"]


def _shown(details: str) -> str:
    """The file's own text in an observation: all of it before the note."""
    return details.split("\n[PARTIAL", 1)[0]


async def _read_all(client, file_id, ctx_for_step) -> tuple[str, int]:
    """Follow the offsets the MODEL is given, as it would, to the end."""
    seen, offset, reads = "", None, 0
    while True:
        inputs = {"file_id": file_id, **({} if offset is None else {"offset": offset})}
        _, obs = await _read(client, inputs, ctx_for_step())
        details = obs.get("details") or ""
        seen += _shown(details)
        reads += 1
        note = details[len(_shown(details)):]
        if not note:
            return seen, reads
        found = re.search(r"offset=(\d+)", note)
        assert found and (offset is None or int(found[1]) > offset), note
        offset = int(found[1])


@pytest.mark.parametrize("script", list(SCRIPTS))
@pytest.mark.parametrize("window", [32_000, 200_000, 1_000_000])
@pytest.mark.asyncio
async def test_following_the_offsets_reads_every_character(tmp_path, script, window):
    text = _text(script, 150_000)
    (tmp_path / "long.txt").write_text(text, encoding="utf-8")
    byte_source = NetworkDirClient(root_path=str(tmp_path))
    for client in (_whole_file_client(text), byte_source):
        seen, reads = await _read_all(client, "long.txt", lambda: _ctx(window))
        # The note starts on its own line, so a page ending in "\n" keeps it.
        assert seen == text
        assert reads > 1


@pytest.mark.parametrize("unit", ["chars", "bytes"])
@pytest.mark.asyncio
async def test_a_window_shortened_below_the_asked_length_names_what_it_left_out(tmp_path, unit):
    """Stepping by the asked length would skip the difference unnoticed."""
    text = _text("latin", 300_000)
    (tmp_path / "long.txt").write_text(text, encoding="utf-8")
    client = _whole_file_client(text) if unit == "chars" else NetworkDirClient(root_path=str(tmp_path))
    out, obs = await _read(client, {"file_id": "long.txt", "offset": 0, "length": 100_000}, _ctx(200_000))
    end = out["next_cursor"]
    assert end < 100_000
    assert f"{end}–100000" in obs["details"]
    # One returned as long as asked has nothing left out to name.
    out, obs = await _read(client, {"file_id": "long.txt", "offset": 0, "length": 8_000}, _ctx(200_000))
    assert out["next_cursor"] == 8_000 and "SHORTENED" not in obs["details"]


@pytest.mark.parametrize("script", list(SCRIPTS))
@pytest.mark.asyncio
async def test_a_page_that_fits_is_shown_whole_and_unmarked(script):
    text = _text(script, 25_000)
    _, obs = await _read(_whole_file_client(text), {"file_id": "page.txt"}, _ctx(1_000_000))
    assert obs["details"] == text


@pytest.mark.parametrize("chars", [150_000, 700_000])
@pytest.mark.asyncio
async def test_a_partial_read_states_the_real_length(chars):
    text = _text("latin", chars)
    out, obs = await _read(_whole_file_client(text), {"file_id": "page.txt"}, _ctx(200_000))
    assert out["total_chars"] == len(text)
    assert f"{len(text):,}" in obs["details"][len(_shown(obs["details"])):]


@pytest.mark.parametrize("script", list(SCRIPTS))
@pytest.mark.parametrize("inputs", [{}, {"offset": 0}])
@pytest.mark.asyncio
async def test_the_note_survives_the_transcripts_own_limit(script, inputs):
    """A result over the transcript's limit loses its end, where the note is."""
    _, obs = await _read(
        _whole_file_client(_text(script, 400_000)), {"file_id": "page.txt", **inputs}, _ctx(1_000_000))
    content, _, _ = split_views(obs)
    assert len(content) <= MAX_RESULT_CHARS
    assert "PARTIAL" in content


@pytest.mark.parametrize("script", list(SCRIPTS))
@pytest.mark.asyncio
async def test_parallel_reads_of_one_step_share_a_budget(script):
    window, client = 200_000, _whole_file_client(_text(script, 200_000))
    ledger = {"tokens": 0}
    shown = []
    for i in range(6):
        _, obs = await _read(client, {"file_id": f"{i}.txt"}, _ctx(window, **{STEP_LEDGER_KEY: ledger}))
        shown.append(_shown(obs["details"]))
    floor = max(estimate_tokens(s[:MIN_SHOWN_CHARS]) for s in shown)
    assert sum(map(estimate_tokens, shown)) <= window * 0.30 + len(shown) * floor
    # Every read still shows something useful, and a new step starts afresh.
    assert min(map(len, shown)) >= MIN_SHOWN_CHARS * 0.8
    _, fresh = await _read(client, {"file_id": "0.txt"}, _ctx(window, **{STEP_LEDGER_KEY: {"tokens": 0}}))
    assert len(fresh["details"]) >= len(shown[-1])


def test_non_english_results_reach_the_model_as_text():
    obs = {"summary": "s", "details": SCRIPTS["hebrew"]}
    content, _, _ = split_views(obs)
    assert "\\u" not in content and json.loads(content) == obs
    # A lone surrogate has no UTF-8 form: the request must still be sendable.
    content, _, _ = split_views({"details": "a\udce9b"})
    content.encode("utf-8")


def _execution(tool_name, summary):
    return SimpleNamespace(tool_name=tool_name, context_summary_json=summary, result_json=None,
                           result_summary="Read page", error_message=None)


@pytest.mark.parametrize("tool_name", ["read_file", "read_email", "read_note", "read_chat_thread"])
@pytest.mark.parametrize("inputs", [{}, {"offset": 0}])
@pytest.mark.asyncio
async def test_the_next_turn_replays_what_was_shown(tool_name, inputs):
    out, obs = await _read(
        _whole_file_client(_text("hebrew", 60_000)), {"file_id": "page.txt", **inputs}, _ctx(200_000))
    summary = build_tool_context_summary(tool_name, out, observation=obs)

    content, _ = _result_content(_execution(tool_name, summary), Outcome.SUCCESS)
    assert json.loads(content[content.index("{"):])["text"] == obs["details"]

    # The page is sent the short excerpt only.
    served = for_ui(summary)
    assert len(served["text"]) == UI_FILE_PREVIEW_CHARS
    assert len(json.dumps(served)) < len(json.dumps(summary)) / 2

    # And nothing of it once the model may not see data.
    hidden, _ = _result_content(_execution(tool_name, summary), Outcome.SUCCESS, allow_llm_see_data=False)
    assert obs["details"][:40].strip() not in hidden
    assert obs["details"][:40] not in json.dumps(hide_data_for_replay(summary, tool_name), ensure_ascii=False)


def test_a_read_stored_without_the_shown_text_says_it_is_cut():
    """Rows written before the shown text was kept hold the excerpt only."""
    result = {"success": True, "file_id": "f", "content_type": "text", "next_cursor": 9_000}
    cut = tool_context_for_replay(build_tool_context_summary("read_file", {**result, "text": "x" * 9_000}))
    assert "PARTIAL" in cut["text"]
    short = tool_context_for_replay(build_tool_context_summary("read_file", {**result, "text": "short"}))
    assert short["text"] == "short"


@pytest.mark.asyncio
async def test_a_cut_page_range_read_does_not_offer_document_offsets():
    client = _whole_file_client(None)
    client.aread_file = AsyncMock(return_value={
        "__doc_pages__": True, "text": _text("latin", 300_000), "pages_total": 90, "first": 10, "last": 60})
    _, obs = await _read(client, {"file_id": "book.pdf", "page_range": "10-60"}, _ctx(200_000))
    note = obs["details"][len(_shown(obs["details"])):]
    assert "page_range" in note and "offset=" not in note
