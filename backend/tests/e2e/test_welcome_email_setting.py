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
    assert smtp[0]["html_alternative"] is None

    # A second test right away is throttled.
    assert test_client.post(f"{URL}/test", json={}, headers=H).status_code == 429


# -- HTML format -----------------------------------------------------------------


@pytest.mark.e2e
def test_html_design_round_trips_and_both_bodies_survive_switching_format(test_client, org):
    H = _h(org["admin"], org["id"])
    assert test_client.get(URL, headers=H).json()["format"] == "text"
    assert "{app_url}" in test_client.get(URL, headers=H).json()["default_html"]

    design = "<h1>Hi {name}</h1><p>Welcome to {organization}</p>"
    saved = {"custom": True, "format": "html", "subject": "Hi", "body": "Plain {name}", "html": design}
    r = test_client.put(URL, json=saved, headers=H)
    assert r.status_code == 200, r.text
    got = test_client.get(URL, headers=H).json()
    assert {k: got[k] for k in saved} == saved, "the admin's HTML is stored exactly as written"

    # Back to plain text: the HTML design is kept for switching back.
    r = test_client.put(URL, json={**saved, "format": "text"}, headers=H)
    got = r.json()
    assert (got["format"], got["body"], got["html"]) == ("text", "Plain {name}", design)

    # The starting design saved unchanged is not a customization.
    r = test_client.put(URL, json={"custom": True, "format": "html", "html": got["default_html"]}, headers=H)
    assert (r.json()["format"], r.json()["html"]) == ("html", None)


@pytest.mark.e2e
def test_html_limits(test_client, org):
    H = _h(org["admin"], org["id"])
    assert test_client.put(URL, json={"custom": True, "format": "html", "html": "x" * 100_001}, headers=H).status_code == 422
    assert test_client.put(URL, json={"custom": True, "format": "pdf"}, headers=H).status_code == 422
    assert test_client.put(URL, json={"custom": True, "format": "html", "html": "x" * 100_000}, headers=H).status_code == 200


@pytest.mark.e2e
def test_html_preview_is_cleaned_escaped_and_has_a_text_part(test_client, org):
    H = _h(org["admin"], org["id"])
    r = test_client.post(f"{URL}/preview", json={
        "format": "html",
        "subject": "Hi {name}",
        "html": (
            '<p onclick="steal()">Hi {name}</p><script>alert(1)</script>'
            '<a href="javascript:alert(1)">bad</a> <a href="{app_url}">Open</a>'
            '<iframe src="https://evil.example"></iframe>{agents}'
        ),
    }, headers=H)
    assert r.status_code == 200, r.text
    out = r.json()
    html = out["html"]
    assert "<script" not in html and "onclick" not in html and "<iframe" not in html
    assert "javascript:" not in html
    assert "{app_url}" not in html and 'href="http' in html
    assert "{agents}" not in html
    # The text part is readable and carries the link address.
    assert out["body"].startswith("Hi ") and "alert" not in out["body"]
    assert "Open (http" in out["body"]

    # HTML format with an empty design previews BOW's starting design.
    default = test_client.post(f"{URL}/preview", json={"format": "html"}, headers=H).json()
    assert "Open BOW" in default["html"]
    # Plain-text drafts have no HTML part.
    assert test_client.post(f"{URL}/preview", json={}, headers=H).json()["html"] is None


@pytest.mark.e2e
def test_html_test_send_is_multipart_text_plus_html(test_client, org, smtp):
    H = _h(org["admin"], org["id"])
    r = test_client.post(f"{URL}/test", json={"format": "html", "html": "<p>Hi <b>{name}</b></p>"}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["success"] is True
    sent = smtp[0]
    assert sent["recipients"] == [org["email"]]
    assert sent["subtype"] == "plain" and sent["body"].startswith("Hi ")
    assert "<b>" in sent["html_alternative"]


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
