"""Handing an agent to a new owner: ``POST /data_sources/{id}/transfer``.

Contract:
* the agent's owner, or a full admin, may make any active member of the
  organization the owner; nobody else may (not even another agent manager);
* afterwards the new owner holds everything ownership gives: they are the
  ``owner_user_id``, they have a ``manage`` grant on the agent, and they
  manage it even if that grant is later removed;
* the previous owner keeps ``manage`` through a grant, so nothing they could
  do is lost, but it is now an ordinary grant the new owner can take away;
* the target must be a person who is still an active member of this
  organization: unknown users, members of another organization, removed
  members and service accounts are refused, and nothing changes;
* an agent whose owner left can be recovered by an admin, which is what
  unblocks the owner-only "limited access" folder setting;
* a transfer that would newly exceed a Builder seat cap is refused whole;
* every transfer is audited.
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.ee import license as ee_license
from tests.e2e.rbac.test_rbac_agent_manager_stories import group_world, _hdr  # noqa: F401


def _transfer(test_client, actor, org_id, agent_id, user_id):
    return test_client.post(
        f"/api/data_sources/{agent_id}/transfer",
        json={"user_id": user_id},
        headers=_hdr(actor["token"], org_id),
    )


def _owner(test_client, admin, org_id, agent_id):
    r = test_client.get(f"/api/data_sources/{agent_id}", headers=_hdr(admin["token"], org_id))
    assert r.status_code == 200, r.text
    return r.json()["owner_user_id"]


def _user_grants(test_client, admin, org_id, agent_id):
    """user id → permissions of their grant on the agent."""
    r = test_client.get(f"/api/data_sources/{agent_id}/members", headers=_hdr(admin["token"], org_id))
    assert r.status_code == 200, r.text
    return {m["principal_id"]: set(m.get("permissions") or []) for m in r.json() if m["principal_type"] == "user"}


def _can_manage(test_client, actor, org_id, agent_id) -> bool:
    r = test_client.put(
        f"/api/data_sources/{agent_id}",
        json={"description": f"edited {uuid.uuid4().hex[:6]}"},
        headers=_hdr(actor["token"], org_id),
    )
    assert r.status_code in (200, 403, 404), r.text
    return r.status_code == 200


def _remove_grant(test_client, actor, org_id, agent_id, user_id):
    return test_client.delete(
        f"/api/data_sources/{agent_id}/members/{user_id}",
        params={"principal_type": "user"},
        headers=_hdr(actor["token"], org_id),
    )


# ── who may hand an agent over, and what the new owner gets ─────────────────

@pytest.mark.e2e
@pytest.mark.parametrize("target_had_access", [False, True], ids=["new-to-agent", "already-a-member"])
@pytest.mark.parametrize("actor_key", ["m1", "admin"], ids=["by-owner", "by-admin"])
def test_transfer_moves_ownership_and_keeps_previous_owner_a_manager(
    test_client, group_world, grant_resource, actor_key, target_had_access,
):
    w = group_world
    org_id, admin, m1 = w["org_id"], w["admin"], w["m1"]
    agent_id = w["agent1"]["id"]  # owned by m1
    target = w["outsider"]
    if target_had_access:
        ok = grant_resource(resource_type="data_source", resource_id=agent_id, principal_type="user",
                            principal_id=target["user_id"], permissions=[],
                            user_token=admin["token"], org_id=org_id)
        assert ok.status_code == 200, ok.text
    assert not _can_manage(test_client, target, org_id, agent_id)

    r = _transfer(test_client, w[actor_key], org_id, agent_id, target["user_id"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["owner_user_id"] == target["user_id"]
    assert body["previous_owner_user_id"] == m1["user_id"]

    assert _owner(test_client, admin, org_id, agent_id) == target["user_id"]
    grants = _user_grants(test_client, admin, org_id, agent_id)
    assert "manage" in grants[target["user_id"]]
    assert "manage" in grants[m1["user_id"]]
    assert _can_manage(test_client, target, org_id, agent_id)
    assert _can_manage(test_client, m1, org_id, agent_id)


def _drop_connection_grants(test_client, admin, org_id, user_id):
    """Remove a user's connection grants: creating an agent with a new
    connection also makes its creator that connection's manager, which on its
    own reaches every agent on the connection. Connections are not part of an
    agent's transfer, so a test about ownership takes that path away first."""
    r = test_client.get(
        f"/api/organizations/{org_id}/resource-grants",
        params={"resource_type": "connection", "principal_type": "user", "principal_id": user_id},
        headers=_hdr(admin["token"], org_id),
    )
    assert r.status_code == 200, r.text
    assert r.json(), "expected the creator's connection grant"
    for g in r.json():
        d = test_client.delete(f"/api/organizations/{org_id}/resource-grants/{g['id']}",
                               headers=_hdr(admin["token"], org_id))
        assert d.status_code == 204, d.text


