"""RBAC + per-user policy tests for agent (data source) MCP/custom-API tools.

Covers the three policy layers and who may write each one:

  * ConnectionTool.policy            — org default, admin ('manage_connections')
  * DataSourceConnectionTool.policy  — per-agent overlay, agent admin ('manage')
  * UserConnectionToolPreference     — per-user, any member with 'view'

plus the resolution invariants (user preference wins, admin deny is absolute),
gateway enforcement of the user layer, the 'ask' confirmation endpoint's
authorization, and the refresh-tools empty-result guard.
"""

import asyncio
import contextlib
import json
import uuid

import pytest
from unittest.mock import patch

from tests.mocks.mock_mcp_server import MockToolProviderClient
from tests.fixtures.http import auth_headers as _headers


@contextlib.contextmanager
def _patch_provider(mock=None):
    """Patch ConnectionService.construct_client to return an in-process mock."""
    client = mock or MockToolProviderClient()

    async def _construct(self, db, connection, current_user=None, **kwargs):
        return client

    with patch(
        "app.services.connection_service.ConnectionService.construct_client",
        _construct,
    ):
        yield client


def _setup_agent_with_tools(
    *, create_user, login_user, whoami, enable_mcp,
    create_mcp_connection, create_domain_from_connection, test_client,
):
    """Admin + org + MCP connection with discovered tools + public agent."""
    user = create_user()
    token = login_user(user["email"], user["password"])
    info = whoami(token)
    org_id = info["organizations"][0]["id"]
    enable_mcp(user_token=token, org_id=org_id)

    conn = create_mcp_connection(
        name=f"Mock MCP {uuid.uuid4().hex[:6]}",
        server_url="http://mock:3000/mcp",
        user_token=token, org_id=org_id,
    )
    with _patch_provider():
        r = test_client.post(
            f"/api/connections/{conn['id']}/refresh-tools",
            headers=_headers(token, org_id),
        )
        assert r.status_code == 200, r.text

    ds = create_domain_from_connection(
        name=f"Mock Agent {uuid.uuid4().hex[:6]}", connection_id=conn["id"],
        user_token=token, org_id=org_id, is_public=True,
    )
    return {
        "admin_token": token, "admin_user_id": info["id"], "org_id": org_id,
        "conn_id": conn["id"], "ds_id": str(ds["id"]),
    }


def _get_tools(test_client, ds_id, token, org_id):
    r = test_client.get(f"/api/data_sources/{ds_id}/tools", headers=_headers(token, org_id))
    assert r.status_code == 200, r.text
    return {t["name"]: t for t in r.json()}


# ────────────────────────────────────────────────────────────────────────
# Admin layers: only admins may write; values are validated + normalized
# ────────────────────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_admin_tool_policy_write_is_admin_only_and_normalized(
    create_user, login_user, whoami, enable_mcp,
    create_mcp_connection, create_domain_from_connection,
    invite_user_to_org, test_client,
):
    ctx = _setup_agent_with_tools(
        create_user=create_user, login_user=login_user, whoami=whoami,
        enable_mcp=enable_mcp, create_mcp_connection=create_mcp_connection,
        create_domain_from_connection=create_domain_from_connection,
        test_client=test_client,
    )
    admin, org_id, ds_id, conn_id = ctx["admin_token"], ctx["org_id"], ctx["ds_id"], ctx["conn_id"]
    member = invite_user_to_org(org_id=org_id, admin_token=admin)

    tools = _get_tools(test_client, ds_id, admin, org_id)
    echo = tools["echo"]

    # Admin sets the per-agent overlay to 'ask'.
    r = test_client.put(
        f"/api/data_sources/{ds_id}/tools/{echo['id']}",
        json={"policy": "ask"}, headers=_headers(admin, org_id),
    )
    assert r.status_code == 200, r.text
    assert r.json()["policy"] == "ask"
    assert r.json()["effective_policy"] == "ask"

    # Legacy 'confirm' is accepted and normalized to 'ask'.
    r = test_client.put(
        f"/api/data_sources/{ds_id}/tools/{echo['id']}",
        json={"policy": "confirm"}, headers=_headers(admin, org_id),
    )
    assert r.status_code == 200, r.text
    assert r.json()["policy"] == "ask"

    # 'auto' is a valid admin policy.
    r = test_client.put(
        f"/api/data_sources/{ds_id}/tools/{echo['id']}",
        json={"policy": "auto"}, headers=_headers(admin, org_id),
    )
    assert r.status_code == 200, r.text
    assert r.json()["policy"] == "auto"

    # Garbage is rejected at both admin layers.
    r = test_client.put(
        f"/api/data_sources/{ds_id}/tools/{echo['id']}",
        json={"policy": "yolo"}, headers=_headers(admin, org_id),
    )
    assert r.status_code == 400
    r = test_client.put(
        f"/api/connections/{conn_id}/tools/{echo['id']}",
        json={"policy": "yolo"}, headers=_headers(admin, org_id),
    )
    assert r.status_code == 400

    # A regular member can READ the agent's tools (read-only view)...
    member_tools = _get_tools(test_client, ds_id, member["token"], org_id)
    assert "echo" in member_tools

    # ...but cannot write the overlay, reset it, or touch connection defaults.
    r = test_client.put(
        f"/api/data_sources/{ds_id}/tools/{echo['id']}",
        json={"is_enabled": False}, headers=_headers(member["token"], org_id),
    )
    assert r.status_code == 403
    r = test_client.put(
        f"/api/data_sources/{ds_id}/tools/{echo['id']}",
        json={"policy": "allow"}, headers=_headers(member["token"], org_id),
    )
    assert r.status_code == 403
    r = test_client.delete(
        f"/api/data_sources/{ds_id}/tools/{echo['id']}",
        headers=_headers(member["token"], org_id),
    )
    assert r.status_code == 403
    r = test_client.put(
        f"/api/connections/{conn_id}/tools/{echo['id']}",
        json={"policy": "deny"}, headers=_headers(member["token"], org_id),
    )
    assert r.status_code == 403


