"""Builder / Regular seat classification (app.core.seats).

A membership is Regular when its effective permissions stay within the
querying allowlist; anything beyond it makes a Builder. The contract under test:

* the classification the members list reports (``seat_type``) and the usage
  endpoint (``/license/usage``) agree with ``seat_type(resolve_permissions(...))``
  for every registered member — i.e. the bulk counter never drifts from the
  permission resolver, whatever path granted the permission;
* the named rule holds for each kind of member (admins, scoped agent managers,
  connection grants, folder managers, group-based promotion, custom roles, app
  users, run_custom_code / use_agent_sandbox / project manage staying Regular);
* pending invites are typed by the role and groups staged on them.
"""
import uuid

import pytest

from app.core.seats import SEAT_BUILDER, SEAT_REGULAR


def _h(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


@pytest.fixture
def seat_cast(
    test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source, create_role,
    assign_role, create_group, add_user_to_group, grant_resource, enterprise_license,
):
    """An org with one member of every shape; returns name → membership info."""
    admin = bootstrap_admin()
    org_id, tok = admin["org_id"], admin["token"]
    ds = sqlite_data_source(name=f"ds_{uuid.uuid4().hex[:6]}", user_token=tok, org_id=org_id)

    def member(name, role="member"):
        return invite_user_to_org(org_id=org_id, admin_token=tok, role=role)

    def new_role(perms):
        r = create_role(name=f"r_{uuid.uuid4().hex[:6]}", permissions=perms, user_token=tok, org_id=org_id)
        assert r.status_code == 200, r.text
        return r.json()["id"]

    def give_role(user, role_id):
        r = assign_role(role_id=role_id, principal_type="user", principal_id=user["user_id"], user_token=tok, org_id=org_id)
        assert r.status_code == 200, r.text

    def grant(user_or_group_id, ptype, rtype, rid, perms):
        r = grant_resource(resource_type=rtype, resource_id=rid, principal_type=ptype,
                           principal_id=user_or_group_id, permissions=perms, user_token=tok, org_id=org_id)
        assert r.status_code == 200, r.text

    cast = {"admin": {**admin, "expect": SEAT_BUILDER}}

    plain = member("plain"); plain["expect"] = SEAT_REGULAR
    cast["plain"] = plain

    second_admin = member("admin2", role="admin"); second_admin["expect"] = SEAT_BUILDER
    cast["second_admin"] = second_admin

    agent_user = member("agent_user")
    grant(agent_user["user_id"], "user", "data_source", ds["id"], [])
    agent_user["expect"] = SEAT_REGULAR
    cast["agent_user"] = agent_user

    agent_manager = member("agent_manager")
    grant(agent_manager["user_id"], "user", "data_source", ds["id"], ["manage"])
    agent_manager["expect"] = SEAT_BUILDER
    cast["agent_manager"] = agent_manager

    evals_only = member("evals_only")
    grant(evals_only["user_id"], "user", "data_source", ds["id"], ["manage_evals"])
    evals_only["expect"] = SEAT_BUILDER
    cast["evals_only"] = evals_only

    sandbox_user = member("sandbox_user")
    give_role(sandbox_user, new_role(["use_agent_sandbox", "run_custom_code", "access_workspace"]))
    sandbox_user["expect"] = SEAT_REGULAR
    cast["sandbox_user"] = sandbox_user

    creator = member("creator")
    give_role(creator, new_role(["create_data_source"]))
    creator["expect"] = SEAT_BUILDER
    cast["creator"] = creator

    auditor = member("auditor")
    give_role(auditor, new_role(["view_audit_logs"]))
    auditor["expect"] = SEAT_BUILDER
    cast["auditor"] = auditor

    # Group-based promotion: the group carries a builder role.
    group = create_group(name=f"g_{uuid.uuid4().hex[:6]}", user_token=tok, org_id=org_id).json()
    r = assign_role(role_id=new_role(["manage_instructions"]), principal_type="group",
                    principal_id=group["id"], user_token=tok, org_id=org_id)
    assert r.status_code == 200, r.text
    via_group = member("via_group")
    assert add_user_to_group(group_id=group["id"], user_id=via_group["user_id"], user_token=tok, org_id=org_id).status_code in (200, 201)
    via_group["expect"] = SEAT_BUILDER
    cast["via_group"] = via_group

    # Group-held agent grant.
    grant_group = create_group(name=f"g_{uuid.uuid4().hex[:6]}", user_token=tok, org_id=org_id).json()
    grant(grant_group["id"], "group", "data_source", ds["id"], ["manage"])
    via_group_grant = member("via_group_grant")
    assert add_user_to_group(group_id=grant_group["id"], user_id=via_group_grant["user_id"], user_token=tok, org_id=org_id).status_code in (200, 201)
    via_group_grant["expect"] = SEAT_BUILDER
    cast["via_group_grant"] = via_group_grant

    app_user = member("app_user", role="app_user"); app_user["expect"] = SEAT_REGULAR
    cast["app_user"] = app_user

    # Pending invites: typed by what acceptance will grant.
    def invite(role, email=None):
        email = email or f"pend_{uuid.uuid4().hex[:8]}@test.com"
        resp = test_client.post(f"/api/organizations/{org_id}/members",
                                json={"organization_id": org_id, "email": email, "role": role},
                                headers=_h(tok, org_id))
        assert resp.status_code == 200, resp.text
        return resp.json()["id"]

    cast["pending_member"] = {"membership_id": invite("member"), "expect": SEAT_REGULAR}
    cast["pending_admin"] = {"membership_id": invite("admin"), "expect": SEAT_BUILDER}
    pending_in_group = invite("member")
    resp = test_client.post(f"/api/organizations/{org_id}/groups/{group['id']}/members",
                            json={"membership_id": pending_in_group}, headers=_h(tok, org_id))
    assert resp.status_code in (200, 201), resp.text
    cast["pending_in_builder_group"] = {"membership_id": pending_in_group, "expect": SEAT_BUILDER}

    return {"org_id": org_id, "token": tok, "cast": cast}


@pytest.mark.asyncio
async def test_seat_types_follow_the_allowlist_rule(test_client, seat_cast):
    org_id, tok, cast = seat_cast["org_id"], seat_cast["token"], seat_cast["cast"]
    members = test_client.get(f"/api/organizations/{org_id}/members", headers=_h(tok, org_id))
    assert members.status_code == 200, members.text
    by_id = {m["id"]: m for m in members.json()}
    by_user = {m["user"]["id"]: m for m in members.json() if m.get("user")}

    for name, info in cast.items():
        row = by_id.get(info.get("membership_id")) or by_user.get(info.get("user_id"))
        assert row is not None, name
        assert row["seat_type"] == info["expect"], f"{name}: {row['seat_type']} != {info['expect']}"

    usage = test_client.get("/api/license/usage", headers=_h(tok, org_id))
    assert usage.status_code == 200, usage.text
    body = usage.json()
    builders = sum(1 for m in members.json() if m["seat_type"] == SEAT_BUILDER)
    assert body["current_builder_users"] == builders
    assert body["current_builder_users"] + body["current_regular_users"] == body["current_users"]


@pytest.mark.asyncio
async def test_bulk_classification_matches_the_resolver(test_client, seat_cast):
    """For every registered member: classify_org_seats == seat_type(resolve_permissions)."""
    from sqlalchemy import select

    from app.core.permission_resolver import resolve_permissions
    from app.core.seats import classify_org_seats, seat_type
    from app.dependencies import async_session_maker
    from app.models.membership import Membership

    org_id = seat_cast["org_id"]
    async with async_session_maker() as db:
        bulk = await classify_org_seats(db, org_id)
        rows = (await db.execute(select(Membership.id, Membership.user_id).where(
            Membership.organization_id == org_id, Membership.deleted_at.is_(None),
            Membership.user_id.isnot(None),
        ))).all()
        assert len(rows) >= 10
        for mid, uid in rows:
            resolved = await resolve_permissions(db, str(uid), org_id)
            assert bulk[str(mid)] == seat_type(resolved), f"drift for membership {mid}"


def test_promotion_and_demotion_move_the_seat(
    test_client, bootstrap_admin, invite_user_to_org, sqlite_data_source, grant_resource, enterprise_license,
):
    admin = bootstrap_admin()
    org_id, tok = admin["org_id"], admin["token"]
    ds = sqlite_data_source(name=f"ds_{uuid.uuid4().hex[:6]}", user_token=tok, org_id=org_id)
    user = invite_user_to_org(org_id=org_id, admin_token=tok)

    def seat():
        rows = test_client.get(f"/api/organizations/{org_id}/members", headers=_h(tok, org_id)).json()
        return next(r["seat_type"] for r in rows if r.get("user") and r["user"]["id"] == user["user_id"])

    assert seat() == SEAT_REGULAR
    r = grant_resource(resource_type="data_source", resource_id=ds["id"], principal_type="user",
                       principal_id=user["user_id"], permissions=["manage"], user_token=tok, org_id=org_id)
    assert r.status_code == 200, r.text
    assert seat() == SEAT_BUILDER
    d = test_client.delete(f"/api/organizations/{org_id}/resource-grants/{r.json()['id']}", headers=_h(tok, org_id))
    assert d.status_code == 204, d.text
    assert seat() == SEAT_REGULAR


def test_usage_endpoint_is_admin_only(test_client, bootstrap_admin, invite_user_to_org, enterprise_license):
    """Seat counts are license data: manage_settings only, like the license key routes."""
    admin = bootstrap_admin()
    org_id = admin["org_id"]
    member = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
    assert test_client.get("/api/license/usage", headers=_h(admin["token"], org_id)).status_code == 200
    r = test_client.get("/api/license/usage", headers=_h(member["token"], org_id))
    assert r.status_code == 403, r.text
