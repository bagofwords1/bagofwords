from typing import Union, Any, List, Optional

from pydantic import BaseModel


class CustomQueryRefreshConfig(BaseModel):
    """How a custom table refreshes beyond its schedule.

    Only meaningful fields need sending; on update, omitted ones keep their
    stored value.
    """

    # The column whose value grows when a row is added or changed.
    cursor_column: Optional[str] = None
    # 'timestamp' | 'date' | 'number' | 'text'. Needed up front only when the
    # query places the filter itself with {{since}} / {{until}}.
    cursor_kind: Optional[str] = None
    # Merge only: the column(s) that identify a row.
    unique_key: Optional[List[str]] = None
    # How far before the checkpoint each refresh re-reads, to catch rows that
    # arrive late. Seconds for dates/timestamps, plain units for numbers.
    lookback_seconds: Optional[int] = None
    lookback_units: Optional[int] = None
    # Where the first load starts (older rows are left out).
    initial_value: Optional[str] = None
    # 'hour' | 'day' | 'month': start each refresh at a whole period, for a
    # query that aggregates by one.
    grain: Optional[str] = None
    # Rebuild from scratch this often; the only way deleted rows disappear.
    full_refresh_every_days: Optional[int] = None
    # Keep the previous data when the row count falls by more than this share.
    row_drop_guard_pct: Optional[int] = None
    # This cache's refresh timeout in minutes (1 to 1,440). None (or cleared
    # with null) uses the organization's, then the deployment default.
    max_refresh_minutes: Optional[int] = None


class CustomQueryColumnEdit(BaseModel):
    """What an admin set by hand on one column. A field that is sent replaces
    the inherited value and survives every refresh; one that is left out goes
    back to what the source says."""

    name: str
    description: Optional[str] = None
    # true | false | "unknown"
    additive: Optional[Union[bool, str]] = None
    # Clear the "definition changed at the source" flag on this column.
    acknowledge_drift: bool = False


class CustomQueryCreate(BaseModel):
    name: str
    definition_sql: str
    # Where the query runs, for connectors addressed per target (Power BI: the
    # semantic model, {datasetId, workspaceId, datasetName}). Omitted means the
    # source resolves it from the query text.
    target: Optional[dict] = None
    # The agent it was created from — activated there only. Every other agent on
    # the connection gets an inactive row, same as a regular table.
    activate_for_datasource_id: Optional[str] = None
    # The agents to switch the table on for, as chosen in the save dialog
    # ("Add to agents"). Added to the one above; an agent that is not on the
    # connection is ignored. Omitted or empty: no further agent.
    activate_for_datasource_ids: Optional[List[str]] = None
    description: Optional[str] = None
    # 'interval' | 'time' | 'cron' | 'none' (loaded once, refreshed on demand)
    refresh_schedule_mode: str = "interval"
    refresh_interval_minutes: Optional[int] = 60
    refresh_at_time: Optional[str] = None      # "HH:MM"
    refresh_cron: Optional[str] = None         # 5-field cron, when mode is 'cron'
    # 'full' (default) rebuilds every time; 'append' / 'merge' fetch only what
    # is new since the last refresh.
    refresh_mode: Optional[str] = None
    refresh_config: Optional[CustomQueryRefreshConfig] = None
    # The admin's column edits (all of them; columns left out inherit).
    columns: Optional[List[CustomQueryColumnEdit]] = None


class CustomQueryUpdate(BaseModel):
    name: Optional[str] = None
    definition_sql: Optional[str] = None
    # Sent as an empty dict to clear an explicit target; omitted keeps it.
    target: Optional[dict] = None
    description: Optional[str] = None
    refresh_schedule_mode: Optional[str] = None
    refresh_interval_minutes: Optional[int] = None
    refresh_at_time: Optional[str] = None
    refresh_cron: Optional[str] = None
    refresh_mode: Optional[str] = None
    refresh_config: Optional[CustomQueryRefreshConfig] = None
    # The complete set of column edits; omitted keeps what is stored.
    columns: Optional[List[CustomQueryColumnEdit]] = None


