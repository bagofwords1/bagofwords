"""Pre-hook decisions (app.ai.prehook): what a decision model is asked before
the planner's first step, and how its answers become choices.

The promise under test: a choice is made only when the model is sure enough,
and anything unreadable, refused or borderline leaves the run as it was.
"""
import pytest

from app.ai import prehook
from app.ai.prehook import AgentCandidate, ResultCandidate, SavedQueryCandidate


def _yes(name, p):
    return {"type": "predicate", "name": name, "probability": p}


def _agents(n):
    return [AgentCandidate(id=f"id-{i}", name=f"Agent {i}", description=f"covers topic {i}") for i in range(n)]


# ── state ────────────────────────────────────────────────────────────────

def test_state_holds_the_request_and_earlier_messages():
    state = prehook.build_state("now by country", ["show revenue by month", "hello"])
    assert "now by country" in state
    assert "show revenue by month" in state
    # The request comes first: it is what every question is about.
    assert state.index("now by country") < state.index("show revenue by month")


def test_state_is_bounded_for_a_very_long_request():
    assert len(prehook.build_state("x" * 50_000)) <= 6000


# ── agents ───────────────────────────────────────────────────────────────

def test_one_question_per_agent_naming_it():
    agents = _agents(3)
    questions = prehook.agent_questions(agents)
    assert len(questions) == len(agents)
    assert len({q["name"] for q in questions}) == len(agents)
    for agent, q in zip(agents, questions):
        assert q["type"] == "predicate"
        assert agent.name in q["instructions"]


@pytest.mark.parametrize("probabilities,expected", [
    ([0.9, 0.1, 0.2], ["id-0"]),
    ([0.1, 0.95, 0.7], ["id-1", "id-2"]),      # most likely first
    ([0.2, 0.3, 0.1], []),                      # sure of none: no focus
])
def test_agents_are_picked_only_when_the_model_is_sure(probabilities, expected):
    agents = _agents(len(probabilities))
    answers = {f"agent_{i}": _yes(f"agent_{i}", p) for i, p in enumerate(probabilities)}
    picked, scored = prehook.select_agents(agents, answers)
    assert [c.id for c, _ in picked] == expected
    assert len(scored) == len(agents)


def test_picking_every_agent_is_no_pick():
    """Focusing all of them narrows nothing, so the run is left alone."""
    agents = _agents(3)
    answers = {f"agent_{i}": _yes(f"agent_{i}", 0.9) for i in range(3)}
    picked, _ = prehook.select_agents(agents, answers)
    assert picked == []


def test_no_more_agents_are_focused_than_the_cap():
    agents = _agents(prehook.MAX_FOCUSED_AGENTS + 4)
    # All but one are wanted: more than the cap, fewer than all.
    answers = {f"agent_{i}": _yes(f"agent_{i}", 0.9 - i * 0.01) for i in range(len(agents) - 1)}
    picked, _ = prehook.select_agents(agents, answers)
    assert len(picked) == prehook.MAX_FOCUSED_AGENTS
    probs = [p for _, p in picked]
    assert probs == sorted(probs, reverse=True)


@pytest.mark.parametrize("answer", [
    None,
    {"type": "refusal", "name": "agent_0"},
    {"type": "predicate", "name": "agent_0", "probability": None},
    {"type": "predicate", "name": "agent_0", "probability": "not a number"},
])
def test_an_unreadable_agent_answer_picks_nothing(answer):
    agents = _agents(2)
    answers = {"agent_0": answer} if answer is not None else {}
    picked, scored = prehook.select_agents(agents, answers)
    assert picked == []
    assert all(p is None for _, p in scored)


# ── context ──────────────────────────────────────────────────────────────

def _results(n):
    return [ResultCandidate(key=f"call-{i}", tool_name="create_data", title=f"result {i}", tokens=900) for i in range(n)]


def test_an_earlier_result_is_kept_summarized_or_hidden_by_how_likely_it_is_needed():
    results = _results(3)
    answers = {
        "ctx_0": _yes("ctx_0", prehook.CONTEXT_KEEP_AT + 0.2),
        "ctx_1": _yes("ctx_1", (prehook.CONTEXT_KEEP_AT + prehook.CONTEXT_HIDE_AT) / 2),
        "ctx_2": _yes("ctx_2", prehook.CONTEXT_HIDE_AT / 2),
    }
    levels = [level for _, _, level in prehook.classify_results(results, answers)]
    assert levels == [prehook.LEVEL_FULL, prehook.LEVEL_SUMMARY, prehook.LEVEL_HIDDEN]


