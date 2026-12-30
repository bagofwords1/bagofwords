"""
RBAC end-to-end coverage for secrets (passwords and API keys the agent uses).

Permission model under test:
    personal secret    every member keeps their own; nobody else sees or uses it
    create_secrets     org permission — make an organization secret; the creator manages it
    manage_secrets     org permission — edit and share every organization secret
                       (implies create_secrets)
    secret: use        per-secret grant — the agent may use it in that person's runs
    secret: manage     per-secret grant — edit it and its access (implies use)
    is_org_wide        every member may use it

No route returns a value, to anyone.

World:
    admin     — full_admin (org owner)
    manager   — custom role with manage_secrets
    creator   — custom role with create_secrets
    creator2  — same role, a different person
    plain     — member, no secrets permission at all
    plain2    — another such member
"""
import uuid

import pytest


def _hdr(who, org_id):
    return {"Authorization": f"Bearer {who['token']}", "X-Organization-Id": str(org_id)}


def _name(prefix="SECRET"):
    return f"{prefix}_{uuid.uuid4().hex[:8]}".upper()


def _value():
    return f"val-{uuid.uuid4().hex}"


class Api:
    """Thin wrappers over the secret routes; every call returns the response."""

    def __init__(self, client, org_id):
        self.client = client
        self.org_id = org_id

    def create(self, who, **body):
        body.setdefault("name", _name())
        body.setdefault("value", _value())
        return self.client.post("/api/secrets", json=body, headers=_hdr(who, self.org_id))

    def created(self, who, **body):
        r = self.create(who, **body)
        assert r.status_code == 200, r.text
        return r.json()

    def get(self, who, secret_id):
        return self.client.get(f"/api/secrets/{secret_id}", headers=_hdr(who, self.org_id))

    def update(self, who, secret_id, **body):
        return self.client.put(f"/api/secrets/{secret_id}", json=body, headers=_hdr(who, self.org_id))

    def delete(self, who, secret_id):
        return self.client.delete(f"/api/secrets/{secret_id}", headers=_hdr(who, self.org_id))

    def org_ids(self, who):
        r = self.client.get("/api/secrets", headers=_hdr(who, self.org_id))
        assert r.status_code == 200, r.text
        return {s["id"] for s in r.json()}

    def mine(self, who):
        r = self.client.get("/api/secrets/mine", headers=_hdr(who, self.org_id))
        assert r.status_code == 200, r.text
        return r.json()

    def usable_org_ids(self, who):
        return {s["id"] for s in self.mine(who)["shared"]}

    def personal_ids(self, who):
        return {s["id"] for s in self.mine(who)["personal"]}

    def get_access(self, who, secret_id):
        return self.client.get(f"/api/secrets/{secret_id}/access", headers=_hdr(who, self.org_id))

    def set_access(self, who, secret_id, grants):
        return self.client.put(f"/api/secrets/{secret_id}/access", json={"grants": grants},
                               headers=_hdr(who, self.org_id))

    def grant(self, who, secret_id, *grants):
        r = self.set_access(who, secret_id, [
            {"principal_type": t, "principal_id": i, "permission": p} for t, i, p in grants])
        assert r.status_code == 200, r.text
        return r.json()

    def uses(self, who, secret_id):
        return self.client.get(f"/api/secrets/{secret_id}/uses", headers=_hdr(who, self.org_id))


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

    create_role_id = _role("create_secrets")
    manage_role_id = _role("manage_secrets")
    return {
        "org_id": org_id,
        "api": Api(test_client, org_id),
        "admin": admin,
        "manager": _member(manage_role_id),
        "creator": _member(create_role_id),
        "creator2": _member(create_role_id),
        "plain": _member(),
        "plain2": _member(),
        "create_role_id": create_role_id,
    }


# ── the value is write-only ──────────────────────────────────────────────

