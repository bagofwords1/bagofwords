"""Loop guard: a call whose result the planner already has is not run again.

Seen with open-weight models: the same query issued three or four times in one
turn, sometimes re-titled or reworded (the generated SQL was identical), and a
ping-pong between two calls. The contract:

* a call equivalent to ones that already succeeded this turn — labels and
  spelling noise in its prose aside — is refused before it runs from its REPEAT_BLOCK_AT-th
  occurrence, and an A-B-A-B alternation is refused on its fourth step;
* a create_data call that produced a query already produced twice this turn,
  as the same kind of view, gets a warning on its result (one query shown as
  several different widgets is not a repeat);
* the intervention after that ends the turn with a user-facing answer;
* retries after a failure, re-runs after something changed, polling tools and
  genuinely different requests are never refused; SQL, code, filter values
  and identifiers that differ only in case are different requests.
"""
import pytest

from app.ai.agents.planner.loop_guard import (
    REPEAT_BLOCK_AT,
    SAME_QUERY_WARN_AT,
    STOP_AFTER_INTERVENTIONS,
    LoopGuard,
)


def _ok(guard, tool, args, output=None):
    """Dispatch a call the way the agent does: check, then record a success."""
    refusal = guard.check(tool, args)
    if refusal is not None:
        return refusal
    return guard.record(tool, args, {"summary": f"{tool} ok"}, output)


def _refused(result):
    return isinstance(result, dict) and bool(result.get("error")) and not result.get("analysis_complete")


def _ends_turn(result):
    return isinstance(result, dict) and result.get("analysis_complete") is True and bool(result.get("final_answer"))


CALLS = [
    ("create_data", {"title": "Distinct platforms", "interpreted_prompt": "SELECT DISTINCT platform FROM orders"}),
    ("inspect_data", {"user_prompt": "Preview total spend per customer", "tables_by_source": [{"tables": ["Invoice"]}]}),
    ("create_artifact", {"title": "Sales", "prompt": "Dashboard with a country filter", "visualization_ids": ["v1", "v2"]}),
    ("stop_sub_agent", {"sub_agent_id": "abc", "reason": "duplicate"}),
]


@pytest.mark.parametrize("tool,args", CALLS)
def test_an_equivalent_call_is_refused_once_it_already_succeeded_enough_times(tool, args):
    guard = LoopGuard()
    for _ in range(REPEAT_BLOCK_AT - 1):
        assert _ok(guard, tool, args) is None
    result = _ok(guard, tool, dict(args))
    assert _refused(result)
    assert tool in result["summary"]


def test_relabelled_and_respelled_calls_count_as_the_same_request():
    guard = LoopGuard()
    variants = [
        {"title": "Revenue by genre", "interpreted_prompt": "Total revenue per genre, top 10.", "visualization_type": "bar_chart"},
        {"title": "הכנסות לפי ז’אנר", "interpreted_prompt": "  total REVENUE per   genre, top 10", "visualization_type": "bar_chart"},
        {"title": "Genre revenue v3", "interpreted_prompt": "Total revenue per genre, top 10", "visualization_type": "bar_chart",
         "parameters": None},
    ]
    assert _ok(guard, "create_data", variants[0]) is None
    assert _ok(guard, "create_data", variants[1]) is None
    assert _refused(_ok(guard, "create_data", variants[2]))


def test_different_requests_are_never_refused():
    guard = LoopGuard()
    for genre_limit in range(1, 3 * REPEAT_BLOCK_AT):
        args = {"title": "Revenue by genre", "interpreted_prompt": f"Total revenue per genre, top {genre_limit}"}
        assert _ok(guard, "create_data", args) is None


@pytest.mark.parametrize("tool,make", [
    ("create_data", lambda v: {"interpreted_prompt": "Revenue for one country",
                               "parameters": [{"name": "country", "type": "string", "default": v}]}),
    ("inspect_data", lambda v: {"user_prompt": "Preview the orders", "code": f"df[df.status == '{v}'].head()"}),
    ("execute_sql", lambda v: {"sql": f"SELECT * FROM orders WHERE platform = '{v}'"}),
    ("describe_tables", lambda v: {"tables": [v]}),
])
def test_values_that_differ_only_in_case_are_different_calls(tool, make):
    guard = LoopGuard()
    for value in ["web", "Web", "WEB", "wEb"]:
        assert _ok(guard, tool, make(value)) is None
    # The very same value is still a repeat.
    assert _ok(guard, tool, make("web")) is None
    assert _refused(_ok(guard, tool, make("web")))


def test_a_retry_after_a_failure_is_not_a_repeat():
    guard = LoopGuard()
    args = {"title": "Distinct platforms", "interpreted_prompt": "SELECT DISTINCT platform FROM orders"}
    for _ in range(3):
        assert guard.check("create_data", args) is None
        assert guard.record("create_data", args, {"error": {"message": "no tables"}}, failed=True) is None
    # Only now does it succeed; the failures do not count toward the limit.
    for _ in range(REPEAT_BLOCK_AT - 1):
        assert _ok(guard, "create_data", args) is None
    assert _refused(_ok(guard, "create_data", args))


@pytest.mark.parametrize("change", [
    ("add_parameter", {"query_id": "q1", "parameter": {"name": "country"}}),
    ("edit_instruction", {"instruction_id": "i1", "text": "revenue excludes refunds"}),
    ("set_report_agents", {"agent_ids": ["a2"]}),
])
def test_a_rerun_after_something_it_reads_changed_still_runs(change):
    guard = LoopGuard()
    args = {"query_id": "q1"}
    for _ in range(REPEAT_BLOCK_AT - 1):
        assert _ok(guard, "read_query", args) is None
    assert _ok(guard, *change) is None
    assert _ok(guard, "read_query", args) is None


