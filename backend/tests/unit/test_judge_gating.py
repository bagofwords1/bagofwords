"""Which runs are judged, and on which model.

Live answers: the setting, on a regular conversation. The model is never the
main default on its own: judging every answer must not be billed to it
silently, and provider creation often flags one model as both defaults, so
the small default counts only when it is a different model.

eval_judge_model_allowed guards judge rules in explicitly requested eval runs:
those run on whatever small-default resolution returns; only "no model at all"
disables them.
"""
import types

import pytest

from app.ai.agent_v2 import AgentV2
from app.ai.agents.judge.judge import eval_judge_model_allowed, judge_model_allowed


@pytest.mark.parametrize("small,default,allowed", [(True, False, True), (False, True, False), (True, True, False)])
def test_only_a_separate_small_model_judges_on_its_own(small, default, allowed):
    assert judge_model_allowed(types.SimpleNamespace(is_small_default=small, is_default=default)) is allowed
    assert judge_model_allowed(None) is False


def test_eval_judge_requires_a_model():
    assert eval_judge_model_allowed(None) is False


@pytest.mark.parametrize("on,report_type,sub_agent,judged", [
    (True, "regular", False, True), (False, "regular", False, False), (True, "dashboard", False, False),
    (True, "regular", True, False),
])
def test_live_answers_are_judged_when_the_setting_is_on(on, report_type, sub_agent, judged):
    agent = types.SimpleNamespace(
        organization_settings=types.SimpleNamespace(get_config=lambda key: types.SimpleNamespace(value=on)),
        report_type=report_type, _is_sub_agent=sub_agent)
    assert AgentV2._llm_judgement_enabled(agent) is judged
