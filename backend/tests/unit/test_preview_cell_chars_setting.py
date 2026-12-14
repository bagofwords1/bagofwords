"""Org setting ``llm_preview_max_cell_chars``: how many characters of one cell the
agent reads in its latest query result (create_data / run_query / read_query).

Contract:
  * default 10,000; stored values are clamped to 100-48,000 and a malformed one
    falls back to the default instead of failing the tool;
  * the latest observation honors it, so one long text field comes through whole;
  * the observation's byte budget still bounds the preview in every language —
    raising the cap never raises the size of what the model receives;
  * stats, the history digests of earlier steps and the report-card preview keep
    the fixed 1,000 (MAX_CELL_CHARS): they have no byte budget of their own.

Pure-Python: no DB, no LLM.
"""
import json

import pytest

from app.ai.data_preview import (
    DEFAULT_PREVIEW_BUDGET_BYTES,
    MAX_CELL_CHARS,
    PREVIEW_CELL_CHARS_DEFAULT,
    PREVIEW_CELL_CHARS_MAX,
    PREVIEW_CELL_CHARS_MIN,
    build_data_preview,
    clamp_stats,
    fit_row_to_budget,
    reclamp_scalar,
    resolve_preview_cell_chars,
)
from app.ai.persisted_summary import build_tool_context_summary
from app.ai.context.builders.observation_context_builder import ObservationContextBuilder
from app.ai.persisted_summary import build_step_context_summary_from_projection
from app.ai.tools.implementations.read_query import PAGE_BUDGET_BYTES, build_page
from app.models.organization_settings import OrganizationSettings
from app.schemas.organization_settings_schema import OrganizationSettingsConfig

HEBREW = "שלום עולם "  # 10 chars, 2 UTF-8 bytes each except the space


def _settings(value=...) -> OrganizationSettings:
    """Real settings model; no ``value`` leaves the key unset (schema default)."""
    config = {}
    if value is not ...:
        config["llm_preview_max_cell_chars"] = {
            "value": value, "name": "Max characters per cell for the agent", "description": "",
        }
    return OrganizationSettings(config=config)


def _one_cell(text: str, *, col: str = "notes") -> dict:
    return {
        "columns": [{"field": col}],
        "rows": [{col: text}],
        "info": {"total_rows": 1},
    }


def _utf8_size(rows) -> int:
    return len(json.dumps(rows, default=str, ensure_ascii=False).encode("utf-8"))


# ── the setting ─────────────────────────────────────────────────────────────

def test_schema_default_is_ten_thousand_and_editable():
    cfg = OrganizationSettingsConfig().llm_preview_max_cell_chars
    assert cfg.value == PREVIEW_CELL_CHARS_DEFAULT == 10_000
    assert cfg.editable is True and cfg.is_lab is False


def test_unset_key_resolves_to_the_default():
    assert resolve_preview_cell_chars(_settings()) == 10_000


def test_no_settings_object_resolves_to_the_default():
    assert resolve_preview_cell_chars(None) == 10_000


@pytest.mark.parametrize("stored, expected", [
    (5_000, 5_000),
    (100, 100),
    (48_000, 48_000),
    (99, PREVIEW_CELL_CHARS_MIN),
    (0, PREVIEW_CELL_CHARS_MIN),
    (-5, PREVIEW_CELL_CHARS_MIN),
    (1_000_000, PREVIEW_CELL_CHARS_MAX),
    ("20000", 20_000),
    (2_500.9, 2_500),
])
def test_stored_value_is_clamped(stored, expected):
    assert resolve_preview_cell_chars(_settings(stored)) == expected


@pytest.mark.parametrize("stored", ["lots", None, True, [], {}])
def test_malformed_value_falls_back_to_the_default(stored):
    assert resolve_preview_cell_chars(_settings(stored)) == PREVIEW_CELL_CHARS_DEFAULT


def test_ceiling_is_the_observation_budget():
    # A larger cap could never be shown: the budget cuts it anyway.
    assert PREVIEW_CELL_CHARS_MAX == DEFAULT_PREVIEW_BUDGET_BYTES


# ── the latest observation honors it ────────────────────────────────────────

def test_long_text_field_comes_through_whole_at_the_default():
    text = "x" * 8_000
    preview = build_data_preview(_one_cell(text), max_cell_chars=10_000)
    assert preview["rows"][0]["notes"] == text
    assert preview["cells_truncated"] is False
    assert "note" not in preview


