from typing import ClassVar, List, Optional, Literal, Dict, Any
from pydantic import BaseModel
from app.ai.context.sections.base import ContextSection, xml_tag, xml_escape
from app.schemas.data_source_schema import DataSourceSummarySchema
from app.ai.prompt_formatters import Table as PromptTable
from app.data_sources.routines import is_routine, routine_kind, routine_meta

# Mailbox connections whose calendar tools a connection admin may turn on
# (Outlook, Exchange Server). Mail search never covers the calendar, so the
# planner is pointed at the calendar tools for schedule questions.
# Appended to a mailbox's usage when the connection keeps a search index.
_MAIL_INDEX_USAGE = (
    " This mailbox has a SEARCH INDEX: search_email answers from it by default, matching ANY "
    "words in a message or (when attachments are indexed) inside an attached file, ranked — "
    "use plain distinctive words, names, numbers and IDs, not from:/subject: operators. Each hit "
    "says where it matched; when that is an attachment, open it with read_email and the "
    "attachment's file_id (page_range / sheet as shown) and answer from the file, naming it. "
    "source=\"live\" asks the mail server directly (mail from the last minutes, unread state, "
    "provider operators); source=\"index\" never falls back."
)
_CALENDAR_USAGE = (
    " Meetings, schedules and availability are NOT in mail search: when this connection "
    "offers list_calendar_events / read_calendar_event / find_meeting_times, use them "
    "(pass the user's IANA time_zone when known) and cite the event's link."
)


# Schema usage tracking models for context snapshots
class ColumnUsageItem(BaseModel):
    """A column rendered in full in the context, with its usage."""
    name: str
    usage_count: Optional[int] = None
    score: Optional[float] = None
    # usage | instructions | structural | schema_order
    signal: Optional[str] = None


class ColumnFoldGroup(BaseModel):
    prefix: str
    count: int


class TableUsageItem(BaseModel):
    """Lightweight tracking of a single table's usage in context."""
    name: str
    score: Optional[float] = None
    usage_count: Optional[int] = None
    columns_count: int = 0
    selection_reason: str = "top_k_score"  # 'top_k_score' | 'cached' | 'mentioned' | 'all'
    # Column cap: "columns_shown of columns_total" reached the model.
    columns_total: Optional[int] = None
    columns_shown: Optional[int] = None
    # all_columns | usage_ranked | structural_only
    column_selection_reason: Optional[str] = None
    # e.g. "7 by usage, 12 key/time/id columns, 41 catalog order"
    column_selection_note: Optional[str] = None
    # The same, structured for the UI: {usage: 7, structural: 12, schema_order: 41}
    column_signal_counts: Dict[str, int] = {}
    shown_columns: List[ColumnUsageItem] = []
    folded_groups: List[ColumnFoldGroup] = []
    folded_other: int = 0


class DataSourceUsage(BaseModel):
    """Tracking of tables used from a single data source."""
    ds_id: str
    ds_name: str
    ds_type: str
    tables_used: List[TableUsageItem] = []
    tables_total: int = 0
    top_k_applied: int = 0


class SchemaUsageSnapshot(BaseModel):
    """Lightweight snapshot of which schemas/tables were used in context."""
    data_sources: List[DataSourceUsage] = []


class MCPToolItem(BaseModel):
    """Lightweight representation of an MCP tool for context injection."""
    name: str
    description: Optional[str] = None
    connection_id: Optional[str] = None
    connection_name: Optional[str] = None
    # Effective execution policy for the run's user (allow | ask | auto).
    # deny tools are excluded from context entirely.
    policy: Optional[str] = None
    # The tool's declared JSON Schema, admin-locked fields already stripped.
    # Carried so <mcp_tools> can render the argument shape inline instead of
    # sending the agent on a discovery round trip for it. The block is
    # rebuilt every turn, so a schema here never ages out of context — unlike
    # a search_tools observation, which past-observation compaction minifies.
    input_schema: Optional[dict] = None
    # Past tools_max: not in the model's tool list, reached via search_tools +
    # call_tool. Set by the agent once it has registered the run's tools.
    deferred: bool = False


class FileScopeItem(BaseModel):
    """Compact descriptor for a file-source connection (network_dir / s3 /
    sharepoint / drive). Instead of enumerating every file as a <table> — which
    burns tokens and doesn't scale — we describe the SCOPE and point the agent
    at the retrieval tools."""
    connection_id: Optional[str] = None
    name: str
    type: str
    base: Optional[str] = None
    globs: List[str] = []
    index_mode: str = "content"      # none | metadata | content | fulltext
    file_count: int = 0
    capped: bool = False             # catalog hit the connection's Max Files cap
    indexed_at: Optional[str] = None # last completed shared index run (UTC ISO)
    sample: List[str] = []           # a few representative file ids
    topics: List[str] = []           # aggregate keywords (content mode)
    supports_search: bool = True     # native search API OR a content index tier
    writable: bool = False
    per_user: bool = False           # per-user OAuth (each user reads as themselves)
    # True when this connector enforces a path/glob scope boundary (network_dir/
    # s3/sharepoint). False for token-scoped sources (OneDrive/Drive) whose only
    # boundary is the user's OAuth account — for those we render no <scope> and
    # no "else denied" language, because neither would be true.
    enforces_scope: bool = True
    # Connector-specific browsing guidance, rendered as <note> after <usage>.
    # None for every connector without one, so their descriptors are unchanged.
    note: Optional[str] = None


def _render_powerbi_cloud_metadata_xml(t: PromptTable) -> str:
    """Render the `powerbi` (cloud) metadata block for a table, if present.

    Emits datasetId/workspaceId/datasetName/tableName as attributes so the
    agent can execute DAX with explicit IDs (executeQueries is addressed by
    dataset GUID) or with the exact schema table name.
    """
    try:
        meta = t.metadata_json if isinstance(t.metadata_json, dict) else None
        pbi = (meta or {}).get("powerbi")
        if not isinstance(pbi, dict):
            return ""
        attrs = {}
        for k in ("datasetId", "workspaceId", "datasetName", "tableName"):
            v = pbi.get(k)
            if v is not None and v != "":
                attrs[k] = str(v)
        # Row-level security. The agent cannot detect filtering from results —
        # a row-filtered query returns HTTP 200 with fewer rows, identical to a
        # genuinely small result — so this flag is the only signal that totals
        # describe what THIS user can see rather than the whole organization.
        if pbi.get("rowLevelSecurity"):
            attrs["rowLevelSecurity"] = "true"
        if not attrs:
            return ""
        return xml_tag("powerbi", "", attrs)
    except Exception:
        return ""


# Table-level metadata a connector's query path genuinely needs, keyed by the
# `metadata_json` namespace. Allowlisted per namespace on purpose: these blobs
# also carry bulk (rowCount, dashboards[], fields_sampled) that would be noise.
#
# Only entries whose value is NOT recoverable from `Table.name`/`description`
# belong here — most connectors need nothing:
#   - every SQL client builds `name=fqn`, so schema/catalog/dataset is already there
#   - qlik_sense / sisense / businessobjects resolve their object from the table
#     NAME inside execute_query, so their ids are redundant
#   - infor_olap / sap_bw `cubeUniqueName` is literally f"[{cube}]" and `cube` is
#     the second segment of `name`, so it's derivable
#   - splunk EVENT tables write index/sourcetype into `description` (flat
#     metadata, no namespace — nothing rendered); oracle_bi and
#     sap_datasphere put their qualifier in `name` (oracle_bi's ids are the
#     names Logical SQL takes; only its captions render, below)
_TABLE_META_KEYS: dict[str, tuple[str, ...]] = {
    # TableauClient.execute_query(datasource_luid, ...) — LUID is a REQUIRED
    # positional the agent must supply; `name` is "{project}/{datasource}".
    "tableau": ("datasourceLuid",),
    # Splunk KNOWLEDGE objects (dashboard:: / saved_search:: tables): `kind`
    # tells the planner this is a curated investigation artifact, not an event
    # stream, and app/view_id address the execute_query envelope. The bulky
    # `panels`/`spl` blobs stay out — panel SPL already renders as column
    # descriptions, and saved-search SPL is in the table description.
    "splunk": ("kind", "app", "view_id", "dashboard_type", "panel_count",
               "saved_search_name", "cron", "alert"),
    # Kibana knowledge objects on an Elasticsearch connection (dashboard:: /
    # saved_search:: tables) — same rationale as `splunk`: kind + address for
    # the execute_query envelope; the bulky `panels` blob stays out (panel
    # queries already render as column descriptions).
    "kibana": ("kind", "space", "dashboard_id", "panel_count", "index"),
    # AnalysisServicesClient's system prompt instructs the agent to pick MDX vs
    # DAX from modelType — it can't do that if modelType isn't in context.
    "analysis_services": (
        "modelType", "supportsDax", "preferredDialect",
        "entity_contents", "data_category",
    ),
    # PriorityErpClient: a subform table (ORDERITEMS) has no address of its
    # own in Priority; the client answers it through the parent's $expand. The
    # agent queries it by name like any form, and these say where its rows
    # come from. `shared_by` marks a subform under several parents, which has
    # no single path and must be read via the parent the question means.
    "priority_erp": ("title", "subform_of", "navigation", "shared_by"),
    # SapBusinessOneClient: `label` is what Business One calls the object
    # ("Sales Order" for Orders) and `db_table` its database table, sent by
    # newer servers only. `lines_of` marks a line table (Orders/DocumentLines),
    # whose document columns are written <lines_of>/<column> in a query.
    "sap_business_one": ("label", "db_table", "lines_of"),
    # WorkdayClient: `kind` says whether a table is a WQL data source (query
    # with WQL text) or a RaaS report (query with a {"report": ...} spec), and
    # `prompts` the report's default prompt values; `title` is the data
    # source's / report's Workday name. None is in the table name.
    "workday": ("kind", "title", "prompts"),
    # SageIntacctClient: the object's label ("AP bill") — the name is the API
    # path (accounts-payable/bill) or the XML name (APBILL).
    "sage_intacct": ("title",),
    # MecmClient: WMI class names (SMS_FullCollectionMembership,
    # SMS_UpdateComplianceStatus) do not say what a class holds or how its
    # status codes read. The description is the only place that does, and
    # `Table.description` is not persisted with the catalog.
    "mecm": ("description",),
    # SolarWindsClient: `kind` tells an entity from an alert definition and
    # from the client's own `timeline`. `description` holds what an entity is
    # for, its navigation properties, an alert's meaning and how to read it.
    "solarwinds": ("kind", "description"),
    # XplgClient: `kind` tells a log from a monitor, saved search or
    # dashboard. `description` holds the scope to search a log by and the
    # search behind the others. Neither client's is persisted elsewhere.
    "xplg": ("kind", "description"),
    # TeradataClient: the primary index is Teradata's distribution key and the
    # cheapest join path; `kind` says view vs table. Neither is in the name.
    "teradata": ("kind", "primary_index", "primary_index_unique"),
    # Qlik Engine clients: `Master Items` and `Sheets/<title>` entries are not
    # physical tables. `objectType` says which kind of entry the agent is
    # reading (data tables carry none), and a sheet's description is the
    # author's own statement of what the sheet answers — `Table.description`
    # is not persisted with the catalog, so this is the only place it renders.
    "qlik_sense_onprem": ("objectType", "sheetDescription"),
    "qlik_sense": ("objectType", "sheetDescription"),
    # CognosClient: `kind` says whether an entry is a model table (a model
    # query target), the model's calculations, a saved report (run with
    # prompt values) or a dashboard (documentation only). `parameters` is the
    # report's prompts, `sourceModel` the model a report or dashboard reads
    # (the one to query instead of a dashboard), `relationships` how the
    # model's query subjects join. `description` is the author's own; it is
    # not persisted on the table row, so this is where it renders.
    "cognos": ("kind", "modelType", "description", "relationships", "sourceModel", "parameters",
               "filters", "otherQueries", "baseReport", "widgets", "note"),
    # OracleBIClient names a table by what Logical SQL takes. Oracle BI shows
    # users a caption instead, which can differ (a localized or renamed
    # label); the client sets these only then, so the agent can match the
    # user's word to the table without writing the caption in a query.
    "oracle_bi": ("caption", "subjectAreaCaption"),
    # QVDClient with a row cap (`max_rows`): the table holds only the first
    # `kept_rows` of the file's `total_rows`. Nothing in the name says so, and
    # a total over a sample read as the full figure is a wrong answer.
    "qvd_sample": ("kept_rows", "total_rows"),
}


