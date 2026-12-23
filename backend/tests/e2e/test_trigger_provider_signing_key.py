"""Webhook sources that sign with a key of their own (Linear): the owner pastes
the provider's key instead of copying one from here."""
import asyncio
import hashlib
import hmac
import json
import time
import uuid

import pytest

from app.services.webhook_service import webhook_service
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
def runs(monkeypatch):
    calls = []
    _stub_agent_run(monkeypatch, calls)
    return calls


@pytest.fixture
def account(create_user, login_user, whoami, runs):
    return _setup_user(create_user, login_user, whoami)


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


def test_linear_trigger_cannot_be_active_without_its_key(test_client, account):
    assert _create_trigger(test_client, *account, source="linear", auth_mode="hmac").status_code == 422

    draft = _create_trigger(test_client, *account, auth_mode="url_token").json()
    assert _update(test_client, account, draft["id"], source="linear", auth_mode="hmac").status_code == 422
    unchanged = test_client.get(f"/api/triggers/{draft['id']}", headers=_headers(*account)).json()
    assert (unchanged["source"], unchanged["auth_mode"]) == ("generic", "url_token")


def test_paused_linear_trigger_can_wait_for_its_key(test_client, account):
    draft = _create_trigger(test_client, *account, auth_mode="url_token").json()
    old_secret, key = draft["secret"], _key()

    waiting = _update(test_client, account, draft["id"], source="linear", auth_mode="hmac", is_active=False)
    assert waiting.status_code == 200, waiting.json()
    assert waiting.json()["needs_signing_key"] is True
    assert _send(test_client, draft, old_secret).status_code == 401
    assert _update(test_client, account, draft["id"], is_active=True).status_code == 422

    ready = _update(test_client, account, draft["id"], is_active=True, secret=key)
    assert ready.status_code == 200, ready.json()
    assert ready.json()["needs_signing_key"] is False
    assert _send(test_client, draft, key).status_code == 200


def test_leaving_linear_stops_the_linear_key_from_working(test_client, account):
    key = _key()
    trig = _linear_trigger(test_client, account, key)

    moved = _update(test_client, account, trig["id"], source="generic", auth_mode="token").json()
    fresh = moved["secret"]
    assert fresh and fresh != key

    def post(secret):
        return test_client.post(f"/webhooks/{trig['token']}", json={"a": 1},
                                headers={"Authorization": f"Bearer {secret}"}).status_code
    assert post(key) == 401
    assert post(fresh) == 200


@pytest.mark.parametrize("source,auth_mode", [("generic", "token"), ("github", "hmac"), ("linear", "url_token")])
def test_own_key_is_refused_where_the_sender_does_not_issue_one(test_client, account, source, auth_mode):
    created = _create_trigger(test_client, *account, source=source, auth_mode=auth_mode, secret=_key())
    assert created.status_code == 422

    trig = _create_trigger(test_client, *account, source=source, auth_mode=auth_mode).json()
    assert _update(test_client, account, trig["id"], secret=_key()).status_code == 422


def test_replayed_delivery_with_a_new_delivery_id_does_not_run_again(test_client, account, runs):
    key = _key()
    trig = _linear_trigger(test_client, account, key)
    event = json.loads(_linear_delivery(key)["content"])

    for _ in range(2):
        asyncio.run(webhook_service.process_delivery(trig["id"], event, {"linear-delivery": str(uuid.uuid4())}))
    assert len(runs) == 1

    another = {**event, "action": "update"}
    asyncio.run(webhook_service.process_delivery(trig["id"], another, {"linear-delivery": str(uuid.uuid4())}))
    assert len(runs) == 2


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


def test_report_webhook_stays_off_until_its_key_is_pasted(test_client, account, create_report):
    token, org_id = account
    report = create_report(title="Bound", user_token=token, org_id=org_id, data_sources=[])
    url, headers, key = f"/api/reports/{report['id']}/webhooks", _headers(token, org_id), _key()
    body = {"source": "linear", "auth_mode": "hmac", "classify_enabled": False, "is_active": False}

    hook = test_client.post(url, json=body, headers=headers).json()
    assert (hook["is_active"], hook["needs_signing_key"], hook["secret"]) == (False, True, None)
    assert _send(test_client, hook, key).status_code == 401
    assert test_client.put(f"{url}/{hook['id']}", json={"is_active": True}, headers=headers).status_code == 422

    signed = test_client.put(f"{url}/{hook['id']}", json={"secret": key, "is_active": True}, headers=headers)
    assert signed.status_code == 200, signed.json()
    assert key not in signed.text
    assert (signed.json()["is_active"], signed.json()["needs_signing_key"]) == (True, False)
    assert _send(test_client, hook, key).status_code == 200
    assert _send(test_client, hook, _key()).status_code == 401
    assert test_client.post(f"{url}/{hook['id']}/rotate", headers=headers).status_code == 409


@pytest.mark.parametrize("source,auth_mode,header", [
    ("generic", "token", "Authorization"),
    ("github", "hmac", "X-Hub-Signature-256"),
])
def test_credential_with_non_ascii_text_is_refused(test_client, account, source, auth_mode, header):
    trig = _create_trigger(test_client, *account, source=source, auth_mode=auth_mode).json()
    resp = test_client.post(f"/webhooks/{trig['token']}", json={"a": 1}, headers={header: "\u00e9".encode("latin-1")})
    assert resp.status_code == 401
