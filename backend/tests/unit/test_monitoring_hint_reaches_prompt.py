"""The regular-chat pointer to Training mode must reach the model when set,
and nothing about monitoring appears when it is not."""
import pytest

from app.ai.agents.planner.prompt_builder_v3 import PromptBuilderV3
from app.data_sources.clients.bow_client import MONITORING_HINT
from app.schemas.ai.planner import PlannerInput


def _flatten(messages) -> str:
    out = []
    for m in messages:
        c = m.get("content")
        if isinstance(c, str):
            out.append(c)
        elif isinstance(c, list):
            out += [p["text"] for p in c if isinstance(p, dict) and isinstance(p.get("text"), str)]
    return "\n".join(out)


@pytest.mark.parametrize("use_transcript", [True, False])
@pytest.mark.parametrize("hint", [MONITORING_HINT, None])
def test_hint_reaches_the_model_only_when_set(monkeypatch, use_transcript, hint):
    monkeypatch.setenv("BOW_PLANNER_TRANSCRIPT", "1" if use_transcript else "0")
    built = PromptBuilderV3.build(PlannerInput(user_message="how many calls failed last week?",
                                               monitoring_context=hint, use_transcript=use_transcript))
    body = _flatten(built.messages) + built.system
    assert ("<monitoring_access>" in body) is bool(hint)


def test_hint_stays_out_of_the_cached_system_prompt():
    built = PromptBuilderV3.build(PlannerInput(user_message="x", monitoring_context=MONITORING_HINT))
    assert "<monitoring_access>" not in built.system
