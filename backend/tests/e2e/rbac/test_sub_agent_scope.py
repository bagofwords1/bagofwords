"""Sub-agent scope: what a delegated child may reach (docs/feedback-loops/sub-agent-scope.md).

The contract a parent relies on when it narrows a child with
``delegate(agent_ids=...)`` or ``delegate(folders=...)``:

  * the child runs on exactly the agents it was given — an agent outside that
    set is never shown to it and cannot be queried by it;
  * the narrowing works whatever the report's own scope is: Auto (nothing
    pinned), a manual selection, or a folder;
  * a folder delegation covers that folder's whole visible subtree, and the
    child's folder knowledge (rules) comes from that folder, not the report's;
  * nothing widens the parent's scope: a folder or agent outside it is refused.

Only the LLM boundary is scripted. Routes, services, the agent loop, the wave
launcher and the child's own run are real.

Run: cd backend && uv run pytest tests/e2e/rbac/test_sub_agent_scope.py -q --db=sqlite
"""
from __future__ import annotations

import asyncio
import json
import uuid

import pytest

from tests.e2e.test_sub_agents import (  # noqa: F401  (shared fixture + helpers)
    _all_text,
    _plain_text,
    _plain_text_stream,
    _sub_agents,
    _tool_result_count,
    _wait_for,
    live_client,
)


def _script(delegate_args: list, child_prompts: list, child_probe: list | None = None, child_tools: set | None = None):
    """Parent: one delegate per entry of ``delegate_args``, then one line.
    Child: runs each tool call in ``child_probe`` (one per step), recording
    everything it was shown each step, then finishes."""
    from app.ai.llm.types import (
        MessageStopEvent, TextDeltaEvent, ToolUseCompleteEvent, ToolUseStartEvent, UsageEvent,
    )

    def _tool(name, args):
        tid = f"tu_{uuid.uuid4().hex[:8]}"
        return [ToolUseStartEvent(id=tid, name=name), ToolUseCompleteEvent(id=tid, name=name, input=args)]

    def _end(reason="end_turn"):
        return [MessageStopEvent(stop_reason=reason, raw_stop_reason=reason), UsageEvent(input_tokens=50, output_tokens=10)]

    async def scripted(self, *, model_id=None, messages, system=None, tools=None, **kwargs):
        sys_text = system or ""
        text = _all_text(messages)
        names = {getattr(t, "name", None) or (t.get("name") if isinstance(t, dict) else None) for t in (tools or [])}
        events = []
        if not names and "generate_df" in sys_text + text:  # create_data's coder
            events = [TextDeltaEvent(text="```python\ndef generate_df(ds_clients, excel_files):\n"
                                          "    import pandas as pd\n    return pd.DataFrame({'n': [3]})\n```")] + _end()
        elif "Mode: Sub-agent" in sys_text:
            child_prompts.append(sys_text + "\n" + text)
            if child_tools is not None:
                child_tools.update(names)
            step = _tool_result_count(messages)
            if child_probe and step < len(child_probe):
                name, args = child_probe[step]
                if callable(args):
                    args = args(text)
                events += _tool(name, args) + _end("tool_use")
                for e in events:
                    yield e
                return
            events += _tool("finish_subtask", {
                "outcome": "done", "confidence": 0.9, "summary": "Checked the agents I was given.",
                "findings": [], "ruled_out": [], "evidence": [], "caveats": [], "unknown": None,
            }) + _end("tool_use")
        elif "<sub_agent_results" in text:
            events += [TextDeltaEvent(text="Done.")] + _end()
        elif "delegate" in names and _tool_result_count(messages) == 0:
            for i, args in enumerate(delegate_args):
                events += _tool("delegate", {
                    "goal": "Count the rows of the main table of each agent you have.",
                    "title": f"Scope check {i + 1}", **args,
                })
            events += _end("tool_use")
        else:
            events += [TextDeltaEvent(text="Started.")] + _end()
        for e in events:
            yield e

    return scripted