# ────────────────────────────────────────────────────────────────────────
# Per-user layer: any member manages their own; deny stays absolute
# ────────────────────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_member_sets_own_policy_and_admin_deny_is_absolute(
    create_user, login_user, whoami, enable_mcp,
    create_mcp_connection, create_domain_from_connection,
    invite_user_to_org, test_client,
):
    ctx = _setup_agent_with_tools(
        create_user=create_user, login_user=login_user, whoami=whoami,
        enable_mcp=enable_mcp, create_mcp_connection=create_mcp_connection,
        create_domain_from_connection=create_domain_from_connection,
        test_client=test_client,
    )
    admin, org_id, ds_id = ctx["admin_token"], ctx["org_id"], ctx["ds_id"]
    member = invite_user_to_org(org_id=org_id, admin_token=admin)

    tools = _get_tools(test_client, ds_id, member["token"], org_id)
    echo = tools["echo"]
    assert echo["user_policy"] is None
    assert echo["effective_policy"] == echo["policy"]

    # Member sets their own policy (view permission is enough).
    r = test_client.put(
        f"/api/data_sources/{ds_id}/tools/{echo['id']}/my_policy",
        json={"policy": "ask"}, headers=_headers(member["token"], org_id),
    )
    assert r.status_code == 200, r.text
    assert r.json()["user_policy"] == "ask"
    assert r.json()["effective_policy"] == "ask"
    # The admin policy itself is untouched.
    assert r.json()["policy"] == echo["policy"]

    # Preference is scoped to the member — the admin still sees no user_policy.
    admin_view = _get_tools(test_client, ds_id, admin, org_id)
    assert admin_view["echo"]["user_policy"] is None
    assert admin_view["echo"]["effective_policy"] == admin_view["echo"]["policy"]

    # Member can relax an admin 'ask' to 'allow' for themselves...
    r = test_client.put(
        f"/api/data_sources/{ds_id}/tools/{echo['id']}",
        json={"policy": "ask"}, headers=_headers(admin, org_id),
    )
    assert r.status_code == 200
    r = test_client.put(
        f"/api/data_sources/{ds_id}/tools/{echo['id']}/my_policy",
        json={"policy": "allow"}, headers=_headers(member["token"], org_id),
    )
    assert r.status_code == 200
    assert r.json()["policy"] == "ask"
    assert r.json()["effective_policy"] == "allow"

    # ...but an admin 'deny' is absolute regardless of the user preference.
    r = test_client.put(
        f"/api/data_sources/{ds_id}/tools/{echo['id']}",
        json={"policy": "deny"}, headers=_headers(admin, org_id),
    )
    assert r.status_code == 200
    member_view = _get_tools(test_client, ds_id, member["token"], org_id)
    assert member_view["echo"]["user_policy"] == "allow"
    assert member_view["echo"]["effective_policy"] == "deny"

    # Reset reverts to the admin policy.
    r = test_client.delete(
        f"/api/data_sources/{ds_id}/tools/{echo['id']}/my_policy",
        headers=_headers(member["token"], org_id),
    )
    assert r.status_code == 200
    assert r.json()["user_policy"] is None
    assert r.json()["effective_policy"] == "deny"

    # Garbage user policy is rejected.
    r = test_client.put(
        f"/api/data_sources/{ds_id}/tools/{echo['id']}/my_policy",
        json={"policy": "whatever"}, headers=_headers(member["token"], org_id),
    )
    assert r.status_code == 400