@pytest.mark.e2e
def test_ownership_itself_moves_not_just_a_grant(test_client, group_world):
    """Ownership gives `manage` with no grant behind it. Before the transfer
    that holds for the old owner; after it, for the new owner, and the old
    owner keeps only an ordinary grant, which the new owner can take away."""
    w = group_world
    org_id, admin, m1, target = w["org_id"], w["admin"], w["m1"], w["outsider"]
    agent_id = w["agent1"]["id"]
    _drop_connection_grants(test_client, admin, org_id, m1["user_id"])

    assert _remove_grant(test_client, admin, org_id, agent_id, m1["user_id"]).status_code == 204
    assert _can_manage(test_client, m1, org_id, agent_id), "the owner manages without a grant"

    assert _transfer(test_client, m1, org_id, agent_id, target["user_id"]).status_code == 200

    assert _remove_grant(test_client, admin, org_id, agent_id, target["user_id"]).status_code == 204
    assert _can_manage(test_client, target, org_id, agent_id), "the new owner manages without a grant"

    assert _can_manage(test_client, m1, org_id, agent_id), "the previous owner kept manage as a grant"
    assert _remove_grant(test_client, target, org_id, agent_id, m1["user_id"]).status_code == 204
    assert not _can_manage(test_client, m1, org_id, agent_id)


@pytest.mark.e2e
def test_connection_access_is_not_part_of_the_transfer(test_client, group_world):
    """The agent changes hands; access through its connection does not. The
    previous owner's connection grant still reaches the agent and is listed as
    inherited access, where the agent's managers can see where it comes from."""
    w = group_world
    org_id, admin, m1, target = w["org_id"], w["admin"], w["m1"], w["outsider"]
    agent_id = w["agent1"]["id"]

    assert _transfer(test_client, m1, org_id, agent_id, target["user_id"]).status_code == 200
    assert _remove_grant(test_client, target, org_id, agent_id, m1["user_id"]).status_code == 204

    assert _can_manage(test_client, m1, org_id, agent_id)
    r = test_client.get(f"/api/data_sources/{agent_id}/inherited_access", headers=_hdr(target["token"], org_id))
    assert r.status_code == 200, r.text
    via_connection = [p for p in r.json()["principals"]
                      if p["principal_id"] == m1["user_id"] and p["source_type"] == "connection"]
    assert via_connection and via_connection[0]["access"] == "manage", r.json()


@pytest.mark.e2e
def test_previous_owner_cannot_take_the_agent_back(test_client, group_world):
    w = group_world
    org_id, m1, m2, target = w["org_id"], w["m1"], w["m2"], w["outsider"]
    agent_id = w["agent1"]["id"]

    assert _transfer(test_client, m1, org_id, agent_id, target["user_id"]).status_code == 200
    # Still a manager, no longer the owner: handing it on is not theirs to do.
    back = _transfer(test_client, m1, org_id, agent_id, m2["user_id"])
    assert back.status_code == 403, back.text
    assert back.json()["error_code"] == "data_source.transfer_forbidden"
    assert _owner(test_client, w["admin"], org_id, agent_id) == target["user_id"]


@pytest.mark.e2e
@pytest.mark.parametrize("access", [["manage"], []], ids=["manager", "query-member"])
def test_only_owner_or_admin_may_transfer(test_client, group_world, grant_resource, access):
    w = group_world
    org_id, admin, m1, m2, outsider = w["org_id"], w["admin"], w["m1"], w["m2"], w["outsider"]
    agent_id = w["agent1"]["id"]
    ok = grant_resource(resource_type="data_source", resource_id=agent_id, principal_type="user",
                        principal_id=m2["user_id"], permissions=access,
                        user_token=admin["token"], org_id=org_id)
    assert ok.status_code == 200, ok.text

    # Neither to a third person nor to themselves.
    for target in (outsider, m2):
        r = _transfer(test_client, m2, org_id, agent_id, target["user_id"])
        assert r.status_code == 403, r.text
    assert _owner(test_client, admin, org_id, agent_id) == m1["user_id"]


