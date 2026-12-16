"""llm.decide's question specs and value identity (app/ai/code_execution/sandbox_llm.py).

Contract: a question normalizes to the same form (and cache hash) whether it
came from llm.decide or from classify/filter/score, so they share answers; a
DataFrame row's identity ignores column order and missing cells; question
names map to q0..qn on the wire, never the code's own names.
"""
from __future__ import annotations

import pytest

from app.ai.code_execution import sandbox_llm as s


def test_decide_and_single_question_ops_share_the_same_question_hash():
    qs = s.validate_questions_spec({
        "topic": {"type": "choice", "q": "What is it about?", "choices": ["billing", "shipping"]},
        "refund": {"type": "predicate", "q": "Asks for a refund?", "threshold": 0.7},
        "urgency": {"type": "score", "q": "How urgent?", "low": 1, "high": 5},
    })
    classify = s.op_question("classify", s.validate_spec(
        "classify", {"labels": ["billing", "shipping"], "instructions": "What is it about?"}))
    filt = s.op_question("filter", s.validate_spec("filter", {"condition": "Asks for a refund?"}))
    score = s.op_question("score", s.validate_spec("score", {"criterion": "How urgent?", "low": 1, "high": 5}))
    assert s.question_hash(qs["topic"]) == s.question_hash(classify)
    # The threshold is applied in the sandbox, so it does not split the cache.
    assert s.question_hash(qs["refund"]) == s.question_hash(filt)
    assert s.question_hash(qs["urgency"]) == s.question_hash(score)
    # A different question is a different answer.
    assert s.question_hash(qs["topic"]) != s.question_hash(s.op_question("classify", s.validate_spec(
        "classify", {"labels": ["billing", "shipping", "other"], "instructions": "What is it about?"})))


def test_row_identity_ignores_column_order_and_missing_cells():
    a = s.normalize_value({"text": "late", "amount": 3.5, "note": None, "x": float("nan")})
    b = s.normalize_value({"amount": 3.5, "text": "late"})
    assert a == {"text": "late", "amount": 3.5}
    assert s.value_key(a) == s.value_key(b)
    # A string and a one-column row are different values.
    assert s.value_key(s.normalize_value("late")) != s.value_key(s.normalize_value({"text": "late"}))
    assert s.normalize_value({"a": None}) is None


def test_long_cells_and_wide_rows_are_bounded():
    row = s.normalize_value({f"c{i}": "x" * 10_000 for i in range(300)})
    assert len(row) == s.MAX_ROW_COLUMNS
    assert all(len(v) == s.MAX_VALUE_CHARS for v in row.values())


def test_wire_questions_use_positional_names():
    nq = s.validate_questions_spec({"secret_column_name": {"type": "predicate", "q": "?"}})
    wire = s.decision_wire_question("q0", nq["secret_column_name"])
    assert wire["name"] == "q0" and "secret_column_name" not in str(wire)
    task = s.chat_questions_task([("q0", nq["secret_column_name"])])
    assert '"q0"' in task and "secret_column_name" not in task


@pytest.mark.parametrize("raw,needle", [
    (None, "must be a dict"),
    ({}, "must be a dict"),
    ({"index": {"type": "predicate", "q": "?"}}, "identifier"),
    ({"a b": {"type": "predicate", "q": "?"}}, "identifier"),
    ({"a": "is it?"}, "must be a dict"),
    ({"a": {"type": "predicate"}}, "'q'"),
    ({"a": {"type": "score", "q": "?", "low": 5, "high": 1}}, "high"),
    ({"a": {"type": "predicate", "q": "?", "threshold": "high"}}, "threshold"),
])
def test_bad_question_specs_say_what_to_fix(raw, needle):
    with pytest.raises(s.SandboxLLMError) as ei:
        s.validate_questions_spec(raw)
    assert needle in str(ei.value)


def test_decision_answers_map_to_label_probability_and_level():
    qs = s.validate_questions_spec({
        "t": {"type": "choice", "q": "?", "choices": ["a", "b"]},
        "p": {"type": "predicate", "q": "?"},
        "u": {"type": "score", "q": "?", "low": 1, "high": 3},
    })
    t = s.question_decision_answer(qs["t"], {"type": "choice", "choice": "b", "confidence": 0.8,
                                             "probabilities": [{"value": "a", "probability": 0.2},
                                                               {"value": "b", "probability": 0.8}]})
    assert t["a"] == "b" and t["p"] == 0.8 and t["probs"] == {"a": 0.2, "b": 0.8}
    assert s.question_decision_answer(qs["t"], {"type": "choice", "choice": "zzz"}) is None
    assert s.question_decision_answer(qs["p"], {"type": "predicate", "probability": 0.3}) == {"a": False, "p": 0.3}
    u = s.question_decision_answer(qs["u"], {"type": "score", "probabilities": [
        {"value": 0, "probability": 0.1}, {"value": 2, "probability": 0.7}, {"value": 1, "probability": 0.2}]})
    assert u["a"] == 3.0 and u["p"] == 0.7
    assert s.question_decision_answer(qs["p"], {"type": "refusal"}) is None
