"""Azure OpenAI behind an API gateway that republishes it under its own path.

An Azure API Management gateway typically imports a resource's dated API under
an API URL suffix of its own, which takes the place of ``/openai``:

    https://<gw>.azure-api.net/<suffix>/deployments/<name>/chat/completions?api-version=...
    https://<gw>.azure-api.net/<suffix>/responses?api-version=...

Routes the provider derives from a resource root (``/openai/deployments``,
``/openai/v1``) exist nowhere on it, and every call needs ``api-version``.
These tests send real requests through the client the Azure provider builds
and assert the URL that reaches the wire.
"""
import types
from urllib.parse import parse_qs

import httpx
import pytest

from app.ai.llm.clients.azure_client import AzureClient
from app.ai.llm.clients.openai_responses_client import OpenAIResponsesClient
from app.ai.llm.llm import LLM, _azure_gateway

GW = "https://gw.azure-api.net/llm-gw/v2"
DEPLOYMENT = "gpt-6-prod"
PASTED = f"{GW}/deployments/{DEPLOYMENT}/chat/completions?api-version=2025-02-01-preview"


def _azure_llm(endpoint_url: str, model_id: str = DEPLOYMENT, **additional_config) -> LLM:
    provider = types.SimpleNamespace(
        id="p1",
        provider_type="azure",
        additional_config={"endpoint_url": endpoint_url, **additional_config},
        decrypt_credentials=lambda: ("azure-key", None),
    )
    return LLM(types.SimpleNamespace(model_id=model_id, provider=provider, organization_id="o1", config={}))


def _respond(seen: list):
    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})
    return respond


def _send(sdk_client, call) -> httpx.Request:
    """Issue one request through ``sdk_client`` and return what was sent."""
    seen: list[httpx.Request] = []
    with httpx.Client(transport=httpx.MockTransport(_respond(seen))) as http:
        call(sdk_client.with_options(http_client=http, max_retries=0))
    assert len(seen) == 1
    return seen[0]


def _chat(client):
    client.chat.completions.create(model=DEPLOYMENT, messages=[{"role": "user", "content": "hi"}])


def _responses(client):
    client.responses.create(model=DEPLOYMENT, input="hi")


def _query(request: httpx.Request) -> dict:
    return parse_qs(request.url.query.decode())


class TestGatewayDetection:
    @pytest.mark.parametrize("pasted", [
        PASTED,
        f"{GW}/deployments/{DEPLOYMENT}?api-version=2025-02-01-preview",
        f"{GW}/deployments/{DEPLOYMENT}/?api-version=2025-02-01-preview",
        f"{GW}/deployments/{DEPLOYMENT}/responses?api-version=2025-02-01-preview",
        f"  {PASTED}  ",
    ])
    def test_the_path_before_deployments_is_the_gateway_base(self, pasted):
        gateway = _azure_gateway(pasted)
        assert gateway is not None
        assert gateway.base_url == GW
        assert gateway.chat_api_version == "2025-02-01-preview"

    @pytest.mark.parametrize("endpoint", [
        # Azure resources: their own routes, handled as before.
        "https://r.openai.azure.com",
        "https://r.openai.azure.com/openai/deployments/gpt-4o/chat/completions?api-version=2024-10-21",
        "https://r.services.ai.azure.com/openai/v1",
        "https://r.cognitiveservices.azure.com/openai/deployments/gpt-4o",
        # A bare prefix can't be told from a proxy that keeps Azure's paths
        # below it, and keeps that meaning.
        GW,
        f"{GW}?api-version=2025-02-01-preview",
    ])
    def test_everything_else_is_not_a_gateway(self, endpoint):
        assert _azure_gateway(endpoint) is None

    def test_without_api_version_chat_keeps_the_default(self):
        gateway = _azure_gateway(f"{GW}/deployments/{DEPLOYMENT}")
        assert gateway.chat_api_version is None
        assert gateway.responses_api_version == "2025-04-01-preview"

    @pytest.mark.parametrize("pasted_version, responses_version", [
        # Responses arrived on the dated surface in 2025-03-01-preview.
        ("2025-02-01-preview", "2025-04-01-preview"),
        ("2024-10-21", "2025-04-01-preview"),
        ("2025-03-01-preview", "2025-03-01-preview"),
        ("2025-06-01", "2025-06-01"),
    ])
    def test_responses_gets_an_api_version_that_serves_it(self, pasted_version, responses_version):
        gateway = _azure_gateway(f"{GW}/deployments/{DEPLOYMENT}?api-version={pasted_version}")
        assert gateway.chat_api_version == pasted_version
        assert gateway.responses_api_version == responses_version


