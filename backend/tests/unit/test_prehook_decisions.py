"""Pre-hook decisions (app.ai.prehook): what a decision model is asked before
the planner's first step, and how its answers become choices.

The promise under test: a choice is made only when the model is sure enough,
and anything unreadable, refused or borderline leaves the run as it was.
"""
from types import SimpleNamespace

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

def test_step_questions_name_each_result_and_mention_loading_only_when_it_is_possible():
    results = _results(2)
    results[1].loadable = True
    qs = prehook.step_context_questions(results)
    # Same names as the opening questions, so one classifier reads both.
    assert [q["name"] for q in prehook.context_questions(results)] == [q["name"] for q in qs]
    assert "result 0" in qs[0]["instructions"] and "result 1" in qs[1]["instructions"]
    assert ["load the saved data" in q["instructions"] for q in qs] == [False, True]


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


def test_during_a_turn_a_result_is_shortened_but_never_hidden():
    results = _results(4)
    keep_at = prehook.STEP_CONTEXT_KEEP_AT
    answers = {"ctx_0": _yes("ctx_0", 0.0), "ctx_1": _yes("ctx_1", keep_at - 0.01), "ctx_2": _yes("ctx_2", keep_at)}
    levels = [level for _, _, level in prehook.classify_results(results, answers, during_turn=True)]
    # The last one was not answered: it stays.
    assert levels == [prehook.LEVEL_SUMMARY, prehook.LEVEL_SUMMARY, prehook.LEVEL_FULL, prehook.LEVEL_FULL]


def test_a_result_nothing_can_bring_back_takes_a_surer_no():
    between = (prehook.STEP_CONTEXT_KEEP_AT + prehook.STEP_CONTEXT_KEEP_AT_ONLY_COPY) / 2
    results = [prehook.ResultCandidate(key=str(i), tool_name="create_data", title="t", recoverable=r)
               for i, r in enumerate((True, False))]
    answers = {f"ctx_{i}": _yes(f"ctx_{i}", between) for i in range(2)}
    levels = [level for _, _, level in prehook.classify_results(results, answers, during_turn=True)]
    assert levels == [prehook.LEVEL_SUMMARY, prehook.LEVEL_FULL]


@pytest.mark.parametrize("tool,args,again", [
    ("read_query", {"query_id": "query-1"}, True),
    ("read_artifact", {"artifact_id": "other-9"}, False),
    # Using a result by its id is not opening it again.
    ("edit_artifact", {"query_id": "query-1"}, False),
    ("create_data", {"title": "Join", "query_id": "query-1"}, False),
])
def test_opening_a_shortened_result_again_is_recognized_by_its_id(tool, args, again):
    assert prehook.reopens(tool, args, "create_data — 10 rows; query_id: query-1") is again


def test_the_same_call_under_another_title_is_the_same_call():
    assert prehook.call_key("read_file", {"file_id": "f1", "title": "A"}) == prehook.call_key("read_file", {"title": "B", "file_id": "f1"})
    assert prehook.call_key("read_file", {"file_id": "f1", "page_range": "1-2"}) != prehook.call_key("read_file", {"file_id": "f1"})


def test_the_reason_keeps_what_was_said_and_the_end_of_the_reasoning():
    reason = prehook.call_reason("Reading the contract", "first thoughts " + "x " * 400 + "I will summarize it at the end")
    assert reason.startswith("Reading the contract") and reason.endswith("I will summarize it at the end")
    assert "first thoughts" not in reason and len(reason) < 700
    assert prehook.call_reason("", None) is None


def test_step_state_carries_the_latest_reasoning_and_saved_notes():
    state = prehook.build_step_state("Do it", ["read_file: a"], "note", "old " * 500 + "decided: join by id", "1. load 2. join")
    assert "decided: join by id" in state and "1. load 2. join" in state
    assert len(state) < 9001


def test_a_long_instruction_is_asked_about_with_every_part_of_it():
    text = "Intro rule\n" + "\n".join(f"Rule {i}: " + "detail " * 60 for i in range(30))
    [question] = prehook.read_instruction_questions([prehook.ReadInstruction(id="1", title="Rules", text=text)])
    assert "Rule 0:" in question["instructions"] and "Rule 29:" in question["instructions"]
    assert len(question["instructions"]) < 3600


