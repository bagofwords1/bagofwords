"""A custom provider's base_url may carry a query string.

An Azure API Management gateway in front of Azure OpenAI exposes routes like
``https://<gw>.azure-api.net/<prefix>/deployments/<name>?api-version=...``, and
rejects any request without ``api-version``. The SDK joins the route onto
base_url as text, so the query used to land mid-path
(``...?api-version=X/chat/completions``) and the gateway answered 404.

These tests send a real request through each OpenAI-shaped client the custom
provider builds and assert the URL that reaches the wire.
"""
import types
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from app.ai.llm.llm import LLM

GATEWAY = "https://gw.example.com/llm-gw/v2/deployments/gpt-6-prod"


def _custom_llm(base_url: str, **additional_config) -> LLM:
    provider = types.SimpleNamespace(
        id="p1",
        provider_type="custom",
        additional_config={"base_url": base_url, **additional_config},
        decrypt_credentials=lambda: ("sk-test", None),
    )
    model = types.SimpleNamespace(model_id="gpt-6-prod", provider=provider, organization_id="o1", config={})
    return LLM(model)


def _sent_url(sdk_client, call) -> httpx.URL:
    """Issue one request through ``sdk_client`` and return the URL sent."""
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        call(sdk_client.with_options(http_client=http, max_retries=0))
    assert len(seen) == 1
    return seen[0].url


def _chat(client):
    client.chat.completions.create(model="gpt-6-prod", messages=[{"role": "user", "content": "hi"}])


def _responses(client):
    client.responses.create(model="gpt-6-prod", input="hi")


@pytest.mark.parametrize("use_responses_api, call, route", [
    (False, _chat, "/chat/completions"),
    (True, _responses, "/responses"),
])
@pytest.mark.parametrize("base_url", [
    f"{GATEWAY}?api-version=2025-02-01-preview",
    f"{GATEWAY}/?api-version=2025-02-01-preview",
])
def test_query_in_base_url_is_sent_after_the_route(base_url, use_responses_api, call, route):
    llm = _custom_llm(base_url, use_responses_api=use_responses_api)
    url = _sent_url(llm.client.client, call)

    assert url.path == urlsplit(GATEWAY).path + route
    assert parse_qs(url.query.decode()) == {"api-version": ["2025-02-01-preview"]}


def test_every_query_parameter_is_kept():
    llm = _custom_llm(f"{GATEWAY}?api-version=2025-02-01-preview&tenant=se")
    url = _sent_url(llm.client.client, _chat)

    assert parse_qs(url.query.decode()) == {"api-version": ["2025-02-01-preview"], "tenant": ["se"]}


def test_base_url_without_query_is_unchanged():
    llm = _custom_llm("https://vllm.example.com/v1")
    url = _sent_url(llm.client.client, _chat)

    assert str(url) == "https://vllm.example.com/v1/chat/completions"


@pytest.mark.asyncio
async def test_async_client_gets_the_query_too():
    llm = _custom_llm(f"{GATEWAY}?api-version=2025-02-01-preview")
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        client = llm.client.async_client.with_options(http_client=http, max_retries=0)
        await client.chat.completions.create(model="gpt-6-prod", messages=[{"role": "user", "content": "hi"}])

    assert seen[0].url.path == urlsplit(GATEWAY).path + "/chat/completions"
    assert parse_qs(seen[0].url.query.decode()) == {"api-version": ["2025-02-01-preview"]}


def test_a_repeated_query_parameter_is_refused_not_collapsed():
    with pytest.raises(ValueError, match="scope"):
        _custom_llm(f"{GATEWAY}?api-version=2025-02-01-preview&scope=a&scope=b")


@pytest.mark.parametrize("use_responses_api, call", [(False, _chat), (True, _responses)])
def test_a_server_saved_without_a_key_can_be_called(monkeypatch, use_responses_api, call):
    """The key is optional on a custom provider; none is stored then. A key
    the server process holds for OpenAI must not go to that address instead."""
    from app.models.llm_provider import LLMProvider

    monkeypatch.setenv("OPENAI_API_KEY", "sk-of-the-host")
    provider = LLMProvider(name="local", provider_type="custom", additional_config={
        "base_url": "https://models.example.com/v1", "use_responses_api": use_responses_api})
    llm = LLM(types.SimpleNamespace(model_id="qwen3-32b", provider=provider, organization_id="o1", config={}))
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        call(llm.client.client.with_options(http_client=http, max_retries=0))
    assert len(seen) == 1
    assert "sk-" not in seen[0].headers.get("authorization", "")
