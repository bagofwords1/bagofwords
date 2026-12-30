import json
import asyncio
import logging
import re
import time as _time
from contextlib import nullcontext
from typing import AsyncIterator, Dict, Any, Type, Optional, List, Tuple, Union
from PIL import ImageColor
from pydantic import BaseModel
from app.services.artifact_payload import partial_rows_note
from app.core.otel import get_tracer
from app.ee.audit.tool_audit import log_tool_audit, _truncate_queries

tracer = get_tracer(__name__)
logger = logging.getLogger(__name__)

from app.ai.tools.base import Tool
from app.ai.tools.chart_spec import (
    build_final_data_model,
    column_cells as _column_cells,
    column_fields as _column_fields,
    looks_like_date_string as _looks_like_date_string,
    norm_text as _norm,
    numeric_like_ratio as _numeric_like_ratio,
    parse_numeric_like as _parse_numeric_like,
    _TIME_COLUMN_NAME_RE,
)
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas import (
    CreateDataInput,
    CreateDataOutput,
    ToolEvent,
    ToolStartEvent,
    ToolProgressEvent,
    ToolStdoutEvent,
    ToolEndEvent,
    ToolErrorEvent,
)
from app.ai.agents.coder.coder import Coder
from app.ai.code_execution.code_execution import StreamingCodeExecutor, collect_query_notices
from app.ai.tools.data_notices import attach_data_notices
from app.ai.data_preview import build_data_preview, clamp_stats, gate_stats_for_privacy, resolve_preview_cell_chars, with_column_sums
from app.ai.llm import LLM
from app.ai.llm.types import Message, TextDeltaEvent
from app.dependencies import async_session_maker
from app.services.usage_policy_service import UsageLimitContext
from app.ai.tools.schemas.create_data import ChartStyle
from app.ai.tools.schemas.create_data_model import normalize_group_by
from app.ai.schemas.codegen import CodeGenRequest
from app.ai.prompt_formatters import build_codegen_context
from app.schemas.view_schema import (
    AxisOptions,
    AreaChartView,
    BarChartView,
    CountView,
    HeatmapView,
    LegendOptions,
    LineChartView,
    MetricCardView,
    Palette,
    PieChartView,
    ScatterPlotView,
    SeriesStyle,
    SparklineConfig,
    TableView,
    ViewSchema,
)


ALLOWED_VIZ_TYPES = {
    "table","bar_chart","line_chart","pie_chart","area_chart","count","metric_card",
    "heatmap","map","candlestick","treemap","radar_chart","scatter_plot",
}


# Tags a table-resolution warning that came from a raised exception (e.g.
# concurrent AsyncSession use) rather than a genuine "no table matched this
# name" miss. Lets the failure path report the real cause instead of a
# misleading name-mismatch message. See CreateDataTool._resolve_active_tables.
_RESOLUTION_INTERNAL_ERROR_MARKER = "Table resolution internal error"


def _extract_json_object(text: Optional[str]) -> Optional[Dict[str, Any]]:
    """Best-effort extraction of a single JSON object from an LLM response.

    The visualization-inference prompt asks for "only valid JSON", but models
    routinely wrap it in ```json fences and/or append a prose rationale. A bare
    ``json.loads`` then throws, and the caller's ``except`` discards the whole
    candidate — dropping the series and the breakdown ``group_by``. This tries,
    in order: a direct parse, a parse after stripping markdown code fences, and
    finally the first balanced ``{...}`` object found in the text.
    """
    if not text:
        return None

    def _as_dict(s: str) -> Optional[Dict[str, Any]]:
        try:
            obj = json.loads(s)
        except Exception:
            return None
        return obj if isinstance(obj, dict) else None

    # 1) Direct parse.
    obj = _as_dict(text)
    if obj is not None:
        return obj

    # 2) Strip a leading ```json / ``` fence and any closing fence, then retry.
    stripped = re.sub(r'^\s*```(?:[A-Za-z0-9_\-]+)?\s*\r?\n', '', text.strip())
    stripped = re.sub(r'(?m)^\s*```\s*$', '', stripped)
    obj = _as_dict(stripped)
    if obj is not None:
        return obj

    # 3) Scan for the first balanced top-level object (drops trailing prose).
    start = stripped.find('{')
    if start == -1:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(stripped)):
        c = stripped[i]
        if in_str:
            if esc:
                esc = False
            elif c == '\\':
                esc = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == '{':
            depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0:
                return _as_dict(stripped[start:i + 1])
    return None


def _infer_palette_theme(runtime_ctx: Dict[str, Any]) -> Optional[str]:
    report_theme = runtime_ctx.get("report_theme_name")
    if report_theme:
        return str(report_theme)
    org_settings = runtime_ctx.get("settings")
    try:
        return str(org_settings.get_config("default_theme").value)
    except Exception:
        return None


_VALID_AGGREGATIONS = {"sum", "avg", "count", "min", "max"}


def _build_series_styles(series: List[Dict[str, Any]]) -> List[SeriesStyle]:
    styles: List[SeriesStyle] = []
    for entry in series or []:
        key = entry.get("value") or entry.get("name")
        if not key:
            continue
        label = entry.get("name")
        raw_agg = entry.get("aggregation")
        # Drop unknown aggregation values instead of failing construction, so a
        # bad hint doesn't erase the label/color fields for this series.
        agg = raw_agg if raw_agg in _VALID_AGGREGATIONS else None
        try:
            styles.append(SeriesStyle(key=str(key), label=label, aggregation=agg))
        except Exception:
            try:
                styles.append(SeriesStyle(key=str(key), label=label))
            except Exception:
                continue
    return styles