def test_an_instruction_is_cleared_only_on_a_clear_no():
    reads = [prehook.ReadInstruction(id=str(i), title=str(i)) for i in range(3)]
    answers = {"rule_0": _yes("rule_0", prehook.INSTRUCTION_CLEAR_BELOW - 0.01),
               "rule_1": _yes("rule_1", prehook.INSTRUCTION_CLEAR_BELOW)}
    assert [clear for _, _, clear in prehook.classify_read_instructions(reads, answers)] == [True, False, False]
    # During a run the bar is higher, for the first look and the second.
    during = prehook.classify_read_instructions(reads, answers, during_turn=True)
    assert [clear for _, _, clear in during] == [True, True, False]


def _agent_mid_turn(probability, *, load_step):
    """An agent about to take its third step: two large results it has read,
    one small one, and the newest batch it has not read yet."""
    from app.ai.agent_v2 import AgentV2
    from app.ai.context.parts import ToolCallPart
    from app.ai.context.result_parts import build_result_part
    from app.ai.context.transcript import Transcript

    def result(cid, rows, **ids):
        return build_result_part(call_id=cid, tool_name="create_data", observation={
            "success": True, "summary": f"{rows} rows from {cid}", "rows": "x" * rows * 20, **ids})

    transcript = Transcript()
    transcript.add_user_text("load both, join them")
    transcript.history_turn_count = 0
    for batch in ([result("saved", 1000, step_id="s1"), result("unsaved", 1000), result("tiny", 1)],
                  [result("newest", 1000, step_id="s2")]):
        transcript.add_assistant_step(calls=[
            ToolCallPart(id=r.call_id, tool_name=r.tool_name, args={"title": r.call_id}) for r in batch])
        transcript.add_tool_results(batch)

    class Model:
        asked = []

        async def decide(self, state, questions, **_):
            self.asked = questions
            return SimpleNamespace(latency_ms=5, by_name=lambda: {
                # The user did not ask to have anything dropped.
                q["name"]: _yes(q["name"], 0.0 if q["name"].startswith(("asked_out", "out_")) else probability)
                for q in questions})

    agent, model, recorded = AgentV2.__new__(AgentV2), Model(), []

    async def llm():
        return model

    async def record(action, summary, result_json, latency_ms, loop_index=0):
        recorded.append((action, result_json, loop_index))

    agent.transcript, agent.report = transcript, None
    agent.organization_settings = _ByKey(
        decision_clean_context="step", decision_pick_agents="off", decision_load_instructions="off",
        decision_pick_model="off", enable_load_step=load_step)
    agent._prehook_decision_llm, agent._record_prehook_decision = llm, record
    return agent, model, recorded


@pytest.mark.asyncio
@pytest.mark.parametrize("probability,level", [(0.1, prehook.LEVEL_SUMMARY), (0.9, prehook.LEVEL_FULL)])
async def test_every_mid_turn_context_decision_is_recorded_and_applied(probability, level):
    """Keeping everything is an answer too: with nothing recorded there is no
    telling a check that kept the results from one that never ran."""
    agent, model, recorded = _agent_mid_turn(probability, load_step=True)
    await agent._run_prestep_decisions(2, "load both, join them")

    [(action, result, loop_index)] = recorded
    assert (action, loop_index) == (prehook.DECISION_CONTEXT, 2)
    assert [i["level"] for i in result["items"]] == [level, level]  # not the tiny one, not the unread one
    assert result["changed"] is (level == prehook.LEVEL_SUMMARY)
    # Only the saved result can be loaded again.
    about_need = [q["instructions"] for q in model.asked if q["name"].startswith("ctx_")]
    assert ["load the saved data" in text for text in about_need] == [True, False]
    shown = {p.call_id: len(p.model_text()) for t in agent.transcript.turns for p in t.parts if hasattr(p, "outcome")}
    assert (shown["saved"] < 1000) is (level == prehook.LEVEL_SUMMARY)
    assert shown["newest"] > 1000


