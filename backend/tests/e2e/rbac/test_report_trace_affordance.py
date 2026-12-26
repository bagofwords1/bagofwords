"""The report page shows the agent-trace ("debugger") button exactly when the
trace endpoint would let the viewer open it.

GET /reports/{id} carries ``viewer_can_view_trace`` for that. The page used to
decide on its own from the report's pinned agents, which a folder conversation
usually has none of: its author, or a manager of every agent it used, could
open the trace in monitoring but never saw the button in the conversation.

Cast:
    admin    — org admin
    author   — manages the Sales agent, may view the Sales folder, writes the chats
    manager  — manages the Sales agent, may view the Sales folder, wrote nothing
    outsider — may view the Sales folder, manages no agent
"""
from datetime import datetime

import pytest

from tests.e2e.rbac.test_mcp_folder_scope import World

pytestmark = pytest.mark.e2e


@pytest.fixture
def world(test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source, enable_mcp, create_api_key):
    return World(test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source, enable_mcp, create_api_key)


def _trace_opens(world, actor, run_id):
    r = world.api(actor, "GET", f"console/agent_executions/{run_id}", ok=False)
    assert r.status_code in (200, 403), r.text
    return r.status_code == 200


def _button_shown(world, actor, report_id):
    return world.api(actor, "GET", f"reports/{report_id}").json().get("viewer_can_view_trace")


@pytest.mark.parametrize("pinned", [False, True], ids=["folder-auto", "folder-pinned"])
def test_trace_button_matches_trace_access_on_folder_reports(world, seed_agent_executions, pinned):
    sales = world.folder("Sales")
    crm = world.agent("crm", sales)
    manage_crm = [{"resource_type": "data_source", "resource_id": crm, "permissions": ["manage"]}]
    author, manager, outsider = world.user(), world.user(), world.user()
    for actor in (author, manager, outsider):
        world.share(sales, actor, "Viewer")
    world.grant_role(author, manage_crm)
    world.grant_role(manager, manage_crm)

    body = {"title": "folder chat", "agent_folder_ids": [sales], "data_sources": [crm] if pinned else []}
    report_id = world.api(author, "POST", "reports", body).json()["id"]
    # The case the page could not judge: nothing pinned to decide from.
    assert bool(world.api(author, "GET", f"reports/{report_id}").json()["data_sources"]) is pinned
    [run] = seed_agent_executions(world.org, report_id, [{
        "user_id": author["user_id"], "prompt": "q", "created_at": datetime.utcnow(),
        "exposed": [crm], "used": [crm],
    }])

    readers = {"admin": world.admin, "author": author}
    # Only the author (and admins) can read their conversation; others reach
    # its trace through monitoring, which is checked below without the page.
    for name, actor in readers.items():
        assert _trace_opens(world, actor, run), name
        assert _button_shown(world, actor, report_id) is True, name
    # The rule behind the flag is the trace's: a manager of every agent it used
    # opens it, someone who manages nothing does not.
    assert _trace_opens(world, manager, run)
    assert not _trace_opens(world, outsider, run)


def test_trace_button_hidden_for_a_member_who_manages_no_agent(world, seed_agent_executions):
    sales = world.folder("Sales")
    crm = world.agent("crm", sales)
    member = world.user()
    world.share(sales, member, "Viewer")
    report_id = world.api(member, "POST", "reports",
                          {"title": "folder chat", "agent_folder_ids": [sales], "data_sources": []}).json()["id"]
    [run] = seed_agent_executions(world.org, report_id, [{
        "user_id": member["user_id"], "prompt": "q", "created_at": datetime.utcnow(),
        "exposed": [crm], "used": [crm],
    }])
    assert not _trace_opens(world, member, run)
    assert _button_shown(world, member, report_id) is False


def test_trace_button_on_agent_reports_follows_managed_agents(world, seed_agent_executions):
    crm, payroll = world.agent("crm"), world.agent("payroll")
    author = world.user()
    world.grant_role(author, [{"resource_type": "data_source", "resource_id": crm, "permissions": ["manage"]},
                              {"resource_type": "data_source", "resource_id": payroll, "permissions": ["view"]}])
    cases = {(crm,): True, (crm, payroll): True}  # their own conversation, either way
    for agents, expected in cases.items():
        report_id = world.api(author, "POST", "reports", {"title": "chat", "data_sources": list(agents)}).json()["id"]
        [run] = seed_agent_executions(world.org, report_id, [{
            "user_id": author["user_id"], "prompt": "q", "created_at": datetime.utcnow(),
            "exposed": list(agents), "used": list(agents),
        }])
        assert _trace_opens(world, author, run) is expected, agents
        assert _button_shown(world, author, report_id) is expected, agents


def test_only_the_report_detail_carries_the_trace_flag(world):
    """The flag is about one viewer and one report: it stays off the list
    (and the public /r page, which shares the list's schema)."""
    report_id = world.api(world.admin, "POST", "reports", {"title": "chat"}).json()["id"]
    assert "viewer_can_view_trace" in world.api(world.admin, "GET", f"reports/{report_id}").json()
    listed = world.api(world.admin, "GET", "reports").json()
    rows = listed.get("reports", listed) if isinstance(listed, dict) else listed
    assert rows and all("viewer_can_view_trace" not in r for r in rows)