def _build_default_filters(data_model: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Extract default filters from a DataModel dict into the view shape.

    Stored as flat dicts matching DefaultFilterCondition. The runtime is
    responsible for wrapping them into a FilterGroup with the proper
    vizId:column encoding when seeding shared filters.
    """
    raw = (data_model or {}).get("filters") or []
    out: List[Dict[str, Any]] = []
    if not isinstance(raw, list):
        return out
    for f in raw:
        if not isinstance(f, dict):
            continue
        col = f.get("column") or f.get("field")
        op = f.get("operator") or f.get("op")
        if not col or not op:
            continue
        out.append({"column": str(col), "operator": str(op), "value": f.get("value")})
    return out


def _first_series_aggregation(series: List[Dict[str, Any]]) -> Optional[str]:
    """Pull an aggregation hint from the first series entry if present."""
    if not series:
        return None
    first = series[0] if isinstance(series[0], dict) else {}
    agg = first.get("aggregation")
    if agg in _VALID_AGGREGATIONS:
        return agg
    return None


# Keys carried from the inferred (viz-inference) data_model into the final one.
# The final type is forced to the user/early-requested type, but these shaping
# fields come from inference. `filters` MUST be here: the inference prompt tells
# the model to emit top-level default filters to reduce a granular/melted table
# (e.g. a `Metric | Value | Format` KPI table) down to the one relevant row.
# Dropping it makes count/metric_card render the first (unfiltered) row — the
# date or the metric label — instead of the value the user asked for.
# `display` carries presentation formatting (currency/percent/prefix) — the
# data itself stays raw numeric; symbols are applied at render time.
_INFERRED_DM_CARRY_KEYS = ("series", "group_by", "sort", "limit", "filters", "display")


_ALLOWED_DISPLAY_FORMATS = {"number", "currency", "percent", "compact"}
_CURRENCY_CODE_RE = re.compile(r"^[A-Za-z]{3}$")


def sanitize_display_options(d: Any) -> Optional[Dict[str, str]]:
    """Validate the inference-emitted `display` object down to safe values.

    Presentation only — format/currency/prefix/suffix for single-value cards.
    Anything malformed is dropped rather than propagated to the view.
    """
    if not isinstance(d, dict):
        return None
    out: Dict[str, str] = {}
    fmt = str(d.get("format") or "").strip().lower()
    if fmt in _ALLOWED_DISPLAY_FORMATS:
        out["format"] = fmt
    cur = d.get("currency")
    if isinstance(cur, str) and _CURRENCY_CODE_RE.match(cur.strip()):
        out["currency"] = cur.strip().upper()
        # A currency code implies currency formatting unless stated otherwise.
        out.setdefault("format", "currency")
    for key in ("prefix", "suffix"):
        v = d.get(key)
        if isinstance(v, str) and 0 < len(v.strip()) <= 8:
            out[key] = v.strip()
    return out or None


_COLUMN_FORMATS = {"number", "currency", "percent"}
_MAX_COLUMN_DECIMALS = 6


def _sanitize_column_format(spec: Any) -> Optional[Dict[str, Any]]:
    """One column's display spec, reduced to safe values (or None)."""
    if not isinstance(spec, dict):
        return None
    out: Dict[str, Any] = {}
    fmt = str(spec.get("format") or "").strip().lower()
    cur = spec.get("currency")
    if isinstance(cur, str) and _CURRENCY_CODE_RE.match(cur.strip()):
        out["currency"] = cur.strip().upper()
        if fmt not in _COLUMN_FORMATS:
            fmt = "currency"  # a currency code implies currency formatting
    out["format"] = fmt if fmt in _COLUMN_FORMATS else "number"
    if out["format"] != "currency":
        out.pop("currency", None)
    dec = spec.get("decimals")
    if isinstance(dec, str) and dec.strip().isdigit():
        dec = int(dec.strip())
    if isinstance(dec, (int, float)) and not isinstance(dec, bool) and float(dec).is_integer():
        out["decimals"] = max(0, min(_MAX_COLUMN_DECIMALS, int(dec)))
    grouping = spec.get("grouping")
    if isinstance(grouping, bool) and grouping is False:
        out["grouping"] = False
    return out


_NUMERIC_DTYPE_RE = re.compile(r"^(u?int|float|decimal)\d*$", re.IGNORECASE)
_NAME_NOISE_RE = re.compile(r"[\W_]+", re.UNICODE)


def _norm_col_name(name: str) -> str:
    return _NAME_NOISE_RE.sub("", name).lower()


def sanitize_column_formats(
    raw: Any,
    columns: List[Dict[str, Any]],
    column_info: Optional[Dict[str, Any]] = None,
) -> tuple[Dict[str, Dict[str, Any]], List[str]]:
    """Validate a table's requested per-column number display.

    The planner names columns BEFORE the code that names them runs, so keys
    are matched leniently:
      - ``"*"`` applies to every numeric column (the common "the numbers in
        the table" ask); a named column overrides it;
      - a field or (possibly localized) header, case-insensitively;
      - else a key whose letters are contained in exactly one column name (or
        contain it) — "revenue" → "Total Revenue". Ambiguous → unknown.
    The result is keyed by field, which is what the cells are keyed by.
    Returns ``(formats, unknown_keys)`` — unknown keys are reported back to the
    model instead of silently disappearing.
    """
    if not isinstance(raw, dict) or not raw:
        return {}, []
    by_name: Dict[str, str] = {}
    names_by_field: Dict[str, set] = {}
    for c in columns or []:
        if not isinstance(c, dict) or not c.get("field"):
            continue
        field = str(c["field"])
        names = {field}
        if c.get("headerName"):
            names.add(str(c["headerName"]))
        for n in names:
            by_name.setdefault(n, field)
            by_name.setdefault(n.lower(), field)
        names_by_field[field] = {_norm_col_name(n) for n in names if _norm_col_name(n)}

    def resolve(name: str) -> Optional[str]:
        field = by_name.get(name) or by_name.get(name.lower())
        if field:
            return field
        key = _norm_col_name(name)
        if not key:
            return None
        hits = [
            f for f, norms in names_by_field.items()
            if any(key in n or n in key for n in norms)
        ]
        return hits[0] if len(hits) == 1 else None

    formats: Dict[str, Dict[str, Any]] = {}
    unknown: List[str] = []
    wildcard = None
    for key, spec in raw.items():
        name = str(key).strip()
        clean = _sanitize_column_format(spec)
        if name == "*":
            wildcard = clean
            continue
        field = resolve(name)
        if not field:
            unknown.append(name)
        elif clean:
            formats[field] = clean
    if wildcard:
        info = column_info or {}
        for field in names_by_field:
            dtype = (info.get(field) or {}).get("dtype") if isinstance(info.get(field), dict) else None
            if field not in formats and isinstance(dtype, str) and _NUMERIC_DTYPE_RE.match(dtype):
                formats[field] = dict(wildcard)
    return formats, unknown


def _hex_color(value: Any) -> Optional[str]:
    """``#rrggbb`` for a hex or CSS-named color, else None."""
    try:
        rgb = ImageColor.getrgb(str(value).strip())
    except ValueError:
        return None
    return "#{:02x}{:02x}{:02x}".format(*rgb[:3])


def sanitize_chart_style(style: Optional[ChartStyle]) -> Tuple[Dict[str, Any], List[str]]:
    """View fields for the style the user asked for, and the colors that were
    not colors (reported back to the model)."""
    if style is None:
        return {}, []
    fields: Dict[str, Any] = {}
    bad: List[str] = []
    colors = []
    for raw in (style.colors or [])[:12]:
        color = _hex_color(raw)
        colors.append(color) if color else bad.append(str(raw))
    if colors:
        fields["colors"] = colors
    value_colors = {}
    for name, raw in list((style.value_colors or {}).items())[:50]:
        color = _hex_color(raw)
        if color:
            value_colors[str(name)] = color
        else:
            bad.append(f"{name}: {raw}")
    if value_colors:
        fields["valueColors"] = value_colors
    if style.orientation:
        fields["orientation"] = style.orientation
    if style.show_values is not None:
        fields["showValues"] = style.show_values
    return fields, bad


def apply_chart_style(view_payload: Optional[Dict[str, Any]], fields: Dict[str, Any]) -> None:
    """Write sanitized style fields into a chart's stored view (in place),
    each only where that chart type has it."""
    view = view_payload.get("view") if isinstance(view_payload, dict) else None
    if not fields or not isinstance(view, dict):
        return
    kind = view.get("type")
    cartesian = kind in ("bar_chart", "line_chart", "area_chart")
    if fields.get("colors") and (cartesian or kind in ("pie_chart", "scatter_plot")):
        view["palette"] = {**(view.get("palette") or {}), "custom": fields["colors"]}
    if fields.get("valueColors") and (cartesian or kind == "pie_chart"):
        view["valueColors"] = fields["valueColors"]
    if fields.get("orientation") and kind == "bar_chart":
        view["orientation"] = fields["orientation"]
        view["horizontal"] = fields["orientation"] == "horizontal"
    if "showValues" in fields and (cartesian or kind == "heatmap"):
        view["showValues"] = fields["showValues"]


COLUMN_FORMATS_CODE_DIRECTIVE = (
    "\n\nNUMBER DISPLAY (takes precedence over any formatting wording above): the table "
    "applies thousands separators, decimal places, currency and percent when it renders. "
    "Keep every numeric column a raw numeric dtype (int/float) — never turn numbers into "
    "strings (no f\"{x:,}\", no format(), no currency symbols) and never round only for display."
)


def apply_table_column_formats(view_payload: Optional[Dict[str, Any]], formats: Dict[str, Dict[str, Any]]) -> None:
    """Attach per-column formats to a table's stored view (in place)."""
    if not formats or not isinstance(view_payload, dict):
        return
    view = view_payload.get("view")
    if isinstance(view, dict) and view.get("type") == "table":
        view["columnFormats"] = formats


def finalize_inferred_data_model(
    fallback_type: str,
    inferred_dm: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Build the final data_model: forced type + shaping fields from inference.

    The visualization type is pinned to the user/early-requested ``fallback_type``;
    only the series/grouping/sort/limit/filters come from the inference pass.
    """
    final_dm: Dict[str, Any] = {"type": fallback_type, "series": []}
    if isinstance(inferred_dm, dict):
        for key in _INFERRED_DM_CARRY_KEYS:
            if inferred_dm.get(key) is not None:
                final_dm[key] = inferred_dm.get(key)
    return final_dm


# Single-value card types: they render exactly one row (the frontend shows
# rows[0]), so a melted/long table must be narrowed to the asked-for row.
_SINGLE_VALUE_CARD_TYPES = {"count", "metric_card"}


# Cell/column primitives live in app.ai.tools.chart_spec — the single
# implementation of "is this column a measure, a category or a date". They are
# imported at the top of this module and re-exported here for existing callers.


def _pick_value_column(rows: List[Dict[str, Any]], columns: List[str]) -> Optional[str]:
    """Deterministically pick the measure column when inference didn't provide one.

    Rules (strict on purpose — returning None demotes the card to a table):
    - single column → that column (a deliberate single-value result);
    - exactly one numeric-looking column → that column;
    - several numeric-looking columns → drop time/id-named ones; if one remains
      use it; for single-row results fall back to the first (mirrors the
      legacy frontend behaviour for wide KPI rows); multi-row stays ambiguous.
    """
    if not rows or not columns:
        return None
    if len(columns) == 1:
        return columns[0]
    numericish = []
    for col in columns:
        cells = _column_cells(rows, col)
        if cells and _numeric_like_ratio(cells) >= 0.5:
            numericish.append(col)
    if len(numericish) == 1:
        return numericish[0]
    if not numericish:
        return None
    deprioritized = re.compile(r"(date|year|month|week|day|time|id)$", re.IGNORECASE)
    preferred = [c for c in numericish if not deprioritized.search(str(c))]
    pool = preferred or numericish
    if len(pool) == 1:
        return pool[0]
    if len(rows) == 1:
        return pool[0]
    return None


def _match_default_filter(row: Dict[str, Any], f: Dict[str, Any]) -> bool:
    """Mirror of the frontend's matchDefaultFilter (ToolWidgetPreview.vue)."""
    if not isinstance(row, dict) or not isinstance(f, dict) or not f.get("column"):
        return True
    key = next((k for k in row.keys() if _norm(k) == _norm(f.get("column"))), None)
    if key is None:
        return True
    cell = row.get(key)
    s_cell = "" if cell is None else str(cell)
    s_val = "" if f.get("value") is None else str(f.get("value"))
    op = str(f.get("operator") or "equals")
    if op == "equals":
        return s_cell == s_val
    if op == "not_equals":
        return s_cell != s_val
    if op == "contains":
        return s_val in s_cell
    if op == "not_contains":
        return s_val not in s_cell
    if op == "starts_with":
        return s_cell.startswith(s_val)
    if op == "ends_with":
        return s_cell.endswith(s_val)
    if op == "is_empty":
        return s_cell == ""
    if op == "is_not_empty":
        return s_cell != ""
    if op in ("greater_than", "less_than", "gte", "lte"):
        a = _parse_numeric_like(cell)
        b = _parse_numeric_like(f.get("value"))
        if a is None or b is None:
            return False
        return {
            "greater_than": a > b,
            "less_than": a < b,
            "gte": a >= b,
            "lte": a <= b,
        }[op]
    return True


def _count_filter_hits(rows: List[Dict[str, Any]], filters: List[Dict[str, Any]]) -> int:
    return sum(
        1
        for r in rows
        if isinstance(r, dict) and all(_match_default_filter(r, f) for f in filters if isinstance(f, dict))
    )


def _has_time_like_column(
    formatted: Dict[str, Any],
    rows: List[Dict[str, Any]],
    columns: List[str],
    exclude: Optional[str],
) -> bool:
    """A time axis next to the measure marks the legit multi-row card pattern
    (latest value + sparkline), which must keep its legacy behaviour."""
    column_info = ((formatted or {}).get("info") or {}).get("column_info") or {}
    for col in columns:
        if col == exclude:
            continue
        if _TIME_COLUMN_NAME_RE.search(str(col)):
            return True
        dtype = str((column_info.get(col) or {}).get("dtype") or "")
        if "datetime" in dtype or dtype == "date":
            return True
        cells = _column_cells(rows, col)
        if cells and sum(1 for c in cells if _looks_like_date_string(c)) / len(cells) >= 0.8:
            return True
    return False


def ensure_single_value_card_renderable(
    final_dm: Dict[str, Any],
    formatted: Dict[str, Any],
) -> Dict[str, Any]:
    """Deterministic last line of defense for count/metric_card.

    A single-value card must be able to point at one numeric cell: a concrete
    value column, plus (for multi-row results) a row selector — a filter that
    matches exactly one row, an aggregation, or a time axis (the sparkline /
    "latest value" pattern). When none of that holds — the exact state produced
    by a melted ``Metric | Value`` display table with a failed inference pass —
    the card would render an arbitrary cell (the date row or a label), so the
    type is demoted to ``table``, which is always a truthful rendering.

    Purely structural: no LLM calls, no text matching beyond what
    ``derive_kpi_row_filter`` already does.
    """
    if not isinstance(final_dm, dict) or final_dm.get("type") not in _SINGLE_VALUE_CARD_TYPES:
        return final_dm

    rows = (formatted or {}).get("rows") or []
    if not rows:
        return final_dm  # empty result renders as '—' honestly
    columns = _column_fields(formatted)
    if not columns:
        return final_dm

    out = dict(final_dm)
    series = [dict(s) for s in (out.get("series") or []) if isinstance(s, dict)]
    first = series[0] if series else {}

    # 1) Resolve the value column; drop hallucinated ones.
    value_col = first.get("value") or first.get("metric")
    if value_col is not None and not any(_norm(value_col) == _norm(c) for c in columns):
        value_col = None
    if value_col is None:
        value_col = _pick_value_column(rows, columns)
        if value_col is not None:
            first = {**first, "value": value_col}
            series = [first] + series[1:] if series else [first]
            out["series"] = series
    if value_col is None:
        return _demote_card_to_table(out, reason="no resolvable value column")

    if len(rows) == 1:
        return out  # rows[0] is the answer and the column is pinned

    # 2) Multi-row: an existing filter must select exactly one row.
    filters = [f for f in (out.get("filters") or []) if isinstance(f, dict)]
    if filters:
        if _count_filter_hits(rows, filters) == 1:
            return out
        out["filters"] = None  # invalid filter — drop rather than mislead

    # 3) Melted-table row selection by series-name match (existing safeguard).
    derived = derive_kpi_row_filter(out, formatted)
    if derived:
        out["filters"] = [derived]
        return out

    # 4) Aggregation over a numeric measure is a valid row-reducer — unless the
    #    measure column mixes in date strings (melted-table symptom: summing a
    #    date together with the metrics would show garbage).
    agg = first.get("aggregation")
    if agg in _VALID_AGGREGATIONS:
        cells = _column_cells(rows, value_col)
        mixed_with_dates = any(_looks_like_date_string(c) for c in cells)
        if agg == "count" or (_numeric_like_ratio(cells) >= 0.5 and not mixed_with_dates):
            return out

    # 5) Time series next to the measure: legacy "latest value (+sparkline)" card.
    if (
        first.get("sparkline_column")
        or first.get("time_series")
        or out.get("has_time_series")
        or _has_time_like_column(formatted, rows, columns, exclude=value_col)
    ):
        return out

    return _demote_card_to_table(out, reason="multi-row result with no row selector")


def _demote_card_to_table(final_dm: Dict[str, Any], reason: str) -> Dict[str, Any]:
    logger.info(
        "create_data: demoting %s to table (%s)", final_dm.get("type"), reason
    )
    demoted = dict(final_dm)
    demoted["type"] = "table"
    demoted["filters"] = None
    return demoted


def derive_kpi_row_filter(
    final_dm: Dict[str, Any],
    formatted: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Derive a row-selecting filter for a single-value card over a melted table.

    A ``count``/``metric_card`` shows one row. When the underlying result is a
    *melted / long* KPI table — a label column plus a single shared value column,
    one row per metric (``Metric | Value | Format``) — picking ``value="Value"``
    is ambiguous: the frontend falls back to ``rows[0]`` (the date/first metric)
    unless a filter narrows the data to the asked-for metric.

    The viz-inference prompt asks the model to emit that filter, but it does so
    only sometimes (it may emit an ``aggregation`` instead, which the card
    ignores). This is the deterministic safeguard: if no filter is present, match
    the series' display name against the cells of a non-value column and, on a
    hit, return a filter selecting that row. Conservative — returns ``None``
    unless there is a clear single match, so normal results are untouched.
    """
    if (final_dm or {}).get("type") not in _SINGLE_VALUE_CARD_TYPES:
        return None
    if final_dm.get("filters"):
        return None

    rows = (formatted or {}).get("rows") or []
    if len(rows) < 2:  # one row: rows[0] is already the answer
        return None

    series = final_dm.get("series") or []
    first = series[0] if series and isinstance(series[0], dict) else {}
    value_col = first.get("value")
    label = first.get("name")
    if not value_col or not label:
        return None

    columns = [
        c.get("field")
        for c in (formatted.get("columns") or [])
        if isinstance(c, dict) and c.get("field")
    ]
    label_norm = _norm(label)

    # Prefer an exact cell match; fall back to a substring match (the series name
    # is often a shortened form of the label cell, e.g. "Revenue" vs
    # "Total Revenue (Revenue)"). Require a single matching row to stay safe.
    for matcher in (
        lambda cell: _norm(cell) == label_norm,
        lambda cell: len(label_norm) >= 3 and (label_norm in _norm(cell) or _norm(cell) in label_norm),
    ):
        for col in columns:
            if col == value_col:
                continue
            hits = [r for r in rows if isinstance(r, dict) and r.get(col) is not None and matcher(r.get(col))]
            if len(hits) == 1:
                return {"column": col, "operator": "equals", "value": hits[0].get(col)}
    return None


# A new chart with more points than this opens on the latest window, with a
# slider back to the full range (showDataZoom). Several series crowd sooner.
_ZOOM_CAP_MULTI, _ZOOM_CAP_SINGLE = 24, 60


def _crowded_chart(rows: Optional[List[Dict[str, Any]]], x_key: str, group_by: Optional[str], n_measures: int) -> bool:
    if not rows:
        return False
    xs = {str(r.get(x_key)) for r in rows if isinstance(r, dict)}
    n_series = len({str(r.get(group_by)) for r in rows if isinstance(r, dict)}) if group_by else n_measures
    cap = _ZOOM_CAP_MULTI if n_series > 1 else _ZOOM_CAP_SINGLE
    return len(xs) > cap


def build_view_from_data_model(
    data_model: Dict[str, Any],
    title: Optional[str] = None,
    palette_theme: Optional[str] = None,
    available_columns: Optional[List[str]] = None,
    rows: Optional[List[Dict[str, Any]]] = None,
) -> Optional[ViewSchema]:
    try:
        chart_type = str((data_model or {}).get("type") or "").lower()
    except Exception:
        return None

    palette = Palette(theme=(palette_theme or "default"))
    series = data_model.get("series") or []
    default_filters = _build_default_filters(data_model)

    if chart_type in {"bar_chart", "line_chart", "area_chart"}:
        x_key = next((s.get("key") for s in series if s.get("key")), None)
        value_cols = [s.get("value") for s in series if s.get("value")]

        # Fallback: infer x_key from available columns when missing
        # Pick the first column that's not used as a value
        if not x_key and value_cols and available_columns:
            value_cols_set = set(value_cols)
            x_key = next((col for col in available_columns if col not in value_cols_set), None)

        if not x_key or not value_cols:
            return None
        # Use list when multiple measures exist
        y_value: Union[str, List[str]] = value_cols[0] if len(value_cols) == 1 else value_cols
        series_styles = _build_series_styles(series)
        # group_by may arrive as a string (planner) or a list (other tools);
        # the view expects a single column name.
        group_by = normalize_group_by(data_model.get("group_by"))
        # Show legend if multiple series or groupBy is used
        has_multiple_series = len(series) > 1 or bool(group_by)
        view_cls = {
            "bar_chart": BarChartView,
            "line_chart": LineChartView,
            "area_chart": AreaChartView,
        }.get(chart_type, BarChartView)
        view = view_cls(
            title=title,
            x=str(x_key),
            y=y_value,
            groupBy=group_by,
            palette=palette,
            seriesStyles=series_styles,
            legend=LegendOptions(show=bool(has_multiple_series)),
            defaultFilters=default_filters,
        )
        # Leave the category labels to the renderer, which thins them as
        # categories grow. Stamping interval=0 forced every label onto the axis.
        view.axisX = AxisOptions(rotate=None, interval=None)
        # Units on the value axis and tooltip, from the inferred `display`
        # (currency for revenue, percent for a share). Plain numbers otherwise.
        disp = sanitize_display_options(data_model.get("display")) or {}
        fmt = disp.get("format") if disp.get("format") in ("currency", "percent", "compact") else None
        view.axisY = AxisOptions(show=True, rotate=0, interval=0, format=fmt,
                                 currency=disp.get("currency") if fmt == "currency" else None)
        # Too many points: open on the latest window, the rest a scroll away.
        if _crowded_chart(rows, str(x_key), group_by, len(value_cols)):
            view.showDataZoom = True
        return ViewSchema(view=view)

    if chart_type == "pie_chart":
        base = series[0] if series else {}
        category = base.get("key")
        value = base.get("value")
        if not category or not value:
            return None
        view = PieChartView(
            title=title,
            category=str(category),
            value=str(value),
            palette=palette,
            legend=LegendOptions(show=True, position="right"),  # Pie charts benefit from legend
            aggregation=_first_series_aggregation(series),
            defaultFilters=default_filters,
        )
        return ViewSchema(view=view)

    if chart_type == "scatter_plot":
        base = series[0] if series else {}
        x_key = base.get("x") or base.get("key")
        y_key = base.get("y") or base.get("value")
        if not x_key or not y_key:
            return None
        view = ScatterPlotView(
            title=title,
            x=str(x_key),
            y=str(y_key),
            size=base.get("size"),
            colorBy=base.get("color"),
            palette=palette,
            aggregation=_first_series_aggregation(series),
            defaultFilters=default_filters,
        )
        return ViewSchema(view=view)

    if chart_type == "heatmap":
        base = series[0] if series else {}
        x_key = base.get("x") or base.get("key")
        y_key = base.get("y")
        value_key = base.get("value")
        if not x_key or not y_key or not value_key:
            return None
        # Determine color scheme from series config or default to blue
        color_scheme = base.get("colorScheme") or base.get("color_scheme") or "blue"
        if color_scheme not in ("blue", "green", "red", "violet", "orange"):
            color_scheme = "blue"
        # Check if values should be shown (default True)
        show_values = base.get("showValues", True)
        if show_values is None:
            show_values = True
        view = HeatmapView(
            title=title,
            x=str(x_key),
            y=str(y_key),
            value=str(value_key),
            colorScheme=color_scheme,
            showValues=bool(show_values),
            axisX=AxisOptions(rotate=45, interval=0),
            axisY=AxisOptions(rotate=0, interval=0),
            aggregation=_first_series_aggregation(series),
            defaultFilters=default_filters,
        )
        return ViewSchema(view=view)

    if chart_type == "table":
        # No defaultFilters on tables: the query already returned exactly the
        # rows to show, and the inference pass's row-narrowing filters exist to
        # pick the one row a single-value card renders. Attached to a table
        # they silently hide rows (e.g. 1 of 31 shown) with no way to undo it
        # from the filter UI.
        view = TableView(title=title)
        return ViewSchema(view=view)

    # Presentation formatting for single-value cards (validated upstream by
    # sanitize_display_options; re-sanitize here so direct callers are safe too).
    display = sanitize_display_options(data_model.get("display")) or {}

    # CountView - simple single value display (value is optional)
    if chart_type == "count":
        base = series[0] if series else {}
        value_key = base.get("value") or base.get("metric") or base.get("key") or base.get("name")
        view = CountView(
            title=title,
            value=str(value_key) if value_key else None,
            format=display.get("format", "number"),
            currency=display.get("currency"),
            prefix=display.get("prefix"),
            suffix=display.get("suffix"),
            palette=palette,
            aggregation=_first_series_aggregation(series),
            defaultFilters=default_filters,
        )
        return ViewSchema(view=view)

    # MetricCardView - richer KPI card with sparkline/trend support
    if chart_type == "metric_card":
        base = series[0] if series else {}
        value_key = base.get("value") or base.get("metric")
        # For metric_card, value is required; fallback gracefully
        if not value_key:
            # Try to use first available column name from series
            value_key = base.get("key") or base.get("name")

        # Extract comparison/trend column
        comparison_key = base.get("comparison") or base.get("trend") or base.get("change")

        # Build sparkline config if LLM specified time-series columns
        sparkline = None
        sparkline_col = base.get("sparkline_column") or base.get("time_series")
        sparkline_x = base.get("sparkline_x") or base.get("date") or base.get("time")

        # Only enable sparkline if LLM explicitly configured it
        if sparkline_col or data_model.get("has_time_series"):
            sparkline = SparklineConfig(
                enabled=True,
                column=sparkline_col or value_key,
                xColumn=sparkline_x,
                type="area",
            )

        # Determine if trend should be inverted (down is good)
        # Use `or False` because base.get returns None if key exists with None value
        invert_trend = base.get("invert_trend") or False
        comparison_label = base.get("comparison_label") or base.get("trend_label")

        # value is REQUIRED for MetricCardView - if we don't have it, fall back to CountView
        if not value_key:
            view = CountView(
                title=title,
                format=display.get("format", "number"),
                currency=display.get("currency"),
                prefix=display.get("prefix"),
                suffix=display.get("suffix"),
                palette=palette,
                defaultFilters=default_filters,
            )
            return ViewSchema(view=view)

        view = MetricCardView(
            title=title,
            value=str(value_key),
            comparison=str(comparison_key) if comparison_key else None,
            format=display.get("format", "number"),
            currency=display.get("currency"),
            prefix=display.get("prefix"),
            suffix=display.get("suffix"),
            comparisonLabel=comparison_label,
            invertTrend=invert_trend,
            sparkline=sparkline,
            palette=palette,
            aggregation=_first_series_aggregation(series),
            defaultFilters=default_filters,
        )
        return ViewSchema(view=view)

    return None


def sandbox_helpers_directive(lists_sink, browser, sb) -> str:
    """Coder prompt text for the helpers this run actually has. Only enabled
    helpers are described (as load_step is), so the coder never reaches for
    one that would be None."""
    parts = []
    if lists_sink is not None:
        names = "; ".join(
            f"{l['slug']!r} (name {l['name']!r}, key {l['key']!r}, fields {', '.join(map(str, l['fields']))})"
            for l in lists_sink.names()
        )
        parts.append(
            "AGENT LISTS FROM CODE: add a `lists` parameter to generate_df to save rows to these Agent Lists: "
            f"{names}. Call `lists.submit('<slug>', records)` where records is a list of dicts keyed by "
            "field name (plain values; for an evidence-backed value use "
            "{'value': v, 'status': 'found', 'evidence': [{'quote': exact_text_from_the_page, 'ref': page_url}]}). "
            "Submit as you go (e.g. per page of results). Invalid values raise immediately; rows are saved only "
            f"after the run succeeds, at most {sb.max_list_rows} rows per run. submit returns counts, not rows. "
            "Still return a DataFrame of what you submitted (it is the step's result). "
            "Only submit when the user asked to fill or update the list."
        )
    if browser is not None:
        parts.append(
            "BROWSER FROM CODE: add a `browser` parameter to generate_df for pages that need JavaScript or "
            "clicking (pagination buttons, 'load more', tabs, filters). It drives one headless page: "
            "browser.goto(url) -> {url, status}; browser.click(selector); browser.fill(selector, text); "
            "browser.press(key, selector=None); browser.select(selector, value); browser.scroll(pixels=2000); "
            "browser.wait_for(selector, timeout=15); browser.text(selector=None) -> str; "
            "browser.html(selector=None) -> str; browser.url() -> str; "
            "browser.query_all(selector, attrs=None, fields=None) -> one dict per matching element: "
            "{'text': ..., <attr>: ...} for attrs (hrefs are absolute), plus per-item fields read INSIDE each element: "
            "{'name': 'css'} = text of the first match, 'css@href' = an attribute, ['css'] = list of every match's text. "
            "Extract records with ONE query_all per page, e.g. "
            "browser.query_all('.item', fields={'title': '.title', 'url': 'a@href', 'tags': ['.tag']}). "
            "Selectors are CSS or Playwright text selectors (\"text=Next\"). A missing element raises after the "
            "timeout: check with query_all before clicking an optional control. "
            f"Only URLs allowed by the browser connection open; at most {sb.max_pages} page loads per run. "
            + ("" if sb.allow_mutating_requests else
               "Form submissions (POST/PUT/DELETE) are blocked: the browser can only read. ")
            + "Prefer `http` (no browser) for plain HTML pages; it is much faster."
        )
    return ("\n\n" + "\n\n".join(parts)) if parts else ""


async def sandbox_llm_directive(llm_helper) -> str:
    """Coder prompt text for `llm`: the API and the models this user may use,
    each with its provider model id AND its record id (the value to pass as
    model=). Empty when the run has no `llm` or no usable model."""
    if llm_helper is None:
        return ""
    from app.ai.code_execution.sandbox_llm import llm_directive_text
    try:
        cat = await llm_helper.catalog()
    except Exception as e:  # noqa: BLE001 - the helper still errors clearly if used
        logger.warning("create_data: llm model catalog unavailable: %s", e)
        return ""
    text = llm_directive_text(cat, llm_helper.max_values_now,
                              llm_helper.max_values_background if llm_helper.can_background else None)
    return ("\n\n" + text) if text else ""


class CreateDataTool(Tool):
    # --- Visualization inference (post-execution) ---------------------------------------------
    @staticmethod
    def _build_viz_profile(formatted: Dict[str, Any], allow_llm_see_data: bool) -> Dict[str, Any]:
        info = formatted.get("info", {}) if isinstance(formatted, dict) else {}
        column_info = info.get("column_info") or {}
        cols = []
        for name, meta in (column_info.items() if isinstance(column_info, dict) else []):
            col = {
                "name": name,
                "dtype": meta.get("dtype"),
                "non_null_count": meta.get("non_null_count"),
                "unique_count": meta.get("unique_count"),
                "null_count": meta.get("null_count"),
            }
            # min/max are verbatim cell values. Expose them only when the LLM may
            # see data, except date/time ranges which stay as low-sensitivity
            # metadata useful for axis scaling.
            _dtype = str(meta.get("dtype", ""))
            if allow_llm_see_data or "datetime" in _dtype or "date" in _dtype:
                col["min"] = meta.get("min")
                col["max"] = meta.get("max")
            cols.append(col)
        profile: Dict[str, Any] = {
            "row_count": info.get("total_rows"),
            "column_count": info.get("total_columns"),
            "columns": cols,
        }
        if allow_llm_see_data:
            # Add a tiny head sample for better inference (privacy-aware)
            profile["head_rows"] = (formatted.get("rows") or [])[:5]
        return profile

    @staticmethod
    def _finalize_visualization(
        fallback_type: str,
        inferred_dm: Optional[Dict[str, Any]],
        formatted: Dict[str, Any],
        *,
        title: Optional[str],
        runtime_ctx: Dict[str, Any],
        style_fields: Optional[Dict[str, Any]] = None,
    ):
        """Build the final ``data_model`` and ``view`` for a result.

        The chart is derived deterministically from the result set, then the
        inference (when there is one) refines it one validated field at a time.
        The chart type stays pinned to the early/user-requested type; anything
        inference names that isn't a real column is dropped rather than allowed
        to blank the chart (app/ai/tools/chart_spec.py). Pure: the inline path
        and the background refinement share it, so both produce the same spec
        for the same inference.

        Returns ``(final_dm, view_payload, spec_meta)``.
        """
        final_dm, spec_meta = build_final_data_model(fallback_type, inferred_dm, formatted)
        if spec_meta.get("dropped") or spec_meta.get("demoted"):
            logger.warning(
                "create_data.viz_spec type=%s source=%s applied=%s dropped=%s demoted=%s",
                spec_meta.get("type"),
                spec_meta.get("source"),
                spec_meta.get("applied"),
                spec_meta.get("dropped"),
                spec_meta.get("demoted"),
            )
        else:
            logger.info(
                "create_data.viz_spec type=%s source=%s applied=%s",
                spec_meta.get("type"), spec_meta.get("source"), spec_meta.get("applied"),
            )
        # Deterministic guard: a single-value card must resolve to one numeric
        # cell (value column + row selector). It repairs what it can (missing
        # value column, series-name row filter via derive_kpi_row_filter) and
        # demotes the type to table when unresolvable — a card must never
        # render an arbitrary cell (the date row or a metric label).
        final_dm = ensure_single_value_card_renderable(final_dm, formatted)
        palette_theme = _infer_palette_theme(runtime_ctx) or "default"
        available_columns = [c.get("field") for c in formatted.get("columns", []) if c.get("field")]
        view_schema = build_view_from_data_model(
            final_dm, title=title, palette_theme=palette_theme,
            available_columns=available_columns, rows=formatted.get("rows") or [],
        )
        view_payload = view_schema.model_dump(exclude_none=True) if view_schema else None
        if not view_payload and final_dm.get("type"):
            view_payload = {"version": "v2", "view": {"type": final_dm.get("type")}}
        apply_chart_style(view_payload, style_fields or {})
        return final_dm, view_payload, spec_meta

    async def _refine_visualization(
        self,
        *,
        runtime_ctx: Dict[str, Any],
        user_prompt: str,
        messages_context: str,
        formatted: Dict[str, Any],
        allow_llm_see_data: bool,
        fallback_type: str,
        title: Optional[str],
        style_fields: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Background half of a deferred inference.

        Runs the inference pass, then the same finalization the inline path
        runs. Returns ``{"data_model", "view", "spec_meta"}``, or None when the
        inference produced nothing usable — the deterministic spec the tool
        already returned then stands. Never raises (except cancellation).
        """
        try:
            inference = await self._infer_visualization_model(
                runtime_ctx=runtime_ctx,
                user_prompt=user_prompt,
                messages_context=messages_context,
                formatted=formatted,
                allow_llm_see_data=allow_llm_see_data,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("create_data.viz_refine: inference failed", exc_info=True)
            return None
        inferred_dm = (inference or {}).get("data_model")
        if not inferred_dm:
            return None
        try:
            final_dm, view_payload, spec_meta = self._finalize_visualization(
                fallback_type, inferred_dm, formatted, title=title, runtime_ctx=runtime_ctx,
                style_fields=style_fields,
            )
        except Exception:
            logger.warning("create_data.viz_refine: finalization failed", exc_info=True)
            return None
        return {"data_model": final_dm, "view": view_payload, "spec_meta": spec_meta}

    async def _infer_visualization_model(
        self,
        runtime_ctx: Dict[str, Any],
        user_prompt: str,
        messages_context: str,
        formatted: Dict[str, Any],
        allow_llm_see_data: bool,
    ) -> Dict[str, Any]:
        """Ask a small LLM pass to pick visualization type and series from schema/stats (+sample).

        Returns a minimal DataModel dict validated against schema: at least { type, series? }.
        Fallback to {"type": "table", "series": []} on failure.
        """
        with tracer.start_as_current_span("create_data.infer_visualization") as span:
            return await self._infer_visualization_model_traced(span, runtime_ctx, user_prompt, messages_context, formatted, allow_llm_see_data)

    async def _infer_visualization_model_traced(self, span, runtime_ctx, user_prompt, messages_context, formatted, allow_llm_see_data):
        info = formatted.get("info", {}) if isinstance(formatted, dict) else {}
        span.set_attribute("data.row_count", info.get("total_rows", 0) or 0)
        span.set_attribute("data.column_count", info.get("total_columns", 0) or 0)
        base_usage_ctx = runtime_ctx.get("usage_limit_context")
        usage_ctx = (
            base_usage_ctx.for_source("create_data.viz_infer", runtime_ctx.get("tool_call_id"))
            if isinstance(base_usage_ctx, UsageLimitContext)
            else None
        )
        # Visualization inference is a bounded classification pass (pick chart
        # type + series from a data profile) with deterministic guardrails
        # downstream — it always runs on the small model when one is configured,
        # regardless of which model the planner/codegen used. Falls back to the
        # main model when no small model is set.
        viz_model = runtime_ctx.get("small_model") or runtime_ctx.get("model")
        llm = LLM(viz_model, usage_session_maker=async_session_maker, usage_context=usage_ctx,
                  reasoning_effort=runtime_ctx.get("reasoning_effort"))
        profile = self._build_viz_profile(formatted, allow_llm_see_data)

        # Fetch visualization-specific instructions
        viz_instructions = ""
        context_hub = runtime_ctx.get("context_hub")
        if context_hub and getattr(context_hub, "instruction_builder", None):
            try:
                # The instruction builder reads the agent's shared session;
                # serialize with parallel siblings (a collision used to drop
                # the visualization instructions silently).
                _lock = runtime_ctx.get("tool_db_lock")
                async with (_lock if _lock is not None else nullcontext()):
                    viz_section = await context_hub.instruction_builder.build(
                        categories=["visualizations", "visualization", "general"],
                    )
                # On demand (org setting) smart rules aren't inlined and this
                # step can't read the catalog, so it gets what the agent read.
                # Off: nothing is recorded, so this adds nothing.
                viz_section.read_items = list(getattr(context_hub, "read_instruction_items", {}).values())
                viz_section.cleared_ids = list(getattr(context_hub, "cleared_instruction_ids", None) or [])
                viz_instructions = viz_section.render() or ""
            except Exception:
                viz_instructions = ""

        # sorted(), not list(): ALLOWED_VIZ_TYPES is a set literal, so list() order
        # varies between processes (PYTHONHASHSEED). That line now lives in the cached
        # system prefix, and an unstable order would invalidate it on every restart.
        allowed_types = sorted(ALLOWED_VIZ_TYPES)

        # Build column names list for reference
        column_names = [c.get("name", "") for c in profile.get("columns", [])]
        
        # Build instructions block for prompt
        instructions_block = ""
        if viz_instructions:
            instructions_block = f"""
ORGANIZATION VISUALIZATION INSTRUCTIONS:
{viz_instructions}

"""
        
        # Same split as the coder: the role, the org visualization instructions and
        # the rules/examples block are identical for every create_data call, so they
        # go in `system` where inference_stream_v2 puts a cache breakpoint. Only the
        # columns, conversation context, user prompt and data profile vary per call.
        # NOTE: this whole prompt is ~3k tokens, which is below Claude Haiku 4.5's
        # 4096-token minimum cacheable prefix — on a Haiku small-model this split is
        # correct but caches nothing. It pays off on Sonnet (1024) and Opus (512).
        viz_system = f"""Role: visualization planner. Analyze the data profile and choose the best visualization type.
{instructions_block}
═══════════════════════════════════════════════════════════════════════════════
RULES FOR METRIC_CARD (KPI display)
═══════════════════════════════════════════════════════════════════════════════

Use metric_card when showing a single key metric. The "value" field should be an exact column name.

Detecting the value column:
- Look for columns with names like: revenue, total, amount, count, sum, value, sales, profit, cost
- Avoid using date/time columns (year, month, date, week, day) as the value
- Avoid using ID columns as the value
- Pick the column that represents the metric the user asked about

DETECTING TIME-SERIES FOR SPARKLINE:
If row_count > 1 AND there's a time column (month, date, week, year, period, day), enable sparkline:
- sparkline_column: same as value column (the metric to plot over time)
- sparkline_x: the time column (month, date, etc.)

EXAMPLE 1 - Monthly revenue data (7 rows):
Columns: ["year", "month", "revenue"]
CORRECT:
{{"type": "metric_card", "series": [{{"name": "Revenue", "value": "revenue", "sparkline_column": "revenue", "sparkline_x": "month"}}]}}

WRONG (uses generic "value" instead of actual column name):
{{"type": "metric_card", "series": [{{"name": "Revenue", "value": "value"}}]}}

EXAMPLE 2 - Single total row:
Columns: ["total_sales"]
CORRECT:
{{"type": "metric_card", "series": [{{"name": "Total Sales", "value": "total_sales"}}]}}

EXAMPLE 3 - Revenue with comparison:
Columns: ["current_revenue", "change_pct"]
CORRECT:
{{"type": "metric_card", "series": [{{"name": "Revenue", "value": "current_revenue", "comparison": "change_pct"}}]}}

═══════════════════════════════════════════════════════════════════════════════
OTHER CHART TYPES
═══════════════════════════════════════════════════════════════════════════════

Allowed types: {", ".join(allowed_types)}

Series contracts:
- bar/line/area: [{{"name", "key", "value", "aggregation?"}}] — both `key` and `value` are required.
- pie/map: [{{"name", "key", "value", "aggregation?"}}]
- scatter: [{{"name", "x", "y", "aggregation?"}}] (+ size optional)
- heatmap: [{{"name", "x", "y", "value", "colorScheme", "showValues", "aggregation?"}}]
  - colorScheme: "blue" | "green" | "red" | "violet" | "orange" (default: "blue")
  - showValues: true | false (default: true) — whether to show values in cells
- table: series: []

For bar/line/area charts:
- "key" = the category column (x-axis), required — usually a date, name, or category column
- "value" = the numeric column (y-axis), required — the metric to display
- Include both "key" and "value" in every series entry.

DETECTING GROUP_BY (for multi-series grouped bar/line/area charts):
- If the data has a CATEGORICAL column that creates MULTIPLE ROWS per x-axis value, use "group_by"
- Look at unique_count in the data profile: if a column has few unique values (2-10) that repeat across x-axis categories, it's likely a grouping column
- Common group_by column names: category, type, group, segment, channel, region, product, source, status
- When group_by is used, each unique value in that column becomes a separate series (colored bar/line)

EXAMPLE 1 - Simple bar chart (one value per x-axis category):
Columns: ["date", "max_bitcoin_price"]
CORRECT:
{{"type": "bar_chart", "series": [{{"name": "Max Bitcoin Price", "key": "date", "value": "max_bitcoin_price"}}]}}

EXAMPLE 2 - Grouped bar chart (multiple categories per x-axis value):
Columns: ["month", "revenue_group", "revenue"]
Data pattern: Each month has multiple rows (one per revenue_group: CARDS, FX, SAAS, etc.)
CORRECT (with group_by):
{{"type": "bar_chart", "series": [{{"name": "Revenue", "key": "month", "value": "revenue"}}], "group_by": "revenue_group"}}

WRONG (missing group_by - all bars will show same value!):
{{"type": "bar_chart", "series": [{{"name": "Revenue", "key": "month", "value": "revenue"}}]}}

EXAMPLE 3 - Line chart with multiple series by category:
Columns: ["date", "channel", "sales"]
Data pattern: Each date has rows for different channels (online, retail, wholesale)
CORRECT:
{{"type": "line_chart", "series": [{{"name": "Sales", "key": "date", "value": "sales"}}], "group_by": "channel"}}

WRONG (missing key - will break the chart):
{{"type": "bar_chart", "series": [{{"name": "Max Bitcoin Price", "value": "max_bitcoin_price"}}]}}

HEATMAP EXAMPLE:
Columns: ["day_of_week", "hour", "activity_count"]
Data pattern: Each combination of day_of_week and hour has a value
CORRECT:
{{"type": "heatmap", "series": [{{"name": "Activity", "x": "hour", "y": "day_of_week", "value": "activity_count", "colorScheme": "blue", "showValues": true}}]}}

DECISION LOGIC:
1. Single numeric value → metric_card
2. Multiple rows with time column + numeric value → metric_card WITH sparkline
3. Category + values → bar_chart or pie_chart
4. Two numeric columns → scatter_plot
5. Time series for trends → line_chart or area_chart
6. Two categorical columns + numeric value (matrix/grid data) → heatmap
7. Raw data display → table

═══════════════════════════════════════════════════════════════════════════════
Granularity: aggregation and default filters
═══════════════════════════════════════════════════════════════════════════════

Data is often granular — many rows per x-axis category or per metric value. Pick
an "aggregation" on each series or emit top-level "filters" to reduce the rows
to one per bucket.

Detecting granularity:
- Compute expected_rows = unique_count(chosen_key) × unique_count(group_by or 1).
- If row_count exceeds expected_rows, the data has multiple rows per bucket —
  pick an aggregation or a filter. Without one the chart shows only the first
  row per bucket, which is usually wrong.

Aggregation values: "sum" | "avg" | "count" | "min" | "max"
- sum: totals (revenue, amount, qty) — the common default
- avg: averages (price, score, rating)
- count: row counts (transactions, events) — rarely the `value` column itself
- min/max: extrema (latest price, highest score)

Aggregation example (cartesian, granular transactions):
Columns: ["transaction_date", "amount", "region"]
row_count: 5,000; unique_count(transaction_date): 30; unique_count(region): 4
Expected rows without aggregation: 30 × 4 = 120, but the profile shows 5,000 — granular.
Recommended (aggregate sum per date+region):
{{"type": "bar_chart", "series": [{{"name": "Revenue", "key": "transaction_date", "value": "amount", "aggregation": "sum"}}], "group_by": "region"}}

Aggregation example (metric_card, granular daily sales):
Columns: ["date", "sales"]
row_count: 365; unique_count(date): 365
Without aggregation, metric_card shows the first row's sales only (not a KPI).
Recommended:
{{"type": "metric_card", "series": [{{"name": "Total Sales", "value": "sales", "aggregation": "sum"}}]}}

Default filters (alternative to aggregation):
Use "filters" at the top level to reduce granular data down to a single row per
bucket when the user's intent is clearly "just the latest" or "just this one
segment". Filters open the widget pre-filtered and remain user-editable.

Filter shape: [{{"column": "<column>", "operator": "<op>", "value": <value>}}]
Operators: "equals", "not_equals", "contains", "not_contains", "starts_with",
"ends_with", "greater_than", "less_than", "gte", "lte", "before", "after",
"is_empty", "is_not_empty".

Default filters example (pick latest period):
Columns: ["month", "revenue"]
User prompt: "show this month's revenue"
{{"type": "metric_card", "series": [{{"name": "Revenue", "value": "revenue"}}],
  "filters": [{{"column": "month", "operator": "equals", "value": "2024-06"}}]}}

Prefer aggregation when the intent is "all data, summarized". Prefer filters
when the intent is "this specific slice". Setting both is rarely useful.

═══════════════════════════════════════════════════════════════════════════════
DISPLAY FORMATTING (optional: count / metric_card, and the values of line, bar and area charts)
═══════════════════════════════════════════════════════════════════════════════

The data is raw numeric; presentation is applied at render time. For a
single-value card, or for the values of a line, bar or area chart (its value
axis and tooltip), you may add a top-level "display" object:

{{"display": {{"format": "currency", "currency": "ILS"}}}}

- format: "number" | "currency" | "percent" | "compact"
- currency: ISO-4217 code (ILS, USD, EUR, ...) — set it whenever format is "currency"
- prefix / suffix: short literal unit strings (e.g. "%", " units") when a currency code doesn't apply

Choose based on the metric's meaning. The currency is the one the DATA is in, as stated by the organization
instructions, the source or the column names (e.g. {{"format": "currency", "currency": "EUR"}} when they say so).
The language of the question never sets the currency. When the currency isn't stated anywhere, use USD for money;
never use another code unless something states it.
A percentage → {{"format": "percent"}}; "percent" means the values are already percentages (12.5 means 12.5%).
Omit "display" when plain numbers are right.

═══════════════════════════════════════════════════════════════════════════════
OUTPUT FORMAT
═══════════════════════════════════════════════════════════════════════════════

Return only valid JSON:
{{"type": "...", "series": [...], "group_by": "column_name_or_null", "filters": [...], "display": {{...}}}}

Include "group_by" when the data has multiple rows per x-axis category that should be shown as separate colored series.
Include "aggregation" on each series entry when rows are granular.
Include "filters" only when narrowing the data to a specific slice."""

        prompt = f"""Use the exact column names from the data. Available columns are: {column_names}

Context: {messages_context or "None"}
User prompt: {user_prompt or "None"}

Data profile:
{json.dumps(profile, ensure_ascii=False, indent=2)}

Reminder: use exact column names from: {column_names}
Do not use generic placeholders like "value" unless that is the actual column name."""

        _viz_t0 = _time.perf_counter()
        raw = None
        try:
            chunks: list[str] = []
            async for evt in llm.inference_stream_v2(
                messages=[Message(role="user", content=prompt)],
                system=viz_system,
                usage_scope="create_data.viz_infer",
            ):
                if isinstance(evt, TextDeltaEvent):
                    chunks.append(evt.text)
            raw = "".join(chunks) or None
        except Exception:
            raw = None
        finally:
            logger.info(
                "create_data.viz_infer elapsed_ms=%.0f got_raw=%s",
                (_time.perf_counter() - _viz_t0) * 1000.0,
                raw is not None,
            )

        candidate = {"type": "table", "series": []}
        view_options: Dict[str, Any] | None = None
        if raw:
            # Models routinely wrap the JSON in ```json fences and append a prose
            # "Rationale" section despite the "return only JSON" instruction, so a
            # bare json.loads(raw) throws and the breakdown is silently lost.
            # Extract the first balanced JSON object instead.
            candidate_json = _extract_json_object(raw)
            if candidate_json is None:
                logger.warning(
                    "create_data.viz_infer: could not parse JSON from model output; "
                    "falling back to the deterministic chart spec. raw=%r",
                    (raw or "")[:400],
                )
            if isinstance(candidate_json, dict):
                # Deliberately NOT validated through DataModel here. Whole-reply
                # validation meant one bad field (a `value` list, a filter keyed
                # `field`/`op`, `"type": "bar"`) discarded the entire candidate —
                # series, group_by and all — and the forced chart type then had
                # nothing to draw. Every field is instead validated individually
                # against the real result columns in `apply_inference_overrides`,
                # so a bad field costs that field and nothing else.
                candidate = {
                    k: v for k, v in candidate_json.items()
                    if k in {"type", "series", "group_by", "sort", "limit", "filters"}
                }
                # Presentation formatting (currency/percent/prefix) — validated
                # separately since it's a view concern, not part of DataModel.
                display = sanitize_display_options(candidate_json.get("display"))
                if display:
                    candidate["display"] = display
                # Extract optional view mappings (limit/sort/colors) from candidate_json.view
                try:
                    view = candidate_json.get("view") if isinstance(candidate_json, dict) else None
                    if isinstance(view, dict):
                        # limit
                        if view.get("limit") is not None and candidate.get("limit") is None:
                            candidate["limit"] = view.get("limit")
                        # sort { by, order }
                        sort = view.get("sort")
                        if isinstance(sort, dict) and not candidate.get("sort"):
                            by = sort.get("by") or sort.get("field")
                            order = str(sort.get("order") or "asc").lower()
                            if by:
                                candidate["sort"] = [{"field": by, "direction": ("desc" if order.startswith("d") else "asc")}]
                        # colors → view.options.colors
                        colors = None
                        if isinstance(view.get("colors"), list):
                            colors = view.get("colors")
                        elif isinstance(view.get("color"), str):
                            colors = [view.get("color")]
                        if colors:
                            view_options = {"colors": colors}
                except Exception:
                    pass

        # Normalize: ensure series exists for non-table types
        if candidate.get("type") != "table" and not candidate.get("series"):
            candidate["series"] = []
        span.set_attribute("viz.inferred_type", candidate.get("type", "table"))

        # Emit a progress event for UI when series/type are inferred
        try:
            chart_type = candidate.get("type")
            if chart_type and chart_type != "table":
                await asyncio.sleep(0)  # keep cooperative
                payload = {
                    "stage": "series_configured",
                    "series": candidate.get("series") or [],
                    "chart_type": chart_type,
                    "timing": False,
                }
                if view_options:
                    payload["view"] = {"type": chart_type, "options": view_options}
                yield_event = ToolProgressEvent(
                    type="tool.progress",
                    payload=payload,
                )
                # Use synchronous yield pattern by returning a marker to the caller
                return {"data_model": candidate, "progress_event": yield_event, "view_options": view_options}
        except Exception:
            pass
        return {"data_model": candidate, "progress_event": None, "view_options": view_options}
    @staticmethod
    async def _build_schemas_excerpt(context_hub, context_view, user_text: str, top_k: int = 10) -> str:
        """Best-effort schema excerpt similar to CreateWidgetTool, with keyword fallback."""
        try:
            import re
            if context_hub and getattr(context_hub, "schema_builder", None):
                tokens = [t.lower() for t in re.findall(r"[a-zA-Z0-9_]{3,}", user_text or "")]
                seen = set()
                keywords = []
                for t in tokens:
                    if t in seen:
                        continue
                    seen.add(t)
                    keywords.append(t)
                    if len(keywords) >= 3:
                        break
                name_patterns = [f"(?i){re.escape(k)}" for k in keywords] if keywords else None

                _t0 = _time.perf_counter()
                ctx = await context_hub.schema_builder.build(
                    with_stats=True,
                    name_patterns=name_patterns,
                )
                logger.info(
                    "create_data.schema_build stage=fallback_excerpt elapsed_ms=%.0f patterns=%d",
                    (_time.perf_counter() - _t0) * 1000.0,
                    len(name_patterns or []),
                )
                return ctx.render_combined(top_k_per_ds=top_k, index_limit=0, include_index=False)
            _schemas_section_obj = getattr(context_view.static, "schemas", None) if context_view else None
            return _schemas_section_obj.render("gist") if _schemas_section_obj else ""
        except Exception:
            _schemas_section_obj = getattr(context_view.static, "schemas", None) if context_view else None
            return _schemas_section_obj.render() if _schemas_section_obj else ""

    @staticmethod
    def _resolve_group_from_static(static_schemas, ds_id: Optional[str], name_patterns: List[str]):
        """Resolve one tables_by_source group from the in-memory schema context.

        Mirrors the schema builder's own name filter (``re.search`` per
        pattern) and grouping. Returns the resolved group(s), or None when any
        requested table has no match there — the caller then builds from the
        DB, since the static context is top-k capped.
        """
        import re
        sections = list(getattr(static_schemas, "data_sources", None) or [])
        if not sections:
            return None
        try:
            compiled = [re.compile(p) for p in name_patterns]
        except re.error:
            return None
        matched_by_ds: Dict[str, List[str]] = {}
        pattern_hit = [False] * len(compiled)
        for ds in sections:
            ds_info = getattr(ds, "info", None)
            sec_id = str(getattr(ds_info, "id", "") or "") if ds_info else ""
            if ds_id and sec_id != ds_id:
                continue
            for t in (getattr(ds, "tables", None) or []):
                name = getattr(t, "name", None) or ""
                hits = [i for i, rp in enumerate(compiled) if rp.search(name)]
                if not hits:
                    continue
                for i in hits:
                    pattern_hit[i] = True
                matched_by_ds.setdefault(sec_id or "__all__", []).append(name)
        if not all(pattern_hit):
            return None
        if ds_id:
            return [{"data_source_id": ds_id, "tables": matched_by_ds.get(ds_id, [])}]
        return [
            {"data_source_id": (None if k == "__all__" else k), "tables": v}
            for k, v in matched_by_ds.items() if v
        ]

    @staticmethod
    async def _resolve_active_tables(
        tables_by_source: List[Any],
        schema_builder,
        data_sources: Optional[List[Any]] = None,
        db_lock: Optional["asyncio.Lock"] = None,
        static_schemas: Any = None,
    ) -> tuple[List[Dict[str, Any]], List[str]]:
        """Resolve table patterns to active tables only.

        static_schemas: the run's already-built schema context
        (``context_view.static.schemas`` — same builder, user and active-only
        filter). A group whose every requested table is found there resolves
        in memory; otherwise it falls back to a schema build, as before. The
        static context is top-k capped, which is why a miss falls back rather
        than meaning "not found".

        Args:
            tables_by_source: List of TablesBySource with table names/patterns
            schema_builder: SchemaContextBuilder instance
            data_sources: Optional list of data sources to get all ds_ids
            db_lock: Optional asyncio.Lock serializing access to the shared
                long-lived DB session. ``schema_builder.build`` issues
                ``await self.db.execute(...)`` on the agent's single AsyncSession,
                which is NOT safe for concurrent use. When several tool calls run
                in one parallel batch (e.g. multiple create_data), their
                resolution reads overlap on that one session and all-but-one
                raise — previously swallowed below as "no active tables matched".
                Holding this lock (the agent's ``_tool_db_lock``) around the build
                removes the contention; the read is fast, so the LLM/codegen work
                of sibling calls still overlaps freely. ``None`` (tests / direct
                callers with no shared session) skips locking.

        Returns:
            (resolved_tables_by_source, warnings) where:
            - resolved_tables_by_source: List of dicts with resolved active table names
            - warnings: List of warning messages for patterns with no matches.
              An internal failure (a raised exception, e.g. concurrent session
              use) is tagged with ``_RESOLUTION_INTERNAL_ERROR_MARKER`` so the
              caller can distinguish it from a genuine name mismatch.
        """
        import re

        _guard = db_lock if db_lock is not None else nullcontext()

        with tracer.start_as_current_span("create_data.resolve_active_tables") as span:
            span.set_attribute("tables_by_source.count", len(tables_by_source or []))

            if not tables_by_source or not schema_builder:
                return [], ["No tables_by_source or schema_builder provided"]

            resolved: List[Dict[str, Any]] = []
            warnings: List[str] = []

            for group in tables_by_source:
                ds_id = str(group.data_source_id) if getattr(group, "data_source_id", None) else None
                input_tables = getattr(group, "tables", []) or []

                if not input_tables:
                    continue

                # Build name_patterns from table names (always escaped as literal)
                name_patterns: List[str] = []
                for name in input_tables:
                    if not isinstance(name, str) or not name.strip():
                        continue
                    name = name.strip()
                    # Always escape - table names are concrete references, not regex patterns
                    esc = re.escape(name)
                    name_patterns.append(f"(?i)(?:^|[./]){esc}$")

                if not name_patterns:
                    continue

                static_hit = CreateDataTool._resolve_group_from_static(static_schemas, ds_id, name_patterns)
                if static_hit is not None:
                    resolved.extend(static_hit)
                    continue

                # Resolve via schema_builder (only returns active tables)
                try:
                    _t0 = _time.perf_counter()
                    async with _guard:
                        ctx = await schema_builder.build(
                            with_stats=False,
                            data_source_ids=[ds_id] if ds_id else None,
                            name_patterns=name_patterns,
                        )
                    logger.info(
                        "create_data.schema_build stage=resolve_active ds_id=%s elapsed_ms=%.0f patterns=%d",
                        ds_id,
                        (_time.perf_counter() - _t0) * 1000.0,
                        len(name_patterns),
                    )

                    # Extract resolved table names per data source
                    matched_by_ds: Dict[str, List[str]] = {}
                    for ds in (getattr(ctx, "data_sources", []) or []):
                        ds_info = getattr(ds, "info", None)
                        resolved_ds_id = getattr(ds_info, "id", None) if ds_info else None
                        for t in (getattr(ds, "tables", []) or []):
                            tbl_name = getattr(t, "name", None)
                            if tbl_name:
                                key = str(resolved_ds_id) if resolved_ds_id else "__all__"
                                matched_by_ds.setdefault(key, []).append(tbl_name)

                    # Build resolved group(s)
                    if ds_id:
                        # Scoped to specific ds_id
                        matched = matched_by_ds.get(ds_id, [])
                        if matched:
                            resolved.append({"data_source_id": ds_id, "tables": matched})
                        else:
                            warnings.append(f"No active tables matched patterns {input_tables} in data source {ds_id}")
                    else:
                        # Cross-source: create one group per ds that had matches
                        any_match = False
                        for resolved_ds_id, matched in matched_by_ds.items():
                            if matched:
                                any_match = True
                                actual_ds_id = None if resolved_ds_id == "__all__" else resolved_ds_id
                                resolved.append({"data_source_id": actual_ds_id, "tables": matched})
                        if not any_match:
                            warnings.append(f"No active tables matched patterns {input_tables} across any data source")

                except Exception as e:
                    # A raise here is an INTERNAL failure (most often concurrent
                    # use of the shared AsyncSession — see db_lock above), NOT
                    # "these table names don't exist". Log it and tag the warning
                    # so it can never again be silently reported to the planner as
                    # a plain "no active tables matched" name mismatch.
                    logger.exception(
                        "create_data._resolve_active_tables raised for %s (ds_id=%s)",
                        input_tables, ds_id,
                    )
                    warnings.append(
                        f"{_RESOLUTION_INTERNAL_ERROR_MARKER} for {input_tables}: "
                        f"{type(e).__name__}: {e}"
                    )

            span.set_attribute("tables.resolved_count", sum(len(g.get("tables", [])) for g in resolved))
            return resolved, warnings

    @staticmethod
    def build_success_observation(
        *,
        summary: str,
        data_preview: Dict[str, Any],
        data: Dict[str, Any],
        allow_llm_see_data: bool,
        source_flagged: bool,
        call_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Build the planner result for a successful data query.

        The observation's preview carries the plain ``column_sums`` block; the
        ``data_preview`` argument (the tool output's preview) is not changed. A
        result the data source flagged as possibly incomplete gets no block:
        "sum of all N rows" would contradict the flag.
        """
        info = data.get("info", {})
        return {
            "summary": summary,
            "data_preview": data_preview if source_flagged else with_column_sums(data_preview, data, call_id=call_id),
            "stats": clamp_stats(info) if allow_llm_see_data else clamp_stats(gate_stats_for_privacy(info)),
            "analysis_complete": False,
            "final_answer": None,
        }

    @staticmethod
    def build_execution_failure_observation(code_errors, query_timings) -> dict:
        """Build the planner result for a failed data query."""
        error_observation = {
            "summary": "Create data failed",
            "error": {
                "type": "execution_failure",
                "message": "execution failed (validation or execution error)",
            },
        }
        summary = CreateDataTool._summarize_errors(code_errors)
        # Merge summary fields without clobbering error.type
        if summary.get("retry_summary"):
            error_observation["retry_summary"] = summary["retry_summary"]
        if summary.get("error_message"):
            error_observation["error"]["message"] = summary["error_message"]
        if summary.get("error_detail"):
            error_observation["error"]["detail"] = summary["error_detail"]

        # Surface the DB-level error and failing SQL — these come from the
        # QueryCapturingClientWrapper and are much more actionable for the
        # planner than the Python-level "Execution error: ..." string.
        try:
            failed_timings = [t for t in (query_timings or []) if t.get("error")]
            if failed_timings:
                # A caught refusal must survive later queries in the same
                # attempt, including a fallback that fails differently: the
                # first refusal (it is what ended the attempt), else the last
                # terminal error, else the last error.
                last_failed = next(
                    (t for t in failed_timings if t.get("refusal")),
                    next((t for t in reversed(failed_timings) if t.get("terminal")), failed_timings[-1]),
                )
                error_observation["error"]["db_message"] = (
                    last_failed.get("error_message") or last_failed.get("error")
                )
                if last_failed.get("error_type") == "table_access_denied":
                    # The code attempt is terminal, not the conversation.
                    # Let the planner explain in the user's language and
                    # finish independent work; never publish a raw diagnostic.
                    error_observation["error"]["type"] = "table_access_denied"
                    error_observation["error"]["message"] = error_observation["error"]["db_message"]
                    if last_failed.get("refused_by") == "connection":
                        # A file connection: no table selection, only the
                        # tables its files provide (the message lists them).
                        error_observation["retry_guidance"] = (
                            "The query names a table that this connection does not have, or one "
                            "whose data is not prepared yet. Query only the tables the error lists "
                            "for this connection; do not guess other names. "
                            "Explain any remaining limitation in the user's language and "
                            "continue independent permitted parts of the task."
                        )
                    elif last_failed.get("refused_by") == "unknown_table":
                        # A name no table of the agent has: a wrong name to
                        # correct, not a table an admin turned off.
                        error_observation["retry_guidance"] = (
                            "The query names a table that is not in this agent's table list, so the name is "
                            "probably wrong, even if an instruction mentions it. Find the right table in the "
                            "agent's schema (the error may list close names), check that its columns fit the "
                            "question, and query it once more. Do not guess other names. If no table fits, "
                            "tell the user in their language that no such table was found; do not say it "
                            "only needs to be enabled."
                        )
                    else:
                        error_observation["retry_guidance"] = (
                            "This query was refused by the agent's table selection. "
                            "Do not retry the denied table through different SQL syntax. "
                            "Check the active catalog before choosing an enabled alternative; "
                            "instructions mentioning a table do not enable it. "
                            "Explain any remaining limitation in the user's language and "
                            "continue independent permitted parts of the task."
                        )
                elif last_failed.get("error_type") in ("cancelled_by_admin", "connection_busy"):
                    # Ends this code attempt (no rewrite/resend), not the
                    # conversation: the planner tells the user what happened
                    # in their language and may finish independent work.
                    kind = last_failed["error_type"]
                    error_observation["error"]["type"] = kind
                    error_observation["error"]["message"] = error_observation["error"]["db_message"]
                    error_observation["retry_guidance"] = (
                        "A connection admin cancelled this query. Do not run it again, in this or any "
                        "other form. Tell the user it was cancelled by an admin of the connection; "
                        "continue only with parts of the task that do not need this query."
                        if kind == "cancelled_by_admin" else
                        "The connection was at its limit of concurrent queries and no slot opened in "
                        "time. Do not retry right away and do not rewrite the query. If the message "
                        "says the queries belong to this run, combine them or run them one at a time; "
                        "otherwise tell the user the connection is busy and to try again shortly."
                    )
                elif last_failed.get("terminal"):
                    error_observation["error"]["type"] = "infrastructure_failure"
                    error_observation["terminal_execution_error"] = True
                    error_observation["analysis_complete"] = True
                    error_observation["final_answer"] = last_failed.get("error")

                if last_failed.get("sql"):
                    error_observation["error"]["failed_sql"] = last_failed["sql"]
        except Exception:
            # Never let observation assembly mask the primary failure.
            pass

        return error_observation

    @staticmethod
    def _summarize_errors(errors) -> dict:
        """Summarize retry errors for the planner observation.

        Keeps the DB/driver error detail that usually sits on lines 2+ of a
        Python traceback (DuckDB "Binder Error: column X not found", pyodbc
        "[42S22] Invalid column name", etc.) instead of truncating to the first
        line. Traceback frames (`  File "..."`) are dropped — they're noise for
        the planner but the underlying exception text is retained.
        """
        last_text = (errors[-1][1] if errors else "") or ""
        # Keep non-empty lines, drop `File "..."` frame lines.
        cleaned_lines = [
            ln for ln in last_text.splitlines()
            if ln.strip() and not ln.lstrip().startswith('File "')
        ]
        # Primary message: first non-frame line (usually "Execution error: ...").
        summary_line = cleaned_lines[0][:500] if cleaned_lines else ""
        # Full cleaned detail for the planner to reason about.
        detail = "\n".join(cleaned_lines)[:1500]
        payload = {
            "retry_summary": {
                "attempts": int(len(errors or [])),
                "succeeded": False,
                "error_count": int(len(errors or [])),
                "last_error_message": summary_line or detail[:300],
            }
        }
        if summary_line or detail:
            payload["error_detail"] = detail or summary_line
            payload["error_message"] = summary_line or detail[:300]
        return payload

    async def _build_sandbox_helpers(self, runtime_ctx: Dict[str, Any], organization_settings):
        """`lists` / `browser` for this run's generated code, per the org's
        Sandbox settings, plus the prompt text that documents them. Returns
        (None, "") when neither applies. Re-runs of the saved code build theirs
        with the same build_sandbox_helpers (their `lists` saves nothing)."""
        from app.ai.code_execution.sandbox_helpers import build_sandbox_helpers, sandbox_settings
        sb = sandbox_settings(organization_settings)
        if not (sb.lists or sb.browser or sb.llm):
            return None, ""
        lists_sink = None
        if sb.lists and runtime_ctx.get("list_writes_allowed"):
            try:
                from app.services.agent_lists.sandbox_sink import SandboxListSink, load_sandbox_lists
                async with async_session_maker() as _db:
                    _lists = await load_sandbox_lists(
                        _db, runtime_ctx.get("report"), runtime_ctx.get("user"), runtime_ctx.get("organization"),
                        platform_context=runtime_ctx.get("platform_context"),
                    )
                if _lists:
                    lists_sink = SandboxListSink(lists=_lists, max_rows=sb.max_list_rows)
            except Exception as e:
                logger.warning("create_data: sandbox lists unavailable: %s", e)
        # The same builder every re-run of this code uses (Publish, refresh).
        from app.ai.code_execution.sandbox_helpers import LLMScope
        _org = runtime_ctx.get("organization")
        _user = runtime_ctx.get("user")
        _report = runtime_ctx.get("report")
        helpers = build_sandbox_helpers(
            organization_settings, getattr(_report, "data_sources", None),
            rerun=False, lists_sink=lists_sink,
            llm_scope=LLMScope(
                organization_id=str(_org.id) if _org is not None else None,
                user_id=str(_user.id) if _user is not None else None,
                report_id=str(_report.id) if _report is not None else None,
            ),
        )
        if helpers is None:
            return None, ""
        if helpers.llm is not None:
            # llm.* plans its requests against the time this tool call has left.
            helpers.llm.run_deadline = runtime_ctx.get("tool_deadline_monotonic")
        directive = sandbox_helpers_directive(helpers.lists, helpers.browser, sb)
        directive += await sandbox_llm_directive(helpers.llm)
        return helpers, directive

    async def _commit_sandbox_helpers(self, helpers, runtime_ctx: Dict[str, Any]) -> Dict[str, Any]:
        """Save queued list rows and summarize what the code did (counts only)."""
        if helpers is None:
            return {}
        if getattr(helpers, "llm", None) is not None:
            # The code's LLM usage rows are written in the background; end the
            # agent session's open transaction first so they are not queued
            # behind it on SQLite, and wait so they exist when the run's cost
            # is rolled up (and summary() can say if any were dropped).
            try:
                _lock = runtime_ctx.get("tool_db_lock")
                _writer = runtime_ctx.get("db")
                if _writer is not None:
                    async with (_lock if _lock is not None else nullcontext()):
                        await _writer.commit()
                await helpers.llm.drain()
            except Exception as e:
                logger.warning("create_data: waiting for llm usage writes failed: %s", e)
        activity: Dict[str, Any] = dict(helpers.summary())
        sink = helpers.lists
        if sink is None:
            return activity
        pending = sink.take()
        queued = sum(len(v) for v in pending.values())
        if not queued:
            return activity
        activity["list_rows_queued"] = queued
        try:
            from app.services.agent_lists.sandbox_sink import commit_sandbox_submissions
            # Same discipline as the other writes in this tool: serialize with
            # parallel siblings and end the agent session's open transaction
            # first. On SQLite (single writer) an open write there would
            # otherwise hold the lock past busy_timeout ("database is locked").
            _lock = runtime_ctx.get("tool_db_lock")
            _writer = runtime_ctx.get("db")
            async with (_lock if _lock is not None else nullcontext()):
                if _writer is not None:
                    await _writer.commit()
                async with async_session_maker() as _db:
                    res = await commit_sandbox_submissions(
                        _db, pending,
                        report=runtime_ctx.get("report"), user=runtime_ctx.get("user"),
                        organization=runtime_ctx.get("organization"),
                        tool_execution_id=runtime_ctx.get("tool_call_id"),
                        extra_sources=helpers.page_texts.to_sources(),
                        platform_context=runtime_ctx.get("platform_context"),
                    )
        except Exception as e:
            logger.exception("create_data: saving list rows from code failed")
            activity["lists"] = {"saved": False, "error": f"{type(e).__name__}: {e}"[:300]}
            return activity
        activity["lists"] = {
            "inserted": res["inserted"], "updated": res["updated"], "unchanged": res["unchanged"],
            "rejected": res["rejected"],
            "per_list": [
                {k: v for k, v in e.items() if k != "list_id"} for e in res["lists"]
            ],
        }
        if res["errors"]:
            activity["lists"]["errors"] = res["errors"][:12]
        return activity

    @property
    def metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="create_data",
            description="Generate code from prompt and execute to return a data result as table or chart. Use this when you want to generate a tracked insight, or you have enough information to generate a widget. Call create_data for 1 insight at a time; independent insights may be requested as parallel calls in one response. Shape the output to the ask: scalar questions get a scalar ('how many' → COUNT), 'top N' → N rows, lists → the fields the user cares about. For row-returning queries include identity columns (primary/natural keys) so drill-downs don't need re-queries, and reuse the identity/dimension columns of related prior queries so results align across steps. Reuse over rebuild: when the data already exists in a prior step from this report (see <available_steps>) — especially when the user refers to it by name or asks to extend/modify a previous result — prefer create_data here, which loads that data via load_step instead of writing SQL from scratch. When a published entity in <entities> already answers the ask as-is or with different parameter values, call describe_entity (should_create=True, params={...}) instead — it materializes the saved query without generating code; use create_data with load_entity only when the entity's rows must be transformed or combined with other data — and when the entity declares parameters and the ask sets any of them (a time window, an account), say so in the prompt so the code calls load_entity(<entity>, params={...}) with those values instead of filtering its stored snapshot. Results are re-executed verbatim later (dashboard refresh, scheduled runs), so describe time windows RELATIVELY in your prompts — 'the latest day in the data', 'last 7 days at run time' — never as resolved literal dates, unless the user explicitly named a fixed date. Queries are subject to a per-connection timeout. When the user says how a table's numbers should look (thousands separators, digits after the decimal point, currency, percent), pass column_formats — the table applies it; never format numbers in the code.",
            category="action",
            version="1.0.0",
            input_schema=CreateDataInput.model_json_schema(),
            output_schema=CreateDataOutput.model_json_schema(),
            max_retries=0,
            timeout_seconds=180,
            idempotent=False,
            required_permissions=[],
            tags=["data", "code", "execution"],
            # Long queries may move to the background (lab flag
            # enable_background_tools); off by default.
            backgroundable=True,
            detach_after_setup=True,
            default_wait_s=120,
            max_background_s=1800,
            # Child profiles decide whether tracked queries are permitted.
            # Keep the tool eligible before that profile filter runs, so
            # validation and bulk list writes remain available to children.
            allowed_modes=["chat", "training", "subagent"],
        )

    @property
    def input_model(self) -> Type[BaseModel]:
        return CreateDataInput

    @property
    def output_model(self) -> Type[BaseModel]:
        return CreateDataOutput

    async def run_stream(self, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        with tracer.start_as_current_span("create_data.run_stream") as run_span:
            run_span.set_attribute("tool.title", (tool_input or {}).get("title", ""))
            async for event in self._run_stream_traced(run_span, tool_input, runtime_ctx):
                yield event

    async def _run_stream_traced(self, run_span, tool_input: Dict[str, Any], runtime_ctx: Dict[str, Any]) -> AsyncIterator[ToolEvent]:
        data = CreateDataInput(**tool_input)
        if not data.user_prompt:
            # The model no longer restates the question; the turn's own message is it.
            from app.ai.tools.implementations._memory_common import user_message
            data.user_prompt = user_message(runtime_ctx) or data.interpreted_prompt
        yield ToolStartEvent(type="tool.start", payload={"title": data.title})
        yield ToolProgressEvent(type="tool.progress", payload={"stage": "init"})

        # Context and views
        organization_settings = runtime_ctx.get("settings")
        context_view = runtime_ctx.get("context_view")
        context_hub = runtime_ctx.get("context_hub")

        # Early: signal intended artifact type and request step creation before code-gen
        early_viz_type = None
        try:
            # Single signal: declare type and pass the intended query title
            allowed_types = ALLOWED_VIZ_TYPES
            requested_type = None
            try:
                requested_type = str((tool_input or {}).get("visualization_type") or "").strip()
            except Exception:
                requested_type = None
            viz_type = requested_type if requested_type in allowed_types else "table"
            early_viz_type = viz_type
            yield ToolProgressEvent(
                type="tool.progress",
                payload={
                    "stage": "data_model_type_determined",
                    "data_model_type": viz_type,
                    "query_title": data.title,
                    "timing": False,
                },
            )
        except Exception:
            # Best-effort only; if creation fails now, later stages may still create
            pass

        # Determine data sources: tables and/or files
        resolved_tables: List[Dict[str, Any]] = []
        resolution_warnings: List[str] = []
        schemas_excerpt = ""
        
        # Get available files from context. When the caller named its inputs
        # (source_file_ids — e.g. the file execute_mcp just materialized), scope
        # to exactly those so `excel_files[0]` is unambiguous in the prompt and
        # the coder cannot pick a neighbouring file by mistake.
        from app.ai.tools.implementations._source_files import resolve_source_files
        from app.services.step_files import source_files_record

        scoped_files, source_directive, missing_source_ids = resolve_source_files(
            runtime_ctx, getattr(data, "source_file_ids", None)
        )
        if getattr(data, "source_file_ids", None) and not scoped_files:
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": {
                        "success": False,
                        "error_type": "source_file_not_found",
                        "error_message": (
                            f"None of the requested source files exist: "
                            f"{', '.join(missing_source_ids)}. Check the file_id "
                            "returned by the tool that produced the data."
                        ),
                    },
                    "observation": {
                        "summary": (
                            "create_data: source file(s) not found: "
                            f"{', '.join(missing_source_ids)}"
                        ),
                        "success": False,
                        "error": {
                            "type": "source_file_not_found",
                            "message": (
                                "None of the requested source_file_ids resolve to "
                                "an existing file: "
                                f"{', '.join(missing_source_ids)}. Use the file_id "
                                "returned by the producing tool, or attach the file."
                            ),
                            "missing_file_ids": list(missing_source_ids or []),
                        },
                    },
                },
            )
            return
        excel_files = scoped_files if scoped_files else runtime_ctx.get("excel_files", [])
        # A copy: the conversation's list can grow while this call runs.
        given_files = list(excel_files or [])
        has_tables_request = bool(data.tables_by_source)
        has_files = bool(excel_files)
        
        # Resolve tables only if tables_by_source is provided
        if has_tables_request:
            if not context_hub or not getattr(context_hub, "schema_builder", None):
                # Only fail on missing schema_builder if tables were requested and no files available
                if not has_files:
                    await log_tool_audit(
                        runtime_ctx,
                        action="tool.data_query_failed",
                        resource_type="report",
                        resource_id=str(runtime_ctx.get("report").id) if runtime_ctx.get("report") else None,
                        details={
                            "tool": "create_data",
                            "error_type": "configuration_error",
                            "error_message": "Schema builder not available in context",
                        },
                    )
                    yield ToolEndEvent(
                        type="tool.end",
                        payload={
                            "output": {
                                "success": False,
                                "error_type": "configuration_error",
                                "code": "",
                                "data": {},
                                "data_preview": {},
                                "stats": {},
                                "execution_log": "",
                                "errors": [],
                            },
                            "observation": {
                                "summary": "Table resolution failed - no schema builder available",
                                "error": {
                                    "type": "configuration_error",
                                    "message": "Schema builder not available in context",
                                },
                            },
                        },
                    )
                    return
                # If files exist, proceed without tables
            else:
                yield ToolProgressEvent(type="tool.progress", payload={"stage": "resolving_tables"})
                resolved_tables, resolution_warnings = await self._resolve_active_tables(
                    data.tables_by_source,
                    context_hub.schema_builder,
                    db_lock=runtime_ctx.get("tool_db_lock"),
                    static_schemas=getattr(getattr(context_view, "static", None), "schemas", None),
                )
        
        if any(str(g.data_source_id) == "builtin:bow" for g in (data.tables_by_source or [])) and "bow" not in runtime_ctx.get("ds_clients", {}):
            yield ToolErrorEvent(type="tool.error", payload={"error": "BOW data requires authorized training mode", "code": "FORBIDDEN"})
            return

        # Check if we have any data sources (tables or files)
        total_resolved = sum(len(g.get("tables", [])) for g in resolved_tables)

        # Sandbox helpers the org allows (Sandbox settings). Web fetch or a
        # browser in code makes a URL task a valid "no tables, no files" case.
        sandbox_helpers, helpers_directive = await self._build_sandbox_helpers(runtime_ctx, organization_settings)
        # The person's secrets this call named (app/ai/secrets.py): the code
        # reads them as secrets["NAME"]; the coder is told the names only.
        if data.secrets:
            run_secrets = runtime_ctx.get("secrets")
            secret_env, missing_secrets = (
                run_secrets.env_for(data.secrets, runtime_ctx.get("secret_call"))
                if run_secrets is not None else ({}, list(data.secrets))
            )
            if missing_secrets:
                yield ToolErrorEvent(type="tool.error", payload={
                    "error": (
                        f"No secret named {', '.join(missing_secrets)} is available to this user. Use a name "
                        "from <secrets>, or call request_secret to ask the user for it."
                    ),
                    "code": "SECRET_NOT_AVAILABLE",
                })
                return
            if secret_env:
                if sandbox_helpers is None:
                    from app.ai.code_execution.sandbox_helpers import SandboxHelpers
                    sandbox_helpers = SandboxHelpers()
                sandbox_helpers.secrets = secret_env
                sandbox_helpers.secret_redact = run_secrets.redact_text
                helpers_directive = (helpers_directive or "") + run_secrets.coder_directive(secret_env.keys())
                _secret_call = runtime_ctx.get("secret_call")
                if _secret_call is not None:
                    _secret_call.target = "generated code"
        # Requested number display is applied by the table (column_formats).
        # Seen live: the planner also echoed "format numbers with thousands
        # separators" into interpreted_prompt and the code returned
        # f"{x:,}" strings — text cells that the format can't touch and that
        # sort as text. Tables carry no numeric data contract of their own
        # (Coder._build_viz_directive is empty for them), so state it here.
        if data.column_formats:
            helpers_directive = (helpers_directive or "") + COLUMN_FORMATS_CODE_DIRECTIVE
        web_fetch_enabled = False
        try:
            from app.ai.code_execution.sandbox_helpers import sandbox_settings as _sb_settings
            from app.schemas.report_api_settings import report_disabled_tools
            web_fetch_enabled = _sb_settings(organization_settings).web_fetch and (
                "web_fetch" not in report_disabled_tools(runtime_ctx.get("report"))
            )
        except Exception:
            web_fetch_enabled = False
        web_fetch_enabled = web_fetch_enabled or bool(sandbox_helpers is not None and sandbox_helpers.browser is not None)

        if total_resolved == 0 and not has_files and not web_fetch_enabled:
            # No tables resolved AND no files available - fail. Distinguish the
            # three ways we land here so the planner (and any human reading the
            # step) sees the real cause instead of one flattened message:
            #   1. resolution raised internally (concurrent session use, etc.)
            #   2. the tool was called with no source at all (tables_by_source
            #      empty AND no file) — a planner slip, corrected by re-calling
            #      with tables; it is NOT a name mismatch.
            #   3. table names genuinely matched nothing active.
            _requested = [
                {"data_source_id": str(g.data_source_id), "tables": g.tables}
                for g in (data.tables_by_source or [])
            ] if data.tables_by_source else []
            _had_internal_error = any(
                _RESOLUTION_INTERNAL_ERROR_MARKER in (w or "")
                for w in (resolution_warnings or [])
            )
            _had_table_request = bool(data.tables_by_source)
            if _had_internal_error:
                _no_ds_type = "table_resolution_error"
                _no_ds_summary = "Table resolution failed (internal error)"
                _no_ds_message = (
                    "Table resolution failed due to an internal error, not a "
                    "table-name mismatch (see warnings). This is transient — "
                    "re-run the same create_data call."
                )
            elif not _had_table_request:
                _no_ds_type = "no_source_specified"
                _no_ds_summary = "No data source specified for create_data"
                _no_ds_message = (
                    "create_data was called with no tables_by_source and no file. "
                    "Pass tables_by_source (a data_source_id plus the table names "
                    "to query), or source_file_ids for file data, then call "
                    "create_data again. (Web fetch is disabled in this workspace, "
                    "so a URL-only task is not available either.)"
                )
            else:
                _no_ds_type = "no_data_sources"
                _no_ds_summary = "No data sources available - no tables matched and no files uploaded"
                _no_ds_message = (
                    "No active tables matched the requested patterns and no files "
                    "are available. Either provide valid table names in "
                    "tables_by_source or upload files."
                )
            await log_tool_audit(
                runtime_ctx,
                action="tool.table_resolution_failed",
                resource_type="report",
                resource_id=str(runtime_ctx.get("report").id) if runtime_ctx.get("report") else None,
                details={
                    "tool": "create_data",
                    "requested_tables": _requested,
                    "warnings": resolution_warnings,
                },
            )
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": {
                        "success": False,
                        "error_type": _no_ds_type,
                        "code": "",
                        "data": {},
                        "data_preview": {},
                        "stats": {},
                        "execution_log": "",
                        "errors": [],
                    },
                    "observation": {
                        "summary": _no_ds_summary,
                        "error": {
                            "type": _no_ds_type,
                            "message": _no_ds_message,
                            "warnings": resolution_warnings,
                            "requested_tables": [
                                {"data_source_id": g.data_source_id, "tables": g.tables}
                                for g in (data.tables_by_source or [])
                            ] if data.tables_by_source else [],
                        },
                    },
                },
            )
            return
        
        # Log the mode we're operating in
        if total_resolved > 0 and has_files:
            mode = "tables_and_files"
        elif total_resolved > 0:
            mode = "tables_only"
        else:
            mode = "files_only"
        
        yield ToolProgressEvent(type="tool.progress", payload={"stage": "data_sources_resolved", "mode": mode, "tables_count": total_resolved, "files_count": len(excel_files)})
        
        # Build schemas excerpt using resolved active tables (skip if file-only mode)
        # Same shared-AsyncSession hazard as _resolve_active_tables: this
        # schema_builder.build runs concurrently with sibling tool calls, so
        # serialize the DB read on the agent's lock.
        _excerpt_lock = runtime_ctx.get("tool_db_lock")
        _excerpt_guard = _excerpt_lock if _excerpt_lock is not None else nullcontext()
        if total_resolved > 0:
            try:
                # Collect all resolved table names for schema building
                all_resolved_names: List[str] = []
                ds_ids: List[str] = []
                for group in resolved_tables:
                    if group.get("data_source_id"):
                        ds_ids.append(group["data_source_id"])
                    all_resolved_names.extend(group.get("tables", []))

                ds_scope = list(set(ds_ids)) if ds_ids else None
                # Use exact name patterns for resolved tables
                import re
                name_patterns = [f"(?i)(?:^|\\.){re.escape(n)}$" for n in all_resolved_names] if all_resolved_names else None

                _t0 = _time.perf_counter()
                async with _excerpt_guard:
                    ctx = await context_hub.schema_builder.build(
                        with_stats=True,
                        data_source_ids=ds_scope,
                        name_patterns=name_patterns,
                    )
                logger.info(
                    "create_data.schema_build stage=final_excerpt elapsed_ms=%.0f ds_count=%d patterns=%d",
                    (_time.perf_counter() - _t0) * 1000.0,
                    len(ds_scope or []),
                    len(name_patterns or []),
                )
                # Columns the planner named (e.g. found with describe_tables
                # `columns`) lead each wide table's column list for the coder.
                from app.ai.context.column_ranking import promote_mentioned_columns
                promote_mentioned_columns(ctx, data.interpreted_prompt, data.user_prompt)
                schemas_excerpt = ctx.render_combined(top_k_per_ds=20, index_limit=0, include_index=False)
            except Exception:
                # Fallback to keyword-based excerpt if resolution-based build fails
                raw_text = (data.interpreted_prompt or data.user_prompt or "")
                async with _excerpt_guard:
                    schemas_excerpt = await self._build_schemas_excerpt(context_hub, context_view, raw_text, top_k=10)
        else:
            # File-only mode: no database schemas needed
            schemas_excerpt = ""

        # Code generation and execution with retries
        run_span.add_event("context_built")
        yield ToolProgressEvent(type="tool.progress", payload={"stage": "init_code_execution"})

        base_usage_ctx = runtime_ctx.get("usage_limit_context")
        usage_ctx = (
            base_usage_ctx.for_source("create_data", runtime_ctx.get("tool_call_id"))
            if isinstance(base_usage_ctx, UsageLimitContext)
            else None
        )
        coder = Coder(
            reasoning_effort=runtime_ctx.get("reasoning_effort"),
            reasoning_callback=runtime_ctx.get("reasoning_callback"),
            read_session_maker=runtime_ctx.get("read_session_maker"),
            model=runtime_ctx.get("model"),
            organization_settings=organization_settings,
            context_hub=context_hub,
            usage_session_maker=async_session_maker,
            usage_context=usage_ctx,
        )
        streamer = StreamingCodeExecutor(
            organization_settings=organization_settings,
            logger=None,
            context_hub=context_hub,
            usage_context=usage_ctx,
            sandbox_helpers=sandbox_helpers,
        )
        if runtime_ctx.get("_background_hard_timeout_s"):
            # Backgroundable run: the sandbox budget follows the tool's
            # max_background_s rather than the default wall clock.
            streamer.sandbox_timeout_s = int(runtime_ctx["_background_hard_timeout_s"])

        # Declared parameters: resolve creator-default values (the creation run
        # is the creator's preview) and teach the coder the params contract via
        # a prompt directive. Identity params bind the CREATOR's identity here;
        # viewers get their own binding on /run.
        declared_param_specs = list(data.parameters or [])
        resolved_default_params: dict = {}
        params_directive = ""
        if declared_param_specs:
            from app.ai.code_execution.query_params import (
                calendar_bounds_call as _bounds_call,
                resolve_param_values as _resolve_pv,
            )
            _identity = None
            try:
                _org = runtime_ctx.get("organization")
                _usr = runtime_ctx.get("user")
                if _org is not None and _usr is not None:
                    # Fresh short-lived session: create_data can run as a
                    # parallel action, and the shared runtime_ctx session must
                    # never be used from two concurrent tool runs.
                    from app.services.rls_identity_service import resolve_identity as _ri
                    async with async_session_maker() as _ident_db:
                        _identity = await _ri(_ident_db, _usr, str(_org.id))
            except Exception:
                _identity = None
            try:
                resolved_default_params = _resolve_pv(declared_param_specs, None, _identity)
            except Exception:
                resolved_default_params = {
                    s.name: s.default for s in declared_param_specs
                }
            _param_lines = []
            for s in declared_param_specs:
                _param_lines.append(
                    f"- {s.name} ({s.type}, source={s.source}"
                    + (f", binding={s.identity_binding}" if s.identity_binding else "")
                    + f"): current value = {resolved_default_params.get(s.name)!r}"
                )
            params_directive = (
                "\n\nPARAMETERS CONTRACT (MANDATORY): define generate_df with a `params` "
                "argument: def generate_df(ds_clients, excel_files, params). `params` is a "
                "dict with these declared parameters:\n" + "\n".join(_param_lines) + "\n"
                "Rules:\n"
                "1. Use each parameter to filter/shape the data: put `:name` placeholders in "
                "the SQL and pass the values via execute_query(sql, params={'name': params['name'], ...}). "
                "NEVER f-string, concatenate, or .format() a param value into SQL — the "
                "platform renders placeholders safely.\n"
                "2. An optional parameter whose value is None means 'all' — skip that "
                "predicate (build the SQL conditionally or use a `(:name IS NULL OR col = :name)` pattern; "
                "when you pass params to execute_query, include every placeholder used in that SQL).\n"
                "3. A list-typed parameter renders as an IN list: use `col IN :name`.\n"
                "   Neo4j (Cypher) is the exception: write `$name` (and `x IN $name` for a list), "
                "never `:name`, and pass the same params={...}; Neo4j binds them itself.\n"
                "4. identity-source parameters carry the viewing user's identity — always "
                "apply them as filters so each viewer sees only their rows.\n"
                "5. Every declared parameter above MUST be read from `params` in the code.\n"
                "6. date_range is None or {'from': ISO_value, 'to': ISO_value}; either bound may be absent. "
                "NEVER read start/end or index it as a list. Calendar dates are YYYY-MM-DD. "
                "For calendar-day filters add the injectable `calendar_date_bounds` argument to generate_df, "
                f"then start, stop = {_bounds_call(declared_param_specs)}. It returns an inclusive "
                "start and EXCLUSIVE next-day stop, independently None for open bounds. "
                "Bind (:start IS NULL OR column >= :start) AND (:stop IS NULL OR column < :stop). "
                "Use the actual column type and dialect's casts if needed; do not truncate timestamp precision. "
                "This helper does NOT convert timezones: for timezone-aware columns convert each local midnight "
                "using the known reporting/source timezone (next calendar day, not +24 hours); never guess UTC. "
                "Exact timestamp ranges must bypass the calendar helper, read from/to independently, "
                "preserve offsets and document boundary semantics. Do not mix calendar dates and timestamps. "
                "If a source stores text dates, use its known storage format, not locale guessing."
            )

        # Build typed context via helper (use resolved active tables, not original patterns)
        yield ToolProgressEvent(type="tool.progress", payload={"stage": "building_context"})
        codegen_context = await build_codegen_context(
            runtime_ctx=runtime_ctx,
            user_prompt=(data.user_prompt or data.interpreted_prompt or "") + source_directive + params_directive + helpers_directive,
            interpreted_prompt=(
                ((data.interpreted_prompt or "") + source_directive + params_directive + helpers_directive)
                if data.interpreted_prompt else None
            ),
            schemas_excerpt=(schemas_excerpt or ""),
            tables_by_source=resolved_tables or None,
            target_visualization_type=(early_viz_type if early_viz_type and early_viz_type != "table" else None),
        )

        # Combine schemas with files for additional grounding (keep previous semantics)

        code_errors = []
        generated_code = None
        exec_df = None
        output_log = ""
        executed_queries = []
        saved_queries: list = []
        query_timings = []
        codegen_ms = None
        codegen_reasoning_ms = None
        execution_ms = None

        # Resolver for load_step()/load_entity() calls the generated code may
        # make — scoped to this report's steps and the user's accessible
        # entities.
        from app.ai.code_execution.loadables import LoadablesResolver, load_step_settings
        _ls_enabled, _ls_max_age = load_step_settings(organization_settings)
        _loadables_resolver = LoadablesResolver(
            db=runtime_ctx.get("db"),
            organization=runtime_ctx.get("organization"),
            report=runtime_ctx.get("report"),
            current_user=runtime_ctx.get("user"),
            enable_load_step=_ls_enabled,
            step_max_age_seconds=_ls_max_age,
            run_agent_ids={str(ds.id) for ds in (getattr(context_hub, "data_sources", None) or [])},
        )

        async def _resolve_loadables(step_refs, entity_refs, entity_calls=None):
            if runtime_ctx.get("_tool_detached"):
                # Moved to the background: the agent's turn may have ended, so
                # never write through its session. Resolve on a fresh one.
                async with async_session_maker() as _fresh_db:
                    _loadables_resolver.db = _fresh_db
                    try:
                        return await _loadables_resolver.resolve(step_refs, entity_refs, entity_calls=entity_calls)
                    finally:
                        _loadables_resolver.db = None
            # The resolver reads (and via protect_report may commit) on the
            # agent's shared session: serialize with parallel siblings.
            _lock = runtime_ctx.get("tool_db_lock")
            async with (_lock if _lock is not None else nullcontext()):
                return await _loadables_resolver.resolve(step_refs, entity_refs, entity_calls=entity_calls)

        # Schema/context reads can autoflush the in-memory event sequence. Do
        # not hold that write transaction throughout the coder's LLM request.
        _writer_db = runtime_ctx.get("db") or (context_hub.db if context_hub else None)
        if _writer_db is not None:
            if runtime_ctx.get("tool_db_lock") is not None:
                async with runtime_ctx["tool_db_lock"]:
                    await _writer_db.commit()
            else:
                await _writer_db.commit()

        # Setup is done: from here on nothing reads or writes through the
        # agent's session (loadables use a fresh one once detached), so the
        # call may move to the background (metadata detach_after_setup).
        _bg_ready = runtime_ctx.get("_background_ready")
        if _bg_ready is not None:
            _bg_ready.set()

        query_stopped = False
        with tracer.start_as_current_span("create_data.codegen_and_execute") as codegen_span:
            _exec_stream = streamer.generate_and_execute_stream_v2(
                request=CodeGenRequest(context=codegen_context),
                ds_clients=runtime_ctx.get("ds_clients", {}),
                excel_files=excel_files,
                code_context_builder=None,
                code_generator_fn=coder.generate_code,
                sigkill_event=runtime_ctx.get("sigkill_event"),
                loadable_resolver_fn=_resolve_loadables,
                params=resolved_default_params,
                param_specs=declared_param_specs,
            )
            if runtime_ctx.get("_background_hard_timeout_s"):
                # Backgroundable run: a query silent for minutes still proves
                # liveness every 30 s (runner idle timer, job heartbeat).
                from app.ai.runner.background import with_heartbeat
                _exec_stream = with_heartbeat(_exec_stream)
            async for e in _exec_stream:
                if e["type"] == "heartbeat":
                    # No stage: the UI keeps its current stage and the runner
                    # does not split stage timings on it.
                    yield ToolProgressEvent(type="tool.progress", payload={
                        "heartbeat": True, "elapsed_s": e.get("elapsed_s"), "timing": False,
                    })
                    continue
                if e["type"] == "progress":
                    # Map internal stage names to UI-friendly names
                    mapped = dict(e["payload"])
                    _stage_map = {
                        "code_generation": "generating_code",
                        "code_generated": "generated_code",
                        "data_query_execution": "executing_code",
                    }
                    if mapped.get("stage") in _stage_map:
                        mapped["stage"] = _stage_map[mapped["stage"]]
                    yield ToolProgressEvent(type="tool.progress", payload=mapped)
                elif e["type"] == "stdout":
                    yield ToolStdoutEvent(type="tool.stdout", payload=e["payload"])
                elif e["type"] == "security_violation":
                    _vtype = e["payload"].get("violation_type", "unknown")
                    _action = "security.unsafe_code_blocked" if _vtype == "unsafe_python" else "security.unsafe_sql_blocked"
                    await log_tool_audit(
                        runtime_ctx,
                        action=_action,
                        resource_type="report",
                        resource_id=str(runtime_ctx.get("report").id) if runtime_ctx.get("report") else None,
                        details={
                            "tool": "create_data",
                            "violation_type": _vtype,
                            "message": e["payload"].get("message", "")[:300],
                            "code_snippet": e["payload"].get("code_snippet", "")[:300],
                        },
                    )
                elif e["type"] == "done":
                    generated_code = e["payload"].get("code")
                    code_errors = e["payload"].get("errors") or []
                    output_log = e["payload"].get("execution_log") or ""
                    exec_df = e["payload"].get("df")
                    executed_queries = e["payload"].get("executed_queries") or []
                    saved_queries = e["payload"].get("saved_queries") or []
                    query_timings = e["payload"].get("query_timings") or []
                    codegen_ms = e["payload"].get("codegen_ms")
                    execution_ms = e["payload"].get("execution_ms")
                    query_stopped = bool(e["payload"].get("stopped"))
                    # Reasoning inside that codegen_ms (last attempt, like it).
                    codegen_reasoning_ms = getattr(coder, "reasoning_ms", None) or None
            codegen_span.set_attribute("codegen.success", generated_code is not None and exec_df is not None)
            codegen_span.set_attribute("codegen.error_count", len(code_errors))
            codegen_span.set_attribute("codegen.query_count", len(executed_queries))

        if query_stopped:
            # The user pressed Stop and the in-flight query was cancelled: no
            # widget/step for an aborted run, and not an execution failure.
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": {
                        "success": False,
                        "code": generated_code or "",
                        "data": {},
                        "data_preview": {},
                        "stats": {},
                        "execution_log": output_log,
                        "errors": [],
                    },
                    "observation": {"summary": "Data query stopped by user", "stopped": True},
                },
            )
            return

        if generated_code is None or exec_df is None:
            # Audit: tool execution failure
            _ds_ids = list({g.get("data_source_id") for g in resolved_tables if g.get("data_source_id")})
            _tables = [t for g in resolved_tables for t in g.get("tables", [])]
            _last_err = ""
            try:
                _last_err = str(code_errors[-1][1])[:300] if code_errors else ""
            except Exception:
                pass
            await log_tool_audit(
                runtime_ctx,
                action="tool.data_query_failed",
                resource_type="report",
                resource_id=str(runtime_ctx.get("report").id) if runtime_ctx.get("report") else None,
                details={
                    "tool": "create_data",
                    "error_type": "execution_failure",
                    "error_message": _last_err,
                    "data_source_ids": _ds_ids,
                    "tables_requested": _tables,
                    "executed_queries": list(executed_queries or []),
                },
                outcome="failure",
                failure_reason="execution_failure",
            )

            current_step_id = runtime_ctx.get("current_step_id")
            error_observation = self.build_execution_failure_observation(code_errors, query_timings)

            if current_step_id:
                error_observation["step_id"] = current_step_id
            yield ToolEndEvent(
                type="tool.end",
                payload={
                    "output": {
                        "success": False,
                        "code": generated_code or "",
                        "data": {},
                        "data_preview": {},
                        "stats": {},
                        "execution_log": output_log,
                        "errors": code_errors,
                        "executed_queries": executed_queries,
                        "query_timings": query_timings,
                    },
                    "observation": error_observation,
                },
            )
            return

        # Audit: successful data query
        _ds_ids = list({g.get("data_source_id") for g in resolved_tables if g.get("data_source_id")})
        _tables = [t for g in resolved_tables for t in g.get("tables", [])]
        await log_tool_audit(
            runtime_ctx,
            action="tool.data_queried",
            resource_type="report",
            resource_id=str(runtime_ctx.get("report").id) if runtime_ctx.get("report") else None,
            details={
                "tool": "create_data",
                "data_source_ids": _ds_ids,
                "tables_accessed": _tables,
                "executed_queries": list(executed_queries or []),
                "row_count": len(exec_df) if exec_df is not None else 0,
            },
        )

        # Rows the code queued with `lists.submit` are saved only now, after
        # the run succeeded; failed attempts already discarded theirs.
        sandbox_activity = await self._commit_sandbox_helpers(sandbox_helpers, runtime_ctx)
        if sandbox_activity.get("list_rows_queued"):
            yield ToolProgressEvent(type="tool.progress", payload={"stage": "saving_list_rows"})

        # Success path: format data and privacy-aware preview
        yield ToolProgressEvent(type="tool.progress", payload={"stage": "formatting_widget"})
        formatted = await streamer.format_df_for_widget_async(exec_df)
        response_locale = runtime_ctx.get("response_locale")
        if response_locale:
            from app.ai.response_language import localize_column_headers
            language_llm = LLM(
                runtime_ctx.get("small_model") or runtime_ctx.get("model"),
                usage_session_maker=async_session_maker,
                usage_context=runtime_ctx.get("usage_limit_context"),
            )
            async def infer_labels(prompt):
                chunks = []
                async for chunk in language_llm.inference_stream(
                    prompt, usage_scope="response.column_labels", max_output_tokens=1024,
                ):
                    chunks.append(chunk)
                return "".join(chunks)
            await localize_column_headers(infer_labels, formatted, response_locale)
        info = formatted.get("info", {})
        allow_llm_see_data = organization_settings.get_config("allow_llm_see_data").value if organization_settings else True
        data_preview = build_data_preview(
            formatted,
            allow_llm_see_data=allow_llm_see_data,
            max_cell_chars=resolve_preview_cell_chars(organization_settings),
        )

        # Visualization inference: a small LLM pass that refines the encoding
        # (series / group_by / filters / display) of a non-table chart. Inside
        # the agent v2 loop it runs in the BACKGROUND (`defer_viz_inference`):
        # the tool ends with the deterministic spec, `viz_pending: True`, and
        # hands the refinement task to the agent through
        # runtime_ctx["viz_refinement"]; the agent applies it to the step, the
        # visualization and the tool result when it lands (see
        # AgentV2._settle_viz_refinements). Elsewhere (MCP, harness) it stays
        # inline because nothing would pick the task up.
        inferred_dm = None
        requested_type = None
        try:
            requested_type = str((tool_input or {}).get("visualization_type") or "").strip()
        except Exception:
            requested_type = None
        effective_type = requested_type if requested_type else "table"
        fallback_type = effective_type or "table"
        viz_user_prompt = (data.user_prompt or data.interpreted_prompt or "")
        viz_messages_context = codegen_context.messages_context
        defer_viz = bool(runtime_ctx.get("defer_viz_inference")) and effective_type != "table"
        viz_pending = False
        style_fields, bad_colors = sanitize_chart_style(data.style)
        if defer_viz:
            runtime_ctx["viz_refinement"] = asyncio.create_task(
                self._refine_visualization(
                    runtime_ctx=runtime_ctx,
                    user_prompt=viz_user_prompt,
                    messages_context=viz_messages_context,
                    formatted=formatted,
                    allow_llm_see_data=allow_llm_see_data,
                    fallback_type=fallback_type,
                    title=data.title,
                    style_fields=style_fields,
                ),
                name="create_data.viz_refine",
            )
            viz_pending = True
            yield ToolProgressEvent(type="tool.progress", payload={
                "stage": "inferring_visualization", "background": True,
            })
        elif effective_type != "table":
            try:
                yield ToolProgressEvent(type="tool.progress", payload={"stage": "inferring_visualization"})
                inference = await self._infer_visualization_model(
                    runtime_ctx=runtime_ctx,
                    user_prompt=viz_user_prompt,
                    messages_context=viz_messages_context,
                    formatted=formatted,
                    allow_llm_see_data=allow_llm_see_data,
                )
                inferred_dm = (inference or {}).get("data_model")
                progress_event = (inference or {}).get("progress_event")
                if progress_event is not None:
                    # emit the series_configured progress for UI if a non-table chart was chosen
                    yield progress_event
                # Emit visualization_inferred event with details for UI
                if inferred_dm:
                    viz_payload = {
                        "stage": "visualization_inferred",
                        "chart_type": inferred_dm.get("type"),
                        "series": inferred_dm.get("series", []),
                        "group_by": inferred_dm.get("group_by"),
                        "timing": False,
                    }
                    yield ToolProgressEvent(type="tool.progress", payload=viz_payload)
            except Exception as viz_exc:
                inferred_dm = None
                # Emit visualization error event for UI
                viz_error_msg = str(viz_exc) if viz_exc else "Visualization inference failed"
                yield ToolProgressEvent(type="tool.progress", payload={
                    "stage": "visualization_error",
                    "error": viz_error_msg
                })

        current_step_id = runtime_ctx.get("current_step_id")
        final_dm, view_payload, spec_meta = self._finalize_visualization(
            fallback_type, inferred_dm, formatted, title=data.title, runtime_ctx=runtime_ctx,
            style_fields=style_fields,
        )
        run_span.set_attribute("viz.spec_source", str(spec_meta.get("source")))
        run_span.set_attribute("viz.overrides_applied", len(spec_meta.get("applied") or []))
        run_span.set_attribute("viz.overrides_dropped", len(spec_meta.get("dropped") or []))
        run_span.set_attribute("viz.deferred", viz_pending)
        if spec_meta.get("demoted"):
            run_span.set_attribute("viz.demoted", str(spec_meta.get("demoted")))

        # Per-column number display the user asked for (tables only). Applied
        # to the stored view; unknown column names go back to the model.
        column_formats, unknown_format_cols = sanitize_column_formats(
            data.column_formats, formatted.get("columns") or [],
            (formatted.get("info") or {}).get("column_info"),
        )
        is_table = str(final_dm.get("type") or "") == "table"
        if is_table:
            apply_table_column_formats(view_payload, column_formats)

        row_count = info.get("total_rows", len(formatted.get("rows", [])))
        column_names = [
            str(c.get("field") or c.get("headerName"))
            for c in formatted.get("columns", [])
            if isinstance(c, dict) and (c.get("field") or c.get("headerName"))
        ]
        summary_parts = [
            f"Created data '{data.title}' successfully",
            f"{row_count} rows x {len(column_names)} cols",
        ]
        kept_note = partial_rows_note(row_count, len(formatted.get("rows", [])))
        if kept_note:
            summary_parts.append(kept_note)
        if column_names:
            shown_cols = ", ".join(column_names[:10])
            if len(column_names) > 10:
                shown_cols += f" (+{len(column_names) - 10} more)"
            summary_parts.append(f"cols: {shown_cols}")
        try:
            dm_type = str(final_dm.get("type") or "").strip()
            if dm_type and dm_type != "table":
                summary_parts.append(f"chart: {dm_type}")
        except Exception:
            pass
        if data.column_formats:
            if not is_table:
                summary_parts.append("column_formats ignored: they apply to tables only")
            else:
                if column_formats:
                    summary_parts.append(f"number display set for: {', '.join(column_formats)}")
                if unknown_format_cols:
                    summary_parts.append(
                        f"column_formats skipped unknown columns: {', '.join(unknown_format_cols)} "
                        "(use the result's column names)"
                    )
        if style_fields and is_table:
            summary_parts.append("style ignored: it applies to charts only")
        if bad_colors:
            summary_parts.append(f"style skipped invalid colors: {', '.join(bad_colors)} (use hex)")
        result_summary = "; ".join(summary_parts) + "."

        observation = CreateDataTool.build_success_observation(
            summary=result_summary,
            data_preview=data_preview,
            data=formatted,
            allow_llm_see_data=allow_llm_see_data,
            source_flagged=bool(collect_query_notices(query_timings)),
            # Not current_step_id: it is the runtime_ctx snapshot taken before
            # this call's step exists, so it is None here.
            call_id=runtime_ctx.get("tool_call_id"),
        )
        observation["data_model"] = final_dm
        # The SQL actually sent to the source. The FAILURE path already gives
        # the planner `error.failed_sql`, so a query that throws is debuggable
        # from the observation while one that succeeds is not — and "ran fine,
        # returned 0 rows" is exactly the case that needs the predicate. It is
        # captured either way (QueryCapturingClientWrapper) and truncated to
        # 10 × 500 chars, far cheaper than the generated program, which stays
        # on the output only.
        if executed_queries:
            observation["executed_queries"] = _truncate_queries(executed_queries)
        # A connector's note on its result (row limit hit, query rewritten),
        # as a field of its own: in the run log alone the planner skimmed it.
        attach_data_notices(observation, query_timings)
        if view_payload:
            observation["view"] = view_payload
        if current_step_id:
            observation["step_id"] = current_step_id
        if sandbox_activity:
            observation["sandbox_activity"] = sandbox_activity
        run_span.set_attribute("tool.success", True)
        run_span.set_attribute("tool.chart_type", final_dm.get("type", "table"))
        # Keep only declarations the generated code actually consumes — a
        # declared-but-dead param would render a control that does nothing.
        surviving_params = None
        if declared_param_specs:
            from app.ai.code_execution.query_params import (
                code_accepts_params, extract_code_param_names,
            )
            if code_accepts_params(generated_code or ""):
                used = extract_code_param_names(generated_code or "")
                surviving = [s for s in declared_param_specs if s.name in used]
                surviving_params = [s.model_dump() for s in surviving] or None
        if surviving_params:
            observation["parameters"] = [
                {"name": p.get("name"), "type": p.get("type"), "source": p.get("source")}
                for p in surviving_params
            ]
        yield ToolEndEvent(
            type="tool.end",
            payload={
                "output": {
                    "success": True,
                    "code": generated_code,
                    "data": formatted,
                    "data_preview": data_preview,
                    "stats": info,
                    "execution_log": output_log,
                    "errors": code_errors,
                    "data_model": final_dm,
                    "view": view_payload,
                    "executed_queries": executed_queries,
                    # Saved queries the code read (load_entity): which, and how
                    # fresh - shown on the result card and in the trace.
                    "saved_queries": saved_queries or None,
                    "query_timings": query_timings,
                    "codegen_ms": codegen_ms,
                    "codegen_reasoning_ms": codegen_reasoning_ms,
                    "execution_ms": execution_ms,
                    "parameters": surviving_params,
                    "applied_params": (
                        {k: v for k, v in (resolved_default_params or {}).items()}
                        if surviving_params else None
                    ),
                    "sandbox_activity": sandbox_activity or None,
                    # Kept on the step, so a rerun gives the code the same files.
                    "source_files": source_files_record(given_files, only=bool(scoped_files)),
                    # The background inference will refine data_model/view
                    # (key present only while it is pending).
                    **({"viz_pending": True} if viz_pending else {}),
                },
                "observation": observation,
            },
        )