# ────────────────────────────────────────────────────────────────────────
# Gateway enforcement of the user layer (BOW-as-MCP-server path)
# ────────────────────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_gateway_enforces_user_preference(
    create_user, login_user, whoami, create_api_key, enable_mcp,
    create_mcp_connection, create_domain_from_connection, test_client,
):
    ctx = _setup_agent_with_tools(
        create_user=create_user, login_user=login_user, whoami=whoami,
        enable_mcp=enable_mcp, create_mcp_connection=create_mcp_connection,
        create_domain_from_connection=create_domain_from_connection,
        test_client=test_client,
    )
    admin, org_id, ds_id = ctx["admin_token"], ctx["org_id"], ctx["ds_id"]
    api_key = create_api_key(user_token=admin, org_id=org_id)["key"]

    def gateway_call(name, arguments):
        payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": name, "arguments": arguments}}
        resp = test_client.post("/api/mcp", json=payload, headers={"X-API-Key": api_key})
        assert resp.status_code == 200, resp.text
        return json.loads(resp.json()["result"]["content"][0]["text"])

    tools = _get_tools(test_client, ds_id, admin, org_id)
    echo = tools["echo"]
    assert echo["policy"] == "allow"

    # Baseline: the call goes through.
    with _patch_provider():
        out = gateway_call("execute_mcp", {
            "data_source_id": ds_id, "tool_name": "echo",
            "arguments": {"message": "hi"},
        })
    assert out["success"] is True

    # The caller's own 'deny' preference blocks the call even though the
    # admin policy is 'allow'.
    r = test_client.put(
        f"/api/data_sources/{ds_id}/tools/{echo['id']}/my_policy",
        json={"policy": "deny"}, headers=_headers(admin, org_id),
    )
    assert r.status_code == 200
    with _patch_provider():
        out = gateway_call("execute_mcp", {
            "data_source_id": ds_id, "tool_name": "echo",
            "arguments": {"message": "hi"},
        })
    assert out["success"] is False
    assert "policy" in out["error_message"].lower()

    # 'auto' fails closed when no LLM model is configured for the judge.
    r = test_client.put(
        f"/api/data_sources/{ds_id}/tools/{echo['id']}/my_policy",
        json={"policy": "auto"}, headers=_headers(admin, org_id),
    )
    assert r.status_code == 200
    with _patch_provider():
        out = gateway_call("execute_mcp", {
            "data_source_id": ds_id, "tool_name": "echo",
            "arguments": {"message": "hi"},
        })
    assert out["success"] is False


# ────────────────────────────────────────────────────────────────────────
# 'ask' confirmation endpoint: authorization + remembered preference
# ────────────────────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_mcp_confirmation_endpoint_authz_and_remember(
    create_user, login_user, whoami, enable_mcp,
    create_mcp_connection, create_domain_from_connection,
    invite_user_to_org, test_client,
):
    from app.ai.tools.confirmation import (
        PENDING_CONFIRMATIONS,
        discard_confirmation,
        register_confirmation,
    )

    ctx = _setup_agent_with_tools(
        create_user=create_user, login_user=login_user, whoami=whoami,
        enable_mcp=enable_mcp, create_mcp_connection=create_mcp_connection,
        create_domain_from_connection=create_domain_from_connection,
        test_client=test_client,
    )
    admin, admin_user_id = ctx["admin_token"], ctx["admin_user_id"]
    org_id, ds_id = ctx["org_id"], ctx["ds_id"]
    member = invite_user_to_org(org_id=org_id, admin_token=admin)

    tools = _get_tools(test_client, ds_id, admin, org_id)
    echo = tools["echo"]
    completion_id = str(uuid.uuid4())
    confirmation_id = str(uuid.uuid4())

    # Register a pending confirmation the way execute_mcp does mid-run.
    loop = asyncio.new_event_loop()
    try:
        future = loop.run_until_complete(_register(
            register_confirmation, confirmation_id, {
                "kind": "mcp_tool_policy",
                "user_id": admin_user_id,
                "connection_tool_id": echo["id"],
                "completion_ids": [completion_id],
                "tool_name": "echo",
            },
        ))

        url = f"/api/completions/{completion_id}/mcp_tool_confirmations/{confirmation_id}"

        # Another user cannot resolve someone else's approval.
        r = test_client.post(url, json={"approved": True, "remember": True},
                             headers=_headers(member["token"], org_id))
        assert r.status_code == 403

        # A mismatched completion id is rejected.
        r = test_client.post(
            f"/api/completions/{uuid.uuid4()}/mcp_tool_confirmations/{confirmation_id}",
            json={"approved": True}, headers=_headers(admin, org_id),
        )
        assert r.status_code == 404

        # The run owner approves with remember → resolves the future AND
        # persists their preference.
        r = test_client.post(url, json={"approved": True, "remember": True},
                             headers=_headers(admin, org_id))
        assert r.status_code == 200, r.text
        # The future also carries WHO resolved it (rendered as "Allowed by
        # {name}" in the UI) — assert the decision fields and the resolver.
        resolved = future.result()
        assert resolved["approved"] is True
        assert resolved["remember"] is True
        assert resolved["resolved_by_user_id"] == str(admin_user_id)
        assert resolved["resolved_by_name"]
        assert confirmation_id not in PENDING_CONFIRMATIONS or PENDING_CONFIRMATIONS[confirmation_id].done()

        admin_view = _get_tools(test_client, ds_id, admin, org_id)
        assert admin_view["echo"]["user_policy"] == "allow"

        # An unknown confirmation id 404s.
        r = test_client.post(
            f"/api/completions/{completion_id}/mcp_tool_confirmations/{uuid.uuid4()}",
            json={"approved": False}, headers=_headers(admin, org_id),
        )
        assert r.status_code == 404
    finally:
        discard_confirmation(confirmation_id)
        loop.close()


