"""What Bag of Words keeps from a LiteLLM proxy's model listings.

Payload shapes follow LiteLLM 1.111.0: ``GET /model_group/info``,
``GET /model/info`` and ``GET /v1/models``.
"""
import pytest

from app.ai.llm.litellm_discovery import (
    MAX_DISCOVERED_MODELS,
    LiteLLMDiscoveryError,
    parse_listed_ids,
    parse_model_group_info,
    parse_models_list,
    parse_underlying_models,
    with_underlying,
)

GROUP_INFO = {"data": [
    {"model_group": "sonnet-5-5", "providers": ["bedrock"], "mode": "chat",
     "max_input_tokens": 1000000.0, "max_output_tokens": 128000.0,
     "input_cost_per_token": 2.2e-06, "output_cost_per_token": 1.1e-05,
     "supports_vision": True, "supports_reasoning": True,
     "supported_reasoning_efforts": ["none", "minimal", "low", "medium", "high", "xhigh", "max", "bogus"]},
    {"model_group": "local-llama", "providers": ["ollama"], "mode": None,
     "max_input_tokens": None, "input_cost_per_token": 0.0, "output_cost_per_token": 0.0},
    {"model_group": "one-sided", "providers": ["openai"], "mode": "chat",
     "input_cost_per_token": 5e-07, "output_cost_per_token": 0.0},
    {"model_group": "embed-3", "providers": ["openai"], "mode": "embedding"},
    {"model_group": "img", "providers": ["openai"], "mode": "image_generation"},
    {"model_group": "", "mode": "chat"},
    {"providers": ["openai"], "mode": "chat"},
    "not-a-row",
    {"model_group": "sonnet-5-5", "providers": ["anthropic"], "mode": "chat"},
]}

MODEL_INFO = {"data": [
    {"model_name": "sonnet-5-5", "litellm_params": {"model": "bedrock/us.anthropic.claude-sonnet-5-5-v1:0", "api_base": "https://secret.example", "aws_region_name": "us-east-1"}, "model_info": {"id": "a"}},
    {"model_name": "sonnet-5-5", "litellm_params": {"model": "bedrock/eu.anthropic.claude-sonnet-5-5-v1:0"}},
    {"model_name": "mixed", "litellm_params": {"model": "openai/gpt-5.5"}},
    {"model_name": "mixed", "litellm_params": {"model": "anthropic/claude-opus-4-8"}},
    {"model_name": "solo", "litellm_params": {"model": "openai/gpt-5.5"}},
    {"model_name": "no-params"},
]}


def test_group_info_keeps_chat_models_with_their_facts():
    rows = {m.model_id: m for m in parse_model_group_info(GROUP_INFO)}
    assert list(rows) == ["local-llama", "one-sided", "sonnet-5-5"]
    s = rows["sonnet-5-5"]
    assert (s.providers, s.context_window_tokens, s.max_output_tokens) == (("bedrock",), 1_000_000, 128_000)
    assert s.input_cost_per_million_tokens_usd == pytest.approx(2.2)
    assert s.output_cost_per_million_tokens_usd == pytest.approx(11.0)
    assert s.supports_vision is True and s.supports_reasoning is True
    assert s.supported_reasoning_efforts == ("none", "minimal", "low", "medium", "high", "xhigh", "max")


def test_unknown_price_is_no_price_and_a_one_sided_price_is_kept():
    rows = {m.model_id: m for m in parse_model_group_info(GROUP_INFO)}
    assert rows["local-llama"].input_cost_per_million_tokens_usd is None
    assert rows["local-llama"].output_cost_per_million_tokens_usd is None
    assert rows["local-llama"].context_window_tokens is None
    assert rows["one-sided"].input_cost_per_million_tokens_usd == pytest.approx(0.5)
    assert rows["one-sided"].output_cost_per_million_tokens_usd == pytest.approx(0.0)


@pytest.mark.parametrize("field,value", [
    ("max_input_tokens", "lots"), ("max_input_tokens", -5), ("max_input_tokens", True),
    ("input_cost_per_token", "free"), ("input_cost_per_token", -1e-06),
    ("supports_vision", "yes"), ("supported_reasoning_efforts", "high"), ("providers", "bedrock"),
])
def test_a_malformed_field_is_ignored_and_the_model_is_still_listed(field, value):
    row = {"model_group": "odd", "mode": "chat", "max_input_tokens": 8000, "input_cost_per_token": 1e-06,
           "output_cost_per_token": 2e-06, field: value}
    (model,) = parse_model_group_info({"data": [row]})
    assert model.model_id == "odd"
    if field == "max_input_tokens":
        assert model.context_window_tokens is None
    if field == "input_cost_per_token":
        assert model.input_cost_per_million_tokens_usd is None
        assert model.output_cost_per_million_tokens_usd == pytest.approx(2.0)
    if field == "supports_vision":
        assert model.supports_vision is None
    if field == "supported_reasoning_efforts":
        assert model.supported_reasoning_efforts is None
    if field == "providers":
        assert model.providers == ()


