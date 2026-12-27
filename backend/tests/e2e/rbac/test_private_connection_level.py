"""A connection's ``monitoring_level`` and the stamp it leaves on runs.

* The level starts at ``metadata`` for a personal connector (a connector type
  that each person signs in to themselves) and at ``full`` for everything
  else, databases and BI models with per-user sign-in included. Only a full
  admin changes it, the change is audited, and an organization can enforce
  ``metadata`` for every personal connector.
* A run is stamped ``content_private`` when a tool call of it names a
  connection in force at ``metadata``, before the call returns, and so is
  every later run of the same report. Runs that already used a connection are
  stamped when it becomes private. A stamp is never taken back.
"""
import uuid

import pytest

pytestmark = pytest.mark.e2e


def _headers(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


def _mailbox(create_connection, admin, name, **extra):
    return create_connection(
        name=name, type="outlook_mail", config={},
        credentials={"tenant_id": "t1", "client_id": "c1", "client_secret": "s1"},
        auth_policy="user_required", allowed_user_auth_modes=["oauth"],
        user_token=admin["token"], org_id=admin["org_id"], **extra,
    )


def _level(test_client, admin, connection_id):
    resp = test_client.get(f"/api/connections/{connection_id}", headers=_headers(admin["token"], admin["org_id"]))
    assert resp.status_code == 200, resp.text
    return resp.json()["monitoring_level"]


def _put(test_client, who, org_id, connection_id, **body):
    return test_client.put(f"/api/connections/{connection_id}", json=body, headers=_headers(who["token"], org_id))


async def _audit_rows(org_id, action):
    # The audit list API is enterprise-gated, so read the rows directly.
    from sqlalchemy import select
    from app.dependencies import async_session_maker
    from app.ee.audit.models import AuditLog

    async with async_session_maker() as db:
        rows = await db.execute(select(AuditLog).where(
            AuditLog.organization_id == str(org_id), AuditLog.action == action))
        return rows.scalars().all()


# ---------------------------------------------------------------------------
# The level
# ---------------------------------------------------------------------------

def test_personal_mailbox_with_per_user_sign_in_starts_private(test_client, bootstrap_admin, create_connection):
    admin = bootstrap_admin("level")
    conn = _mailbox(create_connection, admin, f"Mail {uuid.uuid4().hex[:6]}")
    assert conn["monitoring_level"] == "metadata"
    assert _level(test_client, admin, conn["id"]) == "metadata"
    listed = test_client.get("/api/connections", headers=_headers(admin["token"], admin["org_id"])).json()
    assert {c["id"]: c["monitoring_level"] for c in listed}[conn["id"]] == "metadata"


def test_other_connections_start_fully_monitored(test_client, bootstrap_admin, sqlite_data_source):
    admin = bootstrap_admin("level")
    agent = sqlite_data_source(name=f"wh_{uuid.uuid4().hex[:6]}", user_token=admin["token"], org_id=admin["org_id"])
    listed = test_client.get("/api/connections", headers=_headers(admin["token"], admin["org_id"])).json()
    mine = [c for c in listed if agent["id"] in c["data_source_ids"]]
    assert mine and all(c["monitoring_level"] == "full" for c in mine)


def test_default_follows_the_connector_kind_and_per_user_sign_in_together():
    from app.services.data_source_kind import connector_types
    from app.services.private_content import default_monitoring_level

    personal = connector_types()
    # Mailboxes, chats, personal drives and MCP presets are connectors by nature.
    assert {"outlook_mail", "gmail_mail", "exchange_onprem", "teams_messages", "onedrive", "mcp"} <= personal
    for conn_type in personal:
        assert default_monitoring_level(conn_type, "user_required") == "metadata"
        # The same type behind one shared account is the organization's, not a person's.
        assert default_monitoring_level(conn_type, "system_only") == "full"
    # Data the organization owns stays monitored, per-user sign-in or not: the
    # sign-in is there for row-level security, not because the data is personal.
    for conn_type in ("powerbi", "ms_fabric", "postgresql", "snowflake", "sqlite", "sharepoint", "onenote",
                      "custom_api", None):
        assert conn_type not in personal
        assert default_monitoring_level(conn_type, "user_required") == "full"
        assert default_monitoring_level(conn_type, "system_only") == "full"


def test_a_full_admin_can_choose_the_level_at_creation(test_client, bootstrap_admin):
    admin = bootstrap_admin("level")
    body = {"name": f"Mail {uuid.uuid4().hex[:6]}", "type": "outlook_mail", "config": {},
            "credentials": {"tenant_id": "t1", "client_id": "c1", "client_secret": "s1"},
            "auth_policy": "user_required", "allowed_user_auth_modes": ["oauth"]}
    opened = test_client.post("/api/connections", json={**body, "monitoring_level": "full"},
                              headers=_headers(admin["token"], admin["org_id"]))
    assert opened.status_code == 200, opened.text
    assert opened.json()["monitoring_level"] == "full"

    bad = test_client.post("/api/connections", json={**body, "name": body["name"] + " b", "monitoring_level": "none"},
                           headers=_headers(admin["token"], admin["org_id"]))
    assert bad.status_code == 400, bad.text


@pytest.mark.asyncio
async def test_changing_the_level_is_saved_and_audited(test_client, bootstrap_admin, create_connection):
    admin = bootstrap_admin("level")
    org_id = admin["org_id"]
    conn = _mailbox(create_connection, admin, f"Mail {uuid.uuid4().hex[:6]}")

    assert _put(test_client, admin, org_id, conn["id"], monitoring_level="bogus").status_code == 400
    assert _level(test_client, admin, conn["id"]) == "metadata"

    # Saving another field leaves the level alone and writes no level entry.
    assert _put(test_client, admin, org_id, conn["id"], name=conn["name"] + " renamed").status_code == 200
    assert _level(test_client, admin, conn["id"]) == "metadata"
    assert await _audit_rows(org_id, "connection.monitoring_level_changed") == []

    resp = _put(test_client, admin, org_id, conn["id"], monitoring_level="full")
    assert resp.status_code == 200, resp.text
    assert resp.json()["monitoring_level"] == "full"
    assert _level(test_client, admin, conn["id"]) == "full"
    rows = await _audit_rows(org_id, "connection.monitoring_level_changed")
    assert [(r.resource_id, r.details["from"], r.details["to"]) for r in rows] == [(conn["id"], "metadata", "full")]
    assert rows[0].user_id == admin["user_id"]

    assert _put(test_client, admin, org_id, conn["id"], monitoring_level="full").status_code == 200
    assert len(await _audit_rows(org_id, "connection.monitoring_level_changed")) == 1


def test_a_member_cannot_change_the_level(test_client, bootstrap_admin, invite_user_to_org, create_connection):
    admin = bootstrap_admin("level")
    member = invite_user_to_org(org_id=admin["org_id"], admin_token=admin["token"])
    conn = _mailbox(create_connection, admin, f"Mail {uuid.uuid4().hex[:6]}")
    resp = _put(test_client, member, admin["org_id"], conn["id"], monitoring_level="full")
    assert resp.status_code in (403, 404), resp.text
    assert _level(test_client, admin, conn["id"]) == "metadata"


def _connection_manager(admin, invite_user_to_org, create_role, assign_role):
    """A member who manages every connection without being a full admin."""
    manager = invite_user_to_org(org_id=admin["org_id"], admin_token=admin["token"])
    role = create_role(name=f"Connections {uuid.uuid4().hex[:6]}", permissions=["manage_connections"],
                       user_token=admin["token"], org_id=admin["org_id"])
    assert role.status_code in (200, 201), role.json()
    assigned = assign_role(role_id=role.json()["id"], principal_type="user", principal_id=manager["user_id"],
                           user_token=admin["token"], org_id=admin["org_id"])
    assert assigned.status_code in (200, 201), assigned.json()
    return manager


def test_managing_a_connection_is_not_enough_to_change_its_level(
        test_client, bootstrap_admin, invite_user_to_org, create_role, assign_role, create_connection):
    """Who reads these runs in Monitoring is a full admin's decision."""
    admin = bootstrap_admin("level")
    org_id = admin["org_id"]
    manager = _connection_manager(admin, invite_user_to_org, create_role, assign_role)
    conn = _mailbox(create_connection, admin, f"Mail {uuid.uuid4().hex[:6]}")

    # The manager really does manage it: another field saves.
    renamed = _put(test_client, manager, org_id, conn["id"], name=conn["name"] + " x")
    assert renamed.status_code == 200, renamed.text
    assert _put(test_client, manager, org_id, conn["id"], monitoring_level="full").status_code == 403
    assert _level(test_client, admin, conn["id"]) == "metadata"
    # Re-sending the level it already has is not a change.
    assert _put(test_client, manager, org_id, conn["id"], monitoring_level="metadata").status_code == 200

    opened = test_client.post("/api/connections", headers=_headers(manager["token"], org_id), json={
        "name": f"Mail {uuid.uuid4().hex[:6]}", "type": "outlook_mail", "config": {},
        "credentials": {"tenant_id": "t1", "client_id": "c1", "client_secret": "s1"},
        "auth_policy": "user_required", "allowed_user_auth_modes": ["oauth"], "monitoring_level": "full"})
    assert opened.status_code == 403, opened.text


@pytest.mark.asyncio
async def test_a_mailbox_moved_to_per_user_sign_in_becomes_private(test_client, bootstrap_admin, create_connection):
    from sqlalchemy import update
    from app.dependencies import async_session_maker
    from app.models.connection import Connection

    admin = bootstrap_admin("level")
    shared = _mailbox(create_connection, admin, f"Mail {uuid.uuid4().hex[:6]}")
    # A mailbox on one shared account. Creating one through the API signs in to
    # the mail server, which a test cannot reach, so the row is put in that state.
    async with async_session_maker() as db:
        await db.execute(update(Connection).where(Connection.id == shared["id"])
                         .values(auth_policy="system_only", monitoring_level="full"))
        await db.commit()
    assert _level(test_client, admin, shared["id"]) == "full"
    moved = _put(test_client, admin, admin["org_id"], shared["id"],
                 auth_policy="user_required", allowed_user_auth_modes=["oauth"])
    assert moved.status_code == 200, moved.text
    assert _level(test_client, admin, shared["id"]) == "metadata"


def test_an_agent_created_with_its_connection_gets_the_same_default(test_client, bootstrap_admin, create_connection):
    """POST /data_sources can create the connection itself; that path and
    POST /connections must agree on what a personal connector starts at."""
    admin = bootstrap_admin("level")
    headers = _headers(admin["token"], admin["org_id"])
    direct = _mailbox(create_connection, admin, f"Mail {uuid.uuid4().hex[:6]}")
    inline = test_client.post("/api/data_sources", headers=headers, json={
        "name": f"Mail agent {uuid.uuid4().hex[:6]}", "type": "outlook_mail", "config": {},
        "credentials": {"tenant_id": "t1", "client_id": "c1", "client_secret": "s1"},
        "auth_policy": "user_required", "allowed_user_auth_modes": ["oauth"],
        "generate_summary": False, "generate_conversation_starters": False, "generate_ai_rules": False})
    assert inline.status_code == 200, inline.text
    listed = test_client.get("/api/connections", headers=headers).json()
    levels = {c["id"]: c["monitoring_level"] for c in listed
              if c["id"] == direct["id"] or inline.json()["id"] in c["data_source_ids"]}
    assert len(levels) == 2 and set(levels.values()) == {"metadata"}


async def _make_shared(connection_id):
    """A mailbox on one shared account, fully monitored. Creating one through
    the API signs in to the mail server, which a test cannot reach."""
    from sqlalchemy import update
    from app.dependencies import async_session_maker
    from app.models.connection import Connection

    async with async_session_maker() as db:
        await db.execute(update(Connection).where(Connection.id == connection_id)
                         .values(auth_policy="system_only", monitoring_level="full"))
        await db.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("level_sent,expected_status,expected_level", [
    (None, 200, "metadata"),     # left out: it becomes private, as a new one would
    ("full", 403, "full"),       # sent back as it was: still a choice only a full admin makes
    ("metadata", 200, "metadata"),
])
async def test_a_manager_moving_a_mailbox_to_per_user_sign_in_cannot_keep_it_open(
        test_client, bootstrap_admin, invite_user_to_org, create_role, assign_role, create_connection,
        level_sent, expected_status, expected_level):
    admin = bootstrap_admin("level")
    org_id = admin["org_id"]
    manager = _connection_manager(admin, invite_user_to_org, create_role, assign_role)
    conn = _mailbox(create_connection, admin, f"Mail {uuid.uuid4().hex[:6]}")
    await _make_shared(conn["id"])
    body = {"auth_policy": "user_required", "allowed_user_auth_modes": ["oauth"]}
    if level_sent:
        body["monitoring_level"] = level_sent
    resp = _put(test_client, manager, org_id, conn["id"], **body)
    assert resp.status_code == expected_status, resp.text
    assert _level(test_client, admin, conn["id"]) == expected_level
    if expected_status == 403:
        # Nothing of the refused update was saved, and a full admin may make that choice.
        assert test_client.get(f"/api/connections/{conn['id']}",
                               headers=_headers(admin["token"], org_id)).json()["auth_policy"] == "system_only"
        assert _put(test_client, admin, org_id, conn["id"], **body).status_code == 200
        assert _level(test_client, admin, conn["id"]) == "full"


# ---------------------------------------------------------------------------
# Enforcement for the whole organization
# ---------------------------------------------------------------------------

def _enforce(test_client, who, org_id, value):
    return test_client.put("/api/organization/settings", headers=_headers(who["token"], org_id),
                           json={"config": {"enforce_private_connectors": {"value": value}}})


def _privacy(test_client, who, org_id, connection_id):
    resp = test_client.get(f"/api/connections/{connection_id}/monitoring-privacy", headers=_headers(who["token"], org_id))
    assert resp.status_code == 200, resp.text
    return resp.json()["monitoring_level"]


@pytest.mark.asyncio
async def test_enforcement_makes_every_personal_connector_private_and_locks_it(
        test_client, bootstrap_admin, create_connection):
    admin = bootstrap_admin("enforce")
    org_id = admin["org_id"]
    headers = _headers(admin["token"], org_id)
    mailbox = _mailbox(create_connection, admin, f"Mail {uuid.uuid4().hex[:6]}")
    opened = _put(test_client, admin, org_id, mailbox["id"], monitoring_level="full")
    assert opened.status_code == 200, opened.text
    mailbox = opened.json()
    # Per-user sign-in on a BI model: the organization's data, not a personal connector.
    model = create_connection(
        name=f"BI {uuid.uuid4().hex[:6]}", type="powerbi", config={},
        credentials={"tenant_id": "t1", "client_id": "c1", "client_secret": "s1"},
        auth_policy="user_required", allowed_user_auth_modes=["oauth"], user_token=admin["token"], org_id=org_id)
    assert (mailbox["monitoring_level"], model["monitoring_level"]) == ("full", "full")
    assert _privacy(test_client, admin, org_id, mailbox["id"]) == "full"

    assert _enforce(test_client, admin, org_id, True).status_code == 200
    detail = test_client.get(f"/api/connections/{mailbox['id']}", headers=headers).json()
    assert detail["monitoring_level_enforced"] is True
    assert _privacy(test_client, admin, org_id, mailbox["id"]) == "metadata"
    assert _put(test_client, admin, org_id, mailbox["id"], monitoring_level="metadata").status_code == 200
    assert _put(test_client, admin, org_id, mailbox["id"], monitoring_level="full").status_code == 409

    bi = test_client.get(f"/api/connections/{model['id']}", headers=headers).json()
    assert bi["monitoring_level_enforced"] is False
    assert _privacy(test_client, admin, org_id, model["id"]) == "full"

    rows = await _audit_rows(org_id, "settings.private_connectors_enforced_changed")
    assert [(r.details["from"], r.details["to"]) for r in rows] == [(False, True)]

    assert _enforce(test_client, admin, org_id, False).status_code == 200
    assert test_client.get(f"/api/connections/{mailbox['id']}", headers=headers).json()["monitoring_level_enforced"] is False
    assert _put(test_client, admin, org_id, mailbox["id"], monitoring_level="full").status_code == 200


def test_only_a_full_admin_turns_enforcement_on_or_off(
        test_client, bootstrap_admin, invite_user_to_org, create_role, assign_role):
    admin = bootstrap_admin("enforce")
    org_id = admin["org_id"]
    settings = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
    role = create_role(name=f"Settings {uuid.uuid4().hex[:6]}", permissions=["manage_settings"],
                       user_token=admin["token"], org_id=org_id)
    assert role.status_code in (200, 201), role.json()
    assert assign_role(role_id=role.json()["id"], principal_type="user", principal_id=settings["user_id"],
                       user_token=admin["token"], org_id=org_id).status_code in (200, 201)
    assert _enforce(test_client, settings, org_id, True).status_code == 403
    assert _enforce(test_client, admin, org_id, True).status_code == 200
    assert _enforce(test_client, settings, org_id, False).status_code == 403


def test_connection_form_learns_whether_admins_may_reveal(test_client, bootstrap_admin, create_connection):
    admin = bootstrap_admin("level")
    headers = _headers(admin["token"], admin["org_id"])
    conn = _mailbox(create_connection, admin, f"Mail {uuid.uuid4().hex[:6]}")
    assert test_client.get(f"/api/connections/{conn['id']}", headers=headers).json()["admins_may_reveal_private"] is False
    on = test_client.put("/api/organization/settings", headers=headers,
                         json={"config": {"allow_admin_private_content": {"value": True}}})
    assert on.status_code == 200, on.text
    assert test_client.get(f"/api/connections/{conn['id']}", headers=headers).json()["admins_may_reveal_private"] is True


# ---------------------------------------------------------------------------
# The stamp
# ---------------------------------------------------------------------------

@pytest.fixture
def mixed_agent(test_client, bootstrap_admin, create_connection, create_report, seed_agent_executions):
    """One agent holding a warehouse (full) and a personal mailbox (metadata),
    a second agent holding a warehouse only, and a run to stamp."""
    admin = bootstrap_admin("stamp")
    org_id = admin["org_id"]
    headers = _headers(admin["token"], org_id)
    tag = uuid.uuid4().hex[:6]
    from tests.e2e.rbac.conftest import CHINOOK_PATH

    warehouse = create_connection(name=f"Warehouse {tag}", type="sqlite", config={"database": str(CHINOOK_PATH)},
                                  credentials={}, user_token=admin["token"], org_id=org_id)
    mailbox = _mailbox(create_connection, admin, f"Mailbox {tag}")
    agent = test_client.post("/api/data_sources", headers=headers, json={
        "name": f"Assistant {tag}", "connection_ids": [warehouse["id"], mailbox["id"]],
        "generate_summary": False, "generate_conversation_starters": False, "generate_ai_rules": False,
    })
    assert agent.status_code == 200, agent.text
    plain = test_client.post("/api/data_sources", headers=headers, json={
        "name": f"Sales {tag}", "connection_ids": [warehouse["id"]],
        "generate_summary": False, "generate_conversation_starters": False, "generate_ai_rules": False,
    })
    assert plain.status_code == 200, plain.text
    report = create_report(title="Stamp", user_token=admin["token"], org_id=org_id)

    def new_run(report_id=report["id"]):
        return seed_agent_executions(org_id, report_id, [{"user_id": admin["user_id"], "prompt": "p"}])[0]

    return {"admin": admin, "org_id": org_id, "warehouse": warehouse, "mailbox": mailbox,
            "agent": agent.json(), "plain": plain.json(), "report": report, "new_run": new_run,
            "create_report": create_report}


async def _batch(run_id, agent_ids, outcomes, used_connection_ids=None):
    """One finished batch of tool calls, noted the way the agent loop notes it."""
    from app.dependencies import async_session_maker
    from app.services import private_content

    async with async_session_maker() as db:
        return await private_content.note_tool_batch(db, run_id, agent_ids, outcomes, used_connection_ids)


async def _is_private(run_id):
    from sqlalchemy import select
    from app.dependencies import async_session_maker
    from app.models.agent_execution import AgentExecution

    async with async_session_maker() as db:
        return bool(await db.scalar(select(AgentExecution.content_private).where(AgentExecution.id == run_id)))


def _call(tool, **tool_input):
    return {"tool_name": tool, "tool_input": tool_input, "tool_output": {"success": True}}


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["connection id", "connection name", "agent id", "agent name",
                                 "failed call", "before the call returns", "resolved by the tool",
                                 "asked to sign in"])
