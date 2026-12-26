"""A browser connection's identity is checked wherever a config can enter.

Contract: the identity fields go straight to the browser (the user agent is
sent as an HTTP header, the time zone and window size are launch options), so
a value the browser could not honour is refused with a field-level error on
every path that stores or tests a config -- never saved to fail later, at the
first page an agent tries to open.
"""
from __future__ import annotations

import uuid

import pytest

pytestmark = pytest.mark.e2e

_PATTERNS = ["https://portal.vendor.example/**"]

BAD = [
    ({"timezone_id": "Mars/Olympus"}, "timezone_id"),
    ({"user_agent": "one\nX-Injected: 1"}, "user_agent"),
    ({"locale": "english please"}, "locale"),
    ({"viewport_width": 1280}, "config"),
    ({"viewport_width": 50, "viewport_height": 900}, "viewport_width"),
]


def _admin(create_user, login_user, whoami):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    return token, org_id, {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


@pytest.mark.parametrize("bad, field", BAD, ids=[f for _, f in BAD[:3]] + ["half-viewport", "tiny-viewport"])
def test_invalid_identity_is_refused_on_every_api_path(
    create_connection, test_client, create_user, login_user, whoami, bad, field,
):
    token, org_id, headers = _admin(create_user, login_user, whoami)
    body = {"name": f"Portal {uuid.uuid4().hex[:6]}", "type": "browser",
            "config": {"url_patterns": _PATTERNS, **bad}, "credentials": {}}

    for url in ("/api/connections", "/api/connections/test-params", "/api/data_sources/test_connection"):
        response = test_client.post(url, json=body, headers=headers)
        assert response.status_code == 400, (url, response.text)
        assert response.json()["error_code"] == "connection.config_invalid", response.text
        assert response.json()["detail"].startswith(field), response.text

    response = test_client.post("/api/data_sources", json={
        **body, "auth_policy": "system_only", "generate_summary": False,
        "generate_conversation_starters": False, "generate_ai_rules": False,
    }, headers=headers)
    assert response.status_code == 400, response.text
    assert response.json()["error_code"] == "connection.config_invalid", response.text

    # An existing, valid connection cannot be edited into an invalid one.
    connection = create_connection(
        name=f"Portal {uuid.uuid4().hex[:6]}", type="browser", config={"url_patterns": _PATTERNS},
        credentials={}, user_token=token, org_id=org_id,
    )
    updated = test_client.put(
        f"/api/connections/{connection['id']}", json={"config": {"url_patterns": _PATTERNS, **bad}}, headers=headers,
    )
    assert updated.status_code == 400, updated.text
    assert updated.json()["error_code"] == "connection.config_invalid", updated.text


@pytest.mark.parametrize("identity", [
    {"user_agent": "Mozilla/5.0 (compatible; AcmeAnalyticsBot/1.0)", "locale": "de-DE",
     "timezone_id": "Europe/Berlin", "viewport_width": 1440, "viewport_height": 800, "stealth": False},
    {"stealth": True},
    # What the forms send for fields the admin left empty.
    {"user_agent": "", "locale": "", "timezone_id": "", "viewport_width": None, "viewport_height": None},
], ids=["full", "stealth-only", "blank"])
def test_valid_identity_is_stored_and_can_be_edited(
    create_connection, test_client, create_user, login_user, whoami, identity,
):
    token, org_id, headers = _admin(create_user, login_user, whoami)
    connection = create_connection(
        name=f"Portal {uuid.uuid4().hex[:6]}", type="browser",
        config={"url_patterns": _PATTERNS, **identity}, credentials={}, user_token=token, org_id=org_id,
    )
    stored = test_client.get(f"/api/connections/{connection['id']}", headers=headers).json()["config"]
    for key, value in identity.items():
        assert stored.get(key) == value

    edited = test_client.put(
        f"/api/connections/{connection['id']}",
        json={"config": {"url_patterns": _PATTERNS, "stealth": True, "locale": "fr-FR"}}, headers=headers,
    )
    assert edited.status_code == 200, edited.text
    after = test_client.get(f"/api/connections/{connection['id']}", headers=headers).json()["config"]
    assert after["stealth"] is True and after["locale"] == "fr-FR"