@pytest.mark.e2e
def test_member_without_access_cannot_transfer(test_client, group_world):
    w = group_world
    org_id = w["org_id"]
    r = _transfer(test_client, w["outsider"], org_id, w["agent1"]["id"], w["outsider"]["user_id"])
    assert r.status_code in (403, 404), r.text
    assert _owner(test_client, w["admin"], org_id, w["agent1"]["id"]) == w["m1"]["user_id"]


@pytest.mark.e2e
def test_transfer_to_current_owner_changes_nothing(test_client, group_world):
    w = group_world
    org_id, m1 = w["org_id"], w["m1"]
    agent_id = w["agent1"]["id"]
    before = _user_grants(test_client, w["admin"], org_id, agent_id)

    r = _transfer(test_client, m1, org_id, agent_id, m1["user_id"])
    assert r.status_code == 200, r.text
    assert r.json()["owner_user_id"] == m1["user_id"]
    assert _user_grants(test_client, w["admin"], org_id, agent_id) == before


# ── who can be the new owner ────────────────────────────────────────────────

@pytest.fixture
def ineligible_targets(test_client, group_world, bootstrap_admin, invite_user_to_org):
    """User ids that are not an active person in group_world's organization."""
    w = group_world
    org_id, admin = w["org_id"], w["admin"]

    other_org = bootstrap_admin("elsewhere")

    removed = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
    r = test_client.delete(
        f"/api/organizations/{org_id}/members/{removed['membership_id']}",
        headers=_hdr(admin["token"], org_id),
    )
    assert r.status_code == 204, r.text

    sa = test_client.post("/api/service_accounts", json={"name": f"sa_{uuid.uuid4().hex[:8]}"},
                          headers=_hdr(admin["token"], org_id))
    assert sa.status_code == 200, sa.text

    return {
        "unknown user": str(uuid.uuid4()),
        "member of another organization": other_org["user_id"],
        "removed member": removed["user_id"],
        "service account": ("service_account", sa.json()["id"]),
    }


async def _service_account_user_id(sa_id):
    # The service-account API never exposes the backing user row, which is the
    # principal an owner would be; read it from the table.
    from app.dependencies import async_session_maker
    from app.models.service_account import ServiceAccount

    async with async_session_maker() as session:
        sa = await session.get(ServiceAccount, sa_id)
        return str(sa.user_id)


@pytest.mark.e2e
@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [
    "unknown user", "member of another organization", "removed member", "service account",
])
async def test_target_must_be_an_active_person_in_the_organization(
    test_client, group_world, ineligible_targets, kind,
):
    w = group_world
    org_id, admin, m1 = w["org_id"], w["admin"], w["m1"]
    agent_id = w["agent1"]["id"]
    target = ineligible_targets[kind]
    if isinstance(target, tuple):
        target = await _service_account_user_id(target[1])
    before = _user_grants(test_client, admin, org_id, agent_id)

    r = _transfer(test_client, admin, org_id, agent_id, target)
    assert r.status_code == 400, r.text
    assert r.json()["error_code"] == "data_source.transfer_invalid_target"
    assert _owner(test_client, admin, org_id, agent_id) == m1["user_id"]
    assert _user_grants(test_client, admin, org_id, agent_id) == before


@pytest.mark.e2e
def test_agent_of_another_organization_is_not_found(test_client, group_world, bootstrap_admin):
    w = group_world
    other = bootstrap_admin("other")
    r = _transfer(test_client, other, other["org_id"], w["agent1"]["id"], other["user_id"])
    assert r.status_code in (403, 404), r.text
    assert _owner(test_client, w["admin"], w["org_id"], w["agent1"]["id"]) == w["m1"]["user_id"]


# ── recovery: the owner left ────────────────────────────────────────────────

