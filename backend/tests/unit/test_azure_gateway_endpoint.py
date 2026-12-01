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
from app.ai.llm.types import Message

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


_RESPONSES_SSE = (
    'event: response.completed\n'
    'data: {"type": "response.completed", "sequence_number": 1, "response": {"id": "r1", "object": "response",'
    ' "created_at": 0, "model": "m", "status": "completed", "output": [], "parallel_tool_calls": true,'
    ' "tool_choice": "auto", "tools": [], "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2,'
    ' "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}}}\n\n'
)


async def _agent_call(llm: LLM) -> httpx.Request:
    """Run one agent-shaped (Responses) call through the provider's client."""
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=_RESPONSES_SSE, headers={"content-type": "text/event-stream"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        llm.client.async_client = llm.client.async_client.with_options(http_client=http, max_retries=0)
        async for _ in llm.client.inference_stream_v2(DEPLOYMENT, [Message(role="user", content="hi")]):
            pass
    assert len(seen) == 1
    return seen[0]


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
        # Sovereign clouds are Azure resources too.
        "https://r.openai.azure.us/openai/deployments/gpt-4o/chat/completions?api-version=2023-05-15",
        "https://r.cognitiveservices.azure.us/openai/deployments/gpt-4o",
        "https://r.openai.azure.cn/openai/deployments/gpt-4o/chat/completions?api-version=2024-10-21",
        # A proxy that keeps Azure's own /openai/deployments below its prefix.
        "https://proxy.example.com/aoai/openai/deployments/gpt-4o/chat/completions?api-version=2024-10-21",
        # A bare prefix can't be told from such a proxy, and keeps that meaning.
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
        # Responses arrived on the dated surface in 2025-03-01-preview; an
        # older gateway version can't reach it, and is not silently replaced.
        ("2025-02-01-preview", None),
        ("2024-10-21", None),
        ("2025-03-01-preview", "2025-03-01-preview"),
        ("2025-06-01", "2025-06-01"),
    ])
    def test_responses_uses_the_gateway_version_only_when_it_serves_responses(self, pasted_version, responses_version):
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

    def test_responses_model_sends_plain_prompts_with_the_gateway_version(self):
        # GPT-6 switches to Responses on its own (tools need it); its plain
        # prompts (Test Connection's text check) still go to the deployment.
        llm = _azure_llm(PASTED)
        assert isinstance(llm.client, OpenAIResponsesClient)

        sent = _send(llm.client.client, _chat)

        assert str(sent.url).split("?")[0] == f"{GW}/deployments/{DEPLOYMENT}/chat/completions"
        assert _query(sent) == {"api-version": ["2025-02-01-preview"]}
        assert sent.headers["api-key"] == "azure-key"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("pasted_version, sent_version", [
        ("2025-03-01-preview", "2025-03-01-preview"),
        ("2025-06-01", "2025-06-01"),
        # The URL names none: the gateway asks for nothing in particular.
        (None, "2025-04-01-preview"),
    ])
    async def test_agent_calls_reach_the_gateway_responses_route(self, pasted_version, sent_version):
        query = f"?api-version={pasted_version}" if pasted_version else ""
        llm = _azure_llm(f"{GW}/deployments/{DEPLOYMENT}{query}")

        sent = await _agent_call(llm)

        assert str(sent.url).split("?")[0] == f"{GW}/responses"
        assert _query(sent) == {"api-version": [sent_version]}
        assert sent.headers["api-key"] == "azure-key"

    @pytest.mark.asyncio
    async def test_a_gateway_version_older_than_responses_fails_clearly(self):
        llm = _azure_llm(PASTED)

        with pytest.raises(ValueError, match="predates the Responses API"):
            await _agent_call(llm)

    def test_claude_behind_a_gateway_fails_clearly(self):
        with pytest.raises(ValueError, match="gateway"):
            _azure_llm(PASTED, model_id="claude-sonnet-4-5")

    @pytest.mark.asyncio
    async def test_responses_opt_in_also_routes_through_the_gateway(self):
        llm = _azure_llm(f"{GW}/deployments/{DEPLOYMENT}?api-version=2025-04-01-preview",
                         model_id="gpt-4o", use_responses_api=True)

        sent = await _agent_call(llm)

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

    def test_a_repeated_query_parameter_is_refused_not_collapsed(self):
        with pytest.raises(ValueError, match="scope"):
            _azure_llm(f"{GW}/deployments/{DEPLOYMENT}?api-version=2025-02-01-preview&scope=a&scope=b",
                       model_id="gpt-4o")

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
        llm = _azure_llm(PASTED, model_id="gpt-4o")
        seen: list[httpx.Request] = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(_respond(seen))) as http:
            client = llm.client.async_client.with_options(http_client=http, max_retries=0)
            await client.chat.completions.create(model=DEPLOYMENT, messages=[{"role": "user", "content": "hi"}])

        assert str(seen[0].url) == f"{GW}/deployments/{DEPLOYMENT}/chat/completions?api-version=2025-02-01-preview"


class TestAzureResourcesAreUnchanged:
    def test_resource_root_keeps_the_azure_sdk_route(self):
        llm = _azure_llm("https://r.openai.azure.com", model_id="gpt-4o")

        sent = _send(llm.client.client, _chat)

        assert str(sent.url) == f"https://r.openai.azure.com/openai/deployments/{DEPLOYMENT}/chat/completions?api-version=2024-10-21"

    @pytest.mark.asyncio
    async def test_responses_on_a_resource_keeps_the_v1_route(self):
        llm = _azure_llm("https://r.openai.azure.com")

        sent = await _agent_call(llm)

        assert str(sent.url) == "https://r.openai.azure.com/openai/v1/responses"

    def test_sovereign_cloud_target_uri_keeps_the_pinned_version(self):
        # Pasted with an api-version that predates tools: the pinned version
        # is sent, as it always was for Azure resources.
        llm = _azure_llm("https://r.openai.azure.us/openai/deployments/gpt4o/chat/completions?api-version=2023-05-15",
                         model_id="gpt-4o")
        assert isinstance(llm.client, AzureClient)

        sent = _send(llm.client.client, _chat)

        assert _query(sent) == {"api-version": ["2024-10-21"]}
