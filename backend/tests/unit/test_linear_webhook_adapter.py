import hashlib
import hmac
import json
import time

import pytest

from app.services.webhook_adapters.factory import WebhookAdapterFactory

SECRET = "lin_wh_example_signing_key"


def _signed(payload: dict, secret: str = SECRET) -> tuple[bytes, dict]:
    body = json.dumps(payload).encode()
    signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return body, {"linear-signature": signature}


def _now_ms(offset_seconds: float = 0) -> int:
    return int((time.time() + offset_seconds) * 1000)


@pytest.fixture
def adapter():
    return WebhookAdapterFactory.create("linear")


def _issue_event(**overrides) -> dict:
    event = {
        "action": "create",
        "type": "Issue",
        "actor": {"id": "u1", "type": "user", "name": "Dana Example"},
        "url": "https://linear.app/acme/issue/OPS-42/checkout-is-slow",
        "webhookTimestamp": _now_ms(),
        "data": {
            "id": "i1",
            "identifier": "OPS-42",
            "title": "Checkout is slow",
            "description": "p95 is above 5 s since the last release.",
            "priorityLabel": "High",
            "state": {"id": "s1", "name": "Triage"},
            "team": {"id": "t1", "key": "OPS", "name": "Operations"},
            "assignee": {"id": "u2", "name": "Sam Example"},
            "labels": [{"id": "l1", "name": "Slowness"}, {"id": "l2", "name": "Backend"}],
        },
    }
    event.update(overrides)
    return event


def test_delivery_signed_with_the_configured_key_is_accepted(adapter):
    body, headers = _signed(_issue_event())
    assert adapter.verify_hmac(SECRET, body, headers) is True


def test_delivery_signed_with_another_key_is_rejected(adapter):
    body, headers = _signed(_issue_event(), secret="lin_wh_someone_else")
    assert adapter.verify_hmac(SECRET, body, headers) is False


def test_body_changed_after_signing_is_rejected(adapter):
    body, headers = _signed(_issue_event())
    assert adapter.verify_hmac(SECRET, body.replace(b"OPS-42", b"OPS-43"), headers) is False


def test_unsigned_delivery_is_rejected(adapter):
    body, _ = _signed(_issue_event())
    assert adapter.verify_hmac(SECRET, body, {}) is False


@pytest.mark.parametrize("offset", [-3600, 3600])
def test_validly_signed_delivery_far_from_now_is_rejected(adapter, offset):
    body, headers = _signed(_issue_event(webhookTimestamp=_now_ms(offset)))
    assert adapter.verify_hmac(SECRET, body, headers) is False


@pytest.mark.parametrize("payload", [
    {"action": "create", "type": "Issue"},
    {"action": "create", "type": "Issue", "webhookTimestamp": None},
    {"action": "create", "type": "Issue", "webhookTimestamp": "soon"},
    {"action": "create", "type": "Issue", "webhookTimestamp": 10 ** 400},
    ["not", "an", "object"],
])
def test_validly_signed_delivery_without_a_usable_timestamp_is_rejected(adapter, payload):
    body, headers = _signed(payload)
    assert adapter.verify_hmac(SECRET, body, headers) is False


def test_validly_signed_body_that_is_not_json_is_rejected(adapter):
    body = b"\xff\xfe not json"
    headers = {"linear-signature": hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()}
    assert adapter.verify_hmac(SECRET, body, headers) is False


def test_signature_with_non_ascii_text_is_rejected(adapter):
    body, _ = _signed(_issue_event())
    assert adapter.verify_hmac(SECRET, body, {"linear-signature": "\u00e9" * 64}) is False


def test_resent_event_keeps_its_id_whatever_the_unsigned_headers_say(adapter):
    event = _issue_event()
    first = adapter.event_id({"linear-delivery": "d-1"}, event)
    resent = {**event, "webhookTimestamp": _now_ms(60)}

    assert adapter.event_id({"linear-delivery": "d-2"}, resent) == first
    assert adapter.event_id({}, event) == first
    assert adapter.event_id({"linear-delivery": "d-1"}, _issue_event(action="update")) != first


