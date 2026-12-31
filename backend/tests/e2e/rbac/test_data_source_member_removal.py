"""Removing an agent member works for every kind of member the list shows.

Contract: anything ``GET /data_sources/{id}/members`` lists, a manager of the
agent can remove with ``DELETE /data_sources/{id}/members/{principal_id}``
(passing ``principal_type``), and after a fresh listing it is gone while every
other member is untouched. Members reach the list by several write paths —
the agent's own "Add member" (users and groups), the org resource-grant API
(no legacy membership row), and a role's resource grants — so each is covered.
"""
import pytest

from tests.e2e.rbac.test_rbac_agent_manager_stories import group_world, _hdr  # noqa: F401


def _members(test_client, agent_id, token, org_id):
    r = test_client.get(f"/api/data_sources/{agent_id}/members", headers=_hdr(token, org_id))
    assert r.status_code == 200, r.text
    return {(m["principal_type"], m["principal_id"]) for m in r.json()}


@pytest.fixture
def populated_agent(test_client, group_world, create_group, create_role):
    """Agent owned by m1 with one member of each kind, added via each write path."""
    org_id = group_world["org_id"]
    admin, m1 = group_world["admin"], group_world["m1"]
    agent_id = group_world["agent1"]["id"]

    groups = []
    for name in ("ops-team", "support-team"):
        g = create_group(name=name, user_token=admin["token"], org_id=org_id)
        assert g.status_code == 200, g.text
        groups.append(g.json()["id"])

    # Owner adds a user and two groups through the agent's own members endpoint.
    added = [("user", group_world["outsider"]["user_id"])] + [("group", gid) for gid in groups]
    for ptype, pid in added:
        r = test_client.post(
            f"/api/data_sources/{agent_id}/members",
            json={"principal_type": ptype, "principal_id": pid},
            headers=_hdr(m1["token"], org_id),
        )
        assert r.status_code in (200, 201), r.text

    # A user granted through the org resource-grant API: no legacy membership row.
    r = test_client.post(
        f"/api/organizations/{org_id}/resource-grants",
        json={"resource_type": "data_source", "resource_id": agent_id,
              "principal_type": "user", "principal_id": group_world["m2"]["user_id"],
              "permissions": []},
        headers=_hdr(admin["token"], org_id),
    )
    assert r.status_code == 200, r.text

    # A role whose resource grants include this agent.
    role = create_role(name="agent-readers", permissions=[], user_token=admin["token"], org_id=org_id)
    assert role.status_code == 200, role.text
    role_id = role.json()["id"]
    r = test_client.put(
        f"/api/organizations/{org_id}/roles/{role_id}",
        json={"resource_grants": [{"resource_type": "data_source", "resource_id": agent_id, "permissions": []}]},
        headers=_hdr(admin["token"], org_id),
    )
    assert r.status_code == 200, r.text

    removable = added + [("user", group_world["m2"]["user_id"]), ("role", role_id)]
    listed = _members(test_client, agent_id, m1["token"], org_id)
    assert set(removable) <= listed, listed
    return {"org_id": org_id, "owner": m1, "agent_id": agent_id, "removable": removable}


def test_manager_can_remove_every_kind_of_listed_member(test_client, populated_agent):
    org_id, agent_id = populated_agent["org_id"], populated_agent["agent_id"]
    token = populated_agent["owner"]["token"]
    remaining = _members(test_client, agent_id, token, org_id)

    for ptype, pid in populated_agent["removable"]:
        r = test_client.delete(
            f"/api/data_sources/{agent_id}/members/{pid}",
            params={"principal_type": ptype},
            headers=_hdr(token, org_id),
        )
        assert r.status_code == 204, (ptype, r.text)
        remaining.discard((ptype, pid))
        # Gone on a fresh read, and nobody else was removed with it.
        assert _members(test_client, agent_id, token, org_id) == remaining


def test_remove_matches_principal_type(test_client, populated_agent):
    """A delete for the wrong type is a 404 and leaves the member in place."""
    org_id, agent_id = populated_agent["org_id"], populated_agent["agent_id"]
    token = populated_agent["owner"]["token"]
    ptype, group_id = next(m for m in populated_agent["removable"] if m[0] == "group")

    r = test_client.delete(
        f"/api/data_sources/{agent_id}/members/{group_id}",
        params={"principal_type": "user"},
        headers=_hdr(token, org_id),
    )
    assert r.status_code == 404, r.text
    assert (ptype, group_id) in _members(test_client, agent_id, token, org_id)