def test_alternating_between_two_calls_is_refused_on_the_fourth_step():
    guard = LoopGuard()
    a = ("describe_tables", {"tables": ["orders"]})
    b = ("inspect_data", {"user_prompt": "first rows of orders"})
    assert _ok(guard, *a) is None
    assert _ok(guard, *b) is None
    assert _ok(guard, *a) is None
    assert _refused(_ok(guard, *b))


def test_revisiting_a_call_after_other_work_is_not_a_cycle():
    guard = LoopGuard()
    a = ("describe_tables", {"tables": ["orders"]})
    assert _ok(guard, *a) is None
    assert _ok(guard, "inspect_data", {"user_prompt": "first rows"}) is None
    assert _ok(guard, "create_data", {"interpreted_prompt": "orders per day"}) is None
    assert _ok(guard, *a) is None
    assert _ok(guard, "inspect_data", {"user_prompt": "first rows"}) is None


def test_the_intervention_after_a_refusal_ends_the_turn_honestly():
    guard = LoopGuard()
    args = {"interpreted_prompt": "SELECT DISTINCT platform FROM orders"}
    for _ in range(REPEAT_BLOCK_AT - 1):
        _ok(guard, "create_data", args)
    results = [_ok(guard, "create_data", args) for _ in range(STOP_AFTER_INTERVENTIONS)]
    assert all(_refused(r) for r in results[:-1])
    final = results[-1]
    assert _ends_turn(final)
    assert "create_data" in final["final_answer"]
    # The refused call is still reported as not executed, never as a success.
    assert final.get("error")


def _query_output(sql):
    return {"executed_queries": [sql], "code": f"sql = '''{sql}'''"}


def test_the_same_produced_query_under_different_wording_is_flagged():
    guard = LoopGuard()
    sql = "SELECT date(InvoiceDate) AS d, SUM(Total) FROM Invoice GROUP BY d"
    prompts = ["Daily revenue", "Revenue by genre with country filter", "Genre revenue, top 10 bar chart"]
    results = []
    for i, prompt in enumerate(prompts[:SAME_QUERY_WARN_AT]):
        args = {"title": f"t{i}", "interpreted_prompt": prompt}
        assert guard.check("create_data", args) is None
        # Whitespace of the generated SQL varies between generations.
        produced = sql if i % 2 == 0 else "  " + sql.replace(" ", "\n    ")
        results.append(guard.record("create_data", args, {"summary": "ok"}, _query_output(produced)))
    assert results[:-1] == [None] * (SAME_QUERY_WARN_AT - 1)
    assert results[-1] and results[-1].get("repeat_warning")
    assert not results[-1].get("analysis_complete")
    # Producing it yet again ends the turn.
    again = guard.record("create_data", {"interpreted_prompt": "once more"}, {"summary": "ok"}, _query_output(sql))
    assert _ends_turn(again)


@pytest.mark.parametrize("where", ["input", "output"])
def test_one_query_behind_several_different_widgets_is_not_flagged(where):
    # A dashboard: KPI, bar, table and line chart, all over the same query.
    guard = LoopGuard()
    sql = "SELECT strftime('%Y-%m', InvoiceDate) AS month, BillingCountry, SUM(Total) AS revenue FROM Invoice GROUP BY 1, 2"
    for kind in ["metric_card", "bar_chart", "table", "line_chart"]:
        args = {"title": f"Revenue {kind}", "interpreted_prompt": f"Revenue by month and country as a {kind}"}
        output = _query_output(sql)
        if where == "input":
            args["visualization_type"] = kind
        else:
            output["data_model"] = {"type": kind}
        assert guard.check("create_data", args) is None
        assert guard.record("create_data", args, {"summary": "ok"}, output) is None
    assert guard.interventions == 0


def test_the_same_query_with_other_parameter_values_is_not_flagged():
    guard = LoopGuard()
    for country in ["Brazil", "Canada", "France", "brazil", "BRAZIL"]:
        sql = f"SELECT SUM(Total) FROM Invoice WHERE BillingCountry = '{country}'"
        args = {"interpreted_prompt": "revenue for the selected country", "params": {"country": country}}
        assert guard.check("create_data", args) is None
        assert guard.record("create_data", args, {"summary": "ok"}, _query_output(sql)) is None


@pytest.mark.parametrize("tool,args", [
    ("wait", {"seconds": 30}),
    ("read_sub_agent", {"sub_agent_id": "s1"}),
    ("edit_artifact", {"artifact_id": "a1", "prompt": "Fix the errors the validation reported"}),
    ("browser_snapshot", {"session_id": "b1"}),
])
def test_polling_and_self_changing_tools_are_never_refused(tool, args):
    guard = LoopGuard()
    for _ in range(3 * REPEAT_BLOCK_AT):
        assert _ok(guard, tool, args) is None


def test_a_sub_agent_is_told_to_finish_before_its_turn_is_ended():
    guard = LoopGuard(is_sub_agent=True)
    args = {"note": "same finding"}
    for _ in range(REPEAT_BLOCK_AT - 1):
        _ok(guard, "create_note", args)
    for _ in range(STOP_AFTER_INTERVENTIONS - 1):
        assert _refused(_ok(guard, "create_note", args))
    nudge = _ok(guard, "create_note", args)
    assert _refused(nudge) and "finish_subtask" in nudge["summary"]
    assert _ends_turn(_ok(guard, "create_note", args))


def test_a_higher_threshold_allows_more_iterations():
    guard = LoopGuard(block_at=REPEAT_BLOCK_AT + 5)
    args = {"interpreted_prompt": "orders per day"}
    for _ in range(REPEAT_BLOCK_AT + 4):
        assert _ok(guard, "create_data", args) is None
    assert _refused(_ok(guard, "create_data", args))