async def test_a_tool_call_on_the_mailbox_stamps_the_run(mixed_agent, how):
    w = mixed_agent
    mailbox, agent = w["mailbox"], w["agent"]
    used = None
    outcomes = {
        "connection id": [_call("search_email", connection_id=mailbox["id"], query="x")],
        "connection name": [_call("list_emails", connection_id=mailbox["name"].upper())],
        # Mail tools accept the agent in place of its connection.
        "agent id": [_call("read_email", connection_id=agent["id"], file_id="m1")],
        "agent name": [_call("read_email", connection_id=agent["name"], file_id="m1")],
        # The question that asked for the mailbox is private even when the call failed.
        "failed call": [{"tool_name": "search_email", "tool_input": {"connection_id": mailbox["id"]},
                         "tool_output": {"success": False, "error": "token expired"}}],
        # What the agent loop notes before it dispatches a call: no result yet,
        # so a run stopped or killed mid-call is already private.
        "before the call returns": [{"tool_name": "search_email", "tool_input": {"connection_id": mailbox["id"]}}],
        "resolved by the tool": [_call("read_file", file_id="session-file")],
        # The reply that asks the person to connect the mailbox first.
        "asked to sign in": [_call("request_agent_signin", agent_ids=[agent["id"]], message="connect it")],
    }[how]
    if how == "resolved by the tool":
        used = {mailbox["id"]}
    run = w["new_run"]()
    # An agent still waiting for the person's sign-in is not in the run's working set.
    working_set = [] if how == "asked to sign in" else [agent["id"]]
    assert await _batch(run, working_set, outcomes, used) is True
    assert await _is_private(run) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["warehouse by id", "warehouse table", "no connection at all", "skipped mailbox call",
                                 "another agent", "listed in a result", "described, not read"])
