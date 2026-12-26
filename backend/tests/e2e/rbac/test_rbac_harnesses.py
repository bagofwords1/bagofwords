"""
RBAC end-to-end coverage for harnesses (named sets of AI-setting overrides).

Permission model under test:
    create_harnesses   org permission — make a harness; the creator manages it
    manage_harnesses   org permission — edit every harness, choose the default
                       (implies create_harnesses)
    harness: use       per-harness grant — pick it in the prompt box
    harness: manage    per-harness grant — edit it and its access (implies use)

A harness is global (no agents; may be public and/or the org default) or
attached to agents (needs ``manage`` on each agent; comes with the agent).

World:
    admin     — full_admin (org owner)
    manager   — custom role with manage_harnesses
    creator   — custom role with create_harnesses
    creator2  — same role, a different person
    plain     — member, no harness permission at all
"""
import uuid

import pytest

from app.ai.harness import CATALOG


def _hdr(who, org_id):
    return {"Authorization": f"Bearer {who['token']}", "X-Organization-Id": str(org_id)}


def _name(prefix="harness"):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


class Api:
    """Thin wrappers over the harness routes; every call returns the response."""

    def __init__(self, client, org_id):
        self.client = client
        self.org_id = org_id

    def create(self, who, **body):
        body.setdefault("name", _name())
        return self.client.post("/api/harnesses", json=body, headers=_hdr(who, self.org_id))

    def created(self, who, **body):
        r = self.create(who, **body)
        assert r.status_code == 200, r.text
        return r.json()

    def get(self, who, harness_id):
        return self.client.get(f"/api/harnesses/{harness_id}", headers=_hdr(who, self.org_id))

    def update(self, who, harness_id, **body):
        return self.client.put(f"/api/harnesses/{harness_id}", json=body, headers=_hdr(who, self.org_id))

    def delete(self, who, harness_id):
        return self.client.delete(f"/api/harnesses/{harness_id}", headers=_hdr(who, self.org_id))

    def listed_ids(self, who):
        r = self.client.get("/api/harnesses", headers=_hdr(who, self.org_id))
        assert r.status_code == 200, r.text
        return {h["id"] for h in r.json()}

    def available(self, who, agent_ids=None):
        params = {"data_source_ids": ",".join(agent_ids)} if agent_ids else None
        r = self.client.get("/api/harnesses/available", params=params, headers=_hdr(who, self.org_id))
        assert r.status_code == 200, r.text
        return r.json()

    def pickable_ids(self, who, agent_ids=None):
        return {o["id"] for o in self.available(who, agent_ids)["items"]}

    def automatic_id(self, who, agent_ids=None):
        automatic = self.available(who, agent_ids)["automatic"]
        return automatic["id"] if automatic else None

    def get_access(self, who, harness_id):
        return self.client.get(f"/api/harnesses/{harness_id}/access", headers=_hdr(who, self.org_id))

    def set_access(self, who, harness_id, grants):
        return self.client.put(f"/api/harnesses/{harness_id}/access", json={"grants": grants},
                               headers=_hdr(who, self.org_id))

    def grant(self, who, harness_id, *grants):
        """Replace the harness's access with ``grants`` of (type, id, permission)."""
        r = self.set_access(who, harness_id, [
            {"principal_type": t, "principal_id": i, "permission": p} for t, i, p in grants])
        assert r.status_code == 200, r.text
        return r.json()

    def org_default(self, who):
        r = self.client.get("/api/harnesses/default", headers=_hdr(who, self.org_id))
        assert r.status_code == 200, r.text
        return r.json()

    def set_org_default(self, who, **body):
        return self.client.put("/api/harnesses/default", json=body, headers=_hdr(who, self.org_id))

    # reports

    def create_report(self, who, **body):
        body = {"title": _name("report"), "files": [], "data_sources": [], **body}
        return self.client.post("/api/reports", json=body, headers=_hdr(who, self.org_id))

    def update_report(self, who, report_id, **body):
        return self.client.put(f"/api/reports/{report_id}", json=body, headers=_hdr(who, self.org_id))

    def report_harness(self, who, report_id):
        r = self.client.get(f"/api/reports/{report_id}", headers=_hdr(who, self.org_id))
        assert r.status_code == 200, r.text
        return r.json()["harness_id"]


@pytest.fixture
def world(test_client, enterprise_license, bootstrap_admin, invite_user_to_org, create_role, assign_role):
    admin = bootstrap_admin("admin")
    org_id = admin["org_id"]

    def _role(permission):
        r = create_role(name=_name(permission), permissions=[permission],
                        user_token=admin["token"], org_id=org_id)
        assert r.status_code == 200, r.json()
        return r.json()["id"]

    def _member(role_id=None):
        m = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
        if role_id:
            r = assign_role(role_id=role_id, principal_type="user", principal_id=m["user_id"],
                            user_token=admin["token"], org_id=org_id)
            assert r.status_code in (200, 201), r.json()
        return m

    create_role_id = _role("create_harnesses")
    manage_role_id = _role("manage_harnesses")
    return {
        "org_id": org_id,
        "api": Api(test_client, org_id),
        "admin": admin,
        "manager": _member(manage_role_id),
        "creator": _member(create_role_id),
        "creator2": _member(create_role_id),
        "plain": _member(),
    }


# ── who may create ───────────────────────────────────────────────────────

@pytest.mark.e2e
def test_creating_a_harness_needs_create_or_manage_harnesses(world):
    api = world["api"]

    r = api.create(world["plain"])
    assert r.status_code == 403, r.text
    assert api.listed_ids(world["admin"]) == set(), "a refused create must leave nothing behind"

    for who in ("creator", "manager", "admin"):
        r = api.create(world[who], name=_name(who))
        assert r.status_code == 200, f"{who}: {r.text}"
        body = r.json()
        assert body["id"]
        assert body["scope"] == "global"
        assert body["owner_user_id"] == world[who]["user_id"]
        assert body["can_manage"] is True
        assert body["is_default"] is False and body["is_public"] is False


