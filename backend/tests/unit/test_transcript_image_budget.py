"""Tool images in the in-run transcript: bounded, budgeted, never re-sent.

Contracts:
1. A run that reads many scanned pages keeps only the newest images, up to the
   cap, whole results at a time and with no gaps; steps that return no images
   never age a page out; the newest read is always kept. Older results keep
   their text plus a note on how to re-read the pages.
2. The budget counts what an image costs, so fit_to_budget (and therefore the
   context-overflow recovery that drives it) can actually shrink an
   image-heavy prompt.
3. The local token estimate charges non-Latin scripts what they cost.
4. Tool images reach a request through exactly one channel; user uploads keep
   theirs.

Born from a live failure: a SharePoint list fill over ~50 scanned PDFs died
mid-turn with "prompt is too long: 1001304 tokens > 1000000 maximum" because
every page image ever read was re-sent on every later planner call.
"""
from __future__ import annotations

import base64
import io
import json
from types import SimpleNamespace

import pytest
from PIL import Image

from app.ai.agent_v2 import AgentV2
from app.ai.agents.planner import PlannerV3
from app.ai.context.parts import (
    ToolCallPart,
    ToolResultPart,
    estimate_tokens,
    image_tokens,
)
from app.ai.context.result_parts import build_result_part
from app.ai.context.transcript import Transcript
from app.schemas.ai.planner import PlannerInput


def _page(width=1210, height=1568, fmt="PNG") -> dict:
    """A rendered page as read_file attaches it (ImageInput shape)."""
    buf = io.BytesIO()
    Image.new("L", (width, height), 255).save(buf, format=fmt)
    return {
        "data": base64.b64encode(buf.getvalue()).decode(),
        "media_type": f"image/{fmt.lower()}",
        "source_type": "base64",
    }


PAGE = _page()


def _read_result(call_id: str, pages: int, text_chars: int = 600) -> ToolResultPart:
    observation = {
        "success": True,
        "summary": f"Read {pages} page(s) as images",
        "file_id": f"Case-{call_id}/scan.pdf",
        "content_type": "images",
        "content": "x" * text_chars,
        "images": [dict(PAGE) for _ in range(pages)],
    }
    return build_result_part(call_id=call_id, tool_name="read_file", observation=observation)


def _run(steps: int, pages_per_step: int, reads_per_step: int = 1, text_chars: int = 600) -> Transcript:
    t = Transcript()
    t.add_user_text("<static context>" + "s" * 2000)
    t.add_user_text("Go folder by folder, read every scan, save one row per folder.")
    for i in range(steps):
        calls, results = [], []
        for j in range(reads_per_step):
            cid = f"c{i}_{j}"
            calls.append(ToolCallPart(
                id=cid, tool_name="read_file",
                args={"file_id": f"Case-{i}/scan{j}.pdf", "page_range": "1-8"},
            ))
            results.append(_read_result(cid, pages_per_step, text_chars))
        t.add_assistant_step(calls=calls)
        t.add_tool_results(results)
    return t


def _rendered(t: Transcript):
    """(image blocks per message, tool_result bodies, estimated request cost)."""
    images_per_msg, bodies, cost = [], [], 0
    for m in t.to_model_messages():
        blocks = m.content if isinstance(m.content, list) else [{"type": "text", "text": m.content}]
        n = 0
        for b in blocks:
            if b["type"] == "image":
                n += 1
                cost += image_tokens(b["source"])
            elif b["type"] == "tool_result":
                bodies.append(b["content"])
                cost += estimate_tokens(b["content"])
            elif b["type"] == "text":
                cost += estimate_tokens(b["text"])
            elif b["type"] == "tool_use":
                cost += estimate_tokens(json.dumps(b["input"]))
        images_per_msg.append(n)
    return images_per_msg, bodies, cost


# --- 1. retention ---------------------------------------------------------

def _results_newest_first(t: Transcript):
    return [p for turn in reversed(t.turns) for p in reversed(turn.parts)
            if isinstance(p, ToolResultPart)]


