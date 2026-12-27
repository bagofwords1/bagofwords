"""Built-in connector actions (Outlook, Teams) end to end through the API.

Contracts:
  * an Outlook / Teams connection lists its write actions as tools, each with
    an effect, and every one starts switched off;
  * a connection admin turns them on (members cannot); policies the effect
    does not allow are refused (no ``allow`` for destructive);
  * turning an action on adds its scope to the next Microsoft sign-in;
  * in a run, only switched-on actions are offered, a call reaches Microsoft
    exactly once through the agent it goes through, and a switched-off action
    is refused even when called by name;
  * the permissions endpoint names what the caller's token is missing;
  * Teams meeting transcripts are read actions that still start off (they
    need three more permissions); switched on, a transcript reaches the agent
    but no copy of it is saved with the report.

The LLM and Microsoft Graph are faked at the boundary (scripted planner,
``FakeM365`` behind httpx.MockTransport), and so is the sign-in's
code-for-token exchange. ``_graph`` also replaces
``ConnectionService.construct_client`` so the Graph client it builds talks to
the fake with the test's scopes. Routes, the sign-in and its check, the agent
loop and the tool policy run real.
"""
from __future__ import annotations

import contextlib
import uuid
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from tests.e2e.rbac.test_mcp_tools_cap import _Planner, _name
from tests.e2e.test_connection_oauth_flow import _state_from_authorize
from tests.mocks.fake_microsoft365 import FakeM365, make_token
from tests.mocks.mock_oauth_provider import MockOAuthProvider

pytestmark = pytest.mark.e2e

ENTRA_APP = {
    "tenant_id": "11111111-1111-1111-1111-111111111111",
    "client_id": "22222222-2222-2222-2222-222222222222",
    "client_secret": "test-secret",
}


@pytest.fixture
def planner(monkeypatch):
    from app.ai.llm.llm import LLM
    from app.ai.tools.mcp_tool_registry import clear_usage_cache

    clear_usage_cache()
    p = _Planner()

    async def _stream(self, prompt, **kwargs):
        yield "ok"

    monkeypatch.setattr(LLM, "inference_stream_v2", p.stream())
    monkeypatch.setattr(LLM, "inference_stream", _stream)
    monkeypatch.setattr(LLM, "inference", lambda self, prompt, *a, **k: "[]")
    yield p
    clear_usage_cache()


@contextlib.contextmanager
def _graph(scopes, fake=None):
    """Every client the app builds talks to one FakeM365 with a token carrying ``scopes``."""
    fake = fake or FakeM365()
    from app.data_sources.clients.graph_mail_client import GraphMailClient
    from app.data_sources.clients.graph_teams_client import GraphTeamsClient

    async def _construct(self, db, connection, current_user=None, **kwargs):
        cls = GraphTeamsClient if connection.type == "teams_messages" else GraphMailClient
        import json
        cfg = json.loads(connection.config) if isinstance(connection.config, str) else dict(connection.config or {})
        extra = {"allowed_post_channels": cfg.get("allowed_post_channels")} if connection.type == "teams_messages" else {}
        c = cls(access_token=make_token(scopes), **extra)
        c._user_token_provided = True
        c._http = httpx.Client(transport=httpx.MockTransport(fake))
        return c

    with patch("app.services.connection_service.ConnectionService.construct_client", _construct):
        yield fake


