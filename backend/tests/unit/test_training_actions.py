from types import SimpleNamespace

import pytest

from app.services.model_training.schema import PrepareDataset
from app.services.model_training.steps import from_rows
from app.services.model_training.trainer import supervised_actions


def test_corrected_action_learns_from_failure_without_imitating_it():
    def render(history, *, tokenize, add_generation_prompt):
        assert tokenize
        return [m["content"] for m in history]

    tokenizer = SimpleNamespace(apply_chat_template=render, eos_token_id=None)
    history = [
        {"role": "user", "content": "Revenue"},
        {"role": "assistant", "content": "bad join", "train": False},
        {"role": "tool", "content": "unknown column"},
        {"role": "assistant", "content": "inspect schema"},
        {"role": "tool", "content": "sales"},
        {"role": "assistant", "content": "aggregate sales"},
    ]
    actions = list(supervised_actions(tokenizer, history))
    assert [target for _, target in actions] == [["inspect schema"], ["aggregate sales"]]
    assert actions[0][0] == ["Revenue", "bad join", "unknown column"]
    assert history[1]["train"] is False


def test_grouped_step_keeps_related_cases_together():
    spec = PrepareDataset(name="test", step_id="s", model_type="decision",
                          input_columns=["x"], target_column="y", group_column="account")
    rows = [{"account": i // 3, "x": i, "y": i % 2} for i in range(90)]
    records = from_rows(rows, spec)
    assert {r["split"] for r in records} == {"train", "validation", "test"}
    assert len({(r["group"], r["split"]) for r in records}) == 30
    with pytest.raises(ValueError, match="separate target"):
        PrepareDataset(name="test", step_id="s", model_type="decision", input_columns=["x","y"], target_column="y")
