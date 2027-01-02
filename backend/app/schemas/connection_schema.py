"""
Connection schemas for database connection management.
"""
from typing import Any, Dict, Optional, List, Literal

from pydantic import BaseModel, validator

# "system_only": everyone uses the connection's own login. "user_required":
# each person signs in. Nothing else can be run (Connection.get_credentials).
AuthPolicy = Literal["system_only", "user_required"]

# Sanity ceilings for the per-connection query limits.
MAX_QUERY_TIMEOUT_SECONDS = 3600
MAX_CONCURRENT_QUERIES = 100


class ConnectionCreate(BaseModel):
    """Schema for creating a new database connection."""
    name: str
    type: str
    config: dict
    credentials: Optional[dict] = None
    auth_policy: AuthPolicy = "system_only"
    allowed_user_auth_modes: Optional[list] = None
    # member_mapped per-user auth: {credential_field: member_attribute_key}
    member_bindings: Optional[Dict[str, str]] = None
    # What Monitoring shows other people about runs that used this connection:
    # "full" or "metadata". Unset = the default for the type and auth policy.
    monitoring_level: Optional[str] = None


class ConnectionUpdate(BaseModel):
    """Schema for updating an existing connection."""
    name: Optional[str] = None
    config: Optional[dict] = None
    credentials: Optional[dict] = None
    is_active: Optional[bool] = None
    auth_policy: Optional[AuthPolicy] = None
    allowed_user_auth_modes: Optional[list] = None
    # Replaces the whole set; {} clears it.
    member_bindings: Optional[Dict[str, str]] = None
    # Scheduled auto-reindex (enterprise `scheduled_reindex` feature).
    auto_reindex_enabled: Optional[bool] = None
    reindex_interval_hours: Optional[int] = None  # legacy; superseded by minutes
    # Either an interval (minutes) OR a fixed daily time ("HH:MM").
    reindex_schedule_mode: Optional[str] = None  # "interval" | "time"
    reindex_interval_minutes: Optional[int] = None
    reindex_at_time: Optional[str] = None
    # Per-connection request rate limit (enterprise `connection_rate_limit`).
    # A per-window value of 0 (or null) means "no limit for that window".
    rate_limit_enabled: Optional[bool] = None
    rate_limit_per_minute: Optional[int] = None
    rate_limit_per_hour: Optional[int] = None
    rate_limit_per_day: Optional[int] = None
    # Per-connection query limits, overriding the org defaults. Stored in
    # `config`; 0 (or null) clears the override so the org default applies.
    query_timeout_seconds: Optional[int] = None
    max_concurrent_queries: Optional[int] = None
    # Per-connection on/off switch for down/restored alert emails, gated under
    # the org toggle (effective = org AND this).
    alert_emails_enabled: Optional[bool] = None
    # "full" | "metadata": what Monitoring shows other people about runs that
    # used this connection. Applies to runs from now on.
    monitoring_level: Optional[str] = None

    @validator("query_timeout_seconds")
    def _validate_query_timeout(cls, v):
        if v is not None and not (0 <= v <= MAX_QUERY_TIMEOUT_SECONDS):
            raise ValueError(
                f"query_timeout_seconds must be between 1 and {MAX_QUERY_TIMEOUT_SECONDS} "
                "(0 uses the organization default)")
        return v

    @validator("max_concurrent_queries")
    def _validate_max_concurrent(cls, v):
        if v is not None and not (0 <= v <= MAX_CONCURRENT_QUERIES):
            raise ValueError(
                f"max_concurrent_queries must be between 1 and {MAX_CONCURRENT_QUERIES} "
                "(0 uses the organization default)")
        return v

    @validator("rate_limit_per_minute", "rate_limit_per_hour", "rate_limit_per_day")
    def _validate_rate_limit(cls, v):
        if v is not None and v < 0:
            raise ValueError("rate limit must be >= 0 (0 means no limit)")
        return v

    @validator("reindex_schedule_mode")
    def _validate_mode(cls, v):
        if v is not None and v not in ("interval", "time"):
            raise ValueError("reindex_schedule_mode must be 'interval' or 'time'")
        return v

    @validator("reindex_interval_minutes")
    def _validate_minutes(cls, v):
        if v is not None and v < 1:
            raise ValueError("reindex_interval_minutes must be at least 1")
        return v

    @validator("reindex_at_time")
    def _validate_time(cls, v):
        if v in (None, ""):
            return v
        try:
            hh, mm = v.strip().split(":")
            if 0 <= int(hh) <= 23 and 0 <= int(mm) <= 59:
                return f"{int(hh):02d}:{int(mm):02d}"
        except (ValueError, AttributeError):
            pass
        raise ValueError("reindex_at_time must be 'HH:MM' (24h)")