class CustomQueryRlsUpdate(BaseModel):
    """Row-level security on one relation.

    Its own payload and its own route rather than a field on CustomQueryUpdate:
    changing a row policy is a security-relevant assertion and is audited as
    `connection.custom_query.rls_changed`, which only works if it cannot ride
    along inside an unrelated edit.
    """

    rls_enabled: bool
    rls_mode: str = "attribute"
    rls_policy: Optional[dict] = None
    rls_default_deny: bool = True


class CustomQueryClsUpdate(BaseModel):
    """Column-level security on one relation.

    Its own payload and route, parallel to `CustomQueryRlsUpdate`: enabling or
    editing which columns a person can see is a security-relevant assertion and
    is audited as `connection.custom_query.cls_changed`, which only works if it
    cannot ride along inside an unrelated edit.
    """

    cls_enabled: bool
    # {restricted_columns: [...], grants: [{principal_type, principal_id, columns}]}
    cls_policy: Optional[dict] = None


class CustomQueryRlsPreviewRequest(BaseModel):
    """Preview the relation as a specific member would see it."""

    user_id: str
    # The policy to try, so an admin can see the effect BEFORE saving. Omitted
    # means preview what is currently stored. Row and column policies can be
    # tried together — the preview runs the same path that serves an agent.
    rls_enabled: Optional[bool] = None
    rls_mode: Optional[str] = None
    rls_policy: Optional[dict] = None
    rls_default_deny: Optional[bool] = None
    cls_enabled: Optional[bool] = None
    cls_policy: Optional[dict] = None


class CustomQueryRlsPreviewResponse(BaseModel):
    columns: List[dict] = []
    rows: List[List[Any]] = []
    row_limit: int
    # What the compiler decided and why — the part that turns "it returned no
    # rows" from a mystery into an answer.
    filtered: bool = False
    denied: bool = False
    column: Optional[str] = None
    allowed_values: List[str] = []
    # Column-level verdict, kept separate from the row verdict above so neither
    # is mislabelled as the other. `columns` already reflects the projection;
    # `hidden_columns` names what is gone, `column_denied` means none are visible.
    column_filtered: bool = False
    column_denied: bool = False
    hidden_columns: List[str] = []
    reason: str = ""


class RlsPrincipal(BaseModel):
    id: str
    name: str


class CustomQueryRlsOptions(BaseModel):
    """What the policy editor can offer, drawn from what the org actually has."""

    attribute_keys: List[str] = []
    custom_attribute_keys: List[str] = []
    groups: List[RlsPrincipal] = []
    roles: List[RlsPrincipal] = []
    members: List[RlsPrincipal] = []


class CustomQueryPreviewRequest(BaseModel):
    definition_sql: str
    target: Optional[dict] = None
    # So a query using {{since}} / {{until}} can be previewed before saving.
    refresh_config: Optional[CustomQueryRefreshConfig] = None
    # The schedule in the dialog, so the suggested description can state it.
    refresh_schedule_mode: Optional[str] = None
    refresh_interval_minutes: Optional[int] = None
    refresh_at_time: Optional[str] = None
    refresh_cron: Optional[str] = None


class CustomQueryAgent(BaseModel):
    """An agent on the connection that a custom table can be switched on for."""

    id: str
    name: str


class CustomQueryFromResult(BaseModel):
    """The query behind one result the agent produced, as the starting
    definition of a custom table on the connection that answered it."""

    definition_sql: str


class CustomQueryCapability(BaseModel):
    """Whether a custom table can be created on a connection right now."""

    supported: bool
    id: str
    name: str
    type: Optional[str] = None


class CustomQueryProgress(BaseModel):
    """One custom table's load state, looked up by name."""

    exists: bool
    id: Optional[str] = None
    last_refresh_status: Optional[str] = None
    last_refreshed_at: Optional[str] = None
    # {"rows", "source_rows", "started_at", "trigger"} while a refresh runs.
    refresh_progress: Optional[dict] = None
    # {"rows", "source_rows"} for a chunked first load in progress.
    load_progress: Optional[dict] = None


class CustomQueryTarget(BaseModel):
    """One place a custom table on this connection can run against — a Power
    BI semantic model, with the tables the catalog knows in it."""

    datasetId: str
    workspaceId: Optional[str] = None
    workspaceName: Optional[str] = None
    datasetName: Optional[str] = None
    tables: List[str] = []


