"""Monitoring names the agent an MCP call went through, for a run that pinned none.

A folder chat attaches no agent, and one MCP server is often shared by several
of the folder's agents. The call itself goes through one of them
(tool_policy_service.pick_via_agent), so:
  * a call that worked credits its run with that agent;
  * a call that failed - refused by the server, or cut off by the runner's
    timeout - names it on the call, and the run shows it as tried;
  * the agent is the one the run turned to, never whichever comes first: when
    nothing says which was meant, the run is credited with none.

Real: routes, the agent loop, execute_mcp, the MCP server, DB. Scripted: the LLM.
"""
import asyncio
import uuid

import pytest

from tests.e2e.test_forced_build_turn import _Provider
from tests.e2e.test_permission_modes import _serve_content
from tests.fixtures.http import auth_headers

pytestmark = pytest.mark.e2e

WINDOW = {"start": "2000-01-01T00:00:00Z", "end": "2100-01-01T00:00:00Z", "limit": 100}


@pytest.fixture(scope="module")
def content_url():
    yield from _serve_content()


@pytest.fixture
def provider(monkeypatch):
    from app.ai.llm.llm import LLM

    p = _Provider()

    async def _stream(self, prompt, **kwargs):
        yield "ok"

    monkeypatch.setattr(LLM, "inference_stream_v2", p.stream())
    monkeypatch.setattr(LLM, "inference_stream", _stream)
    monkeypatch.setattr(LLM, "inference", lambda self, prompt, *a, **k: "[]")
    return p


@pytest.fixture
def chat(test_client, bootstrap_admin, invite_user_to_org, grant_resource, create_llm_provider_and_models,
         create_data_source, create_domain_from_connections, refresh_connection_tools, enable_mcp, provider,
         content_url, monkeypatch):
    """A folder of three agents on ONE MCP server, and a way to ask it something."""
    monkeypatch.setenv("OPENAI_API_KEY_TEST", "dummy-local-provider-boundary")
    admin = bootstrap_admin("admin")
    token, org_id = admin["token"], admin["org_id"]
    headers = auth_headers(token, org_id)
    create_llm_provider_and_models(user_token=token, org_id=org_id)
    enable_mcp(token, org_id)
    tag = uuid.uuid4().hex[:5]
    names = [f"{word}{tag}" for word in ("Music", "Weather", "Travel")]
    first = create_data_source(name=names[0], type="mcp", credentials={},
                               config={"server_url": content_url, "transport": "streamable_http"},
                               user_token=token, org_id=org_id)
    conn = first["connections"][0]["id"]
    refresh_connection_tools(connection_id=conn, user_token=token, org_id=org_id)
    agents = {names[0]: first["id"]}
    for name in names[1:]:
        agents[name] = create_domain_from_connections(name=name, connection_ids=[conn], user_token=token,
                                                      org_id=org_id)["id"]
    folder = test_client.post("/api/folders", headers=headers, json={"name": f"Hobbies{tag}"}).json()["id"]
    for agent_id in agents.values():
        # Curated agents: a source with only an MCP connection is otherwise a
        # personal connector, which search_agents leaves out.
        r = test_client.put(f"/api/data_sources/{agent_id}", headers=headers, json={"kind": "agent"})
        assert r.status_code == 200, r.text
        r = test_client.put(f"/api/folders/items/agent/{agent_id}/placement", headers=headers,
                            json={"parent_id": folder})
        assert r.status_code < 400, r.text

    manager = invite_user_to_org(org_id=org_id, admin_token=token)
    grant_resource(resource_type="data_source", resource_id=agents[names[2]], principal_type="user",
                   principal_id=manager["user_id"], permissions=["manage"], user_token=token, org_id=org_id)

    class Chat:
        pass

    c = Chat()
    c.names, c.agents, c.conn, c.org_id, c.admin, c.manager = names, agents, conn, org_id, admin, manager

    def runs(actor=admin):
        r = test_client.get("/api/console/diagnosis/runs", params=WINDOW, headers=auth_headers(actor["token"], org_id))
        assert r.status_code == 200, r.text
        return {i["id"]: i for i in r.json()["items"]}

    def ask(*steps, report_id=None):
        """One folder chat whose model takes ``steps``; its row in Monitoring."""
        if report_id is None:
            report = test_client.post("/api/reports", headers=headers,
                                      json={"title": "Chat", "agent_folder_id": folder})
            assert report.status_code == 200, report.text
            report_id = report.json()["id"]
        provider.script = [None] * len(provider.offered) + [("tool", n, a) for n, a in steps] + [("text", "Done.")]
        before = set(runs())
        r = test_client.post(f"/api/reports/{report_id}/completions", headers=headers,
                             params={"background": False}, json={"prompt": {"content": "Details please"}})
        assert r.status_code == 200, r.text
        (new,) = set(runs()) - before
        return runs()[new]

    def trace(run_id):
        r = test_client.get(f"/api/console/agent_executions/{run_id}", headers=headers)
        assert r.status_code == 200, r.text
        return r.json()

    def switch_off(name, tool):
        base = f"/api/data_sources/{agents[name]}/tools"
        tool_id = next(t["id"] for t in test_client.get(base, headers=headers).json() if t["name"] == tool)
        r = test_client.put(f"{base}/{tool_id}", headers=headers, json={"is_enabled": False})
        assert r.status_code == 200, r.text

    c.runs, c.ask, c.trace, c.switch_off = runs, ask, trace, switch_off
    c.find = lambda name: ("search_agents", {"query": [name]})
    c.call = ("execute_mcp", {"connection_id": conn, "tool_name": "list_issues", "arguments": {"repo": "x"}})
    return c