class ConnectionSchema(BaseModel):
    """Schema for connection list view."""
    id: str
    name: str
    type: str
    is_active: bool
    auth_policy: str
    monitoring_level: str = "full"
    # User auth modes allowed for user_required connections (e.g. ["oauth"]).
    # The frontend uses this to skip the credentials modal and redirect
    # straight to the provider when OAuth is the only option.
    allowed_user_auth_modes: Optional[list] = None
    last_synced_at: Optional[str] = None
    organization_id: str
    table_count: int = 0
    tool_count: int = 0
    # BOW-managed custom tables on this connection (materialized relations).
    custom_queries_count: int = 0
    # Whether this connection can host custom tables at all — accelerable
    # connector type AND shared (system) credentials.
    custom_queries_supported: bool = False
    agent_count: int = 0
    agent_names: List[str] = []  # Names of linked agents (for delete confirmation)
    indexing: Optional[Dict[str, Any]] = None
    # Per-user auth status for the requesting user (user_required connections):
    # has_user_credentials / effective_auth / uses_fallback / connection.
    user_status: Optional[Dict[str, Any]] = None
    # Catalog key for a known connector (e.g. "notion", "monday") so the UI can
    # render the provider's brand icon even though `type` is just "mcp". None for
    # generic connections.
    connector_key: Optional[str] = None
    # Admin-chosen icon token ("emoji:<grapheme>"), stored in config.icon —
    # lets a Custom API connection carry its own icon in lists.
    icon: Optional[str] = None
    # Registry data_shape (tables | files | objects | tools) so the UI can pick
    # the right noun for the catalog count instead of hardcoding "Tables".
    data_shape: str = "tables"
    # Where this connection's catalog lives (shared | per_user | none), with
    # its sign-in method taken into account: a drive on a service account is
    # shared although the connector's catalogs are normally per user.
    catalog_ownership: Optional[str] = None
    # Registry catalog_nouns override ([singular, plural]), when the entry has one.
    catalog_nouns: Optional[List[str]] = None
    # Ids of the data sources (agents) this connection backs. The prompt-box
    # file picker needs a (data_source_id, connection_id) pair to call the
    # per-connection file search / attach endpoints.
    data_source_ids: List[str] = []

    class Config:
        from_attributes = True


