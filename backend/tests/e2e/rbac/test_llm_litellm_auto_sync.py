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
    {"headers": {"Authorization": "Bearer another-key"}},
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


# ── one sync run ───────────────────────────────────────────────────────────

@pytest.fixture
def run_sync():
    """Run one provider's automatic sync now, as the hourly job would."""
    import asyncio

    from sqlalchemy import select

    from app.dependencies import async_session_maker
    from app.models.llm_provider import LLMProvider
    from app.services.litellm_sync_service import litellm_sync_service

    def _run(provider_id):
        async def go():
            async with async_session_maker() as db:
                found = (await db.execute(select(LLMProvider).filter(LLMProvider.id == provider_id))).unique().scalar_one()
                return await litellm_sync_service.run_auto_sync(db, found)
        return asyncio.run(go())

    return _run


def _rows(test_client, h, provider_id):
    """The provider's models, without the provider nested in each row."""
    rows = test_client.get("/api/llm/models", params={"kind": "all", "manage": "true"}, headers=h).json()
    return {m["model_id"]: {k: v for k, v in m.items() if k != "provider"} for m in rows if m["provider_id"] == provider_id}


def _status(test_client, h, provider_id):
    return _cfg(test_client, h, provider_id).get("litellm_sync_status")


def _discovered(test_client, h, provider_id):
    r = test_client.post("/api/llm/litellm/discover", json={"provider_id": provider_id}, headers=h)
    assert r.status_code == 200, r.json()
    return {m["model_id"]: m["status"] for m in r.json()["models"]}


def _on(test_client, h, provider_id, add=False, prune=False):
    assert _put(test_client, h, provider_id, auto_sync=True, auto_add=add, auto_prune=prune).status_code == 200


@pytest.mark.e2e
def test_nothing_happens_with_the_switch_off(test_client, h, provider, litellm_proxy, run_sync):
    before, calls = _rows(test_client, h, provider), litellm_proxy.calls
    _serve(litellm_proxy, group("a", input_cost_per_token=9e-06), group("c"))
    run_sync(provider)
    assert _rows(test_client, h, provider) == before
    assert _status(test_client, h, provider) is None and litellm_proxy.calls == calls


@pytest.mark.e2e
def test_sync_updates_facts_and_keeps_overrides(test_client, h, provider, litellm_proxy, run_sync):
    _on(test_client, h, provider)
    a = _rows(test_client, h, provider)["a"]["id"]
    assert test_client.post(f"/api/llm/models/{a}/pricing", headers=h, json={
        "input_cost_per_million_tokens_usd": 9.0, "output_cost_per_million_tokens_usd": 19.0}).status_code == 200
    _serve(litellm_proxy, group("a", input_cost_per_token=5e-06), group("b", input_cost_per_token=5e-06, max_input_tokens=64_000))
    status = run_sync(provider)
    rows = _rows(test_client, h, provider)
    assert rows["a"]["input_cost_per_million_tokens_usd"] == pytest.approx(9.0)
    assert rows["b"]["input_cost_per_million_tokens_usd"] == pytest.approx(5.0)
    assert rows["b"]["context_window_tokens"] == 64_000
    assert status["ok"] is True and status["proxy_model_count"] == 2 and status["error_code"] is None
    assert _status(test_client, h, provider) == status and status["at"]


@pytest.mark.e2e
@pytest.mark.parametrize("auto_add", [False, True])
def test_new_models_are_added_only_with_auto_add(test_client, h, provider, litellm_proxy, run_sync, auto_add):
    _on(test_client, h, provider, add=auto_add)
    _serve(litellm_proxy, group("a"), group("b"), group("c", max_input_tokens=77_000))
    status = run_sync(provider)
    rows = _rows(test_client, h, provider)
    assert ("c" in rows) is auto_add
    assert status["added"] == (["c"] if auto_add else [])
    if auto_add:
        assert rows["c"]["is_enabled"] is True and rows["c"]["context_window_tokens"] == 77_000
        assert run_sync(provider)["added"] == []


