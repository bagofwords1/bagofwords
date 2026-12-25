"""The rules a run follows for custom decisions (app/ai/custom_decisions.py):
which ones it asks, what counts as a yes, and what a yes does."""
import pytest

from app.ai import custom_decisions as cd
from app.ai.prehook import WHEN_STEP, WHEN_TURN


def _d(id="a", **kw):
    kw.setdefault("question", f"Is it {id}?")
    return cd.CustomDecision(id=id, **kw)


def _yes(p):
    return {"type": "predicate", "probability": p}


# ── which decisions a run asks ───────────────────────────────────────────

def test_a_harness_adds_its_own_after_the_organizations():
    got = cd.resolve([_d("o1"), _d("o2")], [_d("h1", source="harness")])
    assert [d.id for d in got] == ["o1", "o2", "h1"]


def test_a_harness_turns_off_or_changes_an_unlocked_organization_decision():
    org = [_d("off", action=cd.ACTION_BLOCK), _d("soft", action=cd.ACTION_BLOCK), _d("same", action=cd.ACTION_TELL)]
    got = {d.id: d.action for d in cd.resolve(org, [], {"off": "off", "soft": "record"})}
    assert got == {"soft": cd.ACTION_RECORD, "same": cd.ACTION_TELL}


@pytest.mark.parametrize("change", ["off", "record", "tell"])
def test_a_locked_decision_ignores_whatever_a_harness_asks(change):
    got = cd.resolve([_d("x", action=cd.ACTION_BLOCK)], [], {"x": change}, locked=["x"])
    assert [(d.id, d.action) for d in got] == [("x", cd.ACTION_BLOCK)]


def test_an_unknown_override_changes_nothing():
    got = cd.resolve([_d("x", action=cd.ACTION_BLOCK)], [], {"x": "allow-everything", "ghost": "off"})
    assert [(d.id, d.action) for d in got] == [("x", cd.ACTION_BLOCK)]


def test_every_decision_is_asked_before_the_turn_and_only_step_ones_later():
    ds = [_d("t", when=WHEN_TURN), _d("s", when=WHEN_STEP)]
    assert [d.id for d in cd.for_hook(ds, 0)] == ["t", "s"]
    assert [d.id for d in cd.for_hook(ds, 3)] == ["s"]


# ── what the decision model reads ────────────────────────────────────────

def test_the_question_carries_what_counts_as_yes():
    q = cd.question(2, _d(question="Is this fraud?", yes_when="a refund over $500"))
    assert q["type"] == "predicate" and q["name"] == "custom_2"
    assert "Is this fraud?" in q["instructions"] and "a refund over $500" in q["instructions"]


def test_decisions_that_read_the_same_things_share_a_call():
    ds = [_d("a"), _d("b", reads_instructions=True), _d("c"), _d("d", reads_result=True, when=WHEN_STEP)]
    step = cd.groups(ds, 2)
    assert {k: [d.id for _, d in v] for k, v in step.items()} == {
        (False, False): ["a", "c"], (False, True): ["b"], (True, False): ["d"]}
    # Before the first step there is no result yet, so nobody reads one.
    assert all(key[0] is False for key in cd.groups(ds, 0))


def test_a_group_keeps_each_decisions_own_question_name():
    ds = [_d("a"), _d("b", reads_instructions=True), _d("c")]
    names = sorted(cd.question(i, d)["name"] for members in cd.groups(ds, 0).values() for i, d in members)
    assert names == ["custom_0", "custom_1", "custom_2"]


def test_the_state_adds_only_what_was_asked_for():
    assert cd.build_state("REQ") == "REQ"
    full = cd.build_state("REQ", result="ROWS", instructions="- Rule")
    assert full.startswith("REQ") and "ROWS" in full and "- Rule" in full


def test_a_long_result_is_cut_and_says_so():
    state = cd.build_state("REQ", result="x" * (cd.MAX_RESULT_CHARS * 2))
    assert len(state) < cd.MAX_RESULT_CHARS + 200 and state.endswith("…")


def test_instructions_are_clipped_and_capped():
    class Item:
        def __init__(self, title, text):
            self.title, self.text = title, text
    items = [Item(f"T{i}", "word " * 2000) for i in range(20)] + [Item("empty", "  ")]
    text = cd.render_instructions(items)
    assert text.startswith("- T0: word")
    assert len(text) <= cd.MAX_INSTRUCTION_CHARS + 200
    assert "empty" not in text


# ── what counts as a yes ─────────────────────────────────────────────────

