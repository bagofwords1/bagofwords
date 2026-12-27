import numpy as np
import pytest

from app.services.model_training import decision
from app.services.model_training.schema import PrepareDataset
from app.services.model_training.steps import from_rows


def test_distilled_head_learns_and_rejects_incompatible_questions(monkeypatch):
    # The transformer is the only external boundary in this loop.
    def encoder(records):
        return np.array([[r["x"], 1 - r["x"]] for r in records], dtype=np.float32), len(records)

    monkeypatch.setattr(decision, "encode_batch", encoder)
    rows = [
        {"inputs": {"x": i % 2}, "label": str(i % 2), "split": part}
        for part in ("train", "validation", "test")
        for i in range(10)
    ]
    progress = []
    head, evaluation = decision.fit(rows, {"epochs": 3, "learning_rate": 0.001}, progress.append)
    assert progress[-1]["curve"][-1]["validation_loss"] < progress[-1]["curve"][0]["validation_loss"]
    assert evaluation["correct"] > evaluation["base"]["correct"]
    assert head["revision"] and head["classes"] == ["0", "1"]
    assert np.allclose(decision.probabilities(head, [{"x": 1}]).sum(1), 1)
    with pytest.raises(ValueError):
        decision.validate_call(
            head,
            {"input_columns": ["x"], "question": "Category"},
            {"type": "choice", "q": "Other", "choices": [["0", None], ["1", None]]},
            [{"x": 1}],
        )


def test_decision_duplicates_cannot_cross_splits():
    rows = [{"x": i, "y": i % 2, "report_id": str(i)} for i in range(30)]
    spec = PrepareDataset(name="test", step_id="s", model_type="decision", input_columns=["x"], target_column="y")
    examples = from_rows(rows + [dict(row, report_id="other") for row in rows], spec)
    assert len(examples) == len(rows)
    with pytest.raises(ValueError):
        from_rows(rows + [{"x": 1, "y": 0}], spec)


def test_hold_out_complete_reports_and_keep_missing_comparisons_unscored():
    rows = [
        {"prompt": str(i), "target": i % 2, "report_id": str(i // 3), "teacher": None if i % 2 else 0}
        for i in range(60)
    ]
    spec = PrepareDataset(
        name="test",
        step_id="s",
        model_type="decision",
        input_columns=["prompt"],
        target_column="target",
        teacher_column="teacher",
        label_source="outcome",
    )
    examples = from_rows(rows, spec)
    assert {row["split"] for row in examples} == {"train", "test", "validation"}
    assert len({(row["group"], row["split"]) for row in examples}) == 20
    assert sum("teacher" in row for row in examples) == 30
    assert all(set(row["inputs"]) == {"prompt"} for row in examples)


@pytest.mark.asyncio
async def test_score_head_returns_the_original_numeric_range(monkeypatch):
    from types import SimpleNamespace

    from app.services.model_training import registry

    values = [{"text": "sample"}]
    head = {"classes": ["3", "4", "5"]}
    question = {"q": "Priority", "type": "score", "low": 3, "high": 5}
    decision.validate_call(head, {"question": "Priority", "input_columns": ["text"]}, question, values)
    monkeypatch.setattr(decision, "probabilities", lambda *_: np.array([[0.1, 0.7, 0.2]]))
    progress = SimpleNamespace(requests=0, advance=lambda: None)
    answers = []
    await registry.score(head, {"priority": question}, values, [0], lambda i, n, a: answers.append(a), progress)
    assert answers == [{"a": 4, "p": 0.7, "probs": {"3": 0.1, "4": 0.7, "5": 0.2}}]


@pytest.mark.asyncio
async def test_trying_a_classifier_uses_the_types_it_was_trained_on(monkeypatch):
    from types import SimpleNamespace

    from app.services.model_training import data

    seen = []

    def encoder(records):
        seen.extend(records)
        return np.array([[r["amount"], 1 - r["amount"]] for r in records], dtype=np.float32), len(records)

    monkeypatch.setattr(decision, "encode_batch", encoder)
    rows = [
        {"inputs": {"amount": i % 2, "note": str(i)}, "label": "high" if i % 2 else "low", "split": part}
        for part in ("train", "validation", "test")
        for i in range(10)
    ]
    head, _ = decision.fit(rows, {"epochs": 3, "learning_rate": 0.01}, lambda _: None)
    recipe = {"model_type": "decision", "input_columns": ["amount", "note"]}
    run = SimpleNamespace(recipe=recipe, decision_head=head, dataset=rows)
    answer = await data.classify(run, {"amount": "1", "note": "5"})
    assert seen[-1] == {"amount": 1, "note": "5"}
    assert answer["label"] == "high" and answer["scores"][0]["probability"] > 0.5
    for wrong in ({"amount": "many", "note": ""}, {"amount": "1"}):
        with pytest.raises(ValueError):
            await data.classify(run, wrong)