@pytest.mark.e2e
def test_a_plain_member_manages_nothing_but_is_offered_public_and_default_harnesses(world):
    api = world["api"]
    public = api.created(world["admin"], is_public=True)
    private = api.created(world["admin"])
    default = api.created(world["admin"], is_default=True)

    # The Harnesses page lists what you can edit: nothing for a plain member.
    assert api.listed_ids(world["plain"]) == set()
    # The prompt box offers what you can run with.
    pickable = api.pickable_ids(world["plain"])
    assert public["id"] in pickable
    assert default["id"] in pickable
    assert private["id"] not in pickable
    assert api.automatic_id(world["plain"]) == default["id"]

    # Being offered a harness is not being able to read or change its settings.
    for harness in (public, private, default):
        assert api.get(world["plain"], harness["id"]).status_code == 403
        assert api.update(world["plain"], harness["id"], description="mine now").status_code == 403
        assert api.delete(world["plain"], harness["id"]).status_code == 403
        assert api.get_access(world["plain"], harness["id"]).status_code == 403
        assert api.set_access(world["plain"], harness["id"], [
            {"principal_type": "user", "principal_id": world["plain"]["user_id"], "permission": "manage"},
        ]).status_code == 403
    assert api.listed_ids(world["admin"]) == {public["id"], private["id"], default["id"]}
    assert private["id"] not in api.pickable_ids(world["plain"])


@pytest.mark.e2e
def test_with_no_default_nothing_runs_automatically(world):
    api = world["api"]
    api.created(world["admin"], is_public=True)
    assert api.available(world["plain"])["automatic"] is None


# ── creators manage what they made, and only that ────────────────────────

@pytest.mark.e2e
def test_a_creator_manages_their_own_harness_and_nobody_elses(world):
    api = world["api"]
    mine = api.created(world["creator"], config={"agent_max_steps": 12})
    theirs = api.created(world["creator2"])
    admins = api.created(world["admin"])

    assert api.listed_ids(world["creator"]) == {mine["id"]}
    assert mine["id"] in api.pickable_ids(world["creator"]), "managing a harness implies using it"
    assert theirs["id"] not in api.pickable_ids(world["creator"])

    r = api.update(world["creator"], mine["id"], description="tuned", config={"agent_max_steps": 30})
    assert r.status_code == 200, r.text
    assert r.json()["description"] == "tuned"
    assert r.json()["config"] == {"agent_max_steps": 30}
    assert api.get(world["creator"], mine["id"]).json()["config"] == {"agent_max_steps": 30}

    for other in (theirs, admins):
        for r in (
            api.get(world["creator"], other["id"]),
            api.update(world["creator"], other["id"], description="hijacked"),
            api.delete(world["creator"], other["id"]),
            api.get_access(world["creator"], other["id"]),
            api.set_access(world["creator"], other["id"], []),
        ):
            assert r.status_code == 403, r.text
            assert r.json()["error_code"] == "harness.forbidden"
    assert api.get(world["creator2"], theirs["id"]).json()["description"] is None


@pytest.mark.e2e
def test_a_creator_cannot_choose_the_organizations_default(world):
    api = world["api"]

    r = api.create(world["creator"], is_default=True)
    assert r.status_code == 403, r.text
    assert api.listed_ids(world["creator"]) == set()

    mine = api.created(world["creator"])
    r = api.update(world["creator"], mine["id"], is_default=True)
    assert r.status_code == 403, r.text
    assert api.get(world["creator"], mine["id"]).json()["is_default"] is False
    assert api.automatic_id(world["plain"]) is None

    # Restating the current value is not choosing the default.
    r = api.update(world["creator"], mine["id"], is_default=False, description="still mine")
    assert r.status_code == 200, r.text

    # …and once an admin made it the default, its creator cannot unset it.
    assert api.update(world["manager"], mine["id"], is_default=True).status_code == 200
    assert api.update(world["creator"], mine["id"], is_default=False).status_code == 403
    assert api.automatic_id(world["plain"]) == mine["id"]


# ── manage_harnesses ─────────────────────────────────────────────────────

@pytest.mark.e2e
def test_manage_harnesses_edits_and_deletes_any_harness(world):
    api = world["api"]
    by_creator = api.created(world["creator"])
    by_admin = api.created(world["admin"])

    assert api.listed_ids(world["manager"]) == {by_creator["id"], by_admin["id"]}
    assert {by_creator["id"], by_admin["id"]} <= api.pickable_ids(world["manager"])

    for harness in (by_creator, by_admin):
        assert api.get(world["manager"], harness["id"]).status_code == 200
        r = api.update(world["manager"], harness["id"], description="reviewed")
        assert r.status_code == 200, r.text
        assert r.json()["description"] == "reviewed"
        assert api.get_access(world["manager"], harness["id"]).status_code == 200

    assert api.delete(world["manager"], by_creator["id"]).status_code == 200
    assert api.listed_ids(world["manager"]) == {by_admin["id"]}
    assert api.listed_ids(world["creator"]) == set()


@pytest.mark.e2e
def test_there_is_one_default_at_a_time(world):
    api = world["api"]
    first = api.created(world["manager"], is_default=True)
    assert first["is_default"] is True
    assert api.automatic_id(world["plain"]) == first["id"]

    # A new default on create replaces it…
    second = api.created(world["manager"], is_default=True)
    assert api.get(world["manager"], first["id"]).json()["is_default"] is False
    assert api.automatic_id(world["plain"]) == second["id"]

    # …and so does one chosen by update.
    assert api.update(world["manager"], first["id"], is_default=True).status_code == 200
    defaults = [h for h in (api.get(world["manager"], i).json() for i in (first["id"], second["id"]))
                if h["is_default"]]
    assert [h["id"] for h in defaults] == [first["id"]]
    assert api.automatic_id(world["plain"]) == first["id"]

    # The former default is no longer offered to people without access to it.
    assert second["id"] not in api.pickable_ids(world["plain"])

    # Unsetting it leaves the organization with none.
    assert api.update(world["manager"], first["id"], is_default=False).status_code == 200
    assert api.automatic_id(world["plain"]) is None


# ── per-harness access ───────────────────────────────────────────────────

