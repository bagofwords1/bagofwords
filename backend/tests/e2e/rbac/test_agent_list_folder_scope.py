"""Agent Lists in a report scoped to agent folders.

Contract: a report's list scope is every agent its runs can use: the agents
attached to it, plus the agents in its folder branches (subfolders included)
that the user can see. For that scope:
- the run is offered one ``submit_<list>`` tool per list it may write to, and
  the ``submit_list`` gateway accepts exactly those lists;
- lists on agents outside the folder are neither offered nor accepted;
- a user who cannot see the folder gets no list tools from it, and the
  usual submit rule still applies inside it (MANAGE on the agent, or VIEW
  when the list allows viewer submissions).

Folder agents are never stored as report attachments, so before the fix a
folder-only report had no list tools and the gateway refused every list.

Only the LLM boundary is scripted; routes, the agent loop, list registration
and the submit gateway run real.

Run: cd backend && uv run pytest tests/e2e/rbac/test_agent_list_folder_scope.py -q --db=sqlite
"""
from __future__ import annotations

import asyncio
import os
import uuid

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

pytestmark = pytest.mark.e2e


def _h(actor, org_id):
    return {"Authorization": f"Bearer {actor['token']}", "X-Organization-Id": str(org_id)}


def _schema(name):
    return {"name": name, "description": f"{name} records", "key_field": "counterparty", "fields": [
        {"name": "counterparty", "type": "string", "required": True},
        {"name": "annual_value", "type": "number"},
    ]}


def _env(v):
    return {"value": v, "status": "found", "evidence": [], "note": None}


def _record(cp):
    return {"row_id": None, "fields": {"counterparty": _env(cp), "annual_value": _env(1000)}}


def _run_async(fn):
    url = (os.environ["TEST_DATABASE_URL"]
           .replace("sqlite://", "sqlite+aiosqlite://", 1)
           .replace("postgresql://", "postgresql+asyncpg://", 1))

    async def _go():
        engine = create_async_engine(url)
        try:
            maker = async_sessionmaker(engine, expire_on_commit=False)
            async with maker() as db:
                return await fn(db, maker)
        finally:
            await engine.dispose()
    return asyncio.run(_go())


def _load(db, world, actor, report_id):
    from app.models.organization import Organization
    from app.models.report import Report
    from app.models.user import User

    async def _get():
        return (await db.get(Report, report_id), await db.get(User, world[actor]["user_id"]),
                await db.get(Organization, world["org_id"]))
    return _get()


def build(world, actor, report_id):
    """The tools a run of ``report_id`` by ``actor`` is offered: {tool name: list id}."""
    from app.ai.tools.list_tool_registry import build_list_tools

    async def _fn(db, maker):
        report, user, org = await _load(db, world, actor, report_id)
        _, routing = await build_list_tools(db, report, user, org)
        return {name: r["list_id"] for name, r in routing.items()}
    return _run_async(_fn)


def submit(world, actor, report_id, list_id, cp):
    """Call the submit_list gateway exactly as AgentV2 does after rewriting submit_<list>."""
    from app.ai.tools.implementations.submit_list import SubmitListTool

    async def _fn(db, maker):
        report, user, org = await _load(db, world, actor, report_id)
        ctx = {"db": db, "session_maker": maker, "report": report, "user": user, "organization": org,
               "tool_call_id": str(uuid.uuid4()), "platform_context": None}
        events = [e async for e in SubmitListTool().run_stream({"list_id": list_id, "records": [_record(cp)]}, ctx)]
        return [e for e in events if e.type == "tool.end"][-1].payload["output"]
    return _run_async(_fn)


@pytest.fixture
def world(test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source):
    admin = bootstrap_admin("admin")
    org_id = admin["org_id"]
    world = {"org_id": org_id, "admin": admin}

    def api(method, path, body=None, actor=admin):
        r = test_client.request(method, "/api/" + path, json=body, headers=_h(actor, org_id))
        assert r.is_success, f"{method} {path}: {r.status_code} {r.text}"
        return r.json()

    def agent(name, folder=None):
        ds = sqlite_data_source(name=f"{name} {uuid.uuid4().hex[:4]}", user_token=admin["token"], org_id=org_id)
        if folder:
            api("PUT", f"folders/items/agent/{ds['id']}/placement", {"parent_id": folder})
        return ds["id"]

    def new_list(agent_id, name, **extra):
        return api("POST", f"data_sources/{agent_id}/lists", {**_schema(name), **extra})["id"]

    legal = api("POST", "folders", {"name": f"Legal {uuid.uuid4().hex[:4]}"})["id"]
    emea = api("POST", "folders", {"name": f"EMEA {uuid.uuid4().hex[:4]}", "parent_id": legal})["id"]
    other = api("POST", "folders", {"name": f"Finance {uuid.uuid4().hex[:4]}"})["id"]

    world["in_folder"] = new_list(agent("Contracts", legal), "Contracts")
    world["in_subfolder"] = new_list(agent("Leases", emea), "Leases", allow_viewer_submissions=True)
    world["other_folder"] = new_list(agent("Invoices", other), "Invoices")
    world["unfiled"] = new_list(agent("Loose"), "Loose")

    world["member"] = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
    world["outsider"] = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
    for who in ("member", "outsider"):
        api("PUT", f"folders/{legal}/share",
            {"principal_type": "user", "principal_id": world[who]["user_id"], "role": "Viewer"})

    for actor in ("admin", "member", "outsider"):
        world[f"report_{actor}"] = api("POST", "reports", {"title": "Folder chat", "agent_folder_ids": [legal]},
                                       actor=world[actor])["id"]
    # The outsider's access to the folder is revoked after their chat exists.
    api("PUT", f"folders/{legal}/share",
        {"principal_type": "user", "principal_id": world["outsider"]["user_id"], "role": None})
    world["api"] = api
    return world


