"""A provider sign-in by an account that is switched off is refused, not half-done.

Removing someone's last membership on a single-organization install
deactivates their account (app/core/user_lifecycle). Before this, the SSO
callback still issued a session for that account; every API call then
answered 401, and the person sat on an endless spinner with no reason given.

Contract:
* A removed person signing in through a provider is admitted exactly as a
  first sign-in would be: when the organization's domain sign-up policy covers
  their address, they are back in, with the policy's role (not their old one).
* Otherwise the deactivated account gets the fixed code ``account.disabled``
  and no session, however the account was created.
* An invitation is always a way back: after one, the same provider sign-in
  works and lands in the organization.
* An account that stays active (another organization still holds it) keeps
  signing in.
"""
import pytest

from tests.e2e.org_isolation.identity_helpers import (
    FakeIdentityProvider, bootstrap_admin, enable_domain_signup, feature, hdr, invite, oidc_provider, org_ids,
    register, unique_email, whoami,
)

DISABLED = ("error", "account.disabled")


def _remove(client, admin, email):
    members = client.get(f"/api/organizations/{admin['org_id']}/members", headers=hdr(admin["token"], admin["org_id"]))
    assert members.status_code == 200, members.text
    membership_id = next(
        m["id"] for m in members.json()
        if ((m.get("user") or {}).get("email") or m.get("email") or "").lower() == email.lower()
    )
    resp = client.delete(
        f"/api/organizations/{admin['org_id']}/members/{membership_id}",
        headers=hdr(admin["token"], admin["org_id"]),
    )
    assert resp.status_code == 204, resp.text


def _member(client, monkeypatch, admin, created_by, role):
    """A member of the admin's organization who can sign in through ``corp``."""
    email = unique_email(f"{created_by}_{role}")
    _, token = invite(client, admin["token"], admin["org_id"], email, role=role)
    idp = FakeIdentityProvider(monkeypatch, [oidc_provider()])
    if created_by == "password":
        assert register(client, email, invite_token=token).status_code == 201
    outcome, session = idp.sign_in(client, "corp", email)
    assert outcome == "ok" and org_ids(client, session) == {admin["org_id"]}
    return email, idp


@pytest.mark.parametrize("created_by", ["sso", "password"])
@pytest.mark.parametrize("role", ["member", "admin"])
def test_removed_person_signing_in_through_the_provider_is_told_the_account_is_disabled(
    test_client, monkeypatch, created_by, role
):
    admin = bootstrap_admin(test_client)
    email, idp = _member(test_client, monkeypatch, admin, created_by, role)

    _remove(test_client, admin, email)

    assert idp.sign_in(test_client, "corp", email) == DISABLED
    # Asking again changes nothing: still refused, still no session.
    assert idp.sign_in(test_client, "corp", email) == DISABLED


def test_an_invitation_lets_the_removed_person_sign_in_through_the_provider_again(test_client, monkeypatch):
    admin = bootstrap_admin(test_client)
    email, idp = _member(test_client, monkeypatch, admin, "sso", "member")
    _remove(test_client, admin, email)
    assert idp.sign_in(test_client, "corp", email) == DISABLED

    # The account already exists, so the invitation attaches it directly
    # (no invite link to fetch, unlike the ``invite`` helper expects).
    resp = test_client.post(
        f"/api/organizations/{admin['org_id']}/members",
        json={"organization_id": admin["org_id"], "email": email, "role": "member"},
        headers=hdr(admin["token"], admin["org_id"]),
    )
    assert resp.status_code == 200, resp.text

    outcome, session = idp.sign_in(test_client, "corp", email)
    assert outcome == "ok"
    assert org_ids(test_client, session) == {admin["org_id"]}


def test_account_kept_active_by_another_organization_still_signs_in(test_client, monkeypatch):
    # With several organizations, losing one membership leaves the account
    # active (user_lifecycle): the provider sign-in must not be refused.
    with feature("allow_multiple_organizations", True):
        admin = bootstrap_admin(test_client)
        email, idp = _member(test_client, monkeypatch, admin, "sso", "member")

        _remove(test_client, admin, email)

        outcome, _ = idp.sign_in(test_client, "corp", email)
        assert outcome == "ok"


@pytest.mark.parametrize("created_by", ["sso", "password"])
@pytest.mark.parametrize("old_role", ["member", "admin"])
def test_removed_person_covered_by_the_domain_policy_signs_in_like_a_newcomer(
    test_client, monkeypatch, created_by, old_role
):
    admin = bootstrap_admin(test_client)
    email, idp = _member(test_client, monkeypatch, admin, created_by, old_role)
    enable_domain_signup(test_client, monkeypatch, admin, [email.split("@", 1)[1]])

    _remove(test_client, admin, email)

    outcome, session = idp.sign_in(test_client, "corp", email)
    assert outcome == "ok"
    me = whoami(test_client, session)
    assert me["is_active"] is True
    orgs = {o["id"]: o for o in me["organizations"]}
    assert set(orgs) == {admin["org_id"]}
    # Back as a newcomer: the policy's role, not the one held before removal.
    assert orgs[admin["org_id"]]["role"] == "member"


def test_removed_person_outside_the_domain_policy_is_still_told_the_account_is_disabled(test_client, monkeypatch):
    admin = bootstrap_admin(test_client)
    email, idp = _member(test_client, monkeypatch, admin, "sso", "member")
    enable_domain_signup(test_client, monkeypatch, admin, ["some-other-domain.example"])

    _remove(test_client, admin, email)

    assert idp.sign_in(test_client, "corp", email) == DISABLED
