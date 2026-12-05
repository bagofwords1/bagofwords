"""E2E: Settings → SMTP → Welcome email (custom wording).

Admin-only (manage_settings), round-trips, renders a preview of unsaved
wording, sends a test only to the caller, and never breaks on odd braces.
Whether a sign-up then receives the saved wording is covered at the service
level in tests/unit/test_welcome_email.py (the email is fire-and-forget).
"""
import uuid
from types import SimpleNamespace

import pytest

URL = "/api/organization/welcome-email"


def _h(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": org_id}


@pytest.fixture
def org(test_client, create_user, login_user, whoami):
    admin = create_user()
    token = login_user(admin["email"], admin["password"])
    me = whoami(token)
    return {"id": me["organizations"][0]["id"], "admin": token, "email": admin["email"]}


@pytest.fixture
def smtp(monkeypatch):
    """The SMTP boundary: outbound is available and every send is captured."""
    from app.services import email_client_resolver
    from app.services.notification_service import notification_service
    from app.services.organization_settings_service import OrganizationSettingsService

    calls = []

    async def fake_send(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(status="sent", source="org_smtp", error=None, stage=None)

    async def available(db, organization_id, purpose="system"):
        return True

    monkeypatch.setattr(notification_service, "send_custom_email", fake_send)
    monkeypatch.setattr(email_client_resolver, "is_outbound_available", available)
    monkeypatch.setattr(OrganizationSettingsService, "_welcome_test_last_send", {})
    return calls


@pytest.mark.e2e
def test_defaults_are_uncustomized(test_client, org):
    r = test_client.get(URL, headers=_h(org["admin"], org["id"]))
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["custom"], body["subject"], body["body"]) == (False, None, None)
    assert set(body["placeholders"]) == {"name", "organization", "agents", "app_url"}
    assert "{name}" in body["default_body"] and "{app_url}" in body["default_body"]


@pytest.mark.e2e
def test_custom_wording_round_trips_and_survives_switching_off(test_client, org):
    H = _h(org["admin"], org["id"])
    saved = {"custom": True, "subject": "Hi {name}", "body": "Welcome to {organization}"}
    r = test_client.put(URL, json=saved, headers=H)
    assert r.status_code == 200, r.text
    got = test_client.get(URL, headers=H).json()
    assert {k: got[k] for k in saved} == saved

    # Switching off keeps the wording, so switching back on restores it.
    r = test_client.put(URL, json={**saved, "custom": False}, headers=H)
    assert r.status_code == 200, r.text
    got = test_client.get(URL, headers=H).json()
    assert (got["custom"], got["subject"], got["body"]) == (False, saved["subject"], saved["body"])

    # Blank wording is stored as "not customized".
    r = test_client.put(URL, json={"custom": True, "subject": "  ", "body": None}, headers=H)
    assert r.status_code == 200, r.text
    got = test_client.get(URL, headers=H).json()
    assert (got["subject"], got["body"]) == (None, None)


@pytest.mark.e2e
def test_saving_the_default_text_unchanged_is_not_a_customization(test_client, org):
    H = _h(org["admin"], org["id"])
    defaults = test_client.get(URL, headers=H).json()
    r = test_client.put(URL, json={"custom": True, "subject": defaults["default_subject"],
                                   "body": defaults["default_body"]}, headers=H)
    assert r.status_code == 200, r.text
    assert (r.json()["subject"], r.json()["body"]) == (None, None)


@pytest.mark.e2e
def test_overlong_wording_is_rejected(test_client, org):
    H = _h(org["admin"], org["id"])
    assert test_client.put(URL, json={"custom": True, "subject": "x" * 201}, headers=H).status_code == 422
    assert test_client.put(URL, json={"custom": True, "body": "x" * 5001}, headers=H).status_code == 422
    assert test_client.put(URL, json={"subject": "x"}, headers=H).status_code == 422, "custom is required"
    assert test_client.get(URL, headers=H).json()["subject"] is None


@pytest.mark.e2e
def test_preview_renders_placeholders_and_keeps_odd_braces(test_client, org):
    H = _h(org["admin"], org["id"])
    r = test_client.post(f"{URL}/preview", json={
        "subject": "{organization}: hi {name}",
        "body": "Go to {app_url} { {unknown} {name.__class__} }",
    }, headers=H)
    assert r.status_code == 200, r.text
    out = r.json()
    assert "{organization}" not in out["subject"] and "{name}" not in out["subject"]
    assert "{app_url}" not in out["body"]
    assert out["body"].endswith("{ {unknown} {name.__class__} }")

    # Empty draft = the default email.
    default = test_client.post(f"{URL}/preview", json={}, headers=H).json()
    assert default["subject"].startswith("Welcome to BOW")


@pytest.mark.e2e
def test_test_send_goes_only_to_the_caller_as_plain_text(test_client, org, smtp):
    H = _h(org["admin"], org["id"])
    r = test_client.post(f"{URL}/test", json={"subject": "T {name}", "body": "<b>{name}</b>"}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["success"] is True
    assert len(smtp) == 1
    assert smtp[0]["recipients"] == [org["email"]]
    assert smtp[0]["subtype"] == "plain"
    assert smtp[0]["body"].startswith("<b>"), "admin text is sent as typed, never as HTML"

    # A second test right away is throttled.
    assert test_client.post(f"{URL}/test", json={}, headers=H).status_code == 429


@pytest.mark.e2e
def test_members_without_manage_settings_cannot_see_or_change_it(test_client, org, create_user, login_user):
    email = f"mem_{uuid.uuid4().hex[:8]}@test.com"
    r = test_client.post(
        f"/api/organizations/{org['id']}/members",
        json={"organization_id": org["id"], "email": email, "role": "member"},
        headers=_h(org["admin"], org["id"]),
    )
    assert r.status_code == 200, r.json()
    create_user(email=email, password="test123")
    member = _h(login_user(email, "test123"), org["id"])

    assert test_client.get(URL, headers=member).status_code == 403
    assert test_client.put(URL, json={"custom": True, "subject": "Hijacked"}, headers=member).status_code == 403
    assert test_client.post(f"{URL}/preview", json={}, headers=member).status_code == 403
    assert test_client.post(f"{URL}/test", json={}, headers=member).status_code == 403
    assert test_client.get(URL, headers=_h(org["admin"], org["id"])).json()["subject"] is None
