"""The live judge's rules: what a model's answers become, and what the second
look may change. The full path is in tests/e2e/test_run_judge.py."""
import json

import pytest

from app.ai.agents.judge import checks as C

OK = {"completed": "answered", "grounded": "supported", "followed_instructions": "followed", "right_data": "right",
      "asked_well": "did_not_ask", "missing_context": "no", "quality": "4"}
OWN = C.CustomQuestion(id="q1", question="Is a forecast missing a caveat?", yes_when="", source="organization")


def _chat(**answers):
    asked = C.questions([OWN], has_previous=True)
    given = {**OK, "previous": "none", "custom_0": "no", **answers}
    reply = json.dumps({k: {"answer": v, "confidence": 0.9} for k, v in given.items()})
    return C.read_first(C.parse_chat(f"Here you go:\n```json\n{reply}\n```", asked), [OWN])


def _issues(look):
    return {r.issue for r in look.results if r.issue}


def test_a_clean_answer_has_no_problem():
    look = _chat()
    assert _issues(look) == set()
    assert (look.answered, look.quality) == ("answered", 4)
    assert C.status_of((r.issue, None) for r in look.results) == C.PASSED


@pytest.mark.parametrize("key,answer,issue", [
    ("completed", "unanswered", "not_completed"), ("completed", "partial", "not_completed"),
    ("grounded", "unsupported", "not_grounded"), ("followed_instructions", "ignored", "ignored_instruction"),
    ("right_data", "wrong", "wrong_data"), ("missing_context", "yes", "missing_context"),
    ("custom_0", "yes", "custom"),
])
def test_each_bad_answer_names_its_problem(key, answer, issue):
    look = _chat(**{key: answer})
    assert _issues(look) == {issue}
    assert C.status_of((r.issue, None) for r in look.results) == C.FLAGGED


def test_the_reaction_belongs_to_the_previous_answer():
    look = _chat(previous="corrects")
    assert look.reaction.issue == "user_corrected"
    assert _issues(look) == set()


def test_an_answer_that_was_not_offered_is_left_out_not_guessed():
    look = _chat(grounded="sort of", right_data=None)
    assert {"grounded", "right_data"}.isdisjoint({r.key for r in look.results})
    assert C.parse_chat("I cannot judge this.", C.questions([], False)) == {}


def test_an_own_question_needs_more_certainty_than_a_coin_toss():
    probs = {"custom_0": {"yes": 0.6, "no": 0.4}}
    assert _issues(C.read_first(probs, [OWN])) == set()
    assert _issues(C.read_first({"custom_0": {"yes": 0.95, "no": 0.05}}, [OWN])) == {"custom"}


def test_split_bad_answers_add_up():
    """Neither "partial" nor "unanswered" wins alone; together they do."""
    look = C.read_first({"completed": {"answered": 0.4, "partial": 0.35, "unanswered": 0.25}}, [])
    assert _issues(look) == {"not_completed"} and look.answered != "answered"


def test_a_decision_model_that_only_answers_choices_is_asked_choices():
    asked = [C.as_choice(q) for q in C.questions([OWN], has_previous=False)]
    assert {q["type"] for q in asked} == {"choice"}
    answers = {q["name"]: {"choice": q["choices"][0]["value"], "confidence": 0.9} for q in asked}
    assert C.parse_decision(answers, asked)["custom_0"]["yes"] == 0.9


@pytest.mark.parametrize("outcomes,quality,expected", [
    (["ok"] * 3, 4, set()),
    (["error"] * C.MANY_ERRORS_IN_A_ROW + ["ok"], 4, {C.SIGNAL_MANY_ERRORS}),
    (["error", "ok"] * C.MANY_ERRORS_IN_A_ROW, 4, set()),
    (["ok"] * C.MANY_CALLS, 4, {C.SIGNAL_MANY_CALLS}),
    (["empty"], 4, {C.SIGNAL_NO_ROWS}), (["empty", "ok"], 4, set()),
    ([], C.LOW_QUALITY, {C.SIGNAL_LOW_QUALITY}), ([None], None, set()),
])
def test_warning_signs(outcomes, quality, expected):
    assert set(C.signals(outcomes, quality)) == expected


MATERIAL = "# Steps\nQuery: select sum(total) from invoice\n# Final answer\nRevenue is 10."
FLAG = C.flag_for("grounded", "unsupported")


def _second(*problems, new=(), flags=(FLAG,)):
    return C.read_second(json.dumps({"problems": list(problems), "new": list(new)}), flags, MATERIAL, steps=1)


def test_only_a_quote_from_the_material_is_kept():
    base = {"key": "grounded", "verdict": "confirmed", "why": "x", "cause": "model_mistake"}
    [v] = _second({**base, "quote": "Revenue   is 10.", "step": 1})
    assert (v.quote, v.step) == ("Revenue is 10.", 1)
    [v] = _second({**base, "quote": "Revenue is 99.", "step": 7, "cause": "aliens"})
    assert (v.verdict, v.quote, v.step, v.cause) == ("confirmed", None, None, None)


def test_a_flag_the_second_look_skipped_or_answered_badly_stays_unsure():
    assert [v.verdict for v in _second()] == ["unsure"]
    assert [v.verdict for v in _second({"key": "grounded", "verdict": "maybe"})] == ["unsure"]
    assert C.read_second("no json", [FLAG], MATERIAL, 1) is None


def test_the_second_look_can_add_known_problems_only():
    found = _second({"key": "grounded", "verdict": "rejected"},
                    new=[{"key": "right_data", "why": "x"}, {"key": "made_up", "why": "x"}])
    assert {(v.key, v.verdict, v.new) for v in found} == {
        ("grounded", "rejected", False), ("right_data", "confirmed", True)}


@pytest.mark.parametrize("problems,status", [
    ([], C.PASSED), ([(None, None)], C.PASSED), ([("wrong_data", None)], C.FLAGGED),
    ([("wrong_data", "rejected")], C.UNCONFIRMED), ([("wrong_data", "unsure")], C.UNCONFIRMED),
    ([("wrong_data", "rejected"), ("not_grounded", "confirmed")], C.CONFIRMED),
])
def test_status(problems, status):
    assert C.status_of(problems) == status