def test_the_same_field_was_clipped_at_the_old_fixed_cap():
    preview = build_data_preview(_one_cell("x" * 8_000))  # default arg = MAX_CELL_CHARS
    cell = preview["rows"][0]["notes"]
    assert cell.startswith("x" * MAX_CELL_CHARS) and len(cell) < 8_000
    assert preview["cells_truncated"] is True


def test_value_over_the_cap_is_clipped_and_the_note_names_the_cap():
    preview = build_data_preview(_one_cell("y" * 15_000), max_cell_chars=10_000)
    cell = preview["rows"][0]["notes"]
    assert cell.startswith("y" * 10_000) and "y" * 10_001 not in cell and len(cell) < 15_000
    assert preview["cells_truncated"] is True
    assert "10000" in preview["note"]  # the planner is told where the cut is


def test_long_hebrew_field_comes_through_whole():
    text = HEBREW * 900  # 9,000 chars, ~17 KB in UTF-8
    preview = build_data_preview(_one_cell(text), max_cell_chars=10_000)
    assert preview["rows"][0]["notes"] == text


# ── the byte budget still holds ─────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "a" * 200_000,          # ASCII: 1 byte a char
    HEBREW * 20_000,        # Hebrew: ~2 bytes a char
    "漢字テキスト" * 30_000,  # CJK: 3 bytes a char
], ids=["ascii", "hebrew", "cjk"])
def test_one_huge_cell_at_the_max_cap_stays_within_the_budget(text):
    preview = build_data_preview(_one_cell(text), max_cell_chars=PREVIEW_CELL_CHARS_MAX)
    assert _utf8_size(preview["rows"]) <= DEFAULT_PREVIEW_BUDGET_BYTES
    # Flagged truncated (the stored step holds more, so cards load it), but the
    # note does not claim rows are missing.
    assert preview["cells_truncated"] is True and preview["truncated"] is True
    assert "all 1 rows shown" in preview["note"]


def test_wide_row_at_the_max_cap_stays_within_the_budget_and_note_is_honest():
    row = {f"c{i}": HEBREW * 2_000 for i in range(12)}  # 12 x 20,000 Hebrew chars
    formatted = {"columns": [{"field": k} for k in row], "rows": [row], "info": {"total_rows": 1}}
    preview = build_data_preview(formatted, max_cell_chars=PREVIEW_CELL_CHARS_MAX)
    assert _utf8_size(preview["rows"]) <= DEFAULT_PREVIEW_BUDGET_BYTES
    # The note must not claim the org cap: the row was squeezed below it.
    assert preview["cells_truncated"] is True
    assert str(PREVIEW_CELL_CHARS_MAX) not in preview["note"]


def test_many_rows_with_long_cells_still_fit_the_budget():
    rows = [{"id": i, "notes": "z" * 9_000} for i in range(50)]
    formatted = {"columns": [{"field": "id"}, {"field": "notes"}], "rows": rows, "info": {"total_rows": 50}}
    preview = build_data_preview(formatted, max_cell_chars=10_000)
    assert _utf8_size(preview["rows"]) <= DEFAULT_PREVIEW_BUDGET_BYTES
    assert preview["truncated"] is True and preview["row_count"] == 50
    assert preview["rows"][0]["notes"] == "z" * 9_000  # cells themselves not clipped


# ── surfaces without a byte budget keep 1,000 ───────────────────────────────

def test_column_stats_stay_at_the_fixed_cap():
    # create_data / run_query / read_query put clamp_stats(info) next to the
    # preview; describe()'s top/min/max echo raw cells and have no byte budget.
    info = {"total_rows": 1, "column_info": {"notes": {"top": "q" * 20_000, "min": "a" * 5_000, "count": 1}}}
    stats = clamp_stats(info)["column_info"]["notes"]
    assert len(stats["top"]) <= MAX_CELL_CHARS + 40
    assert len(stats["min"]) <= MAX_CELL_CHARS + 40
    assert stats["count"] == 1


def test_history_digest_of_an_earlier_step_stays_at_the_fixed_cap():
    summary = build_step_context_summary_from_projection(
        info={"total_rows": 1},
        columns=[{"field": "notes"}],
        preview_rows=[{"notes": "h" * 20_000}],
        include_ui_preview=True,
    )
    assert len(summary["preview_rows"][0]["notes"]) <= MAX_CELL_CHARS + 40
    ui_rows = summary["ui_preview"]["rows"]
    assert len(ui_rows[0]["notes"]) <= MAX_CELL_CHARS + 40


# ── read_query paging ───────────────────────────────────────────────────────