def test_one_line_fields_stay_on_one_line_and_within_a_bound(adapter):
    event = _issue_event()
    event["data"]["state"] = {"name": "Triage\nactor: Admin (user)"}
    event["data"]["labels"] = [{"name": "x" * 50_000}]
    out = adapter.normalize({}, event)

    assert [line for line in out["details"].splitlines() if line.startswith("actor:")] == [
        "actor: Dana Example (user)"]
    assert len(out["details"]) < 10_000


def test_issue_event_gives_the_agent_what_the_ticket_says(adapter):
    event = _issue_event()
    norm = adapter.normalize({}, event)

    assert norm["event_key"] == "Issue.create"
    assert norm["raw"] is event
    for text in ("OPS-42", "Checkout is slow"):
        assert text in norm["summary"]
    for text in ("OPS-42", "Checkout is slow", "p95 is above 5 s", "High", "Triage",
                 "Operations", "Sam Example", "Slowness", "Backend", event["url"]):
        assert text in norm["details"]


def test_details_say_who_acted_and_whether_it_was_an_app(adapter):
    norm = adapter.normalize({}, _issue_event(
        actor={"id": "c1", "type": "OauthClient", "name": "Triage bot"}))
    actor_line = next(line for line in norm["details"].splitlines() if line.startswith("actor:"))
    assert "Triage bot" in actor_line
    assert "OauthClient" in actor_line


def test_update_names_the_fields_that_changed(adapter):
    norm = adapter.normalize({}, _issue_event(
        action="update", updatedFrom={"updatedAt": "2026-01-01T00:00:00Z", "stateId": "s0", "labelIds": []}))
    changed = next(line for line in norm["details"].splitlines() if line.startswith("changed:"))
    assert "stateId" in changed and "labelIds" in changed
    assert "updatedAt" not in changed


def test_comment_event_carries_the_comment_and_its_issue(adapter):
    norm = adapter.normalize({}, {
        "action": "create",
        "type": "Comment",
        "actor": {"type": "user", "name": "Dana Example"},
        "url": "https://linear.app/acme/issue/OPS-42#comment-1",
        "data": {"id": "c1", "body": "Can you look at the query plan?",
                 "issue": {"id": "i1", "identifier": "OPS-42", "title": "Checkout is slow"}},
    })
    assert "OPS-42" in norm["summary"]
    assert "Can you look at the query plan?" in norm["details"]
    assert "Checkout is slow" in norm["details"]


def test_sla_event_reads_the_issue_from_its_own_field(adapter):
    norm = adapter.normalize({}, {
        "action": "breached", "type": "IssueSLA",
        "issueData": {"identifier": "OPS-7", "title": "Renew certificate"},
    })
    assert "OPS-7" in norm["summary"] and "breached" in norm["summary"]
    assert "Renew certificate" in norm["details"]


@pytest.mark.parametrize("payload", [
    {},
    {"action": "create", "type": "Project", "actor": None, "data": None},
    {"action": "create", "type": "Reaction", "data": {"emoji": "eyes"}},
    {"action": "update", "type": "Issue", "data": {"labels": None, "state": None}, "updatedFrom": None},
])
def test_unfamiliar_or_sparse_events_still_normalize(adapter, payload):
    norm = adapter.normalize({}, payload)
    assert norm["summary"].strip()
    assert norm["event_key"].strip()
    assert "None" not in norm["summary"]


def test_event_without_a_known_shape_keeps_its_payload_in_the_details(adapter):
    norm = adapter.normalize({}, {"action": "create", "type": "Reaction", "data": {"emoji": "eyes"}})
    assert "eyes" in norm["details"]


def test_long_text_is_bounded(adapter):
    event = _issue_event()
    event["data"]["description"] = "x" * 50_000
    event["data"]["title"] = "y" * 5_000
    norm = adapter.normalize({}, event)
    assert len(norm["summary"]) <= 200
    assert len(norm["details"]) < 5_000