async def _register(register_confirmation, confirmation_id, meta):
    return register_confirmation(confirmation_id, meta)


# ────────────────────────────────────────────────────────────────────────
# bulk tool actions (/agents/[id]/tools)
# ────────────────────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_bulk_agent_tool_updates(
    create_user, login_user, whoami, enable_mcp,
    create_mcp_connection, create_domain_from_connection,
    invite_user_to_org, test_client,
):
    """Bulk enable/disable, bulk policy, and bulk reset — admin-only, and
    all-or-nothing on the requested tool ids."""
    ctx = _setup_agent_with_tools(
        create_user=create_user, login_user=login_user, whoami=whoami,
        enable_mcp=enable_mcp, create_mcp_connection=create_mcp_connection,
        create_domain_from_connection=create_domain_from_connection,
        test_client=test_client,
    )
    admin, org_id, ds_id = ctx["admin_token"], ctx["org_id"], ctx["ds_id"]
    member = invite_user_to_org(org_id=org_id, admin_token=admin)

    tools = _get_tools(test_client, ds_id, admin, org_id)
    ids = [t["id"] for t in tools.values()]
    assert len(ids) >= 3
    url = f"/api/data_sources/{ds_id}/tools/batch"

    # A member without 'manage' cannot bulk-write the admin layer.
    r = test_client.post(  # (also proves /batch isn't parsed as a tool id)
        f"{url}/reset", json={"tool_ids": ids}, headers=_headers(member["token"], org_id),
    )
    assert r.status_code == 403
    r = test_client.put(url, json={"tool_ids": ids, "policy": "deny"},
                        headers=_headers(member["token"], org_id))
    assert r.status_code == 403

    # Disable everything in one call.
    r = test_client.put(url, json={"tool_ids": ids, "is_enabled": False},
                        headers=_headers(admin, org_id))
    assert r.status_code == 200, r.text
    assert len(r.json()) == len(ids)
    assert all(row["is_enabled"] is False for row in r.json())
    # …and the policy the caller didn't touch keeps the connection default.
    assert all(row["policy"] == row["default_policy"] for row in r.json())
    after = _get_tools(test_client, ds_id, admin, org_id)
    assert all(not t["is_enabled"] for t in after.values())

    # Bulk policy on a subset only.
    subset = ids[:2]
    r = test_client.put(url, json={"tool_ids": subset, "policy": "ask"},
                        headers=_headers(admin, org_id))
    assert r.status_code == 200, r.text
    assert {row["policy"] for row in r.json()} == {"ask"}
    after = _get_tools(test_client, ds_id, admin, org_id)
    assert sum(1 for t in after.values() if t["policy"] == "ask") == len(subset)

    # Legacy value normalizes; an unknown one is rejected outright.
    r = test_client.put(url, json={"tool_ids": subset, "policy": "confirm"},
                        headers=_headers(admin, org_id))
    assert r.status_code == 200 and {row["policy"] for row in r.json()} == {"ask"}
    r = test_client.put(url, json={"tool_ids": subset, "policy": "nope"},
                        headers=_headers(admin, org_id))
    assert r.status_code == 400
    r = test_client.put(url, json={"tool_ids": subset}, headers=_headers(admin, org_id))
    assert r.status_code == 400  # neither field given
    r = test_client.put(url, json={"tool_ids": [], "is_enabled": True},
                        headers=_headers(admin, org_id))
    assert r.status_code == 400

    # A tool from outside the agent aborts the whole call.
    r = test_client.put(
        url, json={"tool_ids": ids + [str(uuid.uuid4())], "is_enabled": True},
        headers=_headers(admin, org_id),
    )
    assert r.status_code == 404
    still = _get_tools(test_client, ds_id, admin, org_id)
    assert all(not t["is_enabled"] for t in still.values()), "partial write leaked"

    # Bulk reset drops the overlays; everything returns to connection defaults.
    r = test_client.post(f"{url}/reset", json={"tool_ids": ids},
                         headers=_headers(admin, org_id))
    assert r.status_code == 200, r.text
    assert all(row["has_overlay"] is False for row in r.json())
    reset = _get_tools(test_client, ds_id, admin, org_id)
    assert all(t["is_enabled"] == t["default_is_enabled"] for t in reset.values())
    assert all(t["policy"] == t["default_policy"] for t in reset.values())