@pytest.mark.asyncio
async def test_loading_is_not_offered_when_the_organization_has_it_off():
    agent, model, _ = _agent_mid_turn(0.5, load_step=False)
    await agent._run_prestep_decisions(2, "load both, join them")
    assert sum(q["name"].startswith("ctx_") for q in model.asked) == 2
    assert not any("load the saved data" in q["instructions"] for q in model.asked)


def _reads(agent, *batches):
    """Put tool calls on the agent's transcript, one batch per step."""
    from app.ai.context.parts import ToolCallPart
    from app.ai.context.result_parts import build_result_part
    for batch in batches:
        agent.transcript.add_assistant_step(calls=[ToolCallPart(id=c, tool_name=t, args=a, why=w) for c, t, a, w, _ in batch])
        agent.transcript.add_tool_results([build_result_part(call_id=c, tool_name=t, observation=o) for c, t, _, _, o in batch])


def _instruction(call_id, iid, *, kind="instruction", text="rule " * 300, why=None):
    return (call_id, "read_instruction", {"short_id": iid[:8]}, why, {
        "summary": f"Read instruction '{iid}'", "text": text,
        "artifacts": [{"type": "instruction_read_result", "id": iid, "title": iid, "kind": kind}]})


def _file(call_id, fid, why=None):
    return (call_id, "read_file", {"file_id": fid}, why, {"summary": f"Read {fid}", "content": "x" * 9000, "file_id": fid})


def _agent(probability, *, history=()):
    """An agent with an empty turn in progress, after ``history`` batches."""
    from app.ai.context.context_hub import ContextHub
    from app.ai.context.sections.instructions_section import InstructionsSection
    from app.ai.context.transcript import Transcript
    agent, model, recorded = _agent_mid_turn(probability, load_step=True)
    hub = ContextHub.__new__(ContextHub)
    hub._static_cache = {"instructions": InstructionsSection(on_demand=True)}
    hub.read_instruction_items, hub.smart_on_demand = {}, True
    hub.cleared_instruction_ids, hub.kept_instruction_ids = set(), set()
    agent.context_hub, agent.transcript = hub, Transcript()
    agent.transcript.add_user_text("revenue by country")
    _reads(agent, *history)
    agent.transcript.history_turn_count = len(agent.transcript.turns)
    return agent, model, recorded


def _item(iid, **kw):
    from app.ai.context.sections.instructions_section import InstructionItem
    return InstructionItem(id=iid, title=iid, text=f"text of {iid}", load_mode="intelligent", **kw)


def _shown(agent):
    return {p.call_id: p.model_text() for t in agent.transcript.turns for p in t.parts if hasattr(p, "outcome")}


def _code_writer_gets(agent):
    return agent.context_hub._static_cache["instructions"].render()


@pytest.mark.asyncio
async def test_what_was_read_once_can_be_shortened_and_the_reason_is_part_of_the_question():
    agent, model, _ = _agent(0.1)
    _reads(agent, [_file("a", "file-a", "I will quote it at the end")], [_file("b", "file-b")])
    await agent._run_prestep_decisions(2, "revenue by country")
    assert len(model.asked) == 1 and "I will quote it at the end" in model.asked[0]["instructions"]
    assert len(_shown(agent)["a"]) < 500 < len(_shown(agent)["b"])


@pytest.mark.asyncio
async def test_what_the_agent_opens_again_stays_and_ends_the_cleaning():
    agent, model, _ = _agent(0.1)
    _reads(agent, [_file("a", "file-a")], [_file("b", "file-b")])
    await agent._run_prestep_decisions(2, "revenue by country")
    _reads(agent, [_file("a2", "file-a")], [_file("c", "file-c")])
    model.asked = []
    await agent._run_prestep_decisions(4, "revenue by country")
    assert model.asked == []
    assert len(_shown(agent)["a2"]) > 500


@pytest.mark.asyncio
async def test_opening_something_twice_keeps_the_second_copy():
    agent, model, _ = _agent(0.1)
    _reads(agent, [_file("a", "file-a")], [_file("a2", "file-a")], [_file("c", "file-c")])
    await agent._run_prestep_decisions(3, "revenue by country")
    shown = _shown(agent)
    assert len(shown["a"]) < 500 < len(shown["a2"])