async def test_calls_that_stay_off_the_mailbox_leave_the_run_open(mixed_agent, how):
    """An agent that mixes a warehouse with a mailbox keeps its warehouse
    questions fully monitored."""
    w = mixed_agent
    outcomes = {
        "warehouse by id": [_call("execute_mcp", connection_id=w["warehouse"]["id"], tool_name="t")],
        "warehouse table": [_call("create_data", tables_by_source=[
            {"data_source_id": w["agent"]["id"], "tables": ["Album", "main.Artist"]}])],
        "no connection at all": [_call("create_instruction", text="t"), _call("clarify", question="q")],
        "skipped mailbox call": [{"tool_name": "search_email", "skipped": True,
                                  "tool_input": {"connection_id": w["mailbox"]["id"]}}],
        "another agent": [_call("create_data", tables_by_source=[
            {"data_source_id": w["plain"]["id"], "tables": ["Album"]}])],
        # A result that lists connections says nothing about what the call read.
        "listed in a result": [{"tool_name": "create_instruction", "tool_input": {"text": "t"},
                                "tool_output": {"success": True, "connections": [
                                    {"connection_id": w["mailbox"]["id"]}, {"connection_id": w["warehouse"]["id"]}]}}],
        # Reading a connection's configuration is not reading through it.
        "described, not read": [_call("get_connection", connection_id=w["mailbox"]["id"]),
                                _call("list_connections")],
    }[how]
    agents = [w["agent"]["id"], w["plain"]["id"]]
    run = w["new_run"]()
    assert await _batch(run, agents, outcomes) is False
    assert await _is_private(run) is False