class CustomQueryPreviewResponse(BaseModel):
    # Each column carries what the catalog knows about its origin:
    # `description` and `metadata` (source, additive, ...), ready to edit.
    columns: List[dict] = []
    # A fact-based description (grain, measures, source, schedule) to pre-fill
    # an empty description with. None when there is nothing to say.
    suggested_description: Optional[str] = None
    # Indexed tables the query reads, and those of them the indexer marked as
    # carrying row-level security at the source.
    sources: List[str] = []
    rls_sources: List[str] = []
    rows: List[List[Any]] = []
    row_limit: int
    truncated: bool = False
    estimated_rows: Optional[int] = None
    estimated_bytes: Optional[int] = None
    # Bytes the SOURCE reads per refresh, where it can say in advance
    # (Snowflake, BigQuery). Distinct from estimated_bytes, which is the size
    # of the cached result — the two diverge hardest on exactly the queries
    # worth caching, and on a consumption-priced warehouse this is the one that
    # costs money, once per refresh, forever.
    scan_bytes: Optional[int] = None
    estimate_supported: bool = True
    estimate_note: str = ""
    # Set when the *unbounded* query would exceed a materialization budget. The
    # preview still returns rows — this tells the UI it cannot be saved as-is.
    budget_error: Optional[str] = None
    # Whether an incremental refresh can ask this source for only the new
    # rows. False: its query runs whole each time and what is new is taken
    # from the result — still incremental here, no lighter on the source.
    filters_at_source: bool = True


class CustomQuerySchema(BaseModel):
    id: str
    name: str
    connection_id: str
    description: Optional[str] = None
    # Built from the columns on every refresh; what agents read when the
    # admin wrote no description.
    generated_description: Optional[str] = None
    sources: List[str] = []
    rls_sources: List[str] = []
    definition_sql: Optional[str] = None
    columns: List[dict] = []
    no_rows: int = 0
    refresh_schedule_mode: Optional[str] = None
    refresh_interval_minutes: Optional[int] = None
    refresh_at_time: Optional[str] = None
    refresh_cron: Optional[str] = None
    last_refreshed_at: Optional[str] = None
    last_refresh_status: Optional[str] = None
    last_refresh_error: Optional[str] = None
    last_refresh_ms: Optional[int] = None
    artifact_bytes: Optional[int] = None
    next_run_at: Optional[str] = None
    # How many agents have this relation activated — surfaced in the delete
    # confirmation so an admin knows the blast radius.
    active_agent_count: int = 0
    rls_enabled: bool = False
    rls_mode: Optional[str] = None
    rls_policy: Optional[dict] = None
    rls_default_deny: bool = True
    cls_enabled: bool = False
    cls_policy: Optional[dict] = None
    target: Optional[dict] = None
    refresh_mode: str = "full"
    refresh_config: Optional[dict] = None
    # Incremental tables: the highest cursor value the copy holds — the next
    # refresh reads from here (minus the lookback).
    checkpoint: Optional[dict] = None
    last_full_refresh_at: Optional[str] = None
    # A first load still in progress: windows finished so far.
    load_progress: Optional[dict] = None
    # A refresh running right now: {"rows", "source_rows", "started_at",
    # "trigger"}. `source_rows` is None until the source has been counted.
    # Set by the list route only; absent when nothing is running.
    refresh_progress: Optional[dict] = None
    # The refresh in flight, queued or running: the run's summary plus "rows"
    # and "source_rows". What a Stop acts on. Absent when there is none.
    active_run: Optional[dict] = None
    # A failed refresh that will be tried again: {"at", "attempt"}.
    next_retry: Optional[dict] = None

    class Config:
        from_attributes = True

    @classmethod
    def from_model(cls, cq, active_agent_count: int = 0, next_run_at=None,
                   refresh_progress: Optional[dict] = None, active_run: Optional[dict] = None,
                   next_retry: Optional[dict] = None) -> "CustomQuerySchema":
        meta = cq.metadata_json if isinstance(getattr(cq, "metadata_json", None), dict) else {}
        target = meta.get("target") if isinstance(meta.get("target"), dict) else None
        state = getattr(cq, "refresh_state", None)
        state = state if isinstance(state, dict) else {}
        load = state.get("load") if isinstance(state.get("load"), dict) else None
        progress = None
        if load and load.get("windows"):
            windows = load["windows"]
            progress = {
                "windows_total": len(windows),
                "windows_done": sum(1 for w in windows if w.get("status") == "done"),
                "rows": load.get("rows") or 0,
                "source_rows": load.get("source_rows"),
            }
        config = getattr(cq, "refresh_config", None)
        return cls(
            id=str(cq.id),
            name=cq.name,
            connection_id=str(cq.connection_id),
            description=cq.description,
            generated_description=meta.get("generated_description") or None,
            sources=list((meta.get("lineage") or {}).get("sources") or []),
            rls_sources=list((meta.get("lineage") or {}).get("rls_sources") or []),
            definition_sql=cq.definition_sql,
            columns=cq.columns or [],
            no_rows=cq.no_rows or 0,
            refresh_schedule_mode=cq.refresh_schedule_mode,
            refresh_interval_minutes=cq.refresh_interval_minutes,
            refresh_at_time=cq.refresh_at_time,
            refresh_cron=getattr(cq, "refresh_cron", None),
            last_refreshed_at=cq.last_refreshed_at.isoformat()
            if cq.last_refreshed_at
            else None,
            last_refresh_status=cq.last_refresh_status,
            last_refresh_error=cq.last_refresh_error,
            last_refresh_ms=cq.last_refresh_ms,
            artifact_bytes=cq.artifact_bytes,
            active_agent_count=active_agent_count,
            next_run_at=next_run_at.isoformat() if next_run_at else None,
            rls_enabled=bool(getattr(cq, "rls_enabled", False)),
            rls_mode=getattr(cq, "rls_mode", None),
            rls_policy=getattr(cq, "rls_policy", None),
            rls_default_deny=bool(getattr(cq, "rls_default_deny", True)),
            cls_enabled=bool(getattr(cq, "cls_enabled", False)),
            cls_policy=getattr(cq, "cls_policy", None),
            target=target or None,
            refresh_mode=getattr(cq, "refresh_mode", None) or "full",
            refresh_config=config if isinstance(config, dict) else None,
            checkpoint=state.get("checkpoint") if isinstance(state.get("checkpoint"), dict) else None,
            last_full_refresh_at=state.get("last_full_refresh_at"),
            load_progress=progress,
            refresh_progress=refresh_progress,
            active_run=active_run,
            next_retry=next_retry,
        )


