"""Per-column number display for tables (create_data `column_formats`).

Contract: when the user asks how a table's numbers should look ("commas, no
decimals"), the planner passes `column_formats`; the table's stored view
carries them as `columnFormats` and the data stays raw. A malformed value is
dropped, never fails the query, and a name that isn't a result column is
reported back instead of vanishing. No request → the view is unchanged.
"""
import pytest

from app.ai.tools.implementations.create_data import (
    apply_table_column_formats,
    build_view_from_data_model,
    sanitize_column_formats,
)
from app.ai.tools.schemas.create_data import CreateDataInput
from app.schemas.view_schema import ViewSchema

COLUMNS = [
    {"field": "revenue", "headerName": "הכנסות"},
    {"field": "share_pct", "headerName": "Share %"},
    {"field": "customer", "headerName": "Customer"},
]


def _input(**kw):
    return CreateDataInput(title="t", interpreted_prompt="p", source_file_ids=["f"], **kw)


@pytest.mark.parametrize("spec, expected", [
    ({"format": "number", "decimals": 0}, {"format": "number", "decimals": 0}),
    ({"format": "currency", "currency": "ils", "decimals": 2}, {"format": "currency", "currency": "ILS", "decimals": 2}),
    ({"currency": "EUR"}, {"format": "currency", "currency": "EUR"}),
    ({"format": "percent", "decimals": "1"}, {"format": "percent", "decimals": 1}),
    ({"format": "number", "grouping": False}, {"format": "number", "grouping": False}),
    ({"decimals": 99}, {"format": "number", "decimals": 6}),
    ({"decimals": -3}, {"format": "number", "decimals": 0}),
    ({"format": "bogus", "decimals": 1.5, "currency": "dollars", "grouping": "no"}, {"format": "number"}),
    ({"format": "number", "currency": "USD"}, {"format": "number"}),
])
def test_each_column_spec_is_reduced_to_safe_values(spec, expected):
    formats, unknown = sanitize_column_formats({"revenue": spec}, COLUMNS)
    assert formats == {"revenue": expected}
    assert unknown == []


def test_columns_match_by_field_or_header_and_unknown_names_are_reported():
    formats, unknown = sanitize_column_formats(
        {"הכנסות": {"decimals": 0}, "SHARE %": {"format": "percent"}, "profit": {"decimals": 0}},
        COLUMNS,
    )
    assert set(formats) == {"revenue", "share_pct"}  # keyed by field, what cells are keyed by
    assert unknown == ["profit"]


INFO = {"revenue": {"dtype": "float64"}, "share_pct": {"dtype": "int64"}, "customer": {"dtype": "object"}}


def test_wildcard_formats_every_numeric_column_and_a_named_column_overrides_it():
    formats, unknown = sanitize_column_formats(
        {"*": {"decimals": 0}, "share_pct": {"format": "percent", "decimals": 1}}, COLUMNS, INFO,
    )
    assert formats == {
        "revenue": {"format": "number", "decimals": 0},
        "share_pct": {"format": "percent", "decimals": 1},
    }  # the text column is never formatted
    assert unknown == []


def test_wildcard_without_column_types_formats_nothing():
    assert sanitize_column_formats({"*": {"decimals": 0}}, COLUMNS, None) == ({}, [])


# The planner names a column before the code that names it runs (seen live:
# it asked for "revenue", the query returned "Total Revenue").
@pytest.mark.parametrize("key, field", [
    ("revenue", "total_revenue"),
    ("Total Revenue", "total_revenue"),
    ("TOTAL_REVENUE", "total_revenue"),
    ("revenue_total_usd", None),  # no column contains it, nor it a column
])
def test_a_key_contained_in_one_column_name_matches_it(key, field):
    cols = [{"field": "total_revenue", "headerName": "Total Revenue"}, {"field": "country", "headerName": "Country"}]
    formats, unknown = sanitize_column_formats({key: {"decimals": 0}}, cols)
    assert (list(formats) == [field]) if field else (formats == {} and unknown == [key])


def test_an_ambiguous_key_is_reported_not_guessed():
    cols = [{"field": "revenue_2024"}, {"field": "revenue_2025"}]
    assert sanitize_column_formats({"revenue": {"decimals": 0}}, cols) == ({}, ["revenue"])


def test_formats_requested_tell_the_code_to_keep_numbers_numeric():
    # Seen live: "format numbers with thousands separators" leaked into the
    # codegen prompt and the code returned f"{x:,}" strings.
    from app.ai.tools.implementations.create_data import COLUMN_FORMATS_CODE_DIRECTIVE as d
    assert "raw numeric dtype" in d and "never turn numbers into strings" in d
    assert "takes precedence" in d


@pytest.mark.parametrize("raw", [None, {}, "x", ["revenue"]])
def test_nothing_requested_means_no_formats(raw):
    assert sanitize_column_formats(raw, COLUMNS) == ({}, [])


@pytest.mark.parametrize("raw, expected", [
    ('{"revenue": {"decimals": 0}}', {"revenue": {"decimals": 0}}),  # JSON text from small models
    ("not json", None),
    ([1, 2], None),
    ({"revenue": "0 decimals"}, None),
    (None, None),
])
def test_tool_input_accepts_json_text_and_never_rejects_a_bad_value(raw, expected):
    assert _input(column_formats=raw).column_formats == expected


def test_formats_are_stored_on_a_table_view_and_survive_reading_it_back():
    view = build_view_from_data_model({"type": "table"}, title="t").model_dump(exclude_none=True)
    formats, _ = sanitize_column_formats({"revenue": {"format": "number", "decimals": 0}}, COLUMNS)
    apply_table_column_formats(view, formats)
    assert view["view"]["columnFormats"] == {"revenue": {"format": "number", "decimals": 0}}
    # The stored view is read back through ViewSchema (visualization API).
    reread = ViewSchema.model_validate(view).model_dump(exclude_none=True)
    assert reread["view"]["columnFormats"] == {"revenue": {"format": "number", "decimals": 0}}


def test_no_formats_leaves_the_table_view_as_before():
    view = build_view_from_data_model({"type": "table"}, title="t").model_dump(exclude_none=True)
    before = dict(view["view"])
    apply_table_column_formats(view, {})
    assert view["view"] == before and "columnFormats" not in view["view"]


def test_formats_never_attach_to_a_chart_view():
    view = {"version": "v2", "view": {"type": "bar_chart"}}
    apply_table_column_formats(view, {"revenue": {"format": "number"}})
    assert "columnFormats" not in view["view"]