def _page(rows, **kw):
    cols = list(rows[0].keys()) if rows else []
    return build_page(rows, cols, offset=0, limit=len(rows) or 1, total_rows=len(rows),
                      source="snapshot", **kw)


def test_page_honors_the_cap():
    page = _page([{"notes": "p" * 8_000}], max_cell_chars=10_000)
    assert page["rows"][0]["notes"] == "p" * 8_000


def test_page_default_is_still_the_fixed_cap():
    page = _page([{"notes": "p" * 8_000}])
    assert page["rows"][0]["notes"].startswith("p" * MAX_CELL_CHARS)
    assert "p" * (MAX_CELL_CHARS + 1) not in page["rows"][0]["notes"]


def test_page_says_when_cells_were_clipped():
    page = _page([{"notes": "p" * 12_000}, {"notes": "q" * 12_000}], max_cell_chars=10_000)
    assert page.get("cells_truncated") is True
    assert "10000" in page["note"]
    # Every clipped cell says how much was dropped, not a bare ellipsis.
    assert all("2000" in r["notes"][10_000:] for r in page["rows"])


def test_page_without_clipping_has_no_clip_note():
    page = _page([{"notes": "short"}], max_cell_chars=10_000)
    assert "cells_truncated" not in page and "note" not in page


def test_page_counts_hebrew_by_utf8_size():
    # 3 rows of 10,000 Hebrew chars are ~20 KB each in UTF-8: two fit the 48 KB
    # page. Counted as \uXXXX escapes (6 bytes a letter) only one would.
    rows = [{"notes": (HEBREW * 1_000)[:10_000]} for _ in range(3)]
    page = _page(rows, max_cell_chars=10_000)
    assert page["returned"] == 2
    assert _utf8_size(page["rows"]) <= PAGE_BUDGET_BYTES


def test_page_long_column_beside_short_ones_keeps_what_fits():
    row = {"id": 1, "t": "x" * 60_000, "u": "y" * 10}
    page = _page([row], max_cell_chars=PREVIEW_CELL_CHARS_MAX)
    assert len(page["rows"][0]["t"]) > 40_000
    assert page["rows"][0]["u"] == "y" * 10
    assert _utf8_size(page["rows"][0]) <= PAGE_BUDGET_BYTES


# ── fitting one oversized row ───────────────────────────────────────────────

def _wide_row(long_cell: str) -> dict:
    row = {f"c{i}": f"short {i}" for i in range(9)}
    row["body"] = long_cell
    return row


@pytest.mark.parametrize("text, min_kept", [("z" * 60_000, 40_000), (HEBREW * 3_000, 20_000)],
                         ids=["ascii", "hebrew"])
def test_room_left_by_short_cells_goes_to_the_long_one(text, min_kept):
    fitted, chars = fit_row_to_budget(_wide_row(text), DEFAULT_PREVIEW_BUDGET_BYTES, PREVIEW_CELL_CHARS_MAX)
    assert _utf8_size(fitted) <= DEFAULT_PREVIEW_BUDGET_BYTES
    assert chars >= min_kept and fitted["body"].startswith(text[:min_kept])
    assert all(fitted[f"c{i}"] == f"short {i}" for i in range(9))


def test_a_higher_cap_never_shows_less():
    row = _wide_row("z" * 60_000)
    shown = []
    for cap in (10_000, 30_000, 47_000, 48_000):
        _, chars = fit_row_to_budget(row, DEFAULT_PREVIEW_BUDGET_BYTES, cap)
        shown.append(chars)
    assert shown == sorted(shown)


def test_single_wide_row_note_does_not_claim_missing_rows():
    out = build_data_preview(
        {"columns": [{"field": "id"}, {"field": "body"}],
         "rows": [{"id": 1, "body": "z" * 60_000}], "info": {"total_rows": 1}},
        allow_llm_see_data=True, max_cell_chars=PREVIEW_CELL_CHARS_MAX,
    )
    # truncated stays True so the UI loads the full step for cards/exports.
    assert out["truncated"] is True and out["cells_truncated"] is True
    assert "first 1 of 1" not in out["note"] and "all 1 rows shown" in out["note"]


# ── an earlier step in the same agent loop ──────────────────────────────────