@pytest.fixture
def scope_env(live_client, bootstrap_admin, sqlite_data_source, bulk_update_tables, create_llm_provider_and_models, monkeypatch):
    """An org with a three-level folder tree and one agent per level:

        Root/            → agent_root
          Mid/           → agent_mid
            Leaf/        → agent_leaf
          Side/          → agent_side
        (no folder)      → agent_loose

    Each folder carries one published rule whose text names the folder.
    """
    monkeypatch.setenv("OPENAI_API_KEY_TEST", "dummy-local-provider-boundary")
    admin = bootstrap_admin("scope")
    org = admin["org_id"]
    headers = {"Authorization": "Bearer " + admin["token"], "X-Organization-Id": str(org)}
    create_llm_provider_and_models(user_token=admin["token"], org_id=org)
    tag = uuid.uuid4().hex[:6]

    def api(method, path, body=None):
        r = live_client.request(method, "/api/" + path, json=body, headers=headers)
        assert r.is_success, (path, r.status_code, r.text)
        return r.json()

    root = api("POST", "folders", {"name": f"Root{tag}"})["id"]
    mid = api("POST", "folders", {"name": "Mid", "parent_id": root})["id"]
    leaf = api("POST", "folders", {"name": "Leaf", "parent_id": mid})["id"]
    side = api("POST", "folders", {"name": "Side", "parent_id": root})["id"]
    folders = {"root": root, "mid": mid, "leaf": leaf, "side": side}
    agents = {}
    for key, fid in [("root", root), ("mid", mid), ("leaf", leaf), ("side", side), ("loose", None)]:
        ds = sqlite_data_source(name=f"agent_{key}_{tag}", user_token=admin["token"], org_id=org)
        # Active tables, so an agent in the run renders in the child's context
        # whether it gets the full schema or a roster line.
        api("GET", f"data_sources/{ds['id']}/refresh_schema")  # PostgreSQL indexes a new agent in the background
        bulk_update_tables(data_source_id=ds["id"], action="activate", user_token=admin["token"], org_id=org)
        if fid:
            api("PUT", f"folders/items/agent/{ds['id']}/placement", {"parent_id": fid})
        agents[key] = {"id": ds["id"], "name": ds["name"]}
    rules = {}
    for key, fid in folders.items():
        rules[key] = f"RULE_{key.upper()}_{tag}"
        api("POST", f"folders/{fid}/knowledge/instructions",
            {"title": f"{key} rule", "text": f"Always mention {rules[key]} when answering."})
    return {"api": api, "headers": headers, "org": org, "folders": folders, "agents": agents,
            "rules": rules, "tag": tag, "client": live_client}


def _make_report(env, mode: str):
    a = env["agents"]
    if mode == "auto":
        body = {"title": "auto", "data_sources": []}
    elif mode == "manual":
        body = {"title": "manual", "data_sources": [a[k]["id"] for k in ("root", "mid", "leaf", "side", "loose")]}
    else:
        body = {"title": "folder", "agent_folder_id": env["folders"]["root"]}
    return env["api"]("POST", "reports", body)["id"]


def _run_wave(env, monkeypatch, report_id, delegate_args, child_probe=None, child_tools=None):
    from app.ai.llm.llm import LLM
    child_prompts: list = []
    monkeypatch.setattr(LLM, "inference_stream_v2", _script(delegate_args, child_prompts, child_probe, child_tools))
    monkeypatch.setattr(LLM, "inference_stream", _plain_text_stream)
    monkeypatch.setattr(LLM, "inference", _plain_text)
    client, headers = env["client"], env["headers"]
    r = client.post(f"/api/reports/{report_id}/completions", headers=headers, params={"background": False},
                    json={"prompt": {"content": "Check each part separately.", "widget_id": None,
                                     "step_id": None, "mentions": [{}]}})
    assert r.status_code == 200, r.text
    data = _wait_for(
        lambda: (lambda d: d if d["waves"] and d["waves"][-1]["status"] in ("done", "timed_out", "stopped") else None)(
            _sub_agents(client, report_id, headers)),
        timeout_s=180, what="wave to fan in")
    return data["waves"][-1], child_prompts


def _delegate_outputs(report_id):
    """The parent's delegate receipts, as the model saw them."""
    from sqlalchemy import select
    from app.dependencies import async_session_maker
    from app.models.tool_execution import ToolExecution
    from app.models.agent_execution import AgentExecution

    async def go():
        async with async_session_maker() as db:
            rows = (await db.execute(
                select(ToolExecution).join(AgentExecution, AgentExecution.id == ToolExecution.agent_execution_id)
                .where(AgentExecution.report_id == report_id, ToolExecution.tool_name == "delegate")
            )).scalars().all()
            return [r.result_json or {} for r in rows]
    return asyncio.run(go())


