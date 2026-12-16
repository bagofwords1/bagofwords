"""Org setting `allow_user_api_keys` (app/services/api_keys_policy.py).

Contract:
- on by default: members create and use personal API keys;
- off: creating a personal key is refused (403 ``api_key.disabled_by_org``)
  and every personal key that already exists stops authenticating, on the
  REST API and on MCP alike; members can still list and revoke them;
- turned back on: the same keys work again (nothing was revoked);
- service-account keys are not personal keys and keep working;
- GET /api_keys/policy tells any member which of these applies.
"""
import uuid

import pytest


def _hdr(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


def _set_allowed(test_client, token, org_id, value: bool):
    res = test_client.put(
        "/api/organization/settings",
        json={"config": {"allow_user_api_keys": {"value": value, "state": "enabled" if value else "disabled"}}},
        headers=_hdr(token, org_id),
    )
    assert res.status_code == 200, res.text


def _key_authenticates(test_client, key, org_id) -> bool:
    res = test_client.get(
        "/api/users/whoami", headers={"X-API-Key": key, "X-Organization-Id": str(org_id)}
    )
    return res.status_code == 200


def _mcp_tools_list(test_client, key):
    return test_client.post(
        "/api/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Authorization": f"Bearer {key}"},
    )


@pytest.fixture
def org_with_member(test_client, create_user, login_user, whoami):
    """An admin and a plain member of the same organization (both logged in)."""
    admin = create_user()
    admin_token = login_user(admin["email"], admin["password"])
    org_id = whoami(admin_token)["organizations"][0]["id"]

    email = f"member_{uuid.uuid4().hex[:8]}@test.com"
    invite = test_client.post(
        f"/api/organizations/{org_id}/members",
        json={"organization_id": org_id, "email": email, "role": "member"},
        headers=_hdr(admin_token, org_id),
    )
    assert invite.status_code == 200, invite.text
    member = create_user(email=email, password="test123")
    member_token = login_user(member["email"], member["password"])
    return admin_token, member_token, org_id


def _create_key(test_client, token, org_id, name="k"):
    return test_client.post("/api/api_keys", json={"name": name}, headers=_hdr(token, org_id))


@pytest.mark.e2e
def test_personal_keys_are_allowed_by_default(test_client, org_with_member):
    admin_token, member_token, org_id = org_with_member

    for token in (admin_token, member_token):
        policy = test_client.get("/api/api_keys/policy", headers=_hdr(token, org_id))
        assert policy.status_code == 200, policy.text
        assert policy.json()["personal_keys_allowed"] is True

        created = _create_key(test_client, token, org_id)
        assert created.status_code == 200, created.text
        assert _key_authenticates(test_client, created.json()["key"], org_id)


@pytest.mark.e2e
def test_turning_off_refuses_creation_for_every_role(test_client, org_with_member):
    admin_token, member_token, org_id = org_with_member
    _set_allowed(test_client, admin_token, org_id, False)

    # No exemption: admins are refused like members.
    for token in (admin_token, member_token):
        res = _create_key(test_client, token, org_id, name=f"k_{uuid.uuid4().hex[:6]}")
        assert res.status_code == 403, res.text
        assert res.json()["error_code"] == "api_key.disabled_by_org"

        policy = test_client.get("/api/api_keys/policy", headers=_hdr(token, org_id))
        assert policy.json()["personal_keys_allowed"] is False


@pytest.mark.e2e
def test_existing_personal_keys_stop_working_and_come_back(test_client, org_with_member):
    admin_token, member_token, org_id = org_with_member
    keys = {
        "admin": _create_key(test_client, admin_token, org_id).json(),
        "member": _create_key(test_client, member_token, org_id).json(),
    }
    for k in keys.values():
        assert _key_authenticates(test_client, k["key"], org_id)
        assert _mcp_tools_list(test_client, k["key"]).status_code == 200

    _set_allowed(test_client, admin_token, org_id, False)
    for k in keys.values():
        assert not _key_authenticates(test_client, k["key"], org_id)
        assert _mcp_tools_list(test_client, k["key"]).status_code == 401

    # Still listed and revocable, so a member can clean them up.
    listed = test_client.get("/api/api_keys", headers=_hdr(member_token, org_id))
    assert listed.status_code == 200
    assert keys["member"]["id"] in {k["id"] for k in listed.json()}

    _set_allowed(test_client, admin_token, org_id, True)
    for k in keys.values():
        assert _key_authenticates(test_client, k["key"], org_id)
        assert _mcp_tools_list(test_client, k["key"]).status_code == 200


@pytest.mark.e2e
def test_member_can_revoke_keys_while_turned_off(test_client, org_with_member):
    admin_token, member_token, org_id = org_with_member
    key = _create_key(test_client, member_token, org_id).json()
    _set_allowed(test_client, admin_token, org_id, False)

    res = test_client.delete(f"/api/api_keys/{key['id']}", headers=_hdr(member_token, org_id))
    assert res.status_code == 200, res.text
    listed = test_client.get("/api/api_keys", headers=_hdr(member_token, org_id)).json()
    assert key["id"] not in {k["id"] for k in listed}


@pytest.mark.e2e
def test_service_account_keys_are_not_affected(test_client, org_with_member):
    admin_token, _member_token, org_id = org_with_member
    _set_allowed(test_client, admin_token, org_id, False)

    sa = test_client.post(
        "/api/service_accounts", json={"name": f"sa_{uuid.uuid4().hex[:8]}"}, headers=_hdr(admin_token, org_id)
    )
    assert sa.status_code == 200, sa.text
    key = test_client.post(
        f"/api/service_accounts/{sa.json()['id']}/keys", json={"name": "ci"}, headers=_hdr(admin_token, org_id)
    )
    assert key.status_code == 200, key.text
    assert _key_authenticates(test_client, key.json()["key"], org_id)
