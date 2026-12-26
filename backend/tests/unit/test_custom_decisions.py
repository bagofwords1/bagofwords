"""The rules a run follows for custom decisions (app/ai/custom_decisions.py):
which ones it asks, what counts as a yes, and what a yes does."""
import pytest

from app.ai import custom_decisions as cd, prehook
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
        ("", False, False): ["a", "c"], ("", False, True): ["b"], ("", True, False): ["d"]}
    # Before the first step there is no result yet, so nobody reads one.
    assert all(key[1] is False for key in cd.groups(ds, 0))


def test_a_decision_with_its_own_model_is_asked_apart_from_the_rest():
    ds = [_d("a"), _d("b", answered_by="m2"), _d("c"), _d("d", answered_by="m1")]
    got = {k[0]: [d.id for _, d in v] for k, v in cd.groups(ds, 0, default_model="m1").items()}
    # "d" names the default model itself, so it rides with the others.
    assert got == {"m1": ["a", "c", "d"], "m2": ["b"]}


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


# ── what a person sees by default ────────────────────────────────────────

@pytest.mark.parametrize("action,shown", [
    (cd.ACTION_BLOCK, False), (cd.ACTION_RECORD, False), (cd.ACTION_TELL, True),
    (cd.ACTION_USE_MODEL, True), (cd.ACTION_ADD_AGENT, True), (cd.ACTION_START_FRESH, True),
])
def test_a_block_and_a_record_stay_out_of_the_conversation_by_default(action, shown):
    assert cd.default_show(action) is shown


def test_a_harness_change_takes_the_new_actions_default_visibility_and_drops_the_target():
    org = [_d("x", action=cd.ACTION_USE_MODEL, target_id="m1", show=True)]
    got = cd.resolve(org, [], {"x": "block"})[0]
    assert (got.action, got.target_id, got.show) == (cd.ACTION_BLOCK, "", False)


@pytest.mark.parametrize("change", [cd.ACTION_USE_MODEL, cd.ACTION_ADD_AGENT, cd.ACTION_START_FRESH])
def test_a_harness_cannot_switch_a_decision_to_an_action_that_needs_more_than_a_name(change):
    got = cd.resolve([_d("x", action=cd.ACTION_RECORD)], [], {"x": change})[0]
    assert got.action == cd.ACTION_RECORD


# ── the actions that change the run ──────────────────────────────────────

def test_the_first_matching_decision_names_the_model():
    ds = [_d("no", action=cd.ACTION_USE_MODEL, target_id="m0"), _d("a", action=cd.ACTION_USE_MODEL, target_id="m1"),
          _d("b", action=cd.ACTION_USE_MODEL, target_id="m2")]
    res = cd.outcomes(ds, {"custom_0": _yes(0.1), "custom_1": _yes(0.99), "custom_2": _yes(0.99)})
    assert cd.model_switch(res).decision.target_id == "m1"
    assert cd.model_switch(cd.outcomes(ds, {})) is None


def test_every_matching_agent_decision_adds_its_agent():
    ds = [_d("a", action=cd.ACTION_ADD_AGENT, target_id="ds1"), _d("b", action=cd.ACTION_ADD_AGENT, target_id="ds2"),
          _d("c", action=cd.ACTION_ADD_AGENT, target_id="ds3"), _d("d", action=cd.ACTION_TELL)]
    res = cd.outcomes(ds, {f"custom_{i}": _yes(p) for i, p in enumerate([0.99, 0.2, 0.99, 0.99])})
    assert [o.decision.target_id for o in cd.agents_to_add(res)] == ["ds1", "ds3"]


def test_an_action_without_its_target_does_nothing():
    ds = [_d("m", action=cd.ACTION_USE_MODEL), _d("a", action=cd.ACTION_ADD_AGENT)]
    res = cd.outcomes(ds, {"custom_0": _yes(1.0), "custom_1": _yes(1.0)})
    assert cd.model_switch(res) is None and cd.agents_to_add(res) == []


