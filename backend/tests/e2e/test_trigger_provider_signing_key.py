"""Webhook sources that sign with a key of their own (Linear): the owner pastes
the provider's key instead of copying one from here."""
import hashlib
import hmac
import json
import time
import uuid

import pytest

from tests.e2e.test_triggers import _create_trigger, _setup_user, _stub_agent_run
from tests.fixtures.http import auth_headers as _headers

pytestmark = pytest.mark.e2e


def _key() -> str:
    return f"lin_wh_{uuid.uuid4().hex}"


def _linear_delivery(key: str) -> dict:
    body = json.dumps({
        "action": "create", "type": "Issue",
        "webhookTimestamp": int(time.time() * 1000),
        "data": {"identifier": "OPS-42", "title": "Checkout is slow"},
    }).encode()
    return {"content": body, "headers": {
        "Content-Type": "application/json",
        "Linear-Signature": hmac.new(key.encode(), body, hashlib.sha256).hexdigest(),
        "Linear-Delivery": str(uuid.uuid4()),
        "Linear-Event": "Issue",
    }}


@pytest.fixture
def account(create_user, login_user, whoami, monkeypatch):
    token, org_id = _setup_user(create_user, login_user, whoami)
    _stub_agent_run(monkeypatch, [])
    return token, org_id


def _linear_trigger(test_client, account, key, **overrides):
    resp = _create_trigger(test_client, *account, source="linear", auth_mode="hmac", secret=key, **overrides)
    assert resp.status_code == 200, resp.json()
    return resp.json()


def _update(test_client, account, trigger_id, **body):
    return test_client.put(f"/api/triggers/{trigger_id}", json=body, headers=_headers(*account))


def _send(test_client, trigger, key):
    return test_client.post(f"/webhooks/{trigger['token']}", **_linear_delivery(key))


def test_only_deliveries_signed_with_the_pasted_key_are_accepted(test_client, account):
    key = _key()
    trig = _linear_trigger(test_client, account, key)

    assert _send(test_client, trig, key).status_code == 200
    assert _send(test_client, trig, _key()).status_code == 401


def test_verified_delivery_shows_its_event_and_no_signature(test_client, account):
    key = _key()
    trig = _linear_trigger(test_client, account, key, is_active=False)
    assert _send(test_client, trig, key).status_code == 200

    detail = test_client.get(f"/api/triggers/{trig['id']}", headers=_headers(*account)).json()
    assert "OPS-42" in detail["last_event"]["summary"]
    headers = detail["last_event"]["headers"]
    assert headers["linear-event"] == "Issue"
    assert "linear-signature" not in headers


def test_pasted_key_is_never_returned(test_client, account):
    key = _key()
    trig = _linear_trigger(test_client, account, key)
    headers = _headers(*account)

    responses = [
        trig,
        _update(test_client, account, trig["id"], secret=key).json(),
        test_client.get(f"/api/triggers/{trig['id']}", headers=headers).json(),
        test_client.get("/api/triggers", headers=headers).json(),
    ]
    assert key not in json.dumps(responses)


def test_draft_can_become_a_linear_trigger_and_later_take_a_new_key(test_client, account):
    trig = _create_trigger(test_client, *account, auth_mode="url_token").json()
    first, second = _key(), _key()

    resp = _update(test_client, account, trig["id"], source="linear", auth_mode="hmac", secret=first)
    assert resp.status_code == 200, resp.json()
    assert _send(test_client, trig, first).status_code == 200

    assert _update(test_client, account, trig["id"], secret=second).status_code == 200
    assert _send(test_client, trig, first).status_code == 401
    assert _send(test_client, trig, second).status_code == 200


def test_signed_linear_trigger_needs_the_key(test_client, account):
    resp = _create_trigger(test_client, *account, source="linear", auth_mode="hmac")
    assert resp.status_code == 422

    draft = _create_trigger(test_client, *account, auth_mode="url_token").json()
    assert _update(test_client, account, draft["id"], source="linear", auth_mode="hmac").status_code == 422

    unchanged = test_client.get(f"/api/triggers/{draft['id']}", headers=_headers(*account)).json()
    assert (unchanged["source"], unchanged["auth_mode"]) == ("generic", "url_token")


def test_editing_a_configured_linear_trigger_does_not_ask_for_the_key_again(test_client, account):
    key = _key()
    trig = _linear_trigger(test_client, account, key)

    resp = _update(test_client, account, trig["id"], name="Renamed", source="linear", auth_mode="hmac")
    assert resp.status_code == 200, resp.json()
    assert _send(test_client, trig, key).status_code == 200


def test_rotate_does_not_replace_a_provider_key(test_client, account):
    key = _key()
    trig = _linear_trigger(test_client, account, key)

    resp = test_client.post(f"/api/triggers/{trig['id']}/rotate", headers=_headers(*account))
    assert resp.status_code == 409
    assert _send(test_client, trig, key).status_code == 200


def test_linear_over_a_secret_url_needs_no_key_and_can_rotate(test_client, account):
    trig = _create_trigger(test_client, *account, source="linear", auth_mode="url_token").json()
    assert _send(test_client, trig, _key()).status_code == 200

    resp = test_client.post(f"/api/triggers/{trig['id']}/rotate", headers=_headers(*account))
    assert resp.status_code == 200
    assert resp.json()["token"] != trig["token"]


@pytest.mark.parametrize("secret", ["", "   ", "short"])
def test_blank_or_guessable_keys_are_refused(test_client, account, secret):
    resp = _create_trigger(test_client, *account, source="linear", auth_mode="hmac", secret=secret)
    assert resp.status_code == 422


def test_sources_say_which_one_brings_its_own_key(test_client, account):
    resp = test_client.get("/api/webhooks/sources", headers=_headers(*account))
    sources = {s["source"]: s for s in resp.json()}
    assert sources["linear"]["provider_signing_key"] is True
    assert sources["github"]["provider_signing_key"] is False


def test_report_webhook_takes_a_provider_key_too(test_client, account, create_report):
    token, org_id = account
    report = create_report(title="Bound", user_token=token, org_id=org_id, data_sources=[])
    url, headers, key = f"/api/reports/{report['id']}/webhooks", _headers(token, org_id), _key()
    body = {"name": "Linear", "source": "linear", "auth_mode": "hmac", "classify_enabled": False}

    assert test_client.post(url, json=body, headers=headers).status_code == 422
    created = test_client.post(url, json={**body, "secret": key}, headers=headers)
    assert created.status_code == 200, created.json()
    assert key not in created.text
    assert _send(test_client, created.json(), key).status_code == 200
    assert _send(test_client, created.json(), _key()).status_code == 401
