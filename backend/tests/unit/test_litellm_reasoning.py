"""Reasoning effort for models reached through a LiteLLM provider.

The proxy's alias hides the model, so capability comes from the underlying
model LiteLLM reports. The levels the picker offers and the
``reasoning_effort`` the request carries come from one source.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.ai.llm import pricing
from app.ai.llm.clients.openai_responses_client import OpenAIResponsesClient
from app.ai.llm.llm import LLM
from app.ai.llm.reasoning import _effort_to_thinking_config, capability_model_id, reasoning_info
from app.ai.llm.types import Message
from tests.unit.test_reasoning_effort_levels import TOOL, _drain, _empty_stream

SONNET = {"litellm": {"underlying_model": "bedrock/us.anthropic.claude-sonnet-5-5-v1:0", "supports_reasoning": True,
                      "supported_reasoning_efforts": ["none", "minimal", "low", "medium", "high", "xhigh", "max"]}}
OPUS_48 = {"litellm": {"underlying_model": "anthropic/claude-opus-4-8", "supports_reasoning": True}}
GPT = {"litellm": {"underlying_model": "openai/gpt-5.5", "supports_reasoning": True}}
LISTED = {"litellm": {"underlying_model": "acme/thinker-9", "supported_reasoning_efforts": ["none", "low", "high"]}}
FLAG_ONLY = {"litellm": {"underlying_model": "acme/thinker-9", "supports_reasoning": True}}
PLAIN = {"litellm": {"underlying_model": "acme/chatty-1"}}
NO_REASON = {"litellm": {"underlying_model": "openai/gpt-4o", "supports_reasoning": True}}


@pytest.mark.parametrize("model_id,config,efforts", [
    ("sonnet-alias", SONNET, ["low", "medium", "high", "xhigh", "max"]),
    ("gpt-alias", GPT, ["none", "low", "medium", "high", "xhigh"]),
    ("thinker", LISTED, ["none", "low", "high"]),
    ("thinker", FLAG_ONLY, ["low", "medium", "high"]),
    ("chatty", PLAIN, []),
    ("old-gpt", NO_REASON, []),
    ("claude-sonnet-5-5", {}, ["low", "medium", "high", "xhigh", "max"]),
    ("claude-sonnet-5-5", {"litellm": {"underlying_model": None}}, ["low", "medium", "high", "xhigh", "max"]),
    ("sonnet-alias", {**SONNET, "reasoning_mode": "off"}, []),
    ("sonnet-alias", {**SONNET, "reasoning_mode": "like", "reasoning_model_id": "gpt-5.5"}, ["none", "low", "medium", "high", "xhigh"]),
    ("sonnet-alias", {**SONNET, "reasoning_mode": "generic"}, ["low", "medium", "high"]),
    ("thinker", {"litellm": {"supported_reasoning_efforts": "high", "supports_reasoning": "yes"}}, []),
])
def test_levels_offered_for_a_litellm_model(model_id, config, efforts):
    info = reasoning_info(model_id, config, "litellm")
    assert info["efforts"] == efforts and info["supported"] is bool(efforts)
    assert info["wire_limited"] is False


def _llm(model_id, config, **provider_config):
    provider = SimpleNamespace(provider_type="litellm",
                               additional_config={"base_url": "https://proxy.example/v1", **provider_config},
                               decrypt_credentials=lambda: ("k", ""))
    return LLM(SimpleNamespace(model_id=model_id, provider=provider, config=config))


def _sent(model_id, config, level):
    """The Chat Completions request a litellm-provider LLM sends for one level."""
    llm = _llm(model_id, config)
    create = AsyncMock(side_effect=lambda **kw: _empty_stream())
    llm.client.async_client.chat.completions.create = create
    _drain(llm.client.inference_stream_v2(
        model_id, [Message(role="user", content="hi")], tools=[TOOL],
        thinking=_effort_to_thinking_config(level, llm._capability_model_id()),
    ))
    return create.call_args.kwargs


@pytest.mark.parametrize("model_id,config,level,expected", [
    ("sonnet-alias", SONNET, "low", "low"), ("sonnet-alias", SONNET, "high", "high"),
    ("sonnet-alias", SONNET, "xhigh", "xhigh"), ("sonnet-alias", SONNET, "max", "max"),
    ("sonnet-alias", SONNET, "off", "low"),
    ("opus-alias", OPUS_48, "off", "none"),
    ("gpt-alias", GPT, "max", "xhigh"), ("gpt-alias", GPT, "off", "none"),
    ("thinker", LISTED, "off", "none"), ("thinker", LISTED, "medium", "high"),
    ("thinker", FLAG_ONLY, "off", None), ("thinker", FLAG_ONLY, "max", "high"),
    ("chatty", PLAIN, "high", None),
    ("sonnet-alias", {**SONNET, "reasoning_mode": "off"}, "high", None),
    ("sonnet-alias", {**SONNET, "reasoning_mode": "generic"}, "max", "high"),
])
def test_effort_sent_to_the_proxy(model_id, config, level, expected):
    sent = _sent(model_id, config, level)
    assert sent.get("reasoning_effort") == expected
    assert sent["model"] == model_id


@pytest.mark.parametrize("model_id,config", [("sonnet-alias", SONNET), ("gpt-alias", GPT), ("thinker", LISTED),
                                              ("thinker", FLAG_ONLY), ("chatty", PLAIN), ("old-gpt", NO_REASON),
                                              ("claude-sonnet-5-5", {}), ("opus-alias", OPUS_48)])
def test_picker_and_request_never_disagree(model_id, config):
    shows = reasoning_info(model_id, config, "litellm")["supported"]
    assert ("reasoning_effort" in _sent(model_id, config, "high")) is shows


@pytest.mark.parametrize("config,level,expected", [
    (SONNET, "high", "high"), (SONNET, "off", "low"), (OPUS_48, "off", "none"), (PLAIN, "high", None),
])
def test_the_responses_api_path_follows_the_same_rule(config, level, expected):
    llm = _llm("alias", config, use_responses_api=True)
    assert isinstance(llm.client, OpenAIResponsesClient)
    create = AsyncMock(side_effect=lambda **kw: _empty_stream())
    llm.client.async_client.responses.create = create
    _drain(llm.client.inference_stream_v2(
        "alias", [Message(role="user", content="hi")], tools=[TOOL],
        thinking=_effort_to_thinking_config(level, llm._capability_model_id()),
    ))
    assert (create.call_args.kwargs.get("reasoning") or {}).get("effort") == expected


def test_the_underlying_model_is_the_capability_identity():
    assert capability_model_id("sonnet-alias", SONNET) == "bedrock/us.anthropic.claude-sonnet-5-5-v1:0"
    assert capability_model_id("sonnet-alias", {**SONNET, "reasoning_mode": "like", "reasoning_model_id": "gpt-5.5"}) == "gpt-5.5"
    assert capability_model_id("plain-id", {}) == "plain-id"
    assert capability_model_id("plain-id", {"litellm": {"underlying_model": None}}) == "plain-id"
    assert capability_model_id("plain-id", {"litellm": "not-a-dict"}) == "plain-id"
    assert pricing.rates_for("litellm", capability_model_id("sonnet-alias", SONNET)) == pricing.rates_for("custom", "claude-sonnet-5-5")


def test_an_alias_pays_the_long_prompt_output_tier_of_its_underlying_model():
    from app.services.llm_usage_recorder import LLMUsageRecorderService
    haiku = {"litellm": {"underlying_model": "anthropic/claude-haiku-5-5"}}
    alias = SimpleNamespace(model_id="fast-alias", config=haiku, get_output_cost_rate=lambda: 0.50)
    plain = SimpleNamespace(model_id="fast-alias", config={}, get_output_cost_rate=lambda: 0.50)
    assert LLMUsageRecorderService._calc_output_cost(alias, 1_000_000, 50_000) == pytest.approx(0.50)
    assert LLMUsageRecorderService._calc_output_cost(alias, 1_000_000, 50_000, cache_read_tokens=60_000) == pytest.approx(2.50)
    assert LLMUsageRecorderService._calc_output_cost(plain, 1_000_000, 50_000, cache_read_tokens=60_000) == pytest.approx(0.50)


def test_a_claude_alias_gets_prompt_cache_markers_and_a_gpt_alias_does_not():
    assert _llm("alias", SONNET).client.prompt_cache_markers is True
    assert _llm("alias", GPT).client.prompt_cache_markers is False
    assert _llm("alias", SONNET, prompt_cache_markers=False).client.prompt_cache_markers is False
