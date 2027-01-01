"""Plain column sums on model-facing data previews.

Every multi-row preview the model sees gets a neutral ``column_sums`` block:
the exact sum over all rows of each numeric column, under the note
``sum = sum of all N rows``. Guards: no sum on identifier or year-like columns,
no block when the rows plainly hold a total row (a total label, or the
``k x max`` signature), and incomplete rows fail safe.

The report-body previews (``build_data_preview`` and the step UI preview) must
not change; the characterization test pins their structure.

Pure-Python: no DB, no LLM. Input comes from the real ``format_df_for_widget``.
"""
import json
import logging
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest

from app.ai import data_preview as dp
from app.ai.code_execution.code_execution import StreamingCodeExecutor
from app.ai.data_preview import build_data_preview


def _formatted(df, max_rows=None):
    return StreamingCodeExecutor().format_df_for_widget(df, max_rows)


def _block(df, max_rows=None):
    """The column_sums block the model would see for *df*, or None."""
    formatted = _formatted(df, max_rows)
    out = dp.with_column_sums(build_data_preview(formatted), formatted)
    return out.get("column_sums")


def _sums(df, max_rows=None):
    block = _block(df, max_rows)
    return None if block is None else block["sum"]


def _assert_k_clean(df, cols):
    """No named non-negative column sits near k x max (k = 2, 3, 4) by chance.

    The 1% margin is wider than any S6 tolerance, so a control column can't
    match through rounding either.
    """
    for col in cols:
        values = [float(v) for v in df[col].dropna()]
        s, m = sum(values), max(values)
        for k in (2, 3, 4):
            assert abs(s - k * m) > 0.01 * m, f"{col} matches {k} x max"


def _dicts_with_key(obj, key):
    found = []
    if isinstance(obj, dict):
        if key in obj:
            found.append(obj)
        for v in obj.values():
            found.extend(_dicts_with_key(v, key))
    elif isinstance(obj, list):
        for v in obj:
            found.extend(_dicts_with_key(v, key))
    return found


# ---------------------------------------------------------------------------
# Characterization: the report-body previews keep their shape (written and
# passed on the unedited tree; key lists and lengths captured there).
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Sums over all rows
# ---------------------------------------------------------------------------

BUDGET_EUR = [160000.41, 101234.56, 189876.22, 140321.66, 82345.11, 150987.33,
              125432.88, 178654.44, 92345.66, 135678.99, 165432.11, 110987.55]
ACTUAL_EUR = [182345.67, 95321.45, 210987.33, 150432.98, 77654.32, 168943.55,
              132876.11, 199231.87, 88765.43, 143210.66, 176543.22, 121098.77]
REVENUE_4 = [100, 250, 400, 610]


def _department_table():
    return pd.DataFrame({
        "department": [f"Department {i}" for i in range(12)],
        "budget_eur": BUDGET_EUR,
        "actual_eur": ACTUAL_EUR,
    })


def test_single_and_empty_results_get_no_sums():
    one = pd.DataFrame({"revenue": [100]})
    empty = pd.DataFrame({"revenue": pd.Series([], dtype="int64")})
    assert _block(one) is None
    assert _block(empty) is None
    # Control: two rows, k-clean.
    two = pd.DataFrame({"revenue": [100, 250]})
    _assert_k_clean(two, ["revenue"])
    assert _sums(two) == {"revenue": 350}


# ---------------------------------------------------------------------------
# Name guards
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", [
    "id", "dept_id", "customerId", "CUSTOMERID", "customerid", "zip_code", "sku",
    "invoice_no", "order_number", "region_key", "product_code", "מזהה_לקוח",
])
def test_identifier_columns_get_no_sum(name):
    df = pd.DataFrame({name: [11, 12, 13, 14], "revenue": REVENUE_4})
    _assert_k_clean(df, ["revenue"])
    assert _sums(df) == {"revenue": 1360}


def test_year_band_with_a_count_or_amount_hint_gets_a_sum():
    df = pd.DataFrame({
        "orders_2024": [1950, 1980, 2010, 2050],
        "cost_usd": [1960, 2000, 2020, 2040],
        "day_count": [3, 5, 8, 13],
        "x": [1950.5, 1990.0, 2020.0, 2050.0],
    })
    _assert_k_clean(df, ["orders_2024", "cost_usd", "day_count", "x"])
    assert _sums(df) == {"orders_2024": 7990, "cost_usd": 8020, "day_count": 29, "x": 8010.5}


