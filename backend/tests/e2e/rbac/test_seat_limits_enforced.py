"""License Builder / Regular seat caps are enforced on every path that changes
who holds which seat (app.core.seats).

Contract:
* a change that would newly exceed a cap is refused with HTTP 402 and a typed
  body naming the cap (``error_code`` + ``params.limit_type``), and nothing of
  it is persisted;
* the overall ``max_users`` cap still applies alongside the two new caps;
* promotion moves a seat Regular→Builder and demotion moves it back — both
  resulting counts are checked;
* an org already over a cap (license lowered) keeps everyone's access and may
  make any change that leaves usage the same or lowers it;
* identity-provider sync skips the one change that does not fit and carries on;
* -1 / omitted means unlimited; 0 means no seats of that type.
"""
import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.ee import license as ee_license
from app.settings.config import settings
from tests.fixtures.http import auth_headers as _h

FEATURES = ["audit_logs", "scim", "custom_roles", "ldap", "usage_limits", "domain_signup"]


@pytest.fixture
def seat_license(monkeypatch):
    """Activate an enterprise license with the given seat caps (callable; call
    again to change the caps mid-test, as a renewed/replaced license would)."""
    def _set(*, builders: int = -1, regulars: int = -1, total: int = -1):
        info = ee_license.LicenseInfo(
            licensed=True, tier="enterprise", org_name="seat-tests", features=FEATURES,
            license_id="seat-tests", expires_at=datetime.now(timezone.utc) + timedelta(days=30),
            max_users=total, max_builder_users=builders, max_regular_users=regulars,
        )
        monkeypatch.setattr(ee_license, "get_license_info", lambda force_refresh=False: info)
        monkeypatch.setattr(ee_license, "is_enterprise_licensed", lambda: True)
    _set()
    return _set


@pytest.fixture
def org(bootstrap_admin, seat_license):
    return bootstrap_admin()


def _usage(test_client, org):
    r = test_client.get("/api/license/usage", headers=_h(org["token"], org["org_id"]))
    assert r.status_code == 200, r.text
    return r.json()


def _assert_seat_error(resp, limit_type):
    assert resp.status_code == 402, resp.text
    body = resp.json()
    assert body["error_code"] == {
        "builder": "license.builder_seat_limit",
        "regular": "license.regular_seat_limit",
        "total": "license.user_limit",
    }[limit_type]
    assert body["params"]["limit_type"] == limit_type


def _seat_of(test_client, org, user_id):
    rows = test_client.get(f"/api/organizations/{org['org_id']}/members", headers=_h(org["token"], org["org_id"])).json()
    return next(r["seat_type"] for r in rows if r.get("user") and r["user"]["id"] == user_id)


def _invite(test_client, org, role="member"):
    email = f"seat_{uuid.uuid4().hex[:8]}@test.com"
    return test_client.post(
        f"/api/organizations/{org['org_id']}/members",
        json={"organization_id": org["org_id"], "email": email, "role": role},
        headers=_h(org["token"], org["org_id"]),
    )


# ── direct grants, role assignment, role definitions, groups ────────────────

def test_agent_manager_grant_refused_when_builder_seats_are_full(
    test_client, org, seat_license, invite_user_to_org, sqlite_data_source, grant_resource,
):
    ds = sqlite_data_source(name=f"ds_{uuid.uuid4().hex[:6]}", user_token=org["token"], org_id=org["org_id"])
    user = invite_user_to_org(org_id=org["org_id"], admin_token=org["token"])
    seat_license(builders=1)  # the admin holds it

    resp = grant_resource(resource_type="data_source", resource_id=ds["id"], principal_type="user",
                          principal_id=user["user_id"], permissions=["manage"],
                          user_token=org["token"], org_id=org["org_id"])
    _assert_seat_error(resp, "builder")
    assert _seat_of(test_client, org, user["user_id"]) == "regular"  # nothing persisted

    # A Regular-only grant (plain agent access) still goes through.
    ok = grant_resource(resource_type="data_source", resource_id=ds["id"], principal_type="user",
                        principal_id=user["user_id"], permissions=[],
                        user_token=org["token"], org_id=org["org_id"])
    assert ok.status_code == 200, ok.text

    # Promoting through an edit of that grant is checked the same way.
    upgrade = lambda: test_client.put(
        f"/api/organizations/{org['org_id']}/resource-grants/{ok.json()['id']}",
        json={"permissions": ["manage"]}, headers=_h(org["token"], org["org_id"]))
    _assert_seat_error(upgrade(), "builder")
    seat_license(builders=2)
    again = upgrade()
    assert again.status_code == 200, again.text
    assert _seat_of(test_client, org, user["user_id"]) == "builder"