# A one-line note for the agent that writes the user-facing answer, keyed by a
# table-metadata namespace. The connector's query guide reaches only the code
# writer (`client.description`); how to NAME things in the answer has to be
# said where the planner reads the schema.
_PRESENTATION_NOTES: dict[str, str] = {
    # Not wording but order of work: splitting an outage into narrow checks
    # before reading the timeline loses the change on a neighbouring device.
    "solarwinds": (
        "Any question about an outage, an alert's cause or \"what changed\": your FIRST query loads the "
        "whole `timeline` table for the hours around it, all devices, not the failing object's own events, "
        "which show only the symptom. It holds events, alerts, who changed what and the changed "
        "configuration lines, in UTC. Read it back from the first symptom, then test hypotheses, and give "
        "each sub-agent the relevant rows."
    ),
    "xplg": (
        "`monitors`, `saved_searches`, `dashboards`, `logs` and the other plain names here are tables of the "
        "customer's XPLG server: query them like any table. They are not this product's own monitoring."
    ),
    "qvd_sample": (
        "Tables with a <qvd_sample> entry (or kept_rows on their index item) hold only the "
        "first kept_rows rows of their QVD file (in file order), out of total_rows. Counts, "
        "sums, averages and date ranges computed over them describe that sample, not the "
        "whole file: say so in the answer, and never present them as complete totals."
    ),
    "priority_erp": (
        "Priority forms and columns have a technical name (ORDNAME, PORDERS) and a "
        "title (a column's description; the title attribute on a form's priority_erp "
        "entry). When writing to the user, call forms and columns by their titles, in "
        "the user's language, never by technical name. Result tables are labelled with "
        "the titles automatically: keep DataFrame column names technical in code."
    ),
}


def _presentation_note_xml(tables) -> str:
    """The presentation note for a data source whose tables carry a namespace
    listed in `_PRESENTATION_NOTES`, or "" when none applies."""
    try:
        for ns, note in _PRESENTATION_NOTES.items():
            for t in tables or []:
                meta = getattr(t, "metadata_json", None)
                if isinstance(meta, dict) and isinstance(meta.get(ns), dict):
                    return xml_tag("presentation_note", xml_escape(note))
    except Exception:
        pass
    return ""

# Flat (non-namespaced) table metadata worth surfacing, keyed by connector.
# Prometheus stores these at the top level of metadata_json.
_FLAT_META_KEYS: tuple[str, ...] = (
    # counter vs gauge decides whether rate() is required — querying a counter
    # without it returns meaningless monotonic values. `unit` decides whether a
    # number is seconds or bytes. Neither is reliably in the metric name.
    "metric_type",
    "unit",
)

# Column-level metadata keys to surface beyond kind/role.
#
# `unique_name` is the MDX/DAX identifier for XMLA sources (analysis_services,
# sap_bw, infor_olap): TableColumn.name is the human CAPTION ("Category"), while
# MDX needs the bracketed identifier ("[Product].[Category]"), which is not
# derivable from it. All three clients' system prompts tell the agent to
# reference `metadata.unique_name`, so it must actually be present.
#
# `returns` is a measure's result type. A measure is invoked by name and its
# definition is often unreadable through the REST metadata, so the return type
# is the only thing telling the agent whether it yields a count or a currency.
#
# `hidden` marks a column the model hides from report authors. It stays fully
# queryable — hidden is where join keys live — so the agent must see it to join
# on it, and must know not to offer it as a report field.
#
# `relationship_key` marks a column recovered from a relationship rather than
# from the column listing, so the agent knows it is a join key.
#
# `from_form` marks a Priority subform table's column that belongs to a parent
# form (ORDERITEMS.CURDATE is the order's date), so the agent can tell a line's
# own fields from its order's.
#
# This allowlist is the LAST gate before the prompt: a key absent here never
# reaches the model no matter what discovery captured or persistence stored.
_COLUMN_META_KEYS: tuple[str, ...] = (
    # `synonyms` are the other words users say for a semantic-view dimension
    # or metric ("medicine" for DRUG_NAME). Matching a question's wording to
    # the right column depends on them.
    "synonyms",
    "unique_name", "returns", "hidden", "relationship_key",
    "format_string", "data_category", "display_folder", "sort_by_column",
    "summarize_by", "contents", "from_form",
)


def _aggregation_attr(col_meta: dict, dtype) -> str:
    """` aggregation="..."` for a cached table's column that must not simply
    be summed (a distinct count, a ratio, an average), or "".

    A cached table holds results at one grain, and the model's reflex for a
    coarser question is SUM(column). For these columns that returns a wrong
    number with no error, so the column itself says so, next to its name.
    """
    try:
        from app.data_sources.fast.column_metadata import agent_note

        note = agent_note(col_meta, dtype)
    except Exception:
        return ""
    return f' aggregation="{xml_escape(note)}"' if note else ""

def _column_xml(c) -> str:
    """One <column/> entry (shared by every table renderer)."""
    attrs = f'name="{xml_escape(c.name)}" dtype="{xml_escape(c.dtype or "")}"'
    if getattr(c, 'description', None):
        attrs += f' description="{xml_escape(c.description)}"'
    # Column role/kind from metadata (semantic views, PowerBI, Tableau)
    col_meta = getattr(c, 'metadata', None)
    if isinstance(col_meta, dict):
        role = col_meta.get("kind") or col_meta.get("role")
        if role:
            attrs += f' role="{xml_escape(str(role).lower())}"'
        # Query identifiers that differ from the display name (XMLA
        # unique_name). Without these the agent has only captions and
        # cannot author valid MDX/DAX.
        for mk in _COLUMN_META_KEYS:
            mv = col_meta.get(mk)
            if mv is None or mv == "":
                continue
            # Booleans render lowercase so the attribute reads as XML
            # (hidden="true"), not as Python (hidden="True"); lists render
            # as a plain comma list, not as a Python repr.
            if isinstance(mv, bool):
                mv = str(mv).lower()
            elif isinstance(mv, (list, tuple)):
                mv = ", ".join(str(v) for v in mv if v not in (None, ""))
                if not mv:
                    continue
            else:
                mv = str(mv)
            attrs += f' {mk}="{xml_escape(mv)}"'
        attrs += _aggregation_attr(col_meta, c.dtype)
    usage = getattr(c, 'usage_count', None)
    if usage:
        attrs += f' usage="{int(usage)}"'
    return f'<column {attrs}/>'


def _curated_columns_xml(t: PromptTable):
    """(columns xml, fold xml, CuratedColumns) for a table: the top columns
    of a wide table in full (column_ranking), the rest folded into a prefix
    summary that points at describe_tables column search."""
    from app.ai.context.column_ranking import curate_columns, fold_summary_text
    cur = curate_columns(t)
    cols = "\n".join(_column_xml(c) for c in cur.shown)
    fold = ""
    match = getattr(t, "column_match", None)
    if isinstance(match, dict):
        terms = ", ".join(str(x) for x in (match.get("terms") or []))
        fold = xml_tag(
            "column_search",
            xml_escape(
                f"showing {len(cur.shown)} of {match.get('total', cur.total)} columns: those matching {terms}"
                + (f" ({match.get('matched')} matched)" if cur.capped else "")
                + ". The table has other columns; search again with different `columns` terms to see them."
            ),
            {"matched": str(match.get("matched", cur.total)), "total": str(match.get("total", cur.total))},
        )
        if cur.capped:
            fold += "\n" + xml_tag("more_columns", xml_escape(
                f"{len(cur.folded)} more matching columns: {fold_summary_text(cur)}. Narrow the `columns` pattern."
            ), {"count": str(len(cur.folded))})
        return cols, fold, cur
    if cur.capped:
        fold = xml_tag(
            "more_columns",
            xml_escape(
                f"{fold_summary_text(cur)}. Not listed here, but queryable: find them with "
                f'describe_tables(query="{t.name}", columns=["<name or pattern>"]).'
            ),
            {"count": str(len(cur.folded)), "shown": str(len(cur.shown)), "total": str(cur.total)},
        )
    return cols, fold, cur


def _render_analysis_services_semantics_xml(t: PromptTable) -> str:
    """Render Tabular semantics that cannot be represented as PK/FK tags."""
    try:
        meta = t.metadata_json if isinstance(t.metadata_json, dict) else None
        model = (meta or {}).get("analysis_services")
        if not isinstance(model, dict):
            return ""
        parts: List[str] = []
        for hierarchy in model.get("hierarchies") or []:
            attrs = {"name": str(hierarchy.get("name") or "")}
            if hierarchy.get("description"):
                attrs["description"] = str(hierarchy["description"])
            if hierarchy.get("displayFolder"):
                attrs["display_folder"] = str(hierarchy["displayFolder"])
            if hierarchy.get("hidden"):
                attrs["hidden"] = "true"
            levels = []
            for level in hierarchy.get("levels") or []:
                level_attrs = {"name": str(level.get("name") or "")}
                if level.get("column"):
                    level_attrs["column"] = str(level["column"])
                if level.get("ordinal") is not None:
                    level_attrs["ordinal"] = str(level["ordinal"])
                levels.append(xml_tag("level", "", level_attrs))
            parts.append(xml_tag("hierarchy", "\n".join(levels), attrs))
        for relationship in model.get("relationships") or []:
            if str(relationship.get("state") or "active").lower() != "inactive":
                continue
            attrs = {
                "name": str(relationship.get("name") or ""),
                "from_column": str(relationship.get("fromColumn") or ""),
                "to_table": str(relationship.get("toTable") or ""),
                "to_column": str(relationship.get("toColumn") or ""),
                "state": "inactive",
            }
            if relationship.get("crossFilteringBehavior"):
                attrs["cross_filtering"] = str(relationship["crossFilteringBehavior"])
            parts.append(xml_tag("relationship", "", attrs))
        return xml_tag("tabular_semantics", "\n".join(parts)) if parts else ""
    except Exception:
        return ""