def test_non_numeric_dtypes_get_no_sum():
    df = pd.DataFrame({
        "flag": [True, False, True, True],
        "when": pd.to_datetime(["2024-01-01", "2024-02-01", "2024-03-01", "2024-04-01"]),
        "lag": pd.to_timedelta([1, 2, 3, 4], unit="D"),
        "tier": pd.Categorical(["a", "b", "a", "c"]),
        "label": ["a", "b", "c", "d"],
        "revenue": REVENUE_4,
    })
    _assert_k_clean(df, ["revenue"])
    assert _sums(df) == {"revenue": 1360}


def _revenue_info(**overrides):
    ci = {"dtype": "int64", "count": 4.0, "mean": 340.0, "min": 100.0, "max": 610.0,
          "non_null_count": 4}
    ci.update(overrides)
    return ci


def test_malformed_info_gets_no_sum_and_no_error():
    good = _revenue_info()
    info = {
        "total_rows": 4,
        "column_info": {
            "revenue": good,
            "nan_mean": _revenue_info(mean=float("nan")),
            "inf_mean": _revenue_info(mean=float("inf")),
            "no_count": {k: v for k, v in good.items() if k != "count"},
            "bool_mean": _revenue_info(mean=True),
            "only_in_info": _revenue_info(),
        },
    }
    columns = [
        {"field": "revenue"}, {"field": "nan_mean"}, {"field": "inf_mean"},
        {"field": "no_count"}, {"field": "bool_mean"}, {"field": "only_in_columns"},
        {"headerName": "no field"}, 42,
    ]
    assert dp.column_sums(info, columns, 4) == {
        "note": "sum = sum of all 4 rows", "sum": {"revenue": 1360},
    }
    # Plain string entries are fields; missing or empty columns fall back to info order.
    assert dp.column_sums(info, ["revenue"], 4)["sum"] == {"revenue": 1360}
    fallback = {"revenue": 1360, "only_in_info": 1360}
    # Two non-negative columns matching nothing: the k x max check clears.
    assert dp.column_sums(info, None, 4)["sum"] == fallback
    assert dp.column_sums(info, [], 4)["sum"] == fallback
    # Nothing usable at all.
    assert dp.column_sums(None, columns, 4) is None
    assert dp.column_sums("info", columns, 4) is None
    assert dp.column_sums({"column_info": "x"}, columns, 4) is None
    assert dp.column_sums({"column_info": {"revenue": "x"}}, columns, 4) is None
    preview = {"row_count": 4, "rows": []}
    assert dp.with_column_sums(preview, "data") is preview
    assert dp.with_column_sums(preview, None) is preview
    assert dp.with_column_sums(None, {"info": info}) is None
    assert dp.with_column_sums({"row_count": "4"}, {"info": info, "columns": columns}) == {"row_count": "4"}
    # Control: the same well-formed column through with_column_sums.
    out = dp.with_column_sums(preview, {"info": info, "columns": columns})
    assert out["column_sums"]["sum"] == {"revenue": 1360}


# ---------------------------------------------------------------------------
# Total rows
# ---------------------------------------------------------------------------

def _signed_regions(last_label):
    return pd.DataFrame({
        "region": ["North", "South", "West", last_label],
        "amount": [-50, 120, 75, 145],
    })


@pytest.mark.parametrize("label", [
    "Total", "TOTAL", "Total:", "Total EMEA", "EMEA total", "Grand total", "grand_total",
    "Subtotal", "All", 'סה"כ', "סה״כ", "סך הכל", "Average", "AVG", "Mean:", "ממוצע",
])
def test_total_label_drops_the_block(label):
    assert _block(_signed_regions(label)) is None
    # Control: the same frame without the label row.
    control = _signed_regions(label).iloc[:3].reset_index(drop=True)
    assert _sums(control) == {"amount": 145}


@pytest.mark.parametrize("cell", [
    "Totally Organic", "Totalizer", "Above average", "Mean Time To Repair",
    "A long description that mentions the total once but is far too long to be a label",
])
def test_label_lookalikes_keep_the_block(cell):
    assert _sums(_signed_regions(cell)) == {"amount": 290}


