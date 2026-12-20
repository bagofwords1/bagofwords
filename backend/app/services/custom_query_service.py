"""Custom tables — admin-authored SQL materialized to encrypted local artifacts.

Ownership note: a custom table is a **connection-level** object even though the
UI lets you create one from an agent's tables page. The artifact is one physical
file shared by every agent that activates it — if it were per-agent, N agents
would extract the same data N times on N schedules, multiplying exactly the
source load the feature exists to remove.

Gated on `manage_connection` (same class of action as reindex) and on
`auth_policy == 'system_only'`: with per-user credentials, one shared copy would
collapse every user's row visibility into whoever ran the refresh. RLS lands in
phase 2 and is what will unlock `user_required`.
"""

import asyncio
import logging
import os
import re
import socket
import threading
import time
from contextlib import suppress
from datetime import datetime, timedelta
from typing import Optional

from apscheduler.jobstores.base import JobLookupError
from fastapi import HTTPException
from sqlalchemy import select, func, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.scheduler import scheduler
from app.core.telemetry import telemetry
from app.data_sources.fast import artifacts, extractor, incremental, loader, rls
from app.data_sources.fast import column_metadata, lineage
from app.data_sources.fast import events as table_events
from app.data_sources.fast import limits as fast_limits
from app.ee.license import has_feature
from app.data_sources.fast.fast_client import FastQueryClient, FastRelation
from app.models.connection import Connection
from app.models.connection_table import KIND_BOW, KIND_TABLE, ConnectionTable
from app.models.custom_table_run import MODE_FULL as RUN_MODE_FULL
from app.models.custom_table_run import MODE_INCREMENTAL as RUN_MODE_INCREMENTAL
from app.models.custom_table_run import (
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_PARTIAL,
    STATUS_SUCCESS,
    TRIGGER_CREATE,
    TRIGGER_DEFINITION,
    TRIGGER_MANUAL,
    TRIGGER_RESUME,
    TRIGGER_SCHEDULE,
)
from app.services import custom_table_runs as runs
from app.models.datasource_table import DataSourceTable
from app.models.user import User

logger = logging.getLogger(__name__)

# How a custom table refreshes. 'interval' and 'time' are the original two
# (every N minutes / daily at HH:MM); 'cron' is any 5-field cron in the
# organization's timezone (what the schedule picker writes: every N minutes or
# hours, daily, weekdays, chosen weekdays, monthly); 'none' loads the table
# once and leaves it until someone presses "Refresh now".
SCHEDULE_INTERVAL = "interval"
SCHEDULE_TIME = "time"
SCHEDULE_CRON = "cron"
SCHEDULE_NONE = "none"
SCHEDULE_MODES = (SCHEDULE_INTERVAL, SCHEDULE_TIME, SCHEDULE_CRON, SCHEDULE_NONE)

# Connector types where acceleration is offered. Everything else simply does not
# show the option — extraction is `execute_query`-shaped, so adding a type is
# dialect + streaming verification rather than a new interface.
#
# The split is deliberately visible. Every type here has an extraction source
# (`fast/sources.py`) and is unit-tested; only the first group has been run
# against a live server end to end.
#
# The unverified types are why this still ships behind `enable_custom_queries`.
# Fabric speaks T-SQL through an Entra token, so it borrows the SQL Server
# dialect without ever having proven that Fabric's SQL analytics endpoint
# supports SHOWPLAN_XML or permits KILL — and its SQL port is unreachable from
# the build environment, so that cannot be checked here. Sybase SQL Anywhere
# has a native pyodbc extraction source (fast/sybase_source.py) whose
# GRAPHICAL_PLAN estimator and SQLCancel-over-FreeTDS early-stop are untested
# against a live engine — no SQL Anywhere instance was reachable either.
#
# SQL Server and Oracle graduated once they were run against real engines
# (SQL Server 2022 and Oracle Free 23ai in Docker). That run was worth doing:
# SHOWPLAN_XML and EXPLAIN PLAN both worked first time, but SQL Server
# cancellation did not — KILL is rejected inside SQLAlchemy's implicit
# transaction, so every cancel had been failing silently. A fake could not have
# caught it.
#
# PostHog graduated the same way, and the live run rewrote its design. Against
# a real project the query API rejected OFFSET outright for personal API keys —
# the only credential this connector has — so the paging loop it was built with
# could not have worked at all, and the 50,000-row response ceiling truncates
# without a word. Extraction is windowed and count-verified instead
# (fast/posthog_source.py); 181,086 events materialized in 13 requests, matching
# the project's own count and per-event totals exactly.
#
# PostHog is also the connector this feature helps most. Every agent query today
# spends a rate-limited API call to return at most a few hundred rows;
# accelerated, an admin's HogQL query is materialized once per schedule and the
# agent gets unrestricted local SQL over the result.
#
# Power BI is the third connector with a native source (fast/powerbi_source.py),
# and the one where the design came entirely from a live tenant: the
# executeQueries endpoint truncates at 100,000 rows or 1,000,000 values with
# HTTP 200 and no flag, and DAX's WINDOW refuses to page a base table ("may have
# duplicate rows"), so extraction windows over a numeric or date column and is
# verified against COUNTROWS. A custom table there is a DAX query, and the
# semantic model it targets is resolved from the tables it references (or
# pinned explicitly); agents then get plain SQL over the local copy instead of
# writing DAX against a rate-limited API.
#
# ClickHouse has a native source (fast/clickhouse_source.py) and was verified
# against a live 24.8 server holding 20M rows. The run found two things a fake
# would not have: an abandoned Arrow stream keeps the client's HTTP session
# locked, and Arrow carries Enum columns as bare integer codes.
#
# Analysis Services (fast/analysis_services_source.py) and SAP BusinessObjects
# (fast/businessobjects_source.py) have native sources too, tested against
# fake endpoints only; neither has been run against a live server. They are
# offered acceleration as queryable connectors (`is_accelerable_type`) and are
# deliberately in neither set below.
#
# Priority ERP (fast/priority_erp_source.py) is the same: a native source
# (one form paged with $top/$skip, checked against $count where the server
# answers it), designed from Priority's public REST documentation and tested
# against a fake endpoint only. Not run against a live server, so in neither
# set.
#
# Starburst (Galaxy and Enterprise) and Trino share one client and get the
# Snowflake / SQL Server treatment: SQLAlchemy extraction bounded with LIMIT, a
# pre-flight estimate from `EXPLAIN (TYPE IO, FORMAT JSON)` (result rows and
# size plus the bytes each table read costs), and Stop cancelling the query on
# the coordinator through the driver cursor the client parks on the
# connection. Tested against fakes only — no cluster was reachable — so they
# sit with the unverified types until a run against a live one.
VERIFIED_TYPES = {"postgresql", "mariadb", "mysql", "sqlite", "snowflake",
                  "bigquery", "mssql", "oracledb", "posthog", "powerbi",
                  "clickhouse"}
UNVERIFIED_TYPES = {"ms_fabric", "sybase", "starburst", "trino"}
# Connectors whose query is a JSON request with a time window rather than SQL
# (fast/sources.py RequestSource). A client opts in by declaring
# INCREMENTAL_WINDOW. Aria Operations was run against the repo's mock Suite
# API (tools/aria_operations), not a live appliance.
#
# Kept apart from ACCELERABLE_TYPES on purpose: that list promises things only
# a query language can give — a cost estimate before running, a table preview
# to start a custom table from — and code and tests rely on that promise.
REQUEST_TYPES = {"aria_operations"}
ACCELERABLE_TYPES = VERIFIED_TYPES | UNVERIFIED_TYPES


def supports_incremental(conn_type) -> bool:
    """Every cacheable connector can refresh incrementally. Whether it can
    also *filter at the source* is the client's to say
    (`incremental.filters_at_source`); one that cannot still keeps its table
    current the same way, it just runs its whole query to do so."""
    return is_accelerable_type(conn_type)


_QUERYABLE: dict = {}


def _is_queryable(kind: str) -> bool:
    """Whether a connection type's client can run a query at all."""
    if kind not in _QUERYABLE:
        try:
            from app.data_sources.clients.base import Capability
            from app.schemas.data_source_registry import REGISTRY, resolve_client_class

            key = next((k for k in REGISTRY if k.lower() == kind), None)
            cls = resolve_client_class(key) if key else None
            _QUERYABLE[kind] = bool(
                cls is not None
                and Capability.QUERY in (getattr(cls, "capabilities", None) or ())
                and callable(getattr(cls, "execute_query", None))
            )
        except Exception:
            _QUERYABLE[kind] = False
    return _QUERYABLE[kind]


def is_accelerable_type(conn_type) -> bool:
    """Whether a stored `Connection.type` is offered acceleration.

    Any connector that can run a query: the ones in ACCELERABLE_TYPES through
    a source built for them, the rest through the connector's own
    `execute_query` (fast/sources.py QuerySource).

    Case-insensitive because the registry is not: SQL Server is registered as
    "MSSQL" — the registry's one uppercase key — so a literal membership test
    against these lowercase sets silently excluded every SQL Server connection.
    """
    kind = (conn_type or "").lower()
    if _is_unchecked(kind):
        # The query checks neither check nor exempt its statements.
        return False
    return kind in ACCELERABLE_TYPES or kind in REQUEST_TYPES or _is_queryable(kind)


_UNCHECKED: dict = {}
# How long a failed client lookup is remembered before it is tried again.
_UNRESOLVED_RETRY_SECONDS = 60.0
_monotonic = time.monotonic
_NOT_ASKED = object()


class _UnresolvedUntil:
    """A failed client lookup in `_UNCHECKED`, and when to try it again."""

    __slots__ = ("retry_at",)

    def __init__(self, retry_at: float):
        self.retry_at = retry_at


def _is_unchecked(kind: str) -> bool:
    """Whether a connection type's client is one the query checks do not
    know (`client_profiles.classify_type` is "unknown"), or one that cannot
    be resolved (`_unchecked_reason`)."""
    return _unchecked_reason(kind) is not None


def _unchecked_reason(kind: str) -> Optional[str]:
    """"unknown" when the query checks do not know a connection type's
    client, "unresolved" when that client cannot be resolved, else None.

    An answer is kept for the life of the process. A failed lookup is kept
    only for `_UNRESOLVED_RETRY_SECONDS`: the type stays refused meanwhile
    (and is logged once per try), then the lookup runs again, so a passing
    failure does not turn custom tables off until the next restart."""
    cached = _UNCHECKED.get(kind, _NOT_ASKED)
    if isinstance(cached, _UnresolvedUntil):
        if _monotonic() < cached.retry_at:
            return "unresolved"
        cached = _NOT_ASKED
    if cached is _NOT_ASKED:
        try:
            from app.ai.code_execution.client_profiles import classify_type
            from app.schemas.data_source_registry import REGISTRY, resolve_client_class

            key = next((k for k in REGISTRY if k.lower() == kind), None)
            cls = resolve_client_class(key) if key else None
            cached = "unknown" if cls is not None and classify_type(cls) == "unknown" else None
        except Exception as e:
            _UNCHECKED[kind] = _UnresolvedUntil(_monotonic() + _UNRESOLVED_RETRY_SECONDS)
            logger.warning("custom_query.client_not_resolved error=%s", type(e).__name__)
            return "unresolved"
        _UNCHECKED[kind] = cached
    return cached

_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


def job_id_for(cq_id: str) -> str:
    return f"custom_query_{cq_id}"


# Recorded as last_refresh_error when a request is cancelled mid-extraction, so
# the error badge carries a reason and a cancelled refresh is distinguishable
# from a source failure in history. Phrased like the extractor's own abort
# messages, which are stored the same way.
CANCELLED_REFRESH_ERROR = (
    "Refresh was cancelled before it completed; the previous data is still being served."
)


def next_run_at(cq_id: str):
    """When the next scheduled refresh fires, read off the shared job store.

    Module-level so callers that only need this one fact — the agent's schema
    context, for instance — do not have to construct the service (which builds a
    ConnectionService) to ask.

    APScheduler's store is the application database, not process memory, so this
    is the same answer in every worker and replica. That matters: it is what the
    settings UI shows, and the agent quoting a different number than the screen
    the admin is looking at would be worse than quoting none.
    """
    try:
        job = scheduler.get_job(job_id_for(cq_id))
        return getattr(job, "next_run_time", None) if job else None
    except Exception:
        return None


# How long one run keeps loading windows before it pauses and hands the rest
# to the next run. None: the run's own refresh timeout (`_Run.max_seconds`).
# Each window still has that same ceiling.
LOAD_RUN_BUDGET_SECONDS: Optional[float] = None
# Runs in a row a load may fail before it is abandoned: restarted from scratch
# for a first load, or — when a table is already being served — set aside so
# incremental refreshes carry on while the rebuild waits for another day.
MAX_LOAD_FAILURES = 3
FULL_REFRESH_RETRY_AFTER = timedelta(days=1)
# A load whose part file is on another host is left to that host for this
# long after its last sign of progress, then started over here.
LOAD_OWNER_GRACE = timedelta(minutes=45)


class _SourceError(Exception):
    """Something the source (or reading from it) raised, to be shown to the
    admin as the refresh's error."""


# Raised by our own code with a message already written for the admin, or a
# signal the orchestration acts on: never re-wrapped as a source error.
_PASS_THROUGH = (extractor.ExtractionRefused, extractor.ExtractionAborted,
                 incremental.IncrementalConfigError, loader.SchemaChanged)


def _parse_iso(value) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def _comparable(a, b) -> bool:
    try:
        a < b  # noqa: B015
        return True
    except TypeError:
        return False


def single_query_of(result_json, connection_id: str) -> Optional[str]:
    """The one query a tool result ran against `connection_id`, or None.

    None unless the result is exactly one captured statement, as text, that
    this connection answered without error and without going through a cached
    table. Each exclusion is a result with no single definition worth keeping:
    several queries (which one?), a structured request (not editable as a
    query), another connection's query, a failed one, one that already read a
    cached copy, or a parameterized one (the captured text is one viewer's
    values, and a card that was re-run with others shows different rows).
    """
    from app.services.client_keys import FAST_SUFFIX

    result = result_json if isinstance(result_json, dict) else {}
    if result.get("parameters"):
        return None
    queries, timings = result.get("executed_queries"), result.get("query_timings")
    if not isinstance(queries, list) or not isinstance(timings, list):
        return None
    if len(queries) != 1 or len(timings) != 1:
        return None
    query = queries[0]
    timing = timings[0] if isinstance(timings[0], dict) else {}
    if not isinstance(query, str) or not query.strip() or timing.get("error"):
        return None
    if str(timing.get("connection_id") or "") != str(connection_id):
        return None
    if str(timing.get("client_key") or "").endswith(FAST_SUFFIX):
        return None
    return query.strip()


# How often a one-shot load writes its row count to its run row. Frequent
# enough to read as live, rare enough to be noise next to the load itself.
PROGRESS_INTERVAL_SECONDS = 1.0
# A line in the run's log every this many rows of a load.
ROWS_PER_LOG_LINE = 1_000_000
# How long past its own limit a unit of work is given to notice and stop
# before the run asks the source to cancel the query.
LIMIT_GRACE_SECONDS = 15.0
# How long a thread told to stop may take before its run is closed without it
# (see `_thread_end`).
SOURCE_LET_GO_SECONDS = float(os.environ.get("BOW_CUSTOM_TABLE_LET_GO_S") or 10.0)
# No row for this long when the time limit is met: the source went silent.
SOURCE_STALLED_SECONDS = 300.0


def _limit_of(run) -> float:
    """The refresh timeout of `run` (any object; the deployment default if it has none)."""
    limit = getattr(run, "limit_seconds", None)
    return limit() if callable(limit) else extractor.DEFAULT_MAX_SECONDS