# Bounds on a semantic view's verified queries in the prompt. All are stored;
# these only keep one view with a long list from crowding out the schema.
_MAX_VERIFIED_QUERIES = 30
_MAX_VERIFIED_QUERY_SQL = 2000


def _render_semantic_model_xml(t: PromptTable) -> str:
    """Render a semantic view's logical tables and internal joins.

    A semantic view is ONE queryable object whose columns come from several base
    tables. The agent never writes these joins — the view resolves them — but it
    has to know they exist to understand that a dimension on one logical table
    can slice a metric on another, which is the entire premise of
    `SEMANTIC_VIEW(view DIMENSIONS ... METRICS ...)`. Without them the columns
    look like one flat object and there is no basis for combining them.
    """
    try:
        meta = t.metadata_json if isinstance(t.metadata_json, dict) else None
        model = (meta or {}).get("semantic_model")
        if not isinstance(model, dict):
            return ""
        parts = []
        for lt in model.get("tables") or []:
            attrs = {"alias": str(lt.get("alias", ""))}
            if lt.get("base_table"):
                attrs["base_table"] = str(lt["base_table"])
            if lt.get("primary_key"):
                attrs["primary_key"] = ", ".join(lt["primary_key"])
            parts.append(xml_tag("logical_table", "", attrs))
        for rel in model.get("relationships") or []:
            attrs = {
                "from_table": str(rel.get("from_table", "")),
                "to_table": str(rel.get("to_table", "")),
            }
            if rel.get("from_columns"):
                attrs["from_columns"] = ", ".join(rel["from_columns"])
            if rel.get("to_columns"):
                attrs["to_columns"] = ", ".join(rel["to_columns"])
            parts.append(xml_tag("join", "", attrs))
        # The view owner's verified question -> SQL pairs: the closest thing
        # to a worked example of how this view is meant to be queried.
        vqs = [vq for vq in model.get("verified_queries") or [] if isinstance(vq, dict) and vq.get("sql")]
        for vq in vqs[:_MAX_VERIFIED_QUERIES]:
            attrs = {}
            if vq.get("question"):
                attrs["question"] = str(vq["question"])
            elif vq.get("name"):
                attrs["name"] = str(vq["name"])
            sql = str(vq["sql"])
            if len(sql) > _MAX_VERIFIED_QUERY_SQL:
                sql = sql[:_MAX_VERIFIED_QUERY_SQL] + " ..."
            parts.append(xml_tag("verified_query", xml_escape(sql), attrs))
        if len(vqs) > _MAX_VERIFIED_QUERIES:
            parts.append(xml_tag(
                "note",
                f"{len(vqs) - _MAX_VERIFIED_QUERIES} more verified queries not shown.",
            ))
        if not parts:
            return ""
        return xml_tag("semantic_model", "\n".join(parts))
    except Exception:
        return ""


def _render_source_metadata_xml(t: PromptTable) -> str:
    """Render connector-specific table metadata the agent needs to query.

    Namespaced blobs (see `_TABLE_META_KEYS`) render as `<tableau .../>`;
    flat keys (see `_FLAT_META_KEYS`) render as `<source_meta .../>`.
    Returns "" when the table carries nothing relevant.
    """
    try:
        meta = t.metadata_json if isinstance(t.metadata_json, dict) else None
        if not meta:
            return ""
        for ns, keys in _TABLE_META_KEYS.items():
            blob = meta.get(ns)
            if isinstance(blob, dict):
                attrs = {}
                for k in keys:
                    v = blob.get(k)
                    if v is not None and v != "":
                        attrs[k] = str(v).lower() if isinstance(v, bool) else str(v)
                if attrs:
                    return xml_tag(ns, "", attrs)
        attrs = {}
        for k in _FLAT_META_KEYS:
            v = meta.get(k)
            if v is not None and v != "":
                attrs[k] = str(v)
        if attrs:
            return xml_tag("source_meta", "", attrs)
        return ""
    except Exception:
        return ""


# Said once per agent whose rendered schema holds a routine, not per routine.
ROUTINES_NOTE = (
    "<routine> entries are stored procedures and functions: the database's own "
    "business logic, not tables. Never SELECT FROM a procedure and never EXEC/CALL "
    "one (only read-only SELECTs run). When a question touches what a routine "
    "computes (a metric definition, filters such as excluded statuses or test "
    "accounts, a fiscal calendar), read its source with describe_tables(\"<routine "
    "name>\") and apply the same logic in a SELECT over the underlying tables. A "
    "scalar function may be called inside a SELECT; a table-valued function cannot "
    "be used as a query source (FROM, JOIN, APPLY)."
)
# Added when a rendered procedure is runnable (MssqlConfig.run_procedures).
RUNNABLE_PROCEDURES_NOTE = (
    "Exception: a procedure marked runnable=\"true\" can run. Call it from code as "
    "execute_query(\"EXEC schema.procedure @param = <literal>, ...\"): the call must be "
    "the whole statement, with literal arguments only, and it returns a LIST of "
    "DataFrames, one per result set. Prefer it when the user asks for that procedure's "
    "output; read its source with describe_tables to know its parameters and result sets. "
    "A step returns one table, so to show several result sets make one step per result "
    "set (each sends the same call and returns its own result set): the procedure runs "
    "once, and the other steps reuse its result sets."
)


def _render_routine_xml(t: PromptTable, include_definition: bool = False) -> str:
    """One stored procedure / function: its signature(s), and its source when
    `include_definition` (describe_tables). The main schema context leaves the
    source out so a large procedure never bloats every turn."""
    block = routine_meta(t)
    kind = routine_kind(t) or "procedure"
    parts = [xml_tag("signature", xml_escape(sig)) for sig in (block.get("signatures") or [])]
    if include_definition:
        definition = block.get("definition")
        if definition:
            attrs = {"truncated": "true"} if block.get("definition_truncated") else None
            parts.append(xml_tag("definition", xml_escape(definition), attrs))
        elif block.get("unavailable_reason") == "wrapped":
            parts.append(xml_tag(
                "definition",
                "Source is wrapped (obfuscated) by the database: no account and no "
                "grant can read it. Do not suggest asking an admin for access. A "
                "function can still be called inside a SELECT on sample inputs to "
                "observe what it returns.",
                {"available": "false"},
            ))
        else:
            parts.append(xml_tag(
                "definition",
                "Source not visible to this connection's account. Tell the user an "
                "admin can grant VIEW DEFINITION (or the engine's equivalent) to make "
                "it readable. Meanwhile a function can still be called inside a SELECT "
                "on sample inputs to observe what it returns.",
                {"available": "false"},
            ))
    attrs = {"name": t.name, "kind": kind}
    if kind == "procedure" and block.get("runnable") is True:
        attrs["runnable"] = "true"
    if getattr(t, "description", None):
        attrs["description"] = t.description
    if not block.get("definition_available", True):
        attrs["source"] = "not_visible"
    try:
        if getattr(t, "referenced_instructions_count", None):
            attrs["instructions"] = str(int(t.referenced_instructions_count))
    except Exception:
        pass
    return xml_tag("routine", "\n".join(parts), attrs)


def _routines_note_xml(tables) -> str:
    routines = [t for t in tables or [] if is_routine(t)]
    if not routines:
        return ""
    note = ROUTINES_NOTE
    if any(routine_kind(t) == "procedure" and routine_meta(t).get("runnable") is True for t in routines):
        note += " " + RUNNABLE_PROCEDURES_NOTE
    return xml_tag("routines_note", xml_escape(note))