@pytest.mark.parametrize("payload", [None, [], "x", {}, {"data": "x"}, {"error": "nope"}])
def test_a_payload_that_is_not_a_model_list_is_a_bad_response(payload):
    for parse in (parse_model_group_info, parse_underlying_models, parse_models_list):
        with pytest.raises(LiteLLMDiscoveryError) as e:
            parse(payload)
        assert e.value.code == "bad_response"


def test_regions_of_one_model_agree_and_different_models_do_not():
    assert parse_underlying_models(MODEL_INFO) == {
        "sonnet-5-5": "bedrock/us.anthropic.claude-sonnet-5-5-v1:0", "mixed": None, "solo": "openai/gpt-5.5", "no-params": None,
    }


@pytest.mark.parametrize("deployments,expected", [
    (["bedrock/us.anthropic.claude-sonnet-5-5-v1:0", "anthropic/claude-sonnet-5-5"], "bedrock/us.anthropic.claude-sonnet-5-5-v1:0"),
    (["anthropic/claude-opus-4-8-20260115", "vertex_ai/claude-opus-4-8@20260115"], "anthropic/claude-opus-4-8-20260115"),
    (["anthropic/claude-sonnet-5", "anthropic/claude-sonnet-5-5"], None),
    (["openai/gpt-5.5", "azure/gpt-5.5"], "openai/gpt-5.5"),
    (["bedrock/us.anthropic.claude-sonnet-4-5-20250929-v1:0", "anthropic/claude-sonnet-4-5-20250929",
      "vertex_ai/claude-sonnet-4-5@20250929"], "bedrock/us.anthropic.claude-sonnet-4-5-20250929-v1:0"),
    (["openai/gpt-5.5", "openai/gpt-5.5-2026-01-15"], "openai/gpt-5.5"),
    (["anthropic/claude-opus-4-8", "anthropic/claude-opus-4-1-20250805"], None),
])
def test_one_model_served_by_two_vendors_is_still_one_model(deployments, expected):
    payload = {"data": [{"model_name": "g", "litellm_params": {"model": d}} for d in deployments]}
    assert parse_underlying_models(payload) == {"g": expected}


def test_nothing_but_the_model_name_leaves_litellm_params():
    merged = with_underlying(parse_model_group_info(GROUP_INFO), parse_underlying_models(MODEL_INFO))
    assert "secret.example" not in repr(merged) and "us-east-1" not in repr(merged)
    assert {m.model_id: m.underlying_model for m in merged}["sonnet-5-5"] == "bedrock/us.anthropic.claude-sonnet-5-5-v1:0"


def test_disagreeing_deployments_are_known_and_an_unlisted_model_is_not():
    merged = {m.model_id: m for m in with_underlying(
        parse_model_group_info({"data": [{"model_group": g, "mode": "chat"} for g in ("mixed", "solo", "unlisted")]}),
        parse_underlying_models(MODEL_INFO))}
    assert (merged["mixed"].underlying_model, merged["mixed"].underlying_known) == (None, True)
    assert (merged["solo"].underlying_model, merged["solo"].underlying_known) == ("openai/gpt-5.5", True)
    assert (merged["unlisted"].underlying_model, merged["unlisted"].underlying_known) == (None, False)


def test_models_list_gives_ids_only():
    rows = parse_models_list({"object": "list", "data": [{"id": "b", "object": "model"}, {"id": "a"}, {"object": "model"}]})
    assert [m.model_id for m in rows] == ["a", "b"]
    assert all(m.context_window_tokens is None and m.input_cost_per_million_tokens_usd is None for m in rows)


def test_a_huge_proxy_is_truncated():
    payload = {"data": [{"model_group": f"m{i:05d}", "mode": "chat"} for i in range(MAX_DISCOVERED_MODELS + 50)]}
    assert len(parse_model_group_info(payload)) == MAX_DISCOVERED_MODELS


def test_every_id_the_proxy_lists_counts_as_listed_whatever_its_mode():
    assert parse_listed_ids(GROUP_INFO, "model_group") == {"sonnet-5-5", "local-llama", "one-sided", "embed-3", "img"}
    assert parse_listed_ids({"data": [{"id": "a"}, {"object": "model"}]}, "id") == {"a"}


def test_a_wildcard_route_is_listed_but_is_not_a_model_to_add():
    payload = {"data": [{"model_group": "anthropic/*", "mode": "chat"}, {"model_group": "a", "mode": "chat"}]}
    assert [m.model_id for m in parse_model_group_info(payload)] == ["a"]
    assert [m.model_id for m in parse_models_list({"data": [{"id": "openai/*"}, {"id": "b"}]})] == ["b"]
    assert parse_listed_ids(payload, "model_group") == {"anthropic/*", "a"}

