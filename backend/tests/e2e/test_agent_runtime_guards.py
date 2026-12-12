"""Two runtime guards in the real agent loop, for models that misbehave in it.

1. Loop guard: a model that keeps re-issuing a call whose result it already
   has (same arguments, re-titled) does not get it executed again: the third
   equivalent call is refused, the next one ends the turn. Different calls,
   however many, all run.
2. Tool-name repair: a call whose name is the offered tool wrapped in noise
   (``functions.create_memory``) runs as that tool and is replayed under its
   real name; a typo or a switched-off tool is not run, and the refusal names
   the closest real tools.

Only the LLM boundary is scripted; routes, the agent loop, the tools and the
database run real.

Run: cd backend && TESTING=true uv run pytest tests/e2e/test_agent_runtime_guards.py -m e2e --db=sqlite
"""
from __future__ import annotations

import asyncio
import json
import uuid

import pytest

pytestmark = pytest.mark.e2e

MAX_STEPS = 8


def _h(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


def _as_dicts(messages) -> list:
    return [m if isinstance(m, dict) else {"role": getattr(m, "role", None), "content": getattr(m, "content", None)}
            for m in messages or []]


def _blocks(messages, kind) -> list:
    out = []
    for m in messages or []:
        c = m.get("content")
        if isinstance(c, list):
            out += [b for b in c if isinstance(b, dict) and b.get("type") == kind]
    return out


def _tool_results(messages) -> list:
    return _blocks(messages, "tool_result")


def _tool_use_names(messages) -> list:
    return [b.get("name") for b in _blocks(messages, "tool_use")]


def _scripted(calls, seen: list):
    """Planner step i emits ``calls[i]`` as one tool call, ``(name, input)``;
    past the end of ``calls`` it answers in text."""
    from app.ai.llm.types import (
        MessageStopEvent, TextDeltaEvent, ToolUseCompleteEvent, ToolUseStartEvent, UsageEvent,
    )

    async def stream(self, *, model_id=None, messages, system=None, tools=None, **kwargs):
        dumped = json.loads(json.dumps(_as_dicts(messages), default=str))
        step = len(seen)
        seen.append({"messages": dumped, "step": step})
        if step < len(calls) and len(seen) <= MAX_STEPS:
            name, args = calls[step]
            tid = f"tu_{uuid.uuid4().hex[:8]}"
            events = [ToolUseStartEvent(id=tid, name=name),
                      ToolUseCompleteEvent(id=tid, name=name, input=args),
                      MessageStopEvent(stop_reason="tool_use", raw_stop_reason="tool_use")]
        else:
            events = [TextDeltaEvent(text="Done."), MessageStopEvent(stop_reason="end_turn", raw_stop_reason="end_turn")]
        for e in events + [UsageEvent(input_tokens=100, output_tokens=20)]:
            yield e

    return stream


async def _plain_text_stream(self, prompt, **kwargs):
    yield "Title"


def _plain_text(self, prompt, *args, **kwargs):
    return "ok"


@pytest.fixture
def member(monkeypatch, create_user, login_user, whoami, create_llm_provider_and_models, create_report):
    monkeypatch.setenv("OPENAI_API_KEY_TEST", "dummy-local-provider-boundary")
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    create_llm_provider_and_models(token, org_id)
    report = create_report(title=f"Guards {uuid.uuid4().hex[:6]}", user_token=token, org_id=org_id, data_sources=[])
    return {"token": token, "org_id": org_id, "report": report, "h": _h(token, org_id)}


def _run(test_client, member, monkeypatch, calls, prompt="Look this up."):
    from app.ai.llm.llm import LLM

    seen: list = []
    monkeypatch.setattr(LLM, "inference_stream_v2", _scripted(calls, seen))
    monkeypatch.setattr(LLM, "inference_stream", _plain_text_stream)
    monkeypatch.setattr(LLM, "inference", _plain_text)
    rid = member["report"]["id"]
    r = test_client.post(f"/api/reports/{rid}/completions", params={"background": False}, headers=member["h"],
                         json={"prompt": {"content": prompt, "mentions": [{}]}})
    assert r.status_code == 200, r.text
    return seen


async def _executions(report_id: str) -> list:
    # Read-only check of the persisted rows: which calls actually ran and how
    # they ended is not exposed by any API in this form.
    from sqlalchemy import select
    from app.dependencies import async_session_maker
    from app.models.agent_execution import AgentExecution
    from app.models.tool_execution import ToolExecution

    async with async_session_maker() as db:
        rows = (await db.execute(
            select(ToolExecution.tool_name, ToolExecution.success, ToolExecution.created_at)
            .join(AgentExecution, AgentExecution.id == ToolExecution.agent_execution_id)
            .where(AgentExecution.report_id == report_id)
            .order_by(ToolExecution.created_at)
        )).all()
    return [(name, bool(ok)) for name, ok, _ in rows]


def _last_result_text(seen) -> str:
    results = _tool_results(seen[-1]["messages"])
    return json.dumps(results[-1], ensure_ascii=False) if results else ""


# ── Loop guard ──────────────────────────────────────────────────────────────

def test_a_call_repeated_under_new_titles_is_refused_then_the_turn_ends(test_client, member, monkeypatch):
    # Only whitespace differs between the queries: a query's case is data, not
    # prose, so a differently cased query would count as a new call.
    query = f"churn {uuid.uuid4().hex[:4]}"
    calls = [("search_memory", {"query": q, "title": f"Looking up ({i})"})
             for i, q in enumerate([query, f"  {query} ", f"{query}\t", query, query, query])]
    seen = _run(test_client, member, monkeypatch, calls)

    runs = [ok for name, ok in asyncio.run(_executions(member["report"]["id"])) if name == "search_memory"]
    # Two executions; the third equivalent call was refused, not run.
    assert runs.count(True) == 2, runs
    # The model saw the refusal, and the turn ended on the next repeat — the
    # model was not asked for another step after that.
    steps = [s["step"] for s in seen]
    assert max(steps) == 3, steps
    assert "repeated_call_refused" in _last_result_text(seen)


def test_distinct_calls_all_run_however_many_there_are(test_client, member, monkeypatch):
    calls = [("search_memory", {"query": f"topic {i}", "title": "Looking up"}) for i in range(5)]
    seen = _run(test_client, member, monkeypatch, calls)

    runs = [ok for name, ok in asyncio.run(_executions(member["report"]["id"])) if name == "search_memory"]
    assert runs == [True] * 5, runs
    assert "repeated_call_refused" not in json.dumps(_tool_results(seen[-1]["messages"]), ensure_ascii=False)


# ── Tool-name repair ────────────────────────────────────────────────────────

@pytest.mark.parametrize("sent", ["functions.create_memory", "Create_Memory", "create_memory<|channel|>commentary"])
def test_a_wrapped_tool_name_runs_as_the_tool_it_names(test_client, member, monkeypatch, sent):
    fact = f"Owns the {uuid.uuid4().hex[:6]} migration"
    seen = _run(test_client, member, monkeypatch, [(sent, {"text": fact, "tags": ["migration"], "title": "Noting it"})],
                prompt="Remember this about me.")

    entries = test_client.get("/api/users/me/memory", headers=member["h"]).json()["entries"]
    assert [e["text"] for e in entries] == [fact], entries
    assert ("create_memory", True) in asyncio.run(_executions(member["report"]["id"]))
    # The next step replays the call under the real name, never the mangled one.
    assert _tool_use_names(seen[-1]["messages"]) == ["create_memory"]


def test_a_misspelled_tool_name_is_not_guessed_and_the_refusal_names_the_tool(test_client, member, monkeypatch):
    seen = _run(test_client, member, monkeypatch, [("create_memry", {"text": "Likes tea", "tags": ["tea"], "title": "Noting"})],
                prompt="Remember this about me.")

    entries = test_client.get("/api/users/me/memory", headers=member["h"]).json()["entries"]
    assert entries == [], entries
    refusal = _last_result_text(seen)
    assert "unknown_tool" in refusal and "create_memory" in refusal, refusal


def test_a_wrapped_name_of_a_switched_off_tool_is_not_run(test_client, member, monkeypatch):
    rid = member["report"]["id"]
    r = test_client.put(f"/api/reports/{rid}", headers=member["h"], json={"tools": {"clarify": False}})
    assert r.status_code == 200, r.text
    seen = _run(test_client, member, monkeypatch,
                [("functions.clarify", {"questions": [{"text": "Which year?", "options": ["2025", "2026"]}]})])

    assert not any(name == "clarify" for name, _ in asyncio.run(_executions(rid)))
    refusal = _last_result_text(seen)
    assert "unknown_tool" in refusal, refusal