@pytest.mark.e2e
def test_an_unticked_or_deleted_model_never_comes_back(test_client, h, litellm_proxy, run_sync):
    _serve(litellm_proxy, group("a"), group("b"), group("keep"))
    pid = _created(test_client, h, ["a", "keep"])
    _on(test_client, h, pid, add=True)
    rows = _rows(test_client, h, pid)
    keep = rows["keep"]["id"]
    assert test_client.post(f"/api/llm/models/{keep}/set_default", headers=h).status_code == 200
    assert test_client.post(f"/api/llm/models/{keep}/set_default", params={"small": "true"}, headers=h).status_code == 200
    assert test_client.delete(f"/api/llm/models/{rows['a']['id']}", headers=h).status_code == 200
    for _ in range(2):
        assert run_sync(pid)["added"] == []
    assert set(_rows(test_client, h, pid)) == {"keep"}


@pytest.mark.e2e
def test_prune_waits_for_two_full_syncs(test_client, h, provider, litellm_proxy, run_sync):
    _on(test_client, h, provider, prune=True)
    _serve(litellm_proxy, group("a"))
    first = run_sync(provider)
    assert first["removed"] == [] and _rows(test_client, h, provider)["b"]["is_enabled"] is True
    second = run_sync(provider)
    assert second["removed"] == ["b"]
    assert set(_rows(test_client, h, provider)) == {"a"}
    offered = [m["model_id"] for m in test_client.get("/api/llm/models", headers=h).json() if m["provider_id"] == provider]
    assert offered == ["a"]
    assert run_sync(provider)["removed"] == []


@pytest.mark.e2e
def test_a_full_answer_in_between_resets_the_count(test_client, h, provider, litellm_proxy, run_sync):
    _on(test_client, h, provider, prune=True)
    for rows in ([group("a")], [group("a"), group("b")], [group("a")]):
        _serve(litellm_proxy, *rows)
        assert run_sync(provider)["removed"] == []
    assert set(_rows(test_client, h, provider)) == {"a", "b"}


@pytest.mark.e2e
@pytest.mark.parametrize("answer", [
    {"status": 500},
    {"error": httpx.ConnectError("no route")},
    {"group_info": None, "models": {"data": [{"id": "a"}]}},
    {"group_info": {"data": []}, "models": {"data": []}},
])
def test_a_short_or_broken_answer_never_prunes(test_client, h, provider, litellm_proxy, run_sync, answer):
    _on(test_client, h, provider, add=True, prune=True)
    _serve(litellm_proxy, group("a"))
    run_sync(provider)
    saved = dict(vars(litellm_proxy))
    vars(litellm_proxy).update(answer)
    odd = run_sync(provider)
    assert odd["removed"] == [] and odd["added"] == []
    assert set(_rows(test_client, h, provider)) == {"a", "b"}
    vars(litellm_proxy).update({k: saved[k] for k in ("status", "error", "group_info", "models")})
    assert run_sync(provider)["removed"] == []
    assert set(_rows(test_client, h, provider)) == {"a", "b"}
    assert run_sync(provider)["removed"] == ["b"]


@pytest.mark.e2e
def test_prune_is_off_by_default(test_client, h, provider, litellm_proxy, run_sync):
    _on(test_client, h, provider)
    _serve(litellm_proxy, group("a"))
    for _ in range(3):
        assert run_sync(provider)["removed"] == []
    assert set(_rows(test_client, h, provider)) == {"a", "b"}
    assert _discovered(test_client, h, provider) == {"a": "added", "b": "missing"}