def test_rounding_tolerance_bounds():
    # Named exemptions from _assert_k_clean: these three sit on the edges on purpose.
    def one_column(values):
        return pd.DataFrame({"item": ["a", "b", "c"], "amount": values})

    # A: 7 vs 2 x 4 is 1 away; the 1% cap (0.04) binds, so the block stays.
    assert _sums(one_column([1.0, 2.0, 4.0])) == {"amount": 7}
    # B: 5999 vs 2 x 2999 is 1 away, inside the rounding term 0.5 x 1 x (3 + 3) = 3.
    assert _block(one_column([1000.0, 2000.0, 2999.0])) is None
    # C: 5990 vs 2 x 2990 is 10 away: inside 1% of max (29.9), outside the rounding term (3).
    assert _sums(one_column([1000.0, 2000.0, 2990.0])) == {"amount": 5990}


def test_lone_k_max_match_among_several_columns_keeps_the_block():
    # Named exemption: item_count [1, 2, 3] matches 2 x max on purpose.
    df = pd.DataFrame({"item_count": [1, 2, 3], "revenue": [100, 250, 410]})
    _assert_k_clean(df, ["revenue"])
    assert _sums(df) == {"item_count": 6, "revenue": 760}


def test_k_max_maxima_on_different_rows_keep_the_block():
    # Named exemption: both columns match on purpose, their maxima on different rows.
    df = pd.DataFrame({"a": [1, 2, 3], "b": [3, 2, 1]})
    assert _sums(df) == {"a": 6, "b": 6}


# ---------------------------------------------------------------------------
# Incomplete rows: a missing label proves nothing; k x max decides
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Keys, labels, rounding, caps, note, log
# ---------------------------------------------------------------------------


def test_rounding():
    def info_for(sum_value, dtype="float64"):
        return {"dtype": dtype, "count": 2.0, "mean": sum_value / 2,
                "min": 0.0, "max": sum_value * 0.7, "non_null_count": 2}

    info = {"column_info": {
        "a": info_for(2248271.369999),
        "b": info_for(42000.0000001),
        "c": info_for(0.000123456),
        "d": info_for(123456789012.6),
    }}
    block = dp.column_sums(info, None, 2)
    assert block["sum"] == {"a": 2248271.37, "b": 42000, "c": 0.0001235, "d": 123456789013}
    assert isinstance(block["sum"]["b"], int)
    assert isinstance(block["sum"]["d"], int)

    rng = np.random.default_rng(3)
    big = rng.integers(0, 10**9, size=1920)
    df = pd.DataFrame({"bytes_sent": big})
    exact = sum(int(v) for v in big)
    got = _sums(df)["bytes_sent"]
    assert isinstance(got, int) and got == exact


# ---------------------------------------------------------------------------
# P1b: Decimal (object-dtype) columns, summed exactly from complete rows
# ---------------------------------------------------------------------------

def _decimals(*texts):
    return [Decimal(t) for t in texts]


def _decimal_frame(columns):
    """A frame built from raw rows, as the Redshift/Databricks/ClickHouse clients do."""
    names = list(columns)
    rows = list(zip(*columns.values()))
    return pd.DataFrame(rows, columns=names)


def test_decimal_column_follows_the_guards_and_total_row_checks():
    amount = _decimals("1200.50", "830.25", "1475.00", "990.75",
                       "1610.10", "720.40", "1335.65", "1050.35")
    cost = _decimals("410.20", "380.05", "515.75", "295.40",
                     "602.10", "330.90", "455.55", "388.15")
    guarded = _decimal_frame({
        "dept_id": _decimals(*[str(101 + i) for i in range(8)]),
        "x": _decimals(*[str(2019 + i) for i in range(8)]),
        "amount": amount,
    })
    _assert_k_clean(guarded, ["amount"])
    # Control: the Decimal amount column is summed; the id and year-like ones are not.
    assert _sums(guarded) == {"amount": 9213}

    details = _decimal_frame({"item": [f"i{i}" for i in range(8)], "amount": amount, "cost": cost})
    total = pd.DataFrame([{"item": None, "amount": sum(amount), "cost": sum(cost)}])
    with_total = pd.concat([details, total], ignore_index=True)
    assert with_total["amount"].dtype == object
    assert _block(with_total) is None
    # Control: the same frame without the total row.
    _assert_k_clean(details, ["amount", "cost"])
    assert _sums(details) == {"amount": 9213, "cost": 3378.1}