def test_admin_role_assignment_refused_when_builder_seats_are_full(
    test_client, org, seat_license, invite_user_to_org, get_system_role, assign_role,
):
    user = invite_user_to_org(org_id=org["org_id"], admin_token=org["token"])
    admin_role = get_system_role("admin", user_token=org["token"], org_id=org["org_id"])
    seat_license(builders=1)
    resp = assign_role(role_id=admin_role["id"], principal_type="user", principal_id=user["user_id"],
                       user_token=org["token"], org_id=org["org_id"])
    _assert_seat_error(resp, "builder")
    assert _seat_of(test_client, org, user["user_id"]) == "regular"


def test_role_definition_edit_that_promotes_every_holder_is_checked_as_a_whole(
    test_client, org, seat_license, invite_user_to_org, create_role, update_role, assign_role,
):
    role = create_role(name=f"r_{uuid.uuid4().hex[:6]}", permissions=["access_workspace"],
                       user_token=org["token"], org_id=org["org_id"]).json()
    holders = [invite_user_to_org(org_id=org["org_id"], admin_token=org["token"]) for _ in range(2)]
    for h in holders:
        assert assign_role(role_id=role["id"], principal_type="user", principal_id=h["user_id"],
                           user_token=org["token"], org_id=org["org_id"]).status_code == 200
    # Room for one more Builder, but the edit would make two.
    seat_license(builders=2)
    resp = update_role(role_id=role["id"], permissions=["access_workspace", "create_data_source"],
                       user_token=org["token"], org_id=org["org_id"])
    _assert_seat_error(resp, "builder")
    assert {_seat_of(test_client, org, h["user_id"]) for h in holders} == {"regular"}

    seat_license(builders=3)
    ok = update_role(role_id=role["id"], permissions=["access_workspace", "create_data_source"],
                     user_token=org["token"], org_id=org["org_id"])
    assert ok.status_code == 200, ok.text
    assert _usage(test_client, org)["current_builder_users"] == 3


def test_group_membership_that_promotes_is_refused(
    test_client, org, seat_license, invite_user_to_org, create_role, assign_role, create_group, add_user_to_group,
):
    builder_role = create_role(name=f"r_{uuid.uuid4().hex[:6]}", permissions=["manage_instructions"],
                               user_token=org["token"], org_id=org["org_id"]).json()
    group = create_group(name=f"g_{uuid.uuid4().hex[:6]}", user_token=org["token"], org_id=org["org_id"]).json()
    assert assign_role(role_id=builder_role["id"], principal_type="group", principal_id=group["id"],
                       user_token=org["token"], org_id=org["org_id"]).status_code == 200
    user = invite_user_to_org(org_id=org["org_id"], admin_token=org["token"])
    seat_license(builders=1)
    resp = add_user_to_group(group_id=group["id"], user_id=user["user_id"], user_token=org["token"], org_id=org["org_id"])
    _assert_seat_error(resp, "builder")
    assert _seat_of(test_client, org, user["user_id"]) == "regular"


# ── invites (pending memberships) ───────────────────────────────────────────

def test_pending_admin_invite_takes_a_builder_seat(test_client, org, seat_license):
    seat_license(builders=2)
    assert _invite(test_client, org, role="admin").status_code == 200
    _assert_seat_error(_invite(test_client, org, role="admin"), "builder")
    # Regular invites are unaffected by the Builder cap.
    assert _invite(test_client, org, role="member").status_code == 200
    assert _usage(test_client, org)["current_builder_users"] == 2


@pytest.mark.parametrize("regulars", [0, 2])
def test_regular_cap_limits_member_invites(test_client, org, seat_license, regulars):
    seat_license(regulars=regulars)
    for _ in range(regulars):
        assert _invite(test_client, org).status_code == 200
    _assert_seat_error(_invite(test_client, org), "regular")
    assert _usage(test_client, org)["current_regular_users"] == regulars
    # Builders are not Regular seats.
    assert _invite(test_client, org, role="admin").status_code == 200


def test_overall_cap_still_applies_alongside(test_client, org, seat_license):
    seat_license(builders=10, regulars=10, total=2)
    assert _invite(test_client, org).status_code == 200
    _assert_seat_error(_invite(test_client, org), "total")


def test_unlimited_when_caps_omitted(test_client, org, seat_license):
    seat_license()
    for role in ("admin", "member", "admin", "member"):
        assert _invite(test_client, org, role=role).status_code == 200