@pytest.mark.e2e
def test_bulk_my_tool_policy(
    create_user, login_user, whoami, enable_mcp,
    create_mcp_connection, create_domain_from_connection,
    invite_user_to_org, test_client,
):
    """Any member who can view the agent may bulk-set (and clear) their own
    policy, without touching the admin layer or anyone else's preference."""
    ctx = _setup_agent_with_tools(
        create_user=create_user, login_user=login_user, whoami=whoami,
        enable_mcp=enable_mcp, create_mcp_connection=create_mcp_connection,
        create_domain_from_connection=create_domain_from_connection,
        test_client=test_client,
    )
    admin, org_id, ds_id = ctx["admin_token"], ctx["org_id"], ctx["ds_id"]
    member = invite_user_to_org(org_id=org_id, admin_token=admin)
    ids = [t["id"] for t in _get_tools(test_client, ds_id, admin, org_id).values()]
    url = f"/api/data_sources/{ds_id}/tools/batch/my_policy"

    r = test_client.put(url, json={"tool_ids": ids, "policy": "ask"},
                        headers=_headers(member["token"], org_id))
    assert r.status_code == 200, r.text
    assert {row["user_policy"] for row in r.json()} == {"ask"}
    assert {row["effective_policy"] for row in r.json()} == {"ask"}
    # The admin layer is untouched, and so is the admin's own view.
    assert {row["policy"] for row in r.json()} == {"allow"}
    assert all(
        t["user_policy"] is None
        for t in _get_tools(test_client, ds_id, admin, org_id).values()
    )

    # An empty policy clears the preference.
    r = test_client.put(url, json={"tool_ids": ids, "policy": ""},
                        headers=_headers(member["token"], org_id))
    assert r.status_code == 200, r.text
    assert {row["user_policy"] for row in r.json()} == {None}

    r = test_client.put(url, json={"tool_ids": ids, "policy": "bogus"},
                        headers=_headers(member["token"], org_id))
    assert r.status_code == 400


def _connection_tool(test_client, ctx, tool_id, **body):
    r = test_client.put(f"/api/connections/{ctx['conn_id']}/tools/{tool_id}", json=body,
                        headers=_headers(ctx["admin_token"], ctx["org_id"]))
    assert r.status_code == 200, r.text


@pytest.fixture
def tools_agent(create_user, login_user, whoami, enable_mcp, create_mcp_connection,
                create_domain_from_connection, test_client):
    return _setup_agent_with_tools(
        create_user=create_user, login_user=login_user, whoami=whoami,
        enable_mcp=enable_mcp, create_mcp_connection=create_mcp_connection,
        create_domain_from_connection=create_domain_from_connection, test_client=test_client,
    )


@pytest.mark.e2e
def test_a_tool_off_on_the_connection_is_never_switched_on_by_an_agent(test_client, tools_agent):
    """Neither now (every answer says it is off) nor later: turning it on at
    the connection must not reveal a switch-on that was never in effect."""
    ctx = tools_agent
    h, base = _headers(ctx["admin_token"], ctx["org_id"]), f"/api/data_sources/{ctx['ds_id']}/tools"
    off, *rest = [t["id"] for t in _get_tools(test_client, ctx["ds_id"], ctx["admin_token"], ctx["org_id"]).values()]
    r = test_client.put(f"{base}/batch", json={"tool_ids": [off, *rest], "is_enabled": False}, headers=h)
    assert r.status_code == 200, r.text
    _connection_tool(test_client, ctx, off, is_enabled=False)

    r = test_client.put(f"{base}/{off}", json={"is_enabled": True}, headers=h)
    assert r.status_code == 400 and r.json()["error_code"] == "tool.off_on_connection", r.text
    # Another setting still saves, and the answer is the state runs use.
    r = test_client.put(f"{base}/{off}", json={"policy": "ask"}, headers=h)
    assert r.status_code == 200 and (r.json()["policy"], r.json()["is_enabled"]) == ("ask", False), r.text

    # In a selection it is skipped; the others are switched on.
    r = test_client.put(f"{base}/batch", json={"tool_ids": [off, *rest], "is_enabled": True}, headers=h)
    assert r.status_code == 200, r.text
    assert {row["id"] for row in r.json() if row["is_enabled"]} == set(rest)

    _connection_tool(test_client, ctx, off, is_enabled=True)
    tools = _get_tools(test_client, ctx["ds_id"], ctx["admin_token"], ctx["org_id"]).values()
    assert next(t for t in tools if t["id"] == off)["is_enabled"] is False