def _limit_text(seconds: float) -> str:
    """`30-minute` for whole minutes, else `90s`: the limit as the admin set it."""
    if seconds >= 60 and float(seconds).is_integer() and int(seconds) % 60 == 0:
        return f"{int(seconds) // 60}-minute"
    return f"{seconds:g}s"


class _Run:
    """One refresh in flight: what it was asked, what it found, what it did.

    Worker threads read the plain values captured by `snapshot()`; they never
    touch the ORM row.
    """

    def __init__(self, *, db, connection, cq, trigger, force_full, user_id, current_user, job=None):
        self.db, self.connection, self.cq = db, connection, cq
        self.trigger, self.force_full = trigger, force_full
        self.user_id, self.current_user = user_id, current_user
        # A run started as a job (custom_table_jobs) already has its row:
        # `{"run_id", "attempt", "retry"}`. Without one this is a direct call
        # and the row is written when work starts.
        self.job: Optional[dict] = job
        self.run_id: Optional[str] = (job or {}).get("run_id") or loader.new_run_id()
        self.attempt = int((job or {}).get("attempt") or 1)
        self.row_ready = job is not None
        self.abort = threading.Event()
        # Where the run is (custom_table_jobs.PHASE_LABELS), the thread doing
        # its blocking work, and when the source last gave it anything.
        self.phase: Optional[str] = "queued" if job else None
        self.thread_ident: Optional[int] = None
        self.activity = 0
        self.timed_out = False
        self.first_rows_noted = False
        self.last_rows_at = None            # time.monotonic() of the last batch
        # When the current unit of work sent its query: the time limit runs
        # from there, as the loader's own does, not from the estimate before.
        self.query_sent_at: Optional[float] = None
        self.rows_noted = 0
        self.secrets: list = []
        self.started = time.monotonic()
        self.client = None
        self.load: Optional[dict] = None
        self.rows_read = 0
        # The source's own row count for a one-shot load, once it has been
        # asked; with `rows_read` it is how far the load has got.
        self.source_rows: Optional[int] = None
        self.windows_done = 0
        self.rendered_query: Optional[str] = None
        self.window_from = None
        # Set once the swap is committed and recorded: nothing that fails
        # afterwards may rewrite the run as failed.
        self.published = False
        # Whether the row was marked "running", and whether a cancellation has
        # already been written back.
        self.started_work = False
        self.cancel_recorded = False
        self.failure_recorded = False
        self._events: list = []

    def snapshot(self) -> None:
        cq = self.cq
        self.table_id = str(cq.id)
        self.connection_id = str(self.connection.id)
        self.name = cq.name
        self.sql = cq.definition_sql or ""
        self.config = incremental.RefreshConfig.from_row(cq)
        self.state = dict(cq.refresh_state) if isinstance(cq.refresh_state, dict) else {}
        self.definition_hash = incremental.definition_hash(
            self.sql, CustomQueryService.target_of(cq), self.config)
        self.previous_path = cq.artifact_path
        self.previous_key = None
        if cq.artifact_path and cq.artifact_key_enc:
            with suppress(Exception):
                self.previous_key = artifacts.decrypt_key(cq.artifact_key_enc)
        self.previous_rows = cq.no_rows if cq.artifact_path else None
        # The organization's limits, attached to the client when it was
        # prepared; every unit of work below reads them from here.
        self.limits = fast_limits.of(self.client)
        # How long one unit of work may run: the table's own timeout, else the
        # organization's, else the deployment default. Read once per run so an
        # edit mid-refresh applies from the next one.
        self.max_seconds = fast_limits.refresh_seconds(
            self.limits, self.config.max_refresh_minutes, extractor.DEFAULT_MAX_SECONDS)
        # We write the window predicate ourselves unless the admin placed it
        # (placeholders) or the source takes it as request fields.
        self.at_source = incremental.filters_at_source(self.client, self.sql)
        from app.data_sources.fast.sources import QuerySource, source_for

        # Read through the connector's plain `execute_query`: no source built
        # for it, so whatever row limit that call applies, applies here.
        self.generic = isinstance(source_for(self.client), QuerySource)
        self.wrapped = (
            self.config.incremental
            and self.at_source
            and not incremental.uses_placeholders(self.sql)
            and incremental.json_window_of(self.client) is None
        )
        checkpoint = incremental.decode(self.state.get("checkpoint"))
        self.cursor_kind = self.config.cursor_kind or incremental.kind_of(checkpoint)

    def note(self, message: str, level: str = "info") -> None:
        self._events.append(runs.event(message, level))

    def enter(self, phase: str, message: Optional[str] = None) -> None:
        """Move to `phase`, with a line in the log when it is worth one."""
        self.phase = phase
        self.activity += 1
        if phase == "querying" and self.query_sent_at is None:
            self.query_sent_at = time.monotonic()
        if message:
            self.note(message)

    def on_rows(self, total: int) -> None:
        """Called by the loader (worker thread) as batches arrive."""
        self.activity += 1
        self.last_rows_at = time.monotonic()
        self.phase = "loading"
        if not self.first_rows_noted:
            self.first_rows_noted = True
            self.note("First rows received from the source.")
        if total - self.rows_noted >= ROWS_PER_LOG_LINE:
            self.rows_noted = total - total % ROWS_PER_LOG_LINE
            self.note(f"Loaded {total:,} rows so far.")

    def take_events(self) -> list:
        events, self._events = self._events, []
        return events

    def chunk_log(self) -> Optional[list]:
        if not self.load:
            return None
        return [
            {"lo": w.get("lo"), "hi": w.get("hi"), "rows": w.get("rows"), "status": w.get("status")}
            for w in self.load.get("windows") or []
        ]

    def limit_seconds(self) -> float:
        """This run's refresh timeout; the deployment default before `snapshot`."""
        return getattr(self, "max_seconds", None) or extractor.DEFAULT_MAX_SECONDS

    def over_budget(self) -> bool:
        budget = LOAD_RUN_BUDGET_SECONDS if LOAD_RUN_BUDGET_SECONDS is not None else self.limit_seconds()
        return time.monotonic() - self.started > budget

    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)