@pytest.mark.asyncio
async def test_a_table_no_connection_holds_counts_as_private(mixed_agent):
    """An unresolved reference on an agent with a mailbox is closed, not open."""
    w = mixed_agent
    run = w["new_run"]()
    outcomes = [_call("create_data", tables_by_source=[
        {"data_source_id": w["agent"]["id"], "tables": ["a_table_nothing_holds"]}])]
    assert await _batch(run, [w["agent"]["id"]], outcomes) is True
    assert await _is_private(run) is True


@pytest.mark.asyncio
async def test_later_runs_of_the_report_start_private_and_other_reports_do_not(mixed_agent):
    from app.dependencies import async_session_maker
    from app.project_manager import ProjectManager

    w = mixed_agent
    first = w["new_run"]()
    assert await _batch(first, [w["agent"]["id"]],
                        [_call("search_email", connection_id=w["mailbox"]["id"])]) is True

    async def start(report_id):
        completion = w["new_run"](report_id)  # a completion pair to hang the new run on
        async with async_session_maker() as db:
            from sqlalchemy import select
            from app.models.agent_execution import AgentExecution
            completion_id = await db.scalar(select(AgentExecution.completion_id).where(AgentExecution.id == completion))
            run = await ProjectManager().start_agent_execution(
                db, completion_id, organization_id=w["org_id"], user_id=w["admin"]["user_id"], report_id=report_id)
            return bool(run.content_private)

    other = w["create_report"](title="Other", user_token=w["admin"]["token"], org_id=w["org_id"])
    assert await start(other["id"]) is False
    assert await start(w["report"]["id"]) is True