def test_an_unanswered_context_question_keeps_the_result_in_full():
    """Hiding is the risky direction: with no answer, nothing is hidden."""
    results = _results(2)
    classified = prehook.classify_results(results, {"ctx_0": {"type": "refusal", "name": "ctx_0"}})
    assert [level for _, _, level in classified] == [prehook.LEVEL_FULL, prehook.LEVEL_FULL]


def test_thresholds_are_ordered_so_a_result_has_exactly_one_level():
    assert 0 < prehook.CONTEXT_HIDE_AT < prehook.CONTEXT_KEEP_AT < 1
    for p in (0.0, prehook.CONTEXT_HIDE_AT, prehook.CONTEXT_KEEP_AT, 1.0):
        assert prehook.level_for(p) in (prehook.LEVEL_FULL, prehook.LEVEL_SUMMARY, prehook.LEVEL_HIDDEN)
    assert prehook.level_for(prehook.CONTEXT_KEEP_AT) == prehook.LEVEL_FULL
    assert prehook.level_for(prehook.CONTEXT_HIDE_AT) == prehook.LEVEL_SUMMARY


# ── saved query ──────────────────────────────────────────────────────────

def _queries(n):
    return [SavedQueryCandidate(id=f"e-{i}", title=f"Query {i}", description=f"returns thing {i}",
                                columns=["a", "b"]) for i in range(n)]


def _sq(*probabilities):
    return {f"sq_{i}": _yes(f"sq_{i}", p) for i, p in enumerate(probabilities) if p is not None}


def test_one_yes_no_per_saved_query():
    queries = _queries(3)
    qs = prehook.saved_query_questions(queries)
    assert [q["name"] for q in qs] == ["sq_0", "sq_1", "sq_2"]
    assert all(q["type"] == "predicate" for q in qs)
    assert all(c.title in q["instructions"] for c, q in zip(queries, qs))


def test_a_confident_saved_query_clearly_ahead_is_picked():
    queries = _queries(3)
    pick, prob, options = prehook.pick_saved_query(queries, _sq(0.03, 0.92, 0.10))
    assert pick is queries[1]
    assert prob == pytest.approx(0.92)
    # Options are reported by title, most likely first, for the trace.
    assert [o["value"] for o in options] == [queries[1].title, queries[2].title, queries[0].title]


@pytest.mark.parametrize("probabilities", [
    (0.1, 0.2),                                        # none answers the request
    (prehook.SAVED_QUERY_ACT_AT - 0.01, 0.0),          # best is not sure enough
    (0.95, 0.95 - prehook.SAVED_QUERY_MARGIN + 0.01),  # two similar queries both fit: neither runs
    (None, None),                                      # no readable answer
])
def test_no_saved_query_runs_without_a_clear_confident_winner(probabilities):
    pick, _, _ = prehook.pick_saved_query(_queries(2), _sq(*probabilities))
    assert pick is None


def test_a_lone_confident_saved_query_needs_no_runner_up():
    queries = _queries(1)
    assert prehook.pick_saved_query(queries, _sq(0.9))[0] is queries[0]


def test_saved_queries_of_unpicked_agents_neither_win_nor_block():
    mine, theirs = _queries(2)
    mine.agent_ids, theirs.agent_ids = ["sales"], ["staff"]
    answers = _sq(0.90, 0.93)
    # Before the agents are known both are in the running, and too close to call.
    assert prehook.pick_saved_query([mine, theirs], answers)[0] is None
    # Once only Sales is in play, Staff's query is dropped before choosing.
    pick, prob, options = prehook.pick_saved_query([mine, theirs], answers, agent_ids=["sales"])
    assert pick is mine and prob == pytest.approx(0.90)
    assert [o["value"] for o in options] == [mine.title]


def test_answers_follow_a_candidate_to_another_list_by_id():
    asked = _instructions(3)
    by_id = prehook.answers_by_id(asked, {"instr_0": _yes("instr_0", 0.9), "instr_2": _yes("instr_2", 0.1)}, "instr")
    assert by_id == {asked[0].id: 0.9, asked[2].id: 0.1}
    # The agents were picked: only the third and first are still advertised, in that order.
    now = [asked[2], asked[0]]
    again = prehook.answers_for(now, by_id, "instr")
    assert prehook._probability(again["instr_0"]) == 0.1 and prehook._probability(again["instr_1"]) == 0.9
    picked, _ = prehook.select_instructions(now, again)
    assert [c.id for c, _ in picked] == [asked[0].id]


# ── switch ───────────────────────────────────────────────────────────────

class _Settings:
    def __init__(self, value=None, missing=False, boom=False):
        self._value, self._missing, self._boom = value, missing, boom

    def get_config(self, key):
        if self._boom:
            raise RuntimeError("settings unreadable")
        if self._missing:
            return None
        return type("Cfg", (), {"value": self._value})()