class ConnectionDetailSchema(BaseModel):
    """Extended schema for editing - includes config but not credentials (never sent back)."""
    id: str
    name: str
    type: str
    is_active: bool
    auth_policy: str
    monitoring_level: str = "full"
    # The org setting that lets full admins reveal private runs, so the
    # connection form can say who may read them.
    admins_may_reveal_private: bool = False
    # The organization enforces "metadata" for this connection (a personal
    # connector while enforce_private_connectors is on): its own level is
    # overridden and cannot be changed.
    monitoring_level_enforced: bool = False
    allowed_user_auth_modes: Optional[list] = None
    config: dict  # Non-sensitive connection parameters
    # member_mapped per-user auth: {credential_field: member_attribute_key}
    member_bindings: Optional[Dict[str, str]] = None
    last_synced_at: Optional[str] = None
    organization_id: str
    table_count: int = 0
    tool_count: int = 0
    # BOW-managed custom tables on this connection (materialized relations).
    custom_queries_count: int = 0
    # Whether this connection can host custom tables at all — accelerable
    # connector type AND shared (system) credentials.
    custom_queries_supported: bool = False
    agent_count: int = 0
    agent_names: List[str] = []  # Names of linked agents (for delete confirmation)
    # Of those, the connectors deleting this connection deletes too (a
    # connector whose only connection it is); every other one is kept.
    connectors_deleted_with_it: List[str] = []
    has_credentials: bool = False  # Whether system credentials are set
    management_auth: str = "system"  # system | user, independent of query identity
    last_connection_status: Optional[str] = None
    last_connection_checked_at: Optional[str] = None
    # Non-secret credential fields, safe to send back so the edit form can
    # pre-fill them (OAuth endpoints, client_id, scopes, api_key header). Secrets
    # (client_secret, token, api_key, password) are NEVER included.
    credentials_meta: Optional[dict] = None
    # Scheduled auto-reindex config (enterprise `scheduled_reindex` feature).
    auto_reindex_enabled: bool = True
    reindex_interval_hours: Optional[int] = None  # NULL -> default cadence
    reindex_schedule_mode: str = "interval"  # "interval" | "time"
    reindex_interval_minutes: Optional[int] = None  # NULL -> default cadence
    reindex_at_time: Optional[str] = None  # "HH:MM" when mode == "time"
    next_retry_at: Optional[str] = None
    last_reindex_error: Optional[str] = None
    # Per-connection request rate limit (enterprise `connection_rate_limit`).
    rate_limit_enabled: bool = False
    rate_limit_per_minute: Optional[int] = None
    rate_limit_per_hour: Optional[int] = None
    rate_limit_per_day: Optional[int] = None
    # Per-connection on/off switch for down/restored alert emails, gated under
    # the org toggle (effective = org AND this). Default True.
    alert_emails_enabled: bool = True
    # The org-wide master toggle the per-connection switch sits under, so the
    # connection panel can show it without needing manage_settings.
    org_alert_emails_enabled: bool = True
    # Per-connection query limits (null = inherits the org default, shown
    # alongside so the form can say what "default" currently means).
    query_timeout_seconds: Optional[int] = None
    max_concurrent_queries: Optional[int] = None
    default_query_timeout_seconds: Optional[int] = None
    default_max_concurrent_queries: Optional[int] = None
    # Registry data_shape (tables | files | objects | tools).
    data_shape: str = "tables"
    # Where its catalog lives, sign-in method included (shared | per_user | none).
    catalog_ownership: Optional[str] = None
    catalog_nouns: Optional[List[str]] = None

    class Config:
        from_attributes = True


class ConnectionTableSchema(BaseModel):
    """Schema for connection table info."""
    id: str
    name: str
    column_count: int = 0
    # Whether GET /connections/{id}/tables/{table_id}/preview can serve this
    # table. Only meaningful to connection managers — nobody else may call it.
    preview_supported: bool = False

    class Config:
        from_attributes = True


class ConnectionTablePreviewSchema(BaseModel):
    """Sample rows from one introspected table."""
    table_id: str
    table_name: str
    # What `sql` is written in: "sql", "dax" (Power BI) or "hogql" (PostHog).
    language: str = "sql"
    # The query for these rows, its row bound written in the source's syntax.
    sql: str
    # The same query without the bound — the starting point for a custom table.
    base_sql: str
    # "query" when `sql` ran; "storage" when the rows were read straight from
    # table storage instead (BigQuery, where that read is free).
    sampled_from: str = "query"
    columns: List[dict] = []
    rows: List[List[Any]] = []
    row_limit: int
    truncated: bool = False
    # Row count recorded at indexing time, when the source reported one.
    total_rows: Optional[int] = None


class ConnectionTablePreviewSqlSchema(BaseModel):
    """The preview query for a table, built from the catalog without running it.

    Lets the preview modal show *what would run* when it opens, so the source is
    only queried once the manager presses Run — no automatic hit on open.
    """
    table_id: str
    table_name: str
    language: str = "sql"
    sql: str
    base_sql: str
    row_limit: int