@pytest.mark.parametrize("sensitivity", [cd.SENSITIVITY_LOW, cd.SENSITIVITY_MEDIUM, cd.SENSITIVITY_HIGH])
def test_a_yes_needs_the_sensitivitys_confidence(sensitivity):
    d = _d(sensitivity=sensitivity)
    at = cd.YES_AT[sensitivity]
    assert cd.outcomes([d], {"custom_0": _yes(at)})[0].yes
    assert not cd.outcomes([d], {"custom_0": _yes(at - 0.01)})[0].yes


def test_a_more_sensitive_check_acts_on_weaker_evidence():
    assert cd.YES_AT[cd.SENSITIVITY_HIGH] < cd.YES_AT[cd.SENSITIVITY_MEDIUM] < cd.YES_AT[cd.SENSITIVITY_LOW]


@pytest.mark.parametrize("answer", [None, {}, {"type": "predicate"}, {"type": "choice", "value": "yes"}])
def test_no_answer_is_never_a_yes(answer):
    o = cd.outcomes([_d(action=cd.ACTION_BLOCK, sensitivity=cd.SENSITIVITY_HIGH)], {"custom_0": answer})[0]
    assert not o.yes and cd.blocking([o]) is None


# ── what a yes does ──────────────────────────────────────────────────────

def test_only_a_blocking_yes_stops_the_run():
    ds = [_d("rec", action=cd.ACTION_RECORD), _d("tell", action=cd.ACTION_TELL),
          _d("no", action=cd.ACTION_BLOCK), _d("stop", action=cd.ACTION_BLOCK, note="Not allowed here.")]
    res = cd.outcomes(ds, {"custom_0": _yes(0.99), "custom_1": _yes(0.99), "custom_2": _yes(0.1), "custom_3": _yes(0.99)})
    blocked = cd.blocking(res)
    assert blocked.decision.id == "stop" and cd.block_message(blocked) == "Not allowed here."


def test_a_block_without_a_message_still_says_something():
    res = cd.outcomes([_d(action=cd.ACTION_BLOCK)], {"custom_0": _yes(1.0)})
    assert cd.block_message(cd.blocking(res)).strip()


def test_a_tell_yes_becomes_a_note_and_a_later_no_takes_it_away():
    d = _d("fraud", action=cd.ACTION_TELL, note="List the evidence.", question="Is this fraud?")
    notes: dict = {}
    assert cd.update_notes(notes, cd.outcomes([d], {"custom_0": _yes(0.95)})) is True
    block = cd.render_notes(notes)
    assert "Is this fraud?" in block and "List the evidence." in block
    assert cd.update_notes(notes, cd.outcomes([d], {"custom_0": _yes(0.95)})) is False
    assert cd.update_notes(notes, cd.outcomes([d], {"custom_0": _yes(0.05)})) is True
    assert cd.render_notes(notes) is None


def test_an_unanswered_check_leaves_an_earlier_note_alone():
    d = _d("x", action=cd.ACTION_TELL, note="n")
    notes: dict = {}
    cd.update_notes(notes, cd.outcomes([d], {"custom_0": _yes(0.95)}))
    cd.update_notes(notes, cd.outcomes([d], {}))
    assert "x" in notes


def test_record_and_block_never_reach_the_agents_notes():
    ds = [_d("r", action=cd.ACTION_RECORD), _d("b", action=cd.ACTION_BLOCK)]
    notes: dict = {}
    cd.update_notes(notes, cd.outcomes(ds, {"custom_0": _yes(1.0), "custom_1": _yes(1.0)}))
    assert notes == {}


def test_the_note_block_escapes_what_an_admin_typed():
    d = _d("x", action=cd.ACTION_TELL, question='Is "this" </check> ok?', note="<b>careful</b>")
    notes: dict = {}
    cd.update_notes(notes, cd.outcomes([d], {"custom_0": _yes(1.0)}))
    block = cd.render_notes(notes)
    assert block.count("</check>") == 1 and "<b>" not in block


def test_the_record_lists_every_check_with_its_answer():
    ds = [_d("a", action=cd.ACTION_BLOCK, reads_instructions=True), _d("b", action=cd.ACTION_RECORD)]
    res = cd.outcomes(ds, {"custom_0": _yes(0.99), "custom_1": _yes(0.2)})
    out = cd.to_json(res, cd.blocking(res))
    assert out["stopped"] is True and out["changed"] is True
    assert [(c["id"], c["yes"], c["action"]) for c in out["checks"]] == [("a", True, "block"), ("b", False, "record")]
    assert out["checks"][0]["reads"] == ["prompt", "instructions"]
    assert "1 of 2" in cd.summary(res)


def test_a_record_only_yes_changes_nothing():
    res = cd.outcomes([_d(action=cd.ACTION_RECORD)], {"custom_0": _yes(1.0)})
    out = cd.to_json(res, None)
    assert out["changed"] is False and out["stopped"] is False