@pytest.mark.e2e
def test_a_use_grant_to_a_user_offers_a_private_harness_until_it_is_removed(world):
    api = world["api"]
    private = api.created(world["creator"])
    plain, other = world["plain"], world["creator2"]
    assert private["id"] not in api.pickable_ids(plain)

    access = api.grant(world["creator"], private["id"], ("user", plain["user_id"], "use"))
    granted = {(g["principal_type"], g["principal_id"]): g["permission"] for g in access["grants"]}
    assert granted[("user", plain["user_id"])] == "use"

    assert private["id"] in api.pickable_ids(plain)
    assert private["id"] not in api.pickable_ids(other), "a grant is for the person it names"
    # `use` is not `manage`.
    assert api.listed_ids(plain) == set()
    assert api.get(plain, private["id"]).status_code == 403
    assert api.update(plain, private["id"], description="nope").status_code == 403

    api.grant(world["creator"], private["id"])
    assert private["id"] not in api.pickable_ids(plain)


@pytest.mark.e2e
def test_a_use_grant_to_a_group_reaches_its_members_only(world, create_group, add_user_to_group):
    api, admin, org_id = world["api"], world["admin"], world["org_id"]
    private = api.created(admin)
    group = create_group(name=_name("group"), user_token=admin["token"], org_id=org_id)
    assert group.status_code == 200, group.text
    group_id = group.json()["id"]
    added = add_user_to_group(group_id=group_id, user_id=world["plain"]["user_id"],
                              user_token=admin["token"], org_id=org_id)
    assert added.status_code in (200, 201), added.text

    access = api.grant(admin, private["id"], ("group", group_id, "use"))
    assert ("group", group_id, "use") in {
        (g["principal_type"], g["principal_id"], g["permission"]) for g in access["grants"]}

    assert private["id"] in api.pickable_ids(world["plain"])
    assert private["id"] not in api.pickable_ids(world["creator2"])
    assert api.get(world["plain"], private["id"]).status_code == 403

    # Read back, the access list is what was saved.
    read = api.get_access(admin, private["id"])
    assert read.status_code == 200, read.text
    assert ("group", group_id, "use") in {
        (g["principal_type"], g["principal_id"], g["permission"]) for g in read.json()["grants"]}

    api.grant(admin, private["id"])
    assert private["id"] not in api.pickable_ids(world["plain"])


@pytest.mark.e2e
def test_a_manage_grant_lets_a_member_edit_until_it_is_removed(world):
    api = world["api"]
    harness = api.created(world["creator"])
    plain = world["plain"]

    api.grant(world["creator"], harness["id"], ("user", plain["user_id"], "manage"))
    assert api.listed_ids(plain) == {harness["id"]}
    assert harness["id"] in api.pickable_ids(plain)
    got = api.get(plain, harness["id"])
    assert got.status_code == 200 and got.json()["can_manage"] is True
    r = api.update(plain, harness["id"], config={"limit_row_count": 250})
    assert r.status_code == 200, r.text
    assert api.get(world["creator"], harness["id"]).json()["config"] == {"limit_row_count": 250}
    assert api.get_access(plain, harness["id"]).status_code == 200
    # A per-harness manager still cannot choose the organization's default.
    assert api.update(plain, harness["id"], is_default=True).status_code == 403

    # Downgrading to `use` takes editing away but keeps picking.
    api.grant(world["creator"], harness["id"], ("user", plain["user_id"], "use"))
    assert api.update(plain, harness["id"], description="nope").status_code == 403
    assert harness["id"] in api.pickable_ids(plain)

    api.grant(world["creator"], harness["id"])
    assert api.listed_ids(plain) == set()
    assert api.get(plain, harness["id"]).status_code == 403
    assert harness["id"] not in api.pickable_ids(plain)


@pytest.mark.e2e
def test_the_owner_keeps_manage_whatever_the_access_list_says(world):
    api = world["api"]
    harness = api.created(world["creator"])
    owner = world["creator"]

    # An admin clears the list, then tries to demote the owner to `use`.
    for grants in ([], [("user", owner["user_id"], "use")]):
        access = api.grant(world["admin"], harness["id"], *grants)
        owner_grants = [g for g in access["grants"]
                        if (g["principal_type"], g["principal_id"]) == ("user", owner["user_id"])]
        assert [g["permission"] for g in owner_grants] == ["manage"]
        assert api.update(owner, harness["id"], description="still editable").status_code == 200


@pytest.mark.e2e
def test_access_cannot_name_someone_outside_the_organization(world, bootstrap_admin):
    api = world["api"]
    harness = api.created(world["admin"])
    outsider = bootstrap_admin("outsider")

    r = api.set_access(world["admin"], harness["id"], [
        {"principal_type": "user", "principal_id": outsider["user_id"], "permission": "use"}])
    assert r.status_code == 404, r.text
    saved = api.get_access(world["admin"], harness["id"]).json()["grants"]
    assert outsider["user_id"] not in {g["principal_id"] for g in saved}

    # An unknown permission is refused by the schema.
    r = api.set_access(world["admin"], harness["id"], [
        {"principal_type": "user", "principal_id": world["plain"]["user_id"], "permission": "own"}])
    assert r.status_code == 422, r.text


@pytest.mark.e2e
def test_only_a_harness_manager_offers_a_harness_to_everyone(world):
    """Public puts a harness in everyone's prompt box: an organization-level
    decision, like the default. Its creator shares it with named people instead."""
    api = world["api"]
    harness = api.created(world["creator"])
    assert harness["id"] not in api.pickable_ids(world["plain"])

    for r in (api.update(world["creator"], harness["id"], is_public=True),
              api.create(world["creator"], is_public=True)):
        assert r.status_code == 403, r.text
        assert r.json()["error_code"] == "harness.publish_forbidden"
    assert api.get(world["creator"], harness["id"]).json()["is_public"] is False
    assert harness["id"] not in api.pickable_ids(world["plain"])

    r = api.update(world["manager"], harness["id"], is_public=True)
    assert r.status_code == 200 and r.json()["is_public"] is True
    assert harness["id"] in api.pickable_ids(world["plain"])
    # Its creator can still edit it, and take it back.
    assert api.update(world["creator"], harness["id"], description="still mine").status_code == 200
    assert api.update(world["creator"], harness["id"], is_public=False).status_code == 200
    assert harness["id"] not in api.pickable_ids(world["plain"])


