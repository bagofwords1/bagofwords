import json

from pydantic.json_schema import SkipJsonSchema
from typing import Dict, Any, Optional, List, Literal
from pydantic import BaseModel, Field, field_validator

# Reuse per-source targeting schema for consistent behavior
from .create_widget import TablesBySource
from ._coerce import coerce_json_list
from .create_data_model import DataModel
from app.schemas.param_schema import ParamSpec


VisualizationType = Literal[
    "table",
    "bar_chart",
    "line_chart",
    "pie_chart",
    "area_chart",
    "count",
    "metric_card",
    "heatmap",
    "map",
    "candlestick",
    "treemap",
    "radar_chart",
    "scatter_plot",
]


class ChartStyle(BaseModel):
    """How a chart looks, when the user said so."""

    colors: Optional[List[str]] = Field(
        default=None,
        description="Palette as hex colors, in series (or pie slice) order. One color paints a single-series chart.",
    )
    value_colors: Optional[Dict[str, str]] = Field(
        default=None,
        description=(
            "Hex color per named category or series, spelled as in the result: "
            "{\"North\": \"#dc2626\"}. The others keep the palette."
        ),
    )
    orientation: Optional[Literal["horizontal", "vertical"]] = Field(default=None, description="Bar charts only.")
    show_values: Optional[bool] = Field(default=None, description="Print (or hide) each value on a bar, line or area chart.")


class CreateDataInput(BaseModel):
    """Input for code-first data creation (no explicit data model).

    Generates and executes code to produce tabular data based on the prompt and targeted schemas.
    """

    title: str = Field(..., description="Title for the data artifact to create. Should be in the same language of the user/prompt")
    # Filled by the tool from the user's message, not written by the model:
    # having the model restate the question cost ~25 output tokens per call
    # for text the run already has. Hidden from the schema the model sees;
    # internal callers (the external MCP create_data) may still pass it.
    user_prompt: SkipJsonSchema[Optional[str]] = None
    interpreted_prompt: str = Field(..., description="LLM-interpreted, clarified version of the user prompt. "
    "Be prescriptive: name specific tables, target columns, and additional columns for filtering. "
    "Prefer a single wide master table with multiple metrics and dimensions over many narrow queries. "
    "Specify whether to return granular rows or pre-aggregate. "
    "Reuse additional columns from previous queries when the data is related, to enable cross-filtering. "
    "Time windows: express them RELATIVELY ('the latest day in the data', 'last 7 days at run time', "
    "'this month'), never resolved into literal dates — the generated code is re-executed verbatim on "
    "dashboard refresh and scheduled runs, so a resolved date goes permanently stale. Name a literal "
    "date only when the user explicitly fixed one. "
    "Leave number display (thousands separators, decimal places, currency symbols) out of it: "
    "that goes in column_formats.")

    tables_by_source: Optional[List[TablesBySource]] = Field(
        default=None,
        description=(
            "Compact per-source table targeting: [{data_source_id, tables:[...]}, ...]. "
            "Avoids repeating ds_id per table and supports cross-source patterns when data_source_id is null. "
            "EVERY create_data call must name its data source: set this (with a non-empty tables list) "
            "for any database query, or set source_file_ids instead when the data comes from files or "
            "tool results — set both when mixing. A call with neither is invalid and fails without "
            "producing data (the only exception is a pure URL-fetch task in a workspace with web fetch "
            "enabled). Never omit both just because tables were mentioned earlier in the conversation — "
            "restate them here on every call."
        ),
    )
    source_file_ids: Optional[List[str]] = Field(
        default=None,
        description=(
            "File IDs this code should read, e.g. the file_id returned by "
            "execute_mcp. Pass it whenever the data comes from a tool result or "
            "an attached file: it pins the generated code to those files and "
            "tells it the exact path, reader and column shape. A clean tabular "
            "MCP result needs only this — no write_csv step in between. "
            "This is the file alternative to tables_by_source: every call must "
            "set at least one of the two."
        ),
    )
    visualization_type: Optional[VisualizationType] = Field(
        default=None,
        description="Type of visualization to create. If not provided, a table will be created.",
    )
    parameters: Optional[List[ParamSpec]] = Field(
        default=None,
        description=(
            "Declare typed parameters ONLY when the request implies an axis of "
            "variation ('by member', 'selectable status', a time window the viewer "
            "will adjust) or per-viewer identity scoping ('each viewer sees their "
            "own rows'). Each param: {name, type (string|number|date|date_range|id|list), "
            "label, default, required, source}. source='input' for viewer-editable "
            "controls; source='identity' for values LOCKED to the viewing user "
            "(with identity_binding like 'viewer.email', "
            "'viewer.profile_attributes.department', or 'viewer.groups'); "
            "source='input_identity_default' for an input that merely defaults to "
            "the viewer's identity value. The generated code will receive these as "
            "a `params` dict. For an enum-like param over a dimension "
            "(genres, statuses, regions), REAL CHOICES ARE REQUIRED: reference "
            "the dimension query created for it (the filter-space pattern) via "
            "options_source={query_id, value_column, label_column} — query_id "
            "may be that query's exact TITLE (e.g. the title you gave an "
            "earlier create_data this turn) or its id; the platform resolves "
            "it within the report. Use static options=[...] only for a tiny "
            "fixed set; omit choices only for free-form params (dates, search "
            "text). Do NOT speculatively parameterize every literal — "
            "for one-shot answers, no params is the common case. EXCEPTION — "
            "dashboard-bound queries: when this query feeds a dashboard with a "
            "filter contract (a viewer-adjustable dimension or time window), "
            "declare the shared filter dimensions as input parameters here, on "
            "EVERY query the filter must drive — server-side parameters are the "
            "default filter mechanism for dashboards, not client-side row "
            "filtering."
        ),
    )

    column_formats: Optional[Dict[str, Dict[str, Any]]] = Field(
        default=None,
        description=(
            "Tables only: how numeric columns are DISPLAYED. Set it ONLY when the user "
            "asked how numbers should look (thousands separators, digits after the "
            "decimal point, currency, percent); omit it otherwise and the table shows "
            "plain numbers. Keys: \"*\" = every numeric column (use it when the ask is "
            "about the table's numbers in general); otherwise a column name — the code "
            "that names columns hasn't run yet, so name it as in interpreted_prompt "
            "(a key contained in one column's name matches it; a named column "
            "overrides \"*\"). Each value is {format, decimals, currency, grouping}: "
            "format = \"number\" | \"currency\" | \"percent\" (percent means the value is "
            "already a percentage: 12.5 → 12.5%); decimals = digits after the decimal "
            "point, 0-6 (0 = whole numbers); currency = ISO-4217 code when format is "
            "currency; grouping = thousands separators, default true. Example — "
            "'commas, no decimals': {\"*\": {\"format\": \"number\", \"decimals\": 0}}; "
            "'revenue in shekels': {\"revenue\": {\"format\": \"currency\", \"currency\": \"ILS\"}}. "
            "The data stays raw numeric: never format numbers inside the query or "
            "code to achieve this."
        ),
    )

    style: Optional[ChartStyle] = Field(
        default=None,
        description=(
            "Charts only, and only for a look the user asked for in words: a color, a bar "
            "direction, value labels ('make it green', 'North in red', 'horizontal bars'). "
            "Never choose colors yourself: without such a request leave this out, so the "
            "chart keeps the product's own palette. To restyle a chart, call create_data "
            "again with the same query and this set. Prefer mid-tone hex (green is #16a34a, "
            "not #00ff00)."
        ),
    )

    secrets: List[str] = Field(
        default_factory=list,
        description=(
            "Names of secrets from <secrets> the code needs, e.g. ['STRIPE_API_KEY'] for an API "
            "call that needs a key. The code reads each as secrets[\"NAME\"]. Leave empty otherwise."
        ),
    )

    @field_validator("tables_by_source", "source_file_ids", mode="before")
    @classmethod
    def _coerce_list_arguments(cls, value):
        return coerce_json_list(value)

    @field_validator("style", mode="before")
    @classmethod
    def _coerce_style(cls, value):
        # Presentation only: a malformed style must never fail the query. Bad
        # fields are dropped here, bad colors by sanitize_chart_style.
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                return None
        if isinstance(value, ChartStyle):
            return value
        if not isinstance(value, dict):
            return None
        clean: Dict[str, Any] = {}
        colors = value.get("colors")
        if isinstance(colors, str):
            colors = [colors]
        if isinstance(colors, list):
            clean["colors"] = [c for c in colors if isinstance(c, str)]
        if isinstance(value.get("value_colors"), dict):
            clean["value_colors"] = {str(k): v for k, v in value["value_colors"].items() if isinstance(v, str)}
        if value.get("orientation") in ("horizontal", "vertical"):
            clean["orientation"] = value["orientation"]
        if isinstance(value.get("show_values"), bool):
            clean["show_values"] = value["show_values"]
        return clean or None

    @field_validator("column_formats", mode="before")
    @classmethod
    def _coerce_column_formats(cls, value):
        # Presentation only: a malformed value must never fail the query, so
        # anything that isn't an object (or its JSON text) is dropped here and
        # each entry is validated later by sanitize_column_formats.
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            try:
                value = json.loads(text)
            except ValueError:
                return None
        if not isinstance(value, dict):
            return None
        return {str(k): v for k, v in value.items() if isinstance(v, dict)} or None