@pytest.mark.e2e
@pytest.mark.parametrize("bulk", [False, True])
def test_a_looser_choice_on_a_locked_tool_never_takes_effect(
    bulk, test_client, tools_agent, invite_user_to_org,
):
    """The answer shows the locked policy, only policies that will hold are
    offered, and unlocking later does not bring the looser choice to life."""
    ctx = tools_agent
    org_id, ds_id = ctx["org_id"], ctx["ds_id"]
    member = invite_user_to_org(org_id=org_id, admin_token=ctx["admin_token"])["token"]
    admin = ctx["admin_token"]
    tool_id = next(iter(_get_tools(test_client, ds_id, admin, org_id).values()))["id"]
    _connection_tool(test_client, ctx, tool_id, policy="ask", policy_locked=True)

    def choose(token, policy, mine):
        base, suffix = f"/api/data_sources/{ds_id}/tools", "/my_policy" if mine else ""
        url, body = (f"{base}/batch{suffix}", {"tool_ids": [tool_id], "policy": policy}) if bulk \
            else (f"{base}/{tool_id}{suffix}", {"policy": policy})
        r = test_client.put(url, json=body, headers=_headers(token, org_id))
        assert r.status_code == 200, r.text
        return r.json()[0] if bulk else r.json()

    row = choose(admin, "allow", mine=False)
    assert row["policy"] == "ask" and set(row["allowed_policies"]) == {"ask", "deny"}
    row = choose(member, "allow", mine=True)
    assert row["effective_policy"] == row["user_policy"] == "ask"
    assert set(row["my_allowed_policies"]) == {"ask", "deny"}

    _connection_tool(test_client, ctx, tool_id, policy_locked=False)
    for token in (admin, member):
        row = next(t for t in _get_tools(test_client, ds_id, token, org_id).values() if t["id"] == tool_id)
        assert row["effective_policy"] == "ask"
        assert "allow" in row["allowed_policies"] and "allow" in row["my_allowed_policies"]


@pytest.mark.e2e
def test_a_lock_placed_after_a_personal_choice_overrules_it(test_client, tools_agent, invite_user_to_org):
    """The member's row tells the two apart, and the choice can be cleared."""
    ctx = tools_agent
    org_id, ds_id = ctx["org_id"], ctx["ds_id"]
    member = invite_user_to_org(org_id=org_id, admin_token=ctx["admin_token"])["token"]
    tool_id = next(iter(_get_tools(test_client, ds_id, member, org_id).values()))["id"]
    url = f"/api/data_sources/{ds_id}/tools/{tool_id}/my_policy"
    assert test_client.put(url, json={"policy": "allow"}, headers=_headers(member, org_id)).status_code == 200
    _connection_tool(test_client, ctx, tool_id, policy="ask", policy_locked=True)

    row = next(t for t in _get_tools(test_client, ds_id, member, org_id).values() if t["id"] == tool_id)
    assert (row["user_policy"], row["effective_policy"]) == ("allow", "ask")
    assert set(row["my_allowed_policies"]) == {"ask", "deny"}
    row = test_client.delete(url, headers=_headers(member, org_id)).json()
    assert (row["user_policy"], row["effective_policy"]) == (None, "ask")


@pytest.mark.e2e
def test_bulk_audit_records_what_was_stored(test_client, tools_agent, alembic_config):
    """Not only what was asked: a skipped enable and a policy held back by the
    connection's lock are told apart from the changes that were made."""
    from sqlalchemy import select
    from app.ee.audit.models import AuditLog

    ctx = tools_agent
    h, base = _headers(ctx["admin_token"], ctx["org_id"]), f"/api/data_sources/{ctx['ds_id']}/tools/batch"
    off, locked = [t["id"] for t in _get_tools(
        test_client, ctx["ds_id"], ctx["admin_token"], ctx["org_id"]).values()][:2]
    _connection_tool(test_client, ctx, off, is_enabled=False)
    _connection_tool(test_client, ctx, locked, policy="ask", policy_locked=True)

    def logged(suffix, **body):
        r = test_client.put(base + suffix, json=body, headers=h)
        assert r.status_code == 200, r.text
        engine = _sync_engine(alembic_config)
        action = "data_source.tool_user_policy_bulk_updated" if suffix else "data_source.tool_overlay_bulk_updated"
        with engine.connect() as conn:
            details = conn.execute(select(AuditLog.__table__.c.details).where(
                AuditLog.__table__.c.action == action).order_by(AuditLog.__table__.c.created_at.desc())).scalars().first()
        engine.dispose()
        return details

    d = logged("", tool_ids=[off], is_enabled=True)
    assert d["requested"] == {"tool_ids": [off], "is_enabled": True, "policy": None}
    assert d["applied"] == {"count": 0, "is_enabled": {}, "policy": {}}
    assert d["skipped"] == {"off_on_connection": [off]}

    d = logged("", tool_ids=[off, locked], is_enabled=True, policy="allow")
    assert d["applied"] == {"count": 2, "is_enabled": {"true": [locked]}, "policy": {"allow": [off], "ask": [locked]}}
    assert d["skipped"] == {"off_on_connection": [off]}

    d = logged("/my_policy", tool_ids=[off, locked], policy="allow")
    assert d["requested"]["policy"] == "allow"
    assert d["applied"] == {"count": 2, "policy": {"allow": [off], "ask": [locked]}}