@pytest.mark.asyncio
async def test_an_irrelevant_instruction_leaves_the_code_writer_at_once_and_the_agent_a_step_later():
    agent, model, recorded = _agent(0.05)
    agent.context_hub.record_instruction_read(_item("instr-0001"))
    _reads(agent, [_instruction("a", "instr-0001", why="maybe it covers revenue")])
    assert "text of instr-0001" in _code_writer_gets(agent)

    await agent._run_prestep_decisions(1, "revenue by country")
    assert "text of instr-0001" not in _code_writer_gets(agent)
    assert "rule rule" in _shown(agent)["a"]  # the agent has not read it yet
    assert "maybe it covers revenue" in model.asked[0]["instructions"]

    _reads(agent, [_file("b", "file-b")])
    await agent._run_prestep_decisions(2, "revenue by country")
    assert "rule rule" not in _shown(agent)["a"]
    assert "instr-0001" in _shown(agent)["a"] and "read it again" in _shown(agent)["a"]
    [first, *_] = [r for a, r, _ in recorded if a == prehook.DECISION_CLEAR_INSTRUCTIONS]
    assert first["picked"] == [{"id": "instr-0001", "name": "instr-0001"}]

    # Settled: not asked about a third time.
    _reads(agent, [_file("c", "file-c")])
    await agent._run_prestep_decisions(3, "revenue by country")
    assert not any(q["name"].startswith("rule_") for q in model.asked)


@pytest.mark.asyncio
async def test_an_instruction_read_again_comes_back_for_the_rest_of_the_turn():
    agent, model, _ = _agent(0.05)
    agent.context_hub.record_instruction_read(_item("instr-0001"))
    _reads(agent, [_instruction("a", "instr-0001")])
    await agent._run_prestep_decisions(1, "revenue by country")
    agent.context_hub.record_instruction_read(_item("instr-0001"))
    _reads(agent, [_instruction("a2", "instr-0001")], [_file("b", "file-b")])
    await agent._run_prestep_decisions(3, "revenue by country")
    assert "text of instr-0001" in _code_writer_gets(agent)
    assert "rule rule" in _shown(agent)["a2"]


@pytest.mark.asyncio
async def test_a_second_look_can_bring_an_instruction_back():
    agent, model, _ = _agent(0.05)
    agent.context_hub.record_instruction_read(_item("instr-0001"))
    _reads(agent, [_instruction("a", "instr-0001")])
    await agent._run_prestep_decisions(1, "revenue by country")
    agent2, model2, _ = _agent(0.9)
    agent._prehook_decision_llm = agent2._prehook_decision_llm
    _reads(agent, [_file("b", "file-b")])
    await agent._run_prestep_decisions(2, "revenue by country")
    assert "text of instr-0001" in _code_writer_gets(agent)
    assert "rule rule" in _shown(agent)["a"]


@pytest.mark.asyncio
async def test_skills_and_always_on_instructions_are_never_asked_about():
    agent, model, _ = _agent(0.0)
    agent.context_hub._static_cache["instructions"].items = [_item("instr-0002", load_reason="always"),
                                                             _item("instr-0003", load_reason="decision:0.73")]
    _reads(agent, [_instruction("a", "skill-001", kind="skill"), _instruction("b", "instr-0002")], [_file("c", "file-c")])
    await agent._run_prestep_decisions(2, "revenue by country")
    # Only what a decision had loaded by its title is checked with its text.
    [question] = model.asked
    assert "text of instr-0003" in question["instructions"]
    given = _code_writer_gets(agent)
    assert "text of instr-0002" in given and "text of instr-0003" not in given
    # The planner's prompt is unchanged, and so is what it cached.
    assert "text of instr-0003" in agent.context_hub._static_cache["instructions"].render(include_catalog=True)
    assert "rule rule" in _shown(agent)["a"] and "rule rule" in _shown(agent)["b"]