class TablesSchemaContext(ContextSection):
    # "Agent" is the product name for a data source; the model-facing schema
    # context uses the same vocabulary as the roster/tools (<agents>/<agent>).
    tag_name: ClassVar[str] = "agents"

    class DataSource(ContextSection):
        tag_name: ClassVar[str] = "agent"
        info: DataSourceSummarySchema
        tables: List[PromptTable] = []
        mcp_tools: List[MCPToolItem] = []
        file_scopes: List[FileScopeItem] = []
        # Connections dropped from `tables`/`file_scopes` because their backing
        # Connection.is_active flag is False (a cached "unreachable" health
        # signal). Retained so the render can KEEP the data source — a live
        # sibling connection must not vanish just because one connection is down —
        # and tell the model which connections are temporarily unavailable,
        # instead of silently omitting the whole agent. Each item: {name, type}.
        unhealthy_connections: List[Dict[str, Any]] = []

        # For a `browser` connection: {"url_patterns": [...], "allow_downloads": bool}.
        # A browser agent has no tables/mcp_tools/file_scopes (its tools are
        # builtin, capability-gated), so without this it would render empty and be
        # dropped from the schema context — leaving the model unaware it can browse
        # and, worse, unaware of WHICH URLs are in scope (so it guesses wrong ones).
        browser_scope: Optional[Dict[str, Any]] = None

        # The agent has no connection at all: it is instructions, files and a
        # description. It renders anyway (with a note saying there is nothing
        # to query) so the planner knows it exists and what it is for, instead
        # of being dropped for having no tables.
        no_connections: bool = False

        # Set when some of this agent's tables come from a connection with live
        # access rules: results are the reader's rows, and a refusal is final.
        access_rules: bool = False
        _ACCESS_RULES_NOTE: ClassVar[str] = (
            "Some tables here are governed by access rules for the person you are working for. "
            "Every result is limited to the rows and columns they may see, so describe numbers as "
            "their accessible data (e.g. 'the orders you can see'), never as company-wide totals, "
            "and never say no filters were applied. A query refused by access rules is final: do not "
            "retry it or call it transient. Explain the reason it gives and, where possible, answer "
            "with a query that uses only the tables and columns listed here. "
            "Queries on these tables must be a single SELECT (CTEs, joins, subqueries, UNION, GROUP BY, "
            "window functions and TOP/LIMIT are fine) built from ordinary scalar and aggregate functions "
            "of the connection's SQL dialect: casts and conversions to basic types, string, date, math "
            "and NULL-handling functions. OFFSET, PIVOT/UNPIVOT, APPLY/LATERAL, table-valued, JSON/XML "
            "and system functions, COLLATE, temp tables and variables are refused. When a refusal names "
            "a function or clause as not supported, that one construct is the problem: write the same "
            "query without it instead of giving up."
        )

        # MCP tools are registered natively, each carrying its schema in the
        # request's tools array. False only when the run could not build its
        # MCP catalog and falls back to execute_mcp (set by the context hub):
        # the block then inlines schemas and points at execute_mcp.
        native_mcp: bool = True

        # Below this many files, list them inline (cheap + lets the agent pick
        # directly); above it, emit only scope + sample + topics.
        _FILE_INLINE_THRESHOLD: ClassVar[int] = 15

        # On the execute_mcp fallback, below this many MCP/custom-API tools,
        # inline each tool's argument schema in <mcp_tools>; above it the
        # block would dominate the prompt every turn.
        _MCP_INLINE_SCHEMA_MAX: ClassVar[int] = 40

        # Short, human-readable explanations of each agent (data source)
        # publishing-status value so the planner understands what the status
        # MEANS, not just the bare token. Kept terse — goes into every block.
        _PUBLISH_STATUS_DESCRIPTIONS: ClassVar[dict] = {
            "published": "live and available to everyone with access",
            "draft": "still being configured by builders; not yet released to consumers",
            "disabled": "turned off and excluded from normal use",
        }

        # Reliability-loop lifecycle, orthogonal to publish_status. Only
        # "training" is surfaced — it's the one value that changes the planner's
        # clarify posture (published + training → "propose, don't ask"). "ok"
        # (production) and "development" (which already implies publish=draft)
        # add no signal the publishing status doesn't already carry.
        _RELIABILITY_STATUS_DESCRIPTIONS: ClassVar[dict] = {
            "training": "live, but still being actively improved — prefer proposing an instruction over asking",
        }

        def _render_status_xml(self) -> str:
            """Render the agent's status block.

            Surfaces the manager-set publishing lifecycle (published/draft/
            disabled) so the planner knows what the status means and can caveat
            its answers. When the source is also in the reliability loop's
            "training" stage, emit that too — it gives the planner a distinct,
            lower-friction clarify posture (see the clarify protocol).
            """
            publish = (getattr(self.info, 'publish_status', None) or '').strip().lower()
            parts = []
            if self.access_rules:
                parts.append(xml_tag("access_rules", xml_escape(self._ACCESS_RULES_NOTE)))
            if not publish:
                return xml_tag("status", "\n".join(parts)) if parts else ""
            desc = self._PUBLISH_STATUS_DESCRIPTIONS.get(publish, "")
            parts.append(xml_tag("publishing", xml_escape(desc), {"value": publish}))
            reliability = (getattr(self.info, 'reliability_status', None) or '').strip().lower()
            rel_desc = self._RELIABILITY_STATUS_DESCRIPTIONS.get(reliability)
            if rel_desc:
                parts.append(xml_tag("reliability", xml_escape(rel_desc), {"value": reliability}))
            return xml_tag("status", "\n".join(parts))

        def _group_tables_by_connection(self) -> dict:
            """Group tables by (connection_id, connection_name).

            The name is part of the key because one physical connection can
            expose two client identities: the live source and its ``::fast``
            sibling serving materialized custom tables. They share a
            connection_id, so keying on the id alone would merge them into one
            <connection> block under whichever name sorted first — and the coder
            maps that name onto a client_key, so the merged block would point
            half the tables at a client that cannot serve them.
            """
            from collections import defaultdict
            groups = defaultdict(list)
            for t in (self.tables or []):
                conn_id = getattr(t, 'connection_id', None) or 'default'
                conn_name = getattr(t, 'connection_name', None) or ''
                key = conn_id if conn_id == 'default' else (conn_id, conn_name)
                groups[key].append(t)
            return groups

        def _render_table_xml(self, t: PromptTable) -> str:
            """Render a single table to XML."""
            if is_routine(t):
                return _render_routine_xml(t)
            cols, fold_xml, cur = _curated_columns_xml(t)

            pks = "\n".join(
                f'<pk name="{xml_escape(pk.name)}" dtype="{xml_escape(pk.dtype or "")}"/>'
                for pk in (t.pks or [])
            )
            fks = "\n".join(
                f'<fk column="{xml_escape(fk.column.name)}" '
                f'ref_table="{xml_escape(fk.references_name)}" '
                f'ref_column="{xml_escape(fk.references_column.name)}"/>'
                for fk in (t.fks or [])
            )
            metrics_lines: List[str] = []
            if any(v is not None for v in [t.score, t.usage_count, t.success_count, t.failure_count, t.success_rate, t.pos_feedback_count, t.neg_feedback_count, t.last_used_at, t.last_feedback_at]):
                if t.score is not None:
                    metrics_lines.append(f'<score value="{xml_escape(str(round(t.score, 6)))}"/>')
                if any(v is not None for v in [t.usage_count, t.success_count, t.failure_count]):
                    metrics_lines.append(
                        f'<usage count="{t.usage_count or 0}" success="{t.success_count or 0}" failure="{t.failure_count or 0}"/>'
                    )
                if t.success_rate is not None:
                    metrics_lines.append(f'<success_rate value="{xml_escape(str(round(t.success_rate, 6)))}"/>')
                if any(v is not None for v in [t.pos_feedback_count, t.neg_feedback_count]):
                    metrics_lines.append(
                        f'<feedback pos="{t.pos_feedback_count or 0}" neg="{t.neg_feedback_count or 0}"/>'
                    )
                if t.last_used_at:
                    metrics_lines.append(f'<last_used_at value="{xml_escape(t.last_used_at)}"/>')
                if t.last_feedback_at:
                    metrics_lines.append(f'<last_feedback_at value="{xml_escape(t.last_feedback_at)}"/>')
            metrics_xml = xml_tag("metrics", "\n".join(metrics_lines)) if metrics_lines else ""
            # Optional metadata (compact attributes). Tableau keeps its historical
            # <metadata> tag here; other connectors go through the shared
            # allowlist so this path and _render_topk_tables_full agree.
            metadata_xml = ""
            try:
                tj = (t.metadata_json or {}).get("tableau", {}) if isinstance(t.metadata_json, dict) else {}
                attrs = {}
                for k in ("datasourceLuid", "projectName", "name"):
                    v = tj.get(k)
                    if v is not None:
                        attrs[k] = v
                if attrs:
                    metadata_xml = xml_tag("metadata", "", attrs)
                else:
                    metadata_xml = _render_source_metadata_xml(t)
            except Exception:
                metadata_xml = ""
            # PowerBI Report Server metadata — surface queryability so the planner
            # knows pbix model tables, RDL reports, and shared datasets can be queried.
            pbi_xml = ""
            try:
                pbi = (t.metadata_json or {}).get("powerbi_report_server") if isinstance(t.metadata_json, dict) else None
                if isinstance(pbi, dict):
                    pbi_attrs = {}
                    for k in ("queryable", "report_type", "upstream_source", "report_id", "dataset_id"):
                        v = pbi.get(k)
                        if v is not None and v != "":
                            pbi_attrs[k] = str(v).lower() if isinstance(v, bool) else str(v)
                    pbi_note = pbi.get("query_note")
                    pbi_inner = xml_escape(pbi_note) if pbi_note else ""
                    if pbi_attrs or pbi_inner:
                        pbi_xml = xml_tag("powerbi_report_server", pbi_inner, pbi_attrs)
            except Exception:
                pbi_xml = ""
            # Power BI (cloud) metadata — the executeQueries endpoint is addressed
            # by dataset GUID, so the agent needs datasetId/workspaceId (or the
            # exact schema table name) to run DAX. Without these it has no way to
            # resolve the dataset and ends up asking the user for the GUID.
            pbi_cloud_xml = _render_powerbi_cloud_metadata_xml(t)
            # Add query instructions for semantic views
            is_semantic_view = isinstance(t.metadata_json, dict) and t.metadata_json.get("type") == "semantic_view"
            note_xml = ""
            if is_semantic_view:
                note_xml = xml_tag("note", "Snowflake Semantic View: query with SELECT * FROM SEMANTIC_VIEW(view_name DIMENSIONS dim1, dim2 METRICS metric1, metric2 WHERE condition). Use DIMENSIONS for role=dimension columns, METRICS for role=measure/metric columns.")
            # pks/fks were computed here but never emitted, so this renderer —
            # the fallback used whenever a focused schema context is absent —
            # showed the agent columns with no way to know the tables join. It
            # then had to guess relationships or decline to combine tables.
            inner = "\n".join(filter(None, [
                note_xml,
                xml_tag("columns", cols),
                fold_xml,
                xml_tag("pks", pks) if pks else "",
                xml_tag("fks", fks) if fks else "",
                _render_semantic_model_xml(t),
                _render_analysis_services_semantics_xml(t),
                metadata_xml, pbi_xml, pbi_cloud_xml, metrics_xml,
            ]))
            table_attrs = {"name": t.name}
            if isinstance(getattr(t, "column_match", None), dict):
                table_attrs["cols"] = str(t.column_match.get("total", len(t.columns or [])))
                table_attrs["cols_matched"] = str(t.column_match.get("matched", len(t.columns or [])))
            elif cur.capped:
                table_attrs["cols"] = str(cur.total)
                table_attrs["cols_shown"] = str(len(cur.shown))
            # Mark semantic views
            if is_semantic_view:
                table_attrs["type"] = "semantic_view"
            if getattr(t, 'description', None):
                table_attrs["description"] = t.description
            # A BOW custom table is already materialized locally: querying it
            # costs the source nothing, so the agent should reach for it before
            # re-deriving the same figures from raw tables.
            if getattr(t, 'is_cached', False):
                table_attrs["cached"] = "true"
                if getattr(t, 'cached_as_of', None):
                    table_attrs["as_of"] = t.cached_as_of
                # Without the next fire, `as_of` is unreadable: the same
                # timestamp means "current" on a daily schedule and "eight hours
                # behind" on an hourly one.
                if getattr(t, 'cached_next_refresh', None):
                    table_attrs["next_refresh"] = t.cached_next_refresh
            return xml_tag("table", inner, table_attrs)

        def _render_browser_xml(self) -> str:
            """Render a browser agent's scope: the allowed URL patterns and the
            builtin browser tools. Surfacing the patterns is what stops the model
            guessing an out-of-scope URL (e.g. the site's homepage) when the
            allowlist only permits a specific path."""
            scope = self.browser_scope or {}
            patterns = scope.get("url_patterns") or []
            if not patterns:
                return ""
            pat_xml = "\n".join(xml_tag("url", xml_escape(str(p))) for p in patterns[:30])
            allow_dl = "yes" if scope.get("allow_downloads", True) else "no"
            note = (
                "Browser agent: open pages with browser_navigate, then "
                "browser_snapshot / browser_extract to read, browser_act to interact, "
                "browser_vision to screenshot. You may ONLY visit URLs matching the "
                "patterns below — navigating elsewhere is refused."
            )
            inner = (
                xml_tag("note", note)
                + xml_tag("allowed_urls", pat_xml)
                + xml_tag("downloads_allowed", allow_dl)
            )
            return xml_tag("browser", inner)

        def _render_mcp_tools_xml(self) -> str:
            """Render MCP tools grouped by connection."""
            from collections import defaultdict
            groups = defaultdict(list)
            for tool in (self.mcp_tools or []):
                key = tool.connection_id or 'default'
                groups[key].append(tool)

            # Native tools carry their schema in the request's tools array,
            # so the block is an index. On the execute_mcp fallback there is
            # no other copy: inline the schemas when the catalog is small
            # enough to afford it.
            total_tools = sum(len(v) for v in groups.values())
            inline_schemas = (not self.native_mcp) and total_tools <= self._MCP_INLINE_SCHEMA_MAX

            conn_parts = []
            has_gated = False
            for conn_id, tools in groups.items():
                tool_xmls = []
                for t in tools:
                    # A deferred tool is only named here: search_tools returns
                    # its full description and schema, so one line is enough.
                    if getattr(t, "deferred", False):
                        from app.ai.tools.deferred_tools import short_description
                        desc = xml_escape(short_description(t.description))
                    else:
                        desc = xml_escape(t.description or "")
                    policy = getattr(t, 'policy', None)
                    policy_attr = ' deferred="true"' if getattr(t, "deferred", False) else ""
                    if policy and policy != "allow":
                        policy_attr += f' policy="{xml_escape(policy)}"'
                        has_gated = True
                    args_xml = ""
                    if inline_schemas and getattr(t, "input_schema", None):
                        try:
                            from app.ai.tools.mcp_schema import resolve_refs, render_schema_xml
                            args_xml = render_schema_xml(resolve_refs(t.input_schema))
                        except Exception:
                            args_xml = ""
                    if args_xml:
                        body = (desc + "\n" if desc else "") + args_xml
                        tool_xmls.append(
                            f'<tool name="{xml_escape(t.name)}"{policy_attr}>\n{body}\n</tool>'
                        )
                    else:
                        tool_xmls.append(f'<tool name="{xml_escape(t.name)}"{policy_attr}>{desc}</tool>')
                conn_name = tools[0].connection_name or 'unknown'
                conn_attrs = {"name": conn_name, "type": "mcp"}
                if conn_id != 'default':
                    conn_attrs["id"] = conn_id
                conn_parts.append(xml_tag("connection", "\n".join(tool_xmls), conn_attrs))
            # MCP tools are the model's own tools (mcp__<connection>__<tool>),
            # each with its schema, up to tools_max; the rest are reached via
            # search_tools + call_tool. This block is the index of all of them.
            if not self.native_mcp:
                note = (
                    "<note>Call these tools with execute_mcp(connection_id=&lt;the connection id above&gt;, "
                    "tool_name=&lt;the tool name&gt;, arguments={...}).</note>"
                )
            elif not any(getattr(t, "deferred", False) for t in (self.mcp_tools or [])):
                note = (
                    "<note>Each tool above is in your tool list as mcp__&lt;connection&gt;__&lt;tool&gt;, "
                    "carrying its own argument schema: call it directly.</note>"
                )
            else:
                note = (
                    "<note>Tools above without deferred=\"true\" are in your tool list as "
                    "mcp__&lt;connection&gt;__&lt;tool&gt;, each with its own argument schema: call them "
                    "directly. Tools marked deferred=\"true\" are NOT in your tool list and their "
                    "arguments are not shown: call search_tools to get the exact name and input schema, "
                    "then call_tool(name=&lt;that exact name&gt;, arguments=...). Do not guess their "
                    "arguments.</note>"
                )
            conn_parts.append(note)
            if has_gated:
                conn_parts.append(
                    '<note>Tools marked policy="ask" pause the run for the user to approve the call '
                    '(they may decline — continue without the tool if so). Tools marked policy="auto" '
                    'are reviewed automatically before running and may be declined.</note>'
                )
            return xml_tag("mcp_tools", "\n".join(conn_parts))

        def _render_file_scope_xml(self, fs: "FileScopeItem") -> str:
            """A file connection as a compact scope descriptor — NOT a file
            enumeration. See FileScopeItem."""
            inner = []
            # Scope: the include-globs (the boundary). Tiny connections list
            # their files directly instead.
            if fs.file_count and fs.file_count <= self._FILE_INLINE_THRESHOLD and fs.sample:
                files_xml = "\n".join(f'<file>{xml_escape(n)}</file>' for n in fs.sample)
                inner.append(xml_tag("files", files_xml))
            else:
                # A <scope> only for connectors that ENFORCE a path/glob boundary
                # (network_dir/s3/sharepoint). Token-scoped sources (OneDrive/
                # Drive) have no such boundary — the user's OAuth account is the
                # limit — so a <scope> here would misrepresent what's enforced.
                if fs.enforces_scope:
                    if fs.globs:
                        patt = "\n".join(f'<pattern>{xml_escape(g)}</pattern>' for g in fs.globs)
                        inner.append(xml_tag("scope", patt))
                    else:
                        inner.append(xml_tag("scope", "<pattern>**</pattern>"))
                if fs.sample:
                    sm = "\n".join(f'<file>{xml_escape(n)}</file>' for n in fs.sample)
                    inner.append(xml_tag("sample", sm))
            # Index/state (self-closing).
            inner.append(
                f'<index mode="{xml_escape(fs.index_mode)}" files="{fs.file_count}" '
                f'capped="{"true" if fs.capped else "false"}"'
                + (f' indexed_at="{xml_escape(fs.indexed_at)}"' if fs.indexed_at else "")
                + "/>"
            )
            if fs.topics:
                inner.append(xml_tag("topics", xml_escape(", ".join(fs.topics[:12]))))
            # Per-user OAuth sources: the sample/count above (if any) reflect the
            # querying user's own account, and discovery is always live — so tell
            # the model not to treat an empty scope as "no files".
            if fs.type in ("teams_messages", "slack_messages"):
                inner = [x for x in inner if not x.startswith("<index ")]  # live: no catalog
                # Chat vocabulary, never file tools: a Teams or Slack connection
                # backs only search_chat_messages / list_chat_messages /
                # read_chat_thread (see GraphTeamsClient / SlackMessagesClient
                # capabilities).
                chats = "DMs" if fs.type == "slack_messages" else "chats"
                inner.append(xml_tag(
                    "auth",
                    "per-user — searched live as the signed-in user; they see only "
                    f"the channels and {chats} they belong to. Nothing is indexed, so "
                    "an empty count here does NOT mean no messages."
                ))
                if fs.note:
                    inner.append(xml_tag("note", xml_escape(fs.note)))
                inner.append(xml_tag(
                    "holds",
                    "the team's conversations — decisions, reported numbers, metric "
                    "definitions, data-quality warnings and corrections. When the user "
                    "asks about a number, a dashboard, a definition, a decision or what "
                    "someone said, search here BEFORE concluding the answer is unavailable."
                ))
                inner.append(xml_tag(
                    "usage",
                    "search_chat_messages with 1-3 distinctive keywords (not the whole "
                    "question; try other wording if nothing comes back) to find what was "
                    "said across every channel and chat · read_chat_thread on a hit to "
                    "read the WHOLE thread before answering · list_chat_messages to "
                    "browse one conversation or a time window (list_conversations=true "
                    "lists the channels and chats). Cite the Link: URL of the thread you used."
                    + (" Meeting transcripts are NOT in chat search: when this connection "
                       "offers list_meetings / read_meeting_transcript, find the meeting with "
                       "list_meetings and read its transcript." if fs.type == "teams_messages" else "")
                ))
                attrs = {"name": fs.name, "type": fs.type, "kind": "messages"}
                if fs.connection_id:
                    attrs["id"] = fs.connection_id
                return xml_tag("connection", "\n".join(inner), attrs)
            if fs.type == "exchange_onprem":
                inner = [x for x in inner if not x.startswith("<index ")]  # live: no catalog
                # Same mail vocabulary as the cloud mailboxes, but the identity
                # is the connection's Windows account and the connection may
                # span several mailboxes.
                inner.append(xml_tag(
                    "auth",
                    xml_escape(fs.note) if fs.note else (
                        "read live with this connection's Windows account. Nothing is "
                        "indexed, so an empty count here does NOT mean no mail."
                    )
                ))
                inner.append(xml_tag(
                    "usage",
                    "list_emails with list_folders=true to see the mailboxes and folders · "
                    "search_email to find messages (keywords, from:, subject:) — with no "
                    "folder it searches every mailbox on the connection · list_emails to "
                    "browse a time window or unread mail — with no folder it covers the "
                    "whole default mailbox, with a mailbox address as the folder it covers "
                    "that mailbox · read_email to open one. A non-default mailbox's "
                    "folders are prefixed with its address. Cite the message's Link: URL "
                    "when one is shown." + (_MAIL_INDEX_USAGE if fs.index_mode == "fulltext" else "")
                    + _CALENDAR_USAGE
                ))
                attrs = {"name": fs.name, "type": fs.type, "kind": "mailbox"}
                if fs.connection_id:
                    attrs["id"] = fs.connection_id
                return xml_tag("connection", "\n".join(inner), attrs)
            if fs.type == "qvd":
                # Hybrid: the QVD files are this source's tables; the Qlik Sense
                # apps (.qvf) the same paths match are read live as files.
                inner = [x for x in inner if not x.startswith("<index ")]
                inner.append(xml_tag(
                    "holds",
                    "Qlik Sense app (.qvf) definitions: load script, data model, master measures "
                    "and dimensions, variables, sheets. No data rows: the numbers are in this "
                    "source's QVD tables. When a question names a measure or KPI, read how the app "
                    "defines it before writing the query."
                ))
                inner.append(xml_tag(
                    "usage",
                    "list_files to see the apps · read_file to read one app's outline · "
                    "grep_files to find a measure, field or table across the apps "
                    "(e.g. pattern 'measure \"Sales'). Cite the app's name."
                ))
                attrs = {"name": fs.name, "type": fs.type, "kind": "files"}
                if fs.connection_id:
                    attrs["id"] = fs.connection_id
                return xml_tag("connection", "\n".join(inner), attrs)
            if fs.type == "teamcenter":
                # Hybrid: the parts, BOMs and changes are this source's tables; the
                # documents attached to them are read live through the file tools.
                # Nothing is indexed and the scope is the Teamcenter identity, so no
                # <scope>/<index> (they would read as "0 files").
                inner = [x for x in inner if not x.startswith(("<index ", "<scope>"))]
                inner.append(xml_tag(
                    "auth",
                    "read live as " + ("each signed-in user's own Teamcenter identity"
                                       if fs.per_user else "this connection's Teamcenter identity")
                    + "; Teamcenter access rules decide what is seen. Nothing is indexed."
                ))
                inner.append(xml_tag(
                    "holds",
                    "specifications, drawings, test reports and other documents attached to the "
                    "parts and changes in this source's tables. When a question needs a value that "
                    "is not a table column (a pressure, a tolerance, a requirement, a test result), "
                    "find and read the document BEFORE concluding the answer is unavailable."
                ))
                inner.append(xml_tag(
                    "usage",
                    "search_files with the item ID and a word or two of the document name "
                    "('PRT-1000 spec') — it matches document names and the items they are attached "
                    "to, not file text · list_files with folder_id='<item id>/<revision>' lists one "
                    "revision's documents · read_file to read one. Cite the document's name."
                ))
                if fs.note:
                    inner.append(xml_tag("note", xml_escape(fs.note)))
                attrs = {"name": fs.name, "type": fs.type, "kind": "documents"}
                if fs.connection_id:
                    attrs["id"] = fs.connection_id
                return xml_tag("connection", "\n".join(inner), attrs)
            if fs.type == "solidworks_pdm":
                # Hybrid like Teamcenter: files, data cards, BOMs and history are this
                # source's tables; the files themselves are read live.
                inner = [x for x in inner if not x.startswith(("<index ", "<scope>"))]
                inner.append(xml_tag(
                    "auth",
                    "read live as " + ("each signed-in user's own SOLIDWORKS PDM user"
                                       if fs.per_user else "this connection's SOLIDWORKS PDM user")
                    + "; PDM permissions decide what is seen. Nothing is indexed."
                ))
                inner.append(xml_tag(
                    "holds",
                    "the vault's SOLIDWORKS models and drawings, STEP files, PDF, Office and text files. "
                    "Data card values (part number, description, material), BOMs, where-used, history and "
                    "workflow states are in this source's tables: query those with create_data. Read a file "
                    "for what is inside it: its properties, configurations, components, size, or a picture."
                ))
                inner.append(xml_tag(
                    "usage",
                    "search_files with a file name or part number · list_files with folder_id='/<folder>' lists "
                    "one folder (recursive=true adds its subfolders) · read_file to read or show one (the files "
                    "table's file_id works too). Cite the file's name."
                ))
                if fs.note:
                    inner.append(xml_tag("note", xml_escape(fs.note)))
                attrs = {"name": fs.name, "type": fs.type, "kind": "documents"}
                if fs.connection_id:
                    attrs["id"] = fs.connection_id
                return xml_tag("connection", "\n".join(inner), attrs)
            if fs.type in ("outlook_mail", "gmail_mail"):
                inner = [x for x in inner if not x.startswith("<index ")]  # live: no catalog
                # Mail vocabulary: a mailbox backs only search_email /
                # list_emails / read_email (Graph/Gmail mail clients).
                inner.append(xml_tag(
                    "auth",
                    xml_escape(fs.note) + " An empty count here does NOT mean no mail." if fs.note else (
                        "per-user — the signed-in user's own mailbox, read live. Nothing "
                        "is indexed, so an empty count here does NOT mean no mail."
                    )
                ))
                inner.append(xml_tag(
                    "usage",
                    "search_email to find messages (keywords, sender) · list_emails to "
                    "browse a folder or time window · read_email to open one. Cite the "
                    "message's Link: URL." + (_MAIL_INDEX_USAGE if fs.index_mode == "fulltext" else "")
                    + (_CALENDAR_USAGE if fs.type == "outlook_mail" else "")
                ))
                attrs = {"name": fs.name, "type": fs.type, "kind": "mailbox"}
                if fs.connection_id:
                    attrs["id"] = fs.connection_id
                return xml_tag("connection", "\n".join(inner), attrs)
            if fs.per_user:
                inner.append(xml_tag(
                    "auth",
                    "per-user — each user reads with their own connected account. "
                    "The file list is per-user and fetched live; an empty scope here "
                    "does NOT mean no files — call list_files/search_files to see the "
                    "current user's files (they must have connected their account)."
                ))
            # Usage guidance — gate search_files on real capability, and the
            # "else denied" clause on real scope enforcement.
            denial = (" Access is limited to the scope above; anything else is denied."
                      if fs.enforces_scope else "")
            if fs.index_mode == "fulltext":
                usage = ("search_files to find files by ANY words in their content or name "
                         "(full-text index, ranked; names, IDs and numbers work; quote an exact "
                         "phrase) — each hit says where in the file the words are · read_file "
                         "with that page_range / sheet / offset+length to read just that part · "
                         "list_files to browse." + denial)
            elif fs.supports_search:
                usage = ("search_files to find by topic · list_files to browse · "
                         "read_file to read (use offset/length for large files)." + denial)
            else:
                usage = ("list_files (with name_pattern to filter) to browse · "
                         "read_file to read (use offset/length for large files). "
                         "No content search on this connection — discover by filename." + denial)
            inner.append(xml_tag("usage", usage))
            if fs.note:
                inner.append(xml_tag("note", xml_escape(fs.note)))
            attrs = {"name": fs.name, "type": fs.type, "kind": "files"}
            if fs.connection_id:
                attrs["id"] = fs.connection_id
            if fs.writable:
                attrs["writable"] = "true"
            return xml_tag("connection", "\n".join(inner), attrs)

        def _render_unhealthy_connections_xml(self) -> str:
            """Flag connections that are currently unreachable (Connection.is_active
            is False). Their tables are withheld from the schema above — querying a
            dead connection just errors — but we surface them so the agent knows
            the data exists and is temporarily unavailable, rather than concluding
            the whole source has no data."""
            conns = self.unhealthy_connections or []
            if not conns:
                return ""
            items = []
            for c in conns:
                attrs = {"name": (c.get("name") or "unknown")}
                if c.get("type"):
                    attrs["type"] = c["type"]
                if c.get("since"):
                    # When it went down (UTC); fixed for the whole outage.
                    attrs["since"] = c["since"]
                items.append(xml_tag(
                    "connection",
                    "temporarily unreachable — its tables are withheld until it "
                    "reconnects; do not attempt to query them.",
                    attrs,
                ))
            return xml_tag("unavailable_connections", "\n".join(items))

        def render(self) -> str:
            # Group tables by connection
            conn_groups = self._group_tables_by_connection()

            content_parts = []
            status_xml = self._render_status_xml()
            if status_xml:
                content_parts.append(status_xml)
            if self.info.context:
                content_parts.append(xml_tag("context", xml_escape(self.info.context)))
            presentation = _presentation_note_xml(self.tables)
            if presentation:
                content_parts.append(presentation)
            routines_note = _routines_note_xml(self.tables)
            if routines_note:
                content_parts.append(routines_note)

            # Check if we have multi-connection (more than one group, or the group isn't 'default')
            # File connections also count — they render as their own <connection>.
            has_multi_connection = (
                len(conn_groups) > 1
                or (len(conn_groups) == 1 and 'default' not in conn_groups)
                or bool(self.file_scopes and self.tables)
            )

            if has_multi_connection:
                # Render with nested <connection> tags
                for conn_id, tables in conn_groups.items():
                    if not tables:
                        continue
                    # Get connection info from first table
                    first_table = tables[0]
                    conn_name = getattr(first_table, 'connection_name', None) or 'unknown'
                    conn_type = getattr(first_table, 'connection_type', None) or 'unknown'

                    tables_xml = [self._render_table_xml(t) for t in tables]
                    conn_attrs = {"name": conn_name, "type": conn_type}
                    if any(getattr(x, 'is_cached', False) for x in tables):
                        conn_attrs["cached"] = "true"
                    if isinstance(conn_id, tuple):
                        conn_id = conn_id[0]
                    if conn_id != 'default':
                        conn_attrs["id"] = conn_id
                    content_parts.append(xml_tag("connection", "\n\n".join(tables_xml), conn_attrs))
            else:
                # Single connection or legacy mode - render tables directly (backward compatible)
                tables_xml = [self._render_table_xml(t) for t in (self.tables or [])]
                content_parts.append("\n\n".join(tables_xml))

            # File-source connections → compact scope descriptors (not tables).
            for fs in (self.file_scopes or []):
                content_parts.append(self._render_file_scope_xml(fs))

            # Render MCP tools if present
            if self.mcp_tools:
                mcp_parts = self._render_mcp_tools_xml()
                if mcp_parts:
                    content_parts.append(mcp_parts)

            # Build data_source attributes
            ds_attrs = {"name": self.info.name, "id": self.info.id}
            if self.info.folder_path:
                ds_attrs["folder_path"] = self.info.folder_path
            # Only include type if single connection (for backward compatibility)
            if not has_multi_connection and not self.file_scopes and self.info.type:
                ds_attrs["type"] = self.info.type

            return xml_tag(self.tag_name, "\n".join(content_parts), ds_attrs)

        # Compact renderers for gist/index/digest
        def _render_gist(self, columns_per_table: int = 2) -> str:
            table_tags: List[str] = []
            for t in (self.tables or []):
                # Per-table metrics: score, usage, columns count
                try:
                    score_val = getattr(t, 'score', None)
                    if score_val is not None:
                        try:
                            score_str = str(round(float(score_val), 2))
                        except Exception:
                            score_str = str(score_val)
                    else:
                        score_str = None
                except Exception:
                    score_str = None
                try:
                    usage_val = getattr(t, 'usage_count', None)
                    usage_str = str(int(usage_val)) if usage_val is not None else None
                except Exception:
                    usage_str = None
                try:
                    cols_count = len(t.columns or [])
                except Exception:
                    cols_count = 0

                meta_parts: List[str] = []
                if score_str is not None:
                    meta_parts.append(f"score: {score_str}")
                if usage_str is not None:
                    meta_parts.append(f"usage: {usage_str}")
                meta_parts.append(routine_kind(t) if is_routine(t) else f"{cols_count} columns")
                meta_text = f"({', '.join(meta_parts)})" if meta_parts else None

                attrs = {"n": t.name}
                if meta_text:
                    attrs["meta"] = meta_text
                table_tags.append(xml_tag("t", "", attrs))
            # Skip empty data sources in gist
            if not table_tags:
                return ""
            label = xml_tag("label", "Sample top 10 tables for reference")
            inner = label + xml_tag("tables", "".join(table_tags))
            attrs = {"name": self.info.name, "type": self.info.type, "id": self.info.id, "sample": str(len(table_tags))}
            if self.info.context:
                attrs["desc"] = xml_escape(self.info.context)
            return xml_tag("data_source", inner, attrs)

        def _render_names(self) -> str:
            names = [getattr(t, 'name', '') for t in (self.tables or [])]
            # Skip empty data sources
            if not names:
                return ""
            # Ultra-compact: count + comma-separated list on one line
            label = xml_tag("label", "Index of all tables in database")
            payload = label + xml_tag("count", str(len(names))) + xml_tag("list", ", ".join(names))
            return xml_tag("data_source", payload, {"name": self.info.name, "type": self.info.type, "id": self.info.id})

        def _render_digest(self) -> str:
            first_five = [t.name for t in (self.tables or [])][:5]
            payload = xml_tag("count", str(len(self.tables or []))) + xml_tag("top", ", ".join(first_five))
            return xml_tag(self.tag_name, payload, {"name": self.info.name, "type": self.info.type, "id": self.info.id})

        def _render_topk_tables_full(self, top_k: int, include_definitions: bool = False) -> str:
            """Render top K tables with full schema, grouped by connection if multi-connection."""
            # Cached relations are never sliced away by the cap. They rank first
            # (see schema_context_builder._cached_first), but this render path is
            # also reached from describe_tables with its own smaller k, and a
            # relation the planner cannot see is one it cannot prefer — it will
            # rebuild the same figures against the raw tables instead, which is
            # the load the cache exists to remove.
            all_tables = self.tables or []
            cached = [t for t in all_tables if getattr(t, 'is_cached', False)]
            rest = [t for t in all_tables if not getattr(t, 'is_cached', False)]
            top_tables = cached + rest[: max(0, top_k - len(cached))]
            if not top_tables:
                return ""

            # Group top tables by connection
            from collections import defaultdict
            conn_groups = defaultdict(list)
            for t in top_tables:
                conn_id = getattr(t, 'connection_id', None) or 'default'
                conn_name = getattr(t, 'connection_name', None) or ''
                key = conn_id if conn_id == 'default' else (conn_id, conn_name)
                conn_groups[key].append(t)

            has_multi_connection = len(conn_groups) > 1 or (len(conn_groups) == 1 and 'default' not in conn_groups)

            def render_table(t):
                if is_routine(t):
                    return _render_routine_xml(t, include_definition=include_definitions)
                cols, fold_xml, cur = _curated_columns_xml(t)
                pks = "\n".join(
                    f'<pk name="{xml_escape(pk.name)}" dtype="{xml_escape(pk.dtype or "")}"/>'
                    for pk in (t.pks or [])
                )
                fks = "\n".join(
                    f'<fk column="{xml_escape(fk.column.name)}" '
                    f'ref_table="{xml_escape(fk.references_name)}" '
                    f'ref_column="{xml_escape(fk.references_column.name)}"/>'
                    for fk in (t.fks or [])
                )
                attrs = {"name": t.name, "cols": str(len(t.columns or []))}
                if isinstance(getattr(t, "column_match", None), dict):
                    attrs["cols"] = str(t.column_match.get("total", len(t.columns or [])))
                    attrs["cols_matched"] = str(t.column_match.get("matched", len(t.columns or [])))
                elif cur.capped:
                    attrs["cols_shown"] = str(len(cur.shown))
                is_sv = isinstance(getattr(t, 'metadata_json', None), dict) and t.metadata_json.get("type") == "semantic_view"
                if is_sv:
                    attrs["type"] = "semantic_view"
                if getattr(t, 'description', None):
                    attrs["description"] = t.description
                try:
                    if getattr(t, 'score', None) is not None:
                        attrs["score"] = str(round(float(getattr(t, 'score')), 2))
                except Exception:
                    pass
                try:
                    if getattr(t, 'usage_count', None) is not None:
                        attrs["usage"] = str(int(getattr(t, 'usage_count') or 0))
                except Exception:
                    pass
                try:
                    if getattr(t, 'referenced_instructions_count', None) is not None:
                        attrs["instructions"] = str(int(getattr(t, 'referenced_instructions_count')))
                except Exception:
                    pass
                note_xml = ""
                if is_sv:
                    note_xml = xml_tag("note", "Snowflake Semantic View: query with SELECT * FROM SEMANTIC_VIEW(view_name DIMENSIONS dim1, dim2 METRICS metric1, metric2 WHERE condition). Use DIMENSIONS for role=dimension columns, METRICS for role=measure/metric columns.")
                # PowerBI Report Server metadata — surface queryability so the planner
                # knows pbix model tables / RDL reports / datasets are queryable here.
                pbi_xml = ""
                try:
                    pbi = (t.metadata_json or {}).get("powerbi_report_server") if isinstance(getattr(t, 'metadata_json', None), dict) else None
                    if isinstance(pbi, dict):
                        pbi_attrs = {}
                        for k in ("queryable", "report_type", "upstream_source", "report_id", "dataset_id"):
                            v = pbi.get(k)
                            if v is not None and v != "":
                                pbi_attrs[k] = str(v).lower() if isinstance(v, bool) else str(v)
                        pbi_note = pbi.get("query_note")
                        pbi_inner = xml_escape(pbi_note) if pbi_note else ""
                        if pbi_attrs or pbi_inner:
                            pbi_xml = xml_tag("powerbi_report_server", pbi_inner, pbi_attrs)
                except Exception:
                    pbi_xml = ""
                pbi_cloud_xml = _render_powerbi_cloud_metadata_xml(t)
                # Connector-specific identifiers the query path needs (Tableau
                # datasourceLuid, SSAS modelType, Prometheus metric_type/unit).
                src_meta_xml = _render_source_metadata_xml(t)
                inner = "\n".join(filter(None, [note_xml, xml_tag("columns", cols), fold_xml, xml_tag("pks", pks) if pks else "", xml_tag("fks", fks) if fks else "", _render_semantic_model_xml(t), _render_analysis_services_semantics_xml(t), pbi_xml, pbi_cloud_xml, src_meta_xml]))
                if getattr(t, 'is_cached', False):
                    attrs["cached"] = "true"
                    if getattr(t, 'cached_as_of', None):
                        attrs["as_of"] = t.cached_as_of
                    if getattr(t, 'cached_next_refresh', None):
                        attrs["next_refresh"] = t.cached_next_refresh
                return xml_tag("table", inner, attrs)

            if has_multi_connection:
                # Render with nested <connection> tags
                conn_xml_parts = []
                for conn_id, tables in conn_groups.items():
                    if not tables:
                        continue
                    first_table = tables[0]
                    conn_name = getattr(first_table, 'connection_name', None) or 'unknown'
                    conn_type = getattr(first_table, 'connection_type', None) or 'unknown'

                    tables_xml = [render_table(t) for t in tables]
                    conn_attrs = {"name": conn_name, "type": conn_type}
                    if any(getattr(x, 'is_cached', False) for x in tables):
                        conn_attrs["cached"] = "true"
                    if isinstance(conn_id, tuple):
                        conn_id = conn_id[0]
                    if conn_id != 'default':
                        conn_attrs["id"] = conn_id
                    conn_xml_parts.append(xml_tag("connection", "\n".join(tables_xml), conn_attrs))
                return "\n".join(conn_xml_parts)
            else:
                # Single connection - render tables directly
                tables_xml = [render_table(t) for t in top_tables]
                return xml_tag("tables", "\n".join(tables_xml))

        @staticmethod
        def _connection_key(t):
            """Identity of the connection a table came from: (id, name).

            BOTH halves are load-bearing, for opposite reasons:

            * the id, because two connections can share a display name, and an
              agent cannot tell apart — or scope describe_tables to — connections
              it sees as one;
            * the name, because one physical connection can expose two client
              identities, the live source and its ``::fast`` sibling serving
              materialized custom tables. They share a connection_id on
              purpose, so keying on the id alone merges them under whichever
              name comes first and points half the tables at a client that
              cannot serve them.

            Same key as `_group_tables_by_connection`, whose docstring covers
            the second case; the two must agree or the roster names connections
            the <connection> blocks do not.
            """
            cid = getattr(t, 'connection_id', None)
            name = getattr(t, 'connection_name', None) or None
            if not cid and not name:
                return None
            return (str(cid) if cid else "", name or "")

        def _connection_roster(self) -> list:
            """(id, name, type, table_count) per connection, in first-seen order.

            Derived from `self.tables` — the SCOPED table set — and never from
            the data source's connection list. A connection this caller is
            denied contributes no tables, so it contributes no roster entry
            either; reading the agent's connections directly would name it and
            undo the per-user scoping the builder just applied.
            """
            seen: dict = {}
            for t in (self.tables or []):
                key = self._connection_key(t)
                if not key:
                    continue
                entry = seen.get(key)
                if entry is None:
                    cid = getattr(t, 'connection_id', None)
                    seen[key] = {"key": key,
                                 "id": str(cid) if cid else "",
                                 "name": getattr(t, 'connection_name', None) or "",
                                 "type": getattr(t, 'connection_type', None) or "",
                                 "count": 1,
                                 "alias": str(len(seen) + 1)}
                else:
                    entry["count"] += 1
            return list(seen.values())

        def _render_connections_roster_xml(self, full_cap: int = 200) -> str:
            """Every connection this caller can see, named, with its table count.

            Only the top-K tables render inside a <connection> block and the
            index is capped, so on a large agent both are a SAMPLE: at 100
            connections x 100 tables the agent saw 10 connections and had no
            way to learn the other 90 existed — it answered "1 connection" for
            a three-connection agent and would answer "10" for a hundred. The
            roster is the complete list, and it is what makes describe_tables
            (which already takes connection_ids) reachable for the tail.

            Mirrors <available_agents>/<more_agents>, which solves the same
            problem one level up for agents.
            """
            roster = self._connection_roster()
            if len(roster) < 2:
                return ""   # single-connection agents already read unambiguously
            head = roster[:full_cap]
            lines = [f'<connections count="{len(roster)}">']
            for c in head:
                lines.append(
                    f'  <connection c="{c["alias"]}" id="{xml_escape(c["id"])}" '
                    f'name="{xml_escape(c["name"])}" '
                    f'type="{xml_escape(c["type"])}" tables="{c["count"]}"/>'
                )
            tail = roster[full_cap:]
            if tail:
                # Past the cap: id and name only, no type or table count. The id
                # is the half that cannot be dropped — describe_tables takes
                # connection_ids, so a connection listed by name alone is one the
                # agent can see but not query, which is worse than not listing
                # it. Same trade <more_agents> makes, with the id kept.
                lines.append(f'  <more_connections count="{len(tail)}">')
                for c in tail:
                    lines.append(
                        f'    <connection c="{c["alias"]}" id="{xml_escape(c["id"])}" '
                        f'name="{xml_escape(c["name"])}"/>'
                    )
                lines.append('  </more_connections>')
            lines.append(
                '  ALL connections on this agent are listed above; the sample and '
                'index below are a subset. Index items carry c="N" matching the c '
                'attribute here. Reach any connection\'s tables with '
                'describe_tables(connection_ids=[...]) using the id attribute.'
            )
            lines.append("</connections>")
            return "\n".join(lines)

        def _render_names_index(self, index_limit: int = 200) -> str:
            tables = list(self.tables or [])
            if not tables:
                return ""
            # Build nested <item> elements with minimal metrics
            items_xml: List[str] = []
            cap = max(0, index_limit)
            # An ALIAS, not the name. Spelling the connection out on every item
            # cost 30-52 bytes each — at the 1000-item cap that was 30-52 KB,
            # around a third of the whole rendered context, to repeat a handful
            # of strings a thousand times. The roster above maps c="N" back to
            # the name once.
            alias_by_key = {c["key"]: c["alias"] for c in self._connection_roster()}
            name_connections = len(alias_by_key) > 1
            if cap and len(tables) > cap and len(alias_by_key) > 1:
                # Round-robin the cap across connections instead of taking the
                # global top N. Rank-ordered truncation clusters: at 100
                # connections x 100 tables the first 1000 rows all came from the
                # same handful of connections, so ninety connections had every
                # one of their tables cut and vanished from the agent's view
                # entirely. Interleaving gives each connection an equal share,
                # so a connection loses depth rather than existence. Order
                # WITHIN each connection is preserved, so the best tables of
                # each still come first.
                from itertools import zip_longest
                buckets: dict = {}
                for t in tables:
                    buckets.setdefault(self._connection_key(t) or "", []).append(t)
                tables = [
                    t for row in zip_longest(*buckets.values())
                    for t in row if t is not None
                ]
            for t in tables[:cap if cap > 0 else len(tables)]:
                if is_routine(t):
                    attrs = {"name": t.name, "kind": routine_kind(t)}
                else:
                    attrs = {
                        "name": t.name,
                        "cols": str(len(getattr(t, 'columns', []) or [])),
                    }
                if name_connections:
                    alias = alias_by_key.get(self._connection_key(t))
                    if alias:
                        attrs["c"] = alias
                try:
                    if getattr(t, 'score', None) is not None:
                        attrs["score"] = str(round(float(getattr(t, 'score')), 2))
                except Exception:
                    pass
                try:
                    if getattr(t, 'referenced_instructions_count', None) is not None:
                        attrs["instructions"] = str(int(getattr(t, 'referenced_instructions_count')))
                except Exception:
                    pass
                # A sampled table (QVD row cap) says so on its index line too:
                # a table outside the rendered sample has no <qvd_sample> entry.
                sample = (t.metadata_json or {}).get("qvd_sample") if isinstance(
                    getattr(t, "metadata_json", None), dict) else None
                if isinstance(sample, dict) and sample.get("kept_rows") is not None:
                    attrs["kept_rows"] = str(sample.get("kept_rows"))
                    if sample.get("total_rows") is not None:
                        attrs["total_rows"] = str(sample.get("total_rows"))
                # Emit self-closing <item .../> to avoid empty inner newlines
                attrs_str = "".join(f' {k}="{xml_escape(str(v))}"' for k, v in attrs.items())
                items_xml.append(f"<item{attrs_str}/>")
            idx_attrs = {"count": str(len(tables))}
            if cap > 0 and len(tables) > cap:
                idx_attrs["truncated"] = "true"
            # Place each item on its own line for better readability
            return xml_tag("index", "\n".join(items_xml), idx_attrs)

    data_sources: List[DataSource] = []

    def render(self, format: Literal["full","gist","names","digest"] = "full", columns_per_table: int = 2) -> str:
        if format == "full":
            return xml_tag(self.tag_name, "\n\n".join(ds.render() for ds in self.data_sources or []))
        if format == "gist":
            # Compact gist with per-table metrics (score, usage, columns)
            return xml_tag(self.tag_name, "".join(ds._render_gist(columns_per_table) for ds in self.data_sources or []))
        if format == "names":
            return xml_tag(self.tag_name, "".join(ds._render_names() for ds in self.data_sources or []))
        if format == "digest":
            return xml_tag(self.tag_name, "".join(ds._render_digest() for ds in self.data_sources or []))
        return xml_tag(self.tag_name, "\n\n".join(ds.render() for ds in self.data_sources or []))

    def render_connectors(self, top_k_per_ds: int = 10, index_limit: int = 200) -> str:
        """The run's connectors — each person's own accounts/tools (mail, Teams,
        personal Drive, MCP presets) — as one ``<connectors>`` block of
        ``<connector>`` entries. Same per-source content as the agents (tools,
        message/file scopes, instructions-bearing description) but kept apart:
        connectors are not picked or focused, they are simply available, and
        their content is the signed-in user's own."""
        return self.render_combined(
            top_k_per_ds=top_k_per_ds, index_limit=index_limit,
            wrapper_tag="connectors", item_tag="connector",
        )

    def render_combined(self, top_k_per_ds: int = 10, index_limit: int = 200, include_index: bool = True,
                        include_routine_definitions: bool = False,
                        wrapper_tag: Optional[str] = None, item_tag: str = "data_source") -> str:
        """`include_routine_definitions` adds each stored procedure's / function's
        source to its <routine> entry (describe_tables). Off for the planner's
        standing context, which carries signatures only."""
        ds_chunks: List[str] = []
        for ds in (self.data_sources or []):
            sample_xml = ds._render_topk_tables_full(top_k_per_ds, include_definitions=include_routine_definitions)
            index_xml = ds._render_names_index(index_limit) if include_index else ""
            # Render MCP tools for this data source
            mcp_xml = ds._render_mcp_tools_xml() if ds.mcp_tools else ""
            # File-source connections render as compact scope descriptors — they
            # are the ONLY content of a files agent (network_dir/s3/sharepoint/
            # drive), so without this a healthy files-only source would be dropped.
            file_xml = "\n".join(ds._render_file_scope_xml(fs) for fs in (ds.file_scopes or []))
            # Browser agents contribute their allowed-URL scope (no tables/tools).
            browser_xml = ds._render_browser_xml() if getattr(ds, "browser_scope", None) else ""
            # Connections withheld because they are unreachable. Surfacing them
            # keeps a multi-connection agent present when one connection is down.
            unhealthy_xml = ds._render_unhealthy_connections_xml()
            # Drop the data source only when it has NOTHING to contribute — no
            # live relational tables, index, MCP tools, file connections, browser
            # scope, or unhealthy connection to report. A source keeps its place as
            # long as ONE connection is live (or there is a down connection worth
            # flagging), so a dead DB connection never takes its healthy file
            # sibling — or the whole agent — down with it.
            no_data_xml = (
                xml_tag("no_data", "This agent has no data connection: nothing to query. "
                        "Answer from its description and instructions.")
                if getattr(ds, "no_connections", False) else ""
            )
            if not (sample_xml or index_xml or mcp_xml or file_xml or browser_xml or unhealthy_xml or no_data_xml):
                continue

            # Check if multi-connection (sample_xml will contain <connection> tags if so)
            has_multi_connection = ('<connection ' in sample_xml if sample_xml else False) or bool(file_xml)

            inner_parts: List[str] = []
            # Publishing / reliability ("training — prefer proposing an
            # instruction") describe curated agents; a connector is someone's
            # own account, so its entry carries none of that.
            status_xml = "" if item_tag == "connector" else ds._render_status_xml()
            if status_xml:
                inner_parts.append(status_xml)
            # Before the sample: the sample and index are both capped, so the
            # roster is the only complete statement of what this agent connects
            # to, and the model should read it before drawing conclusions from
            # a truncated list.
            roster_xml = ds._render_connections_roster_xml()
            if roster_xml:
                inner_parts.append(roster_xml)
            if getattr(ds.info, 'context', None):
                inner_parts.append(xml_tag("description", xml_escape(ds.info.context)))
            presentation = _presentation_note_xml(getattr(ds, 'tables', None))
            if presentation:
                inner_parts.append(presentation)
            routines_note = _routines_note_xml(getattr(ds, 'tables', None))
            if routines_note:
                inner_parts.append(routines_note)
            if sample_xml:
                inner_parts.append(xml_tag("sample", sample_xml, {"k": str(top_k_per_ds)}))
            if index_xml:
                inner_parts.append(index_xml)
            if file_xml:
                inner_parts.append(file_xml)
            if mcp_xml:
                inner_parts.append(mcp_xml)
            if browser_xml:
                inner_parts.append(browser_xml)
            if unhealthy_xml:
                inner_parts.append(unhealthy_xml)
            if no_data_xml:
                inner_parts.append(no_data_xml)

            attrs = {
                "name": ds.info.name,
                "id": ds.info.id,
            }
            if item_tag != "connector" and ds.info.folder_path:
                attrs["folder_path"] = ds.info.folder_path
            if item_tag != "connector":
                attrs["total_tables"] = str(len(getattr(ds, 'tables', []) or []))
            # Only include type for single-connection (backward compatibility)
            if not has_multi_connection and ds.info.type:
                attrs["type"] = ds.info.type
            # Ensure separation between <sample> and <index>
            ds_chunks.append(xml_tag(item_tag, "\n".join(inner_parts), attrs))
        if wrapper_tag and not ds_chunks:
            return ""
        return xml_tag(wrapper_tag or self.tag_name, "".join(ds_chunks))

    def get_usage_snapshot(self, top_k_per_ds: int = 10) -> SchemaUsageSnapshot:
        """
        Return a lightweight snapshot of which tables were used in context.
        
        This mirrors the selection logic from render_combined() to accurately
        track what the LLM actually received.
        
        Parameters
        ----------
        top_k_per_ds : int
            Number of top tables per data source (same as render_combined).
            
        Returns
        -------
        SchemaUsageSnapshot
            Compact tracking of used tables with scores and selection reasons.
        """
        ds_usages: List[DataSourceUsage] = []
        
        for ds in (self.data_sources or []):
            tables = list(ds.tables or [])
            tables_total = len(tables)
            
            # Same selection as _render_topk_tables_full: cached relations
            # always, then the best-scored tables up to k.
            cached = [t for t in tables if getattr(t, 'is_cached', False)]
            rest = [t for t in tables if not getattr(t, 'is_cached', False)]
            top_tables = cached + rest[: max(0, top_k_per_ds - len(cached))]

            from app.ai.context.column_ranking import curate_columns, selection_note
            tables_used: List[TableUsageItem] = []
            for t in top_tables:
                score_val = None
                try:
                    if getattr(t, 'score', None) is not None:
                        score_val = float(t.score)
                except Exception:
                    pass

                usage_val = None
                try:
                    if getattr(t, 'usage_count', None) is not None:
                        usage_val = int(t.usage_count)
                except Exception:
                    pass

                cols_count = len(getattr(t, 'columns', []) or [])
                item = TableUsageItem(
                    name=t.name,
                    score=score_val,
                    usage_count=usage_val,
                    columns_count=cols_count,
                    selection_reason="cached" if getattr(t, 'is_cached', False) else "top_k_score",
                )
                if not is_routine(t) and cols_count:
                    cur = curate_columns(t)
                    item.columns_total = cur.total
                    item.columns_shown = len(cur.shown)
                    item.column_selection_reason = cur.reason
                    item.column_selection_note = selection_note(cur)
                    item.column_signal_counts = dict(cur.signal_counts)
                    # The shown list is bounded by the budget; the folded
                    # remainder is summarized, never listed.
                    item.shown_columns = [
                        ColumnUsageItem(
                            name=c.name, usage_count=getattr(c, 'usage_count', None),
                            score=getattr(c, 'score', None), signal=getattr(c, 'selection_signal', None),
                        )
                        for c in cur.shown
                    ] if cur.capped or any(getattr(c, 'usage_count', None) for c in cur.shown) else []
                    item.folded_groups = [ColumnFoldGroup(prefix=p, count=n) for p, n in cur.groups]
                    item.folded_other = cur.other
                tables_used.append(item)

            ds_usages.append(DataSourceUsage(
                ds_id=ds.info.id,
                ds_name=ds.info.name,
                ds_type=ds.info.type,
                tables_used=tables_used,
                tables_total=tables_total,
                top_k_applied=top_k_per_ds,
            ))
        
        return SchemaUsageSnapshot(data_sources=ds_usages)