# ────────────────────────────────────────────────────────────────────────
# 'ask' approvals must resolve from any worker
# ────────────────────────────────────────────────────────────────────────

def _sync_engine(alembic_config):
    from sqlalchemy import create_engine

    return create_engine(alembic_config.get_main_option("sqlalchemy.url"))


def _insert_confirmation(alembic_config, **values):
    """Insert a pending tool_confirmations row the way the *other* worker's run
    would have, without registering any in-process future here."""
    from datetime import datetime, timedelta

    from app.models.tool_confirmation import ToolConfirmation

    engine = _sync_engine(alembic_config)
    row = {
        "kind": "mcp_tool_policy",
        "status": ToolConfirmation.STATUS_PENDING,
        "created_at": datetime.utcnow(),
        "updated_at": datetime.utcnow(),
        "remember": False,
        "expires_at": datetime.utcnow() + timedelta(seconds=240),
        **values,
    }
    with engine.begin() as conn:
        conn.execute(ToolConfirmation.__table__.insert().values(**row))
    engine.dispose()


def _read_confirmation(alembic_config, confirmation_id):
    from sqlalchemy import select

    from app.models.tool_confirmation import ToolConfirmation

    engine = _sync_engine(alembic_config)
    with engine.connect() as conn:
        row = conn.execute(
            select(ToolConfirmation.__table__).where(
                ToolConfirmation.__table__.c.id == confirmation_id
            )
        ).mappings().first()
    engine.dispose()
    return dict(row) if row else None


@pytest.mark.e2e
def test_mcp_confirmation_resolves_without_local_future(
    create_user, login_user, whoami, enable_mcp,
    create_mcp_connection, create_domain_from_connection,
    invite_user_to_org, test_client, alembic_config,
):
    """The approval POST lands on a worker that never registered the run.

    That is the normal case with ``--workers > 1``: only the persisted row is
    visible here. It used to 404 (buttons did nothing, run hung until its
    timeout); it must now resolve, be idempotent on a second click, and still
    honor the authorization rules.
    """
    from app.models.tool_confirmation import ToolConfirmation

    ctx = _setup_agent_with_tools(
        create_user=create_user, login_user=login_user, whoami=whoami,
        enable_mcp=enable_mcp, create_mcp_connection=create_mcp_connection,
        create_domain_from_connection=create_domain_from_connection,
        test_client=test_client,
    )
    admin, admin_user_id = ctx["admin_token"], ctx["admin_user_id"]
    org_id, ds_id = ctx["org_id"], ctx["ds_id"]
    member = invite_user_to_org(org_id=org_id, admin_token=admin)

    echo = _get_tools(test_client, ds_id, admin, org_id)["echo"]
    completion_id = str(uuid.uuid4())
    confirmation_id = str(uuid.uuid4())
    _insert_confirmation(
        alembic_config,
        id=confirmation_id,
        organization_id=str(org_id),
        system_completion_id=completion_id,
        user_id=str(admin_user_id),
        connection_tool_id=echo["id"],
        tool_name="echo",
        arguments={"message": "hi"},
    )
    url = f"/api/completions/{completion_id}/mcp_tool_confirmations/{confirmation_id}"

    # Authorization still applies to a row-only confirmation.
    r = test_client.post(url, json={"approved": True},
                         headers=_headers(member["token"], org_id))
    assert r.status_code == 403
    r = test_client.post(
        f"/api/completions/{uuid.uuid4()}/mcp_tool_confirmations/{confirmation_id}",
        json={"approved": True}, headers=_headers(admin, org_id),
    )
    assert r.status_code == 404

    # The owner's decision is recorded even with no in-process future here.
    r = test_client.post(url, json={"approved": True, "remember": True},
                         headers=_headers(admin, org_id))
    assert r.status_code == 200, r.text
    assert r.json()["approved"] is True
    row = _read_confirmation(alembic_config, confirmation_id)
    assert row["status"] == ToolConfirmation.STATUS_APPROVED
    assert row["remember"] is True or row["remember"] == 1
    assert row["resolved_by_user_id"] == str(admin_user_id)
    assert _get_tools(test_client, ds_id, admin, org_id)["echo"]["user_policy"] == "allow"

    # A second click (or a retry) reports the decision on record.
    r = test_client.post(url, json={"approved": False, "remember": False},
                         headers=_headers(admin, org_id))
    assert r.status_code == 200, r.text
    assert r.json() == {
        "status": "ok", "approved": True, "remembered": True, "already_resolved": True,
    }
    assert _read_confirmation(alembic_config, confirmation_id)["status"] == (
        ToolConfirmation.STATUS_APPROVED
    )