# ── harnesses attached to agents ─────────────────────────────────────────

@pytest.fixture
def agents(world, sqlite_data_source, grant_resource):
    """``open``: a public agent everyone can use; ``closed``: a private one.
    The creator manages ``open`` only."""
    admin, org_id = world["admin"], world["org_id"]
    open_agent = sqlite_data_source(name=_name("open"), user_token=admin["token"], org_id=org_id, is_public=True)
    closed = sqlite_data_source(name=_name("closed"), user_token=admin["token"], org_id=org_id, is_public=False)
    g = grant_resource(resource_type="data_source", resource_id=open_agent["id"], principal_type="user",
                       principal_id=world["creator"]["user_id"], permissions=["manage"],
                       user_token=admin["token"], org_id=org_id)
    assert g.status_code == 200, g.json()
    return {"open": open_agent["id"], "closed": closed["id"]}


@pytest.mark.e2e
def test_attaching_a_harness_to_an_agent_needs_manage_on_that_agent(world, agents):
    api = world["api"]

    # creator2 may create harnesses but manages no agent.
    for agent in (agents["open"], agents["closed"]):
        r = api.create(world["creator2"], data_source_ids=[agent])
        assert r.status_code == 403, r.text
        assert r.json()["error_code"] == "harness.agent_forbidden"
    # creator manages `open`, not `closed`; one unmanaged agent refuses the lot.
    assert api.create(world["creator"], data_source_ids=[agents["closed"]]).status_code == 403
    assert api.create(world["creator"], data_source_ids=[agents["open"], agents["closed"]]).status_code == 403
    assert api.listed_ids(world["admin"]) == set()

    r = api.create(world["creator"], data_source_ids=[agents["open"]], is_public=True)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["scope"] == "agents"
    assert [a["id"] for a in body["agents"]] == [agents["open"]]
    assert body["is_public"] is False, "public describes a global harness only"

    # The same gate on update, in both directions.
    mine = api.created(world["creator"])
    assert api.update(world["creator"], mine["id"], data_source_ids=[agents["closed"]]).status_code == 403
    assert api.get(world["creator"], mine["id"]).json()["scope"] == "global"
    attached = api.created(world["admin"], data_source_ids=[agents["closed"]])
    api.grant(world["admin"], attached["id"], ("user", world["creator"]["user_id"], "manage"))
    r = api.update(world["creator"], attached["id"], data_source_ids=[])
    assert r.status_code == 403, r.text
    assert api.delete(world["creator"], attached["id"]).status_code == 403
    assert api.get(world["admin"], attached["id"]).json()["scope"] == "agents"
    # Editing its settings does not touch the agent and stays allowed.
    assert api.update(world["creator"], attached["id"], description="tuned").status_code == 200

    # An agent that does not exist.
    assert api.create(world["admin"], data_source_ids=[str(uuid.uuid4())]).status_code == 404


@pytest.mark.e2e
def test_an_agent_harness_cannot_be_the_default(world, agents):
    api = world["api"]

    r = api.create(world["admin"], data_source_ids=[agents["open"]], is_default=True)
    assert r.status_code == 422, r.text
    assert r.json()["error_code"] == "harness.default_must_be_global"
    assert api.listed_ids(world["admin"]) == set()

    attached = api.created(world["admin"], data_source_ids=[agents["open"]])
    r = api.update(world["admin"], attached["id"], is_default=True)
    assert r.status_code == 422, r.text
    assert r.json()["error_code"] == "harness.default_must_be_global"

    # Nor can the default be attached to an agent.
    default = api.created(world["admin"], is_default=True)
    r = api.update(world["admin"], default["id"], data_source_ids=[agents["open"]])
    assert r.status_code == 422, r.text
    after = api.get(world["admin"], default["id"]).json()
    assert after["is_default"] is True and after["scope"] == "global"
    assert api.automatic_id(world["plain"]) == default["id"]


@pytest.mark.e2e
def test_an_agent_harness_comes_with_the_agent(world, agents):
    api = world["api"]
    plain = world["plain"]
    on_open = api.created(world["admin"], data_source_ids=[agents["open"]])
    on_closed = api.created(world["admin"], data_source_ids=[agents["closed"]])
    default = api.created(world["admin"], is_default=True)

    # A conversation with the open agent: its harness is offered and runs
    # automatically, ahead of the organization's default.
    offered = api.available(plain, [agents["open"]])
    assert on_open["id"] in {o["id"] for o in offered["items"]}
    assert offered["automatic"]["id"] == on_open["id"]
    assert offered["automatic"]["scope"] == "agents"
    assert on_closed["id"] not in {o["id"] for o in offered["items"]}

    # A conversation with another agent: not offered, even to an admin.
    for who in (plain, world["admin"]):
        assert on_open["id"] not in api.pickable_ids(who, [agents["closed"]])
    assert api.automatic_id(world["admin"], [agents["closed"]]) == on_closed["id"]

    # No agent selected: offered for the agents this person can use; the
    # default is what runs.
    assert on_open["id"] in api.pickable_ids(plain)
    assert on_closed["id"] not in api.pickable_ids(plain), "plain cannot use the closed agent"
    assert on_closed["id"] in api.pickable_ids(world["admin"])
    assert api.automatic_id(plain) == default["id"]

    # Coming with the agent is not managing it.
    assert api.listed_ids(plain) == set()
    assert api.get(plain, on_open["id"]).status_code == 403


# ── organization boundary ────────────────────────────────────────────────