@pytest.mark.asyncio
async def test_opening_a_connection_later_never_reopens_a_private_run(test_client, mixed_agent):
    w = mixed_agent
    stamped = w["new_run"]()
    assert await _batch(stamped, [w["agent"]["id"]],
                        [_call("search_email", connection_id=w["mailbox"]["id"])]) is True
    assert _put(test_client, w["admin"], w["org_id"], w["mailbox"]["id"], monitoring_level="full").status_code == 200

    # Opened up: the old run stays private, a run in a fresh report is open.
    assert await _is_private(stamped) is True
    fresh_report = w["create_report"](title="Fresh", user_token=w["admin"]["token"], org_id=w["org_id"])
    fresh = w["new_run"](fresh_report["id"])
    call = [_call("search_email", connection_id=w["mailbox"]["id"])]
    assert await _batch(fresh, [w["agent"]["id"]], call) is False
    assert await _is_private(fresh) is False

    # Closed again: new runs are private once more.
    assert _put(test_client, w["admin"], w["org_id"], w["mailbox"]["id"], monitoring_level="metadata").status_code == 200
    newest_report = w["create_report"](title="Newest", user_token=w["admin"]["token"], org_id=w["org_id"])
    newest = w["new_run"](newest_report["id"])
    assert await _batch(newest, [w["agent"]["id"]], call) is True


