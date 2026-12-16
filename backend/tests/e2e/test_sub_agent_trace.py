"""Sub-agent runs are fully readable, on demand, and nested in the trace.

Contracts (docs/design/sub-agents.md, A9 / A14):

* GET /reports/{id}/sub-agents/{sid}/transcript returns the child's whole run
  (goal prompt + reply) in the same completion shape as the report timeline:
  every block, with tool executions and their results — not the 200-char
  call summaries of the snapshot.
* The transcript is scoped by the sub-agent row: another report's id is a
  404, and a user who cannot read the report cannot read the transcript.
* Reading it does not make the child visible in the timeline.
* The console conversation trace nests each child under the turn that
  launched it (parent run + delegate tool call + a brief), counts children
  apart from turns, and ties the fan-in turn to its wave.

Same scripted LLM as test_sub_agents.py: only the LLM boundary is stubbed.

Run: cd backend && uv run pytest tests/e2e/test_sub_agent_trace.py -q --db=sqlite
"""
from __future__ import annotations

import uuid

import pytest

from tests.e2e.test_sub_agents import (  # noqa: F401  (fixtures)
    HYPOTHESES, _env, _post_completion, _sub_agents, _wait_for, live_client, scripted_llm,
)


def _finished_wave(client, rid, headers):
    data = _wait_for(
        lambda: (lambda d: d if d["waves"] and d["waves"][-1]["status"] in ("done", "timed_out", "stopped") else None)(_sub_agents(client, rid, headers)),
        timeout_s=180, what="wave to fan in",
    )
    return data["waves"][-1]


@pytest.mark.e2e
def test_transcript_returns_full_child_run_and_trace_nests_children(
    live_client, create_user, login_user, whoami, create_report, create_llm_provider_and_models,
    monkeypatch, scripted_llm,
):
    scripted_llm()
    report, headers, org_id, token = _env(create_user, login_user, whoami, create_report, create_llm_provider_and_models, monkeypatch)
    rid = report["id"]
    client = live_client
    completions = _post_completion(client, rid, "Paid orders dropped about 15% since mid-September. Why?", headers)
    parent_sys = next(c for c in completions if c["role"] == "system")
    wave = _finished_wave(client, rid, headers)
    runs = wave["sub_agents"]
    assert len(runs) == len(HYPOTHESES)

    # ── Transcript: every child, full blocks with tool results ─────────────
    for run in runs:
        r = client.get(f"/api/reports/{rid}/sub-agents/{run['sub_agent_id']}/transcript", headers=headers)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["sub_agent"]["sub_agent_id"] == run["sub_agent_id"]
        assert body["sub_agent"]["goal"]
        roles = [c["role"] for c in body["completions"]]
        assert roles == ["user", "system"], roles
        assert body["completions"][0]["prompt"]["content"]  # the goal prompt the child answered
        blocks = body["completions"][1]["completion_blocks"]
        assert blocks, body
        tool_names = [b["tool_execution"]["tool_name"] for b in blocks if b.get("tool_execution")]
        if run["exit_reason"] == "finish_call":
            assert "finish_subtask" in tool_names, tool_names
            # Full tool executions, not summaries: arguments and results are there.
            for b in blocks:
                te = b.get("tool_execution")
                if te:
                    assert te["arguments_json"] is not None and "result_json" in te, te
        else:
            # A child that only wrote prose still shows what it wrote.
            assert any(b.get("content") or (b.get("plan_decision") or {}).get("assistant") for b in blocks), blocks

    # ── Scope: wrong report → 404; unknown id → 404 ───────────────────────
    other = create_report(title="Other", user_token=token, org_id=org_id, data_sources=[])
    sid = runs[0]["sub_agent_id"]
    assert client.get(f"/api/reports/{other['id']}/sub-agents/{sid}/transcript", headers=headers).status_code == 404
    assert client.get(f"/api/reports/{rid}/sub-agents/does-not-exist/transcript", headers=headers).status_code == 404

    # ── An org member without access to this private report is refused ──
    peer_email = f"trace-peer-{uuid.uuid4().hex}@example.com"
    invite = client.post(f"/api/organizations/{org_id}/members",
                         json={"organization_id": org_id, "email": peer_email, "role": "member"}, headers=headers)
    assert invite.status_code == 200, invite.text
    peer = create_user(email=peer_email, password="test123")
    ph = {"Authorization": f"Bearer {login_user(peer['email'], peer['password'])}", "X-Organization-Id": str(org_id)}
    assert client.get(f"/api/reports/{rid}/sub-agents/{sid}/transcript", headers=ph).status_code in (403, 404)

    # ── Reading the transcript leaves the timeline as it was ──────────────
    timeline = client.get(f"/api/reports/{rid}/completions", headers=headers).json()
    timeline_ids = {c["id"] for c in (timeline.get("completions") if isinstance(timeline, dict) else timeline)}
    for run in runs:
        assert run["child_completion_id"] not in timeline_ids

    # ── Console trace: children nested under the parent, counted apart ────
    conv = client.get(f"/api/console/reports/{rid}/conversation", headers=headers)
    assert conv.status_code == 200, conv.text
    conv = conv.json()
    turns = conv["turns"]
    parent_turn = next(t for t in turns if t["completion_id"] == parent_sys["id"])
    children = [t for t in turns if t.get("parent_agent_execution_id")]
    assert len(children) == len(runs)
    assert conv["sub_agent_runs"] == len(runs)
    assert conv["total_turns"] == len(turns) - len(children)
    delegate_ids = {
        b["tool_execution"]["id"] for b in parent_turn["completion_blocks"]
        if (b.get("tool_execution") or {}).get("tool_name") == "delegate"
    }
    by_id = {r["sub_agent_id"]: r for r in runs}
    for child in children:
        assert child["parent_agent_execution_id"] == parent_turn["agent_execution_id"]
        assert child["parent_tool_execution_id"] in delegate_ids
        brief = child["sub_agent"]
        assert brief and brief["sub_agent_id"] in by_id
        assert brief["wave_id"] == wave["id"] and brief["wave_number"] == 1
        assert brief["title"] == by_id[brief["sub_agent_id"]]["title"]
        assert brief["status"] == "finished" and brief["exit_reason"]
    fan_in = [t for t in turns if t.get("trigger_source") == "sub_agent_wave"]
    assert len(fan_in) == 1 and fan_in[0]["sub_agent_wave_id"] == wave["id"]
    assert not fan_in[0].get("parent_agent_execution_id")