@pytest.mark.e2e
def test_another_organizations_harness_does_not_exist(world, bootstrap_admin, test_client, agents):
    api = world["api"]
    ours = api.created(world["admin"], name="Shared name", is_public=True, config={"agent_max_steps": 9})

    other_admin = bootstrap_admin("other")
    assert other_admin["org_id"] != world["org_id"]
    theirs = Api(test_client, other_admin["org_id"])

    for r in (
        theirs.get(other_admin, ours["id"]),
        theirs.update(other_admin, ours["id"], description="hijacked"),
        theirs.delete(other_admin, ours["id"]),
        theirs.get_access(other_admin, ours["id"]),
        theirs.set_access(other_admin, ours["id"], []),
    ):
        assert r.status_code == 404, r.text
        assert r.json()["error_code"] == "harness.not_found"
    assert theirs.listed_ids(other_admin) == set()
    offered = theirs.available(other_admin)
    assert offered["items"] == [] and offered["automatic"] is None
    # Nor can it be put on one of their conversations.
    assert theirs.create_report(other_admin, harness_id=ours["id"]).status_code == 404
    # Nor can their harness be attached to one of our agents.
    assert theirs.create(other_admin, data_source_ids=[agents["open"]]).status_code == 404

    # Names are unique per organization, not globally.
    assert theirs.create(other_admin, name="Shared name").status_code == 200
    # A default chosen over there does not become ours.
    theirs.created(other_admin, is_default=True)
    assert api.automatic_id(world["plain"]) is None

    untouched = api.get(world["admin"], ours["id"])
    assert untouched.status_code == 200
    assert untouched.json()["description"] is None
    assert untouched.json()["config"] == {"agent_max_steps": 9}


# ── validation ───────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_names_are_unique_whatever_the_case(world):
    api = world["api"]
    base = _name("Fast Lane")
    first = api.created(world["creator"], name=base)
    second = api.created(world["creator2"])

    # Taken across owners, not just your own.
    for who, variant in (("creator", base.upper()), ("creator2", base.lower()), ("admin", f"  {base}  ")):
        r = api.create(world[who], name=variant)
        assert r.status_code == 409, f"{variant!r}: {r.text}"
        assert r.json()["error_code"] == "harness.name_taken"

    r = api.update(world["creator2"], second["id"], name=base.swapcase())
    assert r.status_code == 409, r.text
    assert r.json()["error_code"] == "harness.name_taken"
    assert api.get(world["creator2"], second["id"]).json()["name"] == second["name"]

    # Re-casing your own name is not a clash.
    r = api.update(world["creator"], first["id"], name=base.upper())
    assert r.status_code == 200, r.text
    assert r.json()["name"] == base.upper()

    # A deleted harness frees its name.
    assert api.delete(world["creator"], first["id"]).status_code == 200
    assert api.create(world["creator2"], name=base).status_code == 200

    # A blank name is no name.
    assert api.create(world["creator"], name="   ").status_code == 422


@pytest.mark.e2e
@pytest.mark.parametrize("config", [
    {"not_a_setting": 1},
    {"agent_max_steps": 0},
    {"agent_max_steps": 10_000},
    {"agent_max_steps": "12"},
    {"agent_max_steps": True},
    {"enable_web_fetch": "yes"},
    {"context_profile": "enormous"},
    {"limit_row_count": 100, "prompt_rate_limit_per_day": -1},
], ids=["unknown-key", "below-min", "above-max", "string-for-int", "bool-for-int",
        "string-for-bool", "unknown-choice", "one-bad-among-good"])
def test_an_invalid_config_is_refused_on_create_and_update(world, config):
    api = world["api"]
    r = api.create(world["creator"], config=config)
    assert r.status_code == 422, r.text
    assert r.json()["error_code"] == "harness.config_invalid"
    assert api.listed_ids(world["creator"]) == set()

    good = {"agent_max_steps": 15, "enable_web_fetch": False}
    harness = api.created(world["creator"], config=good)
    r = api.update(world["creator"], harness["id"], config=config)
    assert r.status_code == 422, r.text
    assert r.json()["error_code"] == "harness.config_invalid"
    assert api.get(world["creator"], harness["id"]).json()["config"] == good


@pytest.mark.e2e
def test_a_config_holds_only_what_the_harness_changes(world):
    api = world["api"]
    config = {
        "agent_max_steps": 40,
        "enable_web_fetch": False,
        "context_profile": "slim",
        "prompt_rate_limit_per_hour": 0,       # 0 = lift the limit: a value, kept
        "limit_row_count": None,               # None = follow the organization
    }
    harness = api.created(world["creator"], config=config)
    expected = {k: v for k, v in config.items() if v is not None}
    assert harness["config"] == expected
    assert api.get(world["creator"], harness["id"]).json()["config"] == expected

    # An update replaces the config; omitting it leaves it alone.
    assert api.update(world["creator"], harness["id"], description="x").json()["config"] == expected
    r = api.update(world["creator"], harness["id"], config={"agent_max_steps": 41})
    assert r.json()["config"] == {"agent_max_steps": 41}
    assert api.update(world["creator"], harness["id"], config={}).json()["config"] == {}


@pytest.mark.e2e
def test_any_member_can_read_the_catalog_of_settings(world):
    r = world["api"].client.get("/api/harnesses/catalog", headers=_hdr(world["plain"], world["org_id"]))
    assert r.status_code == 200, r.text
    body = r.json()
    assert {s["key"] for s in body["settings"]} == set(CATALOG)
    assert {s["group"] for s in body["settings"]} <= set(body["groups"])
    # Every setting says what to validate against.
    for s in body["settings"]:
        assert s["type"] in ("boolean", "integer", "choice", "text")
        if s["type"] == "text":
            assert s["max_length"]
        if s["type"] == "integer":
            assert s["minimum"] is not None and s["maximum"] is not None
        if s["type"] == "choice":
            assert s["choices"]


@pytest.mark.e2e
def test_harness_routes_need_a_signed_in_member(world, test_client):
    api = world["api"]
    harness = api.created(world["admin"], is_public=True)
    anonymous = {"X-Organization-Id": str(world["org_id"])}
    for method, path in (
        ("get", "/api/harnesses"),
        ("get", "/api/harnesses/available"),
        ("get", "/api/harnesses/catalog"),
        ("get", f"/api/harnesses/{harness['id']}"),
        ("delete", f"/api/harnesses/{harness['id']}"),
    ):
        r = getattr(test_client, method)(path, headers=anonymous)
        assert r.status_code in (401, 403), f"{method} {path}: {r.status_code}"
    assert api.get(world["admin"], harness["id"]).status_code == 200


# ── picking a harness for a conversation ─────────────────────────────────

