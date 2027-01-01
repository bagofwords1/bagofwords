"""Freshdesk through the API: tables and tools on one connection, as an admin and as a member.

Only Freshdesk is simulated (tools/freshdesk/mock_server.py on a real socket) and the LLM loop is a
scripted agent that makes one execute_mcp call through the real tool. The contract:

- a new connection has its read tools on and its write tools off, before anyone opens the Tools tab;
- a member's own API key is checked with Freshdesk before it is saved, and their queries and changes run on it;
- a change is never made with the connection's shared key, whoever asks, and nobody is asked to approve one
  that cannot run.
"""
import asyncio
import importlib.util
import json
import sys
import uuid
from pathlib import Path

import pytest

import app.services.completion_service as completion_mod

pytestmark = pytest.mark.e2e
_MOCK = Path(__file__).resolve().parents[3] / "tools" / "freshdesk" / "mock_server.py"
ADA, BOB = "adaKey1234567890abcd", "bobKey1234567890abcd"
READS = {"get_ticket", "search_knowledge_base", "get_article"}
WRITES = {"add_private_note", "update_ticket", "reply_to_ticket", "create_ticket"}


@pytest.fixture(scope="module")
def _server():
    spec = importlib.util.spec_from_file_location("freshdesk_mock_e2e", _MOCK)
    mock = importlib.util.module_from_spec(spec)
    sys.modules["freshdesk_mock_e2e"] = mock
    spec.loader.exec_module(mock)
    server = mock.serve(0)
    yield mock, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def freshdesk(_server, monkeypatch):
    from app.data_sources.clients import freshdesk_client
    mock, url = _server
    monkeypatch.setenv("BOW_FRESHDESK_BASE_URL", url)
    mock.reset()
    freshdesk_client.clear_cache()
    return mock


def _h(token, org):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org)}


@pytest.fixture
def admin(create_user, login_user, whoami):
    user = create_user()
    token = login_user(user["email"], user["password"])
    me = whoami(token)
    return {"token": token, "org": me["organizations"][0]["id"], "id": me["id"],
            "h": _h(token, me["organizations"][0]["id"])}


@pytest.fixture
def member(test_client, admin, create_user, login_user, whoami):
    email = f"fd-{uuid.uuid4().hex[:8]}@example.com"
    r = test_client.post(f"/api/organizations/{admin['org']}/members", headers=admin["h"],
                         json={"organization_id": admin["org"], "email": email, "role": "member"})
    assert r.status_code == 200, r.text
    user = create_user(email=email)
    token = login_user(user["email"], user["password"])
    return {"token": token, "org": admin["org"], "id": whoami(token)["id"], "h": _h(token, admin["org"])}


class _OneCall:
    """Stand-in for AgentV2: one execute_mcp call through the real tool."""
    call: dict = {}
    events: list = []

    def __init__(self, **kw):
        self.kw = kw

    async def main_execution(self):
        from app.ai.tools.implementations.execute_mcp import ExecuteMCPTool
        from app.models.user import User
        db, head, system = self.kw["db"], self.kw["head_completion"], self.kw["system_completion"]
        ctx = {"db": db, "user": await db.get(User, str(head.user_id)), "organization": self.kw["organization"],
               "report": self.kw["report"], "head_completion": head, "system_completion": system}
        _OneCall.events = [e async for e in ExecuteMCPTool().run_stream(dict(_OneCall.call), ctx)]
        system.completion, system.status = {"content": "done"}, "success"
        await db.commit()


@pytest.fixture
def source(freshdesk, test_client, admin, create_data_source, enable_mcp, monkeypatch):
    """A shared agent on Freshdesk with Ada's key as the connection's own."""
    from app.ai.tools.implementations.execute_mcp import ExecuteMCPTool
    monkeypatch.setattr(completion_mod, "AgentV2", _OneCall)
    monkeypatch.setattr(ExecuteMCPTool, "_ASK_TIMEOUT_S", 0.0)       # nobody answers a card in a test
    r = test_client.post("/api/llm/providers", headers=admin["h"], json={
        "name": f"openai-{uuid.uuid4().hex[:6]}", "provider_type": "openai",
        "credentials": {"api_key": "sk-test-not-used"},
        "models": [{"model_id": "gpt-6-luna", "name": "GPT-6 Luna", "is_custom": False, "is_default": True}]})
    assert r.status_code == 200, r.text
    enable_mcp(admin["token"], admin["org"])

    def make(auth_policy="user_required"):
        ds = create_data_source(name=f"Freshdesk {uuid.uuid4().hex[:5]}", type="freshdesk",
                                config={"subdomain": "https://acme.freshdesk.com/a/"}, credentials={"api_key": ADA},
                                auth_policy=auth_policy, user_token=admin["token"], org_id=admin["org"])
        r = test_client.put(f"/api/data_sources/{ds['id']}", json={"is_public": True}, headers=admin["h"])
        assert r.status_code == 200, r.text
        return {"ds": ds["id"], "conn": ds["connections"][0]["id"]}
    return make