def test_starting_fresh_needs_a_yes():
    d = _d(action=cd.ACTION_START_FRESH)
    assert cd.starts_fresh(cd.outcomes([d], {"custom_0": _yes(0.99)})) is not None
    assert cd.starts_fresh(cd.outcomes([d], {"custom_0": _yes(0.3)})) is None


def test_the_record_says_what_each_action_did_and_who_answered():
    d = _d("m", action=cd.ACTION_USE_MODEL, target_id="m1", show=True)
    res = cd.outcomes([d], {"custom_0": _yes(0.99)})
    out = cd.to_json(res, None, {"m": {"applied": False, "target": "Big", "reason": "the user chose the model"}},
                     {"m": cd.Answerer("Jev", "decision")})
    chk = out["checks"][0]
    assert (chk["applied"], chk["target"], chk["reason"], chk["answered_by"], chk["show"]) == (
        False, "Big", "the user chose the model", "Jev", True)


def test_the_record_names_every_model_that_answered_and_why_it_stood_in():
    ds = [_d("a"), _d("b"), _d("c"), _d("lost")]
    res = cd.outcomes(ds, {f"custom_{n}": _yes(0.9) for n in range(3)})
    chat = cd.Answerer("Haiku", "chat", cd.FALLBACK_NO_DECISION_MODEL)
    out = cd.to_json(res, None, None, {"a": cd.Answerer("Jev", "decision"), "b": chat, "c": chat})
    assert out["answerers"] == [{"name": "Jev", "kind": "decision", "fallback": None},
                                {"name": "Haiku", "kind": "chat", "fallback": cd.FALLBACK_NO_DECISION_MODEL}]
    assert out["decision_model"] == "Jev, Haiku"
    by_id = {c["id"]: c for c in out["checks"]}
    assert (by_id["a"]["answered_by"], by_id["a"]["answered_by_kind"]) == ("Jev", "decision")
    assert by_id["b"]["answered_by_fallback"] == cd.FALLBACK_NO_DECISION_MODEL
    # A check whose call failed was answered by nobody.
    assert by_id["lost"]["answered_by"] is None and by_id["lost"]["probability"] is None


# ── a chat model answering ───────────────────────────────────────────────

def test_a_chat_model_is_asked_every_check_by_name():
    qs = [cd.question(0, _d(question="Is it fraud?")), cd.question(3, _d(question="Is it spam?"))]
    prompt = cd.chat_prompt("User request:\nhello", qs)
    assert "User request:\nhello" in prompt and "Is it fraud?" in prompt and "Is it spam?" in prompt
    assert '"custom_0"' in prompt and '"custom_3"' in prompt


@pytest.mark.parametrize("text,expected", [
    ('{"custom_0": 0.9, "custom_1": 0.1}', {"custom_0": 0.9, "custom_1": 0.1}),
    ('Sure:\n```json\n{"custom_0": 1, "custom_1": 0}\n```', {"custom_0": 1.0, "custom_1": 0.0}),
    ('{"custom_0": true, "custom_1": "no"}', {"custom_0": 1.0, "custom_1": 0.0}),
    ('{"custom_0": 7, "custom_1": -2}', {"custom_0": 1.0, "custom_1": 0.0}),
    ('{"custom_0": "maybe", "custom_1": 0.4}', {"custom_1": 0.4}),
    ('{"custom_0": 0.8}', {"custom_0": 0.8}),
])
def test_a_chat_models_reply_becomes_probabilities(text, expected):
    qs = [cd.question(0, _d()), cd.question(1, _d())]
    got = cd.parse_chat_answers(text, qs)
    assert {k: v["probability"] for k, v in got.items()} == expected
    assert all(v["type"] == "predicate" for v in got.values())


@pytest.mark.parametrize("text", ["", "I cannot answer that.", "{not json}", "[0.9, 0.1]", '"yes"'])
def test_an_unreadable_reply_answers_nothing_so_nothing_matches(text):
    d = _d(action=cd.ACTION_BLOCK, sensitivity=cd.SENSITIVITY_HIGH)
    answers = cd.parse_chat_answers(text, [cd.question(0, d)])
    assert answers == {} and cd.blocking(cd.outcomes([d], answers)) is None