def test_the_switch_is_on_unless_an_admin_turned_it_off():
    assert prehook.prehook_enabled(_Settings(missing=True)) is True      # organizations created before the setting
    assert prehook.prehook_enabled(_Settings(value=True)) is True
    assert prehook.prehook_enabled(_Settings(value=False)) is False


def test_unreadable_settings_turn_the_prehook_off():
    assert prehook.prehook_enabled(_Settings(boom=True)) is False


# ── instructions ─────────────────────────────────────────────────────────

def _instructions(n):
    return [prehook.InstructionCandidate(id=f"i-{i}", title=f"Rule {i}", description=f"how to do thing {i}",
                                         tables=["Invoice"]) for i in range(n)]


def test_one_question_per_advertised_instruction():
    cands = _instructions(4)
    questions = prehook.instruction_questions(cands)
    assert len({q["name"] for q in questions}) == len(cands)
    for cand, q in zip(cands, questions):
        assert q["type"] == "predicate"
        assert cand.title in q["instructions"]


def test_only_instructions_the_model_is_sure_about_are_loaded():
    cands = _instructions(4)
    answers = {"instr_0": _yes("instr_0", 0.2), "instr_1": _yes("instr_1", 0.75),
               "instr_2": _yes("instr_2", 0.95), "instr_3": {"type": "refusal", "name": "instr_3"}}
    picked, scored = prehook.select_instructions(cands, answers)
    assert [c.id for c, _ in picked] == ["i-2", "i-1"]        # most likely first
    assert len(scored) == len(cands)
    assert dict((c.id, p) for c, p in scored)["i-3"] is None    # unanswered: not loaded, still listed


def test_a_broad_request_cannot_load_the_whole_catalog():
    cands = _instructions(prehook.MAX_LOADED_INSTRUCTIONS + 5)
    answers = {f"instr_{i}": _yes(f"instr_{i}", 0.9) for i in range(len(cands))}
    picked, _ = prehook.select_instructions(cands, answers)
    assert len(picked) == prehook.MAX_LOADED_INSTRUCTIONS


def test_no_instruction_is_loaded_when_none_applies():
    cands = _instructions(3)
    picked, _ = prehook.select_instructions(cands, {f"instr_{i}": _yes(f"instr_{i}", 0.1) for i in range(3)})
    assert picked == []


# ── actions: when each decision runs ─────────────────────────────────────

class _ByKey:
    """Settings that answer per key, as the organization's (or a harness's) do."""
    def __init__(self, **values):
        self._values = values

    def get_config(self, key):
        if key not in self._values:
            return None
        return type("Cfg", (), {"value": self._values[key]})()


def test_every_action_has_its_own_setting_and_an_allowed_default():
    settings = [a.setting for a in prehook.ACTIONS]
    assert len(set(settings)) == len(settings)
    for action in prehook.ACTIONS:
        assert action.default in action.allowed
        assert prehook.WHEN_OFF in action.allowed, "every action can be turned off"


def test_harness_can_change_every_action_setting_to_each_allowed_value():
    from app.ai import harness
    for action in prehook.ACTIONS:
        assert tuple(harness.CATALOG[action.setting].choices) == action.allowed
    assert harness.CATALOG[prehook.GUARD_CONDITION_SETTING].max_length == prehook.MAX_GUARD_CONDITION_CHARS


def test_the_organization_defaults_match_the_action_defaults():
    from app.schemas.organization_settings_schema import OrganizationSettingsConfig
    defaults = OrganizationSettingsConfig()
    for action in prehook.ACTIONS:
        assert getattr(defaults, action.setting).value == action.default


@pytest.mark.parametrize("action", [a.key for a in prehook.ACTIONS])
def test_an_action_runs_when_its_setting_says(action):
    spec = prehook.ACTION_BY_KEY[action]
    off = _ByKey(**{spec.setting: "off"})
    turn = _ByKey(**{spec.setting: "turn"})
    assert not prehook.runs_before_turn(off, action) and not prehook.runs_before_step(off, action)
    assert prehook.runs_before_turn(turn, action) and not prehook.runs_before_step(turn, action)
    if prehook.WHEN_STEP in spec.allowed:
        step = _ByKey(**{spec.setting: "step"})
        # "Every step" includes the first one.
        assert prehook.runs_before_turn(step, action) and prehook.runs_before_step(step, action)


def test_a_saved_query_is_never_looked_for_mid_turn():
    step = _ByKey(decision_saved_query="step")
    assert prehook.action_when(step, prehook.ACTION_SAVED_QUERY) == prehook.WHEN_TURN
    assert not prehook.runs_before_step(step, prehook.ACTION_SAVED_QUERY)


