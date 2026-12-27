from app.data_sources.client_parameters import merge_client_credentials, filter_client_parameters
from sqlalchemy import Column, String, Boolean, JSON, DateTime, Text, Integer, ForeignKey, UniqueConstraint, true
from sqlalchemy.orm import relationship
from app.models.base import BaseSchema
from cryptography.fernet import Fernet
from app.settings.config import settings
import json

# Per-connection runtime query limits stored in `config` but read by the
# code-execution wrapper (stashed onto the client), never passed to a client
# constructor.
RUNTIME_CONFIG_KEYS = frozenset({"query_timeout_seconds", "max_concurrent_queries"})


class Connection(BaseSchema):
    """
    Represents a database connection with credentials and configuration.
    A Connection can be associated with multiple DataSources (Domains) via M:N relationship.
    """
    __tablename__ = "connections"
    __table_args__ = (
        UniqueConstraint('organization_id', 'name', name='uq_connections_org_name'),
    )

    name = Column(String, nullable=False)
    # Names this connection used to have (app/models/former_names.py).
    previous_names = Column(JSON, nullable=True)
    type = Column(String, nullable=False)  # e.g., 'snowflake', 'postgres', 'bigquery'
    config = Column(JSON, nullable=False)  # Non-secret connection parameters
    credentials = Column(Text, nullable=True)  # Encrypted credentials
    
    company_policy = Column(JSON(none_as_null=True), nullable=True)  # authoring draft
    active_company_policy = Column(JSON(none_as_null=True), nullable=True)

    is_active = Column(Boolean, nullable=False, default=True)
    last_synced_at = Column(DateTime, nullable=True)
    
    # Connection test cache - stores last test result to avoid repeated slow tests
    last_connection_status = Column(String, nullable=True)  # "success", "not_connected", "offline"
    last_connection_checked_at = Column(DateTime, nullable=True)
    # Health-probe failures in a row. A shared connection is deactivated only
    # when this reaches the threshold (see ConnectionService.test_connection),
    # so one slow probe does not hide its tables from every agent.
    consecutive_test_failures = Column(Integer, nullable=False, default=0, server_default="0")
    # When the health probes last deactivated this connection (UTC). Set on the
    # probe that crosses the failure threshold, cleared on the first success,
    # so it reads "unreachable since" for as long as the outage lasts. NULL =
    # reachable, or flagged before this column existed.
    unreachable_since = Column(DateTime, nullable=True, default=None)
    # When the last "connection is down" alert email went out for this shared
    # connection. The in-app inbox row always fires on the down transition
    # (deduped by group_key); the email is additionally throttled to at most
    # one per cooldown window (BOW_CONN_DOWN_ALERT_COOLDOWN_MINUTES, default 60)
    # so a flapping connection cannot spam admins. NULL = never alerted.
    last_down_alert_at = Column(DateTime, nullable=True, default=None)
    # Per-connection on/off switch for the down/restored alert EMAIL, gated UNDER
    # the org-wide toggle (OrganizationSettings.config["connection_alerts_email"]):
    # the effective send = org toggle AND this switch. When the org toggle is off,
    # nothing sends and this switch is disabled in the UI (you can't opt a single
    # connection back in). Default True = send when the org toggle is on.
    # The in-app inbox notification is unaffected — it is always delivered.
    alert_emails_enabled = Column(Boolean, nullable=False, default=True, server_default=true())
    # The health state last ANNOUNCED for this shared connection, so alerts
    # follow what admins were told rather than the probe that flipped
    # ``is_active``: NULL = nothing outstanding, "down" = a down alert went out
    # (inbox only), "down_emailed" = a down alert went out with an email. A
    # manual "Test connection" can flip ``is_active`` but never announces, so
    # the next automated probe still owes (and sends) the alert. A recovery
    # emails only when the outage's down alert was emailed.
    health_alert_state = Column(String(16), nullable=True, default=None)
    # The indexing outcome last ANNOUNCED for this shared connection's org-wide
    # catalog: NULL = nothing outstanding, "failed" = a failed-indexing alert
    # went out (inbox only), "failed_emailed" = it went out with an email. One
    # alert per run of failures; the next successful run announces the recovery
    # (by email only when the failure was emailed). See connection_alerts.
    indexing_alert_state = Column(String(16), nullable=True, default=None)

    # Authentication policy
    auth_policy = Column(String, nullable=False, default="system_only")  # system_only, user_required
    allowed_user_auth_modes = Column(JSON, nullable=True, default=None)
    # What Monitoring shows other people about runs that used this connection:
    # "full" (everything) or "metadata" (who/when/status/tools/cost only; the
    # prompt, answer, tool arguments and results stay with the person who ran
    # it). Stamped on the run when it executes (agent_executions.content_private),
    # so changing it later never re-exposes or re-hides past runs.
    # See app/services/private_content.py.
    monitoring_level = Column(String(16), nullable=False, default="full", server_default="full")
    # "member_mapped" per-user auth: {credential_field: member_attribute_key}.
    # Each bound field takes the member's admin-set attribute at query time
    # instead of the value saved on the connection (e.g. Qlik user_id ->
    # qlik_user_id). Fields a type allows are flagged ui:memberBindable in its
    # credentials schema. See services/member_identity.py.
    member_bindings = Column(JSON, nullable=True, default=None)

    # Scheduled schema auto-reload (enterprise feature `scheduled_reindex`).
    # A background sweeper periodically re-indexes the shared catalog so tables
    # stay fresh without a manual reindex. Per-connection so admins can tune
    # cadence (or disable) per source. NULL interval falls back to the default.
    auto_reindex_enabled = Column(Boolean, nullable=False, default=True)
    reindex_interval_hours = Column(Integer, nullable=True, default=None)

    # The schedule is EITHER a recurring interval OR a fixed time-of-day:
    #   * mode == "interval": fire every `reindex_interval_minutes` (1m floor).
    #   * mode == "time":     fire once a day at `reindex_at_time` ("HH:MM"),
    #                         interpreted in the org's timezone (UTC fallback).
    # `reindex_interval_minutes` supersedes the legacy `reindex_interval_hours`
    # (kept for back-compat / backfill); minutes is the source of truth.
    reindex_schedule_mode = Column(String, nullable=False, default="interval")  # interval | time
    reindex_interval_minutes = Column(Integer, nullable=True, default=None)
    reindex_at_time = Column(String, nullable=True, default=None)  # "HH:MM" (24h)
    # Failure backoff / "wait for next attempt" state for the sweeper. On a
    # failed (or skipped) background reindex we set next_retry_at so we don't
    # hammer the source every tick — user_required catalogs heal on user login
    # in the meantime. Cleared on a successful index.
    next_retry_at = Column(DateTime, nullable=True, default=None)
    last_reindex_error = Column(Text, nullable=True, default=None)

    # Per-connection request rate limit (enterprise `connection_rate_limit`).
    # Hard-blocks agent data queries against this connection once a fixed
    # per-window threshold is crossed. The limit is scoped to the connection
    # *globally* — all users share one budget. Fixed windows (minute / hour /
    # day) are counted in Postgres via ConnectionRateLimitCounter (there is no
    # shared cache in the stack, so counters must live in the DB). A NULL or 0
    # on a window means "no limit for that window"; when `rate_limit_enabled`
    # is False the whole feature is off regardless of the per-window values.
    rate_limit_enabled = Column(Boolean, nullable=False, default=False)
    rate_limit_per_minute = Column(Integer, nullable=True, default=None)
    rate_limit_per_hour = Column(Integer, nullable=True, default=None)
    rate_limit_per_day = Column(Integer, nullable=True, default=None)

    # Ordered widest-to-narrowest window granularities and their span in
    # seconds. Used by the rate-limit service to truncate "now" into a bucket.
    RATE_LIMIT_WINDOWS = (("minute", 60), ("hour", 3600), ("day", 86400))

    @property
    def rate_limit_windows(self) -> dict:
        """Active {window: limit} pairs — only enabled, positive windows.

        Empty when the feature is disabled or no positive per-window cap is
        set, in which case the rate limiter is a no-op for this connection.
        """
        if not self.rate_limit_enabled:
            return {}
        configured = {
            "minute": self.rate_limit_per_minute,
            "hour": self.rate_limit_per_hour,
            "day": self.rate_limit_per_day,
        }
        return {w: int(v) for w, v in configured.items() if v is not None and int(v) > 0}

    # Default cadence when no interval is configured (every 12 hours).
    DEFAULT_REINDEX_INTERVAL_HOURS = 12
    DEFAULT_REINDEX_INTERVAL_MINUTES = 12 * 60
    # Hard floor on interval cadence — guards against runaway tight loops.
    MIN_REINDEX_INTERVAL_MINUTES = 1

    @property
    def effective_reindex_interval_minutes(self) -> int:
        """Resolved interval cadence in minutes — the per-connection override or
        the default, with a hard floor. Prefers the minutes column; falls back
        to the legacy hours column for rows written before the minutes split."""
        val = self.reindex_interval_minutes
        if val is None or val <= 0:
            legacy = self.reindex_interval_hours
            if legacy and legacy > 0:
                val = legacy * 60
            else:
                val = self.DEFAULT_REINDEX_INTERVAL_MINUTES
        return max(self.MIN_REINDEX_INTERVAL_MINUTES, val)

    @property
    def effective_reindex_interval_hours(self) -> int:
        """Back-compat shim — resolved cadence in (rounded-up) hours."""
        minutes = self.effective_reindex_interval_minutes
        return max(1, (minutes + 59) // 60)

    # Organization ownership
    organization_id = Column(String(36), ForeignKey('organizations.id'), nullable=False)
    organization = relationship("Organization", back_populates="connections")
    
    # Relationships
    connection_tables = relationship(
        "ConnectionTable",
        back_populates="connection",
        cascade="all, delete-orphan",
        passive_deletes=False,
    )
    
    # M:N relationship to DataSource (Domain)
    data_sources = relationship(
        "DataSource",
        secondary="domain_connection",
        back_populates="connections",
        lazy="selectin"
    )
    
    # User-level credentials for this connection
    user_credentials = relationship(
        "UserConnectionCredentials",
        back_populates="connection",
        cascade="all, delete-orphan"
    )
    
    # User-level table overlays
    user_tables = relationship(
        "UserConnectionTable",
        back_populates="connection",
        cascade="all, delete-orphan"
    )

    # MCP/API tool discovery
    connection_tools = relationship(
        "ConnectionTool",
        back_populates="connection",
        cascade="all, delete-orphan",
        passive_deletes=False,
    )

    # User-level tool overlays
    user_tools = relationship(
        "UserConnectionTool",
        back_populates="connection",
        cascade="all, delete-orphan",
    )

    # Background schema ingestion history (one row per refresh attempt)
    indexings = relationship(
        "ConnectionIndexing",
        back_populates="connection",
        cascade="all, delete-orphan",
        order_by="ConnectionIndexing.created_at.desc()",
    )

    def get_client(self):
        """Instantiate and return the appropriate database client."""
        if self.active_company_policy is not None:
            raise ValueError("A verified employee identity is required")
        try:
            from app.schemas.data_source_registry import resolve_client_class
            ClientClass = resolve_client_class(self.type)

            # Parse config if it's a string
            config = json.loads(self.config) if isinstance(self.config, str) else self.config
            credentials = self.decrypt_credentials() if self.credentials else {}
            client_params = merge_client_credentials(config, credentials)
            if self.type in ("remote_ssh", "remote_smb") and (config or {}).get("auth_type"):
                client_params["auth_type"] = config["auth_type"]
            client_params = filter_client_parameters(
                ClientClass, client_params, only={"auth_type"}
            )
            if "demo_id" in client_params:
                del client_params["demo_id"]
            # Runtime query limits read by the code-execution wrapper, not
            # constructor arguments — splatting them would break every client
            # whose __init__ does not take them.
            for runtime_key in RUNTIME_CONFIG_KEYS:
                client_params.pop(runtime_key, None)
            
            import logging
            logger = logging.getLogger(__name__)
            logger.info(f"Client params for {self.type}")

            from app.core.egress import check_connection_params
            check_connection_params(self.type, client_params)
            return ClientClass(**client_params)
        except (ImportError, AttributeError) as e:
            raise ValueError(f"Unable to load data source client for {self.type}: {str(e)}")

    def get_credentials(self):
        """Get decrypted credentials based on auth policy."""
        if self.auth_policy == "system_only":
            return self.decrypt_credentials()
        elif self.auth_policy == "user_required":
            return None
        else:
            raise ValueError(f"Invalid auth policy: {self.auth_policy}")

    def encrypt_credentials(self, credentials: dict):
        """Encrypt credentials before storing."""
        fernet = Fernet(settings.bow_config.encryption_key)
        self.credentials = fernet.encrypt(json.dumps(credentials).encode()).decode()

    def decrypt_credentials(self) -> dict:
        """Decrypt stored credentials."""
        if not self.credentials:
            return {}
        fernet = Fernet(settings.bow_config.encryption_key)
        return json.loads(fernet.decrypt(self.credentials.encode()).decode())



from app.models.former_names import track_former_names  # noqa: E402

track_former_names(Connection)