@pytest.fixture
def past_runs(test_client, mixed_agent, seed_agent_executions):
    """Runs made while the mailbox was fully monitored, as a live run leaves
    them: tool calls recorded, nothing stamped."""
    w = mixed_agent
    admin, org_id = w["admin"], w["org_id"]
    assert _put(test_client, admin, org_id, w["mailbox"]["id"], monitoring_level="full").status_code == 200

    def seed(report_id, minutes, tools):
        from datetime import datetime, timedelta
        return seed_agent_executions(org_id, report_id, [{
            "user_id": admin["user_id"], "prompt": "p", "tools": tools,
            "created_at": datetime(2026, 3, 1, 9, 0) + timedelta(minutes=minutes)}])[0]

    def report(title):
        return w["create_report"](title=title, user_token=admin["token"], org_id=org_id)["id"]

    mail_report, describing_report, warehouse_report = report("Mail"), report("Describing"), report("Warehouse")
    mail_call = {"name": "search_email", "status": "success", "arguments": {"connection_id": w["mailbox"]["id"], "query": "x"}}
    return {**w,
            "before": seed(mail_report, 1, [{"name": "create_data", "status": "success", "arguments": {"title": "t"}}]),
            "read_mail": seed(mail_report, 2, [mail_call]),
            "after": seed(mail_report, 3, [{"name": "create_data", "status": "success", "arguments": {"title": "t"}}]),
            "described": seed(describing_report, 4, [{"name": "get_connection", "status": "success",
                                                      "arguments": {"connection_id": w["mailbox"]["id"]}}]),
            "warehouse": seed(warehouse_report, 5, [{"name": "execute_mcp", "status": "success",
                                                     "arguments": {"connection_id": w["warehouse"]["id"]}}])}