# ── promotion / demotion move seats; grandfathering ─────────────────────────

def test_promotion_frees_a_regular_seat_and_demotion_needs_one(
    test_client, org, seat_license, invite_user_to_org, sqlite_data_source, grant_resource,
):
    ds = sqlite_data_source(name=f"ds_{uuid.uuid4().hex[:6]}", user_token=org["token"], org_id=org["org_id"])
    user = invite_user_to_org(org_id=org["org_id"], admin_token=org["token"])
    seat_license(builders=5, regulars=1)  # user fills the only Regular seat
    _assert_seat_error(_invite(test_client, org), "regular")

    grant = grant_resource(resource_type="data_source", resource_id=ds["id"], principal_type="user",
                           principal_id=user["user_id"], permissions=["manage"],
                           user_token=org["token"], org_id=org["org_id"])
    assert grant.status_code == 200, grant.text
    # The promotion moved the user's seat: the Regular seat is free again.
    assert _invite(test_client, org).status_code == 200

    # Demoting now would need a second Regular seat.
    resp = test_client.delete(f"/api/organizations/{org['org_id']}/resource-grants/{grant.json()['id']}",
                              headers=_h(org["token"], org["org_id"]))
    _assert_seat_error(resp, "regular")
    assert _seat_of(test_client, org, user["user_id"]) == "builder"


def test_over_limit_org_keeps_access_and_may_reduce(
    test_client, org, seat_license, invite_user_to_org, sqlite_data_source, grant_resource,
):
    ds = sqlite_data_source(name=f"ds_{uuid.uuid4().hex[:6]}", user_token=org["token"], org_id=org["org_id"])
    managers = [invite_user_to_org(org_id=org["org_id"], admin_token=org["token"]) for _ in range(2)]
    grants = []
    for m in managers:
        g = grant_resource(resource_type="data_source", resource_id=ds["id"], principal_type="user",
                           principal_id=m["user_id"], permissions=["manage"],
                           user_token=org["token"], org_id=org["org_id"])
        assert g.status_code == 200
        grants.append(g.json())
    # A replacement license with fewer Builder seats than are in use.
    seat_license(builders=1)
    assert _usage(test_client, org)["current_builder_users"] == 3

    # Existing Builders keep working (an unrelated, seat-neutral write passes).
    edit = test_client.put(f"/api/organizations/{org['org_id']}/resource-grants/{grants[0]['id']}",
                           json={"permissions": ["manage", "manage_evals"]}, headers=_h(org["token"], org["org_id"]))
    assert edit.status_code == 200, edit.text
    # Reducing usage is allowed.
    d = test_client.delete(f"/api/organizations/{org['org_id']}/resource-grants/{grants[1]['id']}",
                           headers=_h(org["token"], org["org_id"]))
    assert d.status_code == 204, d.text
    assert _usage(test_client, org)["current_builder_users"] == 2
    # Adding a Builder is not.
    _assert_seat_error(_invite(test_client, org, role="admin"), "builder")


# ── identity-provider sync skips what does not fit ──────────────────────────

@pytest.mark.asyncio
async def test_oidc_sync_skips_only_the_promoting_group(
    org, seat_license, invite_user_to_org, create_role, assign_role,
):
    from sqlalchemy import select

    from app.dependencies import async_session_maker
    from app.ee.oidc.group_sync_service import sync_user_oidc_groups
    from app.models.group import Group
    from app.models.group_membership import GroupMembership

    user = invite_user_to_org(org_id=org["org_id"], admin_token=org["token"])
    ext_builder, ext_plain = f"ext-{uuid.uuid4().hex[:6]}", f"ext-{uuid.uuid4().hex[:6]}"
    async with async_session_maker() as db:
        # A first sync (the admin's) creates both IdP groups; no roles on them yet.
        await sync_user_oidc_groups(db, org["user_id"], org["org_id"], [ext_builder, ext_plain])
        builder_group = (await db.execute(select(Group).where(Group.external_id == ext_builder))).scalar_one()
    builder_role = create_role(name=f"r_{uuid.uuid4().hex[:6]}", permissions=["manage_instructions"],
                               user_token=org["token"], org_id=org["org_id"]).json()
    assert assign_role(role_id=builder_role["id"], principal_type="group", principal_id=builder_group.id,
                       user_token=org["token"], org_id=org["org_id"]).status_code == 200

    seat_license(builders=1)
    async with async_session_maker() as db:
        result = await sync_user_oidc_groups(db, user["user_id"], org["org_id"], [ext_builder, ext_plain])
        assert result.seat_limit_skipped == 1
        assert result.memberships_added == 1
        joined = set((await db.execute(
            select(Group.external_id).join(GroupMembership, GroupMembership.group_id == Group.id)
            .where(GroupMembership.user_id == user["user_id"])
        )).scalars().all())
    assert joined == {ext_plain}


