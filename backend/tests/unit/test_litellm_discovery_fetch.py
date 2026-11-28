"""Reading a LiteLLM proxy over HTTP: which endpoints, which fallback, which failure.

The proxy is the one mocked boundary (the discovery module's transport seam).
"""
from types import SimpleNamespace

import httpx
import pytest

from app.ai.llm import litellm_discovery
from app.ai.llm.litellm_discovery import MAX_DISCOVERY_BYTES, LiteLLMDiscoveryError, discover, proxy_root
from app.core.url_safety import UnsafeURLError
from tests.unit.test_litellm_discovery_parse import GROUP_INFO, MODEL_INFO

KEY = "sk-very-secret"


@pytest.fixture
def proxy(monkeypatch):
    state = SimpleNamespace(routes={}, calls=[], headers=[])

    def handler(request: httpx.Request) -> httpx.Response:
        state.calls.append((request.url.path, request.headers.get("authorization")))
        state.headers.append(dict(request.headers))
        result = state.routes.get(request.url.path, httpx.Response(404))
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(litellm_discovery, "_build_transport", lambda verify_ssl: httpx.MockTransport(handler))
    return state


def _full(proxy):
    proxy.routes["/model_group/info"] = httpx.Response(200, json=GROUP_INFO)
    proxy.routes["/model/info"] = httpx.Response(200, json=MODEL_INFO)


@pytest.mark.asyncio
async def test_full_answer_carries_metadata_and_underlying_models(proxy):
    _full(proxy)
    result = await discover("https://p.example", "k", headers={"X-Team": "data"})
    assert result.source == "model_group_info"
    sonnet = {m.model_id: m for m in result.models}["sonnet-5-5"]
    assert sonnet.input_cost_per_million_tokens_usd == pytest.approx(2.2)
    assert sonnet.underlying_model == "bedrock/us.anthropic.claude-sonnet-5-5-v1:0"
    assert all(auth == "Bearer k" for _, auth in proxy.calls)
    assert all(h.get("x-team") == "data" for h in proxy.headers)


@pytest.mark.asyncio
async def test_no_key_sends_no_authorization(proxy):
    _full(proxy)
    await discover("https://p.example", None)
    assert all(auth is None for _, auth in proxy.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("base_url", ["https://p.example", "https://p.example/", "https://p.example/v1", "https://p.example/v1/"])
async def test_base_url_spelling_does_not_change_the_endpoints(proxy, base_url):
    _full(proxy)
    await discover(base_url, "k")
    assert [c[0] for c in proxy.calls] == ["/model_group/info", "/model/info"]


def test_a_proxy_served_under_a_path_keeps_its_path():
    assert proxy_root("https://host.example/litellm/v1/") == "https://host.example/litellm"
    assert proxy_root("https://host.example/litellm") == "https://host.example/litellm"


@pytest.mark.asyncio
@pytest.mark.parametrize("model_info", [httpx.Response(500), httpx.Response(200, text="<html>"), httpx.ConnectError("gone")])
async def test_missing_model_info_still_returns_group_metadata(proxy, model_info):
    _full(proxy)
    proxy.routes["/model/info"] = model_info
    result = await discover("https://p.example", "k")
    assert result.source == "model_group_info"
    assert {m.model_id: m for m in result.models}["sonnet-5-5"].context_window_tokens == 1_000_000
    assert all(m.underlying_model is None for m in result.models)


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [httpx.Response(404), httpx.Response(405), httpx.Response(500), httpx.Response(200, text="<html>"),
                                   httpx.Response(200, json={"detail": "nope"})])
async def test_old_proxy_falls_back_to_ids(proxy, first):
    proxy.routes["/model_group/info"] = first
    proxy.routes["/v1/models"] = httpx.Response(200, json={"object": "list", "data": [{"id": "b"}, {"id": "a"}]})
    result = await discover("https://p.example", "k")
    assert result.source == "models"
    assert [m.model_id for m in result.models] == ["a", "b"]


@pytest.mark.asyncio
async def test_a_proxy_with_no_models_for_this_key_is_a_full_empty_answer(proxy):
    proxy.routes["/model_group/info"] = httpx.Response(200, json={"data": []})
    result = await discover("https://p.example", "k")
    assert result.source == "model_group_info" and result.models == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403])
