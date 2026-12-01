"""A LiteLLM provider lists what its proxy serves; an admin picks, refreshes and removes.

The promise:
  * discovery lists the proxy's chat models with their facts and saves nothing,
  * only ticked models become models, with the proxy's context window, price
    (per million tokens), vision flag and reasoning levels,
  * a refresh updates facts but never an admin's own setting, and less
    information from the proxy never erases what is stored,
  * a model is "missing" only on a full answer, can then be removed by hand,
    and a default model is never removed,
  * all of it is for an org LLM admin; nothing the proxy keeps secret comes back.

The proxy is the one mocked boundary (``litellm_proxy``).
"""
import types
import uuid

import httpx
import pytest

from tests.fixtures.litellm_proxy import deployment, group

BASE = "https://proxy.example"
KEY = "dummy-proxy-key"
SONNET = "bedrock/us.anthropic.claude-sonnet-5-5-v1:0"


def _h(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


@pytest.fixture
def h(bootstrap_admin):
    admin = bootstrap_admin("lite")
    return _h(admin["token"], admin["org_id"])


def _create(test_client, h, model_ids, base_url=BASE):
    return test_client.post("/api/llm/providers", json={
        "name": f"lite-{uuid.uuid4().hex[:6]}", "provider_type": "litellm",
        "credentials": {"base_url": base_url, "api_key": KEY},
        "models": [{"model_id": i, "is_custom": True, "is_enabled": True} for i in model_ids],
    }, headers=h)


def _created(test_client, h, model_ids):
    r = _create(test_client, h, model_ids)
    assert r.status_code == 200, r.json()
    return r.json()["id"]


def _rows(test_client, h, provider_id):
    rows = test_client.get("/api/llm/models", params={"kind": "all", "manage": "true"}, headers=h).json()
    return {m["model_id"]: m for m in rows if m["provider_id"] == provider_id}


def _discover(test_client, h, provider_id=None):
    body = {"provider_id": provider_id} if provider_id else {"credentials": {"base_url": BASE, "api_key": KEY}}
    return test_client.post("/api/llm/litellm/discover", json=body, headers=h)


def _statuses(test_client, h, provider_id):
    r = _discover(test_client, h, provider_id)
    assert r.status_code == 200, r.json()
    return {m["model_id"]: m["status"] for m in r.json()["models"]}


def _sync(test_client, h, provider_id, add=(), remove=()):
    return test_client.post(f"/api/llm/providers/{provider_id}/litellm/sync",
                            json={"add_model_ids": list(add), "remove_model_ids": list(remove)}, headers=h)


def _serve(proxy, *rows, deployments=()):
    proxy.group_info = {"data": list(rows)}
    proxy.model_info = {"data": list(deployments)}


def _sonnet(**over):
    return group("sonnet", **{
        "providers": ["bedrock"], "max_input_tokens": 1_000_000, "max_output_tokens": 128_000,
        "input_cost_per_token": 2.2e-06, "output_cost_per_token": 1.1e-05, "supports_vision": True,
        "supports_reasoning": True, **over})


# ── discovery ──────────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_discover_lists_the_proxy_models_before_anything_is_saved(test_client, h, litellm_proxy):
    _serve(litellm_proxy, _sonnet(), group("embed", mode="embedding"),
           group("llama", input_cost_per_token=0.0, output_cost_per_token=0.0),
           deployments=[deployment("sonnet", SONNET)])
    r = _discover(test_client, h)
    assert r.status_code == 200, r.json()
    body = r.json()
    rows = {m["model_id"]: m for m in body["models"]}
    assert body["source"] == "model_group_info" and list(rows) == ["llama", "sonnet"]
    assert all(m["status"] == "new" for m in rows.values())
    assert rows["sonnet"]["input_cost_per_million_tokens_usd"] == pytest.approx(2.2)
    assert rows["sonnet"]["underlying_model"] == SONNET
    assert rows["sonnet"]["reasoning"]["efforts"] == ["low", "medium", "high", "xhigh", "max"]
    assert rows["llama"]["input_cost_per_million_tokens_usd"] is None
    assert rows["llama"]["output_cost_per_million_tokens_usd"] is None
    providers = test_client.get("/api/llm/providers", headers=h).json()
    assert not [p for p in providers if p["provider_type"] == "litellm"]


@pytest.mark.e2e
def test_selected_models_arrive_with_their_facts(test_client, h, litellm_proxy):
    _serve(litellm_proxy, _sonnet(), group("llama"), deployments=[deployment("sonnet", SONNET)])
    pid = _created(test_client, h, ["sonnet"])
    rows = _rows(test_client, h, pid)
    assert set(rows) == {"sonnet"}
    row = rows["sonnet"]
    assert row["context_window_tokens"] == 1_000_000 and row["max_output_tokens"] == 128_000
    assert row["input_cost_per_million_tokens_usd"] == pytest.approx(2.2)
    assert row["output_cost_per_million_tokens_usd"] == pytest.approx(11.0)
    assert row["supports_vision"] is True and row["is_custom"] is True and row["is_enabled"] is True
    assert row["reasoning"]["supported"] is True
    assert row["reasoning"]["efforts"] == ["low", "medium", "high", "xhigh", "max"]
    assert _statuses(test_client, h, pid) == {"llama": "available", "sonnet": "added"}


@pytest.mark.e2e
def test_wrong_key_creates_nothing(test_client, h, litellm_proxy):
    litellm_proxy.status = 401
    r = _create(test_client, h, ["sonnet"])
    assert r.status_code == 400 and r.json()["error_code"] == "llm.litellm_unauthorized"
    assert KEY not in r.text
    assert not [p for p in test_client.get("/api/llm/providers", headers=h).json() if p["provider_type"] == "litellm"]


@pytest.mark.e2e
@pytest.mark.parametrize("answer,code", [
    ({"status": 401}, "llm.litellm_unauthorized"),
    ({"status": 500}, "llm.litellm_bad_response"),
    ({"error": httpx.ConnectError("no route")}, "llm.litellm_unreachable"),
])
def test_failures_are_typed(test_client, h, litellm_proxy, answer, code):
    vars(litellm_proxy).update(answer)
    r = _discover(test_client, h)
    assert r.status_code == 400 and r.json()["error_code"] == code
    assert KEY not in r.text


@pytest.mark.e2e
def test_discovery_needs_somewhere_to_look(test_client, h, litellm_proxy):
    assert test_client.post("/api/llm/litellm/discover", json={}, headers=h).status_code in (400, 422)
    assert test_client.post("/api/llm/litellm/discover", json={"credentials": {"api_key": KEY}}, headers=h).status_code in (400, 422)
    r = test_client.post("/api/llm/litellm/discover", json={"credentials": {"base_url": "http://169.254.169.254/"}}, headers=h)
    assert r.status_code == 400
    assert litellm_proxy.calls == 0


@pytest.mark.e2e
def test_ids_only_proxy_adds_models_without_facts(test_client, h, litellm_proxy):
    litellm_proxy.group_info = None
    litellm_proxy.models = {"object": "list", "data": [{"id": "a"}, {"id": "b"}]}
    r = _discover(test_client, h)
    assert r.status_code == 200 and r.json()["source"] == "models"
    assert [m["model_id"] for m in r.json()["models"]] == ["a", "b"]
    pid = _created(test_client, h, ["a"])
    row = _rows(test_client, h, pid)["a"]
    assert row["context_window_tokens"] == r.json()["default_context_window_tokens"] > 0
    assert row["input_cost_per_million_tokens_usd"] is None


# ── refresh ────────────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_refresh_adds_a_ticked_model_and_reports_new_ones(test_client, h, litellm_proxy):
    _serve(litellm_proxy, _sonnet())
    pid = _created(test_client, h, ["sonnet"])
    _serve(litellm_proxy, _sonnet(), group("gpt", max_input_tokens=400_000))
    assert _statuses(test_client, h, pid) == {"gpt": "new", "sonnet": "added"}
    r = _sync(test_client, h, pid, add=["gpt", "not-on-the-proxy"])
    assert r.status_code == 200, r.json()
    assert r.json()["added"] == ["gpt"]
    assert _rows(test_client, h, pid)["gpt"]["context_window_tokens"] == 400_000
    _serve(litellm_proxy, _sonnet(), group("gpt"), group("late"))
    assert _statuses(test_client, h, pid) == {"gpt": "added", "late": "new", "sonnet": "added"}


@pytest.mark.e2e
def test_unticked_models_stay_out(test_client, h, litellm_proxy):
    _serve(litellm_proxy, group("a"), group("b"))
    pid = _created(test_client, h, ["a"])
    r = _sync(test_client, h, pid)
    assert r.status_code == 200 and r.json()["added"] == []
    assert set(_rows(test_client, h, pid)) == {"a"}
    assert _statuses(test_client, h, pid) == {"a": "added", "b": "available"}


@pytest.mark.e2e
def test_refresh_updates_facts_and_keeps_admin_overrides(test_client, h, litellm_proxy):
    _serve(litellm_proxy, _sonnet(), group("gpt"), deployments=[deployment("sonnet", SONNET)])
    pid = _created(test_client, h, ["sonnet", "gpt"])
    before = _rows(test_client, h, pid)
    sonnet_id, gpt_id = before["sonnet"]["id"], before["gpt"]["id"]
    assert test_client.post(f"/api/llm/models/{sonnet_id}/pricing", headers=h, json={
        "input_cost_per_million_tokens_usd": 9.0, "output_cost_per_million_tokens_usd": 19.0}).status_code == 200
    assert test_client.post(f"/api/llm/models/{gpt_id}/set_context_window", params={"tokens": 5000}, headers=h).status_code == 200
    assert test_client.post(f"/api/llm/models/{gpt_id}/toggle_vision", params={"enabled": "true"}, headers=h).status_code == 200
    assert test_client.post(f"/api/llm/models/{sonnet_id}/reasoning", json={"mode": "off"}, headers=h).status_code == 200

    _serve(litellm_proxy,
           _sonnet(max_input_tokens=500_000, input_cost_per_token=3e-06, output_cost_per_token=4e-06),
           group("gpt", max_input_tokens=64_000, max_output_tokens=4_000,
                 input_cost_per_token=7e-06, output_cost_per_token=8e-06, supports_vision=False),
           deployments=[deployment("sonnet", SONNET)])
    r = _sync(test_client, h, pid)
    assert r.status_code == 200, r.json()
    assert r.json()["refreshed"] == 2 and r.json()["added"] == [] and r.json()["removed"] == []

    after = _rows(test_client, h, pid)
    assert after["sonnet"]["input_cost_per_million_tokens_usd"] == pytest.approx(9.0)
    assert after["sonnet"]["output_cost_per_million_tokens_usd"] == pytest.approx(19.0)
    assert after["sonnet"]["context_window_tokens"] == 500_000
    assert after["sonnet"]["reasoning"]["supported"] is False and after["sonnet"]["reasoning"]["mode"] == "off"
    assert after["gpt"]["context_window_tokens"] == 5000
    assert after["gpt"]["max_output_tokens"] == 4_000
    assert after["gpt"]["supports_vision"] is True
    assert after["gpt"]["input_cost_per_million_tokens_usd"] == pytest.approx(7.0)
    assert after["gpt"]["output_cost_per_million_tokens_usd"] == pytest.approx(8.0)


@pytest.mark.e2e
def test_less_information_never_erases_more(test_client, h, litellm_proxy):
    _serve(litellm_proxy, _sonnet(), deployments=[deployment("sonnet", SONNET)])
    pid = _created(test_client, h, ["sonnet"])
    full = _rows(test_client, h, pid)["sonnet"]

    def facts(row):
        return {k: row[k] for k in ("context_window_tokens", "max_output_tokens", "supports_vision",
                                    "input_cost_per_million_tokens_usd", "output_cost_per_million_tokens_usd")} | {
            "efforts": row["reasoning"]["efforts"]}

    _serve(litellm_proxy, {"model_group": "sonnet", "mode": "chat"})
    assert _sync(test_client, h, pid).status_code == 200
    assert facts(_rows(test_client, h, pid)["sonnet"]) == facts(full)

    litellm_proxy.group_info = None
    litellm_proxy.models = {"data": [{"id": "other"}]}
    r = _sync(test_client, h, pid)
    assert r.status_code == 200 and r.json()["source"] == "models" and r.json()["refreshed"] == 0
    assert facts(_rows(test_client, h, pid)["sonnet"]) == facts(full)
    assert "missing" not in _statuses(test_client, h, pid).values()


@pytest.mark.e2e
def test_an_alias_whose_deployments_now_disagree_stops_acting_as_the_old_model(test_client, h, litellm_proxy):
    _serve(litellm_proxy, group("smart"), deployments=[deployment("smart", SONNET)])
    pid = _created(test_client, h, ["smart"])
    assert _rows(test_client, h, pid)["smart"]["reasoning"]["supported"] is True

    # The proxy no longer says which model it is: the stored answer stands.
    _serve(litellm_proxy, group("smart"))
    assert _sync(test_client, h, pid).status_code == 200
    assert _rows(test_client, h, pid)["smart"]["reasoning"]["supported"] is True

    # The proxy says it is two different models now: Claude no longer decides.
    _serve(litellm_proxy, group("smart"), deployments=[deployment("smart", SONNET), deployment("smart", "openai/gpt-4o")])
    assert _sync(test_client, h, pid).status_code == 200
    row = _rows(test_client, h, pid)["smart"]
    assert row["reasoning"]["supported"] is False
    discovered = {m["model_id"]: m for m in _discover(test_client, h, pid).json()["models"]}
    assert discovered["smart"]["underlying_model"] is None


@pytest.mark.e2e
def test_a_provider_created_without_models_still_checks_the_key_and_remembers_the_list(test_client, h, litellm_proxy):
    _serve(litellm_proxy, group("a"), group("b"))
    litellm_proxy.status = 401
    r = test_client.post("/api/llm/providers", json={
        "name": f"lite-{uuid.uuid4().hex[:6]}", "provider_type": "litellm",
        "credentials": {"base_url": BASE, "api_key": KEY}, "models": [],
    }, headers=h)
    assert r.status_code == 400 and r.json()["error_code"] == "llm.litellm_unauthorized"

    litellm_proxy.status = 200
    pid = _created(test_client, h, [])
    assert _statuses(test_client, h, pid) == {"a": "available", "b": "available"}


# ── models that left the proxy ─────────────────────────────────────────────

@pytest.mark.e2e
def test_a_model_that_left_the_proxy_is_marked_and_can_be_removed(test_client, h, litellm_proxy):
    _serve(litellm_proxy, group("a"), group("b"))
    pid = _created(test_client, h, ["a", "b"])
    _serve(litellm_proxy, group("a"))
    assert _statuses(test_client, h, pid) == {"a": "added", "b": "missing"}

    refused = _sync(test_client, h, pid, remove=["a", "b"])
    assert refused.status_code == 400 and refused.json()["error_code"] == "llm.litellm_model_still_on_proxy"
    assert set(_rows(test_client, h, pid)) == {"a", "b"}

    r = _sync(test_client, h, pid, remove=["b"])
    assert r.status_code == 200 and r.json()["removed"] == ["b"] and r.json()["kept_defaults"] == []
    assert set(_rows(test_client, h, pid)) == {"a"}
    offered = [m["model_id"] for m in test_client.get("/api/llm/models", headers=h).json() if m["provider_id"] == pid]
    assert offered == ["a"]

    _serve(litellm_proxy, group("a"), group("b"))
    assert _statuses(test_client, h, pid) == {"a": "added", "b": "new"}


@pytest.mark.e2e
@pytest.mark.parametrize("small", [False, True])
def test_a_default_model_is_never_removed(test_client, h, litellm_proxy, small):
    _serve(litellm_proxy, group("a"), group("b"))
    pid = _created(test_client, h, ["a", "b"])
    b = _rows(test_client, h, pid)["b"]["id"]
    assert test_client.post(f"/api/llm/models/{b}/set_default", params={"small": str(small).lower()}, headers=h).status_code == 200
    _serve(litellm_proxy, group("a"))
    missing = next(m for m in _discover(test_client, h, pid).json()["models"] if m["model_id"] == "b")
    assert missing["status"] == "missing" and missing["is_default"] is True
    r = _sync(test_client, h, pid, remove=["b"])
    assert r.status_code == 200 and r.json()["removed"] == [] and r.json()["kept_defaults"] == ["b"]
    assert _rows(test_client, h, pid)["b"]["is_enabled"] is True


@pytest.mark.e2e
@pytest.mark.parametrize("answer", [
    {"group_info": {"data": []}, "models": {"data": []}},
    {"group_info": None, "models": {"data": [{"id": "other"}]}},
    {"status": 500},
    {"error": httpx.ConnectError("no route")},
])
def test_an_empty_or_failing_answer_marks_nothing_missing(test_client, h, litellm_proxy, answer):
    _serve(litellm_proxy, group("a"))
    pid = _created(test_client, h, ["a"])
    vars(litellm_proxy).update(answer)
    listed = _discover(test_client, h, pid)
    assert listed.status_code in (200, 400)
    if listed.status_code == 200:
        assert "missing" not in {m["status"] for m in listed.json()["models"]}
    assert _sync(test_client, h, pid, remove=["a"]).status_code == 400
    litellm_proxy.status, litellm_proxy.error = 200, None
    _serve(litellm_proxy, group("a"))
    assert set(_rows(test_client, h, pid)) == {"a"}


@pytest.mark.e2e
def test_a_model_the_proxy_serves_another_way_is_not_missing(test_client, h, litellm_proxy):
    _serve(litellm_proxy, group("a"), group("anthropic/*"), group("img", mode="image_generation"))
    pid = _created(test_client, h, ["a", "anthropic/claude-sonnet-5-5", "img", "typo"])
    statuses = _statuses(test_client, h, pid)
    assert statuses == {"a": "added", "typo": "missing"}
    assert _sync(test_client, h, pid, remove=["anthropic/claude-sonnet-5-5"]).status_code == 400
    assert _sync(test_client, h, pid, remove=["img"]).status_code == 400
    assert set(_rows(test_client, h, pid)) == {"a", "anthropic/claude-sonnet-5-5", "img", "typo"}


# ── who may do it, and what comes back ─────────────────────────────────────

@pytest.fixture
def cast(test_client, bootstrap_admin, invite_user_to_org, enterprise_license, litellm_proxy):
    admin = bootstrap_admin("litecast")
    t, org = admin["token"], admin["org_id"]
    _serve(litellm_proxy, group("a"), group("b"))
    pid = _created(test_client, _h(t, org), ["a"])
    people = {k: invite_user_to_org(org_id=org, admin_token=t) for k in ("manager", "member")}
    r = test_client.put(f"/api/llm/providers/{pid}/managers/{people['manager']['user_id']}", headers=_h(t, org))
    assert r.status_code == 200, r.text
    return types.SimpleNamespace(pid=pid, proxy=litellm_proxy, admin=_h(t, org),
                                 **{k: _h(v["token"], org) for k, v in people.items()})


@pytest.mark.e2e
@pytest.mark.parametrize("who", ["manager", "member"])
def test_only_an_llm_admin_may_discover_and_sync(test_client, cast, who):
    calls = cast.proxy.calls
    actor = getattr(cast, who)
    assert _discover(test_client, actor, cast.pid).status_code == 403
    assert _discover(test_client, actor).status_code == 403
    assert _sync(test_client, actor, cast.pid, add=["b"]).status_code == 403
    assert cast.proxy.calls == calls
    assert set(_rows(test_client, cast.admin, cast.pid)) == {"a"}
    assert _discover(test_client, cast.admin, cast.pid).status_code == 200
    assert _sync(test_client, cast.admin, cast.pid, add=["b"]).json()["added"] == ["b"]


@pytest.mark.e2e
def test_a_sync_is_recorded(test_client, cast):
    assert _sync(test_client, cast.admin, cast.pid, add=["b"]).status_code == 200
    body = test_client.get("/api/enterprise/audit", params={"limit": 50}, headers=cast.admin).json()
    items = body.get("items", body if isinstance(body, list) else [])
    entry = next(e for e in items if e["action"] == "llm_provider.litellm_synced" and e.get("resource_id") == cast.pid)
    assert entry["details"]["added"] == ["b"] and entry["details"]["source"] == "model_group_info"
    assert KEY not in str(entry)


@pytest.mark.e2e
def test_editing_the_provider_cannot_rewrite_what_the_proxy_listed(test_client, h, litellm_proxy):
    _serve(litellm_proxy, group("a"), group("b"))
    pid = _created(test_client, h, ["a"])
    for config in ({"base_url": BASE}, {"base_url": BASE, "litellm_seen_model_ids": [], "litellm_auto_sync": True}):
        r = test_client.put(f"/api/llm/providers/{pid}", json={"additional_config": config}, headers=h)
        assert r.status_code == 200, r.json()
        assert _statuses(test_client, h, pid) == {"a": "added", "b": "available"}
        provider = next(p for p in test_client.get("/api/llm/providers", headers=h).json() if p["id"] == pid)
        assert not provider["additional_config"].get("litellm_auto_sync")


@pytest.mark.e2e
def test_proxy_facts_come_from_the_proxy_only(test_client, h, litellm_proxy):
    _serve(litellm_proxy, _sonnet(), deployments=[deployment("sonnet", SONNET)])
    pid = _created(test_client, h, ["sonnet"])
    row = _rows(test_client, h, pid)["sonnet"]
    forged = {"config": {"litellm": {"underlying_model": "openai/gpt-4o"}}}
    assert test_client.patch(f"/api/llm/models/{row['id']}", json=forged, headers=h).status_code == 200
    assert _rows(test_client, h, pid)["sonnet"]["reasoning"]["efforts"] == ["low", "medium", "high", "xhigh", "max"]

    assert test_client.patch(f"/api/llm/models/{row['id']}", json={"model_id": "plain-alias"}, headers=h).status_code == 200
    assert _rows(test_client, h, pid)["plain-alias"]["reasoning"]["supported"] is False

    other = test_client.post("/api/llm/providers", json={
        "name": f"gw-{uuid.uuid4().hex[:6]}", "provider_type": "custom",
        "credentials": {"base_url": "https://gateway.example/v1"},
        "models": [{"model_id": "alias", "is_custom": True, "config": {"litellm": {"underlying_model": "openai/gpt-5.5"}}}],
    }, headers=h)
    assert other.status_code == 200, other.json()
    assert _rows(test_client, h, other.json()["id"])["alias"]["reasoning"]["supported"] is False


@pytest.mark.e2e
def test_secrets_do_not_come_back(test_client, h, litellm_proxy):
    _serve(litellm_proxy, _sonnet(), deployments=[
        deployment("sonnet", SONNET, api_base="https://secret.internal", aws_region_name="zz-secret-1", api_key="sk-upstream")])
    pid = _created(test_client, h, ["sonnet"])
    texts = [_discover(test_client, h, pid).text, _sync(test_client, h, pid).text,
             test_client.get("/api/llm/providers", headers=h).text,
             test_client.get("/api/llm/models", params={"kind": "all", "manage": "true"}, headers=h).text]
    for text in texts:
        assert not any(secret in text for secret in ("secret.internal", "zz-secret-1", "sk-upstream", KEY))


@pytest.mark.e2e
def test_the_seen_list_stays_on_the_server(test_client, h, litellm_proxy):
    _serve(litellm_proxy, group("a"), group("never-ticked-zz"))
    pid = _created(test_client, h, ["a"])
    assert "never-ticked-zz" not in test_client.get("/api/llm/providers", headers=h).text
    assert "never-ticked-zz" not in test_client.get("/api/llm/models", headers=h).text


@pytest.mark.e2e
def test_other_org_cannot_touch_the_provider(test_client, h, bootstrap_admin, litellm_proxy):
    _serve(litellm_proxy, group("a"), group("b"))
    pid = _created(test_client, h, ["a"])
    other = bootstrap_admin("liteother")
    oh = _h(other["token"], other["org_id"])
    calls = litellm_proxy.calls
    assert _discover(test_client, oh, pid).status_code == 404
    assert _sync(test_client, oh, pid, add=["b"]).status_code == 404
    assert litellm_proxy.calls == calls
    assert set(_rows(test_client, h, pid)) == {"a"}


@pytest.mark.e2e
def test_discovery_is_for_litellm_providers(test_client, h, litellm_proxy):
    r = test_client.post("/api/llm/providers", json={
        "name": f"gw-{uuid.uuid4().hex[:6]}", "provider_type": "custom",
        "credentials": {"base_url": "https://gateway.example/v1"}, "models": [{"model_id": "x", "is_custom": True}],
    }, headers=h)
    assert r.status_code == 200, r.json()
    for call in (_discover(test_client, h, r.json()["id"]), _sync(test_client, h, r.json()["id"])):
        assert call.status_code == 400 and call.json()["error_code"] == "llm.litellm_not_a_litellm_provider"
    assert litellm_proxy.calls == 0


@pytest.mark.e2e
def test_a_model_row_does_not_repeat_its_providers_whole_model_list(test_client, h, litellm_proxy):
    _serve(litellm_proxy, group("a"), group("b"), group("c"))
    pid = _created(test_client, h, ["a", "b", "c"])
    rows = [m for m in test_client.get("/api/llm/models", headers=h).json() if m["provider_id"] == pid]
    assert len(rows) == 3
    assert all(row["provider"]["id"] == pid and row["provider"]["models"] == [] for row in rows)
    provider = next(p for p in test_client.get("/api/llm/providers", headers=h).json() if p["id"] == pid)
    assert sorted(m["model_id"] for m in provider["models"]) == ["a", "b", "c"]