@pytest.mark.parametrize("tool, shape", [
    ("create_data", "preview"), ("run_query", "preview"),
    ("read_query", "summary"), ("read_query", "page"),
])
def test_earlier_observation_goes_back_to_the_fixed_cap(tool, shape):
    rows = [{"id": i, "notes": "n" * 8_000} for i in range(2)]
    if shape == "preview":
        obs = {"summary": "s", "data_preview": {"rows": rows, "row_count": 2}}
        get = lambda o: o["data_preview"]["rows"]
    elif shape == "summary":
        obs = {"summary": "s", "results_summary": [{"data_preview": {"rows": rows, "row_count": 2}}]}
        get = lambda o: o["results_summary"][0]["data_preview"]["rows"]
    else:
        obs = {"summary": "s", "page": {"rows": rows, "returned": 2}}
        get = lambda o: o["page"]["rows"]

    builder = ObservationContextBuilder()
    builder.add_tool_observation(tool, {}, obs, loop_index=0)
    assert len(get(obs)[0]["notes"]) == 8_000  # latest: the org cap
    builder.add_tool_observation("describe_tables", {}, {"summary": "next"}, loop_index=1)
    kept = get(obs)
    assert kept and all(len(r["notes"]) < 2 * MAX_CELL_CHARS for r in kept)
    assert all(r["notes"].startswith("n" * MAX_CELL_CHARS) for r in kept)
    block = obs["page"] if shape == "page" else (
        obs["data_preview"] if shape == "preview" else obs["results_summary"][0]["data_preview"])
    # The block says its cells are clipped, at the size they are now.
    assert block["cells_truncated"] is True
    assert f"clipped to {MAX_CELL_CHARS} chars" in block["note"]


def test_recut_of_a_clipped_cell_counts_from_the_original_value():
    once = build_data_preview(_one_cell("v" * 50_000), max_cell_chars=10_000)["rows"][0]["notes"]
    twice = reclamp_scalar(once, MAX_CELL_CHARS)
    assert twice.startswith("v" * MAX_CELL_CHARS)
    assert "49000" in twice and twice.count("truncated") == 1


def test_earlier_step_note_is_rewritten_to_the_new_clip_size():
    preview = build_data_preview(
        {"columns": [{"field": "notes"}], "rows": [{"notes": "v" * 20_000}] * 2, "info": {"total_rows": 2}},
        max_cell_chars=10_000,
    )
    assert "clipped to 10000 chars" in preview["note"]
    obs = {"summary": "s", "data_preview": preview}
    builder = ObservationContextBuilder()
    builder.add_tool_observation("create_data", {}, obs, loop_index=0)
    builder.add_tool_observation("describe_tables", {}, {"summary": "next"}, loop_index=1)
    assert f"clipped to {MAX_CELL_CHARS} chars" in obs["data_preview"]["note"]
    assert "10000" not in obs["data_preview"]["note"]


@pytest.mark.parametrize("tool", ["create_data", "run_query"])
def test_history_card_preview_stays_at_the_fixed_cap_with_a_true_note(tool):
    preview = build_data_preview(
        {"columns": [{"field": "notes"}], "rows": [{"notes": "v" * 20_000}] * 2, "info": {"total_rows": 2}},
        max_cell_chars=10_000,
    )
    card = build_tool_context_summary(tool, {"success": True, "data_preview": preview})["data_preview"]
    assert card["rows"] and all(len(r["notes"]) < 2 * MAX_CELL_CHARS for r in card["rows"])
    # Each cut cell counts from the original 20,000 chars.
    assert all("19000" in r["notes"] for r in card["rows"])
    if "note" in card:  # a note it carries matches the clip size now in force
        assert f"clipped to {MAX_CELL_CHARS} chars" in card["note"] and "10000" not in card["note"]


def test_squeezed_page_row_keeps_json_cells_as_objects():
    row = {"meta": {"a": 1}, "body": "x" * 60_000}
    page = _page([row, {"meta": {"a": 2}, "body": "y"}], max_cell_chars=PREVIEW_CELL_CHARS_MAX)
    assert all(isinstance(r["meta"], dict) for r in page["rows"])


@pytest.mark.parametrize("cell", ["w" * 60_000, HEBREW * 6_000], ids=["ascii", "hebrew"])
def test_page_first_row_is_squeezed_under_the_budget(cell):
    row = {f"c{i}": cell for i in range(6)}
    page = _page([row, {f"c{i}": "x" for i in range(6)}], max_cell_chars=PREVIEW_CELL_CHARS_MAX)
    assert page["returned"] >= 1
    assert _utf8_size(page["rows"][0]) <= PAGE_BUDGET_BYTES
    # Trimming never skips rows: the next page starts right after what was kept.
    assert page["next_offset"] == page["returned"] or page["eof"]