@pytest.mark.e2e
def test_no_route_returns_a_secret_value(world):
    api = world["api"]
    admin = world["admin"]
    personal_value, org_value, replaced = _value(), _value(), _value()

    personal = api.create(admin, value=personal_value)
    org = api.create(admin, scope="org", value=org_value, is_org_wide=True)
    assert personal.status_code == 200 and org.status_code == 200
    bodies = [personal.text, org.text]
    for secret in (personal.json(), org.json()):
        bodies.append(api.get(admin, secret["id"]).text)
        bodies.append(api.update(admin, secret["id"], description="changed").text)
    bodies.append(api.update(admin, org.json()["id"], value=replaced).text)
    bodies.append(api.get_access(admin, org.json()["id"]).text)
    bodies.append(api.uses(admin, org.json()["id"]).text)
    r = api.client.get("/api/secrets", headers=_hdr(admin, world["org_id"]))
    bodies.append(r.text)
    r = api.client.get("/api/secrets/mine", headers=_hdr(admin, world["org_id"]))
    bodies.append(r.text)
    bodies.append(api.client.get("/api/secrets/mine", headers=_hdr(world["plain"], world["org_id"])).text)

    for body in bodies:
        for value in (personal_value, org_value, replaced):
            assert value not in body
    assert "value" not in personal.json() and "encrypted_value" not in personal.json()


@pytest.mark.e2e
def test_replacing_a_value_is_recorded_without_exposing_it(world):
    api = world["api"]
    secret = api.created(world["plain"])
    first = secret["value_updated_at"]
    assert first

    r = api.update(world["plain"], secret["id"], value=_value())
    assert r.status_code == 200, r.text
    assert r.json()["value_updated_at"] >= first
    assert r.json()["name"] == secret["name"]


# ── personal secrets ─────────────────────────────────────────────────────

@pytest.mark.e2e
def test_every_member_keeps_personal_secrets_without_any_permission(world):
    api = world["api"]
    for who in ("plain", "creator", "manager", "admin"):
        secret = api.created(world[who])
        assert secret["scope"] == "personal"
        assert secret["owner_user_id"] == world[who]["user_id"]
        assert secret["can_manage"] is True
        assert secret["id"] in api.personal_ids(world[who])


@pytest.mark.e2e
def test_a_personal_secret_is_invisible_to_everyone_else_admins_included(world):
    api = world["api"]
    secret = api.created(world["plain"])

    for who in ("plain2", "creator", "manager", "admin"):
        other = world[who]
        assert secret["id"] not in api.personal_ids(other)
        assert secret["id"] not in api.usable_org_ids(other)
        assert secret["id"] not in api.org_ids(other)
        assert api.get(other, secret["id"]).status_code == 404, who
        assert api.update(other, secret["id"], description="x").status_code == 404, who
        assert api.update(other, secret["id"], value=_value()).status_code == 404, who
        assert api.delete(other, secret["id"]).status_code == 404, who
        assert api.uses(other, secret["id"]).status_code == 404, who

    assert api.get(world["plain"], secret["id"]).status_code == 200
    assert api.delete(world["plain"], secret["id"]).status_code == 200
    assert secret["id"] not in api.personal_ids(world["plain"])


@pytest.mark.e2e
def test_a_personal_secret_cannot_be_shared(world):
    api = world["api"]
    secret = api.created(world["plain"])
    r = api.set_access(world["plain"], secret["id"], [
        {"principal_type": "user", "principal_id": world["plain2"]["user_id"], "permission": "use"}])
    assert r.status_code == 400, r.text
    assert secret["id"] not in api.usable_org_ids(world["plain2"])
    # is_org_wide means nothing on a personal secret.
    wide = api.created(world["plain"], is_org_wide=True)
    assert wide["is_org_wide"] is False
    assert wide["id"] not in api.usable_org_ids(world["plain2"])


@pytest.mark.e2e
def test_names_are_unique_per_person_and_per_organization_not_across_them(world):
    api = world["api"]
    name = _name("SHARED_NAME")

    assert api.create(world["plain"], name=name).status_code == 200
    again = api.create(world["plain"], name=name)
    assert again.status_code == 409, again.text
    assert again.json()["error_code"] == "secret.name_taken"
    # Another person, and the organization, each have their own namespace.
    assert api.create(world["plain2"], name=name).status_code == 200
    assert api.create(world["admin"], scope="org", name=name).status_code == 200
    assert api.create(world["manager"], scope="org", name=name).status_code == 409


@pytest.mark.e2e
@pytest.mark.parametrize("bad", ["", "   ", "1STARTS_WITH_DIGIT", "PATH", "BOW_ENCRYPTION_KEY", "___"])
def test_a_name_that_cannot_be_an_environment_variable_is_refused(world, bad):
    r = world["api"].create(world["plain"], name=bad)
    assert r.status_code in (400, 422), r.text
    assert world["api"].personal_ids(world["plain"]) == set()