@pytest.mark.asyncio
async def test_ldap_new_members_fill_regular_seats_then_skip(org, seat_license):
    """New directory members take Regular seats up to the cap; the rest are
    skipped and counted, without failing the batch."""
    from types import SimpleNamespace

    from sqlalchemy import func, select

    from app.dependencies import async_session_maker
    from app.ee.ldap.schemas import SyncResult
    from app.ee.ldap.sync_service import LDAPGroupSyncService
    from app.models.membership import Membership
    from app.models.user import User

    async with async_session_maker() as db:
        users = []
        for _ in range(3):
            u = User(email=f"ldap_{uuid.uuid4().hex[:8]}@test.com", name="l", hashed_password="x",
                     is_active=True, is_verified=True, is_superuser=False)
            db.add(u)
            users.append(u)
        await db.commit()
        ids = {str(u.id) for u in users}

    seat_license(regulars=2)
    svc = LDAPGroupSyncService.__new__(LDAPGroupSyncService)
    svc.connection = SimpleNamespace(provider_id="ldap")
    result = SyncResult()
    async with async_session_maker() as db:
        await svc._ensure_org_memberships(db, org["org_id"], ids, result)
        await db.commit()
        count = (await db.execute(select(func.count(Membership.id)).where(
            Membership.organization_id == org["org_id"], Membership.user_id.in_(ids),
            Membership.deleted_at.is_(None),
        ))).scalar()
    assert count == 2
    assert result.seat_limit_skipped == 1


# ── concurrency ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_concurrent_promotions_cannot_both_take_the_last_builder_seat(
    request, org, seat_license, invite_user_to_org, sqlite_data_source,
):
    """Two transactions each promote a different member while one Builder seat
    is left: exactly one commits. (PostgreSQL: org row lock; SQLite serializes
    writers by construction, so the race cannot be staged there.)"""
    if request.config.getoption("--db") == "sqlite":
        pytest.skip("SQLite has one writer; the interleaving needs PostgreSQL")
    from app.core.seats import SeatLimitError
    from app.dependencies import async_session_maker
    from app.models.resource_grant import ResourceGrant

    ds = sqlite_data_source(name=f"ds_{uuid.uuid4().hex[:6]}", user_token=org["token"], org_id=org["org_id"])
    users = [invite_user_to_org(org_id=org["org_id"], admin_token=org["token"]) for _ in range(2)]
    seat_license(builders=2)
    both_flushed = asyncio.Event()
    flushed = 0

    async def promote(user_id):
        nonlocal flushed
        async with async_session_maker() as db:
            db.add(ResourceGrant(organization_id=org["org_id"], resource_type="data_source", resource_id=ds["id"],
                                 principal_type="user", principal_id=user_id, permissions=["manage"]))
            await db.flush()  # both snapshots taken before either commits
            flushed += 1
            if flushed == 2:
                both_flushed.set()
            await both_flushed.wait()
            try:
                await db.commit()
                return "ok"
            except SeatLimitError:
                await db.rollback()
                return "refused"

    outcomes = await asyncio.gather(*(promote(u["user_id"]) for u in users))
    assert sorted(outcomes) == ["ok", "refused"]


def test_domain_sign_up_without_a_free_seat_leaves_no_account(test_client, org, seat_license, monkeypatch):
    for allowed in ("allow_uninvited_signups", "allow_multiple_organizations"):
        monkeypatch.setattr(settings.bow_config.features, allowed, False)
    domain = f"{uuid.uuid4().hex[:8]}.example"
    policy = test_client.put(
        "/api/organization/signup-policy", headers=_h(org["token"], org["org_id"]),
        json={"enabled": True, "allowed_domains": [domain], "auto_invite_role": "member"},
    )
    assert policy.status_code == 200, policy.text
    person = {"name": "Walk In", "email": f"walkin@{domain}", "password": "test123"}
    seat_license(total=1)

    refused = test_client.post("/api/auth/register", json=person)

    assert refused.status_code == 400, refused.text
    seat_license(total=2)
    assert test_client.post("/api/auth/register", json=person).status_code == 201
    assert _usage(test_client, org)["current_regular_users"] == 1
