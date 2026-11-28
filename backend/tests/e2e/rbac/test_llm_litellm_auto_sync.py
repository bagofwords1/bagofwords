"""Automatic sync of a LiteLLM provider: three switches, off until an admin turns them on.

The promise:
  * sync, add-new and prune are off by default and only an org LLM admin
    changes them; add-new and prune need sync,
  * a provider manager who points the provider somewhere else, or changes its
    key, switches all three off,
  * a sync run updates facts like the Refresh button, adds only models never
    seen before (and only when asked), and removes a model only after two full
    answers in a row say it is gone; a default model is kept and reported,
  * a failed or partial answer changes no model and says why, without secrets.

The proxy is the one mocked boundary (``litellm_proxy``); a run is called
directly, never waited for.
"""
import types
import uuid

import httpx
import pytest

from tests.fixtures.litellm_proxy import group

BASE = "https://proxy.example"
KEY = "dummy-proxy-key"
SWITCHES = ("litellm_auto_sync", "litellm_auto_add", "litellm_auto_prune")


def _h(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


def _serve(proxy, *rows):
    proxy.group_info = {"data": list(rows)}


def _created(test_client, h, model_ids, ptype="litellm", base_url=BASE):
    r = test_client.post("/api/llm/providers", json={
        "name": f"lite-{uuid.uuid4().hex[:6]}", "provider_type": ptype,
        "credentials": {"base_url": base_url, "api_key": KEY},
        "models": [{"model_id": i, "is_custom": True, "is_enabled": True} for i in model_ids],
    }, headers=h)
    assert r.status_code == 200, r.json()
    return r.json()["id"]


def _put(test_client, h, provider_id, **body):
    return test_client.put(f"/api/llm/providers/{provider_id}/litellm/auto_sync", json=body, headers=h)


def _cfg(test_client, h, provider_id):
    provider = next(p for p in test_client.get("/api/llm/providers", headers=h).json() if p["id"] == provider_id)
    return provider["additional_config"] or {}


def _switches(test_client, h, provider_id):
    cfg = _cfg(test_client, h, provider_id)
    return tuple(bool(cfg.get(k)) for k in SWITCHES)


@pytest.fixture
def h(bootstrap_admin):
    admin = bootstrap_admin("autosync")
    return _h(admin["token"], admin["org_id"])


@pytest.fixture
def provider(test_client, h, litellm_proxy):
    _serve(litellm_proxy, group("a"), group("b"))
    return _created(test_client, h, ["a", "b"])


# ── the switches ───────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_switches_are_off_until_an_admin_turns_them_on(test_client, h, provider):
    assert _switches(test_client, h, provider) == (False, False, False)
    r = _put(test_client, h, provider, auto_sync=True, auto_add=True)
    assert r.status_code == 200, r.json()
    assert r.json()["id"] == provider
    assert _switches(test_client, h, provider) == (True, True, False)


@pytest.mark.e2e
@pytest.mark.parametrize("body", [{"auto_sync": False, "auto_add": True}, {"auto_sync": False, "auto_prune": True}, {}])
def test_add_and_prune_need_sync(test_client, h, provider, body):
    assert _put(test_client, h, provider, **body).status_code == 422
    assert _switches(test_client, h, provider) == (False, False, False)


@pytest.mark.e2e
def test_turning_sync_off_turns_the_others_off(test_client, h, provider):
    assert _put(test_client, h, provider, auto_sync=True, auto_add=True, auto_prune=True).status_code == 200
    assert _switches(test_client, h, provider) == (True, True, True)
    assert _put(test_client, h, provider, auto_sync=False).status_code == 200
    assert _switches(test_client, h, provider) == (False, False, False)


@pytest.mark.e2e
def test_switches_exist_only_on_litellm_providers(test_client, h, litellm_proxy):
    custom = _created(test_client, h, ["x"], ptype="custom", base_url="https://gateway.example/v1")
    r = _put(test_client, h, custom, auto_sync=True)
    assert r.status_code == 400 and r.json()["error_code"] == "llm.litellm_not_a_litellm_provider"
    assert _switches(test_client, h, custom) == (False, False, False)


@pytest.mark.e2e
def test_another_org_cannot_change_the_switches(test_client, h, provider, bootstrap_admin):
    other = bootstrap_admin("autoother")
    assert _put(test_client, _h(other["token"], other["org_id"]), provider, auto_sync=True).status_code == 404
    assert _switches(test_client, h, provider) == (False, False, False)


@pytest.fixture
def cast(test_client, bootstrap_admin, invite_user_to_org, enterprise_license, litellm_proxy):
    admin = bootstrap_admin("autocast")
    t, org = admin["token"], admin["org_id"]
    _serve(litellm_proxy, group("a"), group("b"))
    pid = _created(test_client, _h(t, org), ["a", "b"])
    people = {k: invite_user_to_org(org_id=org, admin_token=t) for k in ("manager", "member")}
    r = test_client.put(f"/api/llm/providers/{pid}/managers/{people['manager']['user_id']}", headers=_h(t, org))
    assert r.status_code == 200, r.text
    return types.SimpleNamespace(pid=pid, proxy=litellm_proxy, admin=_h(t, org),
                                 **{k: _h(v["token"], org) for k, v in people.items()})


@pytest.mark.e2e
@pytest.mark.parametrize("who", ["manager", "member"])
def test_only_an_llm_admin_may_change_the_switches(test_client, cast, who):
    assert _put(test_client, cast.admin, cast.pid, auto_sync=True).status_code == 200
    assert _put(test_client, getattr(cast, who), cast.pid, auto_sync=True, auto_add=True, auto_prune=True).status_code == 403
    assert _put(test_client, getattr(cast, who), cast.pid, auto_sync=False).status_code == 403
    assert _switches(test_client, cast.admin, cast.pid) == (True, False, False)


MOVES = [
    {"base_url": "https://elsewhere.example", "api_key": "another-key"},
    {"api_key": "another-key"},
    {"verify_ssl": False},
]


@pytest.mark.e2e
@pytest.mark.parametrize("edit", MOVES)
def test_a_manager_who_moves_the_proxy_switches_sync_off(test_client, cast, edit):
    assert _put(test_client, cast.admin, cast.pid, auto_sync=True, auto_add=True, auto_prune=True).status_code == 200
    r = test_client.put(f"/api/llm/providers/{cast.pid}", json={"credentials": edit}, headers=cast.manager)
    assert r.status_code == 200, r.json()
    assert _switches(test_client, cast.admin, cast.pid) == (False, False, False)
    body = test_client.get("/api/enterprise/audit", params={"limit": 50}, headers=cast.admin).json()
    items = body.get("items", body if isinstance(body, list) else [])
    updated = next(e for e in items if e["action"] == "llm_provider.updated" and e.get("resource_id") == cast.pid)
    assert updated["details"]["litellm_auto_sync_disabled"] is True


@pytest.mark.e2e
@pytest.mark.parametrize("edit", MOVES)
def test_an_admin_who_moves_the_proxy_keeps_the_switches(test_client, cast, edit):
    assert _put(test_client, cast.admin, cast.pid, auto_sync=True, auto_add=True, auto_prune=True).status_code == 200
    r = test_client.put(f"/api/llm/providers/{cast.pid}", json={"credentials": edit}, headers=cast.admin)
    assert r.status_code == 200, r.json()
    assert _switches(test_client, cast.admin, cast.pid) == (True, True, True)


@pytest.mark.e2e
def test_a_manager_edit_that_moves_nothing_keeps_the_switches(test_client, cast):
    assert _put(test_client, cast.admin, cast.pid, auto_sync=True, auto_prune=True).status_code == 200
    r = test_client.put(f"/api/llm/providers/{cast.pid}", json={"credentials": {"use_responses_api": True}}, headers=cast.manager)
    assert r.status_code == 200, r.json()
    assert _switches(test_client, cast.admin, cast.pid) == (True, False, True)
