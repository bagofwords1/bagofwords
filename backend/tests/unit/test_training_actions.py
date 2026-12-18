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


def test_rate_warms_up_peaks_and_decays_to_zero():
    from app.services.model_training.trainer import schedule

    total = 200
    rates = [schedule(step, total, 0.1) for step in range(1, total + 1)]
    assert 0 < rates[0] < rates[9] < rates[19] == 1.0
    assert all(a >= b for a, b in zip(rates[19:-1], rates[20:], strict=True))
    assert rates[-1] == pytest.approx(0, abs=1e-9)
    # A run too short to have a warmup phase still takes a full first step.
    assert schedule(1, 3, 0.1) == 1.0


def test_best_checkpoint_is_kept_and_training_stops_once_validation_stalls():
    from app.services.model_training.trainer import Best

    best = Best(patience=2)
    seen = [best.update(loss, step) for step, loss in enumerate([0.9, 0.5, 0.6, 0.4, 0.45, 0.5], 1)]
    assert seen == [(True, False), (True, False), (False, False), (True, False), (False, False), (False, True)]
    assert (best.step, best.loss) == (4, 0.4)


def test_watchdog_stops_sustained_divergence_but_forgives_a_spike():
    from app.services.model_training.trainer import Watchdog

    watchdog = Watchdog(threshold=5.0, patience=3)
    for loss in (9.0, 9.0, 1.0, 9.0, float("nan")):
        watchdog.check(loss)
    with pytest.raises(ValueError):
        watchdog.check(float("inf"))


def test_new_recipes_adapt_every_linear_layer_and_older_ones_reproduce():
    from app.services.model_training.schema import Recipe
    from app.services.model_training.trainer import target_modules

    recipe = Recipe().model_dump()
    assert target_modules(recipe["target_modules"]) == "all-linear"
    assert target_modules("attention") == ["q_proj", "v_proj"]
    assert recipe["warmup_ratio"] > 0 and recipe["evals_per_epoch"] > 1 and recipe["patience"] >= 1
    with pytest.raises(ValueError):
        Recipe(target_modules="everything")