def test_folder_scoped_report_offers_and_accepts_every_list_in_the_branch(world):
    rid = world["report_admin"]
    offered = build(world, "admin", rid)
    assert set(offered.values()) == {world["in_folder"], world["in_subfolder"]}, offered
    assert all(name.startswith("submit_") for name in offered)

    for list_id in (world["in_folder"], world["in_subfolder"]):
        out = submit(world, "admin", rid, list_id, f"Acme {uuid.uuid4().hex[:4]}")
        assert out["success"] is True, out


@pytest.mark.parametrize("outside", ["other_folder", "unfiled"])
def test_lists_outside_the_folder_are_neither_offered_nor_accepted(world, outside):
    rid = world["report_admin"]
    assert world[outside] not in build(world, "admin", rid).values()
    out = submit(world, "admin", rid, world[outside], "Acme")
    assert out["success"] is False, out


def test_folder_viewer_gets_only_the_lists_open_to_viewers(world):
    rid = world["report_member"]
    # Viewer on the folder: VIEW on its agents, so only the opt-in list is writable.
    assert set(build(world, "member", rid).values()) == {world["in_subfolder"]}
    assert submit(world, "member", rid, world["in_subfolder"], "Acme")["success"] is True
    assert submit(world, "member", rid, world["in_folder"], "Acme")["success"] is False


def test_user_who_lost_access_to_the_folder_gets_no_list_tools(world):
    rid = world["report_outsider"]
    assert build(world, "outsider", rid) == {}
    assert submit(world, "outsider", rid, world["in_subfolder"], "Acme")["success"] is False


# ── Full agent loop: the planner is offered the tool and the row lands ─────

def _scripted(calls):
    from app.ai.llm.types import (
        MessageStopEvent,
        TextDeltaEvent,
        ToolUseCompleteEvent,
        ToolUseStartEvent,
        UsageEvent,
    )

    def _end(reason):
        return [MessageStopEvent(stop_reason=reason, raw_stop_reason=reason), UsageEvent(input_tokens=100, output_tokens=20)]

    async def scripted(self, *, model_id=None, messages, system=None, tools=None, **kwargs):
        names = sorted({getattr(t, "name", None) or (t.get("name") if isinstance(t, dict) else None)
                        for t in (tools or [])} - {None})
        calls.append(names)
        tool = next((n for n in names if n.startswith("submit_contracts")), None)
        if tool and len(calls) == 1:
            tid = f"tu_{uuid.uuid4().hex[:8]}"
            events = [ToolUseStartEvent(id=tid, name=tool),
                      ToolUseCompleteEvent(id=tid, name=tool, input={"records": [_record("Globex")]})] + _end("tool_use")
        else:
            events = [TextDeltaEvent(text="Saved.")] + _end("end_turn")
        for e in events:
            yield e
    return scripted


def test_agent_run_in_a_folder_only_report_saves_rows_through_the_list_tool(
        test_client, world, create_llm_provider_and_models, monkeypatch):
    from app.ai.llm.llm import LLM

    monkeypatch.setenv("OPENAI_API_KEY_TEST", "dummy-local-provider-boundary")
    create_llm_provider_and_models(user_token=world["admin"]["token"], org_id=world["org_id"])
    calls: list = []
    monkeypatch.setattr(LLM, "inference_stream_v2", _scripted(calls))

    async def _title(self, prompt, **kw):
        yield "Folder chat"
    monkeypatch.setattr(LLM, "inference_stream", _title)
    monkeypatch.setattr(LLM, "inference", lambda self, prompt, *a, **kw: "ok")

    rid = world["report_admin"]
    r = test_client.post(f"/api/reports/{rid}/completions", params={"background": False},
                         headers=_h(world["admin"], world["org_id"]),
                         json={"prompt": {"content": "Save the Globex contract.", "widget_id": None,
                                          "step_id": None, "mentions": [{}]}})
    assert r.status_code == 200, r.text
    assert calls and any(n.startswith("submit_contracts") for n in calls[0]), calls[:1]

    rows = _rows_for(world, world["in_folder"])
    assert [row["key_value"] for row in rows] == ["globex"], rows
    assert rows[0]["report_id"] == rid


def _rows_for(world, list_id):
    from sqlalchemy import select

    from app.models.agent_list import AgentList

    async def _fn(db, maker):
        return str((await db.execute(select(AgentList.data_source_id).where(AgentList.id == list_id))).scalar_one())
    agent_id = _run_async(_fn)
    return world["api"]("GET", f"data_sources/{agent_id}/lists/{list_id}/rows")["rows"]