async def _private_of(w):
    return {name: await _is_private(w[name]) for name in ("before", "read_mail", "after", "described", "warehouse")}


EXPECTED_AFTER_CLOSING = {"before": False, "read_mail": True, "after": True, "described": False, "warehouse": False}


@pytest.mark.asyncio
async def test_closing_a_connection_closes_the_runs_that_already_used_it(test_client, past_runs):
    """The run that read the mailbox and every later run of its conversation;
    not the turn before it, a call that only described the connection, or
    another connection's runs."""
    w = past_runs
    assert not any((await _private_of(w)).values())
    assert _put(test_client, w["admin"], w["org_id"], w["mailbox"]["id"], monitoring_level="metadata").status_code == 200
    assert await _private_of(w) == EXPECTED_AFTER_CLOSING


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["connection level", "enforcement"])
async def test_a_level_is_never_saved_without_closing_the_runs_that_used_it(test_client, past_runs, monkeypatch, how):
    """If past runs cannot be stamped, the change is refused and nothing is
    saved, so trying again does the whole thing; it is never left half done."""
    from app.services import private_content

    w = past_runs
    admin, org_id, mailbox = w["admin"], w["org_id"], w["mailbox"]["id"]

    def change():
        if how == "enforcement":
            return _enforce(test_client, admin, org_id, True)
        return _put(test_client, admin, org_id, mailbox, monitoring_level="metadata")

    def in_force():
        return _privacy(test_client, admin, org_id, mailbox)

    real = private_content.backfill_private_runs

    async def broken(*args, **kwargs):
        raise RuntimeError("database went away")

    monkeypatch.setattr(private_content, "backfill_private_runs", broken)
    assert change().status_code == 503
    assert in_force() == "full"
    assert not any((await _private_of(w)).values())

    monkeypatch.setattr(private_content, "backfill_private_runs", real)
    assert change().status_code == 200
    assert in_force() == "metadata"
    assert await _private_of(w) == EXPECTED_AFTER_CLOSING