@pytest.mark.e2e
def test_a_conversation_stores_a_harness_its_owner_may_pick(world):
    api = world["api"]
    plain = world["plain"]
    public = api.created(world["admin"], is_public=True)
    private = api.created(world["admin"])

    r = api.create_report(plain, harness_id=public["id"])
    assert r.status_code == 200, r.text
    report_id = r.json()["id"]
    assert r.json()["harness_id"] == public["id"]
    assert api.report_harness(plain, report_id) == public["id"]

    # One they cannot pick is refused, on create and on update, and the
    # conversation keeps what it had.
    r = api.create_report(plain, harness_id=private["id"])
    assert r.status_code == 403, r.text
    assert r.json()["error_code"] == "harness.not_available"
    r = api.update_report(plain, report_id, harness_id=private["id"])
    assert r.status_code == 403, r.text
    assert r.json()["error_code"] == "harness.not_available"
    assert api.report_harness(plain, report_id) == public["id"]

    # One that does not exist.
    r = api.update_report(plain, report_id, harness_id=str(uuid.uuid4()))
    assert r.status_code == 404, r.text
    assert r.json()["error_code"] == "harness.not_found"
    assert api.report_harness(plain, report_id) == public["id"]

    # An unrelated edit leaves the choice alone; "" clears it.
    r = api.update_report(plain, report_id, title="renamed")
    assert r.status_code == 200, r.text
    assert api.report_harness(plain, report_id) == public["id"]
    r = api.update_report(plain, report_id, harness_id="")
    assert r.status_code == 200, r.text
    assert r.json()["harness_id"] is None
    assert api.report_harness(plain, report_id) is None

    # Once granted `use`, the private one can be picked.
    api.grant(world["admin"], private["id"], ("user", plain["user_id"], "use"))
    r = api.update_report(plain, report_id, harness_id=private["id"])
    assert r.status_code == 200, r.text
    assert r.json()["harness_id"] == private["id"]
    assert api.report_harness(plain, report_id) == private["id"]


@pytest.mark.e2e
def test_a_conversation_without_a_choice_has_no_harness(world):
    api = world["api"]
    api.created(world["admin"], is_default=True)
    r = api.create_report(world["plain"])
    assert r.status_code == 200, r.text
    # The default runs automatically; it is not written onto the conversation.
    assert r.json()["harness_id"] is None


@pytest.mark.e2e
def test_an_agent_harness_fits_only_conversations_with_its_agent(world, agents, sqlite_data_source):
    api = world["api"]
    plain, admin = world["plain"], world["admin"]
    other_open = sqlite_data_source(name=_name("other"), user_token=admin["token"],
                                    org_id=world["org_id"], is_public=True)["id"]
    on_open = api.created(admin, data_source_ids=[agents["open"]])

    r = api.create_report(plain, data_sources=[agents["open"]], harness_id=on_open["id"])
    assert r.status_code == 200, r.text
    assert r.json()["harness_id"] == on_open["id"]

    for who in (plain, admin):
        r = api.create_report(who, data_sources=[other_open], harness_id=on_open["id"])
        assert r.status_code == 403, r.text
        assert r.json()["error_code"] == "harness.not_available"

    elsewhere = api.create_report(plain, data_sources=[other_open])
    assert elsewhere.status_code == 200, elsewhere.text
    r = api.update_report(plain, elsewhere.json()["id"], harness_id=on_open["id"])
    assert r.status_code == 403, r.text
    assert api.report_harness(plain, elsewhere.json()["id"]) is None


@pytest.fixture
def runs(monkeypatch, world, test_client):
    """The organization's default model (never called), and the settings each
    run was given. Only the agent loop is stubbed."""
    from app.ai.agent_v2 import AgentV2
    r = test_client.post("/api/llm/providers", headers=_hdr(world["admin"], world["org_id"]), json={
        "name": _name("openai"), "provider_type": "openai", "credentials": {"api_key": "sk-test-not-used"},
        "models": [{"model_id": "gpt-6-luna", "name": "GPT-6 Luna", "is_custom": False, "is_default": True}],
    })
    assert r.status_code == 200, r.text
    seen = []

    async def fake_main_execution(self):
        seen.append({"harness": getattr(self.organization_settings, "harness_id", None),
                     "row_limit": self.organization_settings.get_config("limit_row_count").value,
                     "asks": [d.question for d in await self._custom_decisions()]})
        self.system_completion.status = "success"
        self.db.add(self.system_completion)
        await self.db.commit()
    monkeypatch.setattr(AgentV2, "main_execution", fake_main_execution)
    return seen


@pytest.mark.e2e
@pytest.mark.parametrize("stream", [True, False], ids=["streamed", "not_streamed"])
def test_an_agents_harness_holds_on_every_turn_however_it_is_sent(
        world, agents, runs, test_client, sqlite_data_source, stream):
    api = world["api"]
    plain, admin = world["plain"], world["admin"]
    question = "Is the user asking how the assistant is built?"
    on_open = api.created(admin, data_source_ids=[agents["open"]], config={"limit_row_count": 50},
                          decisions=[{"question": question, "action": "block"}])
    picked = api.created(admin, is_public=True)

    def turn(**report):
        r = api.create_report(plain, **report)
        assert r.status_code == 200, r.text
        r = test_client.post(f"/api/reports/{r.json()['id']}/completions", params={"background": False},
                             json={"prompt": {"content": "hi"}, "stream": stream},
                             headers=_hdr(plain, world["org_id"]))
        assert r.status_code == 200, r.text
        return runs[-1]

    # Nobody picked a harness: the agent's runs, with its checks.
    assert turn(data_sources=[agents["open"]]) == {"harness": on_open["id"], "row_limit": 50, "asks": [question]}
    # Another one was picked: it runs, under the agent's stricter limit.
    other = turn(data_sources=[agents["open"]], harness_id=picked["id"])
    assert (other["harness"], other["row_limit"]) == (picked["id"], 50)
    # Another agent's conversation is not touched by it.
    elsewhere = sqlite_data_source(name=_name("other"), user_token=admin["token"],
                                   org_id=world["org_id"], is_public=True)["id"]
    assert turn(data_sources=[elsewhere])["harness"] is None
    assert len(runs) == 3