@pytest.mark.e2e
@pytest.mark.parametrize("kind", ["default", "small_default", "group_default"])
def test_a_default_model_is_kept_and_reported_until_the_default_moves(
        test_client, bootstrap_admin, create_group, enterprise_license, litellm_proxy, run_sync, kind):
    admin = bootstrap_admin("autodefault")
    token, org = admin["token"], admin["org_id"]
    h = _h(token, org)
    _serve(litellm_proxy, group("a"), group("b"))
    pid = _created(test_client, h, ["a", "b"])
    ids = {k: v["id"] for k, v in _rows(test_client, h, pid).items()}
    group_id = None

    def point_default_at(model):
        if kind == "group_default":
            r = test_client.put(f"/api/llm/group-defaults/{group_id}", json={"default_llm_model_id": ids[model]}, headers=h)
        else:
            r = test_client.post(f"/api/llm/models/{ids[model]}/set_default",
                                 params={"small": str(kind == "small_default").lower()}, headers=h)
        assert r.status_code == 200, r.text

    if kind == "group_default":
        group_id = create_group(name=f"Team-{uuid.uuid4().hex[:6]}", user_token=token, org_id=org).json()["id"]
    point_default_at("b")
    _on(test_client, h, pid, prune=True)
    _serve(litellm_proxy, group("a"))
    for _ in range(2):
        status = run_sync(pid)
        assert status["removed"] == [] and status["default_missing"] == ["b"]
    assert _rows(test_client, h, pid)["b"]["is_enabled"] is True

    point_default_at("a")
    status = run_sync(pid)
    assert status["removed"] == ["b"] and status["default_missing"] == []
    assert set(_rows(test_client, h, pid)) == {"a"}


@pytest.mark.e2e
@pytest.mark.parametrize("auto_add", [False, True])
def test_a_pruned_model_that_returns_is_new_again(test_client, h, provider, litellm_proxy, run_sync, auto_add):
    _on(test_client, h, provider, add=auto_add, prune=True)
    _serve(litellm_proxy, group("a"))
    run_sync(provider)
    assert run_sync(provider)["removed"] == ["b"]
    _serve(litellm_proxy, group("a"), group("b"))
    if auto_add:
        assert run_sync(provider)["added"] == ["b"]
        assert _rows(test_client, h, provider)["b"]["is_enabled"] is True
    else:
        assert _discovered(test_client, h, provider) == {"a": "added", "b": "new"}


@pytest.mark.e2e
@pytest.mark.parametrize("answer,code", [
    ({"status": 401}, "llm.litellm_unauthorized"),
    ({"error": httpx.ConnectError("no route")}, "llm.litellm_unreachable"),
    ({"group_info": None, "models": None}, "llm.litellm_bad_response"),
])
def test_a_failed_sync_changes_nothing_and_says_why(test_client, h, provider, litellm_proxy, run_sync, answer, code):
    _on(test_client, h, provider, add=True, prune=True)
    before = _rows(test_client, h, provider)
    vars(litellm_proxy).update(answer)
    status = run_sync(provider)
    assert _rows(test_client, h, provider) == before
    assert status["ok"] is False and status["error_code"] == code
    stored = _status(test_client, h, provider)
    assert stored == status
    assert KEY not in str(stored) and "proxy.example" not in str(stored)
    assert _switches(test_client, h, provider) == (True, True, True)


@pytest.mark.e2e
def test_an_unexpected_error_is_contained(test_client, h, provider, run_sync, monkeypatch, caplog):
    from app.ai.llm import litellm_discovery

    async def boom(*args, **kwargs):
        raise RuntimeError("boom sk-secret-in-message")

    _on(test_client, h, provider, prune=True)
    before = _rows(test_client, h, provider)
    monkeypatch.setattr(litellm_discovery, "discover", boom)
    status = run_sync(provider)
    assert status["ok"] is False and status["error_code"] == "llm.litellm_sync_failed"
    assert "sk-secret" not in str(_status(test_client, h, provider)) and "sk-secret" not in caplog.text
    assert _rows(test_client, h, provider) == before


