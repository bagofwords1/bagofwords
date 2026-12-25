"""GET /users/me/access: a user's own roles and groups, for Account Settings."""
import uuid

import pytest

# Same licensed-org setup as the group sync tests (groups are enterprise).
from tests.e2e.test_oidc_group_sync import (  # noqa: F401
    enterprise_license,
    license_env_cleanup,
    oidc_setup,
    patch_license_key,
)


def _headers(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": org_id}


def _get_access(test_client, token, org_id):
    resp = test_client.get("/api/users/me/access", headers=_headers(token, org_id))
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.fixture
def member(test_client, create_user, login_user, whoami, oidc_setup):  # noqa: F811
    """A plain member of the admin's organization."""
    org_id = oidc_setup["org_id"]
    email = f"member_{uuid.uuid4().hex[:8]}@test.com"
    resp = test_client.post(
        f"/api/organizations/{org_id}/members",
        json={"organization_id": org_id, "email": email, "role": "member"},
        headers=oidc_setup["headers"],
    )
    assert resp.status_code == 200, resp.text
    create_user(email=email, password="test123")
    token = login_user(email, "test123")
    return {"token": token, "id": whoami(token)["id"]}


def _create_group(test_client, setup, member_id=None):
    base = f"/api/organizations/{setup['org_id']}/groups"
    resp = test_client.post(base, json={"name": f"grp-{uuid.uuid4().hex[:8]}"}, headers=setup["headers"])
    assert resp.status_code == 200, resp.text
    group = resp.json()
    if member_id:
        resp = test_client.post(f"{base}/{group['id']}/members", json={"user_id": member_id}, headers=setup["headers"])
        assert resp.status_code in (200, 201), resp.text
    return group


@pytest.mark.asyncio
async def test_member_sees_own_groups_with_source(test_client, oidc_setup, member):  # noqa: F811
    from app.dependencies import async_session_maker
    from app.ee.oidc.group_sync_service import sync_user_oidc_groups

    local = _create_group(test_client, oidc_setup, member["id"])
    not_mine = _create_group(test_client, oidc_setup)
    # The sync normally runs inside the identity provider's login callback.
    async with async_session_maker() as db:
        await sync_user_oidc_groups(
            db=db, user_id=member["id"], organization_id=oidc_setup["org_id"],
            group_ids=["ext-1"], group_names={"ext-1": "Directory Team"},
        )

    groups = _get_access(test_client, member["token"], oidc_setup["org_id"])["groups"]
    assert {g["name"]: g["external_provider"] for g in groups} == {
        local["name"]: None,
        "Directory Team": "oidc",
    }
    assert not_mine["id"] not in {g["id"] for g in groups}

    # The admin is in none of them, even though they manage them all.
    assert _get_access(test_client, oidc_setup["user_token"], oidc_setup["org_id"])["groups"] == []


def test_member_sees_direct_and_group_inherited_roles(test_client, oidc_setup, member):  # noqa: F811
    org_id, headers = oidc_setup["org_id"], oidc_setup["headers"]
    before = _get_access(test_client, member["token"], org_id)["roles"]
    assert [(r["name"], r["source"]) for r in before] == [("member", "direct")]

    group = _create_group(test_client, oidc_setup, member["id"])
    role = test_client.post(
        f"/api/organizations/{org_id}/roles",
        json={"name": f"role-{uuid.uuid4().hex[:8]}", "permissions": ["view_reports"]},
        headers=headers,
    )
    assert role.status_code in (200, 201), role.text
    resp = test_client.post(
        f"/api/organizations/{org_id}/role-assignments",
        json={"role_id": role.json()["id"], "principal_type": "group", "principal_id": group["id"]},
        headers=headers,
    )
    assert resp.status_code in (200, 201), resp.text

    after = _get_access(test_client, member["token"], org_id)["roles"]
    assert {(r["name"], r["source"]) for r in after} == {
        ("member", "direct"),
        (role.json()["name"], f"group:{group['name']}"),
    }


def test_access_requires_login(test_client, oidc_setup):  # noqa: F811
    resp = test_client.get("/api/users/me/access", headers={"X-Organization-Id": oidc_setup["org_id"]})
    assert resp.status_code == 401