# ── delete ───────────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_a_deleted_harness_is_gone_everywhere(world):
    api = world["api"]
    plain = world["plain"]
    doomed = api.created(world["manager"], is_public=True)
    kept = api.created(world["manager"], is_public=True)
    api.grant(world["manager"], doomed["id"], ("user", plain["user_id"], "manage"))
    assert doomed["id"] in api.pickable_ids(plain) and doomed["id"] in api.listed_ids(plain)

    r = api.delete(world["manager"], doomed["id"])
    assert r.status_code == 200, r.text

    for who in ("creator", "plain", "admin", "manager"):
        assert doomed["id"] not in api.listed_ids(world[who]), who
        assert doomed["id"] not in api.pickable_ids(world[who]), who
        assert api.get(world[who], doomed["id"]).status_code == 404, who
    assert api.update(world["manager"], doomed["id"], description="back").status_code == 404
    assert api.delete(world["manager"], doomed["id"]).status_code == 404
    assert api.get_access(world["admin"], doomed["id"]).status_code == 404
    # It can no longer be picked for a conversation.
    assert api.create_report(plain, harness_id=doomed["id"]).status_code == 404

    # The other harness is untouched.
    assert kept["id"] in api.listed_ids(world["manager"])
    assert kept["id"] in api.pickable_ids(plain)


@pytest.mark.e2e
def test_deleting_the_default_leaves_no_default(world):
    api = world["api"]
    default = api.created(world["manager"], is_default=True)
    assert api.automatic_id(world["plain"]) == default["id"]
    assert api.delete(world["manager"], default["id"]).status_code == 200
    offered = api.available(world["plain"])
    assert offered["items"] == [] and offered["automatic"] is None


# ── the share picker ─────────────────────────────────────────────────────

@pytest.mark.e2e
def test_only_a_harness_manager_reads_who_it_can_be_shared_with(world, bootstrap_admin, test_client, create_group):
    api, org_id = world["api"], world["org_id"]
    harness = api.created(world["creator"])
    group = create_group(name=_name("group"), user_token=world["admin"]["token"], org_id=org_id)
    assert group.status_code == 200, group.text
    outsider = bootstrap_admin("outsider")
    path = f"/api/harnesses/{harness['id']}/access/candidates"

    # The creator holds no view_members permission, yet can share their harness.
    r = test_client.get(path, headers=_hdr(world["creator"], org_id))
    assert r.status_code == 200, r.text
    candidates = {(c["principal_type"], c["principal_id"]) for c in r.json()}
    for who in ("admin", "manager", "creator", "creator2", "plain"):
        assert ("user", world[who]["user_id"]) in candidates, who
    assert ("group", group.json()["id"]) in candidates
    assert ("user", outsider["user_id"]) not in candidates, "people of another organization are not candidates"
    assert all(c["name"] for c in r.json())

    # It is the organization's member list: not for people who cannot edit the harness.
    for who in ("plain", "creator2"):
        assert test_client.get(path, headers=_hdr(world[who], org_id)).status_code == 403, who
    assert test_client.get(path, headers=_hdr(outsider, outsider["org_id"])).status_code == 404



@pytest.mark.e2e
def test_available_does_not_name_the_harness_of_an_agent_the_caller_cannot_use(world, agents):
    """`automatic` tells the prompt box what runs when nothing is picked. The
    harness of an agent the caller has no access to is not theirs to learn."""
    api = world["api"]
    on_closed = api.created(world["admin"], data_source_ids=[agents["closed"]])

    offered = api.available(world["plain"], [agents["closed"]])
    assert offered["items"] == []
    assert offered["automatic"] is None
    # Someone who can use the agent is still told.
    assert api.automatic_id(world["admin"], [agents["closed"]]) == on_closed["id"]


@pytest.mark.e2e
def test_deleting_a_harness_returns_its_conversations_to_automatic(world):
    api = world["api"]
    public = api.created(world["admin"], is_public=True)
    kept = api.created(world["admin"], is_public=True)
    r = api.create_report(world["plain"], harness_id=public["id"])
    assert r.status_code == 200, r.text
    other = api.create_report(world["plain"], harness_id=kept["id"])
    assert other.status_code == 200, other.text

    assert api.delete(world["admin"], public["id"]).status_code == 200

    assert api.report_harness(world["plain"], r.json()["id"]) is None
    assert api.report_harness(world["plain"], other.json()["id"]) == kept["id"], "only the deleted pick is cleared"


@pytest.mark.e2e
def test_deleting_an_agent_detaches_its_harness_without_opening_it_up(world, test_client, sqlite_data_source):
    """The harness outlives the agent, but must not become something everyone
    runs with or can pick: it is left private, for its managers to deal with."""
    api = world["api"]
    admin = world["admin"]
    agent_id = sqlite_data_source(name=_name("doomed"), user_token=admin["token"],
                                  org_id=world["org_id"], is_public=True)["id"]
    attached = api.created(admin, data_source_ids=[agent_id])

    r = test_client.delete(f"/api/data_sources/{agent_id}", headers=_hdr(admin, world["org_id"]))
    assert r.status_code in (200, 204), r.text

    after = api.get(admin, attached["id"])
    assert after.status_code == 200, after.text
    body = after.json()
    assert body["agents"] == [] and body["scope"] == "global"
    assert body["is_public"] is False and body["is_default"] is False
    assert attached["id"] not in api.pickable_ids(world["plain"])
    assert api.automatic_id(world["plain"]) is None


# ── what a harness may set ───────────────────────────────────────────────

def _org_value(api, who, key):
    return next(s for s in api.org_default(who)["settings"] if s["key"] == key)