def _save_key(test_client, source, who, key):
    return test_client.post(f"/api/connections/{source['conn']}/my-credentials", headers=who["h"],
                            json={"auth_mode": "api_key", "credentials": {"api_key": key}})


def _switch_on(test_client, source, admin, name, policy):
    tools = test_client.get(f"/api/connections/{source['conn']}/tools", headers=admin["h"]).json()
    tool = next(t for t in tools if t["name"] == name)
    r = test_client.put(f"/api/connections/{source['conn']}/tools/{tool['id']}", headers=admin["h"],
                        json={"is_enabled": True, "policy": policy})
    assert r.status_code == 200, r.text
    assert r.json()["policy"] == policy


@pytest.fixture
def run(test_client, create_report):
    def _run(source, who, tool, **arguments):
        report = create_report(title="FD", user_token=who["token"], org_id=who["org"], data_sources=[source["ds"]])
        _OneCall.call = {"connection_id": source["conn"], "tool_name": tool, "arguments": arguments}
        _OneCall.events = []
        r = test_client.post(f"/api/reports/{report['id']}/completions", headers=who["h"],
                             json={"prompt": {"content": "go"}})
        assert r.status_code == 200, r.text
        assert _OneCall.events, "the scripted agent did not run"
        return _OneCall.events[-1].payload["output"], [e.type for e in _OneCall.events]
    return _run


def _changes(mock):
    return [(m, path, key, body) for m, path, _, key, body in mock.LOG if m != "GET"]


def _query_as(conn_id, user_id, spec):
    from app.dependencies import async_session_maker
    from app.models.connection import Connection
    from app.models.user import User
    from app.services.connection_service import ConnectionService

    async def go():
        async with async_session_maker() as db:
            client = await ConnectionService().construct_client(
                db, await db.get(Connection, conn_id), await db.get(User, user_id))
            return client.execute_query(json.dumps(spec))
    return asyncio.run(go())


@pytest.mark.parametrize("through", ["connection", "agent"])
def test_a_new_connection_has_reads_on_and_changes_off_before_the_tools_tab_is_opened(
        freshdesk, test_client, admin, source, through):
    if through == "agent":
        conn_id = source("system_only")["conn"]
    else:
        r = test_client.post("/api/connections", headers=admin["h"], json={
            "name": "Freshdesk", "type": "freshdesk", "config": {"subdomain": "acme"}, "credentials": {"api_key": ADA}})
        assert r.status_code == 200 and ADA not in r.text, r.text
        conn_id = r.json()["id"]

    from sqlalchemy import select
    from app.dependencies import async_session_maker
    from app.models.connection_tool import ConnectionTool

    async def rows():        # not the tools route, which would create them
        async with async_session_maker() as db:
            return (await db.execute(select(ConnectionTool).where(ConnectionTool.connection_id == conn_id))).scalars().all()
    tools = {t.name: t for t in asyncio.run(rows())}
    assert {n for n, t in tools.items() if t.is_enabled} == READS
    assert {n for n, t in tools.items() if not t.is_enabled} == WRITES
    assert all(tools[n].policy == "ask" for n in WRITES)


@pytest.mark.parametrize("key,ok", [(BOB, True), ("wrongKey1234567890ab", False)])
def test_connection_test_checks_the_key(freshdesk, test_client, admin, key, ok):
    r = test_client.post("/api/connections/test-params", headers=admin["h"], json={
        "name": "x", "type": "freshdesk", "config": {"subdomain": "acme"}, "credentials": {"api_key": key}})
    assert r.status_code == 200 and r.json()["success"] is ok, r.text
    assert key not in r.text


