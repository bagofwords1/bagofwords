"""What a trained model is measured against, and the rule that lets it ship."""

import json

import numpy as np
import pytest

from app.services.model_training import baselines, decision
from app.services.model_training.schema import PrepareDataset
from app.services.model_training.steps import from_rows


def dataset(
    n, *, text=lambda i: f"{'refund' if i % 2 else 'invoice'} case {i}", label=lambda i: str(i % 2), per_group=1
):
    spec = PrepareDataset(name="t", step_id="s", model_type="decision", input_columns=["prompt"], target_column="y")
    return from_rows([{"prompt": text(i), "y": label(i), "report_id": str(i // per_group)} for i in range(n)], spec)


def test_interval_narrows_with_evidence_and_stays_a_probability():
    small, large = baselines.wilson(13, 17), baselines.wilson(130, 170)
    assert 0 <= small[0] < 13 / 17 < small[1] <= 1
    assert large[1] - large[0] < small[1] - small[0]
    assert baselines.wilson(0, 0) == [0.0, 1.0]
    assert baselines.wilson(5, 5)[1] == 1.0 and baselines.wilson(5, 5)[0] < 1.0


@pytest.mark.parametrize(
    "share,expected", [(0.5, "accuracy"), (0.6, "accuracy"), (0.75, "macro_f1"), (0.995, "macro_f1")]
)
def test_metric_follows_class_balance(share, expected):
    common = round(1000 * share)
    assert baselines.primary_metric({"a": common, "b": 1000 - common}) == expected


def test_majority_looks_accurate_on_skewed_labels_but_not_on_macro_f1():
    actual = ["ok"] * 95 + ["fraud"] * 5
    scored = baselines.summary(actual, ["ok"] * 100)
    assert scored["accuracy"] == 0.95
    assert scored["macro_f1"] < 0.5


def test_references_are_scored_before_training_and_words_beats_majority_on_learnable_text():
    rows = dataset(200)
    references = baselines.evaluate(rows)
    test = sum(r["split"] == "test" for r in rows)
    assert set(references) == {"majority", "words"}
    for row in references.values():
        assert row["test"]["total"] == test and row["cv"]["total"] == len(rows)
    assert references["words"]["cv"]["correct"] > references["majority"]["cv"]["correct"]
    json.dumps(references)


def test_large_holdouts_are_not_cross_validated():
    rows = dataset(700)
    assert sum(r["split"] == "test" for r in rows) >= baselines.MIN_HOLDOUT
    assert all("cv" not in row for row in baselines.evaluate(rows).values())


def test_folds_keep_a_conversation_on_one_side_and_cover_every_row_once():
    rows = dataset(90, per_group=3)
    parts = baselines.folds(rows)
    assert sorted(i for part in parts for i in part) == list(range(len(rows)))
    homes = {}
    for fold, part in enumerate(parts):
        for i in part:
            assert homes.setdefault(rows[i]["group"], fold) == fold


def test_words_engine_trains_scores_and_survives_json():
    rows = dataset(300)
    head, evaluation = baselines.fit(rows)
    assert evaluation["correct"] > evaluation["base"]["correct"]
    assert len(evaluation["predictions"]) == evaluation["total"]
    restored = json.loads(json.dumps(head))
    probs = decision.probabilities(restored, [{"prompt": "refund please"}, {"prompt": "invoice attached"}])
    assert np.allclose(probs.sum(1), 1)
    assert [restored["classes"][i] for i in probs.argmax(1)] == ["1", "0"]
    # Only hashed columns that carry weight are stored.
    assert 0 < len(restored["columns"]) < 1000
    assert decision.compatible(restored) and not decision.compatible({"revision": "older"})


def encoder(noise=0.0):
    def encode(records):
        rng = np.random.default_rng(3)
        x = np.array([[float("refund" in r["prompt"]), 1.0] for r in records])
        return x + noise * rng.normal(size=x.shape), len(records)

    return encode


def test_head_picks_a_rate_on_validation_stops_early_and_cross_validates(monkeypatch):
    monkeypatch.setattr(decision, "encode_batch", encoder())
    # One label in seven contradicts the text, so validation loss bottoms out
    # instead of improving forever.
    rows = dataset(200, label=lambda i: str((i % 2) ^ (i % 7 == 0)))
    seen = []
    head, evaluation = decision.fit(
        rows, {"max_epochs": 400, "patience": 10, "learning_rates": [0.0001, 0.01]}, seen.append
    )
    assert {s["learning_rate"] for s in evaluation["sweep"]} == {0.0001, 0.01}
    chosen = min(evaluation["sweep"], key=lambda s: s["validation_loss"])
    assert evaluation["learning_rate"] == chosen["learning_rate"]
    assert head["epoch"] == chosen["epoch"] == evaluation["best_epoch"]
    # Early stopping: the curve ends well short of the budget once validation stalls.
    assert seen[-1]["curve"][-1]["step"] < 400
    assert evaluation["cv"]["total"] == len(rows)
    assert evaluation["cv"]["correct"] > evaluation["base"]["correct"] / evaluation["base"]["total"] * len(rows)
    assert evaluation["interval"][0] <= evaluation["accuracy"] <= evaluation["interval"][1]


def test_the_old_five_epoch_budget_underfits_what_a_head_budget_learns(monkeypatch):
    monkeypatch.setattr(decision, "encode_batch", encoder())
    rows = dataset(200)
    capped = decision.fit(rows, {"epochs": 5, "learning_rate": 0.001}, lambda _: None)[1]
    budgeted = decision.fit(rows, {"max_epochs": 300, "patience": 25, "learning_rates": [0.001, 0.01]}, lambda _: None)[
        1
    ]
    assert min(s["validation_loss"] for s in budgeted["sweep"]) < capped["sweep"][0]["validation_loss"] / 2


def scored(correct, total, **extra):
    return {"correct": correct, "total": total, "accuracy": correct / total, "macro_f1": correct / total, **extra}


def references(majority, words, total, basis="test"):
    return {"majority": {basis: scored(majority, total)}, "words": {basis: scored(words, total)}}


@pytest.mark.parametrize(
    "model,majority,words,total,passed,reason",
    [
        (90, 60, 80, 100, True, "beats_baselines"),
        (80, 60, 80, 100, True, "matches_simple_baseline"),
        (79, 60, 80, 100, False, "below_simple_baseline"),
        (60, 60, 50, 100, False, "not_above_floor"),
        (55, 60, 50, 100, False, "not_above_floor"),
        # Ahead of the floor, but by less than the sampling error at this size.
        (63, 57, 58, 120, False, "not_above_floor"),
        (630, 570, 580, 1200, True, "beats_baselines"),
        (17, 10, 12, 17, False, "too_few_cases"),
    ],
)
def test_decision_gate(model, majority, words, total, passed, reason):
    metrics = {"evaluation": scored(model, total), "baselines": references(majority, words, total)}
    verdict = baselines.verdict({"model_type": "decision", "primary_metric": "accuracy"}, metrics)
    assert (verdict["passed"], verdict["reason"]) == (passed, reason)


def test_gate_uses_the_pooled_cross_validation_when_the_holdout_is_small():
    metrics = {
        "evaluation": scored(17, 17, cv=scored(150, 170)),
        "baselines": {
            "majority": {"test": scored(10, 17), "cv": scored(100, 170)},
            "words": {"test": scored(9, 17), "cv": scored(160, 170)},
        },
    }
    verdict = baselines.verdict({"model_type": "decision"}, metrics)
    # A perfect score on 17 cases does not outvote losing to the simple model on 170.
    assert verdict["basis"] == "cv" and verdict["total"] == 170
    assert (verdict["passed"], verdict["reason"]) == (False, "below_simple_baseline")


def test_gate_judges_on_the_metric_chosen_for_the_class_balance():
    lazy = {"correct": 95, "total": 100, "accuracy": 0.95, "macro_f1": 0.49}
    useful = {"correct": 93, "total": 100, "accuracy": 0.93, "macro_f1": 0.80}
    metrics = {"evaluation": useful, "baselines": {"majority": {"test": lazy}, "words": {"test": lazy}}}
    assert baselines.verdict({"model_type": "decision", "primary_metric": "macro_f1"}, metrics)["passed"]
    assert not baselines.verdict({"model_type": "decision", "primary_metric": "accuracy"}, metrics)["passed"]


@pytest.mark.parametrize(
    "metrics,passed,reason",
    [
        ({}, False, "not_evaluated"),
        ({"evaluation": {"correct": 1, "total": 1}}, False, "not_evaluated"),
        ({"evaluation": {"correct": 1, "total": 4, "base": {"correct": 4, "total": 4}}}, False, "too_few_cases"),
        ({"evaluation": {"correct": 20, "total": 40, "base": {"correct": 30, "total": 40}}}, False, "not_above_floor"),
        ({"evaluation": {"correct": 35, "total": 40, "base": {"correct": 30, "total": 40}}}, False, "not_above_floor"),
        ({"evaluation": {"correct": 39, "total": 40, "base": {"correct": 30, "total": 40}}}, True, "beats_baselines"),
    ],
)
def test_adapter_gate_compares_with_its_untuned_base(metrics, passed, reason):
    verdict = baselines.verdict({"model_type": "generative"}, metrics)
    assert (verdict["passed"], verdict["reason"]) == (passed, reason)


def test_in_app_scoring_takes_precedence_over_the_training_container():
    metrics = {
        "evaluation": {"correct": 40, "total": 40, "base": {"correct": 10, "total": 40}},
        "evaluation_bow": {"correct": 5, "total": 40, "base": {"correct": 10, "total": 40}},
    }
    assert not baselines.verdict({"model_type": "generative"}, metrics)["passed"]


def test_only_text_replies_without_tool_history_are_replayed():
    from app.services.model_training.evaluation import case, normalized

    user, answer = {"role": "user", "content": "Q"}, {"role": "assistant", "content": "A"}
    assert case([user, answer]) == ([user], "A")
    assert case([{"role": "system", "content": "S"}, user, answer])[1] == "A"
    call = {"role": "assistant", "content": "", "tool_calls": [{"id": "1"}]}
    assert case([user, call, {"role": "tool", "content": "rows"}, answer]) is None
    assert case([user, call]) is None
    assert case([user, {**answer, "train": False}]) is None
    assert normalized("  Needs   REVIEW\n") == normalized("needs review")


def test_head_budget_fields_belong_to_decision_models_only():
    base = {"name": "t", "step_id": "s", "input_columns": ["x"], "target_column": "y"}
    assert PrepareDataset(**base, model_type="decision", engine="words", max_epochs=500).engine == "words"
    for extra in ({"engine": "words"}, {"max_epochs": 10}, {"learning_rates": [0.01]}):
        with pytest.raises(ValueError):
            PrepareDataset(**base, **extra)
    with pytest.raises(ValueError):
        PrepareDataset(**base, model_type="decision", learning_rates=[5.0])
