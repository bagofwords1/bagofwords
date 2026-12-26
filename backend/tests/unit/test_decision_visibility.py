"""What a conversation is given of a decision step, and what stays with the
people who write the rules (app/core/decision_visibility.py)."""
import json

import pytest

from app.ai import custom_decisions as cd
from app.core import decision_visibility as dv


def _record(*specs):
    """A custom-decision record: (id, action, probability, show)."""
    ds = [cd.CustomDecision(id=i, question=f"Secret rule {i}?", action=a, show=s) for i, a, _, s in specs]
    res = cd.outcomes(ds, {f"custom_{n}": {"type": "predicate", "probability": p}
                           for n, (_, _, p, _) in enumerate(specs)})
    out = cd.to_json(res, cd.blocking(res), None, {d.id: cd.Answerer("Jev 1.14", "decision") for d in ds})
    return {**out, "decision": "custom", "decision_model": "Jev 1.14", "latency_ms": 120, "hook": "turn"}


def _text(value) -> str:
    return json.dumps(value)


def test_a_blocked_run_shows_the_conversation_nothing_about_the_rule():
    full = _record(("inj", cd.ACTION_BLOCK, 0.97, False), ("other", cd.ACTION_RECORD, 0.4, False))
    public = dv.public_result(full)
    assert public["checks"] == [] and public["changed"] is False and public["stopped"] is False
    assert "Secret rule" not in _text(public)


def test_only_matched_checks_marked_to_show_reach_the_conversation():
    full = _record(("tell", cd.ACTION_TELL, 0.95, True), ("quiet", cd.ACTION_TELL, 0.95, False),
                   ("miss", cd.ACTION_TELL, 0.10, True), ("rec", cd.ACTION_RECORD, 0.99, False))
    public = dv.public_result(full)
    assert [c["question"] for c in public["checks"]] == ["Secret rule tell?"]
    assert public["changed"] is True
    for hidden in ("quiet", "miss", "rec"):
        assert f"Secret rule {hidden}?" not in _text(public)


def test_a_block_someone_chose_to_show_says_it_stopped():
    public = dv.public_result(_record(("b", cd.ACTION_BLOCK, 0.99, True)))
    assert public["stopped"] is True and public["checks"][0]["action"] == "block"


@pytest.mark.parametrize("specs", [
    [("a", cd.ACTION_TELL, 0.95, True)],
    [("a", cd.ACTION_BLOCK, 0.99, True), ("b", cd.ACTION_USE_MODEL, 0.8, True)],
])
def test_no_score_and_no_model_name_ever_reach_the_conversation(specs):
    text = _text(dv.public_result(_record(*specs)))
    for leaked in ("probability", "0.95", "0.99", "yes_at", "Jev", "latency", "answer", "decision_model"):
        assert leaked not in text, leaked


def test_built_in_decisions_lose_their_scores_too():
    full = {
        "decision": "pick_agents", "changed": True, "decision_model": "Jev 1.14", "latency_ms": 90,
        "picked": [{"id": "1", "name": "Sales", "probability": 0.91}],
        "options": [{"value": "Sales", "probability": 0.91}, {"value": "Staff", "probability": 0.2}],
        "threshold": 0.6, "asked": 5,
    }
    public = dv.public_result(full)
    assert public == {"decision": "pick_agents", "changed": True, "picked": [{"id": "1", "name": "Sales"}]}
    trim = {"decision": "trim_context", "changed": True,
            "items": [{"title": "Top customers", "level": "hidden", "probability": 0.05}]}
    assert dv.public_result(trim)["items"] == [{"title": "Top customers", "level": "hidden"}]


def test_the_projection_leaves_the_stored_record_alone():
    full = _record(("a", cd.ACTION_TELL, 0.95, True))
    before = _text(full)
    dv.public_result(full)
    assert _text(full) == before


@pytest.mark.parametrize("value", [None, [], "text", 3])
def test_something_that_is_not_a_record_becomes_empty(value):
    assert dv.public_result(value) == {}


def test_detail_is_hidden_unless_this_request_was_allowed_it():
    assert dv.decision_detail_visible() is False
    dv.set_decision_detail_visible(True)
    try:
        assert dv.decision_detail_visible() is True
    finally:
        dv.set_decision_detail_visible(False)


def test_the_conversation_is_not_told_that_a_cleaning_came_from_a_rule():
    row = {"decision": "trim_context", "changed": True, "summarized": 1,
           "items": [{"tool": "read_file", "title": "Contract", "probability": 0.9, "level": "summary", "by_rule": True}]}
    assert dv.public_result(row)["items"] == [{"tool": "read_file", "title": "Contract", "level": "summary"}]
