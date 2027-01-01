"""Folder-scoped reports whose agents were deleted, and who may still open them.

Contract:
- A folder-scoped report records the agents its scope resolved to. Those
  agent ids outlive the agents, so the report keeps failing closed for a
  member once an agent it used is deleted (they could not prove access to it).
  The one thing its author keeps is READING their own conversation; changing
  or continuing it still fails closed.
- A full admin can open the report and its conversation after the deletion,
  matching the reports list (and /monitoring), which already shows it to them.
  The page and the list must agree.
- While every recorded agent still exists, nothing changes for either role.
"""

import uuid

import pytest

from tests.e2e.rbac.test_mcp_folder_scope import World

pytestmark = pytest.mark.e2e


@pytest.fixture
def world(test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source, enable_mcp, create_api_key):
    return World(test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source, enable_mcp, create_api_key)


def _scoped_report(world, n_agents, owner="member"):
    """A report scoped to a folder of n agents, created by a member (folder
    Viewer) or by the full admin."""
    folder = world.folder("Finance")
    agents = [world.agent(f"agent{i}", folder) for i in range(n_agents)]
    member = world.user()
    world.share(folder, member, "Viewer")
    creator = member if owner == "member" else world.admin
    made = world.mcp(creator, "create_report", {"title": f"scoped {uuid.uuid4().hex[:6]}",
                                                "agent_folder_ids": [folder]})
    assert "_error" not in made, made
    assert {d["id"] for d in made["data_sources"]} == set(agents)
    return made["report_id"], agents, member


def _status(world, actor, path):
    return world.api(actor, "GET", path, ok=False).status_code


def _opens(world, actor, rid):
    """Every read the report page makes to show the conversation."""
    return {path: _status(world, actor, path) for path in (
        f"reports/{rid}", f"reports/{rid}/completions", f"reports/{rid}/files",
    )}


def _listed(world, actor, rid):
    rows = world.api(actor, "GET", "reports?filter=my&limit=100").json()
    rows = rows.get("reports", rows) if isinstance(rows, dict) else rows
    return rid in {r["id"] for r in rows}


@pytest.mark.parametrize("owner", ["member", "admin"])
@pytest.mark.parametrize("n_agents,n_deleted", [(1, 1), (3, 1), (2, 2)])
def test_full_admin_opens_folder_report_after_its_agents_are_deleted(world, n_agents, n_deleted, owner):
    rid, agents, member = _scoped_report(world, n_agents, owner)
    for agent in agents[:n_deleted]:
        world.api(world.admin, "DELETE", f"data_sources/{agent}")

    opened = _opens(world, world.admin, rid)
    assert set(opened.values()) == {200}, opened
    if owner == "admin":
        # The page agrees with the reports list the admin found it in.
        assert _listed(world, world.admin, rid)


def _renames(world, actor, rid):
    """A change to the report: not a read, so the author exemption is off."""
    return world.api(actor, "PUT", f"reports/{rid}", {"title": "renamed"}, ok=False)


@pytest.mark.parametrize("n_agents,n_deleted", [(1, 1), (3, 1)])
def test_member_still_fails_closed_after_an_agent_is_deleted(world, n_agents, n_deleted):
    rid, agents, member = _scoped_report(world, n_agents)
    assert _status(world, member, f"reports/{rid}") == 200
    assert _renames(world, member, rid).status_code == 200
    for agent in agents[:n_deleted]:
        world.api(world.admin, "DELETE", f"data_sources/{agent}")

    # The author still reads their own conversation, and nothing more.
    assert set(_opens(world, member, rid).values()) == {200}
    r = _renames(world, member, rid)
    assert r.status_code == 404, r.text
    assert r.json().get("error_code") == "report.not_found"


def test_nothing_changes_while_every_agent_exists(world):
    rid, agents, member = _scoped_report(world, 2)
    assert set(_opens(world, world.admin, rid).values()) == {200}
    assert set(_opens(world, member, rid).values()) == {200}

    # Losing access to an agent that still exists still closes the report to
    # the member for everything but reading their own conversation; the
    # exemption is for deleted agents and full admins only.
    folder = world.folder("Elsewhere")
    world.api(world.admin, "PUT", f"folders/items/agent/{agents[0]}/placement", {"parent_id": folder})
    assert set(_opens(world, member, rid).values()) == {200}
    assert _renames(world, member, rid).status_code == 404
    assert _status(world, world.admin, f"reports/{rid}") == 200


def test_deleting_an_agent_shared_with_can_query_closes_the_report_to_the_member(world):
    """An agent the member was added to directly, next to the folder: its grant
    can outlive it, and a leftover grant is not access to a deleted agent."""
    folder = world.folder("Finance")
    world.agent("ledger", folder)
    extra = world.agent("orders")
    member = world.user()
    world.share(folder, member, "Viewer")
    world.api(world.admin, "POST", f"data_sources/{extra}/members",
              {"principal_type": "user", "principal_id": member["user_id"]})
    rid = world.mcp(member, "create_report", {
        "title": "scoped", "agent_folder_ids": [folder], "data_source_ids": [extra]})["report_id"]
    assert _renames(world, member, rid).status_code == 200

    world.api(world.admin, "DELETE", f"data_sources/{extra}")

    assert _renames(world, member, rid).status_code == 404
    assert set(_opens(world, member, rid).values()) == {200}
    assert set(_opens(world, world.admin, rid).values()) == {200}
