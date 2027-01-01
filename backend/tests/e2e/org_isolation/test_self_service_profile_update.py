"""What a user may change about their own account through PATCH /api/users/me.

Contract:
* The display name is self-editable.
* The login email is not: it is the key invites and first sign-in match on.
* A new password is refused when the deployment signs in through SSO only.
  Otherwise it needs the correct ``current_password``, unless the account signs
  in through a provider, and must meet the length rule sign-up and reset share.
The same rules hold for an organization admin and for a plain member.
"""
import uuid

import pytest

from app.core.auth import MIN_PASSWORD_LENGTH, UserManager
from tests.e2e.org_isolation.identity_helpers import (
    PASSWORD, FakeIdentityProvider, auth_mode, bootstrap_admin, feature, hdr, invite, login, oidc_provider, register,
    unique_email, whoami,
)


@pytest.fixture(params=["admin", "member"])
def account(request, test_client):
    admin = bootstrap_admin(test_client)
    if request.param == "admin":
        return admin
    email = unique_email("member")
    _, token = invite(test_client, admin["token"], admin["org_id"], email)
    assert register(test_client, email, invite_token=token).status_code == 201
    return {"email": email, "token": login(test_client, email).json()["access_token"]}


def _patch_me(client, account, body):
    return client.patch("/api/users/me", json=body, headers=hdr(account["token"]))


def test_display_name_is_self_editable(test_client, account):
    new_name = f"renamed {uuid.uuid4().hex[:6]}"
    resp = _patch_me(test_client, account, {"name": new_name})
    assert resp.status_code == 200, resp.text
    assert whoami(test_client, account["token"])["name"] == new_name


def test_login_email_cannot_be_changed_by_its_owner(test_client, account):
    wanted = unique_email("someone_else")

    resp = _patch_me(test_client, account, {"email": wanted})

    assert resp.status_code == 400, resp.text
    assert whoami(test_client, account["token"])["email"] == account["email"]
    assert login(test_client, wanted).status_code == 400
    assert login(test_client, account["email"]).status_code == 200
    # The address is still free for the person it belongs to.
    with_name = _patch_me(test_client, account, {"name": "x", "email": wanted})
    assert with_name.status_code == 400 and whoami(test_client, account["token"])["name"] != "x"


def test_resending_the_current_email_with_a_name_change_is_accepted(test_client, account):
    resp = _patch_me(test_client, account, {"name": "Same Address", "email": account["email"]})
    assert resp.status_code == 200, resp.text
    assert whoami(test_client, account["token"])["name"] == "Same Address"


def test_wrong_current_password_refuses_the_change(test_client, account):
    new_password = f"New-{uuid.uuid4().hex[:10]}"

    resp = _patch_me(test_client, account, {"password": new_password, "current_password": "not-the-password"})

    assert resp.status_code == 400, resp.text
    assert login(test_client, account["email"], new_password).status_code == 400
    assert login(test_client, account["email"], PASSWORD).status_code == 200


def test_password_change_without_the_current_password_is_refused(test_client, account):
    new_password = f"New-{uuid.uuid4().hex[:10]}"
    resp = _patch_me(test_client, account, {"password": new_password})
    assert resp.status_code == 400, resp.text
    assert login(test_client, account["email"], new_password).status_code == 400
    assert login(test_client, account["email"], PASSWORD).status_code == 200


def test_password_change_with_the_current_password_works(test_client, account):
    new_password = f"New-{uuid.uuid4().hex[:10]}"

    resp = _patch_me(test_client, account, {"password": new_password, "current_password": PASSWORD})

    assert resp.status_code == 200, resp.text
    assert "current_password" not in resp.json()
    assert login(test_client, account["email"], new_password).status_code == 200
    assert login(test_client, account["email"], PASSWORD).status_code == 400


def test_password_cannot_be_set_when_sign_in_is_sso_only(test_client, account):
    new_password = f"New-{uuid.uuid4().hex[:10]}"
    with auth_mode("sso_only"):
        resp = _patch_me(test_client, account, {"password": new_password, "current_password": PASSWORD})
        renamed = _patch_me(test_client, account, {"name": "Still Editable"})
    assert resp.status_code == 400, resp.text
    assert renamed.status_code == 200, renamed.text
    assert login(test_client, account["email"], new_password).status_code == 400
    assert login(test_client, account["email"], PASSWORD).status_code == 200


def test_account_that_signs_in_through_a_provider_can_set_a_first_password(test_client, monkeypatch, account):
    """It may have no password anyone knows, so there is no current one to ask for."""
    idp = FakeIdentityProvider(monkeypatch, [oidc_provider()])
    outcome, session = idp.sign_in(test_client, "corp", account["email"])
    assert outcome == "ok"
    new_password = f"New-{uuid.uuid4().hex[:10]}"

    resp = _patch_me(test_client, {"token": session}, {"password": new_password})

    assert resp.status_code == 200, resp.text
    assert login(test_client, account["email"], new_password).status_code == 200


@pytest.mark.parametrize("password", ["", "x" * (MIN_PASSWORD_LENGTH - 1)])
def test_too_short_password_is_refused_wherever_one_is_set(test_client, monkeypatch, account, password):
    changed = _patch_me(test_client, account, {"password": password, "current_password": PASSWORD})
    assert changed.status_code == 400, changed.text
    assert changed.json()["detail"]["code"] == "UPDATE_USER_INVALID_PASSWORD"

    # The reset token only ever leaves the server by email.
    sent = {}

    async def _keep(self, user, token, request=None):
        sent["token"] = token

    monkeypatch.setattr(UserManager, "on_after_forgot_password", _keep)
    assert test_client.post("/api/auth/forgot-password", json={"email": account["email"]}).status_code == 202
    reset = test_client.post("/api/auth/reset-password", json={"token": sent["token"], "password": password})
    assert reset.status_code == 400, reset.text
    assert reset.json()["detail"]["code"] == "RESET_PASSWORD_INVALID_PASSWORD"
    assert login(test_client, account["email"], PASSWORD).status_code == 200

    with feature("allow_uninvited_signups", True):
        email = unique_email("short")
        signed_up = register(test_client, email, password=password)
        assert signed_up.status_code == 400, signed_up.text
        assert signed_up.json()["detail"]["code"] == "REGISTER_INVALID_PASSWORD"
        # Nothing was left behind: the shortest accepted password works next.
        assert register(test_client, email, password="x" * MIN_PASSWORD_LENGTH).status_code == 201


def test_a_password_shorter_than_the_rule_still_signs_in(test_client, monkeypatch):
    """Accounts from before the rule keep working."""
    with monkeypatch.context() as before_the_rule:
        before_the_rule.setattr("app.core.auth.MIN_PASSWORD_LENGTH", 0)
        email = unique_email("old")
        assert register(test_client, email, password="abc").status_code == 201
    assert login(test_client, email, "abc").status_code == 200


@pytest.mark.parametrize("name", [None, "", "   "])
def test_display_name_cannot_be_cleared(test_client, account, name):
    before = whoami(test_client, account["token"])["name"]
    resp = _patch_me(test_client, account, {"name": name})
    assert resp.status_code == 422, resp.text
    assert whoami(test_client, account["token"])["name"] == before