def test_the_catalog_lists_the_tables_with_the_accounts_custom_fields(freshdesk, test_client, admin, source):
    src = source("system_only")
    tables = test_client.get(f"/api/data_sources/{src['ds']}/full_schema", headers=admin["h"])
    assert tables.status_code == 200, tables.text
    body = tables.json()
    found = {t["name"]: t for t in (body["tables"] if isinstance(body, dict) else body)}
    assert {"tickets", "conversations", "agents", "time_entries"} <= set(found)
    assert "cf_region" in {c["name"] for c in found["tickets"]["columns"]}


def test_a_members_key_is_checked_before_it_is_saved_and_their_queries_use_it(
        freshdesk, test_client, admin, member, source):
    src = source()
    refused = _save_key(test_client, src, member, "wrongKey1234567890ab")
    assert refused.status_code == 422 and refused.json()["error_code"] == "connection.freshdesk_key_rejected", refused.text
    saved = _save_key(test_client, src, member, BOB)
    assert saved.status_code == 200 and saved.json()["identity"] == "bob@example.com", saved.text
    freshdesk.LOG.clear()
    df = _query_as(src["conn"], member["id"], {"table": "tickets", "fields": ["id"]})
    assert len(df) and {c[3] for c in freshdesk.LOG} == {BOB}


def test_a_member_without_a_key_gets_no_data_and_makes_no_change(freshdesk, test_client, admin, member, source, run):
    from fastapi import HTTPException
    src = source()
    _switch_on(test_client, src, admin, "add_private_note", "allow")
    freshdesk.LOG.clear()
    with pytest.raises(HTTPException) as exc:
        _query_as(src["conn"], member["id"], {"table": "tickets"})
    assert exc.value.status_code == 403
    output, _ = run(src, member, "add_private_note", ticket_id=1, body="x")
    assert output["success"] is False and "own Freshdesk API key" in output["error_message"]
    assert freshdesk.LOG == []


@pytest.mark.parametrize("auth_policy", ["system_only", "user_required"])
@pytest.mark.parametrize("policy", ["ask", "allow"])
def test_the_shared_key_never_makes_a_change_not_even_for_an_admin(
        freshdesk, test_client, admin, source, run, auth_policy, policy):
    src = source(auth_policy)
    _switch_on(test_client, src, admin, "add_private_note", policy)
    output, events = run(src, admin, "add_private_note", ticket_id=1, body="x")
    assert output["success"] is False and "own Freshdesk API key" in output["error_message"]
    assert not [e for e in events if "confirmation" in e]       # nobody is asked to approve it
    assert _changes(freshdesk) == []


def test_a_change_runs_as_the_member_who_asked(freshdesk, test_client, admin, member, source, run):
    src = source()
    assert _save_key(test_client, src, member, BOB).status_code == 200
    output, _ = run(src, member, "add_private_note", ticket_id=1, body="x")
    assert output["success"] is False and _changes(freshdesk) == []       # off until an admin turns it on
    _switch_on(test_client, src, admin, "add_private_note", "allow")
    output, _ = run(src, member, "add_private_note", ticket_id=1, body="Call back")
    assert output["success"] is True, output
    assert _changes(freshdesk) == [("POST", "/api/v2/tickets/1/notes", BOB, {"body": "Call back", "private": True})]


def test_a_reply_is_put_to_the_person_and_not_sent_without_their_answer(freshdesk, test_client, admin, member, source, run):
    src = source()
    assert _save_key(test_client, src, member, BOB).status_code == 200
    _switch_on(test_client, src, admin, "reply_to_ticket", "ask")
    output, events = run(src, member, "reply_to_ticket", ticket_id=1, body="Hello")
    assert [e for e in events if "confirmation" in e], events
    assert output["success"] is False and _changes(freshdesk) == []


def test_reading_a_ticket_works_on_the_shared_key(freshdesk, admin, member, source, run):
    for who in (admin, member):
        output, _ = run(source("system_only"), who, "get_ticket", ticket_id=1)
        assert output["success"] is True and "It still fails" in json.dumps(output), output


def test_a_member_cannot_switch_a_change_on(freshdesk, test_client, admin, member, source):
    src = source()
    tools = test_client.get(f"/api/connections/{src['conn']}/tools", headers=admin["h"]).json()
    tool = next(t for t in tools if t["name"] == "reply_to_ticket")
    r = test_client.put(f"/api/connections/{src['conn']}/tools/{tool['id']}", json={"is_enabled": True}, headers=member["h"])
    assert r.status_code in (403, 404)
