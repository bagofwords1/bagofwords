"""What a watch's rule means, and when it trips (app/services/watch_rules.py)."""
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from app.services.watch_rules import (
    EVENT_NORMAL, EVENT_PROBLEM, EVENT_REMINDER, EVENT_TRIPPED, Outcome, RuleError, State,
    advance, evaluate, fixed_dates, inspect_columns,
)

NOW = datetime(2026, 5, 20, 12, tzinfo=timezone.utc)


def _cond(column, type_, op, value=None, **extra):
    return {"column": column, "type": type_, "op": op, "value": value, **extra}


def _matched(df, *conditions, rows="any", match="all"):
    return evaluate({"rows": rows, "match": match, "conditions": list(conditions)}, df, NOW).matched


ORDERS = pd.DataFrame({
    "day": ["2026-05-18", "2026-05-20", "2026-05-19"],
    "orders": [1200, 800, 1000],
    "region": ["North", None, "South"],
    "late": [False, True, None],
})


def test_column_types_come_from_the_values():
    df = pd.DataFrame({"n": ["1", "2"], "d": ["2026-01-02", "2026-01-03 10:00"], "b": [True, None],
                       "x": pd.array([1, None], dtype="object"), "empty": [None, None]})
    assert {c["name"]: c["type"] for c in inspect_columns(df)} == {
        "n": "text", "d": "date", "b": "bool", "x": "number", "empty": "text"}
    # Without a value the type is only a guess.
    assert [c["name"] for c in inspect_columns(df) if c["empty"]] == ["empty"]


@pytest.mark.parametrize("op,value,expected", [
    ("lt", 801, True), ("lt", 800, False), ("gt", 1199, True), ("gt", 1200, False),
    ("eq", 1000, True), ("eq", 999, False),
])
def test_number_conditions_on_any_row(op, value, expected):
    assert _matched(ORDERS, _cond("orders", "number", op, value)) is expected


def test_which_rows_are_read():
    below = _cond("orders", "number", "lt", 1000)
    assert _matched(ORDERS, below, rows="latest") is True  # the newest day, not the last row
    assert _matched(ORDERS, below, rows="sum") is False
    assert _matched(ORDERS, _cond("orders", "number", "eq", 1000), rows="avg") is True


def test_all_conditions_are_read_on_the_same_row():
    low, south = _cond("orders", "number", "lt", 1000), _cond("region", "text", "eq", "south")
    assert _matched(ORDERS, low, south) is False
    assert _matched(ORDERS, low, south, match="any") is True


@pytest.mark.parametrize("op", ["ne", "not_contains"])
def test_an_empty_value_never_matches(op):
    df = pd.DataFrame({"region": [None, "South"]})
    assert _matched(df, _cond("region", "text", op, "south")) is False


@pytest.mark.parametrize("cond,expected", [
    (_cond("day", "date", "older_than", 1, unit="days"), True),
    (_cond("day", "date", "older_than", 3, unit="days"), False),
    (_cond("day", "date", "before", "2026-05-18"), False),
    (_cond("day", "date", "after", "2026-05-19"), True),
    (_cond("day", "date", "after", "2026-05-20"), False),
    (_cond("late", "bool", "is_true"), True),
])
def test_dates_and_yes_no(cond, expected):
    assert _matched(ORDERS, cond) is expected


def test_no_rows_or_only_empty_values_is_no_answer():
    below = _cond("orders", "number", "lt", 1)
    assert _matched(ORDERS.head(0), below) is None
    assert _matched(pd.DataFrame({"orders": [None, None]}), below) is None
    has_rows = {"has_rows": True}
    assert evaluate(has_rows, ORDERS).matched is True
    assert evaluate(has_rows, ORDERS.head(0)).matched is False


@pytest.mark.parametrize("df,code", [
    (pd.DataFrame({"other": [1]}), "column_missing"),
    (pd.DataFrame({"orders": ["n/a"]}), "column_type"),
])
def test_a_changed_result_is_an_error_not_a_match(df, code):
    with pytest.raises(RuleError) as e:
        evaluate({"conditions": [_cond("orders", "number", "lt", 5)]}, df)
    assert e.value.code == code


def _play(outcomes, **options):
    """The events of a run of hourly checks: True/False/None(no data)/'error'."""
    state, events, now = State("waiting"), [], datetime(2026, 1, 1)
    for o in outcomes:
        state, event = advance(state, None if o == "error" else Outcome(o), now, **options)
        events.append(event)
        now += timedelta(hours=1)
    return events


def test_tells_once_per_trip_and_again_after_normal():
    assert _play([True, True, False, False, True]) == [EVENT_TRIPPED, None, EVENT_NORMAL, None, EVENT_TRIPPED]


def test_trips_after_matches_in_a_row():
    assert _play([True, False, True, True, True], trip_after=2) == [None, None, None, EVENT_TRIPPED, None]


@pytest.mark.parametrize("gap", [None, "error"])
def test_no_answer_never_counts_as_back_to_normal(gap):
    assert _play([True, gap, True, False]) == [EVENT_TRIPPED, None, None, EVENT_NORMAL]


def test_problem_is_told_once_after_three_in_a_row():
    assert _play(["error", None, True, "error", "error", "error", "error"]) == [
        None, None, EVENT_TRIPPED, None, None, EVENT_PROBLEM, None]


def test_reminds_while_tripped():
    assert _play([True] * 6, remind_every_hours=2) == [EVENT_TRIPPED, None, EVENT_REMINDER, None, EVENT_REMINDER, None]


def test_fixed_dates_ignore_open_bounds_and_comments():
    code = "# from 2026-01-01\nsql = \"where day >= '2026-04-01' and day > '1970-01-01'\""
    assert fixed_dates(code) == ["2026-04-01"]
    assert fixed_dates("date('now', '-7 day')", {"since": "2026-02-03"}) == ["2026-02-03"]