class CustomQueryService:
    def __init__(self):
        from app.services.connection_service import ConnectionService

        self.connection_service = ConnectionService()

    # -- guards ------------------------------------------------------------

    @staticmethod
    async def ensure_enabled(db: AsyncSession, organization) -> None:
        """Beta gate. Off by default — an org opts in from settings."""
        try:
            settings_obj = await organization.get_settings(db)
            cfg = settings_obj.get_config("enable_custom_queries") if settings_obj else None
            on = bool(getattr(cfg, "value", False))
        except Exception:
            on = False
        if not on:
            raise HTTPException(
                status_code=403,
                detail=(
                    "Cache is turned off for this organization. "
                    "An admin can turn it on in AI settings."
                ),
            )

    @staticmethod
    def ensure_rls_licensed() -> None:
        """Enterprise gate on AUTHORING row policies — not on enforcing them.

        Query acceleration (custom tables) is a community feature; row-level
        security on top of it is enterprise. The asymmetry is deliberate:
        enabling, editing or previewing a policy requires the license, but a
        policy that is already saved keeps filtering even if the license
        lapses — an expired license must fail closed, never widen anyone's
        row visibility. Disabling a policy is likewise allowed without a
        license, so a lapsed org is not stuck with a filter it can no longer
        administer.
        """
        if not has_feature("rls"):
            raise HTTPException(
                status_code=402,
                detail=(
                    "Row-level security requires an enterprise license. "
                    "Add a license key in Settings → License (or set BOW_LICENSE_KEY)."
                ),
            )

    @staticmethod
    def ensure_cls_licensed() -> None:
        """Enterprise gate on AUTHORING column policies — not on enforcing them.

        Column-level security is the same enterprise feature family as RLS and
        shares its `rls` entitlement: both move access enforcement from the
        source's credential into BOW, and an org licensed for one is licensed
        for the other. The authoring/enforcement asymmetry is identical —
        enabling or editing a column policy needs the license; a saved policy
        keeps projecting even if the license lapses, because an expired license
        must fail closed, never widen anyone's column visibility.
        """
        if not has_feature("rls"):
            raise HTTPException(
                status_code=402,
                detail=(
                    "Column-level security requires an enterprise license. "
                    "Add a license key in Settings → License (or set BOW_LICENSE_KEY)."
                ),
            )

    @staticmethod
    async def _org_timezone(db: AsyncSession, organization) -> str:
        """IANA timezone the org schedules in, mirroring scheduled prompts.

        A "daily at 03:00" the admin set should fire at 03:00 their time, not
        the server's — the same expectation every other schedule in the product
        already meets.
        """
        try:
            settings_obj = await organization.get_settings(db)
            cfg = getattr(settings_obj, "config", None) or {}
            tz = cfg.get("timezone") if isinstance(cfg, dict) else None
            return tz or "UTC"
        except Exception:
            return "UTC"

    @staticmethod
    def ensure_accelerable(connection: Connection) -> None:
        if getattr(connection, "active_company_policy", None) is not None:
            raise HTTPException(status_code=403, detail="Materialization unavailable on a company-filtered connection")
        reason = _unchecked_reason((connection.type or "").lower())
        if reason == "unresolved":
            raise HTTPException(
                status_code=400,
                detail=(
                    f"The client for '{connection.type}' connections could not be loaded, "
                    "so custom tables are refused for them."
                ),
            )
        if reason == "unknown":
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Queries to '{connection.type}' connections are not checked yet, "
                    "so custom tables are refused for them."
                ),
            )
        if not is_accelerable_type(connection.type):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Custom tables are not available for '{connection.type}' "
                    f"connections yet."
                ),
            )
        if getattr(connection, "auth_policy", "system_only") != "system_only":
            raise HTTPException(
                status_code=400,
                detail=(
                    "Custom tables require a connection with shared (system) "
                    "credentials. On a per-user connection, one materialized copy "
                    "cannot represent each user's row visibility — row-level "
                    "security support is planned."
                ),
            )

    @staticmethod
    def ensure_definition_allowed(connection: Connection, definition_sql: str, tables: list = None) -> None:
        """A connector's own rules for what a custom table may be defined as,
        checked before a row is stored.

        Most connectors have none: the query is whatever the source accepts,
        and a bad one fails its preview. A connector that must refuse
        something the source itself would run (Priority's unbounded $expand)
        declares `check_custom_table_definition`, and it is a 400 here rather
        than a table saved with a failed first load. `tables` is the
        connection's indexed catalog (see `_catalog_rows`), for a rule that
        depends on what a name is there.
        """
        kind = (getattr(connection, "type", None) or "").lower()
        try:
            from app.schemas.data_source_registry import REGISTRY, resolve_client_class

            key = next((k for k in REGISTRY if k.lower() == kind), None)
            check = getattr(resolve_client_class(key), "check_custom_table_definition", None) if key else None
        except Exception:
            return
        if not callable(check):
            return
        try:
            check(definition_sql, tables)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))

    # -- extraction targets -------------------------------------------------
    #
    # Most sources need nothing beyond the query text: the connection IS the
    # target. Power BI is addressed per semantic model, and a DAX text only
    # names tables, so the target is either resolved from those references
    # against the connection's catalog (fast/powerbi_source.py) or pinned by
    # the admin. The pin lives in `metadata_json["target"]`, a generic slot so
    # a future per-target connector does not need a schema change.

    @staticmethod
    def target_of(cq: ConnectionTable) -> Optional[dict]:
        meta = cq.metadata_json if isinstance(cq.metadata_json, dict) else {}
        t = meta.get("target")
        return dict(t) if isinstance(t, dict) and t else None

    @staticmethod
    def _metadata_with_target(existing, target: Optional[dict]) -> dict:
        meta = dict(existing) if isinstance(existing, dict) else {}
        clean = {
            k: v for k, v in (target or {}).items()
            if k in ("datasetId", "workspaceId", "datasetName") and v not in (None, "")
        }
        if clean.get("datasetId"):
            meta["target"] = clean
        else:
            meta.pop("target", None)
        return meta

    @staticmethod
    def _metadata_with_overrides(existing, columns) -> dict:
        """`columns` is the admin's complete set of column edits (the API's
        list form); it replaces whatever was stored. None leaves it alone."""
        meta = dict(existing) if isinstance(existing, dict) else {}
        if columns is None:
            return meta
        overrides = column_metadata.clean_overrides(columns)
        if overrides:
            meta["column_overrides"] = overrides
        else:
            meta.pop("column_overrides", None)
        return meta

    @staticmethod
    def _needs_catalog(client) -> bool:
        # Clients addressed per target (a Power BI semantic model, an Analysis
        # Services catalog) resolve it from the connection's indexed catalog.
        return hasattr(client, "attach_table_metadata") and \
            getattr(client, "EXTRACTION_SOURCE", None) is not None

    async def _prepare_client(
        self, db: AsyncSession, connection: Connection, client, target: Optional[dict]
    ) -> None:
        """Hand a per-target client what it needs to address the source.

        For Power BI that is the connection's indexed catalog (so the DAX's
        table references resolve to a semantic model without a tenant crawl)
        and the admin's explicit pin, when there is one. Everything else is
        left alone.

        Every client gets the organization's limits (`fast/limits.py`). This
        is the one place a client is prepared for extraction — preview,
        create, manual, scheduled, resumed and incremental refreshes all pass
        through it — so no path can extract under the defaults by forgetting
        to look the settings up. The limits are read off the connection's own
        organization, not the caller's: a scheduled refresh has no caller.
        """
        client.extraction_limits = await self.limits_for(db, connection)
        if not self._needs_catalog(client):
            return
        client.attach_table_metadata(await self._catalog_rows(db, connection))
        client.extraction_target = dict(target) if target else None

    @staticmethod
    async def _catalog_rows(db: AsyncSession, connection: Connection) -> list:
        """The connection's indexed tables as `{"name", "metadata_json"}` rows."""
        rows = (
            await db.execute(
                select(ConnectionTable.name, ConnectionTable.metadata_json).where(
                    ConnectionTable.connection_id == str(connection.id),
                    ConnectionTable.kind == KIND_TABLE,
                    ConnectionTable.deleted_at.is_(None),
                )
            )
        ).all()
        return [{"name": name, "metadata_json": meta} for name, meta in rows]

    async def _check_definition(self, db: AsyncSession, connection: Connection, definition_sql: str) -> None:
        """`ensure_definition_allowed`, with the catalog for a connector that has rules."""
        from app.schemas.data_source_registry import REGISTRY, resolve_client_class

        kind = (connection.type or "").lower()
        key = next((k for k in REGISTRY if k.lower() == kind), None)
        try:
            declared = key and callable(getattr(resolve_client_class(key), "check_custom_table_definition", None))
        except Exception:
            declared = False
        if declared:
            self.ensure_definition_allowed(connection, definition_sql, await self._catalog_rows(db, connection))

    @staticmethod
    async def limits_for(db: AsyncSession, connection: Connection) -> fast_limits.FastLimits:
        """The custom-table limits of the organization that owns `connection`."""
        from app.models.organization_settings import OrganizationSettings

        row = (
            await db.execute(
                select(OrganizationSettings).where(
                    OrganizationSettings.organization_id == str(connection.organization_id)
                )
            )
        ).scalars().first()
        return fast_limits.resolve(row)

    # -- column metadata ----------------------------------------------------
    #
    # What each column means is inherited from the connection's indexed
    # catalog (fast/lineage.py, fast/column_metadata.py). Nothing here asks the
    # source anything: it reads rows indexing already stored.

    # Past this many catalog tables a definition is not matched against: a
    # definition that plausibly names thousands of tables names none we can
    # be sure of.
    LINEAGE_TABLE_LIMIT = 2000

    @staticmethod
    def overrides_of(cq: ConnectionTable) -> dict:
        """The admin's per-column edits: `{column: {description?, additive?}}`."""
        meta = cq.metadata_json if isinstance(cq.metadata_json, dict) else {}
        raw = meta.get("column_overrides")
        return dict(raw) if isinstance(raw, dict) else {}

    async def _catalog_for(self, db: AsyncSession, connection: Connection, definition: str) -> list:
        """The indexed tables `definition` could read, with their columns."""
        names = (
            await db.execute(
                select(ConnectionTable.id, ConnectionTable.name, ConnectionTable.metadata_json).where(
                    ConnectionTable.connection_id == str(connection.id),
                    ConnectionTable.kind == KIND_TABLE,
                    ConnectionTable.deleted_at.is_(None),
                )
            )
        ).all()
        if lineage.family_of(connection.type) == lineage.FAMILY_DAX:
            # A measure reference does not name the table that holds it, so
            # the whole model is needed.
            wanted = [row.id for row in names]
        else:
            wanted = [row.id for row in names if lineage.mentions(definition, row.name, row.metadata_json)]
        if not wanted or len(wanted) > self.LINEAGE_TABLE_LIMIT:
            return []
        rows = (
            await db.execute(select(ConnectionTable).where(ConnectionTable.id.in_(wanted)))
        ).scalars().all()
        return [
            {"name": r.name, "columns": r.columns or [], "pks": r.pks or [], "fks": r.fks or [],
             "metadata_json": r.metadata_json}
            for r in rows
        ]

    async def describe_columns(
        self, db: AsyncSession, connection: Connection, *, definition: str, target: Optional[dict],
        columns: list, previous: Optional[list] = None, overrides: Optional[dict] = None,
    ) -> column_metadata.Enriched:
        """`columns` with what the catalog knows about each one's origin.

        Never raises: a table whose columns cannot be described is still a
        table. On failure the previous descriptions are kept as they were.
        """
        plain = [{"name": c.get("name"), "dtype": c.get("dtype")} for c in columns or [] if isinstance(c, dict)]
        try:
            tables = await self._catalog_for(db, connection, definition or "")
            found = lineage.trace(definition or "", tables, connection.type,
                                  [c["name"] for c in plain], target)
            return column_metadata.enrich(plain, found, tables, previous=previous, overrides=overrides)
        except Exception:
            logger.warning("custom_query.column_metadata_failed", exc_info=True)
            before = {str(c.get("name")).lower(): c for c in previous or [] if isinstance(c, dict)}
            kept = [{**before.get(str(c["name"]).lower(), {}), **c} for c in plain]
            return column_metadata.Enriched(columns=kept)

    @staticmethod
    def _described(cq: ConnectionTable, connection: Connection, enriched: column_metadata.Enriched,
                   metadata_json) -> dict:
        """`metadata_json` with the table-level facts of a description pass."""
        meta = dict(metadata_json) if isinstance(metadata_json, dict) else {}
        meta["generated_description"] = column_metadata.describe_table(
            enriched.columns, sources=enriched.sources, connection_name=connection.name,
            schedule=column_metadata.schedule_text(
                cq.refresh_schedule_mode, cq.refresh_interval_minutes, cq.refresh_at_time,
                getattr(cq, "refresh_cron", None)),
            aggregated=enriched.aggregated,
        )
        meta["lineage"] = {"sources": enriched.sources, "rls_sources": enriched.rls_sources,
                           "aggregated": enriched.aggregated}
        return meta

    async def redescribe(self, db: AsyncSession, connection: Connection, cq: ConnectionTable,
                         acknowledge_drift=()) -> None:
        """Describe the stored columns again without reloading any data: after
        an admin edited a column, changed the schedule, or reviewed a drift
        flag."""
        await db.refresh(cq)
        if cq.deleted_at is not None or not cq.columns:
            return
        previous = column_metadata.acknowledge_drift(cq.columns, acknowledge_drift)
        enriched = await self.describe_columns(
            db, connection, definition=cq.definition_sql or "", target=self.target_of(cq),
            columns=cq.columns, previous=previous, overrides=self.overrides_of(cq),
        )
        cq.columns = enriched.columns
        cq.metadata_json = self._described(cq, connection, enriched, cq.metadata_json)
        await db.commit()
        await db.refresh(cq)
        await self._sync_activations(db, cq)

    async def list_targets(self, db: AsyncSession, connection: Connection) -> list:
        """The semantic models a custom table on this connection can target.

        Drawn from the indexed catalog rather than a live tenant crawl: it is
        what the admin can already see on the tables page, and it costs no
        rate-limited request. Empty for every connector that is not addressed
        per target.
        """
        if (connection.type or "").lower() != "powerbi":
            return []
        rows = (
            await db.execute(
                select(ConnectionTable.name, ConnectionTable.metadata_json).where(
                    ConnectionTable.connection_id == str(connection.id),
                    ConnectionTable.kind == KIND_TABLE,
                    ConnectionTable.deleted_at.is_(None),
                )
            )
        ).all()
        models: dict = {}
        for name, meta in rows:
            pbi = (meta or {}).get("powerbi") if isinstance(meta, dict) else None
            if not isinstance(pbi, dict) or not pbi.get("datasetId"):
                continue
            ds_id = str(pbi["datasetId"])
            m = models.setdefault(ds_id, {
                "datasetId": ds_id,
                "workspaceId": pbi.get("workspaceId"),
                "workspaceName": pbi.get("workspaceName"),
                "datasetName": pbi.get("datasetName") or name.split("/", 1)[0],
                "tables": [],
            })
            table = str(pbi.get("tableName") or name.split("/", 1)[-1]).strip()
            if table and table not in m["tables"]:
                m["tables"].append(table)
        for m in models.values():
            m["tables"].sort(key=str.lower)
        return sorted(models.values(), key=lambda m: (m["datasetName"] or "").lower())

    @staticmethod
    def validate_name(name: str) -> str:
        name = (name or "").strip()
        if name.lower().startswith(loader.INTERNAL_PREFIX):
            raise HTTPException(
                status_code=400,
                detail=f"Names starting with '{loader.INTERNAL_PREFIX}' are reserved.",
            )
        if not _NAME_RE.match(name):
            raise HTTPException(
                status_code=400,
                detail=(
                    "Name must start with a letter or underscore and contain only "
                    "letters, numbers and underscores (max 63 chars)."
                ),
            )
        return name

    async def _ensure_name_free(
        self, db: AsyncSession, connection_id: str, name: str, exclude_id: str = None
    ) -> None:
        """Uniqueness is enforced here rather than by a DB constraint — existing
        installs may already hold duplicate introspected rows.

        Case-INSENSITIVELY, which an exact match is not enough for. A custom
        query named `album` alongside a source table `Album` is two relations
        the agent cannot tell apart: it sees both in its schema context under
        names that differ only in case, and every by-name lookup around them
        (usage stats, the cached-relation badge) folds case, so one relation
        starts wearing the other's numbers. Rejecting the name is the only
        place that ambiguity can be stopped cheaply.
        """
        q = select(ConnectionTable).where(
            ConnectionTable.connection_id == connection_id,
            func.lower(ConnectionTable.name) == (name or "").lower(),
            ConnectionTable.deleted_at.is_(None),
        )
        rows = (await db.execute(q)).scalars().all()
        for r in rows:
            if exclude_id and r.id == exclude_id:
                continue
            what = "a table" if r.kind == KIND_TABLE else "another custom table"
            clash = (
                f"'{name}' already exists on this connection ({what})."
                if r.name == name
                else f"'{r.name}' already exists on this connection ({what}), and "
                     f"names that differ only in capitalisation are treated as the same."
            )
            raise HTTPException(status_code=409, detail=clash)

    # -- read --------------------------------------------------------------

    async def list_custom_queries(
        self, db: AsyncSession, connection_id: str
    ) -> list[ConnectionTable]:
        q = (
            select(ConnectionTable)
            .where(
                ConnectionTable.connection_id == connection_id,
                ConnectionTable.kind == KIND_BOW,
                ConnectionTable.deleted_at.is_(None),
            )
            .order_by(ConnectionTable.created_at.desc())
        )
        return list((await db.execute(q)).scalars().all())

    async def count_custom_queries(self, db: AsyncSession, connection_id: str) -> int:
        return len(await self.list_custom_queries(db, connection_id))

    async def get_custom_query(
        self, db: AsyncSession, connection_id: str, cq_id: str
    ) -> ConnectionTable:
        q = select(ConnectionTable).where(
            ConnectionTable.id == cq_id,
            ConnectionTable.connection_id == connection_id,
            ConnectionTable.kind == KIND_BOW,
            ConnectionTable.deleted_at.is_(None),
        )
        row = (await db.execute(q)).scalar_one_or_none()
        if not row:
            raise HTTPException(status_code=404, detail="Custom table not found")
        return row

    # -- authoring ---------------------------------------------------------

    async def preview(
        self,
        db: AsyncSession,
        connection: Connection,
        definition_sql: str,
        current_user: User = None,
        target: dict = None,
        refresh_config: dict = None,
        schedule: dict = None,
    ) -> dict:
        """Run the admin's SQL bounded to 100 rows and return columns + rows.

        Also returns the source's own estimate for the *unbounded* query, so the
        modal can show what materializing it would actually cost.
        """
        self.ensure_accelerable(connection)
        if not (definition_sql or "").strip():
            raise HTTPException(status_code=400, detail="Query cannot be empty")
        written_sql = definition_sql

        client = await self.connection_service.construct_client(
            db, connection, current_user
        )
        await self._prepare_client(db, connection, client, target)
        if incremental.uses_placeholders(definition_sql):
            # Preview what a full load would read: the window wide open.
            hint = incremental.RefreshConfig.from_dict(refresh_config or {})
            try:
                definition_sql = incremental.render(
                    client, definition_sql, hint.cursor_column or "",
                    hint.cursor_kind or incremental.KIND_TIMESTAMP, incremental.Window(),
                )
            except incremental.IncrementalConfigError as e:
                raise HTTPException(status_code=400, detail=str(e))

        def _run():
            est = extractor.estimate(client, definition_sql)
            cols, rows = extractor.preview(
                client, definition_sql, extractor.PREVIEW_ROW_LIMIT
            )
            return est, cols, rows

        from app.data_sources.tracked_call import concurrency_limit, run_tracked_call
        from app.services.query_run_service import current_stop_event

        limit = await concurrency_limit(db, connection, client)
        try:
            # One recorded query on the connection's history, holding one of
            # its slots, that the user's Stop and a manager's kill both reach.
            est, cols, rows = await asyncio.to_thread(
                run_tracked_call,
                client,
                _run,
                query_text=definition_sql,
                source="custom_query_preview",
                connection_id=str(connection.id),
                connection_name=connection.name,
                user_id=str(current_user.id) if current_user is not None else None,
                organization_id=str(connection.organization_id),
                max_concurrent_queries=limit,
                stop_event=current_stop_event(),
                rows_of=lambda result: len(result[2]),
            )
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Query failed: {e}")

        refused = None
        limits = fast_limits.of(client)
        try:
            self._check_budget(est, limits)
        except extractor.ExtractionRefused as e:
            refused = str(e)

        # What the catalog already knows about these columns, so the admin
        # sees (and can correct) it before anything is saved.
        enriched = await self.describe_columns(
            db, connection, definition=written_sql, target=target, columns=cols)
        schedule = schedule or {}
        return {
            "columns": enriched.columns if len(enriched.columns) == len(cols) else cols,
            "suggested_description": column_metadata.describe_table(
                enriched.columns, sources=enriched.sources, connection_name=connection.name,
                schedule=column_metadata.schedule_text(
                    schedule.get("refresh_schedule_mode"), schedule.get("refresh_interval_minutes"),
                    schedule.get("refresh_at_time"), schedule.get("refresh_cron")),
                aggregated=enriched.aggregated,
            ),
            "sources": enriched.sources,
            "rls_sources": enriched.rls_sources,
            "rows": [[_jsonable(v) for v in r] for r in rows],
            "row_limit": extractor.PREVIEW_ROW_LIMIT,
            "truncated": len(rows) >= extractor.PREVIEW_ROW_LIMIT,
            "estimated_rows": est.rows,
            "estimated_bytes": est.total_bytes,
            "scan_bytes": est.scan_bytes,
            "estimate_supported": est.supported,
            "estimate_note": est.note,
            "budget_error": refused,
            "filters_at_source": incremental.filters_at_source(client, definition_sql),
        }

    async def definition_from_result(
        self, db: AsyncSession, connection: Connection, organization, current_user: User,
        tool_execution_id: str,
    ) -> str:
        """The query behind a result the agent produced, for "save as cached
        table": the one statement that result ran against `connection`.

        Refused unless the result is a single captured query answered by this
        connection directly. More than one query has no single definition to
        keep, a structured (non-text) request is not something the custom
        table dialog can edit, and a result already read from a cached table
        would cache the cache.

        The caller is a connection admin (the route requires it), but the
        result belongs to somebody's conversation. They get its query only if
        they could read that conversation: the same rule the completions route
        applies (its owner, an organization admin, or a collaborator on its
        project), on top of report visibility and permission to view code.
        Sharing an agent with the report's owner is not enough.

        The result must also still be what its card shows: once the query has
        been edited, the card displays a later run and this one's text would
        be the wrong definition.
        """
        from app.core.code_visibility import can_view_code
        from app.core.derived_access import can_view_report
        from app.core.permission_resolver import resolve_permissions
        from app.models.agent_execution import AgentExecution
        from app.models.report import Report
        from app.models.tool_execution import ToolExecution
        from sqlalchemy.orm import selectinload

        self.ensure_accelerable(connection)
        not_found = HTTPException(status_code=404, detail="Result not found")
        row = (await db.execute(
            select(ToolExecution, AgentExecution)
            .join(AgentExecution, AgentExecution.id == ToolExecution.agent_execution_id)
            .where(ToolExecution.id == str(tool_execution_id),
                   AgentExecution.organization_id == str(organization.id))
        )).first()
        if row is None:
            raise not_found
        tool_execution, agent_execution = row
        report = None
        if agent_execution.report_id:
            report = (await db.execute(
                select(Report).options(selectinload(Report.data_sources))
                .where(Report.id == agent_execution.report_id)
            )).scalar_one_or_none()
        if report is None or not await can_view_report(db, current_user, organization, report):
            raise not_found
        resolved = await resolve_permissions(db, str(current_user.id), str(organization.id))
        if not await self._can_read_conversation(db, current_user, report, resolved):
            raise not_found
        if not can_view_code(resolved):
            raise HTTPException(status_code=403, detail="You cannot view the query behind this result")
        if await self._superseded(db, tool_execution):
            raise HTTPException(
                status_code=422,
                detail="This result's query has been edited since it ran. Open the current "
                       "result to save it as a cached table.",
            )

        query = single_query_of(tool_execution.result_json, str(connection.id))
        if query is None:
            raise HTTPException(
                status_code=422,
                detail="This result cannot be saved as a cached table: it needs to come from one "
                       "query against this connection.",
            )
        return query

    @staticmethod
    async def _can_read_conversation(db: AsyncSession, user: User, report, resolved) -> bool:
        """Whether `user` may read a report's conversation: the rule on
        `GET /reports/{id}/completions` (`view_reports`, owner only, with the
        read-only bypasses for organization admins and project collaborators)."""
        from app.core.permission_resolver import FULL_ADMIN

        if str(report.user_id) == str(user.id):
            return True
        if FULL_ADMIN in resolved.org_permissions:
            return True
        project_id = getattr(report, "project_id", None)
        if not project_id:
            return False
        from sqlalchemy.orm import lazyload
        from app.models.project import Project
        from app.services.project_service import project_service

        project = (await db.execute(
            select(Project).options(lazyload("*")).where(
                Project.id == project_id, Project.organization_id == report.organization_id)
        )).scalar_one_or_none()
        return project is not None and await project_service.user_can_view_project(db, user, project)

    @staticmethod
    async def _superseded(db: AsyncSession, tool_execution) -> bool:
        """Whether the query this result created has since moved to another
        step (it was edited and saved), so its card no longer shows this run."""
        from app.models.query import Query
        from app.models.step import Step

        step_id = getattr(tool_execution, "created_step_id", None)
        if not step_id:
            return False
        current = (await db.execute(
            select(Query.default_step_id)
            .join(Step, Step.query_id == Query.id)
            .where(Step.id == str(step_id))
        )).scalar_one_or_none()
        return bool(current) and str(current) != str(step_id)

    def capability(self, connection: Connection, *, enabled: bool) -> dict:
        """Whether a custom table can be created on this connection right now:
        the feature is on for the organization (`enabled`, the route's beta
        gate) and the connection can host one. Answers False instead of
        refusing, so a caller deciding whether to offer the action needs no
        error handling."""
        supported = bool(enabled)
        if supported:
            try:
                self.ensure_accelerable(connection)
            except HTTPException:
                supported = False
        return {"supported": supported, "id": str(connection.id), "name": connection.name,
                "type": connection.type}

    async def progress_of(self, db: AsyncSession, connection_id: str, name: str) -> dict:
        """One custom table's load state, by name: whether it exists, how its
        last refresh ended and how far a running one has got. One row and, only
        while something is running, one run lookup — whatever else the
        connection holds."""
        row = (await db.execute(
            select(ConnectionTable).where(
                ConnectionTable.connection_id == str(connection_id),
                ConnectionTable.kind == KIND_BOW,
                ConnectionTable.deleted_at.is_(None),
                ConnectionTable.name == name,
            )
        )).scalars().first()
        if row is None:
            return {"exists": False}
        live = {}
        if row.last_refresh_status in ("pending", "running"):
            live = await runs.live_progress(db, [row.id])
        state = row.refresh_state if isinstance(row.refresh_state, dict) else {}
        load = state.get("load") if isinstance(state.get("load"), dict) else None
        load_progress = None
        if load and load.get("windows"):
            load_progress = {"rows": load.get("rows") or 0, "source_rows": load.get("source_rows")}
        return {
            "exists": True,
            "id": str(row.id),
            "last_refresh_status": row.last_refresh_status,
            "last_refreshed_at": row.last_refreshed_at.isoformat() if row.last_refreshed_at else None,
            "refresh_progress": live.get(str(row.id)),
            "load_progress": load_progress,
        }

    async def create(
        self,
        db: AsyncSession,
        connection: Connection,
        *,
        name: str,
        definition_sql: str,
        description: str = None,
        refresh_schedule_mode: str = "interval",
        refresh_interval_minutes: int = 60,
        refresh_at_time: str = None,
        refresh_cron: str = None,
        current_user: User = None,
        organization=None,
        activate_for_datasource_id: str = None,
        activate_for_datasource_ids: list = None,
        target: dict = None,
        refresh_mode: str = None,
        refresh_config: dict = None,
        columns: list = None,
        wait: bool = True,
    ) -> ConnectionTable:
        """Create the table and load it. `wait=False` queues the first load
        as a job and returns at once (what the routes do); the default loads
        it before returning."""
        self.ensure_accelerable(connection)
        name = self.validate_name(name)
        await self._ensure_name_free(db, connection.id, name)

        if not (definition_sql or "").strip():
            raise HTTPException(status_code=400, detail="Query cannot be empty")
        refresh_schedule_mode = refresh_schedule_mode or SCHEDULE_INTERVAL
        refresh_cron = self.validate_schedule(
            refresh_schedule_mode, refresh_interval_minutes, refresh_at_time, refresh_cron)
        await self._check_definition(db, connection, definition_sql)
        refresh_config = dict(refresh_config or {})
        # New tables get the row-drop guard unless the admin said otherwise
        # (an explicit null turns it off); ones that predate it keep
        # refreshing exactly as they did.
        refresh_config.setdefault("row_drop_guard_pct", incremental.DEFAULT_ROW_DROP_GUARD_PCT)
        config = self.refresh_settings(refresh_mode, refresh_config, definition_sql, connection.type)

        cq = ConnectionTable(
            name=name,
            connection_id=connection.id,
            kind=KIND_BOW,
            definition_sql=definition_sql,
            description=description,
            refresh_schedule_mode=refresh_schedule_mode,
            refresh_interval_minutes=refresh_interval_minutes,
            refresh_at_time=refresh_at_time,
            refresh_cron=refresh_cron,
            columns=[],
            pks=[],
            fks=[],
            no_rows=0,
            last_refresh_status="pending",
            metadata_json=self._metadata_with_overrides(
                self._metadata_with_target({}, target), columns),
            refresh_mode=config.mode,
            refresh_config=config.to_dict(),
        )
        db.add(cq)
        await db.commit()
        await db.refresh(cq)

        # Materialize immediately so the relation is usable without waiting for
        # the first scheduled tick.
        if wait:
            await self.refresh_now(db, connection, cq, current_user=current_user, trigger=TRIGGER_CREATE)
            if cq.deleted_at is not None:
                # Deleted while the first refresh ran: a job for a soft-deleted row
                # would fire until it noticed; activations would linger in contexts.
                return cq
        await self._activate_for_agents(
            db, connection, cq, activate_for_datasource_id=activate_for_datasource_id,
            activate_for_datasource_ids=activate_for_datasource_ids,
        )
        self._schedule(connection.id, cq, timezone=await self._org_timezone(db, organization))
        if not wait:
            # Activated and scheduled first: neither depends on the rows, and
            # an unloaded table is absent from every session until it has them.
            await self.submit(db, connection, cq, current_user=current_user, trigger=TRIGGER_CREATE)
            await db.refresh(cq)

        try:
            await telemetry.capture(
                "custom_query_created",
                {
                    "connection_id": str(connection.id),
                    "connection_type": connection.type,
                    "refresh_schedule_mode": refresh_schedule_mode,
                    "refresh_interval_minutes": refresh_interval_minutes,
                    "refresh_cron": refresh_cron,
                    "refresh_mode": config.mode,
                    "has_description": bool((description or "").strip()),
                },
                user_id=current_user.id if current_user else None,
                org_id=str(organization.id) if organization else str(connection.organization_id),
            )
        except Exception:
            pass

        return cq

    @staticmethod
    def refresh_settings(refresh_mode, refresh_config, definition_sql: str,
                         conn_type: str = None) -> incremental.RefreshConfig:
        """Validated refresh settings from what the admin sent, or a 400."""
        raw = dict(refresh_config or {})
        raw["mode"] = refresh_mode or incremental.MODE_FULL
        config = incremental.RefreshConfig.from_dict(raw)
        try:
            config.validate(definition_sql or "")
        except incremental.IncrementalConfigError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return config

    async def _activate_for_agents(
        self, db: AsyncSession, connection: Connection, cq: ConnectionTable,
        activate_for_datasource_id: str = None,
        activate_for_datasource_ids: list = None,
    ) -> None:
        """Create a per-agent row for the relation, ACTIVE only where asked.

        Same model as regular tables: every agent gets a row, activation is the
        admin's per-agent choice. Only the agents named are switched on (the
        one the query was created from, and those ticked under "Add to agents"
        when it was saved) — enabling it everywhere unasked would silently
        widen what other agents can query, and a relation nobody asked for
        still costs context.
        """
        wanted = {str(i) for i in (activate_for_datasource_ids or []) if i}
        if activate_for_datasource_id is not None:
            wanted.add(str(activate_for_datasource_id))
        existing = (
            await db.execute(
                select(DataSourceTable).where(
                    DataSourceTable.connection_table_id == str(cq.id)
                )
            )
        ).scalars().all()
        have = {str(r.datasource_id) for r in existing}

        for ds in (connection.data_sources or []):
            if str(ds.id) in have:
                continue
            db.add(
                DataSourceTable(
                    name=cq.name,
                    datasource_id=str(ds.id),
                    connection_table_id=str(cq.id),
                    is_active=str(ds.id) in wanted,
                    columns=cq.columns or [],
                    pks=[],
                    fks=[],
                    no_rows=cq.no_rows or 0,
                )
            )
        await db.commit()

    async def update(
        self,
        db: AsyncSession,
        connection: Connection,
        cq: ConnectionTable,
        *,
        name: str = None,
        definition_sql: str = None,
        description: str = None,
        refresh_schedule_mode: str = None,
        refresh_interval_minutes: int = None,
        refresh_at_time: str = None,
        refresh_cron: str = None,
        current_user: User = None,
        organization_timezone: str = "UTC",
        target: dict = ...,
        refresh_mode: str = None,
        refresh_config: dict = None,
        columns: list = None,
        wait: bool = True,
    ) -> ConnectionTable:
        sql_changed = False
        before = incremental.RefreshConfig.from_row(cq)
        hash_before = incremental.definition_hash(cq.definition_sql or "", self.target_of(cq), before)
        if target is not ...:
            new_meta = self._metadata_with_target(cq.metadata_json, target)
            if new_meta != (cq.metadata_json or {}):
                cq.metadata_json = new_meta
                sql_changed = True
        if columns is not None:
            # Column edits are settings, not data: they never force a reload.
            edited_meta = self._metadata_with_overrides(cq.metadata_json, columns)
            if edited_meta != (cq.metadata_json or {}):
                cq.metadata_json = edited_meta
        if name is not None and name != cq.name:
            name = self.validate_name(name)
            await self._ensure_name_free(db, connection.id, name, exclude_id=cq.id)
            cq.name = name
            sql_changed = True
        if definition_sql is not None and definition_sql != cq.definition_sql:
            await self._check_definition(db, connection, definition_sql)
            cq.definition_sql = definition_sql
            sql_changed = True
        if description is not None:
            cq.description = description
        if refresh_schedule_mode is not None:
            cq.refresh_schedule_mode = refresh_schedule_mode
        if refresh_interval_minutes is not None:
            cq.refresh_interval_minutes = refresh_interval_minutes
        if refresh_at_time is not None:
            cq.refresh_at_time = refresh_at_time
        if refresh_cron is not None:
            cq.refresh_cron = refresh_cron or None
        if refresh_schedule_mode is not None or refresh_interval_minutes is not None \
                or refresh_at_time is not None or refresh_cron is not None:
            # Checked as the schedule now stands, so a mode switch without its
            # cron (or a cron without its mode) is caught, not half-applied.
            cq.refresh_cron = self.validate_schedule(
                cq.refresh_schedule_mode or SCHEDULE_INTERVAL, cq.refresh_interval_minutes,
                cq.refresh_at_time, cq.refresh_cron)
        if refresh_mode is not None or refresh_config is not None:
            merged = {**before.to_dict(), **(refresh_config or {})}
            config = self.refresh_settings(refresh_mode or before.mode, merged, cq.definition_sql,
                                           connection.type)
            cq.refresh_mode, cq.refresh_config = config.mode, config.to_dict()
        else:
            config = self.refresh_settings(before.mode, before.to_dict(), cq.definition_sql, connection.type)
        # Anything that decides which rows belong in the table: the stored
        # checkpoint was taken under the old definition, so rebuild now rather
        # than leave a table that mixes the two until the next schedule tick.
        if incremental.definition_hash(cq.definition_sql or "", self.target_of(cq), config) != hash_before:
            sql_changed = True

        await db.commit()
        await db.refresh(cq)

        reviewed = [
            c.get("name") for c in columns or []
            if isinstance(c, dict) and c.get("acknowledge_drift")
        ]
        if sql_changed and wait:
            await self.refresh_now(db, connection, cq, current_user=current_user,
                                   trigger=TRIGGER_DEFINITION, supersede=True)
        elif sql_changed:
            # A refresh already running read the old definition: it is
            # stopped and a new one follows it, so this edit is not lost.
            await self.submit(db, connection, cq, current_user=current_user,
                              trigger=TRIGGER_DEFINITION, supersede=True)
            await db.refresh(cq)
        if not sql_changed or reviewed:
            # Nothing was reloaded, but an edited column, a new schedule or a
            # reviewed drift flag all change what the table says about itself.
            await self.redescribe(db, connection, cq, acknowledge_drift=reviewed)
        # Delete may have won while the refresh was queued: reload before
        # touching the shared job store (404 if the row is gone). The volume
        # lock is the wrong guard here, it does not reach replicas on another
        # volume; scheduled_refresh is the backstop and unschedules a deleted
        # table on its first tick.
        cq = await self.get_custom_query(db, connection.id, cq.id)
        self._schedule(connection.id, cq, timezone=organization_timezone or "UTC")
        return cq

    async def delete(
        self, db: AsyncSession, connection: Connection, cq: ConnectionTable
    ) -> dict:
        """Soft-delete the relation, drop its agent activations, remove the file.

        Takes no volume lock, so a delete never waits behind another table's
        refresh. A refresh racing this one cannot resurrect the row: its swap
        is a conditional UPDATE on ``deleted_at IS NULL`` and discards the new
        file when it loses.
        """
        await db.refresh(cq)
        self._unschedule(cq.id)
        self._unschedule_resume(cq.id)

        # Agent activations must go too, or the relation lingers in contexts.
        rows = (
            await db.execute(
                select(DataSourceTable).where(
                    DataSourceTable.connection_table_id == cq.id
                )
            )
        ).scalars().all()
        for r in rows:
            await db.delete(r)

        old_path = cq.artifact_path
        state = cq.refresh_state if isinstance(cq.refresh_state, dict) else {}
        part_path = (state.get("load") or {}).get("path") if isinstance(state.get("load"), dict) else None
        name = cq.name
        cq.deleted_at = datetime.utcnow()
        cq.artifact_path = None
        cq.artifact_key_enc = None
        cq.refresh_state = None
        await db.commit()
        artifacts.delete_artifact(old_path)
        # A first load still in progress notices the deletion at its next
        # window; if none is running, its file would otherwise wait for GC.
        with artifacts.try_refresh_lock(connection.id) as free:
            if free:
                loader.discard_part(part_path)
                artifacts.forget_table_lock(connection.id, cq.id)
        return {"success": True, "message": f"Custom table '{name}' deleted"}

    # -- refresh -----------------------------------------------------------
    #
    # A refresh is one of three shapes of work, chosen in `_decide`:
    #
    #   single     the whole query in one go (refresh_mode='full')
    #   increment  copy the served artifact forward and fold in the rows since
    #              the checkpoint
    #   load       an incremental table built from scratch, one cursor window
    #              at a time, into a file that survives between windows — the
    #              first load, and every full rebuild after it
    #
    # All three end in `_publish`, the only place the row's artifact, checkpoint
    # and status change, and they change together in one conditional UPDATE.
    #
    # Two locks. The table lock is held for the whole run. The connection's
    # volume lock is held around each unit of work that writes into the
    # artifact directory, and given up between the windows of a load so a
    # sibling table is not kept waiting behind a long first load.

    async def submit(self, db: AsyncSession, connection: Connection, cq: ConnectionTable,
                     current_user: User = None, *, trigger: str = TRIGGER_MANUAL,
                     full: bool = False, supersede: bool = False, retry: bool = True) -> dict:
        """Queue a refresh as a job and return its run at once. One run per
        table: a refresh already queued or running is returned instead.
        `supersede`: the table's definition just changed (see `jobs.submit`)."""
        from app.services import custom_table_jobs as jobs

        return await jobs.submit(
            db, connection, cq, trigger=trigger, full=full,
            user_id=str(current_user.id) if current_user is not None else None,
            supersede=supersede, retry=retry, service=self,
        )

    async def refresh_now(self, db: AsyncSession, connection: Connection, cq: ConnectionTable,
                          current_user: User = None, *, trigger: str = TRIGGER_MANUAL,
                          full: bool = False, supersede: bool = False) -> ConnectionTable:
        """Refresh and answer when it is done: the same job a queued refresh
        is (kept alive, stoppable, one per table), awaited. A failure is
        raised to the caller as the refresh raised it, and is not retried
        behind their back.

        When a run of the table is in flight already, that one is awaited;
        after a definition change (`supersede`) so is the run that follows it.
        """
        from app.services import custom_table_jobs as jobs

        row, queued, sup = None, None, supersede
        for _ in range(4):
            queued = await self.submit(db, connection, cq, current_user=current_user,
                                       trigger=trigger, full=full, supersede=sup, retry=False)
            row = await jobs.wait_ended(queued["id"])
            if not (row is not None and row.status == STATUS_CANCELLED and jobs.was_replaced(row)):
                break
            # The table's definition changed under that run (this caller's
            # edit, or someone else's): nobody stopped it, and the run of the
            # new definition is the answer. Wait for it, or start it.
            jobs.take_outcome(queued["id"])
            sup = False
        raised = jobs.take_outcome(queued["id"])
        await db.refresh(cq)
        if raised is not None:
            raise raised
        if row is None or cq.deleted_at is not None:
            # No run to speak of: the table was deleted, or its turn was left
            # to the server that holds its load.
            return cq
        if row.status == STATUS_FAILED:
            raise HTTPException(status_code=400, detail=row.error or "The refresh failed.")
        if row.status == STATUS_CANCELLED and (
                jobs.was_replaced(row) or row.cancelled_by_user_id or row.cancel_requested_at is not None):
            # Stopped by a person (or replaced, again and again, by edits).
            raise HTTPException(status_code=409, detail=row.error or "The refresh was stopped.")
        return cq

    async def stop(self, db: AsyncSession, cq: ConnectionTable, current_user: User = None) -> Optional[dict]:
        """Stop the table's refresh in flight (from any worker), or call off
        a retry that is waiting. None when there was nothing to stop."""
        from app.services import custom_table_jobs as jobs

        return await jobs.request_stop(
            db, cq, user_id=str(current_user.id) if current_user is not None else None)

    async def refresh(
        self,
        db: AsyncSession,
        connection: Connection,
        cq: ConnectionTable,
        current_user: User = None,
        *,
        trigger: str = TRIGGER_MANUAL,
        full: bool = False,
        job: dict = None,
    ) -> ConnectionTable:
        """Bring the artifact up to date. A failure keeps the previous one serving.

        `full` rebuilds an incremental table from scratch instead of reading
        only what is new (it changes nothing for a table that is always full).

        This is the work itself and returns when it is done. Requests and the
        scheduler do not call it: they queue a job (`submit`, or `refresh_now`
        to wait for it), which calls it with `job` — the run row it already
        wrote. Called without one it is not kept alive or stoppable.
        """
        from app.services import custom_table_jobs as jobs

        run = _Run(
            db=db, connection=connection, cq=cq, trigger=trigger, force_full=full,
            user_id=str(current_user.id) if current_user is not None else None,
            current_user=current_user, job=job,
        )
        # Read now: a failed refresh rolls the session back and expires it.
        with suppress(Exception):
            run.secrets = self.connection_service._error_secrets(connection)
        if job is not None:
            jobs.register_live(run.run_id, run)
        reporter = asyncio.create_task(self._report(run))
        try:
            await self._refresh(run)
        finally:
            reporter.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await reporter
            jobs.forget_live(run.run_id)
        return cq

    async def _refresh(self, run: "_Run") -> None:
        connection, cq = run.connection, run.cq
        if run.job is not None:
            run.enter("waiting")
        async with artifacts.table_lock(connection.id, cq.id):
            try:
                await self._drive(run)
            except asyncio.CancelledError:
                # Cancelled between units of work (waiting for the volume,
                # saving progress): nothing is writing, but the row and the
                # run still say "running".
                if run.started_work and not run.cancel_recorded:
                    await self._drain(self._record_cancel(run))
                raise
            except (extractor.ExtractionRefused, extractor.ExtractionAborted,
                    incremental.IncrementalConfigError, loader.SchemaChanged) as e:
                await self._record_failure(run, e)
                raise HTTPException(status_code=400, detail=str(e))
            except _SourceError as e:
                await self._record_failure(run, e.__cause__ or e)
                raise HTTPException(status_code=400, detail=self._failure_text(run, e.__cause__ or e))
            except BaseException as e:
                # Not the source: a storage failure around the swap. The row's
                # own state is whatever the failed transaction left, so only
                # the history is closed here and the error propagates as is.
                if not run.published and not run.failure_recorded:
                    await runs.finish(run.run_id, status=STATUS_FAILED,
                                      error=self._failure_text(run, e), events=run.take_events())
                raise

    @staticmethod
    async def _drain(coro) -> None:
        """Run cleanup to completion however many times the request is cancelled."""
        task = asyncio.create_task(coro)
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
        task.result()

    def _definition_moved(self, run: "_Run", cq: ConnectionTable) -> bool:
        """Whether the table no longer is what this run read: its query, its
        target, the settings that decide its rows, or its name."""
        now = incremental.definition_hash(
            cq.definition_sql or "", self.target_of(cq), incremental.RefreshConfig.from_row(cq))
        return now != run.definition_hash or cq.name != run.name

    async def _discard_superseded(self, run: "_Run", res) -> None:
        """The table's definition changed while this run loaded the old one:
        its result is not published, and a run of the new definition follows."""
        from app.models.custom_table_run import CustomTableRun

        db, cq = run.db, run.cq
        message = ("The table's definition changed while this refresh ran, so its result was "
                   "discarded. The previous data is still being served; a new refresh follows.")
        with suppress(Exception):
            artifacts.delete_artifact(res.artifact_path)
        try:
            await db.rollback()
            row = await db.get(CustomTableRun, run.run_id)
            if row is not None and not row.rerun_trigger:
                row.rerun_trigger = TRIGGER_DEFINITION
                row.rerun_by_user_id = run.user_id
            await db.refresh(cq)
            if cq.deleted_at is None and cq.last_refresh_status == "running":
                cq.last_refresh_status = "pending"
            await db.commit()
        except Exception:
            logger.exception("custom_query.superseded_status.failed")
        logger.info("custom_query.refresh.superseded_by_edit", extra={"custom_query": run.name})
        run.note(message, "warning")
        await runs.finish(run.run_id, status=STATUS_CANCELLED, error=message,
                          events=run.take_events(), chunks=run.chunk_log(),
                          rows_read=run.rows_read or None)

    async def _record_cancel(self, run: "_Run") -> None:
        """The run was cancelled part-way. Why decides how it ends: a person's
        Stop is `cancelled` and stays stopped; a job cancelled by anything
        else (the server going down) is a failure that is tried again; a
        direct call cancelled with its request ends as it always did."""
        from app.services import custom_table_jobs as jobs

        run.cancel_recorded = True
        reason = jobs.stop_reason(run.run_id)
        if run.job is not None and reason == jobs.STOPPED_BY_SWEEP:
            # Already failed by the sweep, which also reset the table.
            return
        if run.job is not None and reason != jobs.STOPPED_BY_PERSON:
            await self._record_failure(
                run, ConnectionError("The server stopped before this refresh could finish."),
                interrupted=True)
            return
        message, status = CANCELLED_REFRESH_ERROR, "error"
        try:
            await run.db.rollback()
            if run.job is not None:
                from app.models.custom_table_run import CustomTableRun

                row = await run.db.get(CustomTableRun, run.run_id)
                if row is not None:
                    await run.db.refresh(row)
                    message, status = await jobs.stopped_message(run.db, row), "cancelled"
            await run.db.refresh(run.cq)
            if run.cq.deleted_at is None:
                run.cq.last_refresh_status = status
                run.cq.last_refresh_error = message
                await run.db.commit()
        except Exception:
            logger.exception("custom_query.cancelled_status.failed")
        run.note(message, "warning")
        await runs.finish(run.run_id, status=STATUS_CANCELLED, error=message,
                          events=run.take_events(), chunks=run.chunk_log(), rows_read=run.rows_read or None)

    @staticmethod
    def _failure_text(run: "_Run", error: BaseException) -> str:
        """The error as the admin reads it. Our own refusals and limits are
        already written for them. Anything a source raised says where the
        refresh was, what kind of error it is and what caused it, with the
        connection's secrets masked."""
        if isinstance(error, _PASS_THROUGH):
            return str(error)[:2000]
        from app.errors.redact import user_facing_error
        from app.services.custom_table_jobs import PHASE_LABELS

        where = f" while {PHASE_LABELS[run.phase]}" if run.phase in PHASE_LABELS else ""
        text_ = user_facing_error(error, run.secrets, max_len=1500)
        # SQLAlchemy's pointer to its own documentation says nothing to an admin.
        text_ = re.sub(r"\s*\(Background on this error at: [^)]*\)", "", text_).strip()
        return f"Refresh failed{where}: {text_}"

    async def _record_failure(self, run: "_Run", error: BaseException, *,
                              interrupted: bool = False) -> None:
        """`interrupted`: the server itself stopped the run (a restart, a
        deploy); nothing failed at the source."""
        db, cq = run.db, run.cq
        if run.failure_recorded:
            # Closed already, while waiting for a silent source to let go.
            return
        run.failure_recorded = True
        if run.timed_out and not isinstance(error, extractor.ExtractionAborted):
            # The source was told to stop because the run was over its limit:
            # what it raised then is the cancellation, not the cause.
            error = self._over_limit(run)
        text_ = self._failure_text(run, error)
        retry_at = None
        if run.job is not None and run.job.get("retry", True):
            from app.services import custom_table_jobs as jobs

            retry_at, retry_note = jobs.plan_retry(run.attempt, error)
        else:
            retry_note = None
        try:
            await db.rollback()
            await db.refresh(cq)
            if cq.deleted_at is None:
                cq.last_refresh_status = "error"
                cq.last_refresh_error = text_
                state = cq.refresh_state if isinstance(cq.refresh_state, dict) else {}
                if (run.load is not None and isinstance(state.get("load"), dict)
                        and retry_at is None and not interrupted):
                    # Count it against the load, so one that cannot finish is
                    # not retried on every tick forever. Only a failure that
                    # ends its chain of retries counts: the attempts of one
                    # short outage, or a few deploys during a long first
                    # load, would otherwise use the budget up in minutes and
                    # throw away every window already loaded.
                    load = {**state["load"], "failures": int(state["load"].get("failures") or 0) + 1}
                    cq.refresh_state = {**state, "load": load}
                await db.commit()
        except Exception:
            logger.exception("custom_query.failure_status.failed")
        logger.error(
            "custom_query.refresh.failed",
            extra={"custom_query": run.name if hasattr(run, "name") else None, "run_id": run.run_id,
                   "phase": run.phase, "attempt": run.attempt, "error": text_,
                   "retry_at": retry_at.isoformat() if retry_at else None},
        )
        run.note(text_, "error")
        if retry_note:
            run.note(retry_note, "warning")
        # What the failed run sent (or tried to), when it got that far.
        sent = {"rendered_query": run.rendered_query} if run.rendered_query else {}
        closed = await runs.finish(run.run_id, status=STATUS_FAILED, error=text_,
                                   events=run.take_events(), chunks=run.chunk_log(),
                                   rows_read=run.rows_read or None, next_retry_at=retry_at, **sent)
        if closed and retry_at is not None:
            jobs.arm_retry(run.run_id, retry_at)

    @staticmethod
    def _over_limit(run: "_Run") -> extractor.ExtractionAborted:
        from app.services.custom_table_jobs import PHASE_LABELS

        where = f" while {PHASE_LABELS[run.phase]}" if run.phase in PHASE_LABELS else ""
        limit = _limit_of(run)
        error = extractor.ExtractionAborted(
            f"Refresh exceeded the {_limit_text(limit)} limit{where} and was stopped; "
            f"the previous data is still being served."
        )
        # A limit is not retried: the same query meets it again, and each try
        # is a long scan of the source. Except when the source had gone
        # silent (no row for SOURCE_STALLED_SECONDS, or half the limit): a
        # stalled connection may answer on another one. Once: a query that
        # is simply too slow to return its first row looks the same.
        quiet = time.monotonic() - (run.last_rows_at or run.query_sent_at or run.started)
        if quiet >= min(SOURCE_STALLED_SECONDS, limit / 2):
            error.retryable = True
            error.max_attempts = 2
        return error

    async def _in_thread(self, run: "_Run", work):
        """Run one unit of blocking work without letting go of the volume.

        A cancelled request must not release the volume lock while its thread
        is still writing into that directory. So on cancellation the work is
        told to stop at its next batch boundary and then *waited for*, however
        many more times the request is cancelled meanwhile, and only then does
        the cancellation continue upward.
        """
        def tracked():
            # Named so a Stop, or the limit below, can cancel this thread's
            # query on the source (query_cancellation is keyed by thread).
            run.thread_ident = threading.get_ident()
            try:
                return work()
            finally:
                run.thread_ident = None

        task = asyncio.create_task(asyncio.to_thread(tracked))
        try:
            return await self._within_limit(run, task)
        except asyncio.CancelledError:
            run.abort.set()

            async def finish_cancelled():
                try:
                    result = await self._thread_end(run, task, lambda: self._record_cancel(run))
                    # It finished anyway: its file was never published.
                    artifacts.delete_artifact(getattr(result, "artifact_path", None))
                except Exception:
                    logger.info("custom_query.refresh.cancelled")
                finally:
                    if not run.cancel_recorded:
                        await self._record_cancel(run)

            await self._drain(finish_cancelled())
            raise

    async def _within_limit(self, run: "_Run", task: asyncio.Task):
        """Await one unit of work, and stop it at the source when it runs past
        its limit.

        The loader checks the limit between batches, which a query that never
        returns its first row never reaches: that one ran for as long as the
        source cared to. Past the limit (plus a grace for the loader to notice
        by itself) the source is asked to cancel, and what the thread then
        raises is reported as the limit, not as the cancellation.
        """
        limit = _limit_of(run) + LIMIT_GRACE_SECONDS
        # The loader's limit starts when it sends the query, after it has
        # estimated the result. This one must not end before that one: a load
        # still inside the loader's limit would be cancelled while its rows
        # were arriving. So it runs from the unit's start until the query is
        # sent, and from that moment once it is.
        began, run.query_sent_at = time.monotonic(), None
        while True:
            remaining = (run.query_sent_at or began) + limit - time.monotonic()
            if remaining <= 0:
                break
            done, _ = await asyncio.wait({task}, timeout=remaining)
            if done:
                return task.result()
        from app.services import custom_table_jobs as jobs

        run.timed_out = True
        run.abort.set()
        run.note(f"Over the {_limit_text(_limit_of(run))} limit; asking the source to stop the query.",
                 "warning")
        await asyncio.to_thread(jobs._cancel_at_source, run)
        try:
            await self._thread_end(run, task, lambda: self._record_failure(run, self._over_limit(run)))
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        else:
            # It finished after all: its file was never published.
            with suppress(Exception):
                artifacts.delete_artifact(getattr(task.result(), "artifact_path", None))
        raise self._over_limit(run)

    async def _thread_end(self, run: "_Run", task: asyncio.Task, record):
        """Wait for work that was told to stop, and return what it returns.

        A source that has gone silent (a dropped route, a frozen server) never
        answers the cancel, and its driver keeps the thread until the
        connection times out, which can be hours. The run is not left
        "running" for that long: after a short grace it is recorded as ended
        (`record`) and gives its turn back (`jobs.let_go`), so other tables'
        refreshes start and a caller waiting for this one is answered. Only
        the wait continues, still holding the volume so nothing else writes
        next to the thread.
        """
        done, _ = await asyncio.wait({task}, timeout=SOURCE_LET_GO_SECONDS)
        if not done:
            run.note("The source has not answered the request to stop. The refresh is closed here; "
                     "its connection is released when the source lets go.", "warning")
            logger.warning("custom_query.refresh.source_silent", extra={"run_id": run.run_id})
            await record()
            if run.job is not None:
                # The run is closed: it stops counting against the jobs this
                # process runs at a time, and whoever waits for it is told.
                from app.services import custom_table_jobs as jobs

                jobs.let_go(run.run_id)
        return await asyncio.shield(task)

    async def _report(self, run: "_Run") -> None:
        """Write what the run has to say to its row while it runs: new log
        lines, its phase and how many rows it has, about once a second and
        only when something moved. So the log is there if the process dies,
        and anyone watching sees rows arrive instead of a spinner.

        Through the run history's own session, like every other progress
        write. Failing to write is never the refresh's problem.
        """
        last = None
        while True:
            await asyncio.sleep(PROGRESS_INTERVAL_SECONDS)
            if not run.row_ready:
                continue
            now = (run.phase, run.rows_read, run.source_rows, run.activity, len(run._events))
            if now == last:
                continue
            last = now
            fields = {"phase": run.phase}
            if run.rows_read:
                fields["rows_read"] = run.rows_read
            if run.source_rows is not None:
                fields["inputs"] = {"connection_id": str(run.connection.id), "source_rows": run.source_rows}
            await runs.progress(run.run_id, events=run.take_events(), **fields)

    def _decide(self, run: "_Run") -> str:
        """Which shape of work this refresh is, with the reason logged."""
        config, state, cq = run.config, run.state, run.cq
        if not config.incremental:
            return "single"
        if not run.at_source:
            run.note("This connection cannot filter at the source: the whole query runs on "
                     "each refresh and what is new is taken from its result.")
        serving = bool(cq.artifact_path and cq.artifact_key_enc
                       and incremental.decode(state.get("checkpoint")) is not None
                       and state.get("definition_hash") == run.definition_hash)
        load = state.get("load")
        if isinstance(load, dict) and load.get("definition_hash") == run.definition_hash:
            failures = int(load.get("failures") or 0)
            if run.force_full:
                self._discard_load(run)
                run.note("Full refresh requested; the load in progress was restarted.")
                return "load"
            if failures >= MAX_LOAD_FAILURES:
                self._discard_load(run)
                if serving:
                    run.state["full_refresh_retry_after"] = (
                        datetime.utcnow() + FULL_REFRESH_RETRY_AFTER).isoformat(timespec="seconds")
                    run.note(f"The full rebuild failed {failures} times. Refreshing what is new "
                             f"instead, and trying the rebuild again tomorrow.", "warning")
                else:
                    run.note(f"The load failed {failures} times; starting it over.", "warning")
                    return "load"
            elif self._resumable_load(run) is not None:
                run.note("Continuing the load that was in progress.")
                return "load"
            elif self._load_owned_elsewhere(load):
                return "defer"
            else:
                self._discard_load(run)
        elif isinstance(load, dict):
            self._discard_load(run)         # left over from another definition
        if not cq.artifact_path or not cq.artifact_key_enc:
            run.note("First load.")
            return "load"
        if run.force_full:
            run.note("Full refresh requested.")
            return "load"
        if state.get("definition_hash") != run.definition_hash:
            run.note("The query or its refresh settings changed; rebuilding in full.")
            return "load"
        if incremental.decode(state.get("checkpoint")) is None:
            run.note("No checkpoint yet; rebuilding in full.")
            return "load"
        every = config.full_refresh_every_days
        last_full = _parse_iso(state.get("last_full_refresh_at"))
        retry_after = _parse_iso(run.state.get("full_refresh_retry_after"))
        waiting = retry_after is not None and datetime.utcnow() < retry_after
        # A source that cannot be asked for a range returns only what it has
        # now; rebuilding from that would throw away rows it no longer
        # returns. That stays the admin's call (Full refresh).
        if every and not waiting and run.at_source and (
                last_full is None or datetime.utcnow() - last_full >= timedelta(days=every)):
            run.note(f"Scheduled full refresh (every {every} days): picks up deleted rows.")
            return "load"
        return "increment"

    @staticmethod
    def _resumable_load(run: "_Run") -> Optional[dict]:
        """A paused load that this refresh can pick up, or None.

        Only on the volume it was started on: the part file is local, and
        another replica starts over rather than fetch a half-built file.
        """
        load = run.state.get("load")
        if not isinstance(load, dict) or load.get("definition_hash") != run.definition_hash:
            return None
        path = load.get("path")
        if not path or not os.path.isfile(path) or not load.get("windows"):
            return None
        return load

    @staticmethod
    def _load_owned_elsewhere(load: dict) -> bool:
        """Whether another host is (recently) working on this load.

        Its part file is not here, so resuming is that host's to do; taking
        it over would start the whole load again on every hand-off.
        """
        if not load.get("host") or load.get("host") == socket.gethostname():
            return False
        seen = _parse_iso(load.get("updated_at") or load.get("started_at"))
        return seen is not None and datetime.utcnow() - seen < LOAD_OWNER_GRACE

    def _discard_load(self, run: "_Run") -> None:
        load = run.state.pop("load", None)
        if isinstance(load, dict):
            loader.discard_part(load.get("path"))

    async def _save_state(self, run: "_Run") -> None:
        """Persist the load's progress on the row (never the checkpoint —
        that only moves with a published artifact)."""
        await run.db.execute(
            update(ConnectionTable)
            # By captured id: after a rollback the ORM row is expired, and
            # touching it here would mean a lazy load.
            .where(ConnectionTable.id == run.table_id, ConnectionTable.deleted_at.is_(None))
            .values(refresh_state=dict(run.state) or None)
            .execution_options(synchronize_session=False)
        )
        await run.db.commit()

    async def _drive(self, run: "_Run") -> None:
        db, connection, cq = run.db, run.connection, run.cq

        async with artifacts.refresh_lock(connection.id):
            # A queued caller may have loaded this row before another worker
            # committed its swap. Reload under the volume lock before reading
            # anything off it.
            await db.refresh(cq)
            if cq.deleted_at is not None:
                if run.job is not None:
                    await runs.finish(run.run_id, status=STATUS_CANCELLED,
                                      error="The table was deleted before its refresh started.")
                return
            run.enter("connecting", "Connecting to the source.")
            run.client = await self.connection_service.construct_client(
                db, connection, run.current_user
            )
            await self._prepare_client(db, connection, run.client, self.target_of(cq))
            run.snapshot()
            if run.generic:
                run.note("Read with this connection's own query call, which applies the "
                         "connection's row limits; raise the limit in the query if it has one.")
            decision = self._decide(run)
            if decision == "defer":
                # Another replica holds this load's file; hand the turn back.
                self._schedule_resume(str(connection.id), str(cq.id), delay_seconds=30)
                # Nothing ran here and nobody stopped anything: the queued
                # run is removed rather than kept as a refresh that was
                # "stopped" (one for every resume tried on the wrong server).
                logger.info("custom_query.refresh.deferred", extra={"custom_query": run.name})
                if run.job is not None:
                    await runs.discard(run.run_id)
                return

            # Mark the row only once work actually starts: a request cancelled
            # while credentials were being fetched would otherwise leave
            # "running" committed with nothing to write a terminal state.
            cq.last_refresh_status = "running"
            await db.commit()
            run.started_work = True
            # The run keeps its own id even if the history row cannot be
            # written: rows are stamped with it either way.
            began = await runs.start(
                connection_table_id=str(cq.id), organization_id=str(connection.organization_id),
                trigger=run.trigger,
                mode=RUN_MODE_INCREMENTAL if decision == "increment" else RUN_MODE_FULL,
                triggered_by_user_id=run.user_id,
                inputs={"connection_id": str(connection.id)},
                run_id=run.run_id,
            )
            if began == runs.CLOSED:
                # Stopped, or failed by the sweep, while this job waited for
                # the table's file: that ending stands and no work is done.
                # The table goes back to what that ending left it as.
                logger.info("custom_query.refresh.closed_before_start", extra={"custom_query": run.name})
                from app.models.custom_table_run import CustomTableRun
                closed = await db.get(CustomTableRun, run.run_id)
                await db.refresh(cq)
                if cq.last_refresh_status == "running":
                    cq.last_refresh_status = "cancelled" if (closed and closed.status == "cancelled") else "error"
                    cq.last_refresh_error = (closed.error if closed else None) or cq.last_refresh_error
                    await db.commit()
                return
            run.row_ready = True

            if decision == "single":
                outcome = await self._in_thread(run, lambda: self._work_single(run))
                await self._publish(run, outcome, full=True)
                return

            if decision == "increment":
                try:
                    outcome = await self._in_thread(run, lambda: self._work_increment(run))
                except loader.SchemaChanged as e:
                    # Stored rows cannot be given the new shape, so the copy
                    # would stop matching the source. Rebuild instead of
                    # failing every scheduled run until someone notices.
                    # The run keeps the increment's sent text until the
                    # rebuild sends its own.
                    run.note(f"The query's columns changed ({e}); rebuilding in full.", "warning")
                    await runs.progress(run.run_id, mode=RUN_MODE_FULL, events=run.take_events())
                else:
                    await self._publish(run, outcome, full=False)
                    return

            load = self._resumable_load(run)
            if load is None:
                self._discard_load(run)
                load = await self._in_thread(run, lambda: self._work_plan_load(run))
                run.state["load"] = load
                await self._save_state(run)
            run.load = load
            await runs.progress(run.run_id, events=run.take_events(), chunks=run.chunk_log())

        # One window per hold of the volume lock.
        while True:
            index = next((i for i, w in enumerate(load["windows"]) if w.get("status") != "done"), None)
            if index is None:
                break
            # Always at least one window per run, so a load makes progress
            # however small the budget is.
            if run.windows_done and run.over_budget():
                await self._pause(run)
                return
            await self._yield_to_waiters(connection.id)
            async with artifacts.refresh_lock(connection.id):
                await db.refresh(cq)
                if cq.deleted_at is not None:
                    self._discard_load(run)
                    await runs.finish(run.run_id, status=STATUS_CANCELLED,
                                      error="The table was deleted while it was loading.",
                                      events=run.take_events(), chunks=run.chunk_log())
                    return
                rows, _sent = await self._in_thread(run, lambda i=index: self._work_window(run, i))
                window = load["windows"][index]
                window["status"], window["rows"] = "done", rows
                run.note(f"Window {index + 1} of {len(load['windows'])} loaded: {rows:,} rows.")
                load["updated_at"] = datetime.utcnow().isoformat(timespec="seconds")
                load["failures"] = 0
                load["rows"] = int(load.get("rows") or 0) + rows
                run.rows_read += rows
                run.windows_done += 1
                await self._save_state(run)
            await runs.progress(run.run_id, chunks=run.chunk_log(), rows_read=run.rows_read,
                                rendered_query=run.rendered_query, events=run.take_events())

        async with artifacts.refresh_lock(connection.id):
            await db.refresh(cq)
            if cq.deleted_at is not None:
                self._discard_load(run)
                await runs.finish(run.run_id, status=STATUS_CANCELLED,
                                  error="The table was deleted while it was loading.",
                                  events=run.take_events(), chunks=run.chunk_log())
                return
            try:
                outcome = await self._in_thread(run, lambda: self._work_finalize(run))
            except BaseException:
                # A file that failed its checks is not worth resuming into.
                run.state.pop("load", None)
                try:
                    await db.rollback()
                    await self._save_state(run)
                except Exception:
                    logger.exception("custom_query.load_state.clear_failed")
                raise
            # What this run read; a resumed load's earlier windows are on the
            # runs that loaded them.
            outcome.rows_read = run.rows_read
            outcome.rows_inserted = outcome.row_count
            await self._publish(run, outcome, full=True)

    async def _yield_to_waiters(self, connection_id: str) -> None:
        """Let a refresh queued for this connection's volume go first."""
        deadline = time.monotonic() + 60
        while artifacts.has_waiters(connection_id) and time.monotonic() < deadline:
            await asyncio.sleep(0.2)

    async def _pause(self, run: "_Run") -> None:
        """Stop a long load between two windows; the next run continues it."""
        cq, load = run.cq, run.load
        done = sum(1 for w in load["windows"] if w.get("status") == "done")
        run.note(f"Paused after {done} of {len(load['windows'])} windows; it continues shortly.")
        cq.last_refresh_status = "partial"
        cq.last_refresh_error = None
        await run.db.commit()
        await runs.finish(run.run_id, status=STATUS_PARTIAL, events=run.take_events(),
                          chunks=run.chunk_log(), rows_read=run.rows_read,
                          rendered_query=run.rendered_query)
        self._schedule_resume(str(run.connection.id), str(cq.id))

    # -- units of work (each runs in a worker thread, off the ORM) ----------

    @staticmethod
    def _check_budget(est, limits: fast_limits.FastLimits) -> None:
        """The budget check, under the organization's limits."""
        extractor.check_budget(est, max_rows=limits.max_rows, max_bytes=limits.max_bytes,
                               max_scan_bytes=limits.max_scan_bytes)

    def _limits(self, run: "_Run") -> loader.Limits:
        return loader.Limits(
            max_rows=run.limits.max_rows, max_bytes=run.limits.max_bytes,
            deadline=time.monotonic() + run.limit_seconds(),
            should_abort=run.abort.is_set, max_seconds=run.limit_seconds(),
            on_rows=run.on_rows,
        )

    def _work_single(self, run: "_Run"):
        def on_rows(total: int) -> None:
            run.rows_read = total
            run.on_rows(total)

        try:
            run.enter("estimating")
            est = extractor.estimate(run.client, run.sql)
            run.note(self._estimate_line(est))
            self._check_budget(est, run.limits)
            run.source_rows = int(est.rows) if est.rows else None
            # Only text that passed the checks is recorded: the text the
            # extraction sends (the guard returns the same text every time).
            _src, run.rendered_query = extractor.checked_source(run.client, run.sql)
            run.enter("querying", "Query sent to the source; waiting for the first rows.")
            result = extractor.extract_to_artifact(
                run.client, run.sql, run.name, run.connection_id,
                max_rows=run.limits.max_rows, max_bytes=run.limits.max_bytes,
                should_abort=run.abort.is_set, run_id=run.run_id, config=run.config,
                previous_rows=run.previous_rows, on_rows=on_rows,
            )
            run.rendered_query = result.checked_sql
            return result
        except _PASS_THROUGH:
            raise
        except Exception as e:
            raise _SourceError(str(e)) from e

    @staticmethod
    def _estimate_line(est) -> str:
        rows, size = getattr(est, "rows", None), getattr(est, "total_bytes", None)
        if not rows:
            return "The source gave no estimate for this query."
        line = f"The source estimates {int(rows):,} rows"
        return line + (f", about {size / (1024 ** 2):,.0f} MB." if size else ".")

    def _render(self, run: "_Run", window: incremental.Window) -> str:
        return incremental.render(run.client, run.sql, run.config.cursor_column, run.cursor_kind, window)

    def _checked_source(self, run: "_Run", rendered: str) -> tuple:
        """(source, the text to send it): `rendered` as the read-only guard
        returned it. Callers send that text, never `rendered` itself."""
        src, checked = extractor.checked_source(run.client, rendered)
        if src is None:
            raise incremental.IncrementalConfigError("This connection cannot run queries.")
        return src, checked

    def _work_plan_load(self, run: "_Run") -> dict:
        """Size a load from scratch and cut it into windows. Moves no rows."""
        config = run.config
        try:
            run.enter("estimating", "Sizing the load.")
            start = incremental.parse_initial(run.cursor_kind, config.initial_value) \
                if config.initial_value else None
            whole = incremental.Window(lo=start, hi=None, include_nulls=run.wrapped and start is not None)
            rendered = self._render(run, whole)
            est = extractor.estimate(run.client, rendered)
            self._check_budget(est, run.limits)

            windows = [incremental.Window(lo=start, hi=None, include_nulls=run.wrapped)]
            total = None
            sql_source = incremental.json_window_of(run.client) is None and \
                incremental.window_writer(run.client) is None
            probe = None if not sql_source else incremental.probe_sql(
                run.sql, incremental.dialect_for(run.client), config.cursor_column, run.cursor_kind, whole)
            if probe is not None:
                try:
                    src, checked = self._checked_source(run, probe)
                    _cols, rows = src.preview(checked, 1)
                    lo, hi, total, with_cursor = rows[0][0], rows[0][1], int(rows[0][2] or 0), int(rows[0][3] or 0)
                except Exception as e:
                    # Sizing is an optimisation; a source that cannot answer
                    # it loads as one window.
                    run.note(f"Could not size the load up front ({str(e)[:200]}); loading as one window.",
                             "warning")
                else:
                    if total > run.limits.max_rows:
                        raise extractor.ExtractionRefused(
                            f"This query returns {total:,} rows, over the "
                            f"{run.limits.max_rows:,}-row limit for a custom table. "
                            f"Narrow it with a WHERE clause or a later start value."
                        )
                    if start is not None and incremental.kind_of(lo) == incremental.kind_of(start):
                        lo = max(lo, start) if _comparable(lo, start) else lo
                    windows = self._plan_windows(run, lo, hi, total)
                    if start is not None and windows:
                        first = windows[0]
                        windows[0] = incremental.Window(lo=start, hi=first.hi, include_nulls=first.include_nulls)
                    missing = total - with_cursor
                    run.note(
                        f"Source has {total:,} rows"
                        + (f" from {lo} to {hi}" if lo is not None else "")
                        + (f"; {missing:,} have no '{config.cursor_column}' value" if missing else "")
                        + f". Loading in {len(windows)} window(s)."
                    )
        except _PASS_THROUGH:
            raise
        except Exception as e:
            raise _SourceError(str(e)) from e

        part_path, key = loader.new_part(run.connection_id)
        return {
            "path": str(part_path),
            "key_enc": artifacts.encrypt_key(key),
            "definition_hash": run.definition_hash,
            "started_at": datetime.utcnow().isoformat(timespec="seconds"),
            "updated_at": datetime.utcnow().isoformat(timespec="seconds"),
            "host": socket.gethostname(),
            "failures": 0,
            "source_rows": total,
            "rows": 0,
            "windows": [{**w.to_json(), "status": "pending", "rows": None} for w in windows],
        }

    def _plan_windows(self, run: "_Run", lo, hi, total: int) -> list:
        """Windows for a load of `total` rows spanning [lo, hi]."""
        whole = [incremental.Window(lo=None, hi=None, include_nulls=run.wrapped)]
        if not incremental.can_bound_above(run.sql):
            if total > incremental.CHUNK_TARGET_ROWS:
                run.note("The query has {{since}} but no {{until}}, so it loads as one window. "
                         "Add `AND <column> < {{until}}` to load it in chunks.", "warning")
            return whole
        dialect = incremental.dialect_for(run.client)
        column, kind = run.config.cursor_column, run.cursor_kind

        def count_between(a, b) -> int:
            sql = incremental.count_sql(run.sql, dialect, column, kind, incremental.Window(lo=a, hi=b))
            src, checked = self._checked_source(run, sql)
            _cols, rows = src.preview(checked, 1)
            return int(rows[0][0] or 0)

        try:
            return incremental.plan_by_density(lo, hi, total, count_between, include_nulls=run.wrapped)
        except Exception as e:
            run.note(f"Could not measure where the rows are ({str(e)[:200]}); "
                     f"cutting the range evenly instead.", "warning")
            return incremental.plan_chunks(lo, hi, total, include_nulls=run.wrapped)

    def _work_window(self, run: "_Run", index: int) -> tuple:
        load = run.load
        window = incremental.Window.from_json(load["windows"][index])
        try:
            src, checked = self._checked_source(run, self._render(run, window))
            # Once checked and before the send: the run records the last
            # window it sent, whether or not that window loads.
            run.rendered_query = checked
            run.enter("querying", f"Window {index + 1} of {len(load['windows'])}: query sent to the source.")
            rows = loader.load_window(
                src, checked, load["path"],
                artifacts.decrypt_key(load["key_enc"]), run.name, run.run_id, self._limits(run),
                batch_rows=extractor.BATCH_ROWS, rows_before=int(load.get("rows") or 0),
                window=index,
            )
            return rows, checked
        except _PASS_THROUGH:
            raise
        except Exception as e:
            raise _SourceError(str(e)) from e

    def _work_finalize(self, run: "_Run"):
        load = run.load
        try:
            return loader.finalize(
                load["path"], artifacts.decrypt_key(load["key_enc"]), run.name, run.config,
                previous_rows=run.previous_rows, run_id=run.run_id,
            )
        except BaseException:
            loader.discard_part(load["path"])
            raise

    def _work_increment(self, run: "_Run"):
        checkpoint = incremental.decode(run.state.get("checkpoint"))
        window = incremental.incremental_window(checkpoint, run.config)
        window = incremental.align_window(run.client, run.sql, window, run.config)
        run.window_from = window.lo
        try:
            rendered = self._render(run, window)
            run.enter("estimating")
            est = extractor.estimate(run.client, rendered)
            run.note(self._estimate_line(est))
            self._check_budget(est, run.limits)
            src, checked = self._checked_source(run, rendered)
            # Once checked and before the send, so a failed increment records
            # the text it sent and a refused one records nothing.
            run.rendered_query = checked
            run.enter("querying", "Query for the rows since the last refresh sent to the source.")
            return loader.apply_increment(
                src, checked, run.previous_path, run.previous_key,
                run.name, run.connection_id, run.run_id, run.config, window, self._limits(run),
                batch_rows=extractor.BATCH_ROWS, previous_rows=run.previous_rows, wrapped=run.wrapped,
                filter_locally=not run.at_source,
            )
        except _PASS_THROUGH:
            raise
        except Exception as e:
            raise _SourceError(str(e)) from e

    # -- publish -----------------------------------------------------------

    def _next_state(self, run: "_Run", outcome, full: bool) -> Optional[dict]:
        """The row's refresh state once `outcome` is the served artifact."""
        if not run.config.incremental:
            return None
        previous = incremental.decode(run.state.get("checkpoint"))
        checkpoint = incremental.cap_checkpoint(outcome.max_cursor, datetime.utcnow())
        if not full and previous is not None and (
            checkpoint is None or (_comparable(previous, checkpoint) and previous > checkpoint)
        ):
            # An increment never moves the checkpoint backwards.
            checkpoint = previous
        last_full = datetime.utcnow().isoformat(timespec="seconds") if full else run.state.get(
            "last_full_refresh_at")
        new_state = {
            "checkpoint": incremental.encode(checkpoint),
            "definition_hash": run.definition_hash,
            "last_full_refresh_at": last_full,
        }
        if not full and run.state.get("full_refresh_retry_after"):
            new_state["full_refresh_retry_after"] = run.state["full_refresh_retry_after"]
        return new_state

    async def _publish(self, run: "_Run", res, *, full: bool) -> None:
        db, cq = run.db, run.cq
        run.enter("publishing", "Publishing the new data.")
        old_path = cq.artifact_path
        new_state = self._next_state(run, res, full)
        # Describe the columns from the catalog as it is now: a reworded
        # comment follows, an admin's edit stays, a moved definition is flagged.
        # Read the row again first so edits made while this ran are seen.
        with suppress(Exception):
            await db.refresh(cq)
        if cq.deleted_at is None and self._definition_moved(run, cq):
            await self._discard_superseded(run, res)
            return
        enriched = await self.describe_columns(
            db, run.connection, definition=cq.definition_sql or "", target=self.target_of(cq),
            columns=res.columns, previous=cq.columns, overrides=self.overrides_of(cq),
        )
        for moved in enriched.drift:
            run.note(moved["message"], "warning")
        try:
            # Conditional on the row still being live: delete takes no
            # lock, so it may have soft-deleted this table mid-extraction.
            # Swapping a reference onto a deleted row would leak the new
            # file forever (GC protects every referenced path).
            swap = await db.execute(
                update(ConnectionTable)
                .where(
                    ConnectionTable.id == cq.id,
                    ConnectionTable.deleted_at.is_(None),
                    # Still the query and name this run read (an edit
                    # committed since the check above loses the swap).
                    ConnectionTable.definition_sql == run.sql,
                    ConnectionTable.name == run.name,
                )
                .values(
                    artifact_path=res.artifact_path,
                    artifact_key_enc=artifacts.encrypt_key(res.artifact_key),
                    artifact_bytes=res.artifact_bytes,
                    columns=enriched.columns,
                    no_rows=res.row_count,
                    last_refreshed_at=datetime.utcnow(),
                    last_refresh_status="ok",
                    last_refresh_error=None,
                    last_refresh_ms=run.elapsed_ms(),
                    # The checkpoint moves in the same statement as the
                    # artifact it describes — together, or not at all.
                    refresh_state=new_state,
                )
                .execution_options(synchronize_session=False)
            )
            if swap.rowcount != 1:
                await db.rollback()
                await db.refresh(cq)
                if cq.deleted_at is None:
                    await self._discard_superseded(run, res)
                    return
                artifacts.delete_artifact(res.artifact_path)
                logger.info(
                    "custom_query.refresh.superseded_by_delete",
                    extra={"custom_query": cq.name},
                )
                await runs.finish(run.run_id, status=STATUS_CANCELLED,
                                  error="The table was deleted while it was refreshing.",
                                  events=run.take_events(), chunks=run.chunk_log())
                return
            await db.commit()
        except BaseException:
            # A commit error can be ambiguous (e.g. a lost acknowledgement).
            # Only discard the new file after a fresh DB read proves it is
            # unreferenced. If verification fails, leave it for daily GC.
            try:
                await db.rollback()
                referenced = (await db.execute(
                    select(ConnectionTable.id).where(
                        ConnectionTable.artifact_path == res.artifact_path
                    ).limit(1)
                )).first()
                if referenced is None:
                    artifacts.delete_artifact(res.artifact_path)
            except Exception:
                logger.exception("custom_query.failed_swap.cleanup_failed")
            raise

        for text_ in res.notes:
            run.note(text_, "warning")
        run.note(f"Done: {int(res.row_count or 0):,} rows in the table, "
                 f"{int(res.artifact_bytes or 0) / (1024 ** 2):,.1f} MB, in {run.elapsed_ms() / 1000:,.1f}s.")
        await runs.finish(
            run.run_id, status=STATUS_SUCCESS, events=run.take_events(), chunks=run.chunk_log(),
            phase="done",
            rows_read=res.rows_read, rows_inserted=res.rows_inserted,
            rows_updated=res.rows_updated, rows_deleted=res.rows_deleted,
            row_count=res.row_count, artifact_bytes=res.artifact_bytes,
            rendered_query=run.rendered_query, schema_fingerprint=res.schema_fingerprint,
            window_from=incremental.encode(run.window_from),
            window_to=(new_state or {}).get("checkpoint"),
        )
        run.published = True

        # DataSourceTable carries legacy copies of name/columns/no_rows that
        # the schema context reads; leaving them stale would show agents the
        # previous shape of the relation.
        try:
            await db.refresh(cq)
            # Merged into the row as it is now, in a statement of its own: the
            # admin's edits live in the same JSON and must not be overwritten
            # by a copy read before the load began.
            cq.metadata_json = self._described(cq, run.connection, enriched, cq.metadata_json)
            await db.commit()
            await db.refresh(cq)
            await self._sync_activations(db, cq)
        finally:
            # The swap is committed even if activation metadata sync fails.
            if old_path and old_path != res.artifact_path:
                artifacts.delete_artifact(old_path)

        table_events.emit(table_events.TABLE_PUBLISHED, {
            "table_id": str(cq.id), "connection_id": str(run.connection.id),
            "run_id": run.run_id, "rows": res.row_count,
            "schema_fingerprint": res.schema_fingerprint,
        })
        logger.info(
            "custom_query.refresh.ok",
            extra={
                "custom_query": cq.name,
                "rows": res.row_count,
                "ms": run.elapsed_ms(),
            },
        )

    async def _sync_activations(self, db: AsyncSession, cq: ConnectionTable) -> None:
        rows = (
            await db.execute(
                select(DataSourceTable).where(
                    DataSourceTable.connection_table_id == str(cq.id)
                )
            )
        ).scalars().all()
        for r in rows:
            r.name = cq.name
            r.columns = cq.columns or []
            r.no_rows = cq.no_rows or 0
        if rows:
            await db.commit()

    async def scheduled_refresh(self, connection_id: str, cq_id: str,
                                trigger: str = TRIGGER_SCHEDULE) -> None:
        """APScheduler entry point. Owns its own session.

        The job store is shared, so every worker fires this tick; the claim
        keeps the losers from queueing behind the winner's full scan (or
        repeating it when it is fast).
        """
        from app.core.scheduler import claim_scheduled_run
        from app.dependencies import async_session_maker

        claim = self._resume_job_id(cq_id) if trigger == TRIGGER_RESUME else self._job_id(cq_id)
        if not await asyncio.to_thread(claim_scheduled_run, claim):
            return
        async with async_session_maker() as db:
            conn = (
                await db.execute(
                    select(Connection).where(Connection.id == connection_id)
                )
            ).scalar_one_or_none()
            cq = (
                await db.execute(
                    select(ConnectionTable).where(
                        ConnectionTable.id == cq_id,
                        ConnectionTable.deleted_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            if not conn or not cq:
                self._unschedule(cq_id)
                return
            if trigger != TRIGGER_RESUME and cq.refresh_schedule_mode == SCHEDULE_NONE:
                # A job left over from before the table was set to "no schedule"
                # (another replica, an older version): it has nothing to do.
                self._unschedule(cq_id)
                return
            try:
                # Queued like any other refresh: it can be stopped, is watched
                # and is retried. A table already refreshing keeps its run.
                from app.services import custom_table_jobs as jobs

                queued = await self.submit(db, conn, cq, trigger=trigger)
                # The scheduler's call ends when the refresh does, as it
                # always has; the job itself does not depend on this wait.
                await jobs.wait(queued["id"])
            except Exception as e:
                logger.error(
                    "custom_query.scheduled_refresh.failed",
                    extra={"custom_query": cq_id, "error": str(e)},
                )

    def _job_id(self, cq_id: str) -> str:
        return job_id_for(cq_id)

    @staticmethod
    def _resume_job_id(cq_id: str) -> str:
        return f"custom_query_resume_{cq_id}"

    def _schedule_resume(self, connection_id: str, cq_id: str, delay_seconds: int = 5) -> None:
        """Continue a paused load soon, rather than at the table's next
        scheduled refresh (which may be a day away)."""
        try:
            scheduler.add_job(
                func=self.scheduled_refresh,
                trigger="date",
                run_date=datetime.utcnow() + timedelta(seconds=delay_seconds),
                timezone="UTC",
                id=self._resume_job_id(cq_id),
                args=[connection_id, cq_id],
                kwargs={"trigger": TRIGGER_RESUME},
                replace_existing=True,
                misfire_grace_time=3600,
            )
        except Exception as e:
            logger.error("custom_query.resume_schedule_failed",
                         extra={"custom_query": cq_id, "error": str(e)})

    def _unschedule_resume(self, cq_id: str) -> None:
        try:
            scheduler.remove_job(job_id=self._resume_job_id(cq_id))
        except (JobLookupError, Exception):
            pass

    @staticmethod
    def validate_schedule(mode: str, interval_minutes, at_time, cron) -> Optional[str]:
        """The schedule the admin sent, checked; returns the cron to store
        (normalized, or None when the mode does not use one). A 400 when the
        mode is unknown or its own field is missing or malformed.

        'none' means the table is loaded once (on create) and then only when
        someone asks for it: no scheduler job at all."""
        if mode not in SCHEDULE_MODES:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown refresh schedule '{mode}': use one of {', '.join(SCHEDULE_MODES)}")
        if mode == SCHEDULE_CRON:
            expression = " ".join((cron or "").split())
            if not expression:
                raise HTTPException(status_code=400, detail="A cron schedule needs a cron expression")
            if len(expression.split()) != 5:
                raise HTTPException(
                    status_code=400,
                    detail="The cron expression needs 5 fields: minute hour day month weekday")
            from app.services.dashboard_refresh import parse_cron
            try:
                parse_cron(expression)
            except (ValueError, TypeError) as e:
                raise HTTPException(status_code=400, detail=f"Invalid cron expression: {e}")
            return expression
        if mode == SCHEDULE_TIME:
            hh, _, mm = (at_time or "").partition(":")
            if not (hh.isdigit() and mm.isdigit() and int(hh) < 24 and int(mm) < 60):
                raise HTTPException(status_code=400, detail="A daily schedule needs a time as HH:MM")
        if mode == SCHEDULE_INTERVAL and interval_minutes is not None and int(interval_minutes) < 1:
            raise HTTPException(status_code=400, detail="The refresh interval must be at least 1 minute")
        return None

    def _schedule(self, connection_id: str, cq: ConnectionTable, timezone: str = "UTC") -> None:
        self._unschedule(cq.id)
        try:
            if cq.refresh_schedule_mode == SCHEDULE_NONE:
                # Loaded once; refreshed only from "Refresh now".
                return
            if cq.refresh_schedule_mode == SCHEDULE_CRON and cq.refresh_cron:
                from app.services.dashboard_refresh import parse_cron

                fields = parse_cron(cq.refresh_cron)
                if fields is None:
                    return
                scheduler.add_job(
                    func=self.scheduled_refresh,
                    trigger="cron",
                    # The admin's 08:00 is 08:00 in the organization's timezone.
                    timezone=timezone or "UTC",
                    id=self._job_id(cq.id),
                    args=[connection_id, cq.id],
                    replace_existing=True,
                    # Spread replicas and tables that share a schedule, but never by more
                    # than a minute-level cron could tolerate.
                    jitter=60 if fields.get("minute", "").startswith("*") else 300,
                    **fields,
                )
                return
            if cq.refresh_schedule_mode == "time" and cq.refresh_at_time:
                hh, mm = cq.refresh_at_time.split(":")
                scheduler.add_job(
                    func=self.scheduled_refresh,
                    trigger="cron",
                    hour=int(hh),
                    minute=int(mm),
                    # "Daily at 03:00" means 03:00 where the admin lives.
                    timezone=timezone or "UTC",
                    id=self._job_id(cq.id),
                    args=[connection_id, cq.id],
                    replace_existing=True,
                    jitter=300,
                )
            else:
                minutes = int(cq.refresh_interval_minutes or 60)
                scheduler.add_job(
                    func=self.scheduled_refresh,
                    trigger="interval",
                    minutes=max(1, minutes),
                    id=self._job_id(cq.id),
                    args=[connection_id, cq.id],
                    replace_existing=True,
                    # Jitter so replicas don't stampede the source on the same tick.
                    jitter=min(300, max(1, minutes) * 6),
                )
        except Exception as e:
            logger.error(
                "custom_query.schedule_failed",
                extra={"custom_query": cq.id, "error": str(e)},
            )

    def next_run_at(self, cq_id: str):
        """When the next scheduled refresh fires."""
        return next_run_at(cq_id)

    def _unschedule(self, cq_id: str) -> None:
        try:
            scheduler.remove_job(job_id=self._job_id(cq_id))
        except (JobLookupError, Exception):
            pass

    # -- serving -----------------------------------------------------------

    @staticmethod
    def build_fast_client(
        rows: list[ConnectionTable],
        connection_name: str = "",
        identity: Optional[rls.Identity] = None,
    ) -> Optional[FastQueryClient]:
        """Assemble a FastQueryClient from ACTIVATED custom tables.

        Two authorization boundaries meet here, and they are different things.

        *Which relations* the agent may name is the caller's filtering: a
        relation absent from `rows` cannot be named in DuckDB at all.

        *Which rows* it sees is `identity`. It is a required argument in
        practice — passing None means ANONYMOUS, and ANONYMOUS gets nothing
        from any relation with `rls_enabled`. That has to be the default,
        because the alternative (None means trusted) turns every background
        path that forgot to thread a user into a full-table leak.
        """
        who = identity or rls.ANONYMOUS
        relations = []
        for r in rows:
            if not r.artifact_path or not r.artifact_key_enc:
                continue
            try:
                key = artifacts.decrypt_key(r.artifact_key_enc)
            except Exception as e:
                logger.error(
                    "custom_query.key_decrypt_failed",
                    extra={"custom_query": r.name, "error": str(e)},
                )
                continue
            relations.append(
                FastRelation(
                    name=r.name,
                    artifact_path=r.artifact_path,
                    artifact_key=key,
                    columns=r.columns or [],
                    as_of=r.last_refreshed_at.isoformat(timespec="minutes")
                    if r.last_refreshed_at
                    else None,
                    row_count=r.no_rows or 0,
                    description=r.description,
                    rls_filter=CustomQueryService.compile_rls(r, who),
                )
            )
        if not relations:
            return None
        return FastQueryClient(relations, connection_name=connection_name)

    # -- row-level security ----------------------------------------------

    async def set_rls(
        self,
        db: AsyncSession,
        cq: ConnectionTable,
        *,
        rls_enabled: bool,
        rls_mode: str = rls.MODE_ATTRIBUTE,
        rls_policy: Optional[dict] = None,
        rls_default_deny: bool = True,
    ) -> ConnectionTable:
        """Store a row policy, rejecting one that cannot mean what it says.

        Save-time validation is not the enforcement boundary — the relation's
        columns can change under a saved policy, and `compile_policy` denies in
        that case. It exists so an admin learns about a typo when they press
        Save rather than by wondering why a report came back empty.
        """
        if rls_enabled or cq.rls_enabled:
            self.ensure_rls_licensed()
        if rls_enabled:
            columns = _column_names(cq)
            try:
                rls.validate_policy(rls_policy, rls_mode, columns)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))

        cq.rls_enabled = bool(rls_enabled)
        cq.rls_mode = rls_mode if rls_enabled else None
        cq.rls_policy = rls_policy if rls_enabled else None
        cq.rls_default_deny = bool(rls_default_deny)
        await db.commit()
        await db.refresh(cq)
        return cq

    async def set_cls(
        self,
        db: AsyncSession,
        cq: ConnectionTable,
        *,
        cls_enabled: bool,
        cls_policy: Optional[dict] = None,
    ) -> ConnectionTable:
        """Store a column policy, rejecting one that cannot mean what it says.

        Its own method and route, parallel to `set_rls`: enabling column
        security is a security-relevant change and is audited on its own, so it
        cannot ride along inside an unrelated edit. Save-time validation is a
        convenience, not the enforcement boundary — the relation's columns can
        change under a saved policy and `compile_column_policy` copes.
        """
        if cls_enabled or cq.cls_enabled:
            self.ensure_cls_licensed()
        if cls_enabled:
            columns = _column_names(cq)
            # Normalise before validating AND storing, so a name is compared the
            # same way everywhere: `" Email"` from an API write is stored as
            # `Email` rather than kept raw and silently matching nothing at
            # compile time (compile strips too, but storing clean is clearer).
            cls_policy = _normalize_cls_policy(cls_policy)
            try:
                rls.validate_column_policy(cls_policy, columns)
                cls_policy["reviewed_columns"] = list(columns)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))

        cq.cls_enabled = bool(cls_enabled)
        cq.cls_policy = cls_policy if cls_enabled else None
        await db.commit()
        await db.refresh(cq)
        return cq

    async def preview_as_user(
        self,
        db: AsyncSession,
        organization,
        cq: ConnectionTable,
        target_user_id: str,
        *,
        overrides: Optional[dict] = None,
        limit: int = 50,
    ) -> dict:
        """Show the rows `target_user_id` would get, and why.

        The single best safeguard against a policy that reads correctly and
        behaves wrongly: an admin can see one specific person's slice before
        anyone depends on it. `overrides` lets that happen against an *unsaved*
        policy, so the check comes before the commit rather than after.

        This reads the materialized artifact through exactly the same
        `FastQueryClient` path an agent uses. A separate "simulation" that
        applied the filter differently would be able to disagree with reality,
        which is the one thing a preview must not do.
        """
        self.ensure_rls_licensed()

        from app.models.user import User as UserModel
        from app.services.rls_identity_service import resolve_identity

        target = (await db.execute(
            select(UserModel).where(UserModel.id == str(target_user_id))
        )).scalars().first()
        if target is None:
            raise HTTPException(status_code=404, detail="No such member")

        if not cq.artifact_path:
            raise HTTPException(
                status_code=400,
                detail="This query has not been materialized yet — refresh it first.",
            )

        identity = await resolve_identity(db, target, str(organization.id))

        # Apply the unsaved policy to an in-memory copy, never to the row.
        probe = _RlsProbe(cq, overrides or {})
        rls_filter = self.compile_rls(probe, identity)

        client = self.build_fast_client([cq], connection_name="")
        if client is None:
            raise HTTPException(
                status_code=400, detail="This query has no readable artifact."
            )
        client.relations[0].rls_filter = rls_filter

        safe = cq.name.replace('"', '""')
        try:
            df = await asyncio.to_thread(
                client.execute_query, f'SELECT * FROM "{safe}" LIMIT {int(limit)}'
            )
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Preview failed: {e}")

        f = rls_filter
        visible = set(str(c) for c in df.columns)
        hidden_columns = [
            c for c in _column_names(cq) if c is not None and c not in visible
        ]
        # Row and column verdicts are reported SEPARATELY and never conflated:
        # a row deny (`deny_all`) is not a "no columns" state, and an all-columns
        # deny (`column_denied`) is not row filtering. The UI branches on each.
        allowed_cols = getattr(f, "allowed_columns", None) if f is not None else None
        return {
            "columns": [{"name": c, "dtype": str(df[c].dtype)} for c in df.columns],
            "rows": [
                [_jsonable(v) for v in row]
                for row in df.astype(object).where(df.notna(), None).values.tolist()
            ],
            "row_limit": limit,
            # Rows (the RLS tab's verdict):
            "filtered": bool(f is not None and f.is_row_filtered and not f.deny_all),
            "denied": bool(f is not None and f.deny_all),
            "column": getattr(f, "column", None),
            "allowed_values": list(getattr(f, "allowed_values", None) or []),
            # Columns (the CLS tab's verdict):
            "column_filtered": bool(isinstance(allowed_cols, list) and allowed_cols != []),
            "column_denied": bool(f is not None and f.column_denied),
            "hidden_columns": hidden_columns,
            "reason": getattr(f, "reason", "") or "no policy",
        }

    @staticmethod
    def compile_rls(row: ConnectionTable, identity: rls.Identity) -> Optional[rls.Filter]:
        """The full relation filter — rows AND columns — for `identity`.

        Returns None only when neither row nor column security is enabled;
        otherwise a single `Filter` carrying whichever halves apply, so the one
        enforcement point in `_register_relation` has everything it needs.

        Deliberately NOT license-checked: a saved policy is enforced whether or
        not the enterprise license is still active. Skipping the filter on a
        lapsed license would turn a billing event into a data leak.
        """
        rls_on = bool(getattr(row, "rls_enabled", False))
        cls_on = bool(getattr(row, "cls_enabled", False))
        if not rls_on and not cls_on:
            return None

        available = _column_names(row)

        if rls_on:
            f = rls.compile_policy(
                row.rls_policy,
                identity,
                available_columns=available,
                default_deny=bool(getattr(row, "rls_default_deny", True)),
                mode=getattr(row, "rls_mode", None) or rls.MODE_ATTRIBUTE,
            )
        else:
            # Columns restricted, rows not: start from an unrestricted-rows filter
            # and layer the projection on. A denied *row* policy already means no
            # rows, so there is no point compiling columns on top of it.
            f = rls.Filter(reason="no row policy")

        if cls_on:
            allowed_columns = rls.compile_column_policy(
                row.cls_policy, identity, available_columns=available
            )
            if allowed_columns is not None:
                # A list projects; an empty list is a COLUMN-level deny — kept
                # distinct from `deny_all` (rows) so a preview labels each
                # correctly. `Filter.column_denied` / `is_empty` read it.
                f.allowed_columns = allowed_columns
                if not allowed_columns:
                    # Every column restricted and none granted → a COLUMN deny.
                    # Signalled by allowed_columns==[] (read via Filter.column_denied
                    # / is_empty), NOT by deny_all, so the RLS and CLS previews each
                    # label their own verdict instead of a column deny showing as a
                    # row deny. Enforcement still serves an empty relation.
                    f.reason = (
                        (f.reason + "; " if f.reason else "")
                        + "no columns are visible to this user"
                    )
        return f