def _names(items):
    return [a["name"] for a in items]


def _source(chat, dataset, columns):
    """What the AI's bow source returns to the admin."""
    from app.dependencies import async_session_maker
    from app.models.organization import Organization
    from app.models.user import User
    from app.services.bow_source_service import BowSourceService

    async def go():
        async with async_session_maker() as db:
            return await BowSourceService().query(
                db, await db.get(Organization, chat.org_id), await db.get(User, chat.admin["user_id"]),
                {"dataset": dataset, "query": "tool:execute_mcp", "columns": columns,
                 "time_range": {"relative": "1d"}})
    return asyncio.run(go())


@pytest.mark.parametrize("position", [0, 1, 2])
def test_a_folder_run_is_credited_with_the_agent_its_mcp_call_went_through(chat, position):
    wanted = chat.names[position]
    row = chat.ask(chat.find(wanted), chat.call)

    assert _names(row["agents"]) == [wanted]
    assert row["tried_agents"] == []
    trace = chat.trace(row["id"])
    assert trace["used_agents"] == [wanted] and _names(trace["agents"]) == [wanted]
    assert trace["folder_name"]
    assert list(_source(chat, "runs", ["agent_names"]).agent_names) == [[wanted]]
    calls = _source(chat, "tool_calls", ["agent_name", "step_agent_names"])
    assert list(calls.agent_name) == [wanted] and list(calls.step_agent_names) == [[wanted]]


def test_the_agent_the_run_chose_wins_over_a_search_that_matched_several(chat):
    tag = chat.names[0][-5:]
    chosen = chat.names[1]
    row = chat.ask(("search_agents", {"query": [tag]}),
                   ("set_report_agents", {"agent_ids": [chat.agents[chosen]]}),
                   ("search_agents", {"query": [f"*{tag}"]}), chat.call)
    assert _names(row["agents"]) == [chosen]


def test_a_new_search_wins_over_the_focus_an_earlier_question_left(chat):
    old, wanted = chat.names[0], chat.names[1]
    first = chat.ask(("set_report_agents", {"agent_ids": [chat.agents[old]]}), chat.call)
    assert _names(first["agents"]) == [old]
    row = chat.ask(chat.find(wanted), chat.call, report_id=first["report"]["id"])
    assert _names(row["agents"]) == [wanted]


@pytest.mark.parametrize("search", [None, {}, {"limit": 1}])
def test_a_run_is_not_credited_with_a_guess(chat, search):
    """Nothing says which of the agents sharing the server was meant: the call
    names the one whose rule applied, the run claims none. A search all of them
    match equally says nothing, however few of the matches it lists."""
    steps = [] if search is None else [("search_agents", {"query": [chat.names[0][-5:]], **search})]
    row = chat.ask(*steps, chat.call)
    assert row["agents"] == []
    assert len(row["tried_agents"]) == 1


def test_the_only_agent_allowed_to_make_the_call_is_credited(chat):
    allowed = chat.names[2]
    for name in chat.names[:2]:
        chat.switch_off(name, "list_issues")
    assert _names(chat.ask(chat.call)["agents"]) == [allowed]


@pytest.mark.parametrize("position", [0, 1])
def test_a_chosen_agent_that_cannot_make_the_call_does_not_hide_the_one_that_can(chat, position):
    """Two agents chosen, one with the tool switched off: the other made the
    call, though an agent the run did not choose is allowed to as well."""
    able, unable = chat.names[position], chat.names[2]
    chat.switch_off(unable, "list_issues")
    row = chat.ask(("set_report_agents", {"agent_ids": [chat.agents[able], chat.agents[unable]]}), chat.call)
    assert _names(row["agents"]) == [able]


def _refused(monkeypatch):
    from app.data_sources.clients.mcp_client import McpClient

    async def refuse(self, *a, **k):
        return {"success": False, "error": "upstream said no"}
    monkeypatch.setattr(McpClient, "acall_tool", refuse)


def _hangs(monkeypatch):
    import app.ai.agent_v2 as agent_mod
    from app.ai.runner.policies import TimeoutPolicy
    from app.data_sources.clients.mcp_client import McpClient

    async def hang(self, *a, **k):
        await asyncio.sleep(120)
    monkeypatch.setattr(McpClient, "acall_tool", hang)
    monkeypatch.setattr(agent_mod, "TimeoutPolicy",
                        lambda **k: TimeoutPolicy(start_timeout_s=10, idle_timeout_s=3, hard_timeout_s=30))


@pytest.mark.parametrize("breaks", [_refused, _hangs])
def test_a_failed_mcp_call_names_its_agent_and_the_run_shows_it_as_tried(chat, monkeypatch, breaks):
    breaks(monkeypatch)
    wanted = chat.names[1]
    row = chat.ask(chat.find(wanted), chat.call)

    assert row["agents"] == [], "a run is credited only with agents whose calls worked"
    assert [(a["name"], a["calls"], a["failed"]) for a in row["tried_agents"]] == [(wanted, 1, 1)]
    calls = _source(chat, "tool_calls", ["outcome", "step_agent_names"])
    assert list(calls.outcome) == ["error"] and list(calls.step_agent_names) == [[wanted]]


def test_crediting_the_agent_does_not_show_the_run_to_a_manager_of_part_of_the_folder(chat):
    """The run was given the whole folder; managing only the credited agent is not enough."""
    row = chat.ask(chat.find(chat.names[2]), chat.call)
    assert _names(row["agents"]) == [chat.names[2]]
    assert row["id"] not in chat.runs(chat.manager)