@pytest.mark.asyncio
@pytest.mark.parametrize("probability,given", [(0.05, False), (0.6, True)])
async def test_a_new_message_checks_what_earlier_ones_read(probability, given):
    agent, model, recorded = _agent(probability, history=[[_instruction("a", "instr-0001")]])
    agent.organization_settings._values.update(decision_clean_context="turn", decision_saved_query="off")
    agent.context_hub.record_instruction_read(_item("instr-0001"))
    agent.context_hub.record_instruction_read(_item("instr-0009"))  # read in a message no longer in the transcript
    agent._prehook_state = lambda text: text
    await agent._run_prehook_context_decisions("list our plans")
    assert len(model.asked) == 2 and all(q["name"].startswith("rule_") for q in model.asked)
    assert ("text of instr-0001" in _code_writer_gets(agent)) is given
    assert ("text of instr-0009" in _code_writer_gets(agent)) is given
    assert ("rule rule" in _shown(agent)["a"]) is given
    [(action, _, loop_index)] = recorded
    assert (action, loop_index) == (prehook.DECISION_CLEAR_INSTRUCTIONS, 0)


@pytest.mark.asyncio
async def test_a_saved_result_can_be_read_back_even_when_code_cannot_load_it():
    between = (prehook.STEP_CONTEXT_KEEP_AT + prehook.STEP_CONTEXT_KEEP_AT_ONLY_COPY) / 2
    agent, _, recorded = _agent_mid_turn(between, load_step=False)
    await agent._run_prestep_decisions(2, "load both, join them")
    [(_, result, _)] = recorded
    # "saved" has an id to read it by; "unsaved" exists only in the context.
    assert [i["level"] for i in result["items"]] == [prehook.LEVEL_SUMMARY, prehook.LEVEL_FULL]


@pytest.mark.asyncio
async def test_what_the_agent_said_after_seeing_a_result_is_part_of_the_question():
    agent, model, _ = _agent(0.1)
    _reads(agent, [_file("a", "file-a", "Opening the first file")], [_file("b", "file-b", "Not this one, opening the second")],
           [_file("c", "file-c", "Found it")])
    await agent._run_prestep_decisions(3, "find the owners")
    first, second = (q["instructions"] for q in model.asked)
    assert "Opening the first file" in first and "after seeing it: Not this one" in first and "Found it" not in first
    assert "after seeing it: Found it" in second


@pytest.mark.asyncio
async def test_a_short_result_stays_during_a_turn_but_not_on_the_next_message():
    from app.ai.context.parts import ToolResultPart
    agent, _, recorded = _agent_mid_turn(0.01, load_step=True)
    results = [p for t in agent.transcript.turns for p in t.parts if isinstance(p, ToolResultPart)]
    for part in results:
        part.tokens = prehook.MIN_STEP_RESULT_TOKENS - 1
    assert agent._prehook_result_candidates(current_turn=True) == []
    agent.transcript.history_turn_count = len(agent.transcript.turns)
    assert agent._prehook_result_candidates()


def test_the_short_form_of_a_table_names_the_query_that_reopens_it():
    from app.ai.agent_v2 import _name_query
    from app.ai.context.result_parts import digest_of
    observation = {"summary": "Created data", "step_id": "step-1"}
    _name_query("create_data", observation, "step-1", SimpleNamespace(id="query-1"))
    assert "query_id: query-1" in digest_of("create_data", observation)
    # Another tool that reports a step did not create the invocation's query.
    loaded = {"step_id": "step-9"}
    _name_query("load_step", loaded, "step-9", SimpleNamespace(id="query-1"))
    assert "query_id" not in loaded


@pytest.mark.asyncio
async def test_a_shortened_result_says_its_contents_are_not_shown():
    agent, _, _ = _agent_mid_turn(0.01, load_step=True)
    await agent._run_prestep_decisions(2, "load both, join them")
    shown = [m for m in str(agent.transcript.to_model_messages()).split("rows from") if prehook.SHORT_FORM_NOTE in m]
    assert shown
    assert all(m.count(prehook.SHORT_FORM_NOTE) == 1 for m in shown)