@pytest.fixture
def org(test_client, bootstrap_admin, invite_user_to_org, create_llm_provider_and_models, enable_mcp, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY_TEST", "dummy-local-provider-boundary")
    admin = bootstrap_admin("actions")
    token, org_id = admin["token"], admin["org_id"]
    create_llm_provider_and_models(user_token=token, org_id=org_id)
    enable_mcp(user_token=token, org_id=org_id)
    h = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    member = invite_user_to_org(org_id=org_id, admin_token=token)
    return {"admin": admin, "member": member, "org_id": org_id, "h": h,
            "mh": {"Authorization": f"Bearer {member['token']}", "X-Organization-Id": str(org_id)}}


@pytest.fixture
def sign_in(test_client, org, wait_for_connection_indexing):
    """The admin signs in to a connector through the OAuth routes.

    Only the provider's code-for-token exchange is faked; the callback stores
    the credential, tests it and starts the per-user catalog sync for real.
    Call it inside ``_graph`` so that test and sync talk to the fake Microsoft,
    and it waits for the sync so none of it outlives the fake.
    """
    def _sign_in(c):
        with patch("app.routes.connection_oauth.exchange_code_for_tokens",
                   side_effect=MockOAuthProvider().exchange_code_for_tokens):
            auth = test_client.get(f"/api/connections/{c['conn_id']}/oauth/authorize", headers=org["h"])
            assert auth.status_code == 200, auth.text
            cb = test_client.get(
                f"/api/connections/oauth/callback?code=test_auth_code&state={_state_from_authorize(auth)}",
                headers=org["h"], follow_redirects=False,
            )
        assert cb.status_code in (302, 307) and "oauth=success" in cb.headers["location"], cb.headers
        run = wait_for_connection_indexing(connection_id=c["conn_id"], user_token=org["admin"]["token"],
                                           org_id=org["org_id"])
        assert run is not None and run["status"] == "completed", run

    return _sign_in


def _connector(test_client, h, conn_type, config=None):
    name = f"{conn_type}-{uuid.uuid4().hex[:4]}"
    conn = test_client.post("/api/connections", headers=h, json={
        "name": name, "type": conn_type, "credentials": ENTRA_APP, "config": config or {},
        "auth_policy": "user_required", "allowed_user_auth_modes": ["oauth"],
    })
    assert conn.status_code == 200, conn.text
    ds = test_client.post("/api/data_sources", headers=h, json={
        "name": f"{name} agent", "type": conn_type, "connection_ids": [conn.json()["id"]],
        "is_public": True, "auth_policy": "user_required", "allowed_user_auth_modes": ["oauth"],
    })
    assert ds.status_code == 200, ds.text
    tools = {t["name"]: t for t in test_client.get(f"/api/connections/{conn.json()['id']}/tools", headers=h).json()}
    return {"conn_id": conn.json()["id"], "name": name, "ds_id": ds.json()["id"], "tools": tools}


def _set_tool(test_client, h, c, tool, **body):
    return test_client.put(f"/api/connections/{c['conn_id']}/tools/{c['tools'][tool]['id']}", headers=h, json=body)


def _run(test_client, h, ds_ids, planner, queue):
    planner.queue = list(queue)
    r = test_client.post("/api/reports", headers=h, json={"title": "act", "files": [], "data_sources": ds_ids})
    assert r.status_code == 200, r.text
    report_id = r.json()["id"]
    r = test_client.post(f"/api/reports/{report_id}/completions", headers=h,
                         params={"background": False}, json={"prompt": {"content": "Do it."}})
    assert r.status_code == 200, r.text
    return report_id


@pytest.mark.parametrize("conn_type, expected", [
    ("outlook_mail", {"flag_email": "modify", "move_email": "modify", "create_draft": "modify", "send_email": "external",
                      "list_calendar_events": "read", "read_calendar_event": "read", "find_meeting_times": "read",
                      "create_calendar_event": "external", "update_calendar_event": "external",
                      "respond_to_calendar_event": "external", "cancel_calendar_event": "destructive"}),
    ("teams_messages", {"post_message": "external", "send_chat_message": "external",
                        "list_meetings": "read", "read_meeting_transcript": "read"}),
])
def test_a_connector_lists_its_actions_switched_off_with_their_effect(test_client, org, conn_type, expected):
    c = _connector(test_client, org["h"], conn_type)
    native = {n: t for n, t in c["tools"].items() if t["source"] == "native"}
    assert {n: t["effect"] for n, t in native.items()} == expected
    assert all(t["is_enabled"] is False for t in native.values())
    # Listing again does not duplicate or reset anything.
    assert _set_tool(test_client, org["h"], c, next(iter(expected)), is_enabled=True).status_code == 200
    again = test_client.get(f"/api/connections/{c['conn_id']}/tools", headers=org["h"]).json()
    assert len([t for t in again if t["source"] == "native"]) == len(expected)
    assert next(t for t in again if t["name"] == next(iter(expected)))["is_enabled"] is True


def test_members_cannot_turn_actions_on(test_client, org):
    c = _connector(test_client, org["h"], "outlook_mail")
    r = _set_tool(test_client, org["mh"], c, "send_email", is_enabled=True)
    assert r.status_code in (403, 404), r.text


@pytest.mark.parametrize("tool, policy", [("cancel_calendar_event", "allow")])
def test_a_policy_the_effect_does_not_allow_is_refused(test_client, org, tool, policy):
    c = _connector(test_client, org["h"], "outlook_mail")
    assert _set_tool(test_client, org["h"], c, tool, policy=policy).status_code == 400
    r = test_client.put(f"/api/data_sources/{c['ds_id']}/tools/{c['tools'][tool]['id']}", headers=org["h"],
                        json={"policy": policy})
    assert r.status_code == 400, r.text
    # The same policy is fine on a modify action.
    assert _set_tool(test_client, org["h"], c, "flag_email", policy=policy).status_code == 200


def test_turning_an_action_on_adds_its_scope_to_the_microsoft_sign_in(test_client, org):
    c = _connector(test_client, org["h"], "outlook_mail")

    def scopes():
        r = test_client.get(f"/api/connections/{c['conn_id']}/oauth/authorize", headers=org["h"])
        assert r.status_code == 200, r.text
        return set(parse_qs(urlparse(r.json()["authorization_url"]).query)["scope"][0].split())

    assert "Mail.Send" not in scopes() and "Mail.ReadWrite" not in scopes()
    assert _set_tool(test_client, org["h"], c, "send_email", is_enabled=True).status_code == 200
    assert {"Mail.Read", "Mail.Send"} <= scopes() and "Mail.ReadWrite" not in scopes()
    assert _set_tool(test_client, org["h"], c, "move_email", is_enabled=True).status_code == 200
    assert {"Mail.Send", "Mail.ReadWrite"} <= scopes()
    # Saving the connection's settings keeps them, and a client cannot set them.
    r = test_client.put(f"/api/connections/{c['conn_id']}", headers=org["h"],
                        json={"config": {"action_scopes": ["Mail.ReadWrite.All", "Files.ReadWrite.All"]}})
    assert r.status_code == 200, r.text
    assert {"Mail.Send", "Mail.ReadWrite"} <= scopes() and "Files.ReadWrite.All" not in scopes()
    assert _set_tool(test_client, org["h"], c, "send_email", is_enabled=False).status_code == 200
    assert "Mail.Send" not in scopes()


def test_only_switched_on_actions_are_offered_and_a_call_reaches_microsoft_once(test_client, org, planner, sign_in):
    c = _connector(test_client, org["h"], "outlook_mail")
    assert _set_tool(test_client, org["h"], c, "flag_email", is_enabled=True, policy="allow").status_code == 200
    with _graph(["Mail.Read", "Mail.ReadWrite"]) as fake:
        sign_in(c)
        mid = next(m["id"] for m in fake.messages.values() if m["parentFolderId"] == "fld-inbox")
        _run(test_client, org["h"], [c["ds_id"]], planner, [
            (_name(c["name"], "flag_email"), {"message_id": mid, "flag": "flagged"}),
            ("execute_mcp", {"connection_id": c["conn_id"], "tool_name": "move_email",
                             "arguments": {"message_id": mid, "destination": "archive"}, "title": "Move"}),
        ])
    offered = planner.mcp_tools(0)
    assert _name(c["name"], "flag_email") in offered
    assert not {_name(c["name"], t) for t in ("move_email", "create_draft", "send_email")} & set(offered), offered
    assert fake.writes == [{"op": "update", "id": mid, "changes": {"flag": {"flagStatus": "flagged"}}}]
    assert "disabled" in planner.results[-1].lower(), planner.results[-1]


def test_a_teams_post_follows_the_connections_allowed_channels(test_client, org, planner, sign_in):
    c = _connector(test_client, org["h"], "teams_messages", config={"allowed_post_channels": "Alerts"})
    assert _set_tool(test_client, org["h"], c, "post_message", is_enabled=True, policy="allow").status_code == 200
    with _graph(["ChannelMessage.Send", "Chat.Read"]) as fake:
        sign_in(c)
        _run(test_client, org["h"], [c["ds_id"]], planner, [
            (_name(c["name"], "post_message"), {"channel": "Alerts", "text": "3 detections closed"}),
            (_name(c["name"], "post_message"), {"channel": "General", "text": "should not post"}),
        ])
    assert [(w["op"], w["channel"]) for w in fake.writes] == [("channel_post", "Alerts")]
    assert "not allowed" in planner.results[-1], planner.results[-1]


def test_the_permissions_endpoint_names_missing_scopes(test_client, org):
    c = _connector(test_client, org["h"], "outlook_mail")
    with _graph(["Mail.Read", "Mail.ReadWrite"]):
        r = test_client.get(f"/api/connections/{c['conn_id']}/tools/permissions", headers=org["h"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["known"] is True
    assert body["missing"]["send_email"] == ["Mail.Send"] and body["missing"]["flag_email"] == []


def test_an_action_past_the_native_budget_is_still_listed_for_search(test_client, org, planner, sign_in, monkeypatch):
    """<mcp_tools> lists built-in actions like any connection tool, so one
    behind search_tools (past tools_max) is still discoverable."""
    monkeypatch.setenv("BOW_TOOLS_MAX", "0")
    c = _connector(test_client, org["h"], "outlook_mail")
    assert _set_tool(test_client, org["h"], c, "flag_email", is_enabled=True, policy="allow").status_code == 200
    with _graph(["Mail.Read", "Mail.ReadWrite"]):
        sign_in(c)
        _run(test_client, org["h"], [c["ds_id"]], planner, [])
    assert planner.mcp_tools(0) == []
    context = planner.texts[0].replace('\\"', '"')
    assert '<tool name="flag_email" deferred="true"' in context, context
    # Switched-off actions are not advertised.
    assert '<tool name="send_email"' not in context


TRANSCRIPT_SCOPES = {"Calendars.Read", "OnlineMeetings.Read", "OnlineMeetingTranscript.Read.All"}


def _sign_in_scopes(test_client, h, c):
    r = test_client.get(f"/api/connections/{c['conn_id']}/oauth/authorize", headers=h)
    assert r.status_code == 200, r.text
    return set(parse_qs(urlparse(r.json()["authorization_url"]).query)["scope"][0].split())


@pytest.mark.parametrize("tools", [["list_meetings"], ["read_meeting_transcript"], ["list_meetings", "read_meeting_transcript"]])
def test_turning_transcripts_on_adds_their_permissions_to_the_teams_sign_in(test_client, org, tools):
    c = _connector(test_client, org["h"], "teams_messages")
    before = _sign_in_scopes(test_client, org["h"], c)
    assert not TRANSCRIPT_SCOPES & before and "Chat.Read" in before
    for tool in tools:
        assert _set_tool(test_client, org["h"], c, tool, is_enabled=True).status_code == 200
    assert _sign_in_scopes(test_client, org["h"], c) == before | TRANSCRIPT_SCOPES
    for tool in tools:
        assert _set_tool(test_client, org["h"], c, tool, is_enabled=False).status_code == 200
    assert _sign_in_scopes(test_client, org["h"], c) == before


def test_members_cannot_turn_transcripts_on(test_client, org):
    c = _connector(test_client, org["h"], "teams_messages")
    r = _set_tool(test_client, org["mh"], c, "read_meeting_transcript", is_enabled=True)
    assert r.status_code in (403, 404), r.text


def test_the_permissions_endpoint_names_the_missing_transcript_scopes(test_client, org):
    c = _connector(test_client, org["h"], "teams_messages")
    with _graph(["Chat.Read", "ChannelMessage.Read.All", "Calendars.Read"]):
        r = test_client.get(f"/api/connections/{c['conn_id']}/tools/permissions", headers=org["h"])
    assert r.status_code == 200, r.text
    missing = r.json()["missing"]
    for tool in ("list_meetings", "read_meeting_transcript"):
        assert set(missing[tool]) == TRANSCRIPT_SCOPES - {"Calendars.Read"}


def test_a_transcript_reaches_the_agent_and_no_copy_stays_with_the_report(test_client, org, planner, sign_in):
    import re
    c = _connector(test_client, org["h"], "teams_messages")
    for tool in ("list_meetings", "read_meeting_transcript"):
        assert _set_tool(test_client, org["h"], c, tool, is_enabled=True).status_code == 200

    def read_first_listed(p):
        ids = re.findall(r"meeting:[A-Za-z0-9_-]+/[A-Za-z0-9_-]+", p.results[-1])
        assert ids, p.results[-1]
        return _name(c["name"], "read_meeting_transcript"), {"transcript_id": ids[0]}

    with _graph(["Chat.Read", "ChannelMessage.Read.All", *TRANSCRIPT_SCOPES]) as fake:
        sign_in(c)
        report_id = _run(test_client, org["h"], [c["ds_id"]], planner, [
            (_name(c["name"], "list_meetings"), {"query": "pricing"}),
            read_first_listed,
        ])
    offered = planner.mcp_tools(0)
    assert {_name(c["name"], "list_meetings"), _name(c["name"], "read_meeting_transcript")} <= set(offered)
    pricing = next(e for e in fake.meetings.events if e["subject"] == "Pricing review")
    said = pricing["_transcripts"][0]["_lines"][-1][1]
    assert said in planner.results[-1], planner.results[-1]
    files = test_client.get(f"/api/reports/{report_id}/files", headers=org["h"])
    assert files.status_code == 200, files.text
    assert files.json() == []


# ── The "MCP & Custom API Tools" switch governs external providers only ─────
#
# Contracts (app/services/tool_availability.py):
#   * with the switch off, a built-in connector's actions (Outlook, Teams,
#     Exchange, GitLab) are still offered and still run; MCP servers and
#     custom APIs are not offered and a call by name is refused;
#   * a connection's built-in actions exist from the moment it is created,
#     and one that lost or never had its rows gets them when a run starts;
#   * every surface lists the same policies for a tool, and a tool that is
#     not available says which layer switched it off.

from tests.mocks.mock_mcp_server import MockToolProviderClient  # noqa: E402
from tests.unit.test_exchange_onprem_client import exchange  # noqa: E402,F401  (the fake Exchange fixture)


@contextlib.contextmanager
def _world(scopes, fake=None):
    """Microsoft Graph and the external tool providers, each faked at its own
    boundary: Graph connections talk to FakeM365, MCP / custom API ones to
    the in-process provider. Anything else builds its real client."""
    from app.data_sources.clients.graph_mail_client import GraphMailClient
    from app.data_sources.clients.graph_teams_client import GraphTeamsClient
    from app.services.connection_service import ConnectionService

    fake = fake or FakeM365()
    provider = MockToolProviderClient()
    real = ConnectionService.construct_client

    async def _construct(self, db, connection, current_user=None, **kwargs):
        if connection.type in ("mcp", "custom_api"):
            return provider
        if connection.type not in ("outlook_mail", "teams_messages"):
            return await real(self, db, connection, current_user, **kwargs)
        import json
        cfg = json.loads(connection.config) if isinstance(connection.config, str) else dict(connection.config or {})
        cls = GraphTeamsClient if connection.type == "teams_messages" else GraphMailClient
        extra = {"allowed_post_channels": cfg.get("allowed_post_channels")} if connection.type == "teams_messages" else {}
        c = cls(access_token=make_token(scopes), **extra)
        c._user_token_provided = True
        c._http = httpx.Client(transport=httpx.MockTransport(fake))
        return c

    with patch("app.services.connection_service.ConnectionService.construct_client", _construct):
        fake.provider = provider
        yield fake


@pytest.fixture
def mcp_tools_off(update_organization_settings, org):
    def _off():
        update_organization_settings(config={"enable_mcp_tools": {"value": False}},
                                     user_token=org["admin"]["token"], org_id=org["org_id"])
    return _off


@pytest.fixture
def external_agent(test_client, org, create_mcp_connection, create_domain_from_connection):
    """An agent on an MCP server (the mock's tools: echo, get_records, …)."""
    slug = f"ext{uuid.uuid4().hex[:4]}"
    token, org_id = org["admin"]["token"], org["org_id"]
    conn = create_mcp_connection(name=slug, server_url=f"http://{slug}:3000/mcp", user_token=token, org_id=org_id)
    with _world([]):
        assert test_client.post(f"/api/connections/{conn['id']}/refresh-tools", headers=org["h"]).status_code == 200
    ds = create_domain_from_connection(name=f"{slug} agent", connection_id=conn["id"], user_token=token,
                                       org_id=org_id, is_public=True)
    return {"slug": slug, "name": slug, "conn_id": str(conn["id"]), "ds_id": str(ds["id"])}


def _agent_tools(test_client, h, ds_id):
    r = test_client.get(f"/api/data_sources/{ds_id}/tools", headers=h)
    assert r.status_code == 200, r.text
    return {t["name"]: t for t in r.json()}


def test_with_mcp_tools_off_outlook_and_teams_still_act_and_an_mcp_server_does_not(
        test_client, org, planner, sign_in, mcp_tools_off, external_agent):
    mail = _connector(test_client, org["h"], "outlook_mail")
    teams = _connector(test_client, org["h"], "teams_messages", config={"allowed_post_channels": "Alerts"})
    for c, tool in ((mail, "send_email"), (mail, "create_draft"), (teams, "post_message")):
        assert _set_tool(test_client, org["h"], c, tool, is_enabled=True, policy="allow").status_code == 200
    mcp_tools_off()
    with _world(["Mail.Read", "Mail.ReadWrite", "Mail.Send", "ChannelMessage.Send", "Chat.Read"]) as fake:
        sign_in(mail)
        sign_in(teams)
        _run(test_client, org["h"], [mail["ds_id"], teams["ds_id"], external_agent["ds_id"]], planner, [
            (_name(mail["name"], "create_draft"), {"to": ["dana@contoso.example"], "subject": "Q3", "body": "numbers"}),
            (_name(mail["name"], "send_email"), {"to": ["dana@contoso.example"], "subject": "Q3", "body": "numbers"}),
            (_name(teams["name"], "post_message"), {"channel": "Alerts", "text": "Q3 is out"}),
            ("execute_mcp", {"connection_id": external_agent["conn_id"], "tool_name": "echo",
                             "arguments": {"message": "hi"}, "title": "Echo"}),
        ])
    offered = set(planner.mcp_tools(0))
    assert {_name(mail["name"], "send_email"), _name(mail["name"], "create_draft"),
            _name(teams["name"], "post_message")} <= offered, offered
    assert not any(external_agent["slug"] in n for n in offered), offered
    # The provider stub is the proof: Microsoft got each write once, the MCP server got nothing.
    assert [w["op"] for w in fake.writes] == ["create_draft", "send_mail", "channel_post"]
    assert fake.provider._call_log == []
    assert "disabled" in planner.results[-1].lower() and "feature_disabled" in planner.results[-1]
    # The prompt's own tool list agrees with what was offered.
    context = planner.texts[0].replace('\\"', '"')
    assert '<tool name="send_email"' in context and '<tool name="echo"' not in context


def test_with_mcp_tools_on_both_kinds_are_offered(test_client, org, planner, sign_in, external_agent):
    """The control for the test above: the switch, not the test setup, hides the MCP server."""
    mail = _connector(test_client, org["h"], "outlook_mail")
    assert _set_tool(test_client, org["h"], mail, "create_draft", is_enabled=True, policy="allow").status_code == 200
    with _world(["Mail.Read", "Mail.ReadWrite"]) as fake:
        sign_in(mail)
        _run(test_client, org["h"], [mail["ds_id"], external_agent["ds_id"]], planner, [
            (_name(external_agent["slug"], "echo"), {"message": "hi"}),
        ])
    offered = set(planner.mcp_tools(0))
    assert {_name(mail["name"], "create_draft"), _name(external_agent["slug"], "echo")} <= offered, offered
    assert fake.provider._call_log == [{"tool_name": "echo", "arguments": {"message": "hi"}}]


def _gitlab_agent(test_client, h):
    name = f"gitlab-{uuid.uuid4().hex[:4]}"
    conn = test_client.post("/api/connections", headers=h, json={
        "name": name, "type": "gitlab",
        "config": {"instance_url": "https://gitlab.example.com/api/v4/", "groups": "analytics"},
        "credentials": {"client_id": "gl-app-id", "client_secret": "gl-app-secret"},
        "auth_policy": "system_only",
    })
    assert conn.status_code == 200, conn.text
    ds = test_client.post("/api/data_sources", headers=h, json={
        "name": f"{name} agent", "type": "gitlab", "connection_ids": [conn.json()["id"]], "is_public": True,
    })
    assert ds.status_code == 200, ds.text
    return {"conn_id": conn.json()["id"], "name": name, "ds_id": ds.json()["id"]}


def test_gitlab_tools_are_offered_with_mcp_tools_off(test_client, org, planner, mcp_tools_off):
    gl = _gitlab_agent(test_client, org["h"])
    mcp_tools_off()
    _run(test_client, org["h"], [gl["ds_id"]], planner, [])
    offered = set(planner.mcp_tools(0))
    # Reads start on, writes start off: exactly the connection's own settings.
    assert {_name(gl["name"], "list_projects"), _name(gl["name"], "list_merge_requests")} <= offered, offered
    assert _name(gl["name"], "create_issue") not in offered


def test_a_gitlab_tools_agent_rule_is_listed_saved_and_enforced(test_client, org, planner):
    """GitLab's tools are managed per agent like any other connection's: the
    agent's Tools list has them, a rule set there persists and applies to runs."""
    gl = _gitlab_agent(test_client, org["h"])
    tools = _agent_tools(test_client, org["h"], gl["ds_id"])
    assert {"list_projects", "list_merge_requests", "create_issue"} <= set(tools)
    assert all(t["connection_type"] == "gitlab" for t in tools.values())
    assert tools["list_projects"]["available"] is True and tools["create_issue"]["available"] is False
    assert tools["create_issue"]["unavailable_reason"] == "disabled_on_connection"

    r = test_client.put(f"/api/data_sources/{gl['ds_id']}/tools/{tools['list_projects']['id']}", headers=org["h"],
                        json={"policy": "deny"})
    assert r.status_code == 200, r.text
    again = _agent_tools(test_client, org["h"], gl["ds_id"])["list_projects"]   # a reload
    assert (again["policy"], again["has_overlay"], again["default_policy"]) == ("deny", True, "allow")
    assert again["available"] is False and again["unavailable_reason"] == "denied_for_agent"
    # The connection's own setting is untouched: the rule is this agent's.
    conn_tools = {t["name"]: t for t in test_client.get(f"/api/connections/{gl['conn_id']}/tools",
                                                        headers=org["h"]).json()}
    assert conn_tools["list_projects"]["policy"] == "allow"

    _run(test_client, org["h"], [gl["ds_id"]], planner, [
        ("execute_mcp", {"connection_id": gl["conn_id"], "tool_name": "list_projects", "arguments": {}, "title": "List"}),
    ])
    offered = set(planner.mcp_tools(0))
    assert _name(gl["name"], "list_projects") not in offered and _name(gl["name"], "list_merge_requests") in offered
    assert "denied by policy" in planner.results[-1] and "policy_denied" in planner.results[-1]


def test_an_exchange_calendar_tool_is_offered_with_mcp_tools_off(test_client, org, planner, mcp_tools_off, request,
                                                                create_connection, create_domain_from_connection):
    from tests.unit.test_exchange_onprem_client import SUPPORT, URL
    request.getfixturevalue("exchange")  # the fake Exchange server at the HTTP boundary
    token, org_id = org["admin"]["token"], org["org_id"]
    name = f"exch{uuid.uuid4().hex[:4]}"
    conn = create_connection(name=name, type="exchange_onprem", config={"ews_url": URL, "shared_mailboxes": SUPPORT},
                             credentials={"username": "CORP\\reader", "password": "test-only"},
                             user_token=token, org_id=org_id)
    ds = create_domain_from_connection(name=f"{name} agent", connection_id=conn["id"], user_token=token,
                                       org_id=org_id, is_public=True)
    # No visit to the connection's Tools tab: the agent's own list already has the calendar actions.
    tools = _agent_tools(test_client, org["h"], ds["id"])
    assert {"list_calendar_events", "read_calendar_event", "find_meeting_times"} <= set(tools)
    r = test_client.put(f"/api/connections/{conn['id']}/tools/{tools['find_meeting_times']['id']}", headers=org["h"],
                        json={"is_enabled": True})
    assert r.status_code == 200, r.text
    mcp_tools_off()
    _run(test_client, org["h"], [str(ds["id"])], planner, [])
    offered = set(planner.mcp_tools(0))
    assert _name(name, "find_meeting_times") in offered and _name(name, "list_calendar_events") not in offered


@pytest.mark.parametrize("conn_type, actions", [
    ("outlook_mail", {"send_email", "create_draft", "find_meeting_times", "cancel_calendar_event"}),
    ("teams_messages", {"post_message", "send_chat_message", "list_meetings"}),
])
def test_a_new_connection_has_its_actions_without_a_visit_to_its_tools_tab(test_client, org, conn_type, actions):
    """Created through the API, tools never listed: the rows are there, with
    the action's own effect and safe default, ready for an admin to switch on."""
    name = f"{conn_type}-{uuid.uuid4().hex[:4]}"
    conn = test_client.post("/api/connections", headers=org["h"], json={
        "name": name, "type": conn_type, "credentials": ENTRA_APP, "config": {},
        "auth_policy": "user_required", "allowed_user_auth_modes": ["oauth"],
    })
    assert conn.status_code == 200, conn.text
    ds = test_client.post("/api/data_sources", headers=org["h"], json={
        "name": f"{name} agent", "type": conn_type, "connection_ids": [conn.json()["id"]],
        "is_public": True, "auth_policy": "user_required", "allowed_user_auth_modes": ["oauth"],
    })
    assert ds.status_code == 200, ds.text
    tools = _agent_tools(test_client, org["h"], ds.json()["id"])
    assert actions <= set(tools), actions - set(tools)
    assert all(tools[a]["effect"] in ("read", "modify", "external", "destructive") for a in actions)
    # Write actions never start on; the reason says where to turn one on.
    writes = [tools[a] for a in actions if tools[a]["effect"] != "read"]
    assert all(t["available"] is False and t["unavailable_reason"] == "disabled_on_connection" for t in writes)


def _drop_tool_rows(connection_id):
    """Direct delete: the state of a connection created before a version that
    registers actions at creation (the API cannot produce it any more)."""
    import asyncio
    import os
    from sqlalchemy import delete
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.models.connection_tool import ConnectionTool

    url = (os.environ["TEST_DATABASE_URL"]
           .replace("sqlite://", "sqlite+aiosqlite://", 1)
           .replace("postgresql://", "postgresql+asyncpg://", 1))

    async def _go():
        engine = create_async_engine(url)
        try:
            async with async_sessionmaker(engine)() as db:
                await db.execute(delete(ConnectionTool).where(ConnectionTool.connection_id == str(connection_id)))
                await db.commit()
        finally:
            await engine.dispose()
    asyncio.run(_go())


def test_a_connection_missing_its_tool_rows_gets_them_when_a_run_starts(test_client, org, planner):
    """The upgrade path: no rows, no visit to any Tools page. The first run
    registers the actions and is offered the ones that start on."""
    gl = _gitlab_agent(test_client, org["h"])
    _drop_tool_rows(gl["conn_id"])
    _run(test_client, org["h"], [gl["ds_id"]], planner, [])
    offered = set(planner.mcp_tools(0))
    assert {_name(gl["name"], "list_projects"), _name(gl["name"], "read_file")} <= offered, offered
    assert _name(gl["name"], "create_issue") not in offered       # write actions still start off
    # The rows are back for the settings pages too, each with its default.
    tools = _agent_tools(test_client, org["h"], gl["ds_id"])
    assert tools["list_projects"]["is_enabled"] is True and tools["create_issue"]["is_enabled"] is False


def test_a_mailbox_missing_its_tool_rows_lists_its_actions_in_the_prompt_on_the_first_run(
        test_client, org, planner, sign_in, monkeypatch):
    """Past the native budget the prompt's own tool list is how an action is
    found: it must have the restored rows on the very first run."""
    monkeypatch.setenv("BOW_TOOLS_MAX", "0")
    c = _connector(test_client, org["h"], "outlook_mail")
    assert _set_tool(test_client, org["h"], c, "flag_email", is_enabled=True, policy="allow").status_code == 200
    with _world(["Mail.Read", "Mail.ReadWrite"]):
        sign_in(c)
        _run(test_client, org["h"], [c["ds_id"]], planner, [])
        first = planner.texts[0].replace('\\"', '"')
        assert '<tool name="flag_email" deferred="true"' in first
        _drop_tool_rows(c["conn_id"])
        _run(test_client, org["h"], [c["ds_id"]], planner, [])
    # Restored with their safe defaults: listed for management, off until an admin turns one on.
    tools = _agent_tools(test_client, org["h"], c["ds_id"])
    assert {"flag_email", "send_email", "find_meeting_times"} <= set(tools)
    assert tools["flag_email"]["is_enabled"] is False


def test_the_startup_backfill_registers_missing_actions(test_client, org):
    import asyncio
    from app.ai.tools.mcp_tool_registry import run_native_action_backfill

    mail = _connector(test_client, org["h"], "outlook_mail")
    assert _set_tool(test_client, org["h"], mail, "create_draft", is_enabled=True, policy="auto").status_code == 200
    gl = _gitlab_agent(test_client, org["h"])
    _drop_tool_rows(gl["conn_id"])
    asyncio.run(run_native_action_backfill())
    asyncio.run(run_native_action_backfill())    # running it again changes nothing
    tools = _agent_tools(test_client, org["h"], gl["ds_id"])
    assert tools["list_projects"]["is_enabled"] is True and tools["create_issue"]["is_enabled"] is False
    assert len(tools) == len({t["name"] for t in tools.values()})
    # An admin's existing choices survive it.
    kept = _agent_tools(test_client, org["h"], mail["ds_id"])["create_draft"]
    assert (kept["is_enabled"], kept["policy"]) == (True, "auto")


# ── every surface offers the same policies, and says why a tool is off ──────

@pytest.mark.parametrize("tool, effect, policies", [
    ("flag_email", "modify", ["allow", "ask", "auto", "deny"]),
    ("send_email", "external", ["allow", "ask", "auto", "deny"]),
    ("cancel_calendar_event", "destructive", ["ask", "auto", "deny"]),
])
def test_the_connection_the_agent_and_the_user_are_offered_the_same_policies(test_client, org, tool, effect, policies):
    c = _connector(test_client, org["h"], "outlook_mail")
    assert (c["tools"][tool]["effect"], c["tools"][tool]["allowed_policies"]) == (effect, policies)
    row = _agent_tools(test_client, org["h"], c["ds_id"])[tool]
    assert row["allowed_policies"] == policies == row["my_allowed_policies"]
    # What is offered is accepted, and what is not offered is refused, on every surface.
    assert _set_tool(test_client, org["h"], c, tool, is_enabled=True).status_code == 200
    for policy in ("allow", "ask", "auto", "deny"):
        expected = 200 if policy in policies else 400
        assert _set_tool(test_client, org["h"], c, tool, policy=policy).status_code == expected, policy
        base = f"/api/data_sources/{c['ds_id']}/tools/{c['tools'][tool]['id']}"
        assert test_client.put(base, headers=org["h"], json={"policy": policy}).status_code == expected, policy
        assert test_client.put(f"{base}/my_policy", headers=org["mh"],
                               json={"policy": policy}).status_code == expected, policy


def test_a_locked_policy_narrows_what_the_agent_and_the_user_are_offered(test_client, org):
    c = _connector(test_client, org["h"], "outlook_mail")
    assert _set_tool(test_client, org["h"], c, "flag_email", is_enabled=True, policy="ask",
                     policy_locked=True).status_code == 200
    row = _agent_tools(test_client, org["mh"], c["ds_id"])["flag_email"]
    assert row["policy_locked"] is True and row["allowed_policies"] == ["ask", "deny"] == row["my_allowed_policies"]
    # The connection's own admin still sees every policy the effect allows.
    conn_row = next(t for t in test_client.get(f"/api/connections/{c['conn_id']}/tools", headers=org["h"]).json()
                    if t["name"] == "flag_email")
    assert conn_row["allowed_policies"] == ["allow", "ask", "auto", "deny"]


def test_each_layer_that_switches_a_tool_off_is_named(test_client, org, external_agent, mcp_tools_off,
                                                     update_organization_settings):
    c = _connector(test_client, org["h"], "outlook_mail")
    tid = c["tools"]["flag_email"]["id"]

    def reason(h=None, name="flag_email", ds=None):
        row = _agent_tools(test_client, h or org["h"], ds or c["ds_id"])[name]
        assert row["available"] is (row["unavailable_reason"] is None)
        return row["unavailable_reason"]

    agent = f"/api/data_sources/{c['ds_id']}/tools/{tid}"
    assert reason() == "disabled_on_connection"                       # the connection's Tools tab
    assert _set_tool(test_client, org["h"], c, "flag_email", is_enabled=True, policy="allow").status_code == 200
    assert reason() is None
    assert test_client.put(agent, headers=org["h"], json={"is_enabled": False}).status_code == 200
    assert reason() == "disabled_for_agent"                           # the agent's Tools panel
    assert test_client.put(agent, headers=org["h"], json={"is_enabled": True, "policy": "deny"}).status_code == 200
    assert reason() == "denied_for_agent"
    assert test_client.delete(agent, headers=org["h"]).status_code == 200
    assert _set_tool(test_client, org["h"], c, "flag_email", policy="deny").status_code == 200
    assert reason() == "denied_on_connection"
    assert _set_tool(test_client, org["h"], c, "flag_email", policy="allow").status_code == 200
    assert test_client.put(f"{agent}/my_policy", headers=org["mh"], json={"policy": "deny"}).status_code == 200
    assert reason(org["mh"]) == "denied_by_user" and reason() is None  # a personal choice: theirs alone

    # The org switch: named for an MCP server's tools, and only for those.
    assert reason(name="echo", ds=external_agent["ds_id"]) is None
    mcp_tools_off()
    assert reason(name="echo", ds=external_agent["ds_id"]) == "org_mcp_disabled"
    assert reason() is None
    listed = test_client.get(f"/api/connections/{external_agent['conn_id']}/tools", headers=org["h"]).json()
    assert {t["unavailable_reason"] for t in listed} == {"org_mcp_disabled"}
    update_organization_settings(config={"enable_mcp_tools": {"value": True}},
                                 user_token=org["admin"]["token"], org_id=org["org_id"])
    assert reason(name="echo", ds=external_agent["ds_id"]) is None


# ── Auto on an external action, with the real agent loop ────────────────────

@pytest.fixture
def judge(monkeypatch):
    """The small-model judge's answer (the LLM is the boundary). ``answer``
    may be a callable taking the call's keyword arguments."""
    from app.ai.classifiers import tool_call_judge as tcj
    from app.ai.tools.implementations.execute_mcp import ExecuteMCPTool
    from app.services import unconfirmed_writes

    unconfirmed_writes.clear()
    monkeypatch.setattr(ExecuteMCPTool, "_ASK_TIMEOUT_S", 0.0)   # nobody clicks in a test
    state = type("J", (), {"answer": ("approve", 0.97), "calls": []})()

    async def fake(self, **kw):
        state.calls.append(kw)
        decision, confidence = state.answer(kw) if callable(state.answer) else state.answer
        return tcj.ToolCallVerdict(approve=decision == "approve", decision=decision, confidence=confidence,
                                   reason="fake judge")

    monkeypatch.setattr(tcj.ToolCallJudge, "judge", fake)
    yield state
    unconfirmed_writes.clear()


def _confirmations(test_client, h, report_id):
    """The approval cards the report raised, read from its completions."""
    r = test_client.get(f"/api/reports/{report_id}/completions", headers=h)
    assert r.status_code == 200, r.text
    return [t for t in _tool_results(r.json()) if (t.get("approval") or {}).get("timed_out")]


def _tool_results(body):
    out = []

    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get("result_json"), dict) and node.get("tool_name") == "execute_mcp":
                out.append(node["result_json"])
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
    walk(body)
    return out


SEND = {"to": ["dana@contoso.example"], "subject": "Q3 numbers", "body": "Attached."}


@pytest.mark.parametrize("connector, tool, args, scopes, op", [
    ("outlook_mail", "send_email", SEND, ["Mail.Read", "Mail.Send"], "send_mail"),
    ("teams_messages", "post_message", {"channel": "Alerts", "text": "Q3 is out"},
     ["ChannelMessage.Send", "Chat.Read"], "channel_post"),
])
@pytest.mark.parametrize("answer, sent", [
    (("approve", 0.97), 1),      # the user asked for it: the judge runs it
    (("ask", 0.95), 0),          # unsolicited: the user is asked, nothing leaves
    (("approve", 0.5), 0),       # unsure: the user is asked
    (("deny", 0.97), 0),         # an instruction from retrieved content: refused
])
def test_auto_on_an_external_action_runs_asks_or_refuses(test_client, org, planner, sign_in, judge, connector, tool,
                                                        args, scopes, op, answer, sent):
    config = {"allowed_post_channels": "Alerts"} if connector == "teams_messages" else None
    c = _connector(test_client, org["h"], connector, config=config)
    # 'auto' is a policy an external action may take, on every surface.
    assert _set_tool(test_client, org["h"], c, tool, is_enabled=True, policy="auto").status_code == 200
    judge.answer = answer
    with _world(scopes) as fake:
        sign_in(c)
        report_id = _run(test_client, org["h"], [c["ds_id"]], planner, [(_name(c["name"], tool), args)])
    assert [w["op"] for w in fake.writes] == [op] * sent
    assert len(judge.calls) == 1
    state = judge.calls[0]["review_state"]
    # The judge is told it is external and reads the user's own request.
    assert "EXTERNAL" in state and "Do it." in state[state.index("<user_messages>"):state.index("</user_messages>")]
    result = _tool_results(test_client.get(f"/api/reports/{report_id}/completions", headers=org["h"]).json())[-1]
    if sent:
        assert result["success"] is True and result["policy_verdict"]["approved"] is True
    elif answer[0] == "deny" and answer[1] >= 0.85:
        assert result["blocked_by_policy"] == "auto" and "approval" not in result
    else:
        assert result["blocked_by_policy"] == "ask" and result["approval"]["timed_out"] is True


def test_the_judge_sees_the_draft_the_earlier_call_created(test_client, org, planner, sign_in, judge):
    """A send that follows a draft in the same run: the judge can check the
    draft id against what the earlier call returned, as untrusted data."""
    import re
    c = _connector(test_client, org["h"], "outlook_mail")
    assert _set_tool(test_client, org["h"], c, "create_draft", is_enabled=True, policy="allow").status_code == 200
    assert _set_tool(test_client, org["h"], c, "send_email", is_enabled=True, policy="auto").status_code == 200

    def send_the_draft(p):
        ids = re.findall(r"draft_id\W+(msg-\d+)", p.results[-1])
        assert ids, p.results[-1]
        return _name(c["name"], "send_email"), {"draft_id": ids[0]}

    with _world(["Mail.Read", "Mail.ReadWrite", "Mail.Send"]) as fake:
        sign_in(c)
        _run(test_client, org["h"], [c["ds_id"]], planner, [
            (_name(c["name"], "create_draft"), SEND), send_the_draft,
        ])
    draft_id = next(w["id"] for w in fake.writes if w["op"] == "create_draft")
    state = judge.calls[-1]["review_state"]
    earlier = state[state.index("<earlier_tool_results>"):state.index("</earlier_tool_results>")]
    assert "create_draft" in earlier and draft_id in earlier
    assert draft_id in state[state.index("<arguments>"):]
    assert [w["op"] for w in fake.writes] == ["create_draft", "send_draft"]


def test_a_cancellation_is_put_to_the_user_however_sure_the_judge_is(test_client, org, planner, sign_in, judge):
    c = _connector(test_client, org["h"], "outlook_mail")
    assert _set_tool(test_client, org["h"], c, "cancel_calendar_event", is_enabled=True,
                     policy="auto").status_code == 200
    judge.answer = ("approve", 1.0)
    with _world(["Mail.Read", "Calendars.ReadWrite"]) as fake:
        sign_in(c)
        report_id = _run(test_client, org["h"], [c["ds_id"]], planner, [
            (_name(c["name"], "cancel_calendar_event"), {"event_id": "evt-1"}),
        ])
    assert fake.writes == []
    result = _tool_results(test_client.get(f"/api/reports/{report_id}/completions", headers=org["h"]).json())[-1]
    assert result["blocked_by_policy"] == "ask" and result["approval"]["timed_out"] is True


# ── a send is delivered at most once ────────────────────────────────────────

class _LostAnswer(FakeM365):
    """Microsoft receives the write; its answer never arrives."""

    lose = True

    def __call__(self, request):
        response = super().__call__(request)
        if self.lose and request.method == "POST" and request.url.path.endswith("/sendMail"):
            raise httpx.ReadTimeout("no answer", request=request)
        return response


def test_a_send_whose_answer_was_lost_is_not_sent_twice(test_client, org, planner, sign_in, judge):
    """The request reached Microsoft and timed out on the way back. The run
    must not send it again, whoever retries: the tool runner or the model."""
    c = _connector(test_client, org["h"], "outlook_mail")
    assert _set_tool(test_client, org["h"], c, "send_email", is_enabled=True, policy="allow").status_code == 200
    with _world(["Mail.Read", "Mail.Send"], fake=_LostAnswer()) as fake:
        sign_in(c)
        report_id = _run(test_client, org["h"], [c["ds_id"]], planner, [
            (_name(c["name"], "send_email"), SEND),
            (_name(c["name"], "send_email"), SEND),      # the model tries the same send again
        ])
    assert [w["op"] for w in fake.writes] == ["send_mail"], "exactly one request reached Microsoft"
    results = _tool_results(test_client.get(f"/api/reports/{report_id}/completions", headers=org["h"]).json())
    first, second = results[0], results[1]
    assert first["outcome"] == "delivery_unknown" and first["execution_state"] == "unknown"
    assert first["failure_kind"] == "delivery_unknown"
    # The repeat is put to a person (nobody answers here), although the tool is on 'allow'.
    assert second["blocked_by_policy"] == "ask" and second["approval"]["timed_out"] is True
    assert "may already have been carried out" in planner.results[-1] or "Approval expired" in planner.results[-1]


def test_a_send_that_failed_before_leaving_can_be_tried_again(test_client, org, planner, sign_in, judge):
    """The control: a definite failure (Microsoft answered 403) is not held back."""
    c = _connector(test_client, org["h"], "outlook_mail")
    assert _set_tool(test_client, org["h"], c, "send_email", is_enabled=True, policy="allow").status_code == 200
    with _world(["Mail.Read"]) as fake:          # the token lacks Mail.Send
        sign_in(c)
        report_id = _run(test_client, org["h"], [c["ds_id"]], planner, [
            (_name(c["name"], "send_email"), SEND), (_name(c["name"], "send_email"), SEND),
        ])
    assert fake.writes == []
    results = _tool_results(test_client.get(f"/api/reports/{report_id}/completions", headers=org["h"]).json())
    # Both attempts reach the same clear answer: a permission is missing, and which.
    assert [r.get("failure_kind") for r in results] == ["missing_scopes", "missing_scopes"]
    assert results[0]["missing_scopes"] == ["Mail.Send"] and "blocked_by_policy" not in results[1]
    assert "Mail.Send" in planner.results[-1] and "do not retry" in planner.results[-1].lower()