@pytest.mark.e2e
def test_a_name_is_normalized_to_what_the_agent_writes(world):
    secret = world["api"].created(world["plain"], name="acme portal-password")
    assert secret["name"] == "ACME_PORTAL_PASSWORD"


# ── organization secrets: who may create and manage ──────────────────────

@pytest.mark.e2e
def test_creating_an_organization_secret_needs_create_or_manage_secrets(world):
    api = world["api"]

    r = api.create(world["plain"], scope="org")
    assert r.status_code == 403, r.text
    assert r.json()["error_code"] == "secret.forbidden"
    assert api.org_ids(world["admin"]) == set(), "a refused create must leave nothing behind"
    assert api.mine(world["plain"])["can_create_org"] is False

    for who in ("creator", "manager", "admin"):
        body = api.created(world[who], scope="org")
        assert body["scope"] == "org"
        assert body["owner_user_id"] == world[who]["user_id"]
        assert body["can_manage"] is True
        assert api.mine(world[who])["can_create_org"] is True


@pytest.mark.e2e
def test_a_creator_manages_only_the_secrets_they_made_a_manager_all_of_them(world):
    api = world["api"]
    by_creator = api.created(world["creator"], scope="org")
    by_admin = api.created(world["admin"], scope="org")

    assert api.org_ids(world["creator"]) == {by_creator["id"]}
    assert api.org_ids(world["creator2"]) == set()
    assert api.org_ids(world["plain"]) == set()
    for who in ("manager", "admin"):
        assert api.org_ids(world[who]) == {by_creator["id"], by_admin["id"]}

    # creator2 holds create_secrets but not this secret.
    for call in (
        lambda who: api.get(who, by_creator["id"]),
        lambda who: api.update(who, by_creator["id"], description="x"),
        lambda who: api.update(who, by_creator["id"], value=_value()),
        lambda who: api.get_access(who, by_creator["id"]),
        lambda who: api.set_access(who, by_creator["id"], []),
        lambda who: api.uses(who, by_creator["id"]),
        lambda who: api.delete(who, by_creator["id"]),
    ):
        assert call(world["creator2"]).status_code == 403
        assert call(world["plain"]).status_code == 403

    assert api.update(world["manager"], by_creator["id"], description="by manager").status_code == 200
    assert api.update(world["creator"], by_creator["id"], value=_value()).status_code == 200
    assert api.delete(world["manager"], by_admin["id"]).status_code == 200
    assert api.org_ids(world["admin"]) == {by_creator["id"]}


@pytest.mark.e2e
def test_a_manage_grant_lets_a_plain_member_edit_and_share_that_one_secret(world):
    api = world["api"]
    secret = api.created(world["admin"], scope="org")
    other = api.created(world["admin"], scope="org")
    api.grant(world["admin"], secret["id"], ("user", world["plain"]["user_id"], "manage"))

    assert api.org_ids(world["plain"]) == {secret["id"]}
    assert api.update(world["plain"], secret["id"], description="mine now").status_code == 200
    assert api.get(world["plain"], other["id"]).status_code == 403
    # They can share it on, and the creator keeps manage whatever is sent.
    access = api.grant(world["plain"], secret["id"], ("user", world["plain2"]["user_id"], "use"))
    grants = {(g["principal_type"], g["principal_id"], g["permission"]) for g in access["grants"]}
    assert ("user", world["admin"]["user_id"], "manage") in grants
    assert ("user", world["plain2"]["user_id"], "use") in grants


# ── organization secrets: who may use ────────────────────────────────────

@pytest.mark.e2e
def test_an_organization_secret_is_usable_only_by_those_it_is_shared_with(world):
    api = world["api"]
    secret = api.created(world["creator"], scope="org")

    assert secret["id"] in api.usable_org_ids(world["creator"]), "its creator can use it"
    assert secret["id"] in api.usable_org_ids(world["manager"]), "manage_secrets implies use"
    assert secret["id"] in api.usable_org_ids(world["admin"])
    for who in ("plain", "plain2", "creator2"):
        assert secret["id"] not in api.usable_org_ids(world[who]), who

    api.grant(world["creator"], secret["id"], ("user", world["plain"]["user_id"], "use"))
    assert secret["id"] in api.usable_org_ids(world["plain"])
    assert secret["id"] not in api.usable_org_ids(world["plain2"])
    # Using it is not managing it.
    assert api.get(world["plain"], secret["id"]).status_code == 403
    assert api.update(world["plain"], secret["id"], value=_value()).status_code == 403
    assert secret["id"] not in api.org_ids(world["plain"])

    # Taking the grant away takes the secret away.
    api.grant(world["creator"], secret["id"])
    assert secret["id"] not in api.usable_org_ids(world["plain"])


