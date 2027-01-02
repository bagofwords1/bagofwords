"""Finding and loading agents puts each agent's schema in context once.

Contract (folder-scoped report, so nothing is pre-loaded):
  * search_agents returns a list — the matching agents with the tables/columns
    that matched — and never an agent's schema;
  * an agent loaded with set_report_agents has its schema in the next request
    exactly once, and the run-start context (the first message) is unchanged
    by the load, so the cached prompt prefix survives it;
  * an agent that was never loaded never has its schema in any request;
  * a search whose only match is by name/description loads that agent;
  * set_report_agents mode=add keeps the agents already loaded, mode=replace
    keeps only the given ones;
  * both tools also run when the model sends their list as JSON text or as one
    plain string, and still refuse a value of the wrong type.

The LLM is the stubbed boundary (a scripted planner); routes, services, the
agent loop, the tools and the SQLite data sources run real.
"""
from __future__ import annotations

import json
import sqlite3
import uuid

import pytest

pytestmark = pytest.mark.e2e


class _Planner:
    """Scripted planner: replays queued tool calls, one per request, then answers.
    Records every request's messages as plain text, in order."""

    def __init__(self):
        self.requests: list[list[str]] = []
        self.queue: list = []

    def stream(self):
        from app.ai.llm.types import (
            MessageStopEvent, TextDeltaEvent, ToolUseCompleteEvent, ToolUseStartEvent, UsageEvent,
        )
        planner = self

        def _text(block):
            if not isinstance(block, dict):
                return str(block)
            if block.get("type") == "text":
                return block.get("text") or ""
            if block.get("type") == "tool_result":
                return json.dumps(block.get("content"))
            return ""

        async def scripted(self, *, model_id=None, messages, system=None, tools=None, **kwargs):
            texts = []
            for m in messages or []:
                content = m.get("content") if isinstance(m, dict) else getattr(m, "content", None)
                texts.append(content if isinstance(content, str) else "\n".join(_text(b) for b in content or []))
            planner.requests.append(texts)
            if planner.queue:
                step = planner.queue.pop(0)
                name, args = step() if callable(step) else step
                tid = f"tu_{uuid.uuid4().hex[:8]}"
                events = [ToolUseStartEvent(id=tid, name=name), ToolUseCompleteEvent(id=tid, name=name, input=args),
                          MessageStopEvent(stop_reason="tool_use", raw_stop_reason="tool_use")]
            else:
                events = [TextDeltaEvent(text="Done."), MessageStopEvent(stop_reason="end_turn", raw_stop_reason="end_turn")]
            for e in events + [UsageEvent(input_tokens=10, output_tokens=5)]:
                yield e

        return scripted


@pytest.fixture
def planner(monkeypatch):
    from app.ai.llm.llm import LLM

    p = _Planner()

    async def _stream(self, prompt, **kwargs):
        yield "ok"

    monkeypatch.setattr(LLM, "inference_stream_v2", p.stream())
    monkeypatch.setattr(LLM, "inference_stream", _stream)
    monkeypatch.setattr(LLM, "inference", lambda self, prompt, *a, **k: "[]")
    return p


# Each agent: (description, {table: [columns]}). Every agent shares the generic
# columns; each has columns no other agent has (its "fingerprint").
_GENERIC = ["id", "created_at", "region"]


def _agents(tag):
    return {
        f"Attribution {tag}": ("Multi-touch attribution and channel credit.",
                               {"cac_by_channel": _GENERIC + ["channel", "acquisition_cost", "payback_months_fp"]}),
        f"Paid Search {tag}": ("Search campaigns and keyword spend.",
                               {"keyword_stats": _GENERIC + ["keyword", "cpc", "quality_score_fp"]}),
        f"Web Visits {tag}": ("Website sessions and pageviews.",
                              {"sessions": _GENERIC + ["landing_page", "bounce_flag_fp"]}),
    }