class CreateDataOutput(BaseModel):
    """Output of code-first data creation."""

    success: bool = Field(..., description="Whether the overall operation succeeded")
    code: Optional[str] = Field(default=None, description="Final code used to compute data")
    data: Optional[Dict[str, Any]] = Field(default=None, description="Rendered tabular data structure for consumers")
    data_preview: Optional[Dict[str, Any]] = Field(default=None, description="Privacy-safe preview for UI/LLM")
    stats: Optional[Dict[str, Any]] = Field(default=None, description="Execution stats/metadata")
    execution_log: Optional[str] = Field(default=None, description="Execution log or trace output if available")
    errors: Optional[List[Any]] = Field(default=None, description="Internal retry errors, if any")
    # Minimal data model (no columns) for visualization: type + optional series/grouping
    data_model: Optional[DataModel] = Field(default=None, description="Minimal data model: type + optional series/group_by/sort/limit; columns omitted")
    # Optional view options (styling/palette) to merge into Visualization.view.options
    view_options: Optional[Dict[str, Any]] = Field(default=None, description="Optional view.options overrides, e.g., colors palette")
    # Declared parameters that survived codegen (only ones the code actually
    # consumes), and the default values this run executed with.
    parameters: Optional[List[Dict[str, Any]]] = Field(default=None, description="Declared ParamSpec dicts the generated code consumes")
    applied_params: Optional[Dict[str, Any]] = Field(default=None, description="Resolved default param values this run executed with")
    # What the code did through the Sandbox helpers (URLs fetched, browser
    # pages loaded, Agent List rows saved). Counts only.
    sandbox_activity: Optional[Dict[str, Any]] = Field(default=None, description="Counts of web fetches, browser pages and list rows the generated code produced")
    source_files: Optional[Dict[str, Any]] = Field(default=None, description="Ids of the files the code was given, in order, and whether the caller named them")