@pytest.mark.e2e
def test_a_harness_may_tighten_safety_and_limits_but_only_an_admin_loosens_them(world):
    api = world["api"]
    base = {key: _org_value(api, world["admin"], key)["organization_value"]
            for key in ("enable_web_fetch", "limit_row_count", "prompt_rate_limit_per_minute")}
    assert base["enable_web_fetch"] is False and not base["prompt_rate_limit_per_minute"], \
        "the test assumes the shipped defaults: web fetch off, no rate limit"

    # Tightening: anyone who can make a harness.
    tighter = {"limit_row_count": base["limit_row_count"] - 1, "prompt_rate_limit_per_minute": 5}
    mine = api.created(world["creator"], config=tighter)
    assert mine["config"] == tighter

    # Loosening: refused, per setting, and nothing is saved.
    for looser in ({"enable_web_fetch": True}, {"limit_row_count": base["limit_row_count"] + 1}):
        for r in (api.create(world["creator"], config=looser),
                  api.update(world["creator"], mine["id"], config={**tighter, **looser}),
                  api.create(world["manager"], config=looser)):   # managing harnesses is not administering the org
            assert r.status_code == 422, r.text
            assert r.json()["error_code"] == "harness.setting_looser"
            assert r.json()["params"]["key"] == next(iter(looser))
    assert api.get(world["creator"], mine["id"]).json()["config"] == tighter
    # A setting with no strict side is the editor's to change either way.
    assert api.update(world["creator"], mine["id"], config={**tighter, "agent_max_steps": 400}).status_code == 200

    # An organization admin may loosen; the harness's other managers can then
    # still edit it without having to undo that.
    loose = api.created(world["admin"], config={"enable_web_fetch": True})
    api.grant(world["admin"], loose["id"], ("user", world["creator"]["user_id"], "manage"))
    r = api.update(world["creator"], loose["id"], config={"enable_web_fetch": True, "agent_max_steps": 7})
    assert r.status_code == 200, r.text
    assert r.json()["config"] == {"enable_web_fetch": True, "agent_max_steps": 7}


@pytest.mark.e2e
def test_a_locked_setting_cannot_be_changed_by_any_harness_until_unlocked(world):
    api = world["api"]
    # Only an organization admin edits the organization default.
    for who in ("plain", "creator", "manager"):
        r = api.set_org_default(world[who], locked=["agent_max_steps"])
        assert r.status_code == 403, f"{who}: {r.text}"
    assert api.org_default(world["admin"])["locked"] == []

    before = api.created(world["creator"], config={"agent_max_steps": 5})
    r = api.set_org_default(world["admin"], locked=["agent_max_steps"])
    assert r.status_code == 200, r.text
    assert r.json()["locked"] == ["agent_max_steps"]
    row = _org_value(api, world["plain"], "agent_max_steps")
    assert row["locked"] is True and row["lock"] == "organization"

    # Nobody sets it in a harness now, the admin who locked it included.
    for who in ("creator", "manager", "admin"):
        r = api.create(world[who], config={"agent_max_steps": 9})
        assert r.status_code == 422, f"{who}: {r.text}"
        assert r.json()["error_code"] == "harness.setting_locked"
        assert r.json()["params"]["key"] == "agent_max_steps"
    assert api.update(world["creator"], before["id"], config={"agent_max_steps": 6}).status_code == 422
    # A harness that already held a value keeps it stored and stays editable.
    r = api.update(world["creator"], before["id"], config={"agent_max_steps": 5, "agent_loop_retries": 1})
    assert r.status_code == 200, r.text
    # Other settings are unaffected.
    assert api.create(world["creator"], config={"agent_loop_retries": 1}).status_code == 200

    assert api.set_org_default(world["admin"], locked=[]).status_code == 200
    assert api.create(world["creator"], config={"agent_max_steps": 9}).status_code == 200


@pytest.mark.e2e
def test_the_organization_default_holds_the_organizations_values(world):
    api = world["api"]
    everyone = api.org_default(world["plain"])
    assert everyone["can_edit"] is False
    assert {s["key"] for s in everyone["settings"]} == set(CATALOG)
    assert api.org_default(world["admin"])["can_edit"] is True

    r = api.set_org_default(world["admin"], config={"agent_max_steps": 12})
    assert r.status_code == 200, r.text
    assert _org_value(api, world["plain"], "agent_max_steps")["organization_value"] == 12
    # The same checks as any harness value, and nothing changes when one fails.
    for bad in ({"config": {"agent_max_steps": 99999}}, {"config": {"nope": 1}}, {"locked": ["nope"]}):
        r = api.set_org_default(world["admin"], **bad)
        assert r.status_code == 422, r.text
        assert r.json()["error_code"] == "harness.config_invalid"
    assert _org_value(api, world["plain"], "agent_max_steps")["organization_value"] == 12
    assert api.org_default(world["admin"])["locked"] == []


@pytest.mark.e2e
def test_a_harness_can_be_shared_with_a_role(world, create_role, assign_role):
    api, admin, org_id = world["api"], world["admin"], world["org_id"]
    role = create_role(name=_name("analysts"), permissions=[], user_token=admin["token"], org_id=org_id)
    assert role.status_code == 200, role.text
    role_id = role.json()["id"]
    r = assign_role(role_id=role_id, principal_type="user", principal_id=world["plain"]["user_id"],
                    user_token=admin["token"], org_id=org_id)
    assert r.status_code in (200, 201), r.text
    harness = api.created(admin)
    assert harness["id"] not in api.pickable_ids(world["plain"])

    access = api.grant(admin, harness["id"], ("role", role_id, "use"))
    assert ("role", role_id, "use") in {(g["principal_type"], g["principal_id"], g["permission"]) for g in access["grants"]}
    assert harness["id"] in api.pickable_ids(world["plain"])
    assert harness["id"] not in api.pickable_ids(world["creator2"]), "only the role's members"
    assert harness["id"] not in api.listed_ids(world["plain"]), "use is not manage"

    api.grant(admin, harness["id"])
    assert harness["id"] not in api.pickable_ids(world["plain"])


@pytest.mark.e2e
def test_the_prompt_box_is_told_what_the_caller_may_edit(world):
    api = world["api"]
    mine = api.created(world["creator"])
    api.grant(world["creator"], mine["id"], ("user", world["plain"]["user_id"], "use"))

    for who, can_create, can_manage in (("creator", True, True), ("plain", False, False), ("manager", True, True)):
        offered = api.available(world[who])
        assert offered["can_create"] is can_create, who
        row = next(o for o in offered["items"] if o["id"] == mine["id"])
        assert row["can_manage"] is can_manage, who
