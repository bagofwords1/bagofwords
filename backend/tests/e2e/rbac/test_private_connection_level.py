"""A connection's ``monitoring_level`` and the stamp it leaves on runs.

* The level starts at ``metadata`` for a personal mailbox, chat or drive that
  each user signs in to, and at ``full`` for everything else; whoever manages
  the connection can change it, and the change is audited.
* A run is stamped ``content_private`` when a tool call of it touches a
  ``metadata`` connection, and so is every later run of the same report. The
  stamp is written while the run executes and never recomputed.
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


def test_default_follows_type_and_auth_policy_together():
    from app.services.private_content import PRIVATE_BY_DEFAULT_TYPES, default_monitoring_level

    for conn_type in PRIVATE_BY_DEFAULT_TYPES:
        assert default_monitoring_level(conn_type, "user_required") == "metadata"
        # A shared mailbox on one service account is the organization's, not a person's.
        assert default_monitoring_level(conn_type, "system_only") == "full"
    for conn_type in ("postgres", "snowflake", "sqlite", "sharepoint", "mcp", "custom_api", None):
        assert default_monitoring_level(conn_type, "user_required") == "full"
        assert default_monitoring_level(conn_type, "system_only") == "full"


def test_creator_can_choose_the_level(test_client, bootstrap_admin):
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
                                 "failed call", "id in output", "resolved by the tool",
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
        "id in output": [{"tool_name": "search_files", "tool_input": {"query": "x"},
                          "tool_output": {"success": True, "files": [{"id": "f", "connection_id": mailbox["id"]}]}}],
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
                                 "another agent"])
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
async def test_changing_the_level_later_leaves_past_runs_as_they_were(test_client, mixed_agent):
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

    # Closed again: the run made while it was open stays open.
    assert _put(test_client, w["admin"], w["org_id"], w["mailbox"]["id"], monitoring_level="metadata").status_code == 200
    assert await _is_private(fresh) is False
    newest_report = w["create_report"](title="Newest", user_token=w["admin"]["token"], org_id=w["org_id"])
    newest = w["new_run"](newest_report["id"])
    assert await _batch(newest, [w["agent"]["id"]], call) is True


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