def _child_runs(report_id):
    from sqlalchemy import select
    from app.dependencies import async_session_maker
    from app.models.agent_execution import AgentExecution

    async def go():
        async with async_session_maker() as db:
            rows = (await db.execute(select(AgentExecution).where(
                AgentExecution.report_id == report_id,
                AgentExecution.parent_agent_execution_id.is_not(None)))).scalars().all()
            return [{"focus_end": r.focus_end_ids, "private": bool(r.content_private), "status": r.status} for r in rows]
    return asyncio.run(go())


def _seen(prompt: str, env) -> set:
    return {k for k, a in env["agents"].items() if a["name"] in prompt}


# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.e2e
@pytest.mark.parametrize("mode", ["auto", "manual", "folder"])
def test_child_runs_on_exactly_the_agents_it_was_given(scope_env, monkeypatch, mode):
    """agent_ids narrows the child to those agents — on every kind of report.
    The others are not in the child's context at all, not even as a roster line."""
    env = scope_env
    rid = _make_report(env, mode)
    want = {"leaf", "side"}
    wave, prompts = _run_wave(env, monkeypatch, rid, [{"agent_ids": [env["agents"][k]["id"] for k in sorted(want)]}])
    assert wave["total"] == 1, wave
    run = wave["sub_agents"][0]
    assert run["status"] == "finished", run
    assert prompts, "the child never planned"
    assert set().union(*(_seen(p, env) for p in prompts)) == want
    # It follows the rules of the folders its agents live in and of the folder
    # the user picked for the conversation, like its parent - and no others.
    shown = "\n".join(prompts)
    assert env["rules"]["leaf"] in shown and env["rules"]["side"] in shown
    assert (env["rules"]["root"] in shown) == (mode == "folder")
    assert env["rules"]["mid"] not in shown


@pytest.mark.e2e
@pytest.mark.parametrize("mode", ["auto", "folder"])
def test_folder_delegation_covers_the_visible_subtree(scope_env, monkeypatch, mode):
    """folders=[Mid] gives the child every agent under Mid, grandchild folders
    included, and nothing else; its folder rules are Mid's branch, not the
    report's (Side's rule never reaches it). The folder can be named by id or
    by the path the roster shows."""
    env = scope_env
    rid = _make_report(env, mode)
    by_path = f"Root{env['tag']} / Mid"
    wave, prompts = _run_wave(env, monkeypatch, rid, [{"folders": [env["folders"]["mid"]]}, {"folders": [by_path]}])
    assert wave["total"] == 2, wave
    assert all(r["status"] == "finished" for r in wave["sub_agents"]), wave
    assert len(prompts) >= 2
    for p in prompts:
        assert _seen(p, env) == {"mid", "leaf"}
        assert env["rules"]["side"] not in p
        assert env["rules"]["mid"] in p
        assert (env["rules"]["root"] in p) == (mode == "folder")


@pytest.mark.e2e
def test_a_child_outside_every_folder_keeps_the_picked_folders_rules(scope_env, monkeypatch):
    """An agent pinned beside the picked folder lives in no folder of its own;
    the conversation's folder rules still reach the child that gets it."""
    env = scope_env
    loose = env["agents"]["loose"]["id"]
    rid = env["api"]("POST", "reports", {
        "title": "pinned", "agent_folder_id": env["folders"]["mid"], "data_sources": [loose]})["id"]
    wave, prompts = _run_wave(env, monkeypatch, rid, [{"agent_ids": [loose]}])
    assert wave["sub_agents"][0]["status"] == "finished", wave
    shown = "\n".join(prompts)
    assert _seen(shown, env) == {"loose"}
    assert env["rules"]["mid"] in shown and env["rules"]["root"] not in shown


@pytest.mark.e2e
def test_what_a_child_uses_is_not_the_conversations_focus(scope_env, monkeypatch):
    """A child queries its agent, in a conversation with several folders.
    Its run is saved without errors and the chat keeps its own focus."""
    env = scope_env
    rid = env["api"]("POST", "reports", {"title": "two folders", "agent_folder_ids": [
        env["folders"]["leaf"], env["folders"]["side"]]})["id"]
    leaf, side = env["agents"]["leaf"]["id"], env["agents"]["side"]["id"]

    def query(shown):
        mine = leaf if env["agents"]["leaf"]["name"] in shown else side
        return {"title": "Albums", "user_prompt": "count albums", "interpreted_prompt": "count albums",
                "tables_by_source": [{"data_source_id": mine, "tables": ["Album"]}]}

    wave, prompts = _run_wave(env, monkeypatch, rid, [{"agent_ids": [leaf]}, {"agent_ids": [side]}],
                              child_probe=[("create_data", query)])
    assert [c["status"] for c in wave["sub_agents"]] == ["finished"] * 2, wave
    assert not env["api"]("GET", f"reports/{rid}")["focused_data_source_ids"]
    runs = _child_runs(rid)
    assert [(sorted(r["focus_end"] or []), r["private"]) for r in runs] in (
        [([leaf], False), ([side], False)], [([side], False), ([leaf], False)]), runs


