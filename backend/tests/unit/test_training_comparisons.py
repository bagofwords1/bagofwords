import pytest
from pydantic import ValidationError

from app.ai.tools.implementations.model_training import RunAction
from app.services.model_training.schema import PrepareDataset


def test_opt_in_only_for_decision_tasks():
    spec = {"name": "Sample", "step_id": "s", "input_columns": ["x"], "target_column": "label"}
    assert not PrepareDataset(**spec, model_type="decision").compare_models
    assert PrepareDataset(**spec, model_type="decision", compare_models=["m"]).compare_models == ["m"]
    with pytest.raises(ValidationError):
        PrepareDataset(**spec, compare_models=["m"])


def test_comparison_can_be_added_after_training_without_retraining():
    args = {"run_id": "run", "action": "compare"}
    assert RunAction(**args, compare_models=["m"]).compare_models == ["m"]
    with pytest.raises(ValidationError):
        RunAction(**args)
    with pytest.raises(ValidationError):
        RunAction(run_id="run", action="deploy", compare_models=["m"])


def test_omissions_are_misses_and_coverage_is_reported_separately():
    from app.services.model_training.comparisons import score

    result = score(["yes", "yes", "no"], ["no", "no", "no"], ["yes", None, "no"])
    assert result["answered"] == result["correct"] == 2
    assert result["total"] == 3
    assert result["disagreements"] == 1
    assert result["macro_f1"] == pytest.approx(5 / 6)


def test_cached_results_must_match_model_version_and_incomplete_runs_can_retry():
    from app.services.model_training.comparisons import queue

    cached = {"id": "model", "fingerprint": "original", "status": "complete"}
    metrics = {"comparisons": {"model": cached}}
    assert not queue(metrics, [cached])[1]
    changed = {**cached, "fingerprint": "new"}
    updated, tasks = queue(metrics, [changed])
    assert len(tasks) == 1
    assert updated["comparisons"]["model"]["fingerprint"] == "new"
    assert len(queue({"comparisons": {"model": {**cached, "status": "failed"}}}, [cached])[1]) == 1