@pytest.mark.e2e
def test_automatic_changes_are_recorded_and_quiet_runs_are_not(test_client, cast, run_sync):
    _on(test_client, cast.admin, cast.pid, add=True)

    def synced():
        body = test_client.get("/api/enterprise/audit", params={"limit": 100}, headers=cast.admin).json()
        items = body.get("items", body if isinstance(body, list) else [])
        return [e for e in items if e["action"] == "llm_provider.litellm_synced" and e.get("resource_id") == cast.pid]

    run_sync(cast.pid)
    assert synced() == []
    _serve(cast.proxy, group("a"), group("b"), group("c"))
    run_sync(cast.pid)
    (entry,) = synced()
    assert entry["details"]["added"] == ["c"] and entry["details"]["actor"] == "litellm_auto_sync"


# ── the hourly job ─────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_the_job_syncs_every_opted_in_provider_and_survives_one_failing(test_client, bootstrap_admin, litellm_proxy):
    import asyncio

    from app.services.litellm_sync_service import sync_opted_in_providers

    _serve(litellm_proxy, group("a"))
    one = bootstrap_admin("jobone")
    h1 = _h(one["token"], one["org_id"])
    failing = _created(test_client, h1, ["a"], base_url="https://one.example")
    two = bootstrap_admin("jobtwo")
    h2 = _h(two["token"], two["org_id"])
    healthy = _created(test_client, h2, ["a"], base_url="https://two.example")
    switched_off = _created(test_client, h2, ["a"], base_url="https://three.example")
    disabled = _created(test_client, h2, ["a"], base_url="https://four.example")
    for headers, pid in ((h1, failing), (h2, healthy), (h2, disabled)):
        _on(test_client, headers, pid)
    assert test_client.post(f"/api/llm/providers/{disabled}/toggle", params={"enabled": "false"}, headers=h2).status_code == 200

    _serve(litellm_proxy, group("a", max_input_tokens=64_000))
    litellm_proxy.by_host["one.example"] = {"status": 500}
    litellm_proxy.hosts.clear()
    assert asyncio.run(sync_opted_in_providers()) == 2
    assert set(litellm_proxy.hosts) == {"one.example", "two.example"}

    assert _status(test_client, h1, failing)["ok"] is False
    assert _status(test_client, h2, healthy)["ok"] is True
    assert _rows(test_client, h2, healthy)["a"]["context_window_tokens"] == 64_000
    assert _status(test_client, h2, switched_off) is None
    assert _rows(test_client, h2, switched_off)["a"]["context_window_tokens"] == 200_000


@pytest.mark.e2e
def test_a_model_first_seen_in_an_ids_only_answer_is_still_added_later(test_client, h, provider, litellm_proxy, run_sync):
    _on(test_client, h, provider, add=True)
    litellm_proxy.group_info = None
    litellm_proxy.models = {"data": [{"id": "a"}, {"id": "b"}, {"id": "c"}]}
    assert run_sync(provider)["added"] == []
    _serve(litellm_proxy, group("a"), group("b"), group("c"))
    assert run_sync(provider)["added"] == ["c"]
    assert "c" in _rows(test_client, h, provider)


@pytest.mark.e2e
def test_a_switch_turned_off_while_a_run_reads_the_proxy_is_respected(test_client, h, provider, litellm_proxy, run_sync, monkeypatch):
    from app.ai.llm import litellm_discovery
    from app.dependencies import async_session_maker
    from app.models.llm_provider import LLMProvider

    _on(test_client, h, provider, prune=True)
    _serve(litellm_proxy, group("a"))
    assert run_sync(provider)["removed"] == []
    read_proxy = litellm_discovery.discover

    async def read_while_an_admin_turns_prune_off(*args, **kwargs):
        result = await read_proxy(*args, **kwargs)
        # Written straight to the database: the change has to land between the
        # run's proxy read and its write, which no API call can time.
        async with async_session_maker() as other:
            row = await other.get(LLMProvider, provider)
            row.additional_config = {**row.additional_config, "litellm_auto_prune": False}
            await other.commit()
        return result

    monkeypatch.setattr(litellm_discovery, "discover", read_while_an_admin_turns_prune_off)
    assert run_sync(provider)["removed"] == []
    assert set(_rows(test_client, h, provider)) == {"a", "b"}
    assert _switches(test_client, h, provider) == (True, False, False)
