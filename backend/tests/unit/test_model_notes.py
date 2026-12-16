"""Per-family model notes at the end of the planner's system prompt.

Contract:
- Only gpt-oss and Gemma 4 get notes. Claude, OpenAI's hosted models, Gemini
  and Nemotron get nothing: their system prompt is byte-identical to a build
  with no model id at all (i.e. to the prompt before notes existed).
- The block depends only on the model, so two builds for the same model are
  byte-identical (one prompt-cache lineage per model).
- Family resolution is shared with the sampling defaults (one source of truth).
- ``features.model_notes: false`` turns the notes off.
"""
import re

import pytest

from app.ai.agents.planner.model_notes import model_notes_for
from app.ai.agents.planner.prompt_builder_v3 import PromptBuilderV3
from app.ai.llm.sampling import model_family, sampling_defaults
from app.schemas.ai.planner import PlannerInput

NOTED = {
    "openai/gpt-oss-120b": "gpt-oss",
    "gpt-oss-20b": "gpt-oss",
    "gpt-oss:120b": "gpt-oss",
    "google/gemma-4-31b-it": "gemma-4",
    "gemma-4-31b": "gemma-4",
    "Gemma-4-26B-A4B-it": "gemma-4",
}
UNNOTED = [
    "gpt-5.2", "gpt-4o", "gpt-4.1-mini", "o3", "gemini-3-pro", "gemini-2.5-flash",
    "claude-haiku-4-5", "claude-sonnet-4-5-20250929", "us.anthropic.claude-opus-4-1",
    "nemotron-3.5-super", "nvidia/nemotron-3.5-super-120b", "gemma-3-27b-it",
    "gemma-40b", "llama-3.3-70b", None, "",
]


def _build(mode: str = "chat", **kw):
    return PromptBuilderV3.build(PlannerInput(user_message="How many orders last week?", mode=mode, **kw))


def _system(mode: str = "chat", **kw) -> str:
    return _build(mode, **kw).system


@pytest.mark.parametrize("model_id, family", sorted(NOTED.items()))
def test_open_weight_families_get_their_notes(model_id, family):
    assert model_family(model_id) == family
    notes = model_notes_for(model_id)
    assert notes
    system = _system(model_id=model_id)
    assert system.endswith(f"<model_notes>\n{notes}\n</model_notes>")
    assert system.count("<model_notes>") == 1


@pytest.mark.parametrize("model_id", UNNOTED)
def test_other_models_get_no_notes_and_an_unchanged_prompt(model_id):
    assert model_notes_for(model_id) == ""
    for mode in ("chat", "training", "subagent"):
        assert _system(mode, model_id=model_id) == _system(mode)


@pytest.mark.parametrize("mode", ["chat", "training", "subagent"])
def test_notes_ride_in_every_tool_loop_mode(mode):
    assert "<model_notes>" in _system(mode, model_id="gpt-oss-120b")
    assert "<model_notes>" in _system(mode, model_id="gemma-4-31b")


def test_system_prompt_is_byte_stable_per_model():
    for model_id in ("gpt-oss-120b", "google/gemma-4-31b-it", "claude-haiku-4-5"):
        first = _system(model_id=model_id, current_model="Label A", routing_state="small")
        second = _system(model_id=model_id, current_model="Label B", routing_state="routed")
        assert first == second


def test_the_two_families_get_different_notes():
    assert model_notes_for("gpt-oss-120b") != model_notes_for("gemma-4-31b")


def test_notes_stay_out_of_the_user_message():
    plain = _build()
    noted = _build(model_id="gpt-oss-120b")
    assert noted.messages == plain.messages


def test_family_resolution_is_shared_with_sampling():
    for model_id in [*NOTED, *UNNOTED]:
        assert bool(model_family(model_id)) == bool(sampling_defaults(model_id))


@pytest.mark.parametrize("model_id", sorted(NOTED))
def test_notes_are_short_language_neutral_directives(model_id):
    notes = model_notes_for(model_id)
    assert len(notes) <= 800
    assert notes.isascii()
    lines = notes.splitlines()
    assert lines and all(line.startswith("- ") for line in lines)
    # No tool is named, so no line can point at a tool this run lacks.
    assert not re.search(r"\b[a-z]+_[a-z_]+\b", notes)


def test_kill_switch_turns_notes_off(monkeypatch):
    from app.settings.config import settings

    monkeypatch.setattr(settings.bow_config.features, "model_notes", False)
    assert model_notes_for("gpt-oss-120b") == ""
    assert _system(model_id="gemma-4-31b") == _system()
