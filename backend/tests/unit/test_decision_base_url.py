"""Where a decision request goes for an admin-entered endpoint.

A query on the endpoint (a gateway's ``?api-version=``) belongs after the
decision path, not before it; an Azure API gateway URL (one that republishes
the OpenAI API under its own prefix) has no decision route at all and must say
so instead of producing a URL that exists nowhere.
"""
import types
from urllib.parse import parse_qs

import httpx
import pytest

from app.ai.llm import decisions
from app.ai.llm.decisions import DecisionClient, DecisionError, base_url_for, decision_settings


def _provider(provider_type: str, **cfg):
    return types.SimpleNamespace(provider_type=provider_type, additional_config=cfg)


def _settings(provider_type: str) -> dict:
    model = types.SimpleNamespace(model_id="decider", config={}, provider=_provider(provider_type))
    return decision_settings(model)


@pytest.mark.asyncio
@pytest.mark.parametrize("base_url, query", [
    ("https://gw.example.com/v1?api-version=2025-01-01", {"api-version": ["2025-01-01"]}),
    ("https://gw.example.com/v1?api-version=2025-01-01&tenant=t", {"api-version": ["2025-01-01"], "tenant": ["t"]}),
    ("https://gw.example.com/v1", {}),
])
async def test_a_query_on_the_base_url_follows_the_decision_path(monkeypatch, base_url, query):
    seen: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(500, json={"error": {"message": "stop here"}})

    monkeypatch.setattr(decisions, "TRANSPORT_OVERRIDE", httpx.MockTransport(respond))
    settings = _settings("custom")
    client = DecisionClient(base_url=base_url_for(_provider("custom", base_url=base_url)),
                            api_key="k", settings=settings)

    with pytest.raises(DecisionError):
        await client.decide("text", [{"type": "predicate", "name": "p", "instructions": "Is it?"}])

    assert seen[0].url.path == "/v1" + settings["decision_path"]
    assert parse_qs(seen[0].url.query.decode()) == query


def test_an_azure_gateway_url_has_no_decision_route():
    provider = _provider("azure", endpoint_url="https://gw.example.com/llm-gw/v2/deployments/d/chat/completions?api-version=2025-02-01-preview")

    with pytest.raises(DecisionError, match="gateway"):
        base_url_for(provider)


@pytest.mark.parametrize("endpoint", [
    "https://r.openai.azure.com/openai/deployments/d/chat/completions?api-version=2024-10-21",
    "https://r.openai.azure.us",
])
def test_an_azure_resource_still_resolves_to_its_root(endpoint):
    root = base_url_for(_provider("azure", endpoint_url=endpoint))

    assert root == endpoint.split("/openai")[0]
