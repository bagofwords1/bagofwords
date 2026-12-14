"""Editable built-in `app_user` role (enterprise).

Same mechanism as the editable `member` role (test_editable_member_role.py):
editing the built-in row materializes a per-org override and re-points this
org's app users to it. What is specific to app users:

- The override never carries `access_workspace` or `full_admin_access`: either
  would turn every app user into a workspace member while their membership
  still says app_user. Both are refused, before any override is created.
- An app user made AFTER the customization gets the override.
- `app_user` is a reserved name for custom roles.

These run under the e2e session's forced enterprise license (custom_roles).
"""
import uuid

import pytest


def _headers(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": org_id}


def _admin_org(create_user, login_user, whoami):
    admin = create_user()
    token = login_user(admin["email"], admin["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    return token, org_id


def _org_perms(info, org_id):
    org = next(o for o in info["organizations"] if o["id"] == org_id)
    return org["permissions"]


def _roles(test_client, admin_token, org_id):
    resp = test_client.get(f"/api/organizations/{org_id}/roles", headers=_headers(admin_token, org_id))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _app_user_role(test_client, admin_token, org_id):
    return next(r for r in _roles(test_client, admin_token, org_id) if r["name"] == "app_user")


def _put_role(test_client, admin_token, org_id, role_id, **body):
    return test_client.put(
        f"/api/organizations/{org_id}/roles/{role_id}", json=body, headers=_headers(admin_token, org_id),
    )


def _make_app_user(test_client, create_user, login_user, whoami, admin_token, org_id):
    """Invite a member, register them, demote them to app_user; return their token."""
    email = f"appuser_{uuid.uuid4().hex[:8]}@test.com"
    resp = test_client.post(
        f"/api/organizations/{org_id}/members",
        json={"organization_id": org_id, "email": email, "role": "member"},
        headers=_headers(admin_token, org_id),
    )
    assert resp.status_code in (200, 201), resp.text
    create_user(email=email, password="test123")
    token = login_user(email, "test123")
    members = test_client.get(f"/api/organizations/{org_id}/members", headers=_headers(admin_token, org_id)).json()
    membership = next(m for m in members if (m.get("email") or (m.get("user") or {}).get("email")) == email)
    resp = test_client.put(
        f"/api/organizations/{org_id}/members/{membership['id']}", json={"role": "app_user"},
        headers=_headers(admin_token, org_id),
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["role"] == "app_user"
    return token


# ── Granting ───────────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_editing_app_user_grants_reach_existing_app_users(test_client, create_user, login_user, whoami):
    admin_token, org_id = _admin_org(create_user, login_user, whoami)
    app_token = _make_app_user(test_client, create_user, login_user, whoami, admin_token, org_id)
    assert "view_code" not in _org_perms(whoami(app_token), org_id)

    role = _app_user_role(test_client, admin_token, org_id)
    assert role["is_system"] is True and role["is_editable"] is True and role["is_deletable"] is False
    resp = _put_role(test_client, admin_token, org_id, role["id"],
                     permissions=sorted(set(role["permissions"]) | {"view_code"}))
    assert resp.status_code == 200, resp.text

    after = _org_perms(whoami(app_token), org_id)
    assert "view_code" in after
    # Still an app user: the edit did not open the workspace.
    assert "access_workspace" not in after
    assert test_client.get("/api/reports", headers=_headers(app_token, org_id)).status_code == 403


@pytest.mark.e2e
def test_new_app_user_after_customization_inherits_override(test_client, create_user, login_user, whoami):
    admin_token, org_id = _admin_org(create_user, login_user, whoami)
    role = _app_user_role(test_client, admin_token, org_id)
    assert _put_role(test_client, admin_token, org_id, role["id"],
                     permissions=sorted(set(role["permissions"]) | {"view_code"})).status_code == 200

    app_token = _make_app_user(test_client, create_user, login_user, whoami, admin_token, org_id)
    assert "view_code" in _org_perms(whoami(app_token), org_id)


# ── Shape / flags ────────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_app_user_override_listed_once_and_not_deletable(test_client, create_user, login_user, whoami):
    admin_token, org_id = _admin_org(create_user, login_user, whoami)
    role = _app_user_role(test_client, admin_token, org_id)
    assert _put_role(test_client, admin_token, org_id, role["id"],
                     permissions=role["permissions"], name="renamed").status_code == 200

    app_users = [r for r in _roles(test_client, admin_token, org_id) if r.get("overrides_system_role") == "app_user"
                 or r["name"] == "app_user"]
    assert len(app_users) == 1, "app_user must not be duplicated by the override"
    override = app_users[0]
    assert override["name"] == "app_user"  # the name is fixed
    assert override["is_system"] is False and override["is_editable"] is True and override["is_deletable"] is False
    resp = test_client.delete(f"/api/organizations/{org_id}/roles/{override['id']}",
                              headers=_headers(admin_token, org_id))
    assert resp.status_code == 403


# ── Guards ───────────────────────────────────────────────────────────────────

@pytest.mark.e2e
@pytest.mark.parametrize("forbidden", ["access_workspace", "full_admin_access"])
def test_app_user_role_cannot_grant_workspace_or_full_admin(test_client, create_user, login_user, whoami, forbidden):
    admin_token, org_id = _admin_org(create_user, login_user, whoami)
    app_token = _make_app_user(test_client, create_user, login_user, whoami, admin_token, org_id)
    role = _app_user_role(test_client, admin_token, org_id)

    resp = _put_role(test_client, admin_token, org_id, role["id"],
                     permissions=sorted(set(role["permissions"]) | {forbidden}))
    assert resp.status_code == 400, resp.text
    assert resp.json().get("error_code") == "role.app_user_no_workspace", resp.json()

    # Refused before anything changed: no override was created ...
    assert _app_user_role(test_client, admin_token, org_id)["is_system"] is True
    # ... and the app user is still out of the workspace.
    assert forbidden not in _org_perms(whoami(app_token), org_id)
    assert test_client.get("/api/reports", headers=_headers(app_token, org_id)).status_code == 403

    # Same refusal once the override exists.
    assert _put_role(test_client, admin_token, org_id, role["id"],
                     permissions=sorted(set(role["permissions"]) | {"view_code"})).status_code == 200
    override = _app_user_role(test_client, admin_token, org_id)
    resp = _put_role(test_client, admin_token, org_id, override["id"],
                     permissions=sorted(set(override["permissions"]) | {forbidden}))
    assert resp.status_code == 400, resp.text


@pytest.mark.e2e
def test_cannot_create_role_named_app_user(test_client, create_user, login_user, whoami):
    admin_token, org_id = _admin_org(create_user, login_user, whoami)
    resp = test_client.post(
        f"/api/organizations/{org_id}/roles",
        json={"name": "app_user", "permissions": ["view_code"]},
        headers=_headers(admin_token, org_id),
    )
    assert resp.status_code == 422
