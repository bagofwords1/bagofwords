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


class TestGatewayRoutes:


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


    def test_other_query_parameters_are_kept(self):
        llm = _azure_llm(f"{GW}/deployments/{DEPLOYMENT}?api-version=2025-02-01-preview&tenant=se",
                         model_id="gpt-4o")

        sent = _send(llm.client.client, _chat)

        assert _query(sent) == {"api-version": ["2025-02-01-preview"], "tenant": ["se"]}

    def test_a_repeated_query_parameter_is_refused_not_collapsed(self):
        with pytest.raises(ValueError, match="scope"):
            _azure_llm(f"{GW}/deployments/{DEPLOYMENT}?api-version=2025-02-01-preview&scope=a&scope=b",
                       model_id="gpt-4o")