def test_one_step_over_the_cap_is_kept_whole_until_the_next_read():
    """Parallel reads in a single step can exceed the cap on their own: that
    step is kept in full (the model must see what it just read), everything
    older goes, and the next read releases it in turn."""
    t = _run(steps=1, pages_per_step=2)
    t.add_assistant_step(calls=[ToolCallPart(id=f"b{j}", tool_name="read_file", args={}) for j in range(5)])
    t.add_tool_results([_read_result(f"b{j}", pages=8) for j in range(5)])
    per_msg, _, _ = _rendered(t)
    assert per_msg[-1] == 40 and sum(per_msg) == 40

    # A note step does not change that ...
    t.add_assistant_step(calls=[ToolCallPart(id="note", tool_name="edit_note", args={})])
    t.add_tool_results([build_result_part(call_id="note", tool_name="edit_note", observation={"success": True})])
    assert sum(_rendered(t)[0]) == 40
    # ... the next read does: the big step is no longer protected, so its
    # newest results stay while they fit (whole), the rest go.
    t.add_assistant_step(calls=[ToolCallPart(id="next", tool_name="read_file", args={})])
    t.add_tool_results([_read_result("next", pages=1)])
    assert sum(_rendered(t)[0]) == 1 + 8 + 8
    big = [p for p in _results_newest_first(t) if p.call_id.startswith("b")]
    assert [len(p.images) for p in big] == [8, 8, 0, 0, 0]


# --- 2. budget ------------------------------------------------------------


@pytest.mark.parametrize("pages", [4, 8])
def test_fit_to_budget_shrinks_what_is_actually_sent(pages):
    t = _run(steps=12, pages_per_step=pages, text_chars=2000)
    _, _, before = _rendered(t)
    # Room for the newest step's pages plus text — not for the retained
    # window's worth of pages.
    budget = pages * image_tokens(PAGE) + 8000
    assert before > budget

    stats = t.fit_to_budget(budget)

    _, _, after = _rendered(t)
    assert after <= budget
    assert stats["reached"] is True
    assert stats["after"] >= after * 0.9  # the ladder sees what is sent
    # The step the model just took keeps its pages.
    assert _rendered(t)[0][-1] == pages


def test_budget_never_takes_the_last_read_pages_even_after_other_steps():
    """The newest read is protected even once note steps push it out of the
    protected tail: releasing it would make the model re-read it forever."""
    t = _run(steps=6, pages_per_step=4, text_chars=2000)
    for j in range(6):
        cid = f"n{j}"
        t.add_assistant_step(calls=[ToolCallPart(id=cid, tool_name="edit_note", args={})])
        t.add_tool_results([build_result_part(call_id=cid, tool_name="edit_note",
                                              observation={"success": True, "content": "y" * 3000})])
    last_read = [p for p in _results_newest_first(t) if p.tool_name == "read_file"][0]
    t.fit_to_budget(1)  # unreachable: decay everything that may decay
    assert len(last_read.images) == 4 and last_read.tier.name == "FULL"
    assert sum(_rendered(t)[0]) == 4


def test_context_overflow_recovery_brings_image_heavy_prompt_under_the_limit():
    limit = 64_000
    t = _run(steps=10, pages_per_step=8, text_chars=12_000)
    _, _, before = _rendered(t)
    assert before > limit
    agent = SimpleNamespace(
        model=SimpleNamespace(context_window_tokens=limit),
        transcript=t,
        _context_budget_factor=1.0,
        _compaction_attempted=True,  # compaction folds prior turns, not this run
    )

    import asyncio
    asyncio.run(AgentV2._handle_context_overflow(
        agent, f"prompt is too long: {before} tokens > {limit} maximum"
    ))

    _, _, after = _rendered(t)
    assert after < limit


# --- 3. estimate ----------------------------------------------------------


# --- 4. one channel per image -----------------------------------------------

def _agent(planner_cls):
    return SimpleNamespace(planner=object.__new__(planner_cls))


def _planner_input(**kw):
    return PlannerInput(
        organization_name="Org", organization_ai_analyst_name="AI", timezone="UTC",
        user_message="read the scans", tool_catalog=[], mode=kw.pop("mode", "chat"), **kw,
    )


@pytest.mark.parametrize("planner_cls,mode,flag", [
    (PlannerV3, "knowledge", None),     # knowledge harness: no transcript
    (PlannerV3, "chat", "0"),           # transcript path switched off
])
def test_non_transcript_paths_still_get_tool_images(monkeypatch, planner_cls, mode, flag):
    if flag is None:
        monkeypatch.delenv("BOW_PLANNER_TRANSCRIPT", raising=False)
    else:
        monkeypatch.setenv("BOW_PLANNER_TRANSCRIPT", flag)
    upload, page = {"data": "UPLOAD"}, {"data": "PAGE"}
    images = AgentV2._planner_images(_agent(planner_cls), _planner_input(mode=mode), [upload], [page])
    assert images == [upload, page]