@pytest.mark.e2e
def test_delegation_never_widens_the_parent_scope(scope_env, monkeypatch):
    """On a report scoped to Mid, a folder or agent outside Mid is refused by
    name and no child starts with it; one in scope still starts."""
    env = scope_env
    rid = env["api"]("POST", "reports", {"title": "mid", "agent_folder_id": env["folders"]["mid"]})["id"]
    wave, prompts = _run_wave(env, monkeypatch, rid, [
        {"folders": [env["folders"]["side"]]},
        {"agent_ids": [env["agents"]["loose"]["id"]]},
        {"folders": [env["folders"]["leaf"]]},
    ])
    outs = _delegate_outputs(rid)
    refused = [o for o in outs if (o.get("status") == "refused")]
    assert len(refused) == 2, json.dumps(outs, default=str)[:2000]
    assert wave["total"] == 1, wave
    assert prompts and all(_seen(p, env) == {"leaf"} for p in prompts)


@pytest.mark.e2e
@pytest.mark.parametrize("mode", ["auto", "manual", "folder"])
def test_child_cannot_discover_agents_outside_its_scope(scope_env, monkeypatch, mode):
    """A narrowed child that goes looking — search_agents by keyword, then a
    folder-directory browse — still finds only its own agents."""
    env = scope_env
    rid = _make_report(env, mode)
    probe = [("search_agents", {"query": ["agent", env["tag"]]}),
             ("search_agents", {"directory": True, "path_glob": "**"})]
    wave, prompts = _run_wave(env, monkeypatch, rid, [{"agent_ids": [env["agents"]["leaf"]["id"]]}], child_probe=probe)
    assert wave["sub_agents"][0]["status"] == "finished", wave
    assert len(prompts) >= 3, "the child did not run its probes"
    assert set().union(*(_seen(p, env) for p in prompts)) == {"leaf"}


@pytest.mark.e2e
@pytest.mark.parametrize("mode", ["auto", "manual", "folder"])
def test_child_reads_its_own_skills_and_no_others(scope_env, monkeypatch, mode):
    """A child is offered read_instruction / search_instructions and gets the
    full text of a skill on its agent, one limited to chat mode included. A
    skill of an agent it was not given stays out of reach, by id and by search."""
    env = scope_env
    skills = {}
    for key in ("leaf", "side"):
        skills[key] = env["api"]("POST", "instructions", {
            "title": f"{key} playbook {env['tag']}", "description": "How orders are checked.",
            "text": f"Step one. BODY_{key.upper()}_{env['tag']}", "kind": "skill", "status": "published",
            "load_mode": "intelligent", "applicable_modes": ["chat"],
            "data_source_ids": [env["agents"][key]["id"]],
        })["id"]
    rid = _make_report(env, mode)
    probe = [("read_instruction", {"id": skills["leaf"][:8]}),
             ("read_instruction", {"id": skills["side"][:8]}),
             ("search_instructions", {"query": ["playbook"]})]
    tools: set = set()
    wave, prompts = _run_wave(env, monkeypatch, rid, [{"agent_ids": [env["agents"]["leaf"]["id"]]}],
                              child_probe=probe, child_tools=tools)
    assert wave["sub_agents"][0]["status"] == "finished", wave
    assert {"read_instruction", "search_instructions"} <= tools
    assert len(prompts) >= 4, "the child did not run its probes"
    # Listed by id only until it is read.
    assert skills["leaf"][:8] in prompts[0]
    assert f"BODY_LEAF_{env['tag']}" not in prompts[0]
    assert f"BODY_LEAF_{env['tag']}" in prompts[1]
    shown = "\n".join(prompts)
    assert f"BODY_SIDE_{env['tag']}" not in shown
    assert f"side playbook {env['tag']}" not in shown