@pytest.mark.asyncio
async def test_a_clear_the_second_look_confirms_is_shown_once():
    agent, _, recorded = _agent(0.05)
    agent.context_hub.record_instruction_read(_item("instr-0001"))
    _reads(agent, [_instruction("a", "instr-0001")])
    await agent._run_prestep_decisions(1, "seats per country")
    _reads(agent, [_file("b", "file-b", "The helpdesk rule does not apply")])
    await agent._run_prestep_decisions(2, "seats per country")
    clears = [r for r in recorded if r[0] == prehook.DECISION_CLEAR_INSTRUCTIONS]
    assert len(clears) == 1
    assert clears[0][1]["tokens_saved"] > 0
    assert "rule rule" not in _shown(agent)["a"]


def test_code_drafted_in_the_reasoning_is_not_a_reason_to_see_the_data():
    reasoning = """The user wants them joined.
```python
events = load_step("a"); orgs = load_step("b")
```
Quote the three rules at the end."""
    why = prehook.call_reason("Joining now", reasoning)
    assert "load_step" not in why and "joined" in why and "three rules" in why
    # Cut off in the middle of a draft.
    assert "load_step" not in prehook.build_step_state("join them", reasoning='Join.\n```python\nx = load_step("a")')


def _table(call_id, prompt, *, ok=True):
    """create_data on one table: only the request text tells two calls apart."""
    observation = ({"summary": f"Created {prompt}", "rows": "x" * 9000, "step_id": f"step-{call_id}",
                    "query_id": f"query-{call_id}"} if ok
                   else {"summary": "Create data failed", "success": False, "error": {"message": "nested aggregate"}})
    return (call_id, "create_data", {"title": prompt, "interpreted_prompt": prompt,
                                     "tables_by_source": [{"tables": ["events"]}]}, None, observation)


def _answering(agent, answers, default=0.9):
    """Answer by question name prefix; everything else is ``default``."""
    asked = []

    class Model:
        async def decide(self, state, questions, **_):
            asked.append([q["name"] for q in questions])
            return SimpleNamespace(latency_ms=5, by_name=lambda: {
                q["name"]: _yes(q["name"], next((p for k, p in answers.items() if q["name"].startswith(k)), default))
                for q in questions})

    async def llm():
        return Model()

    agent._prehook_decision_llm = llm
    return asked


@pytest.mark.asyncio
async def test_two_loads_from_one_table_are_both_cleaned():
    agent, _, _ = _agent(0.1)
    _reads(agent, [_table("events", "all events")], [_table("orgs", "all organizations")])
    await agent._run_prestep_decisions(2, "revenue by country")
    _reads(agent, [_file("c", "file-c")])
    await agent._run_prestep_decisions(3, "revenue by country")
    assert len(_shown(agent)["events"]) < 1000 and len(_shown(agent)["orgs"]) < 1000


@pytest.mark.asyncio
async def test_trying_a_failed_call_again_does_not_end_the_cleaning():
    agent, _, _ = _agent(0.1)
    _reads(agent, [_file("a", "file-a")], [_table("t1", "joined", ok=False)])
    await agent._run_prestep_decisions(2, "revenue by country")
    _reads(agent, [_table("t2", "joined")], [_file("c", "file-c")])
    await agent._run_prestep_decisions(4, "revenue by country")
    assert len(_shown(agent)["t2"]) < 1000


@pytest.mark.asyncio
async def test_the_same_load_after_a_cleaning_still_ends_it():
    """The agent had to run it again, so cleaning it was the mistake."""
    agent, _, _ = _agent(0.1)
    _reads(agent, [_table("t1", "all events")], [_file("b", "file-b")])
    await agent._run_prestep_decisions(2, "revenue by country")
    _reads(agent, [_table("t2", "all events")], [_file("c", "file-c")])
    await agent._run_prestep_decisions(4, "revenue by country")
    assert len(_shown(agent)["t2"]) > 1000