@pytest.mark.e2e
def test_a_use_grant_to_a_group_or_role_reaches_its_members_only(world, create_group, add_user_to_group):
    api = world["api"]
    admin, org_id = world["admin"], world["org_id"]
    by_group = api.created(admin, scope="org")
    by_role = api.created(admin, scope="org")

    group = create_group(name=_name("group"), user_token=admin["token"], org_id=org_id)
    assert group.status_code == 200, group.text
    group_id = group.json()["id"]
    added = add_user_to_group(group_id=group_id, user_id=world["plain"]["user_id"],
                              user_token=admin["token"], org_id=org_id)
    assert added.status_code in (200, 201), added.text

    api.grant(admin, by_group["id"], ("group", group_id, "use"))
    api.grant(admin, by_role["id"], ("role", world["create_role_id"], "use"))

    shared = {s["id"]: s for s in api.mine(world["plain"])["shared"]}
    assert by_group["id"] in shared and shared[by_group["id"]]["via"] == "group"
    assert by_role["id"] not in shared
    assert by_group["id"] not in api.usable_org_ids(world["plain2"])

    for who in ("creator", "creator2"):
        shared = {s["id"]: s for s in api.mine(world[who])["shared"]}
        assert by_role["id"] in shared and shared[by_role["id"]]["via"] == "role", who
        assert by_group["id"] not in shared, who


@pytest.mark.e2e
def test_an_organization_wide_secret_is_usable_by_every_member(world):
    api = world["api"]
    secret = api.created(world["creator"], scope="org", is_org_wide=True)
    private = api.created(world["creator"], scope="org")

    for who in ("plain", "plain2", "creator2", "manager", "admin"):
        shared = {s["id"]: s for s in api.mine(world[who])["shared"]}
        assert secret["id"] in shared, who
    assert {s["id"]: s for s in api.mine(world["plain"])["shared"]}[secret["id"]]["via"] == "everyone"
    assert private["id"] not in api.usable_org_ids(world["plain"])
    # Usable by all, still editable only by those who manage it.
    assert api.update(world["plain"], secret["id"], description="x").status_code == 403

    assert api.update(world["creator"], secret["id"], is_org_wide=False).status_code == 200
    assert secret["id"] not in api.usable_org_ids(world["plain"])


@pytest.mark.e2e
def test_a_personal_secret_of_the_same_name_is_used_instead_of_the_organizations(world):
    api = world["api"]
    name = _name("OVERLAP")
    org = api.created(world["admin"], scope="org", name=name, is_org_wide=True)

    assert {s["id"]: s for s in api.mine(world["plain"])["shared"]}[org["id"]]["shadowed"] is False
    api.created(world["plain"], name=name)
    assert {s["id"]: s for s in api.mine(world["plain"])["shared"]}[org["id"]]["shadowed"] is True
    # Only for the person who has their own.
    assert {s["id"]: s for s in api.mine(world["plain2"])["shared"]}[org["id"]]["shadowed"] is False


@pytest.mark.e2e
def test_access_rejects_principals_of_another_organization(world, bootstrap_admin):
    api = world["api"]
    secret = api.created(world["admin"], scope="org")
    outsider = bootstrap_admin("outsider")
    assert outsider["org_id"] != world["org_id"]

    r = api.set_access(world["admin"], secret["id"], [
        {"principal_type": "user", "principal_id": outsider["user_id"], "permission": "use"}])
    assert r.status_code == 404, r.text
    # And the other organization cannot reach the secret at all.
    r = api.client.get(f"/api/secrets/{secret['id']}", headers=_hdr(outsider, outsider["org_id"]))
    assert r.status_code == 404, r.text


@pytest.mark.e2e
def test_deleting_an_organization_secret_removes_it_for_everyone(world):
    api = world["api"]
    secret = api.created(world["admin"], scope="org", is_org_wide=True)
    assert secret["id"] in api.usable_org_ids(world["plain"])

    assert api.delete(world["admin"], secret["id"]).status_code == 200
    assert secret["id"] not in api.usable_org_ids(world["plain"])
    assert api.get(world["admin"], secret["id"]).status_code == 404
    # The name is free again.
    assert api.create(world["admin"], scope="org", name=secret["name"]).status_code == 200