class CustomTableRunSummary(BaseModel):
    """One refresh of a custom table, as the history lists it."""

    id: str
    trigger: str
    mode: str
    status: str
    started_at: Optional[Any] = None
    finished_at: Optional[Any] = None
    elapsed_ms: Optional[int] = None
    # The cursor range covered: read from / checkpoint left behind.
    window_from: Optional[dict] = None
    window_to: Optional[dict] = None
    rows_read: Optional[int] = None
    rows_inserted: Optional[int] = None
    rows_updated: Optional[int] = None
    rows_deleted: Optional[int] = None
    row_count: Optional[int] = None
    artifact_bytes: Optional[int] = None
    error: Optional[str] = None
    triggered_by: Optional[dict] = None
    chunks_total: Optional[int] = None
    chunks_done: Optional[int] = None
    # The run as a job: where it is, which try it is, when a failed one is
    # tried again, and whether a Stop was asked for.
    phase: Optional[str] = None
    attempt: int = 1
    retry_of_run_id: Optional[str] = None
    next_retry_at: Optional[Any] = None
    stop_requested: bool = False
    last_activity_at: Optional[Any] = None
    worker: Optional[str] = None


class CustomQueryStopResult(BaseModel):
    """What a Stop did: the run it stopped (or the retry it called off)."""

    stopped: bool = False
    run: Optional[CustomTableRunSummary] = None


class CustomTableRunList(BaseModel):
    runs: List[CustomTableRunSummary] = []
    has_more: bool = False
    next_before: Optional[str] = None


class CustomTableRunDetail(CustomTableRunSummary):
    """A run in full: the query as sent, each window, and the event log."""

    rendered_query: Optional[str] = None
    chunks: List[dict] = []
    events: List[dict] = []
    inputs: Optional[dict] = None
    schema_fingerprint: Optional[str] = None
