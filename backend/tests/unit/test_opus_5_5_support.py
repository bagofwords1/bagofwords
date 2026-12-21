"""Claude Opus 5.5 / 5.6 request shaping: no sampling params, adaptive thinking only."""
import pytest

from app.ai.agent_v2 import _effort_to_thinking_config
from app.ai.llm.clients.anthropic_client import _accepts_temperature
from app.models.llm_model import LLM_MODEL_DETAILS


@pytest.mark.parametrize("model_id", ["claude-opus-5-6", "claude-opus-5-5", "claude-opus-5"])
@pytest.mark.parametrize("effort", ["low", "medium", "high"])
def test_opus_5_family_never_gets_budget_tokens(model_id, effort):
    # budget_tokens is a 400 on both; adaptive is the only on-mode. The
    # config also carries the chosen effort (sent as output_config.effort).
    cfg = _effort_to_thinking_config(effort, model_id)
    assert cfg["type"] == "adaptive"
    assert "budget_tokens" not in cfg
    assert cfg["effort"] == effort


# Off is tested at the provider boundary in test_reasoning_off_effort.py;
# the internal disabled marker is translated to adaptive low for Opus 5.5 / 5.6.


@pytest.mark.parametrize("model_id", ["claude-opus-5-6", "claude-opus-5-5"])
def test_opus_5_5_and_later_reject_temperature(model_id):
    assert _accepts_temperature(model_id) is False


@pytest.mark.parametrize("model_id", ["claude-opus-5-6", "claude-opus-5-5"])
def test_opus_catalog_entry(model_id):
    entry = next(m for m in LLM_MODEL_DETAILS if m["model_id"] == model_id)
    assert entry["provider_type"] == "anthropic"
    assert entry["context_window_tokens"] == 1_000_000
    assert entry["max_output_tokens"] == 128_000
    assert entry["input_cost_per_million_tokens_usd"] == 4.00
    assert entry["output_cost_per_million_tokens_usd"] == 20.00
    assert entry["is_default"] is False


def test_opus_5_6_is_the_only_enabled_opus():
    enabled = [m["model_id"] for m in LLM_MODEL_DETAILS
               if m["provider_type"] == "anthropic" and "opus" in m["model_id"] and m["is_enabled"]]
    assert enabled == ["claude-opus-5-6"]