async def test_refused_key_is_unauthorized_and_stops(proxy, status):
    proxy.routes["/model_group/info"] = httpx.Response(status)
    with pytest.raises(LiteLLMDiscoveryError) as e:
        await discover("https://p.example", KEY)
    assert e.value.code == "unauthorized"
    assert [c[0] for c in proxy.calls] == ["/model_group/info"]


@pytest.mark.asyncio
async def test_a_key_refused_on_the_fallback_is_unauthorized(proxy):
    proxy.routes["/v1/models"] = httpx.Response(401)
    with pytest.raises(LiteLLMDiscoveryError) as e:
        await discover("https://p.example", KEY)
    assert e.value.code == "unauthorized"


def _failures():
    oversized = httpx.Response(200, content=b'{"data": [' + b" " * (MAX_DISCOVERY_BYTES + 1) + b"]}")
    return [
        ("unreachable", {"/model_group/info": httpx.ConnectError(f"boom {KEY}")}),
        ("unreachable", {"/model_group/info": httpx.ReadTimeout("slow")}),
        ("unreachable", {"/model_group/info": httpx.Response(404), "/v1/models": httpx.ConnectError("boom")}),
        ("bad_response", {"/model_group/info": httpx.Response(200, text="<html>"), "/v1/models": httpx.Response(200, json={"x": 1})}),
        ("bad_response", {"/model_group/info": httpx.Response(404), "/v1/models": httpx.Response(500, text=f"error {KEY}")}),
        ("bad_response", {}),
        ("bad_response", {"/model_group/info": oversized}),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("code,routes", _failures())
async def test_failures_are_typed_and_never_carry_the_key(proxy, code, routes):
    proxy.routes.update(routes)
    with pytest.raises(LiteLLMDiscoveryError) as e:
        await discover(f"https://p.example/v1?token={KEY}", KEY)
    assert e.value.code == code
    assert KEY not in str(e.value) and KEY not in repr(e.value)
    assert e.value.__cause__ is None and (e.value.__context__ is None or e.value.__suppress_context__)


@pytest.mark.asyncio
async def test_metadata_address_is_refused_before_any_call(proxy):
    with pytest.raises(UnsafeURLError):
        await discover("http://169.254.169.254/", "k")
    assert proxy.calls == []


@pytest.mark.asyncio
async def test_the_answer_knows_what_the_proxy_serves_beyond_the_chat_models(proxy):
    proxy.routes["/model_group/info"] = httpx.Response(200, json={"data": [
        {"model_group": "a", "mode": "chat"}, {"model_group": "embed", "mode": "embedding"},
        {"model_group": "anthropic/*", "mode": "chat"}, {"model_group": "team.[x]/*", "mode": "chat"}]})
    result = await discover("https://p.example", "k")
    assert [m.model_id for m in result.models] == ["a"]
    assert result.is_full
    assert all(result.lists(i) for i in ("a", "embed", "anthropic/claude-sonnet-5-5", "team.[x]/m"))
    assert not any(result.lists(i) for i in ("b", "openai/gpt-5.5", "teamAx/m", "xanthropic/y"))


@pytest.mark.asyncio
@pytest.mark.parametrize("routes", [
    {"/model_group/info": httpx.Response(200, json={"data": []})},
    {"/v1/models": httpx.Response(200, json={"data": [{"id": "a"}]})},
])
async def test_an_empty_or_ids_only_answer_is_not_a_full_one(proxy, routes):
    proxy.routes.update(routes)
    assert not (await discover("https://p.example", "k")).is_full



@pytest.mark.asyncio
@pytest.mark.parametrize("api_key,headers", [("••••••••", None), ("k", {"X-Team": "données"})])
async def test_a_key_or_header_that_cannot_be_sent_is_a_typed_refusal(proxy, api_key, headers):
    _full(proxy)
    with pytest.raises(LiteLLMDiscoveryError) as e:
        await discover("https://p.example", api_key, headers=headers)
    assert e.value.code == "unauthorized"
    assert proxy.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("base_url", ["https://p.example:notaport", "https://[::1"])
async def test_a_malformed_address_is_a_typed_failure(proxy, base_url):
    _full(proxy)
    with pytest.raises((LiteLLMDiscoveryError, UnsafeURLError)):
        await discover(base_url, "k")
    assert proxy.calls == []


@pytest.mark.asyncio
async def test_an_admin_authorization_header_replaces_the_key_whatever_its_case(proxy):
    _full(proxy)
    await discover("https://p.example", "k", headers={"authorization": "Bearer from-header"})
    assert {auth for _, auth in proxy.calls} == {"Bearer from-header"}