class ConnectionTestOverride(BaseModel):
    """Optional overrides when testing a connection with new (unsaved) values."""
    config: Optional[dict] = None
    credentials: Optional[dict] = None
    # A connection that signs each member in by their own email: the email
    # this one test signs in as, instead of the caller's. Never stored.
    test_as_email: Optional[str] = None


class ConnectionToolTestRequest(BaseModel):
    """Test a single tool (endpoint) with sample arguments — the per-tool
    "Test" button in the Custom API authoring modal. `connection_id` lets an
    edit-mode form reuse the saved credentials without retyping them; any
    provided config/credentials override the stored values."""
    type: str
    config: dict = {}
    credentials: dict = {}
    tool_name: str
    arguments: dict = {}
    connection_id: Optional[str] = None


class ConnectionToolTestResult(BaseModel):
    success: bool
    error: Optional[str] = None
    content_type: Optional[str] = None
    data_preview: str = ""
    truncated: bool = False


class ConnectionTestResult(BaseModel):
    """Schema for connection test results."""
    success: bool
    message: str
    connectivity: bool = False
    schema_access: bool = False
    table_count: int = 0
    # Optional richer info; older consumers ignore these.
    timings: Optional[Dict[str, float]] = None
    details: Optional[Dict[str, Any]] = None
    # The source answered and refused to sign in the one member who ran the
    # test (a connection that signs each member in by their own identity).
    member_refused: bool = False
    # Healthy, with something the admin should read: a custom API answered,
    # but not with an OK status at its base URL (see `message`).
    warning: bool = False


class ConnectionIndexingProgress(BaseModel):
    """Lightweight payload inlined into the connection payload and returned
    from the indexing polling endpoint.
    """
    id: str
    status: str  # pending | running | completed | failed | cancelled
    # "org" for the shared-catalog run, "user" for the caller's own per-user
    # catalog sync (OneDrive / personal Drive after they sign in).
    scope: str = "org"
    phase: Optional[str] = None
    current_item: Optional[str] = None
    progress_done: int = 0
    progress_total: int = 0
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    # When the source last reported progress — lets the UI tell a slow run
    # from a stuck one, which elapsed time alone cannot.
    last_activity_at: Optional[str] = None
    error: Optional[str] = None
    stats: Optional[Dict[str, Any]] = None
    events: Optional[List[Dict[str, Any]]] = None

    class Config:
        from_attributes = True


class ConnectionIndexingRunUser(BaseModel):
    id: str
    name: Optional[str] = None


class ConnectionIndexingRun(BaseModel):
    """One row of a connection's indexing run history (the "Indexing" tab).

    The list carries no log: `events` and `stats` are filled only when a single
    run is read.
    """
    id: str
    status: str  # pending | running | completed | failed | cancelled
    # "org" for the shared catalog, "user" for one person's own catalog.
    scope: str = "org"
    # Whose catalog a "user" run indexed.
    scope_user: Optional[ConnectionIndexingRunUser] = None
    # Why the run exists: manual | schedule | created | edited | sign_in.
    # None for runs recorded before triggers were tracked.
    trigger: Optional[str] = None
    triggered_by: Optional[ConnectionIndexingRunUser] = None
    created_at: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    last_activity_at: Optional[str] = None
    duration_s: Optional[float] = None
    phase: Optional[str] = None
    progress_done: int = 0
    progress_total: int = 0
    error: Optional[str] = None
    # What the run indexed, when it finished: a count and the source's own
    # noun for it (tables, files, tools…).
    item_count: Optional[int] = None
    item_noun: Optional[str] = None
    item_noun_plural: Optional[str] = None
    # Parts of the catalog the run could not read and left as they were.
    skipped_count: int = 0
    # > 1 when the run continued an interrupted one.
    attempt: int = 1
    stats: Optional[Dict[str, Any]] = None
    events: Optional[List[Dict[str, Any]]] = None


class ConnectionIndexingRunList(BaseModel):
    runs: List[ConnectionIndexingRun]
    total: int
    limit: int
    offset: int


class ConnectionIndexingSchema(ConnectionIndexingProgress):
    """Full indexing row (same shape today; kept separate for future expansion)."""
    connection_id: str
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