@pytest.mark.parametrize("settings", [None, _ByKey(), _Settings(boom=True), _ByKey(decision_guard="always"),
                                      _ByKey(decision_guard=True)])
def test_a_missing_or_unreadable_setting_is_the_actions_default(settings):
    for action in prehook.ACTIONS:
        assert prehook.action_when(settings, action.key) == action.default
    # The guard's default is off: nothing stops a run unless someone asked for it.
    assert prehook.action_when(settings, prehook.ACTION_GUARD) == prehook.WHEN_OFF


# ── guard: continue or stop ──────────────────────────────────────────────

def test_the_guard_asks_about_the_condition_as_written():
    q = prehook.guard_question("the request is about our sales data")
    assert q["type"] == "predicate" and q["name"] == "guard"
    assert "the request is about our sales data" in q["instructions"]


@pytest.mark.parametrize("p,stops", [(0.0, True), (0.19, True), (0.2, False), (0.5, False), (1.0, False)])
def test_the_run_stops_only_when_the_condition_clearly_fails(p, stops):
    stop, prob = prehook.guard_stops({"type": "predicate", "name": "guard", "probability": p})
    assert stop is stops and prob == p


@pytest.mark.parametrize("answer", [None, {}, {"type": "choice", "value": "no"}, {"type": "predicate"}])
def test_an_unreadable_guard_answer_never_stops_a_run(answer):
    assert prehook.guard_stops(answer) == (False, None)


def test_the_condition_is_read_trimmed_and_bounded():
    assert prehook.guard_condition(_ByKey(decision_guard_condition="  only sales  ")) == "only sales"
    long = prehook.guard_condition(_ByKey(decision_guard_condition="x" * 2000))
    assert len(long) == prehook.MAX_GUARD_CONDITION_CHARS
    for nothing in (None, _ByKey(), _ByKey(decision_guard_condition=None), _ByKey(decision_guard_condition=7),
                    _Settings(boom=True)):
        assert prehook.guard_condition(nothing) == ""


# ── before a later step ──────────────────────────────────────────────────

def test_step_questions_ask_about_the_remaining_work():
    qs = prehook.step_context_questions(_results(3))
    assert [q["name"] for q in qs] == ["ctx_0", "ctx_1", "ctx_2"]
    # Same names as the opening questions, so one classifier reads both.
    assert [q["name"] for q in prehook.context_questions(_results(3))] == [q["name"] for q in qs]
    assert all("rest of the work" in q["instructions"] for q in qs)


def test_step_state_holds_the_request_the_steps_and_the_note():
    state = prehook.build_step_state("revenue by country", ["create_data: revenue", "inspect_data: customers"],
                                     "next I compare the two")
    assert "revenue by country" in state
    assert state.index("create_data: revenue") < state.index("inspect_data: customers")
    assert "next I compare the two" in state


def test_step_state_keeps_only_the_latest_steps_and_is_bounded():
    state = prehook.build_step_state("q", [f"step {i}" for i in range(40)], "n" * 50_000)
    assert "- step 39" in state and "- step 27" not in state
    assert len(state) <= prehook._MAX_STATE_CHARS


def test_during_a_turn_a_result_is_shortened_only_when_clearly_done_with_and_never_hidden():
    results = _results(4)
    answers = {"ctx_0": _yes("ctx_0", 0.0), "ctx_1": _yes("ctx_1", prehook.STEP_CONTEXT_KEEP_AT - 0.01),
               "ctx_2": _yes("ctx_2", prehook.STEP_CONTEXT_KEEP_AT), "ctx_3": _yes("ctx_3", 0.3)}
    levels = [level for _, _, level in prehook.classify_results(results, answers, during_turn=True)]
    assert levels == [prehook.LEVEL_SUMMARY, prehook.LEVEL_SUMMARY, prehook.LEVEL_FULL, prehook.LEVEL_FULL]
    # The same answers between turns: the first two are hidden, the last is shortened.
    between = [level for _, _, level in prehook.classify_results(results, answers)]
    assert between == [prehook.LEVEL_HIDDEN, prehook.LEVEL_HIDDEN, prehook.LEVEL_HIDDEN, prehook.LEVEL_SUMMARY]
    assert prehook.STEP_CONTEXT_KEEP_AT < prehook.CONTEXT_HIDE_AT, "mid-turn must be the more careful of the two"


@pytest.mark.parametrize("tool,reread", [("read_query", True), ("read_file", True), ("create_data", False),
                                         ("describe_entity", False), ("", False), (None, False)])
def test_rereads_are_recognized(tool, reread):
    assert prehook.is_reread(tool) is reread