@pytest.mark.e2e
def test_admin_recovers_agent_whose_owner_left(test_client, group_world):
    """An owner who left blocks the owner-only "limited access" setting; an
    admin handing the agent to an active member unblocks it."""
    w = group_world
    org_id, admin, m1, m2 = w["org_id"], w["admin"], w["m1"], w["m2"]
    agent_id = w["agent1"]["id"]

    members = test_client.get(f"/api/organizations/{org_id}/members", headers=_hdr(admin["token"], org_id)).json()
    m1_membership = next(m["id"] for m in members if m.get("user") and m["user"]["id"] == m1["user_id"])
    assert test_client.delete(f"/api/organizations/{org_id}/members/{m1_membership}",
                              headers=_hdr(admin["token"], org_id)).status_code == 204

    def limit_access():
        return test_client.put(f"/api/folders/agents/{agent_id}/inheritance", json={"limited_access": True},
                               headers=_hdr(admin["token"], org_id))

    assert limit_access().status_code == 409

    r = _transfer(test_client, admin, org_id, agent_id, m2["user_id"])
    assert r.status_code == 200, r.text
    assert r.json()["previous_owner_user_id"] == m1["user_id"]
    assert limit_access().status_code == 200
    assert _can_manage(test_client, m2, org_id, agent_id)


# ── seats and audit ─────────────────────────────────────────────────────────

@pytest.fixture
def builder_cap(monkeypatch):
    def _set(builders: int):
        info = ee_license.LicenseInfo(
            licensed=True, tier="enterprise", org_name="transfer-tests",
            features=["audit_logs", "custom_roles", "usage_limits"],
            license_id="transfer-tests", expires_at=datetime.now(timezone.utc) + timedelta(days=30),
            max_users=-1, max_builder_users=builders, max_regular_users=-1,
        )
        monkeypatch.setattr(ee_license, "get_license_info", lambda force_refresh=False: info)
        monkeypatch.setattr(ee_license, "is_enterprise_licensed", lambda: True)
    return _set


@pytest.mark.e2e
def test_transfer_refused_whole_when_builder_seats_are_full(
    test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source, builder_cap,
):
    admin = bootstrap_admin("seats")
    org_id = admin["org_id"]
    agent = sqlite_data_source(name=f"seat_{uuid.uuid4().hex[:6]}", user_token=admin["token"], org_id=org_id)
    regular = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
    builder_cap(1)  # the admin holds the only Builder seat

    r = _transfer(test_client, admin, org_id, agent["id"], regular["user_id"])
    assert r.status_code == 402, r.text
    assert r.json()["error_code"] == "license.builder_seat_limit"
    assert _owner(test_client, admin, org_id, agent["id"]) == admin["user_id"]
    assert regular["user_id"] not in _user_grants(test_client, admin, org_id, agent["id"])

    builder_cap(2)
    assert _transfer(test_client, admin, org_id, agent["id"], regular["user_id"]).status_code == 200
    assert _owner(test_client, admin, org_id, agent["id"]) == regular["user_id"]


@pytest.mark.e2e
def test_transfer_is_audited(test_client, group_world):
    w = group_world
    org_id, admin, m1, target = w["org_id"], w["admin"], w["m1"], w["outsider"]
    agent_id = w["agent1"]["id"]
    assert _transfer(test_client, m1, org_id, agent_id, target["user_id"]).status_code == 200

    r = test_client.get("/api/enterprise/audit", params={"page_size": 100}, headers=_hdr(admin["token"], org_id))
    assert r.status_code == 200, r.text
    items = r.json().get("items", r.json())
    events = [e for e in items if e.get("action") == "data_source.ownership_transferred"]
    assert len(events) == 1, items
    event = events[0]
    assert event["resource_id"] == agent_id
    assert event["details"]["from_user_id"] == m1["user_id"]
    assert event["details"]["to_user_id"] == target["user_id"]


@pytest.mark.e2e
@pytest.mark.parametrize("actor_key", ["m1", "admin"], ids=["by-owner", "by-admin"])
def test_new_owner_is_notified(test_client, group_world, actor_key):
    w = group_world
    org_id, target = w["org_id"], w["outsider"]
    agent_id = w["agent1"]["id"]

    def ownership_notes():
        r = test_client.get("/api/notifications", headers=_hdr(target["token"], org_id))
        assert r.status_code == 200, r.text
        return [n for n in r.json()["items"] if n["type"] == "agent_ownership"]

    assert ownership_notes() == []
    assert _transfer(test_client, w[actor_key], org_id, agent_id, target["user_id"]).status_code == 200
    notes = ownership_notes()
    assert len(notes) == 1, notes
    assert notes[0]["link"] == f"/agents/{agent_id}"
    assert notes[0]["subject"]["data_source_id"] == agent_id