@pytest.mark.asyncio
async def test_what_the_user_asked_not_to_keep_is_cleaned_whatever_its_score():
    agent, _, recorded = _agent(0.9)
    _answering(agent, {"ctx_": 0.95, "asked_out": 0.9, "out_0": 0.8, "out_1": 0.1})
    _reads(agent, [_table("events", "all events"), _table("orgs", "all organizations")], [_file("c", "file-c")])
    await agent._run_prestep_decisions(2, "load both, keep only the organizations in context")
    assert len(_shown(agent)["events"]) < 1000 < len(_shown(agent)["orgs"])
    assert "query-events" in _shown(agent)["events"]  # what brings it back
    [(_, result, _)] = recorded
    assert [i.get("user_asked") for i in result["items"]] == [True, None]


@pytest.mark.asyncio
async def test_a_request_that_only_sounds_like_it_cleans_nothing():
    agent, _, recorded = _agent(0.9)
    _answering(agent, {"asked_out": 0.77, "out_": 0.28})
    _reads(agent, [_table("events", "all events")], [_file("c", "file-c")])
    await agent._run_prestep_decisions(2, "show events, drop the columns I do not need")
    assert len(_shown(agent)["events"]) > 1000
    assert recorded[0][1]["changed"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("asked,cleaned", [(0.9, True), (0.05, False)])
async def test_bringing_a_result_back_does_not_end_a_cleaning_the_user_asked_for(asked, cleaned):
    agent, _, recorded = _agent(0.9)
    calls = _answering(agent, {"ctx_": 0.1, "asked_out": asked, "out_": asked})
    _reads(agent, [_table("events", "all events")], [_file("b", "file-b")])
    await agent._run_prestep_decisions(2, "load each, do not keep them, then join")
    back = ("back", "read_query", {"query_id": "query-events"}, None,
            {"summary": "Read the events", "rows": "y" * 9000, "query_id": "query-events"})
    _reads(agent, [back], [_table("orgs", "all organizations")], [_file("c", "file-c")])
    shown_before = len(recorded)
    await agent._run_prestep_decisions(5, "load each, do not keep them, then join")
    assert (len(_shown(agent)["orgs"]) < 1000) is cleaned
    assert len(_shown(agent)["back"]) > 1000  # opened again to be used
    assert not any(n.startswith("ctx_") for n in calls[-1])
    assert (len(recorded) > shown_before) is cleaned  # no row for a check with nothing to clean


@pytest.mark.asyncio
async def test_only_results_with_saved_data_are_asked_about():
    agent, model, _ = _agent_mid_turn(0.5, load_step=True)
    await agent._run_prestep_decisions(2, "load both, join them")
    assert [q["name"] for q in model.asked] == ["ctx_0", "ctx_1", "asked_out", "out_0"]


# ── an organization's own cleaning rules ─────────────────────────────────

def _with_rules(agent, rules, answers):
    """Run the agent's custom decisions against canned answers (by question
    name prefix, longest first). Returns the question names asked."""
    asked = []

    class Model:
        async def decide(self, state, questions, **_):
            asked.extend(q["name"] for q in questions)
            return SimpleNamespace(latency_ms=5, by_name=lambda: {
                q["name"]: _yes(q["name"], next((answers[k] for k in sorted(answers, key=len, reverse=True)
                                                 if q["name"].startswith(k)), 0.0)) for q in questions})

    async def custom_llm(model_id):
        return Model(), True, "Decider"

    async def loaded():
        return rules

    agent._custom_llm, agent._custom_decisions = custom_llm, loaded
    agent.report = agent.report or SimpleNamespace(id="r")
    agent.organization, agent.db, agent.mode, agent._is_sub_agent = SimpleNamespace(id="o"), object(), "chat", False
    return asked


def _rule(**kw):
    from app.ai import custom_decisions as cd
    return cd.CustomDecision(**{"id": "rule", "question": "Is it done with?", "when": "step",
                                "action": cd.ACTION_CLEAN_CONTEXT, **kw})


async def _step(agent, loop_index):
    pending = await agent._start_custom_decisions(loop_index, "compare them")
    await agent._finish_custom_decisions(pending, loop_index)


@pytest.mark.asyncio
async def test_a_rule_cleans_the_result_it_holds_for_and_shows_it_as_a_cleaning():
    agent, _, recorded = _agent(0.9)
    asked = _with_rules(agent, [_rule(clean_kinds=("files",))], {"custom_0": 0.1, "custom_0_r0": 0.9})
    _reads(agent, [_file("a", "file-a"), _file("b", "file-b"), _table("t", "all events")], [_file("new", "file-new")])
    await _step(agent, 2)
    shown = _shown(agent)
    assert len(shown["a"]) < 1000 < min(len(shown["b"]), len(shown["t"]), len(shown["new"]))
    assert asked == ["custom_0", "custom_0_r0", "custom_0_r1"]  # not the table, nor what the agent has yet to read
    (custom, trace, _), (action, row, _) = recorded
    assert (custom, action) == ("custom", prehook.DECISION_CONTEXT)
    assert trace["checks"][0]["cleaned"] == 1 and trace["checks"][0]["tokens_saved"] == row["tokens_saved"] > 0
    assert (row["summarized"], row["kept"]) == (1, 1) and [i["level"] for i in row["items"]] == ["summary", "full"]
    assert "Is it done with?" not in str(row)


@pytest.mark.asyncio
async def test_a_rule_cleans_an_instruction_the_agent_read():
    agent, _, _ = _agent(0.9)
    _with_rules(agent, [_rule(clean_kinds=("instructions",))], {"custom_0": 0.9})
    agent.context_hub.record_instruction_read(_item("instr-0001"))
    _reads(agent, [_instruction("a", "instr-0001")], [_file("b", "file-b")])
    await _step(agent, 2)
    assert "rule rule" not in _shown(agent)["a"] and "text of instr-0001" not in _code_writer_gets(agent)


@pytest.mark.asyncio
async def test_a_rule_with_nothing_to_clean_is_not_asked():
    agent, _, recorded = _agent(0.9)
    asked = _with_rules(agent, [_rule(clean_kinds=("files",))], {"custom_0": 0.9})
    _reads(agent, [_table("t", "all events")], [_file("new", "file-new")])
    await _step(agent, 2)
    assert asked == [] and recorded == []


@pytest.mark.asyncio
async def test_a_result_opened_again_after_a_rule_cleaned_it_stays():
    agent, _, _ = _agent(0.9)
    _with_rules(agent, [_rule()], {"custom_0": 0.9})
    _reads(agent, [_file("a", "file-a")], [_file("b", "file-b")])
    await _step(agent, 2)
    assert len(_shown(agent)["a"]) < 1000
    _reads(agent, [_file("again", "file-a")], [_file("c", "file-c")])
    await _step(agent, 4)
    assert len(_shown(agent)["again"]) > 1000 > len(_shown(agent)["b"])


@pytest.mark.asyncio
async def test_what_the_built_in_cleaning_already_took_is_not_counted_twice():
    agent, _, recorded = _agent(0.1)
    _with_rules(agent, [_rule()], {"custom_0": 0.9})
    _reads(agent, [_file("a", "file-a")], [_file("b", "file-b")])
    pending = await agent._start_custom_decisions(2, "compare them")
    await agent._run_prestep_decisions(2, "compare them")
    await agent._finish_custom_decisions(pending, 2)
    cleanings = [r for r in recorded if r[0] == prehook.DECISION_CONTEXT]
    assert len(cleanings) == 1
    assert recorded[-1][1]["checks"][0]["applied"] is False


@pytest.mark.asyncio
async def test_a_block_wins_over_a_cleaning():
    from app.ai import custom_decisions as cd
    agent, _, _ = _agent(0.9)
    _with_rules(agent, [_rule(), _rule(id="stop", action=cd.ACTION_BLOCK)], {"custom_": 0.95})
    _reads(agent, [_file("a", "file-a")], [_file("b", "file-b")])
    await _step(agent, 2)
    assert agent._prehook_pending_decision.analysis_complete and len(_shown(agent)["a"]) > 1000


@pytest.mark.asyncio
async def test_before_a_message_a_rule_cleans_what_earlier_ones_left():
    agent, _, _ = _agent(0.9, history=[[_file("a", "file-a")]])
    _with_rules(agent, [_rule(when="turn")], {"custom_0": 0.9})
    agent._prehook_state = lambda text: text
    await _step(agent, 0)
    assert len(_shown(agent)["a"]) < 1000
