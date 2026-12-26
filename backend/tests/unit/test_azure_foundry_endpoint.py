"""Azure AI Foundry endpoints must route to the OpenAI-compatible client.

Reported by a customer: pasting a Foundry endpoint into the Azure provider
fails, because the Azure SDK builds a deployment-scoped URL
(``/openai/deployments/{name}/chat/completions?api-version=``) that only an
Azure OpenAI resource serves. Foundry resources serve the OpenAI-compatible
``/openai/v1`` surface instead — which is also the only surface that reaches
non-OpenAI catalog deployments (Llama, DeepSeek, Grok).

These tests pin the routing decision, and guard the Azure OpenAI path against
regressing while it changes.
"""
import types

import pytest

from app.ai.llm.llm import (
    LLM,
)


def _azure_model(model_id: str = "gpt-4o", **additional_config) -> types.SimpleNamespace:
    """An LLMModel stand-in for an Azure provider with the given config."""
    provider = types.SimpleNamespace(
        id="p1",
        provider_type="azure",
        additional_config={"endpoint_url": "https://r.openai.azure.com", **additional_config},
        decrypt_credentials=lambda: ("test-key", None),
    )
    return types.SimpleNamespace(
        model_id=model_id,
        provider=provider,
        organization_id="o1",
        config={},
    )


class TestClientSelection:


    def test_missing_endpoint_url_still_raises(self):
        model = _azure_model()
        model.provider.additional_config = {}
        with pytest.raises(ValueError, match="endpoint_url"):
            LLM(model)