class TestGatewayRoutes:
    def test_chat_completions_model_reaches_the_deployment_route(self):
        llm = _azure_llm(PASTED, model_id="gpt-4o")
        assert isinstance(llm.client, AzureClient)

        sent = _send(llm.client.client, _chat)

        assert str(sent.url).split("?")[0] == f"{GW}/deployments/{DEPLOYMENT}/chat/completions"
        assert _query(sent) == {"api-version": ["2025-02-01-preview"]}
        assert sent.headers["api-key"] == "azure-key"

    @pytest.mark.parametrize("call, path", [
        # Agent runs (tools) go to Responses …
        (_responses, f"{GW}/responses"),
        # … and plain prompts, Test Connection included, to the deployment.
        (_chat, f"{GW}/deployments/{DEPLOYMENT}/chat/completions"),
    ])
    def test_responses_model_reaches_both_gateway_routes(self, call, path):
        # GPT-6 switches to Responses on its own (tools need it).
        llm = _azure_llm(PASTED)
        assert isinstance(llm.client, OpenAIResponsesClient)

        sent = _send(llm.client.client, call)

        assert str(sent.url).split("?")[0] == path
        assert _query(sent) == {"api-version": ["2025-04-01-preview"]}
        assert sent.headers["api-key"] == "azure-key"

    def test_responses_opt_in_also_routes_through_the_gateway(self):
        llm = _azure_llm(PASTED, model_id="gpt-4o", use_responses_api=True)

        sent = _send(llm.client.client, _responses)

        assert str(sent.url).split("?")[0] == f"{GW}/responses"

    def test_gateway_headers_ride_along(self):
        llm = _azure_llm(PASTED, model_id="gpt-4o",
                         headers={"Ocp-Apim-Subscription-Key": "sub-key"})

        sent = _send(llm.client.client, _chat)

        assert sent.headers["Ocp-Apim-Subscription-Key"] == "sub-key"

    def test_other_query_parameters_are_kept(self):
        llm = _azure_llm(f"{GW}/deployments/{DEPLOYMENT}?api-version=2025-02-01-preview&tenant=se",
                         model_id="gpt-4o")

        sent = _send(llm.client.client, _chat)

        assert _query(sent) == {"api-version": ["2025-02-01-preview"], "tenant": ["se"]}

    def test_entra_auth_reaches_the_gateway_with_a_bearer_token(self, monkeypatch):
        monkeypatch.setattr(LLM, "_build_entra_token_provider", lambda self, mode, cfg: (lambda: "entra-token"))
        llm = _azure_llm(PASTED, auth_mode="entra_default")
        # Entra has no Responses path; the Azure SDK client serves it.
        assert isinstance(llm.client, AzureClient)

        sent = _send(llm.client.client, _chat)

        assert str(sent.url).split("?")[0] == f"{GW}/deployments/{DEPLOYMENT}/chat/completions"
        assert sent.headers["Authorization"] == "Bearer entra-token"

    @pytest.mark.asyncio
    async def test_async_client_takes_the_same_routes(self):
        llm = _azure_llm(PASTED)
        seen: list[httpx.Request] = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(_respond(seen))) as http:
            client = llm.client.async_client.with_options(http_client=http, max_retries=0)
            await client.responses.create(model=DEPLOYMENT, input="hi")

        assert str(seen[0].url) == f"{GW}/responses?api-version=2025-04-01-preview"


class TestAzureResourcesAreUnchanged:
    def test_resource_root_keeps_the_azure_sdk_route(self):
        llm = _azure_llm("https://r.openai.azure.com", model_id="gpt-4o")

        sent = _send(llm.client.client, _chat)

        assert str(sent.url) == f"https://r.openai.azure.com/openai/deployments/{DEPLOYMENT}/chat/completions?api-version=2024-10-21"

    def test_responses_on_a_resource_keeps_the_v1_route(self):
        llm = _azure_llm("https://r.openai.azure.com")

        sent = _send(llm.client.client, _responses)

        assert str(sent.url) == "https://r.openai.azure.com/openai/v1/responses"