class _RlsProbe:
    """A stand-in that answers RLS questions from unsaved values.

    `preview_as_user` must be able to try a policy the admin has not committed.
    Mutating the ORM row and rolling back would work until something else in
    the session flushed first; a read-only shim cannot.
    """

    __slots__ = ("_row", "_over")

    def __init__(self, row, overrides: dict):
        self._row = row
        self._over = {k: v for k, v in (overrides or {}).items() if v is not None}

    def __getattr__(self, name):
        if name in self._over:
            return self._over[name]
        return getattr(self._row, name)


def _column_names(cq) -> list:
    """The materialized column names of a custom table.

    One definition, used by `set_rls`, `set_cls`, `compile_rls` and the preview,
    so an RLS/CLS policy is always validated and compiled against the same list.
    """
    return [c.get("name") for c in (getattr(cq, "columns", None) or []) if isinstance(c, dict)]


def _normalize_cls_policy(policy):
    """Strip column names in a column policy so they compare consistently.

    Returns a new dict; leaves a falsy/non-dict policy untouched. Applied at save
    time so stored `restricted_columns` / grant `columns` never carry stray
    whitespace that would match nothing at compile time.
    """
    if not isinstance(policy, dict):
        return policy
    out = dict(policy)
    out["restricted_columns"] = [
        str(c).strip() for c in (policy.get("restricted_columns") or []) if str(c).strip()
    ]
    grants = []
    for g in (policy.get("grants") or []):
        if not isinstance(g, dict):
            grants.append(g)
            continue
        ng = dict(g)
        if "columns" in ng:
            ng["columns"] = [str(c).strip() for c in (ng.get("columns") or []) if str(c).strip()]
        grants.append(ng)
    out["grants"] = grants
    return out


def _jsonable(v):
    """Preview rows go straight to JSON; Decimal/datetime/bytes need coercing."""
    import datetime as _dt
    import decimal

    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (_dt.datetime, _dt.date, _dt.time)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        return v.decode("utf-8", "replace")
    return str(v)


custom_query_service = CustomQueryService()
