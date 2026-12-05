"""The shape a type change may break in a dashboard's result (not its values).

``compare_shape`` compares a step's stored result with a fresh run: a failed
run is handled by the caller; here, columns gone, a real type change, empty
values that were not there, and a sort order lost. Values that merely moved
with the data, and harmless widenings, are not changes.
"""
from app.services.dashboard_type_check import (
    COLUMN_MISSING,
    DTYPE_CHANGED,
    NULLS_APPEARED,
    SORT_BROKEN,
    compare_shape,
    sort_keys,
)


def frame(rows, dtypes, nulls=None):
    columns = list(dtypes)
    return {
        "rows": [dict(zip(columns, r)) for r in rows],
        "columns": [{"field": c, "headerName": c} for c in columns],
        "info": {"total_rows": len(rows), "column_info": {
            c: {"dtype": t, "null_count": (nulls or {}).get(c, 0)} for c, t in dtypes.items()}},
    }


def kinds(issues):
    return sorted((i["kind"], i.get("column")) for i in issues)


def test_new_values_in_the_same_shape_are_no_change():
    old = frame([("a", 3), ("b", 1), ("c", 2)], {"region": "object", "revenue": "int64"})
    new = frame([("a", 30), ("b", 10), ("c", 99)], {"region": "object", "revenue": "int64"})
    assert compare_shape(old, new) == []


def test_a_column_no_longer_returned():
    old = frame([("a", 1)], {"region": "object", "revenue": "int64"})
    new = frame([("a",)], {"region": "object"})
    assert kinds(compare_shape(old, new)) == [(COLUMN_MISSING, "revenue")]


def test_a_number_that_became_text_is_a_type_change():
    old = frame([("a", 1)], {"region": "object", "revenue": "int64"})
    new = frame([("a", "1")], {"region": "object", "revenue": "object"})
    issues = compare_shape(old, new)
    assert kinds(issues) == [(DTYPE_CHANGED, "revenue")]
    assert (issues[0]["from"], issues[0]["to"]) == ("int64", "object")


def test_harmless_widenings_are_not_reported():
    ints = frame([("a", 1)], {"region": "object", "revenue": "int64"})
    floats = frame([("a", 1.0)], {"region": "string", "revenue": "float64"})
    assert compare_shape(ints, floats) == []


def test_int_to_float_to_hold_new_empty_values_is_reported():
    old = frame([("a", 1), ("b", 2)], {"region": "object", "revenue": "int64"})
    new = frame([("a", 1.0), ("b", None)], {"region": "object", "revenue": "float64"}, nulls={"revenue": 1})
    assert kinds(compare_shape(old, new)) == [(DTYPE_CHANGED, "revenue"), (NULLS_APPEARED, "revenue")]


def test_empty_values_where_there_were_none():
    old = frame([("a", 1), ("b", 2)], {"region": "object", "revenue": "float64"})
    new = frame([("a", 1.0), ("b", None)], {"region": "object", "revenue": "float64"}, nulls={"revenue": 1})
    assert kinds(compare_shape(old, new)) == [(NULLS_APPEARED, "revenue")]


def test_a_date_that_became_text_loses_its_order():
    old = frame([("2026-08-01", 1), ("2026-09-01", 2), ("2026-10-01", 3)],
                {"month": "datetime64[ns]", "n": "int64"})
    new = frame([("10/1/2026", 3), ("8/1/2026", 1), ("9/1/2026", 2)], {"month": "object", "n": "int64"})
    assert kinds(compare_shape(old, new, sort_by={"month"})) == [(DTYPE_CHANGED, "month"), (SORT_BROKEN, "month")]


def test_a_column_that_was_never_sorted_cannot_lose_its_order():
    old = frame([("b", 2), ("a", 9), ("c", 1)], {"region": "object", "n": "int64"})
    new = frame([("c", 5), ("a", 1), ("b", 7)], {"region": "object", "n": "int64"})
    assert compare_shape(old, new) == []


def test_nothing_to_compare_is_no_change():
    waiting = {"rows": [], "columns": [{"field": "x"}], "info": {"total_rows": 0, "needs_input": ["region"]}}
    fresh = frame([("a",)], {"x": "object"})
    assert compare_shape(None, fresh) == []
    assert compare_shape(waiting, fresh) == []


def test_numbers_that_became_text_sort_as_text():
    """ORDER BY on a text column: "10" comes before "9". Sorted as text, not
    as the numbers the reader sees."""
    old = frame([(8, "a"), (9, "b"), (10, "c")], {"rank": "int64", "name": "object"})
    new = frame([("10", "c"), ("8", "a"), ("9", "b")], {"rank": "object", "name": "object"})
    assert kinds(compare_shape(old, new, sort_by={"rank"})) == [(DTYPE_CHANGED, "rank"), (SORT_BROKEN, "rank")]


def test_a_column_in_order_by_chance_is_not_a_sort_key():
    """Rows ordered by revenue whose labels happen to be alphabetical: the
    labels' order is not judged, only the column the query orders by."""
    old = frame([("a", 30), ("b", 20), ("c", 10)], {"region": "object", "revenue": "int64"})
    new = frame([("c", 31), ("a", 21), ("b", 11)], {"region": "object", "revenue": "int64"})
    assert compare_shape(old, new, sort_by={"revenue"}) == []
    assert compare_shape(old, new) == []


def test_too_few_or_no_new_rows_say_nothing_about_order_or_types():
    old = frame([(8, "a"), (9, "b"), (10, "c")], {"rank": "int64", "name": "object"})
    two = frame([(10, "c"), (8, "a")], {"rank": "int64", "name": "object"})
    assert compare_shape(old, two, sort_by={"rank"}) == []
    empty = {"rows": [], "columns": [{"field": "rank"}, {"field": "name"}],
             "info": {"total_rows": 0, "column_info": {"rank": {"dtype": "object"}, "name": {"dtype": "object"}}}}
    assert compare_shape(old, empty, sort_by={"rank"}) == []


def test_sort_keys_come_from_order_by_or_sort_values():
    cols = ["region", "revenue", "month"]
    assert sort_keys(['SELECT region, SUM(x) AS revenue FROM t GROUP BY 1 ORDER BY revenue DESC LIMIT 5'],
                     cols) == {"revenue"}
    assert sort_keys(['df = df.sort_values("month")'], cols) == {"month"}
    assert sort_keys(['SELECT region, revenue FROM t'], cols) == set()
