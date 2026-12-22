"""Claude Sonnet 5.6: catalog entry, and no change of the Anthropic default."""
from app.ai.llm.clients.anthropic_client import _accepts_temperature
from app.models.llm_model import LLM_MODEL_DETAILS

ANTHROPIC = {m["model_id"]: m for m in LLM_MODEL_DETAILS if m["provider_type"] == "anthropic"}


def test_sonnet_5_6_matches_sonnet_5_5_limits_and_price():
    new, old = ANTHROPIC["claude-sonnet-5-6"], ANTHROPIC["claude-sonnet-5-5"]
    for key in ("context_window_tokens", "max_output_tokens", "supports_vision",
                "input_cost_per_million_tokens_usd", "output_cost_per_million_tokens_usd"):
        assert new[key] == old[key], key
    assert new["is_enabled"] is True


def test_sonnet_5_5_stays_the_only_anthropic_default():
    assert [i for i, m in ANTHROPIC.items() if m["is_default"]] == ["claude-sonnet-5-5"]


def test_sonnet_5_6_rejects_temperature():
    assert _accepts_temperature("claude-sonnet-5-6") is False