@pytest.fixture
def folder_org(test_client, bootstrap_admin, create_llm_provider_and_models, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY_TEST", "dummy-local-provider-boundary")
    admin = bootstrap_admin("agentload")
    token, org_id = admin["token"], admin["org_id"]
    create_llm_provider_and_models(user_token=token, org_id=org_id)
    h = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    tag = uuid.uuid4().hex[:6]
    folder = test_client.post("/api/folders/ensure", headers=h,
                              json={"parent_id": None, "path_segments": [f"Growth {tag}", "Analytics"]})
    assert folder.status_code == 200, folder.text
    folder_id = folder.json()["id"]
    ids = {}
    for name, (desc, tables) in _agents(tag).items():
        path = tmp_path / f"{uuid.uuid4().hex}.db"
        con = sqlite3.connect(path)
        for t, cols in tables.items():
            con.execute(f"CREATE TABLE {t} ({', '.join(c + ' TEXT' for c in cols)})")
        con.commit()
        con.close()
        r = test_client.post("/api/data_sources", headers=h, json={
            "name": name, "description": desc, "type": "sqlite", "config": {"database": str(path)},
            "credentials": {}, "folder_id": folder_id, "is_public": True,
            "generate_summary": False, "generate_conversation_starters": False, "generate_ai_rules": False,
        })
        assert r.status_code == 200, r.text
        ds_id = r.json()["id"]
        assert test_client.get(f"/api/data_sources/{ds_id}/refresh_schema", headers=h).status_code == 200
        act = test_client.put(f"/api/data_sources/{ds_id}/update_tables_status", headers=h,
                              json={"activate": list(tables), "deactivate": []})
        assert act.status_code == 200, act.text
        ids[name] = ds_id
    return {"h": h, "folder_id": folder_id, "ids": ids, "tag": tag}


def _ask(test_client, org, prompt="Which channel has the highest acquisition cost?"):
    r = test_client.post("/api/reports", headers=org["h"],
                         json={"title": "load", "files": [], "data_sources": [], "agent_folder_ids": [org["folder_id"]]})
    assert r.status_code == 200, r.text
    rid = r.json()["id"]
    c = test_client.post(f"/api/reports/{rid}/completions", headers=org["h"], params={"background": False},
                         json={"prompt": {"content": prompt, "mode": "chat"}})
    assert c.status_code == 200, c.text
    return rid


def _fingerprints(tag):
    return {name: next(c for cols in tables.values() for c in cols if c.endswith("_fp"))
            for name, (_, tables) in _agents(tag).items()}


def test_search_lists_without_schema_and_a_loaded_agent_enters_context_once(test_client, folder_org, planner):
    target = f"Attribution {folder_org['tag']}"
    planner.queue = [
        # A schema-only term: matches a column, not any name or description.
        ("search_agents", {"query": ["acquisition_cost"]}),
        ("set_report_agents", {"agent_ids": [folder_org["ids"][target]]}),
    ]
    _ask(test_client, folder_org)

    assert len(planner.requests) >= 3, "search, load and a following step"
    fp = _fingerprints(folder_org["tag"])
    after_search, after_load = planner.requests[1], planner.requests[2]

    # The search result names the matching agent and why, but carries no schema.
    found = after_search[-1]
    assert folder_org["ids"][target] in found and "acquisition_cost" in found
    assert not any(v in "\n".join(after_search) for v in fp.values()), "search must not put schema in context"

    # The loaded agent's schema is in the next request exactly once.
    assert "\n".join(after_load).count(fp[target]) == 1
    # Loading did not rewrite the run-start context (cached prompt prefix).
    assert after_load[0] == after_search[0]
    # Agents never loaded never have their schema in any request.
    for name, col in fp.items():
        if name != target:
            assert all(col not in "\n".join(req) for req in planner.requests), name


def test_a_search_with_one_name_match_loads_that_agent(test_client, folder_org, planner):
    target = f"Paid Search {folder_org['tag']}"
    planner.queue = [("search_agents", {"query": [target]})]
    _ask(test_client, folder_org, prompt="Show keyword spend.")

    fp = _fingerprints(folder_org["tag"])
    assert len(planner.requests) >= 2
    assert "\n".join(planner.requests[1]).count(fp[target]) == 1
    assert all(fp[n] not in "\n".join(planner.requests[1]) for n in fp if n != target)


@pytest.mark.parametrize("mode", ["add", "replace"])
def test_set_report_agents_add_keeps_loaded_agents_and_replace_drops_them(test_client, folder_org, planner, mode):
    names = list(folder_org["ids"])
    first, second = folder_org["ids"][names[0]], folder_org["ids"][names[2]]
    planner.queue = [
        ("set_report_agents", {"agent_ids": [first]}),
        ("set_report_agents", {"agent_ids": [second], "mode": mode}),
    ]
    rid = _ask(test_client, folder_org)
    focus = test_client.get(f"/api/reports/{rid}", headers=folder_org["h"]).json()["focused_data_source_ids"]
    assert set(focus) == ({first, second} if mode == "add" else {second})


# "functions." is a wrapped tool name the loop repairs after the planner step.
@pytest.mark.parametrize("prefix", ["", "functions."], ids=["exact-name", "repaired-name"])
@pytest.mark.parametrize("encode", [lambda v: json.dumps([v]), lambda v: v], ids=["json-text", "plain-string"])
def test_a_list_sent_as_a_string_searches_and_loads(test_client, folder_org, planner, encode, prefix):
    target = f"Attribution {folder_org['tag']}"
    target_id = folder_org["ids"][target]
    planner.queue = [
        (prefix + "search_agents", {"query": encode("acquisition_cost")}),
        (prefix + "set_report_agents", {"agent_ids": encode(target_id)}),
    ]
    rid = _ask(test_client, folder_org)

    assert len(planner.requests) >= 3, "search, load and a following step"
    found = planner.requests[1][-1]
    assert target_id in found and "acquisition_cost" in found
    # The term filtered the search: the other agents are not in the result.
    assert not any(i in found for i in folder_org["ids"].values() if i != target_id)
    focus = test_client.get(f"/api/reports/{rid}", headers=folder_org["h"]).json()["focused_data_source_ids"]
    assert focus == [target_id]
    assert "\n".join(planner.requests[2]).count(_fingerprints(folder_org["tag"])[target]) == 1


def test_a_list_argument_of_the_wrong_type_is_refused(test_client, folder_org, planner):
    target_id = next(iter(folder_org["ids"].values()))
    planner.queue = [
        ("search_agents", {"query": 7}),
        ("set_report_agents", {"agent_ids": json.dumps({"id": target_id})}),
    ]
    rid = _ask(test_client, folder_org)

    assert len(planner.requests) >= 3
    for request, field in ((planner.requests[1], "query"), (planner.requests[2], "agent_ids")):
        # The request's last message also carries the per-step context.
        result = request[-1][:2000]
        assert "validation_error" in result and field in result, result
    assert not test_client.get(f"/api/reports/{rid}", headers=folder_org["h"]).json()["focused_data_source_ids"]
