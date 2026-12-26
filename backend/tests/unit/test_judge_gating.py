"""Unit tests for the two LLM-judge gates.

judge_model_allowed guards agent_v2's background scoring of live chat
completions: it requires a small-default model DISTINCT from the regular
default, so per-prompt judge calls are never silently billed to a
single-model org's only (big) model. A small default is almost always set
— provider creation flags the first enabled model as both default and
small default — so the gate requires ``is_small_default and not
is_default`` on the resolved model.

eval_judge_model_allowed guards judge rules in explicitly-requested eval
runs: those run on whatever small-default resolution returns (including a
same-as-default small model or the fallback to the regular default); only
"no model at all" disables them.
"""
import types

from app.ai.agents.judge.judge import eval_judge_model_allowed


def _model(*, small=False, default=False):
    m = types.SimpleNamespace()
    m.is_small_default = small
    m.is_default = default
    return m


# --- background scoring gate (live chat traffic) ---------------------------


# --- eval judge gate (explicit eval runs) ----------------------------------

def test_eval_judge_requires_a_model():
    assert eval_judge_model_allowed(None) is False


# --- agent scoring gate composition ----------------------------------------

def test_agent_scoring_gate_requires_small_default():
    from app.ai.agent_v2 import AgentV2

    setting_on = types.SimpleNamespace(value=True)

    def fake_agent(*, setting, report_type, small_model):
        settings = types.SimpleNamespace(get_config=lambda key: setting)
        return types.SimpleNamespace(
            organization_settings=settings,
            report_type=report_type,
            small_model=small_model,
        )

    # All conditions met → judge runs.
    agent = fake_agent(setting=setting_on, report_type="regular", small_model=_model(small=True))
    assert AgentV2._llm_judgement_enabled(agent) is True

    # No small default (fallback resolved the big default) → judge skipped.
    agent = fake_agent(setting=setting_on, report_type="regular", small_model=_model(default=True))
    assert AgentV2._llm_judgement_enabled(agent) is False

    # Small default is the same model as the regular default → judge skipped.
    agent = fake_agent(setting=setting_on, report_type="regular", small_model=_model(small=True, default=True))
    assert AgentV2._llm_judgement_enabled(agent) is False

    # No small model at all → judge skipped.
    agent = fake_agent(setting=setting_on, report_type="regular", small_model=None)
    assert AgentV2._llm_judgement_enabled(agent) is False

    # Setting off → judge skipped even with a small default.
    setting_off = types.SimpleNamespace(value=False)
    agent = fake_agent(setting=setting_off, report_type="regular", small_model=_model(small=True))
    assert AgentV2._llm_judgement_enabled(agent) is False

    # Non-regular report → judge skipped.
    agent = fake_agent(setting=setting_on, report_type="dashboard", small_model=_model(small=True))
    assert AgentV2._llm_judgement_enabled(agent) is False
