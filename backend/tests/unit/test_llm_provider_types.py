"""The OpenAI-compatible provider types (custom, litellm) share one client and one set of rules."""
from types import SimpleNamespace

import pytest

from app.ai.llm import pricing
from app.ai.llm.clients.openai_client import OpenAi
from app.ai.llm.clients.openai_responses_client import OpenAIResponsesClient
from app.ai.llm.decisions import DECISION_PROVIDER_TYPES, base_url_for
from app.ai.llm.llm import LLM
from app.ai.llm.reasoning import OPENAI_WIRE_PROVIDER_TYPES
from app.models.llm_provider import EDITABLE_MODEL_ID_PROVIDER_TYPES
from app.utils.llm_provider_types import is_openai_compatible


def _provider(ptype, **config):
    return SimpleNamespace(
        provider_type=ptype,
        additional_config={"base_url": "https://proxy.example/v1", **config},
        decrypt_credentials=lambda: ("k", ""),
    )


@pytest.mark.parametrize("ptype", ["custom", "litellm"])
def test_openai_compatible_types_get_the_openai_compatible_client(ptype):
    llm = LLM(SimpleNamespace(model_id="any-alias", provider=_provider(ptype), config={}))
    assert isinstance(llm.client, OpenAi)
    responses = LLM(SimpleNamespace(model_id="any-alias", provider=_provider(ptype, use_responses_api=True), config={}))
    assert isinstance(responses.client, OpenAIResponsesClient)


@pytest.mark.parametrize("ptype", ["custom", "litellm"])
def test_openai_compatible_types_share_every_provider_rule(ptype):
    assert is_openai_compatible(ptype)
    assert ptype in EDITABLE_MODEL_ID_PROVIDER_TYPES
    assert ptype in DECISION_PROVIDER_TYPES
    assert ptype in OPENAI_WIRE_PROVIDER_TYPES
    assert base_url_for(_provider(ptype)) == "https://proxy.example/v1"
    assert pricing.cache_inside_prompt_tokens(ptype, "any-alias") is True
    assert pricing.resolve_family(ptype, "any-alias") == pricing.resolve_family("custom", "any-alias")
    assert pricing.resolve_family(ptype, "claude-sonnet-5-5") == pricing.ANTHROPIC


def test_other_types_are_not_openai_compatible():
    assert not any(is_openai_compatible(t) for t in ("openai", "anthropic", "azure", "bedrock", "vertex", "google", "typesafe", None, ""))