@pytest.mark.e2e
def test_mcp_confirmation_expired_row_returns_410(
    create_user, login_user, whoami, enable_mcp,
    create_mcp_connection, create_domain_from_connection,
    test_client, alembic_config,
):
    """Once the run stopped waiting, a late click gets a distinct 410 so the UI
    can say 'expired' instead of leaving a dead button."""
    from app.models.tool_confirmation import ToolConfirmation

    ctx = _setup_agent_with_tools(
        create_user=create_user, login_user=login_user, whoami=whoami,
        enable_mcp=enable_mcp, create_mcp_connection=create_mcp_connection,
        create_domain_from_connection=create_domain_from_connection,
        test_client=test_client,
    )
    admin, admin_user_id = ctx["admin_token"], ctx["admin_user_id"]
    org_id, ds_id = ctx["org_id"], ctx["ds_id"]
    echo = _get_tools(test_client, ds_id, admin, org_id)["echo"]

    completion_id = str(uuid.uuid4())
    confirmation_id = str(uuid.uuid4())
    _insert_confirmation(
        alembic_config,
        id=confirmation_id,
        organization_id=str(org_id),
        system_completion_id=completion_id,
        user_id=str(admin_user_id),
        connection_tool_id=echo["id"],
        tool_name="echo",
        status=ToolConfirmation.STATUS_EXPIRED,
    )
    r = test_client.post(
        f"/api/completions/{completion_id}/mcp_tool_confirmations/{confirmation_id}",
        json={"approved": True}, headers=_headers(admin, org_id),
    )
    assert r.status_code == 410, r.text
    # An expired approval must not be turned into a remembered preference.
    assert _get_tools(test_client, ds_id, admin, org_id)["echo"]["user_policy"] is None


# ────────────────────────────────────────────────────────────────────────
# refresh-tools: complete empty catalogs differ from failed discovery
# ────────────────────────────────────────────────────────────────────────

@pytest.mark.e2e
@pytest.mark.parametrize("complete", [False, True])
def test_refresh_tools_distinguishes_empty_catalog_from_incomplete_discovery(
    create_user, login_user, whoami, enable_mcp,
    create_mcp_connection, create_domain_from_connection,
    get_connection_tools, test_client, complete,
):
    ctx = _setup_agent_with_tools(
        create_user=create_user, login_user=login_user, whoami=whoami,
        enable_mcp=enable_mcp, create_mcp_connection=create_mcp_connection,
        create_domain_from_connection=create_domain_from_connection,
        test_client=test_client,
    )
    admin, org_id, ds_id, conn_id = ctx["admin_token"], ctx["org_id"], ctx["ds_id"], ctx["conn_id"]

    tools_before = get_connection_tools(connection_id=conn_id, user_token=admin, org_id=org_id)
    assert len(tools_before) > 0
    echo = next(t for t in tools_before if t["name"] == "echo")

    # A user preference exists before the flaky refresh.
    r = test_client.put(
        f"/api/data_sources/{ds_id}/tools/{echo['id']}/my_policy",
        json={"policy": "ask"}, headers=_headers(admin, org_id),
    )
    assert r.status_code == 200

    # Only a complete, successful empty catalog authorizes removal.
    empty_provider = MockToolProviderClient()
    from app.data_sources.clients.discovery import DiscoveryResult
    empty_provider.set_tools(DiscoveryResult([], complete=complete, failures=[] if complete else ["tools/list failed"]))
    with _patch_provider(empty_provider):
        r = test_client.post(
            f"/api/connections/{conn_id}/refresh-tools",
            headers=_headers(admin, org_id),
        )
        assert r.status_code == (200 if complete else 503), r.text

    tools_after = get_connection_tools(connection_id=conn_id, user_token=admin, org_id=org_id)
    if complete:
        assert tools_after == []
        return
    assert {t["name"] for t in tools_after} == {t["name"] for t in tools_before}
    # The preference (and its FK target) survived.
    view = _get_tools(test_client, ds_id, admin, org_id)
    assert view["echo"]["user_policy"] == "ask"
    assert view["echo"]["id"] == echo["id"]