@pytest.mark.asyncio
async def test_turning_enforcement_on_closes_the_runs_that_already_used_a_personal_connector(test_client, past_runs):
    w = past_runs
    assert _enforce(test_client, w["admin"], w["org_id"], True).status_code == 200
    assert await _private_of(w) == EXPECTED_AFTER_CLOSING
    # The connection's own level is still "full": the stamp is by the level in force.
    assert _level(test_client, w["admin"], w["mailbox"]["id"]) == "full"
    fresh = w["new_run"](w["create_report"](title="Fresh", user_token=w["admin"]["token"], org_id=w["org_id"])["id"])
    assert await _batch(fresh, [w["agent"]["id"]], [_call("search_email", connection_id=w["mailbox"]["id"])]) is True


@pytest.mark.asyncio
async def test_a_sub_agent_that_reads_the_mailbox_stamps_the_run_that_delegated_it(mixed_agent):
    from sqlalchemy import update
    from app.dependencies import async_session_maker
    from app.models.agent_execution import AgentExecution

    w = mixed_agent
    parent, child, sibling = w["new_run"](), w["new_run"](), w["new_run"]()
    async with async_session_maker() as db:
        # A child run points at the run that delegated it (app.models.sub_agent);
        # only a live agent run writes that link.
        await db.execute(update(AgentExecution).where(AgentExecution.id.in_([child, sibling]))
                         .values(parent_agent_execution_id=parent))
        await db.commit()
    assert await _batch(child, [w["agent"]["id"]], [_call("read_email", connection_id=w["mailbox"]["id"])]) is True
    assert await _is_private(child) is True and await _is_private(parent) is True
    assert await _is_private(sibling) is False


@pytest.mark.asyncio
async def test_feedback_never_turns_a_private_turn_into_shared_knowledge(mixed_agent):
    """Instruction drafts and evals are read by other people."""
    from sqlalchemy import select
    from app.dependencies import async_session_maker
    from app.models.agent_execution import AgentExecution
    from app.models.completion import Completion
    from app.services.private_content import completion_is_private

    w = mixed_agent
    private, open_ = w["new_run"](), w["new_run"](w["create_report"](
        title="Open", user_token=w["admin"]["token"], org_id=w["org_id"])["id"])
    assert await _batch(private, [w["agent"]["id"]], [_call("search_email", connection_id=w["mailbox"]["id"])])
    async with async_session_maker() as db:
        async def completions(run_id):
            system = await db.scalar(select(AgentExecution.completion_id).where(AgentExecution.id == run_id))
            return system, await db.scalar(select(Completion.parent_id).where(Completion.id == system))

        for completion_id in await completions(private):
            assert await completion_is_private(db, completion_id) is True
        for completion_id in await completions(open_):
            assert await completion_is_private(db, completion_id) is False