# ── cleaning results out of the context ──────────────────────────────────

def _result(key, tool="create_data", digest="step_id: s", recoverable=True):
    return prehook.ResultCandidate(key=key, tool_name=tool, title=key, tokens=5000, recoverable=recoverable,
                                   kind=prehook.result_kind(tool, digest))


@pytest.mark.parametrize("tool,digest,kind", [
    ("create_data", "step_id: 1", "tables"), ("execute_mcp", "query_id: 1", "tables"),
    ("read_file", "", "files"), ("execute_mcp", "file_id: 1", "files"),
    ("search_files", "", "searches"), ("web_fetch", "", "searches"), ("describe_tables", "", "searches"),
    ("execute_mcp", "", "other"),
])
def test_what_sort_of_result_a_tool_returns(tool, digest, kind):
    assert prehook.result_kind(tool, digest) == kind


def test_a_cleaning_rule_asks_only_about_the_kinds_it_covers():
    results = [_result("table"), _result("file", "read_file", ""), _result("mcp", "execute_mcp", "")]
    rules = [_d("files", action=cd.ACTION_CLEAN_CONTEXT, clean_kinds=("files",)),
             _d("all", action=cd.ACTION_CLEAN_CONTEXT), _d("tell", action=cd.ACTION_TELL),
             _d("nothing", action=cd.ACTION_CLEAN_CONTEXT, clean_kinds=("instructions",))]
    got = {k: [c.key for c in v] for k, v in cd.clean_targets(rules, results).items()}
    assert got == {"files": ["file"], "all": ["table", "file", "mcp"]}


def test_a_long_run_asks_about_its_newest_results():
    results = [_result(str(i)) for i in range(cd.MAX_CLEAN_TARGETS + 3)]
    [asked] = cd.clean_targets([_d("a", action=cd.ACTION_CLEAN_CONTEXT)], results).values()
    assert [c.key for c in asked] == [str(i) for i in range(3, cd.MAX_CLEAN_TARGETS + 3)]


@pytest.mark.parametrize("about_all,about_this,recoverable,gone", [
    (0.9, 0.5, True, True),     # the request asks for it, and it covers this one
    (0.9, 0.2, True, False),    # ...but not this one
    (0.3, 0.5, True, False),    # nobody asked
    (0.3, 0.8, True, True),     # the rule is about the result itself
    (0.9, 0.5, False, False),   # nothing could bring it back: only a sure answer
    (0.9, 0.8, False, True),
    (None, None, True, False),  # no answer is never a yes
])
def test_when_a_rule_takes_a_result_out(about_all, about_this, recoverable, gone):
    d = _d("a", action=cd.ACTION_CLEAN_CONTEXT, sensitivity="medium")
    targets = [_result("r", recoverable=recoverable)]
    answers = {k: _yes(p) for k, p in (("custom_0", about_all), ("custom_0_r0", about_this)) if p is not None}
    assert bool(cd.cleaned(0, d, targets, answers)) is gone


def test_a_rule_that_held_for_one_result_counts_as_matched():
    rules = [_d("a", action=cd.ACTION_CLEAN_CONTEXT), _d("b", action=cd.ACTION_TELL)]
    got = cd.outcomes(rules, {"custom_0": _yes(0.1), "custom_0_r0": _yes(0.9), "custom_1": _yes(0.1)})
    assert [o.yes for o in got] == [True, False]


def test_all_kinds_are_stored_as_everything_and_other_actions_store_none():
    assert cd.stored_kinds(cd.ACTION_CLEAN_CONTEXT, ["files", "tables"]) == ["tables", "files"]
    for action, kinds in ((cd.ACTION_CLEAN_CONTEXT, prehook.KINDS), (cd.ACTION_CLEAN_CONTEXT, []),
                          (cd.ACTION_TELL, ["files"])):
        assert cd.stored_kinds(action, kinds) is None
