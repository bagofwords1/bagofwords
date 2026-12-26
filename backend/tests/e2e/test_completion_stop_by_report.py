"""Stopping an agent run by report.

``POST /api/reports/{id}/completions/stop`` stops the report's in-progress
agent turn without the caller knowing its completion id (a non-streaming
``POST .../completions`` only returns that id once the run has ended).

The LLM provider is the only stubbed boundary.
"""
import uuid

import pytest

from tests.e2e.test_completion_queue_steer import (
    _get_completions,
    _hold_first_provider_call,
    _setup_org_with_model,
    _stub_hang,
    live_client,  # noqa: F401 - fixture
)
from tests.e2e.test_context_compact_route import _owner_and_member
from tests.fixtures.http import auth_headers as _headers


def _system_rows(test_client, report_id, token, org_id):
    return [c for c in _get_completions(test_client, report_id, token, org_id) if c["role"] == "system"]


@pytest.mark.e2e
def test_stop_by_report_stops_the_running_turn_and_is_idempotent(
    monkeypatch, test_client, create_report, create_user, login_user, whoami,
    create_llm_provider_and_models,
):
    token, org_id = _setup_org_with_model(
        monkeypatch, create_user, login_user, whoami, create_llm_provider_and_models
    )
    _stub_hang(monkeypatch)
    report = create_report(title=f"stop-{uuid.uuid4().hex[:8]}", user_token=token, org_id=org_id, data_sources=[])

    r = test_client.post(
        f"/api/reports/{report['id']}/completions?background=true",
        json={"prompt": {"content": "a long question", "mentions": [{}]}},
        headers=_headers(token, org_id),
    )
    assert r.status_code == 200, r.json()
    running = next(c for c in r.json()["completions"] if c["role"] == "system")
    assert running["status"] == "in_progress"

    r = test_client.post(f"/api/reports/{report['id']}/completions/stop", headers=_headers(token, org_id))
    assert r.status_code == 200, r.json()
    assert r.json()["stopped"] == [{"id": running["id"], "status": "stopped"}]

    row = next(c for c in _system_rows(test_client, report["id"], token, org_id) if c["id"] == running["id"])
    assert row["status"] == "stopped"
    assert row["sigkill"] is not None

    # Nothing left running: a second Stop is a no-op, not an error.
    r = test_client.post(f"/api/reports/{report['id']}/completions/stop", headers=_headers(token, org_id))
    assert r.status_code == 200, r.json()
    assert r.json() == {"stopped": [], "stopped_waves": []}


@pytest.mark.e2e
def test_stop_by_report_on_an_idle_report_stops_nothing(
    monkeypatch, test_client, create_report, create_user, login_user, whoami,
    create_llm_provider_and_models,
):
    token, org_id = _setup_org_with_model(
        monkeypatch, create_user, login_user, whoami, create_llm_provider_and_models
    )
    report = create_report(title=f"idle-{uuid.uuid4().hex[:8]}", user_token=token, org_id=org_id, data_sources=[])
    r = test_client.post(f"/api/reports/{report['id']}/completions/stop", headers=_headers(token, org_id))
    assert r.status_code == 200, r.json()
    assert r.json() == {"stopped": [], "stopped_waves": []}


@pytest.mark.e2e
def test_stop_by_report_is_owner_only(
    monkeypatch, test_client, create_report, create_user, login_user, whoami,
):
    owner, member, org_id = _owner_and_member(create_user, login_user, whoami, test_client)
    _stub_hang(monkeypatch)
    report = create_report(title=f"stop-acl-{uuid.uuid4().hex[:8]}", user_token=owner, org_id=org_id, data_sources=[])

    r = test_client.post(f"/api/reports/{report['id']}/completions/stop", headers=_headers(member, org_id))
    assert r.status_code == 403
    r = test_client.post(f"/api/reports/{uuid.uuid4()}/completions/stop", headers=_headers(owner, org_id))
    assert r.status_code in (403, 404)


@pytest.mark.e2e
@pytest.mark.per_request_loop
def test_blocking_completion_call_returns_stopped_when_stopped_by_report(
    monkeypatch, live_client, create_report, create_user, login_user, whoami,  # noqa: F811
    create_llm_provider_and_models,
):
    """The non-streaming caller's own request comes back once the run is stopped."""
    import threading

    token, org_id = _setup_org_with_model(
        monkeypatch, create_user, login_user, whoami, create_llm_provider_and_models
    )
    first_call, _, release, _ = _hold_first_provider_call(monkeypatch)
    report = create_report(title=f"blocking-{uuid.uuid4().hex[:8]}", user_token=token, org_id=org_id, data_sources=[])

    result: dict = {}

    def _blocking_call():
        result["response"] = live_client.post(
            f"/api/reports/{report['id']}/completions",
            json={"prompt": {"content": "a slow question", "mentions": [{}]}},
            headers=_headers(token, org_id),
        )

    caller = threading.Thread(target=_blocking_call)
    caller.start()
    try:
        assert first_call.wait(timeout=20), "the run never reached the provider boundary"
        assert "response" not in result, "the non-streaming call must still be waiting"

        r = live_client.post(f"/api/reports/{report['id']}/completions/stop", headers=_headers(token, org_id))
        assert r.status_code == 200, r.text
        stopped = r.json()["stopped"]
        assert len(stopped) == 1 and stopped[0]["status"] == "stopped"
    finally:
        release.set()
        caller.join(timeout=30)

    assert not caller.is_alive(), "the non-streaming call never returned"
    response = result["response"]
    assert response.status_code == 200, response.text
    system = next(c for c in response.json()["completions"] if c["role"] == "system")
    assert system["id"] == stopped[0]["id"]
    assert system["status"] == "stopped"