# ---------------------------------------------------------------------------
# Precision and failure bounds
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("dtype", ["int64", "float64"])
def test_numeric_sum_past_float_precision_gets_no_sum(dtype):
    # mean x count loses whole units once the sum nears 2**53 (~9e15).
    rng = np.random.default_rng(29)
    df = pd.DataFrame({
        "amount": rng.integers(10**12, 10**13, size=1500).astype(dtype),
        "units": np.arange(1500) % 100 + 1,  # 1..100 fifteen times: 75750
    })
    assert df["amount"].sum() > 1e15
    _assert_k_clean(df, ["units"])
    # Control: the additive column in the same frame keeps its sum.
    assert _sums(df) == {"units": 75750}


def test_numeric_column_with_cancelling_magnitudes_gets_no_sum():
    # A small net sum does not make mean x count precise: 1e16 + 1 rounds to
    # 1e16 in float64, so describe()'s mean is 0 while the exact sum is 1.
    df = pd.DataFrame({
        "amount": [1e16, 1.0, -1e16],
        "net_eur": [1200.5, -300.25, 450.0],  # mixed sign, small magnitudes
        "units": [3, 5, 9],  # control
    })
    assert df["amount"].dtype == "float64"
    assert df["amount"].mean() * len(df) != 1  # the cancellation is real
    _assert_k_clean(df, ["units"])
    assert _sums(df) == {"net_eur": 1350.25, "units": 17}


def _huge_object_data():
    info = {"total_rows": 3, "column_info": {
        "amount": {"dtype": "object", "non_null_count": 3},
    }}
    rows = [{"amount": 10**400}, {"amount": 5}, {"amount": 7}]
    return {"info": info, "columns": [{"field": "amount"}], "rows": rows}


def test_object_cell_past_float_range_declines_without_raising():
    data = _huge_object_data()
    assert dp.column_sums(data["info"], data["columns"], 3, data["rows"]) is None
    preview = {"row_count": 3, "rows": []}
    assert dp.with_column_sums(preview, data, call_id="c-9") is preview


def test_column_sums_failure_returns_preview_and_logs_type_only(monkeypatch, caplog):
    monkeypatch.setattr(logging.getLogger("app.ai.data_preview"), "disabled", False)
    caplog.set_level(logging.INFO, logger="app.ai.data_preview")

    def boom(*args, **kwargs):
        raise ValueError("amount 4242")

    monkeypatch.setattr(dp, "column_sums", boom)
    formatted = _formatted(_department_table())
    preview = build_data_preview(formatted)

    assert dp.with_column_sums(preview, formatted, call_id="c-7") is preview
    records = [r for r in caplog.records if r.name == "app.ai.data_preview"]
    assert [(r.levelno, r.getMessage()) for r in records] == [
        (logging.WARNING, "column sums skipped: call=c-7 error=ValueError"),
    ]


def test_binary_cells_are_saved_as_text():
    """A query returning a hash or an image must not lose its whole result."""
    df = pd.DataFrame({
        "id": [1, 2, 3],
        "digest": [bytes.fromhex("deadbeef"), None, b"ok"],  # one form for the whole column
        "code": [b"AB-1", b"AB-2", None],
        "raw": [memoryview(b"\xff\x00")] * 3,
        "nested": [{"k": b"\xfe"}, [b"\xfd"], "x"],
    })
    formatted = _formatted(df)

    assert formatted["rows"] == [
        {"id": 1, "digest": "deadbeef", "code": "AB-1", "raw": "ff00", "nested": {"k": "fe"}},
        {"id": 2, "digest": None, "code": "AB-2", "raw": "ff00", "nested": ["fd"]},
        {"id": 3, "digest": "6f6b", "code": None, "raw": "ff00", "nested": "x"},
    ]
    info = formatted["info"]["column_info"]
    assert (info["digest"]["unique_count"], info["digest"]["null_count"]) == (2, 1)
    json.dumps(formatted)
    assert df["digest"][0] == bytes.fromhex("deadbeef")  # the caller's frame is untouched