def test_remove_without_principal_type_defaults_to_user(test_client, populated_agent):
    """Older clients that omit principal_type keep removing users."""
    org_id, agent_id = populated_agent["org_id"], populated_agent["agent_id"]
    token = populated_agent["owner"]["token"]
    user_id = next(pid for t, pid in populated_agent["removable"] if t == "user")

    r = test_client.delete(f"/api/data_sources/{agent_id}/members/{user_id}", headers=_hdr(token, org_id))
    assert r.status_code == 204, r.text
    assert ("user", user_id) not in _members(test_client, agent_id, token, org_id)


def test_a_member_kind_that_does_not_exist_is_refused(test_client, populated_agent):
    org_id, agent_id = populated_agent["org_id"], populated_agent["agent_id"]
    r = test_client.post(
        f"/api/data_sources/{agent_id}/members",
        json={"principal_type": "robot", "principal_id": populated_agent["owner"]["user_id"]},
        headers=_hdr(populated_agent["owner"]["token"], org_id),
    )
    assert r.status_code == 422, r.text


def test_a_stored_member_of_an_unknown_kind_is_listed_and_can_be_removed(
    test_client, populated_agent, group_world,
):
    """Rows written before the kind was checked must not break the pages."""
    from app.dependencies import async_session_maker
    from app.models.data_source_membership import DataSourceMembership
    from app.models.resource_grant import ResourceGrant
    from tests.fixtures.aio import run

    org_id, agent_id = populated_agent["org_id"], populated_agent["agent_id"]
    token = populated_agent["owner"]["token"]

    async def _store():
        async with async_session_maker() as db:
            db.add(DataSourceMembership(data_source_id=agent_id, principal_type="robot", principal_id="r2"))
            db.add(ResourceGrant(organization_id=org_id, resource_type="data_source", resource_id=agent_id,
                                 principal_type="robot", principal_id="r2", permissions=[]))
            await db.commit()

    run(_store())
    grants = test_client.get(f"/api/organizations/{org_id}/resource-grants",
                             headers=_hdr(group_world["admin"]["token"], org_id))
    assert grants.status_code == 200, grants.text
    _members(test_client, agent_id, token, org_id)

    r = test_client.delete(f"/api/data_sources/{agent_id}/members/r2", params={"principal_type": "robot"},
                           headers=_hdr(token, org_id))
    assert r.status_code == 204, r.text


def _org(create_user, login_user, whoami):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    return org_id, _hdr(token, org_id)


def _agent_with_own_connection(test_client, headers, name):
    from pathlib import Path
    database = Path(__file__).resolve().parents[2] / "config" / "chinook.sqlite"
    return test_client.post("/api/data_sources", headers=headers, json={
        "name": name, "type": "sqlite", "config": {"database": str(database)}, "credentials": {},
        "auth_policy": "system_only", "is_public": False})


def test_deleting_a_connection_or_an_agent_removes_its_access_grants_only(
    test_client, create_user, login_user, whoami, enterprise_license,
):
    org_id, headers = _org(create_user, login_user, whoami)
    me = test_client.get("/api/users/me", headers=headers).json()["id"]
    agents = [_agent_with_own_connection(test_client, headers, n).json() for n in ("gone", "kept")]
    targets = {}
    for label, agent in zip(("gone", "kept"), agents):
        targets[label] = {("data_source", agent["id"]), ("connection", agent["connections"][0]["id"])}
        for kind, ident in targets[label]:
            r = test_client.post(f"/api/organizations/{org_id}/resource-grants", headers=headers, json={
                "resource_type": kind, "resource_id": ident, "principal_type": "user", "principal_id": me,
                "permissions": ["manage_connection"] if kind == "connection" else ["view"]})
            assert r.status_code in (200, 201, 409), r.text  # 409: the creator already has one

    assert test_client.delete(f"/api/data_sources/{agents[0]['id']}", headers=headers).status_code == 200
    r = test_client.delete(f"/api/connections/{agents[0]['connections'][0]['id']}", headers=headers)
    assert r.status_code in (200, 204), r.text

    listed = test_client.get(f"/api/organizations/{org_id}/resource-grants", headers=headers)
    assert listed.status_code == 200, listed.text
    left = {(g["resource_type"], g["resource_id"]) for g in listed.json()}
    assert not left & targets["gone"]
    assert targets["kept"] <= left
