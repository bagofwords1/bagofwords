from app.services.fabric_company_policy import bind_company_reader
from app.data_sources.client_parameters import merge_client_credentials, filter_client_parameters
import asyncio
import copy
import logging
import os

from app.models.connection import RUNTIME_CONFIG_KEYS
from app.models.user import User

logger = logging.getLogger(__name__)
from app.models.organization import Organization
from app.models.data_source import DataSource
from app.errors import AppError, ErrorCode
from app.errors.redact import redact_error
from app.core.egress import acheck_connection_params as _acheck_connection_destination
from app.schemas.data_source_registry import (
    list_available_data_sources,
    config_schema_for,
    resolve_client_class,
    tool_provider_types,
)


def _ds_is_connector(d) -> bool:
    """True when the data source is a connector (each person's own account or
    tools), not an agent — see app/services/data_source_kind.py."""
    from app.services.data_source_kind import is_connector
    return is_connector(d)


def _ds_kind(d) -> str:
    from app.services.data_source_kind import data_source_kind
    return data_source_kind(d)


def _conn_connector_key(conn):
    """The preset key (e.g. 'notion', 'monday') for a single connection so the UI
    can render the provider's icon (even though the connection type is just
    'mcp'). Read from config.catalog_key, else matched by server_url against the
    mcp presets. None if not a known preset connector."""
    import json as _json
    try:
        from app.schemas.data_source_registry import mcp_presets
        by_url = {p["server_url"]: p["key"] for p in mcp_presets() if p.get("server_url")}
    except Exception:
        by_url = {}
    cfg = getattr(conn, "config", None)
    if isinstance(cfg, str):
        try:
            cfg = _json.loads(cfg)
        except Exception:
            cfg = {}
    cfg = cfg or {}
    if cfg.get("catalog_key"):
        return cfg["catalog_key"]
    if cfg.get("server_url") in by_url:
        return by_url[cfg["server_url"]]
    return None


def _conn_icon(conn):
    """Admin-chosen icon token for a connection (config.icon, e.g. 'emoji:🧭').
    Stored in the JSON config so no migration is needed; None when unset."""
    import json as _json
    cfg = getattr(conn, "config", None)
    if isinstance(cfg, str):
        try:
            cfg = _json.loads(cfg)
        except Exception:
            cfg = {}
    icon = (cfg or {}).get("icon")
    return icon if isinstance(icon, str) and icon else None


def _ds_connector_key(d):
    """The preset key for a data source — the first connection that resolves to a
    known connector. None if none do."""
    for c in (getattr(d, "connections", None) or []):
        key = _conn_connector_key(c)
        if key:
            return key
    return None


def _unprobed_model(metadata, unprobed_dataset_ids) -> bool:
    """True when this overlay row's semantic model is one the crawl did not
    settle this identity's access to (matched by dataset id, never by name)."""
    pbi = (metadata or {}).get("powerbi") if isinstance(metadata, dict) else None
    ds_id = pbi.get("datasetId") if isinstance(pbi, dict) else None
    return bool(ds_id) and str(ds_id) in unprobed_dataset_ids
from app.models.user_data_source_credentials import UserDataSourceCredentials
from app.models.data_source_membership import DataSourceMembership, PRINCIPAL_TYPE_USER
from app.models.metadata_resource import MetadataResource
from app.models.metadata_indexing_job import MetadataIndexingJob, IndexingJobStatus
from app.models.git_repository import GitRepository

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class _UncommittedInSession(Exception):
    """A row the parallel overlay sync could not see from a fresh session.

    Raised so the caller falls back to its own session rather than reporting a
    spurious failure for a data source that simply has not been committed yet.
    """
from sqlalchemy.future import select
from app.schemas.data_source_schema import (
    DataSourceCreate, DataSourceSchema, DataSourceUpdate,
    DataSourceMembershipSchema, DataSourceMembershipCreate, DataSourceListItemSchema, ConnectionEmbedded,
)
from app.schemas.metadata_resource_schema import MetadataResourceSchema

from pydantic import BaseModel
from app.ai.agents.data_source.data_source import DataSourceAgent
from fastapi import HTTPException

import uuid
import json
from datetime import datetime

from sqlalchemy import delete, update, or_, and_, func, exists, false as sa_false
from sqlalchemy.exc import IntegrityError
from app.schemas.datasource_table_schema import DataSourceTableSchema
from app.models.datasource_table import DataSourceTable  # Add this import at the top of the file
from app.models.user_data_source_overlay import UserDataSourceTable as UserOverlayTable, UserDataSourceColumn as UserOverlayColumn
from app.models.webhook_data_source_association import webhook_data_source_association
from app.models.project import project_data_source_association
from app.models.eval import TestSuite

from typing import List, Dict, Any, Optional
from sqlalchemy.orm import selectinload, lazyload
from app.services.instruction_service import InstructionService
from app.services.table_preview_service import is_previewable_table
from app.schemas.instruction_schema import InstructionCreate
from app.core.telemetry import telemetry
from app.ee.audit.service import audit_service


# SQLSTATEs that mean another operation held the rows, not that the unlink is
# wrong: lock_not_available (lock_timeout), query_canceled (statement_timeout),
# deadlock_detected, serialization_failure. Retrying later succeeds.
_BUSY_SQLSTATES = frozenset({"55P03", "57014", "40P01", "40001"})


def _db_error_facts(exc: BaseException) -> dict:
    """SQLSTATE, constraint and table of a database error, when the driver
    reports them (asyncpg, psycopg). Names only: never values or row data."""
    from sqlalchemy.exc import DBAPIError

    facts: dict = {}
    if not isinstance(exc, DBAPIError):
        return facts
    candidates = [exc.orig, getattr(exc.orig, "__cause__", None)]
    diag = getattr(exc.orig, "diag", None)  # psycopg
    if diag is not None:
        candidates.append(diag)
    for obj in candidates:
        if obj is None:
            continue
        for key, attrs in (
            ("sqlstate", ("sqlstate", "pgcode")),
            ("constraint", ("constraint_name",)),
            ("table", ("table_name",)),
        ):
            if key in facts:
                continue
            for attr in attrs:
                value = getattr(obj, attr, None)
                if isinstance(value, str) and value:
                    facts[key] = value
                    break
    return facts


def _unlink_error(exc: BaseException, stage: str, data_source_id: str, connection_id: str) -> AppError:
    """The typed error for an unlink that failed at ``stage``. The reason holds
    the exception class and database facts (SQLSTATE, constraint, table) and
    never the driver's message, which can quote row values."""
    from app.errors import ErrorCode

    facts = _db_error_facts(exc)
    message = str(getattr(exc, "orig", None) or exc).lower()
    busy = facts.get("sqlstate") in _BUSY_SQLSTATES or "database is locked" in message
    logger.exception(
        "Unlinking connection %s from agent %s failed at stage %s (%s)",
        connection_id, data_source_id, stage, "busy" if busy else "error",
    )
    if busy:
        return AppError(
            ErrorCode.DATA_SOURCE_UNLINK_BUSY,
            "The connection could not be unlinked because another operation is using "
            f"this agent's tables (stage: {stage}). Nothing was changed. Try again in a few minutes.",
            status_code=409,
            params={"stage": stage},
        )
    origin = getattr(exc, "orig", None)
    error_class = type(getattr(origin, "__cause__", None) or origin or exc).__name__
    parts = [error_class]
    if facts.get("sqlstate"):
        parts.append(f"SQLSTATE {facts['sqlstate']}")
    if facts.get("constraint"):
        parts.append(f"constraint {facts['constraint']}")
    if facts.get("table"):
        parts.append(f"table {facts['table']}")
    reason = ", ".join(parts)
    return AppError(
        ErrorCode.DATA_SOURCE_UNLINK_FAILED,
        f"The connection could not be unlinked (stage: {stage}; {reason}). Nothing was changed.",
        status_code=500,
        params={"stage": stage, "reason": reason},
    )


def normalize_overlay_fks(fks) -> list:
    """Serialize a table's foreign keys into JSON-storable dicts.

    fks may arrive as pydantic ForeignKey objects (from a Table prompt
    formatter) whose nested TableColumn values are NOT JSON serializable.
    Persisting them into DataSourceTable.fks (a JSON column) raised "Object of
    type ForeignKey is not JSON serializable" and aborted the entire per-user
    overlay upsert for any dataset with relationships — so a delegated Power BI
    / Fabric model with FKs could never build an overlay. Dicts pass through.
    """
    out = []
    for fk in (fks or []):
        if isinstance(fk, dict):
            out.append(fk)
        elif hasattr(fk, "model_dump"):
            out.append(fk.model_dump(mode="json"))
        elif hasattr(fk, "dict"):
            out.append(fk.dict())
    return out


# First-read overlay warming is per (data source, user, connection), and a
# connection the user legitimately sees nothing on writes no rows — so "has no
# rows" can never mean "already warmed". These remember the attempt instead, so
# such a connection is re-crawled once per window rather than on every read.
# Process-local and best-effort: a restart or a second worker just re-attempts.
_WARM_ATTEMPTS: dict[tuple, float] = {}
_WARM_RETRY_S = 300.0
_WARM_ATTEMPTS_MAX = 10000


# Every table holding a foreign key to data_sources whose database rule does
# not delete or null it on its own (no ON DELETE CASCADE / SET NULL) must be
# listed in exactly one of these, or deleting an agent stops on that key —
# after the delete has already removed the agent's instructions and saved
# queries. tests/unit/test_agent_delete_covers_every_reference.py enforces it.
#
# Cleared by delete_data_source (explicitly, or via an ORM relationship on
# DataSource that deletes the rows):
AGENT_DELETE_CLEARS = frozenset({
    "data_source_file_association",      # DataSource.files (secondary)
    "data_source_memberships",           # explicit delete
    "datasource_tables",                 # delete_data_source_tables (+ retry)
    "dream_runs",                        # explicit delete (nightly-learning log)
    "entity_data_source_association",    # _delete_agent_scoped_entities
    "git_repositories",                  # explicit delete
    "harness_data_sources",              # explicit detach (Harness-side M2M)
    "instruction_data_source_association",  # _delete_agent_scoped_instructions
    "instruction_directories",           # _delete_agent_scoped_instructions
    "metadata_indexing_jobs",            # explicit delete
    "metadata_resources",                # explicit delete
    "project_data_source_association",   # explicit detach (Project-side M2M)
    "prompt_data_source_association",    # DataSource.prompts (secondary)
    "report_data_source_association",    # DataSource.reports (secondary)
    "table_feedback_events",             # DataSource.table_feedback_events (cascade)
    "table_stats",                       # DataSource.table_stats (cascade)
    "table_usage_events",                # DataSource.table_usage_events (cascade)
    "user_data_source_credentials",      # explicit delete
    "webhook_data_source_association",   # explicit detach (Webhook-side M2M)
})


# DataSource relationships whose rows delete_data_source removes in bulk.
_AGENT_BULK_CLEARED_COLLECTIONS = (
    "tables", "table_stats", "table_usage_events", "table_feedback_events",
    "metadata_resources", "metadata_indexing_jobs",
)


def catalog_row_child_models():
    """Models with a foreign key to datasource_tables that its database rule
    does not delete or null (no ON DELETE CASCADE / SET NULL).

    delete_data_source_tables removes catalog rows with one set-based DELETE,
    bypassing the ORM cascade, so it clears these first. A new such model must
    be added here; tests/unit/test_agent_delete_covers_every_reference.py
    enforces it.

    Table usage events are not among them: their link is ON DELETE SET NULL
    and the event outlives the catalog row (its ``table_fqn`` stays), so a
    schema change can still find the published dashboards that read a
    dropped table (app/services/dashboard_usage.py).
    """
    from app.models.table_stats import TableStats
    from app.models.table_feedback_event import TableFeedbackEvent
    return (TableStats, TableFeedbackEvent)


def agent_history_models():
    """The agent's table stats and usage/feedback history, keyed by
    ``data_source_id``: deleted with the agent (delete_data_source step 4b)."""
    from app.models.table_stats import TableStats
    from app.models.table_usage_event import TableUsageEvent
    from app.models.table_feedback_event import TableFeedbackEvent
    return (TableStats, TableUsageEvent, TableFeedbackEvent)

# Deliberately left pointing at the deleted id: history, and no database-level
# constraint (the model declares a ForeignKey, the migration never created it).
AGENT_DELETE_KEEPS = frozenset({
    "llm_usage_records",                 # b1c2d3e4f5a6 adds the column without an FK
})



def _invalidate_agent_schema_cache(organization) -> None:
    """Drop the org's cached agent schema context after a table/column
    selection change. ContextHub caches the built schema for minutes; without
    this the planner kept answering from the previous selection (a column the
    manager just hid, or a table just deselected) until the TTL ran out."""
    try:
        from app.ai.context.context_hub import invalidate_schema_cache
        invalidate_schema_cache(str(organization.id) if organization is not None else None)
    except Exception:
        logger.debug("schema cache invalidation skipped", exc_info=True)


# construct_clients' default for `row_filter_user`: row-level security filters
# for the credential user. A sentinel, because None already means anonymous.
SAME_AS_CURRENT_USER = object()


def _visible_column_stats(stats_by_col, columns):
    """Column usage limited to the columns the caller is shown (a reader never
    learns the name of a column the agent manager hid)."""
    if not stats_by_col:
        return None
    visible = {str((c or {}).get("name") or "").lower() for c in (columns or []) if isinstance(c, dict)}
    out = {k: v for k, v in stats_by_col.items() if k.lower() in visible}
    return out or None


def _identity_id(row) -> str | None:
    """A loaded row's primary key, read without touching the database (an
    expired row would lazy-load it: MissingGreenlet under asyncpg)."""
    if row is None:
        return None
    from sqlalchemy import inspect as sa_inspect
    try:
        identity = sa_inspect(row).identity
    except Exception:
        identity = None
    return str(identity[0]) if identity else None


class DataSourceService:

    def __init__(self):
        self.last_discovery_diagnostics = []

    async def _bulk_connection_aux(
        self,
        db: AsyncSession,
        data_sources: list,
        *,
        defer_indexing_events: bool = False,
        include_table_counts: bool = True,
    ):
        """Precompute the per-connection indexing rows and table counts for MANY
        data sources in a handful of grouped queries.

        The list endpoints (e.g. the agents sidebar, especially the admin
        "show all" view) build a ConnectionEmbedded for every connection of
        every data source. Done naively that issues one latest-indexing query
        per data source plus one (or two) table-count queries per connection —
        an N+1 whose cost grows with the number of agents, which is exactly what
        makes "show all" slow. This batches all of it into three queries and
        returns maps keyed by (data source id, connection id) / data source id
        for ``_build_connections_list`` to read.

        ``defer_indexing_events`` skips loading each indexing row's
        ``events_json`` (up to 200 log entries per connection) — pass it from
        list callers that also pass ``include_indexing_events=False`` to
        ``_build_connections_list``, so the event logs are neither fetched nor
        serialized.

        ``include_table_counts=False`` skips the two count queries entirely.
        They are aggregates over ``datasource_tables`` — the org's whole
        catalog, which is the largest table in a connection-heavy workspace —
        so they cost one full scan per request no matter how few agents come
        back. Callers whose response nobody reads a count from (the agent
        picker in the prompt box, the mention menu) should skip them; the
        connections then report ``table_count = None``, which is honestly "not
        counted" rather than a zero that reads as an empty catalog.
        """
        from sqlalchemy.orm import defer
        from app.models.connection_indexing import ConnectionIndexing
        from app.models.connection_table import ConnectionTable

        conn_ids = [str(c.id) for d in data_sources for c in (getattr(d, "connections", None) or [])]
        ds_ids = [str(d.id) for d in data_sources]
        indexing_by_conn: dict = {}
        table_count_by_conn: dict = {}
        legacy_count_by_ds: dict = {}
        if not conn_ids:
            return indexing_by_conn, table_count_by_conn, legacy_count_by_ds

        # Latest indexing row per connection (portable MAX(created_at) join).
        # Restricted to the ORG-shared run (`user_id IS NULL`): per-user catalog
        # syncs also live in this table, and one member's OneDrive sync is not
        # the data source's state — nor anyone else's business.
        try:
            latest_subq = (
                select(
                    ConnectionIndexing.connection_id,
                    func.max(ConnectionIndexing.created_at).label("max_created"),
                )
                .where(
                    ConnectionIndexing.connection_id.in_(conn_ids),
                    ConnectionIndexing.user_id.is_(None),
                )
                .group_by(ConnectionIndexing.connection_id)
                .subquery()
            )
            latest_stmt = select(ConnectionIndexing).where(
                ConnectionIndexing.user_id.is_(None)
            ).join(
                latest_subq,
                (ConnectionIndexing.connection_id == latest_subq.c.connection_id)
                & (ConnectionIndexing.created_at == latest_subq.c.max_created),
            )
            if defer_indexing_events:
                latest_stmt = latest_stmt.options(defer(ConnectionIndexing.events_json))
            rows = await db.execute(latest_stmt)
            for idx in rows.scalars().all():
                indexing_by_conn[str(idx.connection_id)] = idx
        except Exception:
            logger.exception("indexing.bulk_lookup_failed_multi")

        if not include_table_counts:
            return indexing_by_conn, None, None

        # Active table count grouped by (data source, connection) — one query
        # for all connections. Keyed by the pair so a connection shared by two
        # selected agents doesn't report the sum of both agents' tables.
        try:
            count_rows = await db.execute(
                select(
                    DataSourceTable.datasource_id,
                    ConnectionTable.connection_id,
                    func.count(DataSourceTable.id),
                )
                .select_from(DataSourceTable)
                .join(ConnectionTable, DataSourceTable.connection_table_id == ConnectionTable.id)
                .where(
                    DataSourceTable.datasource_id.in_(ds_ids),
                    DataSourceTable.is_active == True,
                    ConnectionTable.connection_id.in_(conn_ids),
                )
                .group_by(DataSourceTable.datasource_id, ConnectionTable.connection_id)
            )
            for dsid, cid, cnt in count_rows.all():
                table_count_by_conn[(str(dsid), str(cid))] = cnt or 0
        except Exception:
            logger.exception("table_count.bulk_lookup_failed")

        # Legacy fallback: active tables with no connection_table link, per data source.
        try:
            legacy_rows = await db.execute(
                select(DataSourceTable.datasource_id, func.count(DataSourceTable.id))
                .where(
                    DataSourceTable.datasource_id.in_(ds_ids),
                    DataSourceTable.is_active == True,
                    DataSourceTable.connection_table_id == None,
                )
                .group_by(DataSourceTable.datasource_id)
            )
            for dsid, cnt in legacy_rows.all():
                legacy_count_by_ds[str(dsid)] = cnt or 0
        except Exception:
            logger.exception("legacy_table_count.bulk_lookup_failed")

        return indexing_by_conn, table_count_by_conn, legacy_count_by_ds

    async def _build_connections_list(
        self,
        db: AsyncSession,
        data_source: DataSource,
        current_user: User = None,
        live_test: bool = False,
        indexing_by_conn: dict | None = None,
        table_count_by_conn: dict | None = None,
        legacy_count_by_ds: dict | None = None,
        include_indexing_events: bool = True,
        include_table_counts: bool = True,
        include_config: bool = True,
        cred_index=None,  # connection_identity.UserCredentialIndex
    ) -> List[ConnectionEmbedded]:
        """
        Build list of ConnectionEmbedded from all connections of a DataSource.
        Includes user_status if current_user is provided.

        ``indexing_by_conn`` / ``table_count_by_conn`` / ``legacy_count_by_ds``
        are optional precomputed maps. List endpoints that build many data
        sources at once (e.g. the agents sidebar "show all" view) pass these in
        so the latest-indexing and table-count lookups are batched once across
        the whole list instead of run per-connection — avoiding an N+1 that
        scales with the agent count. Single-data-source callers omit them and
        keep the original per-call queries.

        ``include_indexing_events=False`` drops the indexing event log (up to
        200 entries per connection) from the payload. List endpoints pass it:
        nothing on the /agents page renders the log from a list response, and
        with ~50 connections the logs alone are megabytes per request. The
        single-data-source detail keeps events (the connections modal shows
        live logs from it while indexing runs).

        ``include_table_counts=False`` reports ``table_count = None`` instead of
        counting. Pair it with the same flag on ``_bulk_connection_aux`` — that
        is where the catalog-wide aggregate is actually skipped; this flag only
        keeps the per-connection fallback from running in its place.

        ``cred_index`` is the same idea for ``user_status``: list callers build
        one (connection_identity.UserCredentialIndex) across every agent they
        are about to return, so the per-user credential lookups don't repeat
        per connection.

        ``include_config=False`` omits the connection config from the payload.
        List endpoints (/data_sources, /data_sources/active, public listings)
        are reachable by every org member and pass False: config carries
        internal topology (server URLs, MCP static headers, header/metadata
        injection rules) that belongs on the manage-gated surfaces only
        (/connections/{id}, /data_sources/{id}/connections, the detail view).
        connector_key is unaffected — it is derived here before serialization.
        """
        from app.schemas.data_source_registry import data_shape_for
        if not data_source.connections:
            return []

        from app.services.user_data_source_credentials_service import UserDataSourceCredentialsService
        from app.models.connection_indexing import ConnectionIndexing
        from app.models.connection_table import ConnectionTable
        from app.models.connection_tool import ConnectionTool

        # One query for all connections' latest indexings — avoids N+1 on
        # GET /data_sources/{id} which is polled every ~2s while indexing runs.
        # Postgres has DISTINCT ON; we use a portable correlated subquery with
        # MAX(created_at) so SQLite + Postgres + others all behave the same.
        # Skipped entirely when the caller supplied a batched map.
        connection_ids = [str(c.id) for c in data_source.connections]
        if indexing_by_conn is None:
            indexing_by_conn = {}
            if connection_ids:
                try:
                    # ORG-shared runs only — see `_bulk_connection_aux`: per-user
                    # catalog syncs share this table and must not surface as the
                    # data source's indexing state.
                    latest_subq = (
                        select(
                            ConnectionIndexing.connection_id,
                            func.max(ConnectionIndexing.created_at).label("max_created"),
                        )
                        .where(
                            ConnectionIndexing.connection_id.in_(connection_ids),
                            ConnectionIndexing.user_id.is_(None),
                        )
                        .group_by(ConnectionIndexing.connection_id)
                        .subquery()
                    )
                    rows = await db.execute(
                        select(ConnectionIndexing)
                        .where(ConnectionIndexing.user_id.is_(None))
                        .join(
                            latest_subq,
                            (ConnectionIndexing.connection_id == latest_subq.c.connection_id)
                            & (ConnectionIndexing.created_at == latest_subq.c.max_created),
                        )
                    )
                    for idx in rows.scalars().all():
                        indexing_by_conn[str(idx.connection_id)] = idx
                except Exception:
                    logger.exception(
                        "indexing.bulk_lookup_failed",
                        extra={"data_source_id": str(data_source.id)},
                    )

        # Tool counts for tool-provider connections, in one grouped query. The
        # catalog of an MCP / Custom API connection is its tool list, so this is
        # the "N items" the UI reports for them — `table_count` is always 0.
        tool_count_by_conn: dict = {}
        if connection_ids:
            tool_rows = await db.execute(
                select(ConnectionTool.connection_id, func.count(ConnectionTool.id))
                .where(ConnectionTool.connection_id.in_(connection_ids))
                .group_by(ConnectionTool.connection_id)
            )
            tool_count_by_conn = {str(cid): (n or 0) for cid, n in tool_rows.all()}

        connections_list = []

        for conn in data_source.connections:
            # Build user status for the connection
            user_status = None
            if current_user:
                u_svc = UserDataSourceCredentialsService()
                try:
                    user_status = await u_svc.build_user_status_for_connection(
                        db=db,
                        connection=conn,
                        user=current_user,
                        data_source=data_source,
                        live_test=live_test,
                        cred_index=cred_index,
                    )
                except Exception as e:
                    import logging
                    logging.getLogger(__name__).warning(f"Failed to build user_status for connection {conn.name}: {e}")

            # Get table count for this specific connection
            # Count DataSourceTables that reference ConnectionTables belonging to this connection.
            # When the caller supplied batched maps, read the counts from them
            # instead of issuing per-connection queries (avoids the N+1).
            if not include_table_counts:
                # Not counted rather than counted-as-zero — see
                # _bulk_connection_aux(include_table_counts=False).
                table_count = None
            elif table_count_by_conn is not None:
                table_count = table_count_by_conn.get(
                    (str(data_source.id), str(conn.id)), 0
                )
                # Fallback to legacy (connection_table_id IS NULL) tables, mirroring
                # the per-connection path below.
                if table_count == 0 and legacy_count_by_ds is not None:
                    table_count = legacy_count_by_ds.get(str(data_source.id), 0)
            else:
                table_count_result = await db.execute(
                    select(func.count(DataSourceTable.id))
                    .join(ConnectionTable, DataSourceTable.connection_table_id == ConnectionTable.id)
                    .where(
                        DataSourceTable.datasource_id == str(data_source.id),
                        DataSourceTable.is_active == True,
                        ConnectionTable.connection_id == str(conn.id)
                    )
                )
                table_count = table_count_result.scalar() or 0

                # Fallback: count legacy tables without connection_table_id
                # This handles data sources created before the ConnectionTable architecture
                if table_count == 0:
                    legacy_count_result = await db.execute(
                        select(func.count(DataSourceTable.id))
                        .where(
                            DataSourceTable.datasource_id == str(data_source.id),
                            DataSourceTable.is_active == True,
                            DataSourceTable.connection_table_id == None
                        )
                    )
                    table_count = legacy_count_result.scalar() or 0

            # User-scoped count: for a user_required connection, the count the UI
            # shows should reflect what THIS user can actually see — their per-user
            # overlay — not the org catalog. Mirror SchemaContextBuilder's
            # effective_auth resolution (which already drives the schema served):
            #   'user'   → count the user's accessible overlay tables
            #   'none'   → 0 (no proven access; don't advertise the catalog)
            #   'system' / non-user_required → keep the canonical catalog count
            # (admins/service-account see everything).
            eff_auth = getattr(user_status, "effective_auth", None) if user_status is not None else None
            if (conn.auth_policy or "system_only") == "user_required" and current_user and eff_auth:
                if eff_auth == "none":
                    table_count = 0
                elif eff_auth == "user":
                    from app.models.user_data_source_overlay import UserDataSourceTable
                    # Scope to this connection via the table link when present.
                    per_conn_result = await db.execute(
                        select(func.count(func.distinct(UserDataSourceTable.table_name)))
                        .join(DataSourceTable, UserDataSourceTable.data_source_table_id == DataSourceTable.id)
                        .join(ConnectionTable, DataSourceTable.connection_table_id == ConnectionTable.id)
                        .where(
                            UserDataSourceTable.data_source_id == str(data_source.id),
                            UserDataSourceTable.user_id == str(current_user.id),
                            UserDataSourceTable.is_accessible == True,
                            ConnectionTable.connection_id == str(conn.id),
                        )
                    )
                    user_count = per_conn_result.scalar() or 0
                    # Fallback for single-connection sources whose overlay rows
                    # aren't cleanly linked to a connection_table: count the
                    # user's accessible tables at the data-source level.
                    if user_count == 0 and len(data_source.connections) == 1:
                        ds_level_result = await db.execute(
                            select(func.count(func.distinct(UserDataSourceTable.table_name)))
                            .where(
                                UserDataSourceTable.data_source_id == str(data_source.id),
                                UserDataSourceTable.user_id == str(current_user.id),
                                UserDataSourceTable.is_accessible == True,
                            )
                        )
                        user_count = ds_level_result.scalar() or 0
                    table_count = user_count

            # Inline latest indexing row (for UI polling / status badge).
            indexing_row = indexing_by_conn.get(str(conn.id))
            indexing_payload = None
            if indexing_row is not None:
                indexing_payload = {
                    "id": str(indexing_row.id),
                    "status": indexing_row.status,
                    "phase": indexing_row.phase,
                    "current_item": indexing_row.current_item,
                    "progress_done": indexing_row.progress_done or 0,
                    "progress_total": indexing_row.progress_total or 0,
                    "started_at": indexing_row.started_at.isoformat() if indexing_row.started_at else None,
                    "finished_at": indexing_row.finished_at.isoformat() if indexing_row.finished_at else None,
                    "error": indexing_row.error,
                    "stats": indexing_row.stats_json,
                    "events": (indexing_row.events_json or []) if include_indexing_events else [],
                }

            connections_list.append(ConnectionEmbedded(
                id=str(conn.id),
                name=conn.name,
                type=conn.type,
                auth_policy=conn.auth_policy,
                allowed_user_auth_modes=conn.allowed_user_auth_modes,
                config=(conn.config if isinstance(conn.config, dict) else json.loads(conn.config) if conn.config else {}) if include_config else None,
                is_active=conn.is_active,
                last_synced_at=conn.last_synced_at,
                user_status=user_status,
                table_count=table_count,
                tool_count=tool_count_by_conn.get(str(conn.id), 0),
                indexing=indexing_payload,
                connector_key=_conn_connector_key(conn),
                data_shape=data_shape_for(conn.type),
            ))

        return connections_list

    async def _org_member_user_ids(self, db: AsyncSession, organization: Organization, user_ids, tolerate=frozenset()):
        """``user_ids`` checked against the organization.

        Every id must belong to the organization (404 otherwise). Ids in
        ``tolerate`` that do not are left out of the result instead.
        """
        if not user_ids:
            return user_ids
        from app.services.rbac_service import principals_in_org
        valid = await principals_in_org(db, str(organization.id), PRINCIPAL_TYPE_USER, user_ids)
        kept = []
        for uid in user_ids:
            if str(uid) in valid:
                kept.append(uid)
            elif str(uid) not in tolerate:
                raise HTTPException(status_code=404, detail="User not found")
        return kept

    async def _create_memberships(self, db: AsyncSession, data_source: DataSource, user_ids: List[str], permissions: Optional[List[str]] = None):
        """
        Create memberships for a list of user IDs.

        Writes to both DataSourceMembership (legacy) and ResourceGrant (RBAC).
        `permissions` controls the RBAC grant; the default (None) creates an
        empty grant, which still confers implicit view/view_schema via the
        resolver's any-grant rule. Pass ["manage"] for the owner.
        """
        if not user_ids:
            return

        from app.models.resource_grant import ResourceGrant
        grant_perms = list(permissions) if permissions is not None else []

        data_source_memberships = [
            DataSourceMembership(
                data_source_id=data_source.id,
                principal_type=PRINCIPAL_TYPE_USER,
                principal_id=user_id,
            )
            for user_id in user_ids
        ]
        db.add_all(data_source_memberships)

        # Mirror into resource_grants (RBAC). Skip if a grant already exists.
        for user_id in user_ids:
            existing = await db.execute(
                select(ResourceGrant).where(
                    ResourceGrant.resource_type == "data_source",
                    ResourceGrant.resource_id == str(data_source.id),
                    ResourceGrant.principal_type == PRINCIPAL_TYPE_USER,
                    ResourceGrant.principal_id == str(user_id),
                    ResourceGrant.deleted_at.is_(None),
                )
            )
            if existing.scalar_one_or_none():
                continue
            db.add(ResourceGrant(
                organization_id=str(data_source.organization_id),
                resource_type="data_source",
                resource_id=str(data_source.id),
                principal_type=PRINCIPAL_TYPE_USER,
                principal_id=str(user_id),
                permissions=grant_perms,
            ))

        await db.commit()

    async def enforce_agent_cap(self, db: AsyncSession, organization: Organization) -> None:
        """Per-organization agent (data source) cap from the enterprise license.
        No-op when unlicensed/unset (max_agents == -1 → unlimited). Shared by
        every path that adds an agent (create, clone)."""
        from app.ee.license import get_max_agents
        max_agents = get_max_agents()
        if max_agents < 0:
            return
        current_agents = (await db.execute(
            select(func.count(DataSource.id)).filter(DataSource.organization_id == organization.id)
        )).scalar() or 0
        if current_agents >= max_agents:
            raise HTTPException(
                status_code=402,
                detail=(
                    f"Agent limit reached for your license ({max_agents}). "
                    "Contact sales to increase your agent count."
                ),
            )

    @staticmethod
    def enforce_connector_license(connection_types: List[Optional[str]]) -> None:
        """402 when any connector type needs an enterprise license."""
        from app.ee.license import is_datasource_allowed
        for conn_type in connection_types:
            if conn_type and not is_datasource_allowed(conn_type):
                raise HTTPException(
                    status_code=402,
                    detail=f"The {conn_type} connector requires an enterprise license."
                )

    async def create_data_source(self, db: AsyncSession, organization: Organization, current_user: User, data_source: DataSourceCreate, *, on_committed=None):
        """``on_committed(data_source_id)``, when given, is called the moment the
        agent row is committed — before memberships, table sync and the rest,
        any of which can still raise — so a caller that must undo the create
        knows the row exists even when this method does not return."""
        if data_source.folder_id is not None:
            from app.services.folder_service import require_folder_manager
            await require_folder_manager(db, organization.id, current_user.id, data_source.folder_id)
        # Convert Pydantic model to dict
        data_source_dict = data_source.dict()

        if data_source_dict['name'] == '':
            raise HTTPException(status_code=400, detail="Data source name is required")

        await self.enforce_agent_cap(db, organization)

        # Remove legacy generation flags (generation now deferred to llm_sync after table selection)
        data_source_dict.pop("generate_summary", None)
        data_source_dict.pop("generate_conversation_starters", None)
        data_source_dict.pop("generate_ai_rules", None)
        
        # Extract credentials, config, and membership info
        credentials = data_source_dict.pop("credentials", None)
        config = data_source_dict.pop("config", None)
        is_public = data_source_dict.pop("is_public", False)
        use_llm_sync = data_source_dict.pop("use_llm_sync", False)
        channel_availability = data_source_dict.pop("channel_availability", None)
        kind = data_source_dict.pop("kind", None)
        publish_status = data_source_dict.pop("publish_status", None)
        member_user_ids = await self._org_member_user_ids(
            db, organization, data_source_dict.pop("member_user_ids", [])
        )
        member_bindings = data_source_dict.pop("member_bindings", None)
        auth_policy = data_source_dict.get("auth_policy", "system_only")
        
        # Check if linking to existing connection(s)
        connection_id = data_source_dict.pop("connection_id", None)
        connection_ids = data_source_dict.pop("connection_ids", None)
        from app.models.connection import Connection

        # Normalize to list of connection IDs
        existing_connection_ids = []
        if connection_ids and len(connection_ids) > 0:
            existing_connection_ids = connection_ids
        elif connection_id:
            existing_connection_ids = [connection_id]

        # Track connections for linking
        connections_to_link: List[Connection] = []
        # Mode 1 only: the connection created inline from type + config.
        new_connection: Optional[Connection] = None
        # Mode 3: no existing connection and no new one requested — an agent
        # made of instructions, files and a description. The schema validator
        # already rejected a half-configured new connection.
        connectionless = not existing_connection_ids and not data_source_dict.get("type")

        if existing_connection_ids:
            # === Mode 2: Link to existing connection(s) ===
            from app.models.connection_table import ConnectionTable
            from app.services.connection_service import ConnectionService

            # Already-indexed connections know their table count synchronously;
            # summed for telemetry below (a freshly-created connection's count
            # isn't known yet — it lands later via data_source_schema_synced).
            total_table_count = 0

            for conn_id in existing_connection_ids:
                conn_result = await db.execute(
                    select(Connection).filter(
                        Connection.id == conn_id,
                        Connection.organization_id == organization.id
                    )
                )
                conn = conn_result.scalar_one_or_none()
                if not conn:
                    raise HTTPException(status_code=404, detail=f"Connection {conn_id} not found")

                connections_to_link.append(conn)

                # Ensure ConnectionTable is populated (may be empty for legacy connections)
                conn_tables_result = await db.execute(
                    select(func.count(ConnectionTable.id)).filter(ConnectionTable.connection_id == conn_id)
                )
                conn_table_count = conn_tables_result.scalar() or 0
                total_table_count += conn_table_count

                if conn_table_count == 0 and conn.auth_policy == "system_only":
                    # Kick off background indexing — the runner populates
                    # ConnectionTable and then syncs DataSourceTable for every
                    # linked data source. The create call returns without
                    # waiting. The domain starts with zero tables; the UI
                    # polls the indexing status and updates when ready.
                    from app.services.connection_indexing_service import (
                        ConnectionIndexingService,
                    )
                    await ConnectionIndexingService().start(
                        db=db, connection=conn, trigger="created", triggered_by=getattr(current_user, "id", None),
                    )

            # Use first connection's auth_policy for downstream logic
            auth_policy = connections_to_link[0].auth_policy
            ds_type = connections_to_link[0].type

            # Check enterprise license for ALL restricted data sources
            self.enforce_connector_license([conn.type for conn in connections_to_link])

            # Extract remaining connection fields that won't be used
            data_source_dict.pop("type", None)
            data_source_dict.pop("allowed_user_auth_modes", None)
        elif connectionless:
            # === Mode 3: No connection ===
            # Nothing to validate, index or learn a schema from.
            ds_type = None
            auth_policy = None
            use_llm_sync = False
            data_source_dict.pop("type", None)
            data_source_dict.pop("allowed_user_auth_modes", None)
        else:
            # === Mode 1: Create new connection ===
            # A sign-in-only OAuth application (GitLab) is per-user whatever
            # the toggle said — same rule as ConnectionService.create_connection.
            from app.services.connection_service import _sign_in_only_policy, normalize_connection_config
            config = normalize_connection_config(data_source_dict.get("type"), config)
            config, auth_policy, _modes = _sign_in_only_policy(
                data_source_dict.get("type"), config, auth_policy,
                data_source_dict.get("allowed_user_auth_modes"),
            )
            data_source_dict["allowed_user_auth_modes"] = _modes
            data_source_dict["auth_policy"] = auth_policy
            # Validate connection and schema access BEFORE saving (for system_only auth)
            if auth_policy == "system_only":
                validation_result = await self.test_new_data_source_connection(
                    db=db, data=data_source, organization=organization, current_user=current_user
                )
                if not validation_result.get("success"):
                    raise HTTPException(
                        status_code=400,
                        detail=validation_result.get("message", "Connection validation failed")
                    )
            
            # Extract connection-related fields
            ds_type = data_source_dict.pop("type", None)
            # Save-time guards (the validation above is skipped for user_required).
            from app.services.connection_service import _check_network_dir_root, _reject_unsafe_google_keys, _validate_connection_config
            _check_network_dir_root(ds_type, config)
            _validate_connection_config(ds_type, config)
            # Gateway header values are stored encrypted, as ConnectionService.create_connection does.
            from app.services.connection_service import _gateway_headers_config
            config = _gateway_headers_config(ds_type, config)
            _reject_unsafe_google_keys(credentials)
            allowed_user_auth_modes = data_source_dict.pop("allowed_user_auth_modes", None)

            # Default allowed_user_auth_modes for user_required connections —
            # same rule as ConnectionService.create_connection. Without this,
            # a connection created through the data-source form has no modes,
            # which silently disables the /oauth/authorize route.
            if auth_policy == "user_required" and not allowed_user_auth_modes:
                from app.services.connection_service import default_user_auth_modes
                allowed_user_auth_modes = default_user_auth_modes(ds_type, config, credentials)

            from app.services.connection_service import _check_mcp_forwarding
            _check_mcp_forwarding(ds_type, config)
            from app.services.connection_service import check_member_bindings
            member_bindings = check_member_bindings(
                ds_type, config, auth_policy, allowed_user_auth_modes, member_bindings
            )

            # Check enterprise license for restricted data sources
            from app.ee.license import is_datasource_allowed
            if ds_type and not is_datasource_allowed(ds_type):
                raise HTTPException(
                    status_code=402,
                    detail=f"The {ds_type} connector requires an enterprise license."
                )

            from app.services.private_content import default_monitoring_level as _default_monitoring_level

            # Create the Connection
            new_connection = Connection(
                type=ds_type,
                config=json.dumps(config) if config else "{}",
                organization_id=str(organization.id),
                is_active=True,
                auth_policy=auth_policy,
                allowed_user_auth_modes=allowed_user_auth_modes,
                member_bindings=member_bindings or None,
                # The same default POST /connections applies: a personal
                # connector starts private in Monitoring (private_content).
                monitoring_level=_default_monitoring_level(ds_type, auth_policy),
            )
            
            # Encrypt and store credentials on connection
            if credentials:
                new_connection.encrypt_credentials(credentials)
            
            # Named type-NUMBER (e.g., postgresql-1); flushed, so it has an id.
            from app.services.connection_service import add_auto_named_connection
            await add_auto_named_connection(db, new_connection)
        
        # Create base data source dict (without connection-related fields)
        ds_create_dict = {
            "name": data_source_dict["name"],
            "description": (data_source_dict.get("description") or "").strip() or None,
            "organization_id": organization.id,
            "is_public": is_public,
            "use_llm_sync": use_llm_sync,
            "channel_availability": channel_availability,
            "owner_user_id": current_user.id,
            "kind": kind,
        }
        if publish_status:
            ds_create_dict["publish_status"] = publish_status
        
        # Create the data source instance
        new_data_source = DataSource(**ds_create_dict, folder_id=data_source.folder_id)

        # Associate with connection(s)
        if connections_to_link:
            # Mode 2: Link to existing connections
            for conn in connections_to_link:
                new_data_source.connections.append(conn)
        elif new_connection is not None:
            # Mode 1: New connection created above
            new_data_source.connections.append(new_connection)
        # Mode 3: no connection to link.
        
        db.add(new_data_source)
        try:
            await db.commit()
            await db.refresh(new_data_source)
        except IntegrityError:
            # Roll back and surface a friendly conflict error for duplicate names per organization
            await db.rollback()
            name = data_source_dict.get("name") or "data source"
            # SQLite message includes "UNIQUE constraint failed: data_sources.organization_id, data_sources.name"
            # Normalize to a clear API error
            raise HTTPException(
                status_code=409,
                detail=f"A data source named '{name}' already exists in this organization. Please choose a different name."
            )
        if on_committed is not None:
            on_committed(str(new_data_source.id))

        # Mode 1 created a new connection inline → grant the creator ownership of
        # it too, so they can manage it and build further agents on it.
        if new_connection is not None:
            from app.services.connection_service import grant_connection_owner
            await grant_connection_owner(
                db, str(organization.id), str(new_connection.id), str(current_user.id)
            )

        # Telemetry: data source created (minimal fields only)
        try:
            await telemetry.capture(
                "data_source_created",
                {
                    "data_source_id": str(new_data_source.id),
                    "type": ds_type,
                    "is_public": bool(is_public),
                    "auth_policy": auth_policy,
                    "use_llm_sync": bool(use_llm_sync),
                    "from_existing_connection": bool(existing_connection_ids),
                    "connection_count": len(connections_to_link) if connections_to_link else (1 if new_connection is not None else 0),
                    "table_count": total_table_count if existing_connection_ids else None,
                },
                user_id=current_user.id,
                org_id=organization.id,
            )
        except Exception:
            pass

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="data_source.created",
                user_id=str(current_user.id),
                resource_type="data_source",
                resource_id=str(new_data_source.id),
                details={"name": new_data_source.name, "type": ds_type, "is_public": bool(is_public), "auth_policy": auth_policy},
            )
        except Exception:
            pass

        # Always add the creator as a member (regardless of public/private status)
        await self._create_memberships(db, new_data_source, [current_user.id], permissions=["manage"])
        
        # Create memberships for additional specified users (only for private data sources)
        if member_user_ids and not is_public:
            # Filter out the creator ID to avoid duplicates
            additional_user_ids = [uid for uid in member_user_ids if uid != current_user.id]
            if additional_user_ids:
                await self._create_memberships(db, new_data_source, additional_user_ids)
                # Notify each newly added member (delayed; only if SMTP configured).
                try:
                    from app.services.data_source_member_email import schedule_member_added_email
                    for uid in additional_user_ids:
                        schedule_member_added_email(
                            data_source_id=str(new_data_source.id),
                            user_id=str(uid),
                            added_by_user_id=str(current_user.id),
                            organization_id=str(organization.id),
                        )
                except Exception as e:
                    logger.warning("Could not schedule member-added emails on create: %s", e)

        # Save tables (validation already passed above)
        # Note: Description, conversation starters, and instructions are generated
        # later via llm_sync (after user selects tables) to use the correct schema
        if connections_to_link:
            # Mode 2: Link to existing connection(s). Seed DataSourceTable from
            # each connection's already-discovered ConnectionTable catalog so the
            # new agent shows tables immediately — for user_required too, not just
            # system_only. The admin/service-principal indexing already populated
            # the shared catalog; per-user accessibility is layered via the
            # overlay at read time. This is a local DB copy (no live fetch / creds):
            # a connection whose catalog is still empty (e.g. delegated-only OBO
            # before anyone signs in) just syncs zero rows and fills in later.
            for conn in connections_to_link:
                await self.sync_domain_tables_from_connection(
                    db, new_data_source, conn,
                    max_auto_select=self.ONBOARDING_MAX_TABLES
                )
            await db.commit()
            await db.refresh(new_data_source)
        elif auth_policy == "system_only":
            # Mode 1: New connection - schema discovery runs in the
            # background. The indexing runner populates ConnectionTable
            # and then syncs DataSourceTable for this data source
            # (and any others linked to the connection).
            from app.services.connection_indexing_service import (
                ConnectionIndexingService,
            )
            logger.info(
                f"create_data_source: Mode 1 - kicking off background indexing "
                f"for new connection {new_connection.id}"
            )
            await ConnectionIndexingService().start(
                db=db, connection=new_connection, trigger="created", triggered_by=getattr(current_user, "id", None),
            )
            await db.commit()
            await db.refresh(new_data_source)

        # Tool-provider connections (mcp / custom_api) carry no schema to index;
        # instead discover their tools now so the connector is immediately usable
        # by the agent (execute_mcp gates on ConnectionTool rows). Members can't
        # call the connection refresh-tools route, so we do it here on create.
        # Everything above is committed first and ids are kept as plain strings:
        # discovery is best-effort, and a failed flush must be rolled back —
        # otherwise the reload below raised PendingRollbackError and the whole
        # create 500'd — without losing the agent or touching expired objects.
        new_data_source_id = str(new_data_source.id)
        try:
            tps = tool_provider_types()
            conns_for_tools = connections_to_link or ([new_connection] if new_connection is not None else [])
            # Built-in connectors with tools defined in code (Outlook, Freshdesk) get their rows here too.
            from app.data_sources.clients.connector_actions import NATIVE_ACTION_TYPES
            tool_conn_ids = [str(c.id) for c in conns_for_tools if getattr(c, "type", None) in tps | NATIVE_ACTION_TYPES]
            if tool_conn_ids:
                await db.commit()
                from app.services.connection_service import ConnectionService
                _csvc = ConnectionService()
                for conn_id in tool_conn_ids:
                    try:
                        c = await db.get(Connection, conn_id, populate_existing=True)
                        if c.type in tps:
                            await _csvc.refresh_tools(db, c, current_user)
                        else:
                            await _csvc.sync_native_actions(db, c)
                    except Exception as _te:
                        await db.rollback()
                        logger.warning(f"create_data_source: tool discovery failed for connection {conn_id}: {_te}")
        except Exception as _te:
            await db.rollback()
            logger.warning(f"create_data_source: tool-provider refresh skipped: {_te}")

        # Reload the data source with relationships to avoid serialization issues
        stmt = (
            select(DataSource)
            .options(
                selectinload(DataSource.data_source_memberships),
                selectinload(DataSource.connections),
                selectinload(DataSource.tables),
            )
            .where(DataSource.id == new_data_source_id)
        )
        result = await db.execute(stmt)
        final_data_source = result.scalar_one()
        
        # Build connections list
        connections_list = await self._build_connections_list(
            db=db,
            data_source=final_data_source,
            current_user=current_user,
            live_test=False
        )

        # Get first connection for legacy fields
        conn = final_data_source.connections[0] if final_data_source.connections else None
        conn_config = None
        if conn and conn.config:
            conn_config = json.loads(conn.config) if isinstance(conn.config, str) else conn.config

        return DataSourceSchema(
            id=str(final_data_source.id),
            organization_id=str(final_data_source.organization_id),
            name=final_data_source.name,
            created_at=final_data_source.created_at,
            updated_at=final_data_source.updated_at,
            context=final_data_source.context,
            description=final_data_source.description,
            summary=final_data_source.summary,
            conversation_starters=final_data_source.conversation_starters,
            is_active=final_data_source.is_active,
            is_public=final_data_source.is_public,
            publish_status=getattr(final_data_source, "publish_status", "published") or "published",
            reliability_status=getattr(final_data_source, "reliability_status", "training") or "training",
            icon=getattr(final_data_source, "icon", None),
            use_llm_sync=final_data_source.use_llm_sync,
            channel_availability=getattr(final_data_source, "channel_availability", None),
            owner_user_id=str(final_data_source.owner_user_id) if final_data_source.owner_user_id else None,
            git_repository=final_data_source.git_repository,
            memberships=final_data_source.data_source_memberships,
            connections=connections_list,
            # Legacy fields from first connection for backward compatibility
            type=conn.type if conn else None,
            config=conn_config,
            auth_policy=conn.auth_policy if conn else None,
            allowed_user_auth_modes=conn.allowed_user_auth_modes if conn else None,
            user_status=connections_list[0].user_status if connections_list else None,
        )

    async def _default_model_for(self, db: AsyncSession, organization: Organization, current_user: User | None):
        """The model generation runs on: the caller's group/org default, gated
        by their model access. A restricted org default must not run for a
        member whose group can't use it. No user (system jobs, or the blank
        ``User()`` llm_sync passes) keeps the plain org default."""
        from app.services.llm_service import LLMService
        user = current_user if getattr(current_user, "id", None) else None
        return await LLMService().get_default_model(db, organization, user)

    async def generate_data_source_items(self, db: AsyncSession, item: str, data_source_id: str, organization: Organization, current_user: User):
        # get data source by id
        result = await db.execute(select(DataSource).filter(DataSource.id == data_source_id, DataSource.organization_id == organization.id))
        data_source = result.scalar_one_or_none()
        if not data_source:
            raise HTTPException(status_code=404, detail="Data source not found")

        model = await self._default_model_for(db, organization, current_user)
        if not model:
            raise HTTPException(status_code=400, detail="No default LLM model found")

        schema = await self._get_prompt_schema(db=db, data_source=data_source, organization=organization, current_user=current_user)

        data_source_agent = DataSourceAgent(data_source=data_source, schema=schema, model=model)
        response = {}
        # Each `generate_*` calls sync `LLM.inference` which can't run
        # its pre-call usage-limit check from an active event loop with
        # no `loop` set; offload to a worker thread.
        if item == "summary":
            response["summary"] = await asyncio.to_thread(data_source_agent.generate_summary)
        elif item == "conversation_starters":
            response["conversation_starters"] = await asyncio.to_thread(data_source_agent.generate_conversation_starters)
        elif item == "description":
            response["description"] = await asyncio.to_thread(data_source_agent.generate_description)

        return response

    async def _get_mentionable_objects(self, db: AsyncSession, data_source_id: str) -> list[dict]:
        """Everything an instruction on this data source may @mention.

        Shaped like `InstructionService.get_available_references` rows
        ({id, type, name}) so the same resolver works on both, but queried
        directly by data source: this runs during onboarding where there is no
        acting user to resolve per-user access against, and the instruction is
        scoped to this data source anyway.
        """
        from app.models.datasource_table import DataSourceTable
        from app.models.metadata_resource import MetadataResource
        from app.models.connection import Connection
        from app.models.connection_tool import ConnectionTool
        from app.models.domain_connection import domain_connection

        items: list[dict] = []

        tables = await db.execute(
            select(DataSourceTable.id, DataSourceTable.name)
            .filter(DataSourceTable.datasource_id == data_source_id)
            .filter(DataSourceTable.is_active == True)  # noqa: E712
        )
        items.extend(
            {"id": str(tid), "type": "datasource_table", "name": name}
            for tid, name in tables.all() if name
        )

        resources = await db.execute(
            select(MetadataResource.id, MetadataResource.name)
            .filter(MetadataResource.data_source_id == data_source_id)
        )
        items.extend(
            {"id": str(rid), "type": "metadata_resource", "name": name}
            for rid, name in resources.all() if name
        )

        tools = await db.execute(
            select(ConnectionTool.id, ConnectionTool.name)
            .select_from(ConnectionTool)
            .join(Connection, ConnectionTool.connection_id == Connection.id)
            .join(domain_connection, domain_connection.c.connection_id == Connection.id)
            .filter(domain_connection.c.data_source_id == data_source_id)
        )
        items.extend(
            {"id": str(cid), "type": "connection_tool", "name": name}
            for cid, name in tools.all() if name
        )

        return items

    async def llm_sync(self, db: AsyncSession, data_source_id: str, organization: Organization, current_user: User | None = None) -> dict:
        """Run LLM onboarding generators for a data source.
        Returns a dict of generated fields.
        """
        result: dict = {}

        model = await self._default_model_for(db, organization, current_user)

        # Load the data source model instance for context and schema sync
        ds_q = await db.execute(
            select(DataSource).filter(
                DataSource.id == data_source_id,
                DataSource.organization_id == organization.id
            )
        )
        data_source = ds_q.scalar_one_or_none()
        if not data_source:
            raise HTTPException(status_code=404, detail="Data source not found")

        # No connection means no schema: generating a summary, starters and an
        # overview instruction from nothing would invent them.
        if not data_source.connections:
            return {"skipped": True, "reason": "Agent has no connections"}

        # Respect the use_llm_sync flag - if disabled, skip all LLM generation
        if not getattr(data_source, "use_llm_sync", True):
            return {"skipped": True, "reason": "LLM sync disabled for this data source"}

        try:
            summary = await self.generate_data_source_items(db=db, item="summary", data_source_id=data_source_id, organization=organization, current_user=current_user or User())
            result.update(summary)
            if isinstance(summary, dict) and summary.get("summary"):
                data_source.description = summary.get("summary")
                await db.commit()
                await db.refresh(data_source)
        except Exception:
            pass

        try:
            starters = await self.generate_data_source_items(db=db, item="conversation_starters", data_source_id=data_source_id, organization=organization, current_user=current_user or User())
            result.update(starters)
            if isinstance(starters, dict) and starters.get("conversation_starters") is not None:
                data_source.conversation_starters = starters.get("conversation_starters")
                await db.commit()
                await db.refresh(data_source)
                # Also materialize the generated starters as agent-scoped Prompts.
                try:
                    from app.services.prompt_service import prompt_service
                    await prompt_service.materialize_starters_for_data_source(db, data_source)
                except Exception:
                    logger.warning("Failed to materialize starter prompts for %s", data_source_id, exc_info=True)
        except Exception:
            pass

        # Generate and save a single overview instruction draft for the onboarding UI
        try:
            from app.ai.context.builders.schema_context_builder import SchemaContextBuilder
            schema_ctx = await SchemaContextBuilder(
                db=db, data_sources=[data_source], organization=organization, report=None
            ).build(with_stats=False)
            schema = schema_ctx.render() if schema_ctx else await self._get_prompt_schema(db=db, data_source=data_source, organization=organization, current_user=current_user or User())
            # The exact set of names the instruction may mention. Given to the
            # model so it writes them verbatim, and used afterwards to resolve
            # those mentions back to real objects.
            mentionables = await self._get_mentionable_objects(db, data_source_id)
            from app.ai.agents.data_source.data_source import DataSourceAgent
            agent = DataSourceAgent(
                data_source=data_source,
                schema=schema,
                model=model,
                mentionable_names=[m["name"] for m in mentionables],
            )
            # Offload — sync `generate_datasource_instruction` calls
            # `LLM.inference` whose pre-call usage-limit check can't run
            # from an active event loop without `loop` set.
            instruction_data_raw = await asyncio.to_thread(agent.generate_datasource_instruction)

            text = (instruction_data_raw or {}).get("text", "").strip()
            title = (instruction_data_raw or {}).get("title", "").strip()
            category = (instruction_data_raw or {}).get("category", "general")
            load_mode = (instruction_data_raw or {}).get("load_mode", "always")

            if text and title:
                instruction_service = InstructionService()
                from app.models.instruction import Instruction, instruction_data_source_association
                from app.schemas.instruction_reference_schema import InstructionReferenceCreate
                from app.utils.mentions import canonicalize_mentions, resolve_mentions

                # Resolve the generated @mentions against the real objects, once,
                # here — rather than re-deriving them from display names on every
                # render. Multi-word names ("@Sales Orders") only survive because
                # the resolver matches against the known-name dictionary.
                # Canonicalizing first fixes casing and quotes anything a bare
                # parse could not delimit.
                text = canonicalize_mentions(text, mentionables)
                references = [
                    InstructionReferenceCreate(**ref)
                    for ref in resolve_mentions(text, mentionables)
                ]
                if references:
                    logger.info(
                        "Resolved %d @mention(s) in onboarding instruction for data source %s",
                        len(references), data_source_id,
                    )

                # Reuse existing onboarding draft if present (avoids FK cascade issues from old builds)
                existing_q = await db.execute(
                    select(Instruction).join(
                        instruction_data_source_association,
                        instruction_data_source_association.c.instruction_id == Instruction.id,
                    ).filter(
                        instruction_data_source_association.c.data_source_id == data_source_id,
                        Instruction.ai_source == "onboarding",
                        Instruction.status == "draft",
                    ).limit(1)
                )
                existing = existing_q.scalar_one_or_none()

                if existing:
                    existing.text = text
                    existing.title = title
                    existing.category = category
                    existing.load_mode = load_mode
                    await instruction_service.reference_service.replace_for_instruction(
                        db, str(existing.id), references, organization, [data_source_id]
                    )
                    await db.commit()
                    await db.refresh(existing)
                    result["onboarding_instruction"] = {"id": str(existing.id), "title": title}
                    logger.info(f"Updated onboarding draft instruction {existing.id} for data source {data_source_id}")
                else:
                    create_payload = InstructionCreate(
                        text=text,
                        title=title,
                        category=category,
                        load_mode=load_mode,
                        ai_source="onboarding",
                        data_source_ids=[data_source_id],
                        status="draft",
                        references=references,
                    )
                    created = await instruction_service.create_instruction(
                        db=db,
                        instruction_data=create_payload,
                        current_user=current_user or User(),
                        organization=organization,
                        force_global=True,
                        auto_finalize=False,
                    )
                    result["onboarding_instruction"] = {"id": str(created.id), "title": title}
                    logger.info(f"Created onboarding draft instruction {created.id} for data source {data_source_id}")
        except Exception as e:
            logger.warning(f"Failed to generate onboarding instruction: {e}")

        return result

    async def get_data_source(self, db: AsyncSession, data_source_id: str, organization: Organization, current_user: User = None, include_config: bool = True) -> DataSourceSchema:
        # include_config=False: view-level callers. Connection config carries
        # internal topology that belongs on manage-gated surfaces only.
        # lazyload("*") suppresses the model-level lazy="selectin" cascade
        # (reports → widgets/queries/completions/…). The detail schema does
        # surface git_repository and memberships, so keep those eager. We
        # also suppress the onward cascade on Connection (data_sources →
        # cycle back to DataSource).
        from app.models.instruction import Instruction as InstructionModel
        query = (
            select(DataSource)
            .options(
                lazyload("*"),
                selectinload(DataSource.git_repository),
                selectinload(DataSource.data_source_memberships),
                selectinload(DataSource.connections).options(lazyload("*")),
                selectinload(DataSource.primary_instruction).selectinload(InstructionModel.references),
            )
            .filter(DataSource.id == data_source_id)
            .filter(DataSource.organization_id == organization.id)
        )
        result = await db.execute(query)
        data_source = result.scalar_one_or_none()
        
        if not data_source:
            raise HTTPException(status_code=404, detail="Data source not found")

        if current_user and (data_source.publish_status == "draft" or data_source.reliability_status == "development"):
            from app.core.permission_resolver import resolve_permissions
            rights = await resolve_permissions(db, str(current_user.id), str(organization.id))
            if not self.lifecycle_visible(data_source, rights):
                raise HTTPException(404, "Data source not found")

        # Build connections list from CACHED status only (live_test=False).
        # This endpoint used to live-test every connection whose cached status
        # was older than 5 minutes — sequentially, inside the request, with no
        # connect timeout — so an agent with 50 connections stalled for minutes
        # (and pinned its pooled DB connection the whole time) every TTL window.
        # Freshness is now owned by the background sweeper
        # (connection_status_sweep.sweep_stale_connection_status); reads never
        # dial a warehouse. Batch the indexing + table-count lookups: this
        # endpoint is polled every ~2s while an indexing run is live, and
        # per-connection COUNTs made each poll issue 2×N queries for agents
        # with many connections. Events stay included — the connections modal
        # renders the live indexing log from this payload.
        indexing_by_conn, table_count_by_conn, legacy_count_by_ds = (
            await self._bulk_connection_aux(db, [data_source])
        )
        connections_list = await self._build_connections_list(
            db=db,
            data_source=data_source,
            current_user=current_user,
            live_test=False,
            indexing_by_conn=indexing_by_conn,
            table_count_by_conn=table_count_by_conn,
            legacy_count_by_ds=legacy_count_by_ds,
            include_config=include_config,
        )

        # Get first connection for legacy fields
        conn = data_source.connections[0] if data_source.connections else None

        # Parse config from connection (may be stored as JSON string)
        conn_config = None
        if include_config and conn and conn.config:
            conn_config = json.loads(conn.config) if isinstance(conn.config, str) else conn.config

        # Serialize primary_instruction if present
        primary_instruction_data = None
        if (
            data_source.primary_instruction_id
            and data_source.primary_instruction
            # Never serialise an instruction of another organization.
            and str(data_source.primary_instruction.organization_id) == str(data_source.organization_id)
        ):
            try:
                pi = data_source.primary_instruction
                refs = []
                for r in (pi.references or []):
                    refs.append({
                        "id": str(r.id),
                        "object_type": r.object_type,
                        "object_id": str(r.object_id),
                        "column_name": r.column_name,
                        "relation_type": r.relation_type,
                        "display_text": r.display_text,
                    })
                primary_instruction_data = {
                    "id": str(pi.id),
                    "text": pi.text or "",
                    "status": pi.status,
                    "category": pi.category,
                    "source_type": pi.source_type or "user",
                    "load_mode": pi.load_mode or "always",
                    "title": pi.title,
                    "current_version_id": str(pi.current_version_id) if pi.current_version_id else None,
                    "organization_id": str(pi.organization_id),
                    "references": refs,
                }
            except Exception as e:
                logger.warning("Failed to serialize primary_instruction: %s", e)

        folder_id = folder_name = folder_role = None
        if current_user and data_source.folder_id:
            from app.core.permission_resolver import resolve_permissions
            from app.models.folder import Folder
            rights = await resolve_permissions(db, current_user.id, organization.id)
            if rights.has_resource_permission("folder", data_source.folder_id, "view"):
                folder_id = data_source.folder_id
                inherited = rights.resource_permissions.get(("folder", folder_id), set())
                if data_source.inherits_folder_access and inherited:
                    folder_name = await db.scalar(select(Folder.name).where(Folder.id == folder_id))
                    folder_role = "manager" if "manage" in inherited else "viewer"

        from app.services.folder_service import visible_agent_paths
        paths = await visible_agent_paths(db, organization, current_user, [data_source]) if folder_id else {}
        schema = DataSourceSchema(
            folder_path=paths.get(str(data_source.id)), folder_id=folder_id, inherited_folder_name=folder_name, inherited_folder_role=folder_role,
            id=str(data_source.id),
            organization_id=str(data_source.organization_id),
            name=data_source.name,
            created_at=data_source.created_at,
            updated_at=data_source.updated_at,
            context=data_source.context,
            description=data_source.description,
            summary=data_source.summary,
            conversation_starters=data_source.conversation_starters,
            is_active=data_source.is_active,
            is_public=data_source.is_public,
            publish_status=getattr(data_source, "publish_status", "published") or "published",
            reliability_status=getattr(data_source, "reliability_status", "training") or "training",
            icon=getattr(data_source, "icon", None),
            use_llm_sync=data_source.use_llm_sync,
            channel_availability=getattr(data_source, "channel_availability", None),
            owner_user_id=data_source.owner_user_id,
            git_repository=data_source.git_repository,
            memberships=data_source.data_source_memberships,
            connections=connections_list,
            # Legacy fields from first connection for backward compatibility
            type=conn.type if conn else None,
            config=conn_config,
            auth_policy=conn.auth_policy if conn else None,
            allowed_user_auth_modes=conn.allowed_user_auth_modes if conn else None,
            user_status=connections_list[0].user_status if connections_list else None,
            primary_instruction_id=data_source.primary_instruction_id,
            primary_instruction=primary_instruction_data,
            max_permission_mode=data_source.max_permission_mode,
        )

        return schema


    async def get_domain_file_connections(self, db, data_source_id, organization):
        """Scope-only projection for authorized agent viewers.

        Do not expose arbitrary connector config: some connector types carry
        sensitive settings outside the encrypted credentials column.
        """
        from app.schemas.data_source_registry import get_entry
        allowed = {"site_url", "drive_name", "folder_path", "root_path", "bucket",
                   "prefix", "include_globs", "index_mode", "index_content", "recursive",
                   # Confluence Data Center: the space keys the connection is limited to.
                   "spaces"}
        result = []
        for conn in await self.get_domain_connections(db, data_source_id, organization):
            if get_entry(conn.type).data_shape != "files":
                continue
            config = json.loads(conn.config) if isinstance(conn.config, str) else (conn.config or {})
            result.append({"id": str(conn.id), "name": conn.name, "type": conn.type,
                           "config": {key: value for key, value in config.items() if key in allowed}})
        return result

    async def get_available_data_sources(self, db: AsyncSession, organization: Organization):
        return list_available_data_sources()

    async def _publish_visibility(self, db: AsyncSession, current_user: User, organization: Organization):
        """Returns (is_governance, manageable_ds_ids, resolved).

        Used to decide whether a non-published agent (draft/disabled) is visible
        to the caller. Managers — org-wide governance (full_admin_access /
        manage_connections) or a per-DS ``manage`` grant — can see their drafts;
        everyone else only sees ``published`` agents. ``resolved`` is returned so
        callers can also gate ``development`` agents on ``manage_evals`` (agent
        admin) without resolving permissions twice. It may be ``None`` when there
        is no user or resolution fails.
        """
        if current_user is None:
            return False, set(), None
        try:
            from app.core.permission_resolver import resolve_permissions, FULL_ADMIN
            resolved = await resolve_permissions(
                db, str(current_user.id), str(organization.id)
            )
            is_gov = (
                FULL_ADMIN in resolved.org_permissions
                or resolved.has_org_permission("manage_connections")
            )
            manage_ids = {
                str(rid)
                for (rtype, rid), perms in resolved.resource_permissions.items()
                if rtype == "data_source" and "manage" in perms
            }
            return is_gov, manage_ids, resolved
        except Exception:
            return False, set(), None

    @staticmethod
    def lifecycle_visible(agent, rights):
        governance = rights and rights.has_org_permission("manage_connections")
        if getattr(agent, "publish_status", None) == "draft" and not governance:
            if not rights or not rights.has_resource_permission("data_source", str(agent.id), "manage"):
                return False
        return not DataSourceService._development_hidden(
            getattr(agent, "reliability_status", None), agent.id, governance, rights
        )

    @staticmethod
    def _development_hidden(reliability_status, ds_id, is_gov, resolved) -> bool:
        """Is this ``development`` agent hidden from the current caller?

        ``development`` agents are pulled from regular users entirely — they only
        stay visible to agent admins (``manage_evals`` on this agent, which
        org-level manage_evals / full_admin imply) and to org governance.
        """
        if (reliability_status or "training") != "development":
            return False
        if is_gov:
            return False
        return not (
            resolved is not None
            and resolved.has_resource_permission("data_source", str(ds_id), "manage_evals")
        )

    async def get_data_sources(self, db: AsyncSession, current_user: User, organization: Organization, show_all: bool = False) -> List[DataSourceListItemSchema]:
        # Query for data sources the user has access to
        # NOTE: Do NOT use selectinload(DataSource.tables) here - it loads ALL tables into memory
        # For data sources with 25K+ tables, this causes severe performance issues
        # Table count is fetched separately via COUNT query in _build_connections_list
        # NOTE: by default we scope this to *explicit* memberships even for
        # admins so the list isn't flooded with every DS in the org. Admins
        # keep capability bypass and can still open any DS via direct URL.
        #
        # When ``show_all`` is requested AND the caller holds org-wide
        # data-source governance (full_admin_access / manage_connections), we
        # drop the membership filter and return every DS in the org. This is
        # the admin "show all" view on the agents page. Per-DS ``manage`` does
        # NOT unlock this (see can_view_all_data_sources).
        from app.core.permission_resolver import (
            get_member_data_source_ids,
            can_view_all_data_sources,
        )
        member_ids = await get_member_data_source_ids(
            db, str(current_user.id), str(organization.id)
        )
        member_id_set = {str(m) for m in member_ids}

        show_all_effective = False
        if show_all:
            show_all_effective = await can_view_all_data_sources(
                db, str(current_user.id), str(organization.id)
            )

        # lazyload("*") suppresses the model-level lazy="selectin" cascade
        # (reports, instructions, entities, files, …); without it, listing
        # data sources triggers ~20 SELECTs hauling in the full report/
        # widget/query graph that this endpoint never returns. We only need
        # connections, and we suppress the cascade on the loaded Connection
        # objects too (Connection.data_sources is also lazy="selectin").
        query = (
            select(DataSource)
            .options(
                lazyload("*"),
                selectinload(DataSource.connections).options(lazyload("*")),
            )
            .filter(DataSource.organization_id == organization.id)
        )
        if not show_all_effective:
            clauses = [DataSource.is_public == True]
            if member_ids:
                clauses.append(DataSource.id.in_(member_ids))
            query = query.filter(or_(*clauses))
        result = await db.execute(query)
        data_sources = result.scalars().all()
        from app.services.connected_application_service import filter_agents
        data_sources = await filter_agents(db, data_sources, organization.id)
        # Non-published agents (draft/disabled) are only visible to managers.
        is_gov, manage_ids, resolved = await self._publish_visibility(db, current_user, organization)
        # Batch the per-connection indexing + table-count lookups across the
        # whole list (same as get_active_data_sources) — without this, an org
        # with many connections per agent pays one COUNT round-trip per
        # connection per agent, which is what made GET /data_sources take tens
        # of seconds on large deployments.
        indexing_by_conn, table_count_by_conn, legacy_count_by_ds = (
            await self._bulk_connection_aux(db, data_sources, defer_indexing_events=True)
        )
        cached_by_ds = await self._cached_table_names_by_ds(db, data_sources)
        # user_status's per-user credential lookups, batched the same way. This
        # list keeps its table counts (its consumers render them), but the
        # credential N+1 has nothing to do with counting — see
        # connection_identity.UserCredentialIndex.
        from app.services.connection_identity import UserCredentialIndex
        cred_index = await UserCredentialIndex.build(
            db, current_user,
            connection_ids=[str(c.id) for d in data_sources for c in (d.connections or [])],
            data_source_ids=[str(d.id) for d in data_sources],
        )
        # Build list with connection info (no live test for list to keep it fast)
        schemas: list[DataSourceListItemSchema] = []
        for d in data_sources:
            publish_status = getattr(d, "publish_status", "published") or "published"
            if publish_status != "published" and not (is_gov or str(d.id) in manage_ids):
                continue
            # `development` agents are hidden from everyone but agent admins.
            if self._development_hidden(
                getattr(d, "reliability_status", "training"), d.id, is_gov, resolved
            ):
                continue
            # Build connections list
            connections_list = await self._build_connections_list(
                db=db,
                data_source=d,
                current_user=current_user,
                live_test=False,
                indexing_by_conn=indexing_by_conn,
                table_count_by_conn=table_count_by_conn,
                legacy_count_by_ds=legacy_count_by_ds,
                include_indexing_events=False,
                include_config=False,
                cred_index=cred_index,
            )
            conn = d.connections[0] if d.connections else None

            s = DataSourceListItemSchema(
                id=str(d.id),
                owner_user_id=str(d.owner_user_id) if getattr(d, "owner_user_id", None) else None,
                can_move_from_folder=bool(resolved and resolved.has_resource_permission("data_source", d.id, "manage")
                                          and (not d.folder_id or resolved.has_resource_permission("folder", d.folder_id, "manage"))),
                limited_access=not d.inherits_folder_access,
                folder_id=d.folder_id if d.folder_id and resolved and resolved.has_resource_permission("folder", d.folder_id, "view") else None,
                name=d.name,
                conversation_starters=getattr(d, "conversation_starters", None),
                description=getattr(d, "description", None),
                created_at=d.created_at,
                status=("active" if bool(d.is_active) else "inactive"),
                is_public=bool(d.is_public),
                publish_status=publish_status,
                reliability_status=getattr(d, "reliability_status", "training") or "training",
                icon=getattr(d, "icon", None),
                connections=connections_list,
                cached_tables=cached_by_ds.get(str(d.id), []),
                is_connector=_ds_is_connector(d),
                kind=_ds_kind(d),
                kind_explicit=getattr(d, "kind", None),
                connector_key=_ds_connector_key(d),
                # Legacy fields from first connection for backward compatibility
                type=conn.type if conn else None,
                auth_policy=conn.auth_policy if conn else None,
                user_status=connections_list[0].user_status if connections_list else None,
                # Flag entries surfaced only by the admin "show all" view:
                # private and not an explicit membership of the caller.
                admin_only=(
                    show_all_effective
                    and not bool(d.is_public)
                    and str(d.id) not in member_id_set
                ),
            )
            schemas.append(s)
        return schemas


    async def _cached_table_names_by_ds(self, db: AsyncSession, data_sources) -> dict:
        """{data_source_id: [names]} of ACTIVATED BOW custom tables.

        One grouped query for the whole list — a per-agent lookup here would add
        a round trip per row to every agent-list render.
        """
        from app.models.connection_table import ConnectionTable, KIND_BOW

        ds_ids = [str(d.id) for d in (data_sources or [])]
        if not ds_ids:
            return {}
        try:
            rows = (await db.execute(
                select(DataSourceTable.datasource_id, ConnectionTable.name)
                .join(ConnectionTable, DataSourceTable.connection_table_id == ConnectionTable.id)
                .where(
                    DataSourceTable.datasource_id.in_(ds_ids),
                    DataSourceTable.is_active.is_(True),
                    ConnectionTable.kind == KIND_BOW,
                    ConnectionTable.deleted_at.is_(None),
                )
            )).all()
        except Exception as e:
            logger.error(f"_cached_table_names_by_ds failed: {e}")
            return {}
        out: dict = {}
        for ds_id, name in rows:
            out.setdefault(str(ds_id), []).append(name)
        return out

    async def _last_used_at_by_ds(self, db: AsyncSession, organization: Organization, current_user: User, data_sources) -> dict:
        """{data_source_id: when this user last conversed with that agent}.

        Attachment alone is the wrong signal: a fresh report attaches every
        agent the user can see, so association would stamp the whole list as
        "just used" every time someone opens a blank report. Only reports that
        actually got a turn count, which is what makes the ordering mean
        anything. One grouped query for the whole list.
        """
        from app.models.report import Report
        from app.models.completion import Completion
        from app.models.report_data_source_association import (
            report_data_source_association as assoc,
        )

        ds_ids = [str(d.id) for d in (data_sources or [])]
        if not ds_ids or not current_user:
            return {}
        try:
            rows = (await db.execute(
                select(assoc.c.data_source_id, func.max(Report.last_activity_at))
                .select_from(assoc.join(Report, assoc.c.report_id == Report.id))
                .where(
                    Report.organization_id == str(organization.id),
                    Report.user_id == str(current_user.id),
                    assoc.c.data_source_id.in_(ds_ids),
                    exists().where(Completion.report_id == Report.id),
                )
                .group_by(assoc.c.data_source_id)
            )).all()
        except Exception as e:
            logger.error(f"_last_used_at_by_ds failed: {e}")
            return {}
        return {str(ds_id): last for ds_id, last in rows if last is not None}

    async def get_active_data_sources(self, db: AsyncSession, organization: Organization, current_user: User = None, include_unconnected: bool = False, show_all: bool = False, channel: str | None = None) -> List[DataSourceListItemSchema]:
        """Get all active data sources for an organization that the user has access to, compact list shape.

        When ``channel`` is provided (an external channel type such as ``"slack"``,
        ``"teams"`` or ``"mcp"``), agents that have been configured as unavailable
        in that channel are excluded. ``None`` (internal/web) applies no channel
        gating.

        When ``show_all`` is requested AND the caller holds org-wide data-source
        governance, the membership filter is dropped (admin "show all" view) and
        entries the caller isn't a member of are flagged ``admin_only``.
        """
        # See get_data_sources above for the lazyload("*") rationale — same
        # cascade applies here. The list schema doesn't expose
        # data_source_memberships, so we don't eager-load it.
        stmt = (
            select(DataSource)
            .options(
                lazyload("*"),
                selectinload(DataSource.connections).options(lazyload("*")),
            )
            .where(
                DataSource.organization_id == organization.id,
                DataSource.is_active == True
            )
        )
        
        # Apply access control if user is provided (same logic as get_data_sources).
        # When ``show_all`` is requested AND the caller holds org-wide data-source
        # governance, drop the membership filter and return every DS in the org —
        # the admin "show all" view. Entries the admin isn't a member of are
        # flagged ``admin_only`` below.
        member_id_set: set = set()
        show_all_effective = False
        if current_user:
            from app.core.permission_resolver import (
                get_member_data_source_ids,
                can_view_all_data_sources,
            )
            member_ids = await get_member_data_source_ids(
                db, str(current_user.id), str(organization.id)
            )
            member_id_set = {str(m) for m in member_ids}
            if show_all:
                show_all_effective = await can_view_all_data_sources(
                    db, str(current_user.id), str(organization.id)
                )
            if not show_all_effective:
                clauses = [DataSource.is_public == True]
                if member_ids:
                    clauses.append(DataSource.id.in_(member_ids))
                stmt = stmt.filter(or_(*clauses))

        result = await db.execute(stmt)
        data_sources = result.scalars().all()
        from app.services.connected_application_service import filter_agents
        data_sources = await filter_agents(db, data_sources, organization.id)

        # Batch the per-connection indexing + table-count lookups across the
        # whole list so building N agents doesn't issue N×(queries) — the N+1
        # that made the admin "show all" view slow as the org's agent count grew.
        # Table counts are skipped outright: this list feeds the agent pickers
        # (prompt box, mention menu, /agents tree), none of which render a
        # catalog count, and counting means an aggregate over every row in
        # datasource_tables on every call.
        indexing_by_conn, table_count_by_conn, legacy_count_by_ds = (
            await self._bulk_connection_aux(
                db, data_sources, defer_indexing_events=True, include_table_counts=False
            )
        )

        # Same treatment for the per-user credential lookups behind user_status:
        # two queries for the whole list instead of two per connection.
        from app.services.connection_identity import UserCredentialIndex
        cred_index = await UserCredentialIndex.build(
            db, current_user,
            connection_ids=[str(c.id) for d in data_sources for c in (d.connections or [])],
            data_source_ids=[str(d.id) for d in data_sources],
        )
        cached_by_ds = await self._cached_table_names_by_ds(db, data_sources)
        last_used_by_ds = await self._last_used_at_by_ds(
            db, organization, current_user, data_sources
        )
        # The current user's chat on/off choices for connectors, batched: one
        # query for the whole list. Only ids switched OFF come back (default ON).
        disabled_connector_ids: set = set()
        from app.ai.tools.implementations.agent_focus_common import _is_personal_connector
        if current_user:
            from app.services.connector_preference_service import get_disabled_connector_ids
            disabled_connector_ids = await get_disabled_connector_ids(
                db, str(current_user.id), str(organization.id),
                data_source_ids=[str(d.id) for d in data_sources],
            )

        # Compute once whether the current user has admin-level access to data sources
        # (full_admin_access or org-level create_data_source).
        has_update_perm = False
        is_gov = False
        manage_ids: set = set()
        resolved = None
        if current_user:
            try:
                from app.core.permission_resolver import resolve_permissions, FULL_ADMIN
                resolved = await resolve_permissions(
                    db, str(current_user.id), str(organization.id)
                )
                has_update_perm = (
                    FULL_ADMIN in resolved.org_permissions
                    or resolved.has_org_permission("create_data_source")
                )
                # Managers (governance or per-DS `manage`) may also see/use their
                # own draft agents in the selector; everyone else gets published.
                is_gov = (
                    FULL_ADMIN in resolved.org_permissions
                    or resolved.has_org_permission("manage_connections")
                )
                manage_ids = {
                    str(rid)
                    for (rtype, rid), perms in resolved.resource_permissions.items()
                    if rtype == "data_source" and "manage" in perms
                }
            except Exception:
                has_update_perm = False
                resolved = None

        items: list[DataSourceListItemSchema] = []
        for d in data_sources:
            # Publishing-lifecycle visibility:
            #   disabled → off everywhere; only surfaced in the admin "show all"
            #              view so managers can find and re-enable them
            #   draft    → only managers (governance / per-DS manage)
            #   published → everyone with access
            publish_status = getattr(d, "publish_status", "published") or "published"
            if publish_status == "disabled" and not show_all_effective:
                continue
            if publish_status == "draft" and not (is_gov or str(d.id) in manage_ids):
                continue
            # `development` agents are hidden from the selector for everyone but
            # agent admins (manage_evals on this agent).
            if self._development_hidden(
                getattr(d, "reliability_status", "training"), d.id, is_gov, resolved
            ):
                continue
            # Channel availability gating (external channels only).
            if not d.is_available_in(channel):
                continue
            # Build connections list (indexing read from the batched map above
            # instead of per-connection queries; table counts not computed —
            # see the _bulk_connection_aux call).
            connections_list = await self._build_connections_list(
                db=db,
                data_source=d,
                current_user=current_user,
                live_test=False,
                indexing_by_conn=indexing_by_conn,
                table_count_by_conn=table_count_by_conn,
                legacy_count_by_ds=legacy_count_by_ds,
                include_indexing_events=False,
                include_config=False,
                include_table_counts=False,
                cred_index=cred_index,
            )
            conn = d.connections[0] if d.connections else None

            s = DataSourceListItemSchema(
                id=str(d.id),
                owner_user_id=str(d.owner_user_id) if getattr(d, "owner_user_id", None) else None,
                can_move_from_folder=bool(resolved and resolved.has_resource_permission("data_source", d.id, "manage")
                                          and (not d.folder_id or resolved.has_resource_permission("folder", d.folder_id, "manage"))),
                limited_access=not d.inherits_folder_access,
                folder_id=d.folder_id if d.folder_id and resolved and resolved.has_resource_permission("folder", d.folder_id, "view") else None,
                name=d.name,
                conversation_starters=getattr(d, "conversation_starters", None),
                description=getattr(d, "description", None),
                created_at=d.created_at,
                status=("active" if bool(d.is_active) else "inactive"),
                is_public=bool(d.is_public),
                publish_status=publish_status,
                reliability_status=getattr(d, "reliability_status", "training") or "training",
                icon=getattr(d, "icon", None),
                last_used_at=last_used_by_ds.get(str(d.id)),
                connections=connections_list,
                cached_tables=cached_by_ds.get(str(d.id), []),
                is_connector=_ds_is_connector(d),
                kind=_ds_kind(d),
                kind_explicit=getattr(d, "kind", None),
                connector_key=_ds_connector_key(d),
                # Personal connectors only: the chat toggle state (default ON).
                # Agents and shared/org-wide connectors leave this None — the
                # run-time filter only drops personal connectors, so only they
                # may report a toggle state (same predicate the filter uses).
                chat_enabled=(str(d.id) not in disabled_connector_ids) if _is_personal_connector(d) else None,
                # Legacy fields from first connection for backward compatibility
                type=conn.type if conn else None,
                auth_policy=conn.auth_policy if conn else None,
                user_status=connections_list[0].user_status if connections_list else None,
                # Flag entries surfaced only by the admin "show all" view:
                # private and not an explicit membership of the caller.
                admin_only=(
                    show_all_effective
                    and not bool(d.is_public)
                    and str(d.id) not in member_id_set
                ),
            )

            # Exclude user_required data sources lacking user credentials,
            # unless the user has permission to update data sources (admin/editor)
            # or the caller explicitly opted in via include_unconnected (so the
            # client can surface a "Connect" action for them).
            auth_policy = conn.auth_policy if conn else "system_only"
            if auth_policy == "user_required" and current_user:
                try:
                    has_user_creds = getattr(s.user_status, "has_user_credentials", False)
                except Exception:
                    has_user_creds = False
                if not has_user_creds and not has_update_perm and not include_unconnected:
                    continue
            items.append(s)
        return items

    async def get_public_data_sources(self, db: AsyncSession, organization: Organization, channel: str | None = None) -> List[DataSourceListItemSchema]:
        """
        Get only public active data sources with system_only auth for an organization.
        Used for Slack channel mentions where we can't rely on individual user credentials.
        Only includes data sources that use system-level credentials (auth_policy="system_only").

        When ``channel`` is provided, agents configured as unavailable in that
        channel are excluded.
        """
        stmt = (
            select(DataSource)
            .options(
                lazyload("*"),
                selectinload(DataSource.connections).options(lazyload("*")),
            )
            .where(
                DataSource.organization_id == organization.id,
                DataSource.is_active == True,
                DataSource.is_public == True,  # Only public data sources
                # Slack channel mentions have no manager context — only ever
                # expose published agents (never draft/disabled).
                DataSource.publish_status == "published",
            )
        )

        result = await db.execute(stmt)
        data_sources = result.scalars().all()

        # Batch per-connection indexing + table-count lookups (avoid N+1).
        indexing_by_conn, table_count_by_conn, legacy_count_by_ds = (
            await self._bulk_connection_aux(db, data_sources, defer_indexing_events=True)
        )
        cached_by_ds = await self._cached_table_names_by_ds(db, data_sources)

        items: list[DataSourceListItemSchema] = []
        for d in data_sources:
            # Channel availability gating (external channels only).
            if not d.is_available_in(channel):
                continue
            # Only include data sources every channel member can actually
            # query. A channel mention is public and cannot stand in for an
            # individual's credentials, so ANY delegated connection disqualifies
            # the agent — not just the first one.
            #
            # This asked `connections[0]`, so a MIXED agent (system_only
            # warehouse first, delegated Power BI second) reported
            # "system_only" and was offered in the channel anyway — precisely
            # what this filter exists to prevent. Channel members who have not
            # connected their own account then get "Connect required" from an
            # agent the channel advertised, and an owner or admin mentioning it
            # reaches the system-credentials fallback in a public channel.
            if any(
                (getattr(c, "auth_policy", None) or "system_only") == "user_required"
                for c in (d.connections or [])
            ):
                continue
            # Legacy response fields only: the schema still carries a single
            # `type` and `auth_policy`, so they report the first connection's.
            # Everything that decides BEHAVIOUR above is per connection; these
            # two are display shape the API has always had.
            conn = d.connections[0] if d.connections else None
            auth_policy = (getattr(conn, "auth_policy", None) or "system_only") if conn else "system_only"

            connections_list = await self._build_connections_list(
                db=db,
                data_source=d,
                current_user=None,
                live_test=False,
                indexing_by_conn=indexing_by_conn,
                table_count_by_conn=table_count_by_conn,
                legacy_count_by_ds=legacy_count_by_ds,
                include_indexing_events=False,
                include_config=False,
            )

            s = DataSourceListItemSchema(
                id=str(d.id),
                owner_user_id=str(d.owner_user_id) if getattr(d, "owner_user_id", None) else None,
                name=d.name,
                conversation_starters=getattr(d, "conversation_starters", None),
                description=getattr(d, "description", None),
                created_at=d.created_at,
                status=("active" if bool(d.is_active) else "inactive"),
                publish_status=getattr(d, "publish_status", "published") or "published",
                reliability_status=getattr(d, "reliability_status", "training") or "training",
                icon=getattr(d, "icon", None),
                connections=connections_list,
                cached_tables=cached_by_ds.get(str(d.id), []),
                is_connector=_ds_is_connector(d),
                kind=_ds_kind(d),
                kind_explicit=getattr(d, "kind", None),
                connector_key=_ds_connector_key(d),
                type=conn.type if conn else None,
                auth_policy=auth_policy,
                user_status=connections_list[0].user_status if connections_list else None,
            )
            items.append(s)
        return items

    # Channels an agent can be made available in. Keeping this catalog here (vs.
    # hard-coded in the route/UI) keeps the backend the single source of truth.
    CHANNEL_CATALOG = [
        {"key": "slack", "name": "Slack"},
        {"key": "teams", "name": "Microsoft Teams"},
        {"key": "whatsapp", "name": "WhatsApp"},
        {"key": "google_chat", "name": "Google Chat"},
        {"key": "email", "name": "Email"},
        {"key": "mcp", "name": "MCP"},
    ]

    async def get_connected_channels(self, db: AsyncSession, organization: Organization) -> List[dict]:
        """Return the channel catalog annotated with whether each channel is
        connected for this organization.

        A platform channel (Slack/Teams/WhatsApp/email) is "connected" when an
        active ``ExternalPlatform`` row exists; MCP is "connected" when the
        ``mcp_enabled`` org setting is on. The new-agent UI uses this to render a
        channel-availability toggle for each connected channel.
        """
        from app.models.external_platform import ExternalPlatform

        result = await db.execute(
            select(ExternalPlatform.platform_type).where(
                ExternalPlatform.organization_id == organization.id,
                ExternalPlatform.is_active == True,
            )
        )
        active_types = {row for row in result.scalars().all()}

        mcp_enabled = False
        try:
            if organization.settings:
                cfg = organization.settings.get_config("mcp_enabled")
                mcp_enabled = bool(cfg and getattr(cfg, "value", False))
        except Exception:
            mcp_enabled = False

        channels = []
        for c in self.CHANNEL_CATALOG:
            connected = (c["key"] == "mcp" and mcp_enabled) or (c["key"] in active_types)
            channels.append({**c, "connected": connected})
        return channels

    async def get_data_source_fields(self, db: AsyncSession, data_source_type: str, organization: Organization, current_user: User, auth_type: str | None = None, auth_policy: str | None = None):
        from app.schemas.data_source_registry import get_entry
        try:
            get_entry(data_source_type)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e))
        try:
            # Resolve schemas via registry
            config_schema = config_schema_for(data_source_type)
            from app.schemas.data_source_registry import credentials_schema_for, supports_user_auth
            from app.services.connection_service import sign_in_only_auth
            from app.schemas.data_source_registry import member_identity_auth
            entry = get_entry(data_source_type)
            # Filter auth variants by policy if provided (system_only vs user_required)
            from app.schemas.data_source_registry import auth_variant_enabled

            def allowed(mode: str) -> bool:
                variant = entry.credentials_auth.by_auth.get(mode)
                # A method that borrows the deployment's own identity is only
                # offered once the operator has enabled it.
                if variant is not None and not auth_variant_enabled(variant):
                    return False
                try:
                    scopes = (variant or {}).scopes or []
                except Exception:
                    scopes = []
                if not auth_policy or auth_policy == "system_only":
                    return "system" in scopes
                if auth_policy == "user_required":
                    return "user" in scopes
                return True
            # Build config fields
            config_fields = self._extract_fields_from_schema(schema=config_schema)
            # Build credentials fields for default and for all auth modes
            # If a policy is specified and the chosen auth_type is not allowed, drop it so default applies
            if auth_type and not allowed(auth_type):
                auth_type = None
            default_credentials_schema = credentials_schema_for(data_source_type, auth_type)
            credentials_fields = self._extract_fields_from_schema(schema=default_credentials_schema)
            credentials_by_auth: dict[str, dict] = {}
            for mode, variant in (entry.credentials_auth.by_auth or {}).items():
                if not allowed(mode):
                    continue
                try:
                    credentials_by_auth[mode] = self._extract_fields_from_schema(schema=variant.schema)
                except Exception:
                    continue
            # Get titles/descriptions and auth metadata
            catalog = {d.get("type"): d for d in list_available_data_sources()}
            meta = catalog.get(data_source_type) or {}
            return {
                "config": config_fields,
                "credentials": credentials_fields,
                "credentials_by_auth": credentials_by_auth,
                "type": data_source_type,
                "title": meta.get("title"),
                "description": meta.get("description"),
                # Surface the registry axes so frontend forms / sign-in modals
                # can render the right UX without hardcoding type lists.
                "data_shape": entry.data_shape,
                "catalog_ownership": entry.catalog_ownership,
                "ui_form": entry.ui_form,
                "personal_connector": entry.personal_connector,
                # Numbered setup steps rendered above the fields (None for most types).
                "setup_guide": meta.get("setup_guide"),
                "auth": {
                    "default": entry.credentials_auth.default,
                    # scopes + catalog_ownership let a form tell a shared
                    # (service) option from a per-user one without a type list.
                    "by_auth": {
                        k: {
                            "title": v.title,
                            "description": v.description,
                            "scopes": list(v.scopes or []),
                            "catalog_ownership": v.catalog_ownership or entry.catalog_ownership,
                        }
                        for k, v in (entry.credentials_auth.by_auth or {}).items() if allowed(k)
                    },
                    "policy": auth_policy or "system_only",
                },
                # False when no variant has the `user` scope: the form hides the
                # "Require user authentication" toggle (nothing to require).
                "supports_user_auth": supports_user_auth(data_source_type),
                # Auth variants whose connections are per-user by construction
                # (an OAuth application only users sign in through): the form
                # shows them as "each user signs in", without the toggle.
                "sign_in_only_auth": sorted(sign_in_only_auth(data_source_type)),
                # Variants that sign each member in by their own BOW identity
                # (variant -> "email"): nothing for a member to connect.
                "member_identity_auth": member_identity_auth(data_source_type),
                # True when per-user authentication needs no shared account:
                # the form hides the system credentials once the toggle is on.
                "user_auth_without_system_credentials": bool(entry.user_auth_without_system_credentials),
            }
        except Exception as e:
            raise ValueError(f"Schema not found for {data_source_type}: {str(e)}")
    
    async def delete_data_source(self, db: AsyncSession, data_source_id: str, organization: Organization, current_user: User):
        # Rollbacks expire ORM instances. Keep scalar ids for the FK retry and
        # audit paths so error handling never triggers async lazy IO.
        organization_id = str(organization.id)
        current_user_id = str(current_user.id)
        result = await db.execute(select(DataSource).filter(DataSource.id == data_source_id, DataSource.organization_id == organization_id))
        data_source = result.scalar_one_or_none()
        if not data_source:
            raise HTTPException(status_code=404, detail="Data source not found")

        # Capture details before deletion for audit
        data_source_name = data_source.name

        # Refuse BEFORE deleting anything if a reference this procedure does
        # not clear still points at the agent: the steps below commit as they
        # go, so a key that blocks the final DELETE would otherwise leave the
        # agent in place with its instructions and saved queries already gone.
        await self._assert_nothing_blocks_agent_delete(db, data_source_id, data_source_name)

        # 0) Content scoped ONLY to this agent goes with it: instructions,
        #    saved queries (entities) and eval test cases attached to this
        #    agent and to no other are deleted; anything shared with another
        #    agent is merely detached from this one; global content is
        #    untouched. Dropping only the association rows would leave e.g. an
        #    instruction with no data sources, which the app treats as
        #    *global* (visible to every org member and loaded into every
        #    agent's context) — a silent org-wide publish of this agent's
        #    private knowledge. The agent's instruction folders go too.
        await self._delete_agent_scoped_instructions(
            db, data_source, organization=organization, current_user=current_user
        )
        await self._delete_agent_scoped_entities(
            db, data_source, organization=organization, current_user=current_user
        )
        await self._delete_agent_scoped_test_cases(db, data_source_id)

        # 1) Delete per-user overlay columns and tables (they hard-FK the data source)
        #    Delete columns via subquery of overlay table ids, then overlay tables.
        overlay_ids_subq = select(UserOverlayTable.id).where(UserOverlayTable.data_source_id == data_source_id)
        await db.execute(
            delete(UserOverlayColumn).where(
                UserOverlayColumn.user_data_source_table_id.in_(overlay_ids_subq)
            )
        )
        await db.execute(
            delete(UserOverlayTable).where(UserOverlayTable.data_source_id == data_source_id)
        )

        # 2) Remove direct child rows managed by ORM on update but not guaranteed by DB cascades
        await db.execute(
            delete(DataSourceMembership).where(DataSourceMembership.data_source_id == data_source_id)
        )
        await db.execute(
            delete(UserDataSourceCredentials).where(UserDataSourceCredentials.data_source_id == data_source_id)
        )
        # Nightly-learning run log for this agent (history of a deleted agent).
        from app.models.dream_run import DreamRun
        await db.execute(delete(DreamRun).where(DreamRun.data_source_id == data_source_id))

        # A suite's data_source_id is only its Drafts home, not ownership.
        # Preserve the suite and its cases as org-level content when its agent
        # goes away. Older production constraints lack ON DELETE SET NULL, so
        # this explicit update is required even after the model is corrected.
        await db.execute(
            update(TestSuite)
            .where(TestSuite.data_source_id == data_source_id)
            .values(data_source_id=None)
        )

        # 2b) Detach this agent from any trigger webhooks. The M2M is declared
        #     only on the Webhook side (Webhook.data_sources), so the ORM has no
        #     idea the secondary table points at us and leaves the rows behind —
        #     Postgres then rejects the parent DELETE with
        #     webhook_data_source_association_data_source_id_fkey. SQLite never
        #     enforced the FK, which is why this only ever bit in production.
        await db.execute(
            delete(webhook_data_source_association).where(
                webhook_data_source_association.c.data_source_id == data_source_id
            )
        )

        # 2c) Same for projects that list this agent among their defaults
        #     (Project.data_sources is declared only on the Project side). The
        #     project stays; it just no longer offers this agent.
        await db.execute(
            delete(project_data_source_association).where(
                project_data_source_association.c.data_source_id == data_source_id
            )
        )

        #     The same for harnesses attached to it (Harness.data_sources). The
        #     harness stays; one left with no agent is a private harness for
        #     all conversations (never public, never the default), which its
        #     managers can re-attach or delete.
        from app.models.harness import harness_data_source_association
        await db.execute(
            delete(harness_data_source_association).where(
                harness_data_source_association.c.data_source_id == data_source_id
            )
        )

        # 3) Delete dependent metadata resources first (they FK both data source
        #    and jobs), then the indexing jobs. Set-based: an agent over a large
        #    file source has thousands of them, and loading and deleting each
        #    through the ORM made deleting such an agent take minutes. Nothing
        #    else is lost: instructions.source_metadata_resource_id and
        #    instruction_builds.metadata_indexing_job_id are ON DELETE SET NULL
        #    in the database.
        await db.execute(
            delete(MetadataResource)
            .where(MetadataResource.data_source_id == data_source_id)
            .execution_options(synchronize_session=False)
        )

        # 4) Delete metadata indexing jobs for this data source
        await db.execute(
            delete(MetadataIndexingJob)
            .where(MetadataIndexingJob.data_source_id == data_source_id)
            .execution_options(synchronize_session=False)
        )

        # 4b) The agent's table stats and usage/feedback history. The ORM
        #     cascade on DataSource deleted these one row at a time on the final
        #     DELETE; do it in one statement each, once, outside the retry loop.
        for model in agent_history_models():
            await db.execute(
                delete(model)
                .where(model.data_source_id == data_source_id)
                .execution_options(synchronize_session=False)
            )

        # 5) Delete any linked git repository for this data source
        repo_q = await db.execute(
            select(GitRepository).where(
                GitRepository.data_source_id == data_source_id,
                GitRepository.organization_id == organization.id,
            )
        )
        repo = repo_q.scalar_one_or_none()
        if repo:
            await db.delete(repo)

        # Apply deletions before removing the data source to avoid NULLing non-nullable FKs
        await db.commit()

        # 6) Delete schema tables and the data source, retrying if a concurrent
        #    connection-indexing job re-creates datasource_tables rows in between.
        #    Creating a domain from an existing connection can start background
        #    indexing that syncs DataSourceTable for every linked data source, so
        #    rows may reappear after we clear them but before the data source is
        #    removed, causing a foreign-key violation. Re-clear and retry until
        #    the indexer stops producing rows.
        from app.services.rbac_service import delete_grants_on
        max_attempts = 8
        for attempt in range(max_attempts):
            # Delete (possibly re-created) schema tables for this data source
            await self.delete_data_source_tables(db=db, data_source_id=data_source_id, organization=organization, current_user=current_user)
            # The bulk deletes bypass the session (expire_on_commit=False keeps
            # whatever it loaded). Expire the collections the ORM cascades over
            # on this DELETE so it reads them afresh — empty — instead of acting
            # on rows that are already gone.
            db.expire(data_source, list(_AGENT_BULK_CLEARED_COLLECTIONS))
            try:
                # Who may use this agent: polymorphic rows, no foreign key.
                await delete_grants_on(db, organization_id, "data_source", data_source_id)
                await db.delete(data_source)
                await db.commit()
                break
            except IntegrityError:
                await db.rollback()
                if attempt == max_attempts - 1:
                    raise
                # The data source object is expired after rollback; re-fetch it.
                result = await db.execute(select(DataSource).filter(DataSource.id == data_source_id, DataSource.organization_id == organization_id))
                data_source = result.scalar_one_or_none()
                if not data_source:
                    # Already removed elsewhere; nothing left to delete.
                    break
                await asyncio.sleep(min(0.2 * (attempt + 1), 1.0))

        # Audit log
        try:
            await audit_service.log(
                db=db,
                organization_id=organization_id,
                action="data_source.deleted",
                user_id=current_user_id,
                resource_type="data_source",
                resource_id=str(data_source_id),
                details={"name": data_source_name},
            )
        except Exception:
            pass

        return {"message": "Data source deleted successfully"}

    async def _delete_agent_scoped_instructions(
        self,
        db: AsyncSession,
        data_source: DataSource,
        *,
        organization: Organization,
        current_user: User,
    ) -> List[str]:
        """Remove an agent's instruction scope before the agent row is deleted.

        - Instructions attached to this agent and to no other are soft-deleted
          together through ``InstructionService.bulk_delete_instructions``
          (pending suggestions are voided, ONE removal build is recorded),
          plus an ``instruction.deleted`` audit row per instruction.
        - The remaining association rows (shared instructions) are dropped so
          the shared instruction keeps only its other agents.
        - The agent's folders and their placements are deleted. Folders
          hard-FK the agent with no ON DELETE rule, so on Postgres leaving them
          behind makes the parent DELETE fail.

        Returns the ids of the instructions that were deleted.
        """
        from app.models.instruction import Instruction, instruction_data_source_association as assoc
        from app.models.instruction_directory import InstructionDirectory, InstructionDirectoryPlacement

        data_source_id = str(data_source.id)

        from app.models.folder import folder_instructions
        attached_elsewhere = (
            select(assoc.c.instruction_id)
            .where(assoc.c.data_source_id != data_source_id)
        )
        only_here_q = await db.execute(
            select(Instruction.id, Instruction.title)
            .join(assoc, assoc.c.instruction_id == Instruction.id)
            .where(
                assoc.c.data_source_id == data_source_id,
                Instruction.organization_id == str(organization.id),
                Instruction.deleted_at.is_(None),
                ~Instruction.id.in_(attached_elsewhere),
                # A folder-created rule that has left every folder is in the same
                # spot: with this agent gone it would apply to nobody (and fail to
                # export), so it goes too, as folder deletion does.
                ~Instruction.id.in_(select(folder_instructions.c.instruction_id)),
            )
        )
        titles = {str(row[0]): row[1] for row in only_here_q.fetchall()}
        only_here = list(titles)

        # One soft-delete + one removal build for the whole set. Calling
        # delete_instruction per row built, finalized and promoted a full copy
        # of main for every instruction (O(agent instructions x org
        # instructions), each promote waiting on the shared main-build lock),
        # and committed each delete on its own, so a request that died midway
        # left the agent alive with part of its instructions already gone.
        if only_here:
            instruction_service = InstructionService()
            result = await instruction_service.bulk_delete_instructions(
                db, only_here, current_user=current_user, organization=organization
            )
            deleted = [iid for iid in only_here if iid not in set(result.failed_ids)]
            # bulk_delete_instructions writes no audit rows; keep the
            # per-instruction trail the single delete path records.
            for instruction_id in deleted:
                await audit_service.log(
                    db=db,
                    organization_id=str(organization.id),
                    action="instruction.deleted",
                    user_id=str(current_user.id),
                    resource_type="instruction",
                    resource_id=instruction_id,
                    details={"title": titles[instruction_id]},
                    commit=False,
                )
            await db.commit()
            only_here = deleted

        # Detach whatever is still linked (instructions shared with other
        # agents, plus the rows of the instructions just soft-deleted).
        await db.execute(delete(assoc).where(assoc.c.data_source_id == data_source_id))
        # The ORM already holds this collection (lazy="selectin"); expire it so
        # the parent DELETE does not try to remove the same rows again.
        db.expire(data_source, ["instructions"])

        directory_ids = select(InstructionDirectory.id).where(
            InstructionDirectory.data_source_id == data_source_id
        )
        await db.execute(
            delete(InstructionDirectoryPlacement).where(
                InstructionDirectoryPlacement.directory_id.in_(directory_ids)
            )
        )
        await db.execute(
            delete(InstructionDirectory).where(InstructionDirectory.data_source_id == data_source_id)
        )

        if only_here:
            logger.info(
                "Deleted %d instruction(s) scoped only to data source %s",
                len(only_here), data_source_id,
            )
        return only_here

    @staticmethod
    async def _assert_nothing_blocks_agent_delete(db: AsyncSession, data_source_id: str, name: str) -> None:
        """Raise before any delete when a table this procedure does not clear
        (see AGENT_DELETE_CLEARS) still references the agent through a foreign
        key the database would enforce."""
        from sqlalchemy import func
        from app.models.base import metadata
        from app.errors import AppError, ErrorCode

        for table in metadata.tables.values():
            if table.name in AGENT_DELETE_CLEARS or table.name in AGENT_DELETE_KEEPS:
                continue
            for fk in table.foreign_keys:
                if fk.column.table.name != "data_sources":
                    continue
                if (fk.ondelete or "").upper() in ("CASCADE", "SET NULL"):
                    continue
                count = (await db.execute(
                    select(func.count()).select_from(table).where(fk.parent == data_source_id)
                )).scalar() or 0
                if count:
                    raise AppError.conflict(
                        ErrorCode.DATA_SOURCE_IN_USE,
                        f'Agent "{name}" is still referenced by {table.name}, so it cannot be deleted. Nothing was deleted.',
                        agent=name, reference=table.name,
                    )

    async def _delete_agent_scoped_entities(
        self,
        db: AsyncSession,
        data_source: DataSource,
        *,
        organization: Organization,
        current_user: User,
    ) -> List[str]:
        """Same rule as instructions, for saved queries (entities).

        Entities attached to this agent and to no other are deleted through
        ``EntityService.delete_entity`` (audit row written); entities shared
        with another agent lose only this agent's association row.
        Returns the ids of the entities that were deleted.
        """
        from app.models.entity import entity_data_source_association as assoc
        from app.services.entity_service import EntityService

        data_source_id = str(data_source.id)

        # The same list the delete warning shows (entity_dependencies).
        from app.services.entity_dependencies import agent_scoped_entity_ids
        only_here = await agent_scoped_entity_ids(db, str(organization.id), data_source_id)

        entity_service = EntityService()
        for entity_id in only_here:
            await entity_service.delete_entity(
                db, entity_id, organization=organization, current_user=current_user
            )

        # Detach the shared entities; the ORM collection is lazy="select" and
        # not loaded, so expiring it keeps the parent DELETE from reloading
        # (and re-deleting) these rows.
        await db.execute(delete(assoc).where(assoc.c.data_source_id == data_source_id))
        db.expire(data_source, ["entities"])

        if only_here:
            logger.info(
                "Deleted %d entity(ies) scoped only to data source %s",
                len(only_here), data_source_id,
            )
        return only_here

    async def _delete_agent_scoped_test_cases(self, db: AsyncSession, data_source_id: str) -> List[str]:
        """Same rule as instructions, for eval test cases.

        A case targets agents through ``TestCase.data_source_ids_json``. A case
        targeting only this agent is soft-deleted (the same soft delete
        ``TestCaseService.delete_case`` performs — TestResult rows FK the case,
        so it is never hard-deleted). A case that also targets other agents
        just loses this agent's id; an agent-less case runs against every
        agent and is untouched. The suite the cases live in is not touched
        here: ``delete_data_source`` re-homes it to the org (see the
        ``TestSuite`` update there).
        Returns the ids of the cases that were deleted.
        """
        from app.core.eval_scope import _targets_agent
        from app.models.eval import TestCase

        data_source_id = str(data_source_id)
        rows = (await db.execute(
            select(TestCase)
            .join(TestSuite, TestCase.suite_id == TestSuite.id)
            .where(
                TestCase.deleted_at.is_(None),
                _targets_agent(TestCase.data_source_ids_json, data_source_id),
            )
        )).scalars().all()

        from app.models.folder import folder_eval_suites
        suite_ids = {case.suite_id for case in rows}
        folder_suites = set(await db.scalars(select(TestSuite.id).where(
            TestSuite.id.in_(suite_ids),
            TestSuite.owner_folder_id.is_not(None) | TestSuite.id.in_(select(folder_eval_suites.c.suite_id)),
        )))

        deleted: List[str] = []
        now = datetime.utcnow()
        for case in rows:
            targets = [str(x) for x in (case.data_source_ids_json or [])]
            if data_source_id not in targets:
                # Textual pre-filter false positive (id embedded in another value).
                continue
            remaining = [x for x in targets if x != data_source_id]
            if remaining:
                case.data_source_ids_json = remaining
            elif case.suite_id in folder_suites:
                # Preserve this shared suite's case and its original pinned target.
                # It cannot run until a manager gives it an available target.
                case.status = "archived"
            else:
                case.deleted_at = now
                deleted.append(str(case.id))
            db.add(case)

        if deleted:
            logger.info(
                "Deleted %d eval case(s) scoped only to data source %s",
                len(deleted), data_source_id,
            )
        return deleted

    async def delete_data_source_tables(self, db: AsyncSession, data_source_id: str, organization: Organization, current_user: User):
        """Delete the agent's catalog rows and the rows hanging off each of them.

        Set-based on purpose: a file agent (OneDrive, SharePoint, Drive, S3)
        keeps one catalog row per file — up to tens of thousands — and the ORM
        cascade issued a DELETE plus a lazy SELECT per child relationship for
        every row, which made deleting such an agent take minutes. The children
        are cleared first (catalog_row_child_models); keys with their own
        ON DELETE rule (column_stats, user overlay tables) are left to the
        database, as the ORM did.
        """
        from app.models.table_usage_event import TableUsageEvent

        table_ids = select(DataSourceTable.id).where(DataSourceTable.datasource_id == data_source_id)
        for model in catalog_row_child_models():
            await db.execute(
                delete(model)
                .where(model.datasource_table_id.in_(table_ids))
                .execution_options(synchronize_session=False)
            )
        # A conversation's usage history goes with the table, as it always
        # did. A published dashboard's rows (report_id NULL) outlive it, their
        # link cleared (ON DELETE SET NULL, which SQLite does not enforce): a
        # schema change still finds the dashboards that read the table.
        await db.execute(
            delete(TableUsageEvent)
            .where(TableUsageEvent.datasource_table_id.in_(table_ids),
                   TableUsageEvent.report_id.isnot(None))
            .execution_options(synchronize_session=False)
        )
        await db.execute(
            update(TableUsageEvent)
            .where(TableUsageEvent.datasource_table_id.in_(table_ids))
            .values(datasource_table_id=None)
            .execution_options(synchronize_session=False)
        )
        await db.execute(
            delete(DataSourceTable)
            .where(DataSourceTable.datasource_id == data_source_id)
            .execution_options(synchronize_session=False)
        )
        await db.commit()
        return {"message": "Data source tables deleted successfully"}
    
    async def test_data_source_connection(self, db: AsyncSession, data_source_id: str, organization: Organization, current_user: User, persist: bool = True):
        """``persist=False`` (view-level callers) returns the probe result
        without writing connection status or the agent's ``is_active``."""
        from sqlalchemy.orm import selectinload
        from app.services.connection_service import ConnectionService

        try:
            # Find the data source with connections eager-loaded
            result = await db.execute(
                select(DataSource)
                .options(selectinload(DataSource.connections))
                .filter(
                    DataSource.id == data_source_id,
                    DataSource.organization_id == organization.id
                )
            )
            data_source = result.scalar_one_or_none()
            if not data_source:
                raise ValueError(f"Data source not found: {data_source_id}")

            if not data_source.connections:
                # Nothing to reach, so nothing is broken: an agent with no
                # connection is healthy by definition.
                return {"success": True, "message": "Agent has no connections", "no_connections": True}

            # Test all connections using ConnectionService (which caches results)
            conn_service = ConnectionService()
            all_success = True
            last_status = None
            for conn in data_source.connections:
                try:
                    last_status = await conn_service.test_connection(
                        db=db,
                        connection_id=str(conn.id),
                        organization=organization,
                        current_user=current_user,
                        persist=persist,
                        data_source_id=str(data_source.id),
                    )
                    success = bool(last_status.get("success")) if isinstance(last_status, dict) else bool(last_status)
                    if not success:
                        all_success = False
                except Exception as e:
                    all_success = False
                    last_status = {"success": False, "message": str(e)}

            # Reflect connectivity on the org-wide flag only when every
            # connection is shared (system_only): then a failed probe means the
            # agent is broken for everybody. On a per-user connection it says
            # something about the caller only (not signed in, an expired
            # token). The policy lives on the connection; the agent no longer
            # carries one, so reading it there always saw the default.
            shared_only = all(
                (getattr(conn, "auth_policy", None) or "system_only") == "system_only"
                for conn in data_source.connections
            )
            if persist and shared_only:
                # Follow the connections' own flags rather than this one probe:
                # test_connection deactivates a shared connection only after
                # several failures in a row, and the agent must agree with it.
                for conn in data_source.connections:
                    await db.refresh(conn, attribute_names=["is_active"])
                connections_up = all(bool(conn.is_active) for conn in data_source.connections)
                if not connections_up:
                    data_source.is_active = False
                elif data_source.is_active == False:
                    data_source.is_active = True
                await db.commit()
                await db.refresh(data_source)

            connection_status = last_status or {"success": all_success}

        except Exception as e:
            connection_status = {
                "success": False,
                "message": str(e)
            }

        return connection_status
    
    async def test_new_data_source_connection(self, db: AsyncSession, data: DataSourceCreate, organization: Organization, current_user: User):
        """Test connection for a new (unsaved) data source using DataSourceCreate payload.
        Validates both basic connectivity AND schema access (get_tables).
        Does not persist anything to the database.
        """
        try:
            payload = data.dict()
            data_source_type = payload.get("type")
            config = payload.get("config") or {}
            credentials = payload.get("credentials") or {}

            # SSRF guard for MCP / custom API URLs (the clients' pinned
            # transport guards the connect itself, rebinding included).
            from app.services.connection_service import (
                _check_network_dir_root,
                _check_tool_provider_url,
                _gateway_headers_config,
                _prepare_auth_credentials,
                _reject_unsafe_google_keys,
                _validate_connection_config,
            )
            _validate_connection_config(data_source_type, config)
            try:
                _check_tool_provider_url(data_source_type, config)
                _check_network_dir_root(data_source_type, config)
                _reject_unsafe_google_keys(credentials)
                # The payload comes from the form: header values are the typed ones.
                config = _gateway_headers_config(data_source_type, config, seal=False)
                credentials = _prepare_auth_credentials(data_source_type, config, credentials) or {}
                # A variant that signs each member in by their own identity
                # (KMS secret key) is tested as the admin filling the form.
                from app.services.member_login_identity import credentials_for_test
                credentials = credentials_for_test(
                    data_source_type, config, credentials, current_user, payload.get("test_as_email")) or {}
            except HTTPException as e:
                return {"success": False, "message": e.detail}
            except AppError as e:
                return {"success": False, "message": e.message}

            # Instantiate client by type using same naming convention as DataSource.get_client
            client = self._resolve_client_by_type(
                data_source_type=data_source_type,
                config=config,
                credentials=credentials,
            )

            # Step 1: Test basic connectivity
            connection_status = await client.atest_connection()
            if not connection_status.get("success"):
                return connection_status
            # Setup is strict about AppDynamics Analytics; only a per-user
            # connection may leave the shared login without a key.
            from app.services.connection_service import _require_appdynamics_analytics
            strict = _require_appdynamics_analytics(
                data_source_type, connection_status,
                require_key=payload.get("auth_policy") != "user_required")
            if strict is not connection_status:
                return {**strict, "schema_access": False, "table_count": 0}

            # Tool-provider connectors (mcp / custom_api) expose tools, not a
            # tabular schema — connectivity (which lists tools) is the only
            # meaningful validation. Skip schema introspection for them.
            if data_source_type in tool_provider_types():
                return {
                    "success": True,
                    "message": connection_status.get("message", "Connected"),
                    "connectivity": True,
                    "schema_access": True,
                    "table_count": 0,
                }

            # Step 2: Validate schema access by attempting to get tables
            # Warehouse query tag: this catalog read is part of a connection
            # check, not indexing (app/data_sources/query_tag.py).
            from app.data_sources.query_tag import query_tag_defaults
            with query_tag_defaults(source="connection_test"):
                schema_status = await self._avalidate_schema_access(client)
            
            # Combine results
            if not schema_status.get("success"):
                return {
                    "success": False,
                    "message": schema_status.get("message", "Schema validation failed"),
                    "connectivity": True,
                    "schema_access": False,
                    "table_count": 0,
                }
            
            table_count = schema_status.get("table_count", 0)
            from app.services.connection_service import _connected_message, status_notes
            from app.data_sources.clients.progress import unreadable_note
            message = _connected_message(
                data_source_type, table_count,
                approximate=bool(schema_status.get("table_count_approximate")),
                config=config,
            ) + unreadable_note(schema_status.get("unreadable"))
            message = message.rstrip() + status_notes(connection_status)
            tested_as = (payload.get("test_as_email") or "").strip()
            if tested_as and credentials.get("member_email") == tested_as:
                # The admin named someone else for this test: say who it ran as.
                message = message.replace("Connected successfully as you.", f"Connected successfully as {tested_as}.", 1)
            return {
                "success": True,
                "message": message,
                "connectivity": True,
                "schema_access": True,
                "table_count": table_count,
            }
        except AppError:
            raise
        except Exception as e:
            return {
                "success": False,
                "message": str(e),
                "connectivity": False,
                "schema_access": False,
            }

    async def _avalidate_schema_access(self, client) -> dict:
        """Validate that we can read schema metadata and find tables (async, offloads to thread).
        Returns a dict with success status, table count, and optional error message.
        """
        try:
            # File sources: count via a metadata-only listing instead of
            # get_schemas(), which would content-extract every PDF/Office doc
            # just to be len()'d here (real indexing re-runs on save), and
            # bounded by VALIDATION_FILE_CAP so testing a large SharePoint
            # library / OneDrive doesn't walk it folder by folder.
            from app.services.connection_service import (
                VALIDATION_FILE_CAP,
                _acount_files_for_validation,
                _acount_tables_for_validation,
                _unreadable_after_count,
            )
            file_count = await _acount_files_for_validation(
                client, limit=VALIDATION_FILE_CAP
            )
            if file_count is not None:
                return {
                    "success": True,
                    "table_count": file_count,
                    "table_count_approximate": file_count >= VALIDATION_FILE_CAP,
                }

            # Tabular sources that can count from a catalog view skip the full
            # column introspection — the test only needs the count.
            table_count = await _acount_tables_for_validation(client)
            unreadable = _unreadable_after_count(client) if table_count is not None else []
            if table_count is None:
                # Try aget_schemas first (most clients), fall back to get_tables
                tables = None
                if hasattr(client, "aget_schemas"):
                    tables = await client.aget_schemas()
                elif hasattr(client, "get_tables"):
                    import asyncio
                    tables = await asyncio.to_thread(client.get_tables)

                if tables is None:
                    return {
                        "success": False,
                        "message": "Client does not support schema introspection",
                        "table_count": 0,
                    }

                table_count = len(tables) if tables else 0

            # Note: Empty databases are allowed - schema can be refreshed later when tables are added
            return {
                "success": True,
                "table_count": table_count,
                "unreadable": unreadable,
            }
        except Exception as e:
            return {
                "success": False,
                "message": f"Connected but cannot read schema: {str(e)}",
                "table_count": 0,
            }

    async def resolve_credentials(self, db: AsyncSession, data_source: DataSource, current_user: User | None) -> dict:
        # Get connection from data source
        conn = data_source.connections[0] if data_source.connections else None
        if not conn:
            return {}
        
        # system_only → use stored system credentials
        if conn.auth_policy == "system_only":
            try:
                return conn.decrypt_credentials() or {}
            except Exception:
                return {}
        
        # user_required → require per-user credentials
        if not current_user:
            from app.services.access_errors import CredentialsRequiredError

            raise CredentialsRequiredError("User credentials required")
        from app.services.member_identity import member_mapped
        from app.services.member_login_identity import member_email
        if member_mapped(conn) or member_email(conn):
            # Admin-mapped identity, or one taken from the member's own login:
            # stored per-user rows never apply.
            from app.services.connection_service import ConnectionService
            return await ConnectionService().resolve_credentials(db, conn, current_user)
        row = await db.execute(
            select(UserDataSourceCredentials)
            .where(
                UserDataSourceCredentials.data_source_id == data_source.id,
                UserDataSourceCredentials.user_id == current_user.id,
                UserDataSourceCredentials.is_active == True,
            )
            .order_by(UserDataSourceCredentials.is_primary.desc(), UserDataSourceCredentials.updated_at.desc())
        )
        row = row.scalars().first()
        from app.services.connection_identity import KERBEROS_SSO_MODE, member_row_credentials
        if not row or row.auth_mode == KERBEROS_SSO_MODE:
            # No data-source-level creds (a Kerberos SSO row holds none: the
            # identity is derived and re-verified, never read back from a row
            # its member can edit) — delegate to the connection-level resolver,
            # the single source of truth for delegated/OBO tokens, the admin
            # query-identity toggle, OAuth refresh, the legacy admin system
            # fallback, and the "connect required" 403.
            from app.services.connection_service import ConnectionService
            return await ConnectionService().resolve_credentials(db, conn, current_user)
        # Overlay variants (e.g. Qlik on-prem "identity") carry only the user's
        # identity fields — the connection's system credentials supply the rest.
        from app.schemas.data_source_registry import overlay_system_credentials
        return overlay_system_credentials(conn, member_row_credentials(conn, row), row.auth_mode)

    async def construct_client(self, db: AsyncSession, data_source: DataSource, current_user: User | None):
        """
        Construct a single client for the first connection.
        DEPRECATED: Use construct_clients() for multi-connection support.
        """
        # Get connection from data source
        if not data_source.connections:
            raise HTTPException(status_code=400, detail="Data source has no associated connection")

        conn = data_source.connections[0]

        # Resolve client class from registry (no model dependency)
        ClientClass = resolve_client_class(conn.type)
        # Merge config and creds
        config = json.loads(conn.config) if isinstance(conn.config, str) else (conn.config or {})
        creds = await self.resolve_credentials(db=db, data_source=data_source, current_user=current_user)
        params = merge_client_credentials(config, creds)
        # Strip meta keys and oauth override keys
        meta_keys = {"auth_policy", "allowed_user_auth_modes"} | RUNTIME_CONFIG_KEYS
        params = {k: v for k, v in (params or {}).items() if v is not None and k not in meta_keys and not k.startswith("oauth_")}
        allowed = filter_client_parameters(ClientClass, params)
        await _acheck_connection_destination(conn.type, params)
        from app.data_sources.clients._duckdb_lockdown import bind_organization
        client = bind_organization(ClientClass(**allowed), getattr(conn, "organization_id", None))
        return await bind_company_reader(db, conn, client, current_user)

    @staticmethod
    def is_execution_live(ds) -> bool:
        """User-independent lifecycle check for run-time consumers.

        A report's attached data sources are a snapshot taken at creation;
        an agent disabled (or deactivated) afterwards stays on the snapshot.
        Execution paths — client construction, AI context — must skip those:
        ``disabled`` means "excluded from normal use", not just hidden in
        pickers. Draft/development agents remain runnable (their visibility
        is a per-user concern handled by filter_live_data_sources).
        """
        if not getattr(ds, "is_active", True):
            return False
        return (getattr(ds, "publish_status", "published") or "published") != "disabled"

    async def filter_live_data_sources(
        self,
        db: AsyncSession,
        data_sources: list,
        current_user: User | None,
        organization: Organization | None,
        visibility: tuple | None = None,
    ) -> list:
        """Keep only data sources that are live for this caller.

        Mirrors the lifecycle rules of get_active_data_sources so a report's
        attached data sources (a creation-time snapshot, serialized raw
        otherwise) show the same set the selector would offer:
          - inactive / ``disabled`` → dropped for everyone
          - ``draft``               → managers only (governance / per-DS manage)
          - ``development``         → agent admins only (manage_evals)

        ``visibility`` optionally takes a precomputed ``_publish_visibility``
        result so list endpoints can resolve permissions once across many
        reports. With no current_user (system/scheduled contexts) only the
        user-independent checks apply.
        """
        live = [ds for ds in (data_sources or []) if self.is_execution_live(ds)]
        if current_user is None or organization is None:
            return live
        if visibility is None:
            visibility = await self._publish_visibility(db, current_user, organization)
        is_gov, manage_ids, resolved = visibility
        out = []
        for ds in live:
            publish_status = getattr(ds, "publish_status", "published") or "published"
            if publish_status == "draft" and not (is_gov or str(ds.id) in manage_ids):
                continue
            if self._development_hidden(
                getattr(ds, "reliability_status", "training"), ds.id, is_gov, resolved
            ):
                continue
            out.append(ds)
        return out

    async def filter_pinnable_data_source_ids(
        self,
        db: AsyncSession,
        data_source_ids: list,
        current_user: User | None,
        organization: Organization,
    ) -> list[str]:
        """Keep only the ids that still name an agent this user may pin.

        For stored agent *scopes* (the per-user default in
        ``memberships.default_data_source_ids``) rather than live objects: an
        id survives when the agent still exists in this organization, is
        active and not soft-deleted, and the user can see it. Input order is
        preserved and duplicates collapse, so a saved scope keeps the order
        the user chose.

        Pruning is silent by design — the same contract as the per-user
        default model: an agent deleted, deactivated, or un-shared after being
        picked must degrade the preference to Auto, never break the prompt box
        with a scope naming an agent that isn't there.
        """
        wanted = [str(x) for x in (data_source_ids or []) if x]
        if not wanted:
            return []

        result = await db.execute(
            select(DataSource)
            .options(lazyload("*"))
            .where(
                DataSource.id.in_(wanted),
                DataSource.organization_id == str(organization.id),
                DataSource.is_active == True,
                DataSource.deleted_at.is_(None),
            )
        )
        found = list(result.scalars().all())
        visible = await self.filter_user_visible_data_sources(
            db, found, current_user, organization
        )
        visible_ids = {str(ds.id) for ds in visible}

        out: list[str] = []
        for ds_id in wanted:
            if ds_id in visible_ids and ds_id not in out:
                out.append(ds_id)
        return out

    async def filter_user_visible_data_sources(
        self,
        db: AsyncSession,
        data_sources: list,
        current_user: User | None,
        organization: Organization,
    ) -> list:
        """Keep only data sources the user is allowed to SEE.

        Visibility (public OR explicit member/grant OR org-wide DS governance)
        is distinct from usability (credentials, handled by
        filter_user_usable_data_sources). A report's attached data sources are
        trusted input from whoever created it, so when a *different* user reads
        that report's context over MCP we must re-filter by their visibility —
        otherwise a private data source's schema leaks to a non-member.

        With no current_user (system/scheduled contexts) nothing is filtered.
        """
        from app.services.connected_application_service import filter_agents
        data_sources = await filter_agents(db, data_sources, organization.id)
        if current_user is None:
            return list(data_sources or [])

        from app.core.permission_resolver import (
            get_member_data_source_ids,
            can_view_all_data_sources,
        )

        if await can_view_all_data_sources(
            db, str(current_user.id), str(organization.id)
        ):
            return list(data_sources or [])

        member_ids = set(
            await get_member_data_source_ids(
                db, str(current_user.id), str(organization.id)
            )
        )
        return [
            ds for ds in (data_sources or [])
            if getattr(ds, "is_public", False) or str(ds.id) in member_ids
        ]

    async def filter_user_usable_data_sources(
        self,
        db: AsyncSession,
        data_sources: list,
        current_user: User | None,
    ) -> tuple[list, list[str]]:
        """Split data sources into (usable, skipped_names) for the given user.

        A user_required data source is NOT usable when the user has neither
        personal credentials nor a system/service-account fallback
        (effective_auth == "none"). Such sources 403 inside construct_clients and
        break create/inspect-data tools mid-run — so callers building agent
        context or clients should exclude them up front rather than attach them
        and fail. With no current_user (system/scheduled contexts) nothing is
        filtered.

        Note: connections must be loaded on each data source (eager-load
        DataSource.connections) — this does not lazy-load in async contexts.
        """
        if not current_user:
            return list(data_sources or []), []

        from app.services.user_data_source_credentials_service import UserDataSourceCredentialsService
        status_svc = UserDataSourceCredentialsService()

        usable: list = []
        skipped: list[str] = []
        for ds in (data_sources or []):
            can_use = True
            for conn in (getattr(ds, "connections", None) or []):
                if (getattr(conn, "auth_policy", None) or "system_only") != "user_required":
                    continue
                try:
                    status = await status_svc.build_user_status_for_connection(
                        db=db, connection=conn, user=current_user, data_source=ds, live_test=False
                    )
                    if getattr(status, "effective_auth", "none") == "none":
                        can_use = False
                        break
                except Exception:
                    # If status can't be determined, exclude — never attach a
                    # source that will 403 at query time.
                    can_use = False
                    break
            if can_use:
                usable.append(ds)
            else:
                skipped.append(getattr(ds, "name", str(getattr(ds, "id", "?"))))
        return usable, skipped

    async def construct_clients(
        self, db: AsyncSession, data_source: DataSource, current_user: User | None,
        *, connection_errors: Optional[list] = None,
        row_filter_user: Any = SAME_AS_CURRENT_USER,
        run_agents: Optional[tuple] = None,
    ) -> Dict[str, Any]:
        """
        Construct clients for ALL connections in the domain.

        Returns:
            Dict keyed by "{domain_name}:{connection_name}" -> client

        For backward compatibility with legacy code, also adds aliases:
        - "{domain_name}" (only if single connection, for legacy ds_clients.get("name") pattern)

        `current_user` is whose credentials the clients use. `row_filter_user`
        is whose identity the row-level security of accelerated relations
        filters for; by default the same user. A run that lends someone
        else's credentials for a viewer's result ("run on my behalf") passes
        the viewer, so the rows stay the viewer's. None means anonymous,
        exactly as for `current_user`.

        `run_agents` is ``(run_agent_ids, pinned_agent_ids)`` when the
        clients are for a report run: a connection narrowed per agent (Slack
        channels) then gets the run's scope (``slack_channel_scope.run_scope``),
        the same one the chat tools and the planner note use. Without it, the
        agent's own scope.

        By default the first connection that fails aborts the whole data
        source. Passing a `connection_errors` list opts into building each
        connection independently: a connection that fails is appended to it
        (data_source_id/_name, connection_id/_name, error) and its key holds an
        UnavailableConnectionClient that raises that error only when queried,
        so sibling connections still serve. If EVERY connection fails, the
        first error is raised as before and nothing is appended — callers keep
        reporting that as a data-source-level failure.
        """
        from typing import Dict, Any

        # Access backstop: never build a credentialed client for a data source
        # the requesting user can't access. This is the deepest chokepoint — every
        # path (main agent, MCP create/inspect_data, file tools) builds clients
        # here, so gating here makes execute_query unreachable for unauthorized
        # sources regardless of what a (possibly stale or hand-crafted) report
        # snapshot claims. `current_user is None` means a trusted system/scheduled
        # context, which is not filtered (mirrors filter_user_*_data_sources).
        from app.services.connected_application_service import agent_ceiling
        ceiling = await agent_ceiling(db, data_source.organization_id)
        if ceiling is not None and str(data_source.id) not in ceiling:
            raise AppError.forbidden(ErrorCode.APPLICATION_AGENT_FORBIDDEN, "Application has no access to this agent")
        if current_user is not None:
            from app.core.permission_resolver import user_can_access_data_source
            if not await user_can_access_data_source(
                db, str(current_user.id), str(data_source.organization_id), data_source
            ):
                raise HTTPException(
                    status_code=403,
                    detail=f"You do not have access to data source '{data_source.name}'",
                )

        if not data_source.connections:
            # An agent with no connection (instructions, files and a
            # description only) has nothing to query: no clients, and not an
            # error — a run that includes it must still run.
            return {}

        # Skip connections flagged unhealthy. Connection.is_active is a cached
        # reachability flag, not a config toggle: a failed system_only connection
        # test sets it False (ConnectionService.test_connection) and a later
        # success flips it back. Building a client for a known-dead connection
        # lets generated code "try each client" and fail on every run — e.g. a
        # stale `SBODemoIL:SBODemoIL` whose login no longer works. Dropping it
        # here (paired with the schema builder's matching connection filter)
        # keeps both the client set and the model's context off dead
        # connections. If every connection is inactive we return no clients;
        # the data source then drops out downstream (AgentV2 `_has_client`).
        #
        # Tool-provider connections (MCP / custom API / remote server) are
        # built whatever the flag says. Their clients never reach generated
        # code (codegen_clients drops them), and their tools are called
        # through execute_mcp, which ignores the flag. Skipping them left the
        # agent with no client, and AgentV2 then dropped it, taking its tools
        # out of the run, but only when another agent DID build a client. So
        # the same agent worked alone and vanished beside a SQL or file agent.
        # A connection that really cannot be set up still fails its build
        # below, which keeps the agent out as before.
        from app.services.connection_tool_gateway import TOOL_CONNECTION_TYPES
        active_connections = [
            conn for conn in data_source.connections
            if getattr(conn, "is_active", True) or conn.type in TOOL_CONNECTION_TYPES
        ]

        clients: Dict[str, Any] = {}
        meta_keys = {"auth_policy", "allowed_user_auth_modes"} | RUNTIME_CONFIG_KEYS
        failed: list = []

        for conn in active_connections:
            key = f"{data_source.name}:{conn.name}"
            # A connection's clients are committed to `clients` only once they
            # all built, so a failure part-way never leaves half of them behind.
            built: Dict[str, Any] = {}
            try:
                # Resolve client class from registry
                ClientClass = resolve_client_class(conn.type)

                # Merge config and creds
                config = json.loads(conn.config) if isinstance(conn.config, str) else (conn.config or {})

                # Resolve credentials for this specific connection
                creds = await self.resolve_credentials_for_connection(
                    db=db,
                    connection=conn,
                    data_source=data_source,
                    current_user=current_user
                )

                params = merge_client_credentials(config, creds)
                params = {k: v for k, v in params.items() if v is not None and k not in meta_keys}
                params.update(await self._agent_connection_overrides(db, data_source, conn, run_agents))

                allowed = filter_client_parameters(ClientClass, params)

                await _acheck_connection_destination(conn.type, params)
                from app.data_sources.clients._duckdb_lockdown import bind_organization
                client = bind_organization(ClientClass(**allowed), getattr(conn, "organization_id", None))
                viewer = current_user if row_filter_user is SAME_AS_CURRENT_USER else row_filter_user
                await bind_company_reader(db, conn, client, viewer)
                self._attach_client_quota_metadata(client, data_source, conn, key)
                await self._attach_stored_table_metadata(db, client, data_source, conn, current_user=current_user)
                await self._attach_table_scope(db, client, data_source, conn)
                built[key] = client

                # Accelerated (FAST) relations for this connection, exposed as a
                # sibling client speaking DuckDB SQL. Only relations this agent has
                # ACTIVATED are attached — that filtering is the authorization
                # boundary and it is structural, since a relation absent from the
                # DuckDB catalog cannot be named at all.
                fast_client = await self._construct_fast_client(
                    db, data_source, conn,
                    row_filter_user=current_user if row_filter_user is SAME_AS_CURRENT_USER
                    else row_filter_user,
                )
                if fast_client is not None:
                    fast_key = f"{key}::fast"
                    self._attach_client_quota_metadata(fast_client, data_source, conn, fast_key)
                    built[fast_key] = fast_client
            except Exception as e:
                if connection_errors is None:
                    raise
                failed.append({
                    "data_source_id": str(data_source.id),
                    "data_source_name": data_source.name,
                    "connection_id": str(conn.id),
                    "connection_name": conn.name,
                    "error": e,
                })
                from app.data_sources.clients._unavailable_client import UnavailableConnectionClient
                clients[key] = UnavailableConnectionClient(e)
                continue
            clients.update(built)

        if failed:
            if len(failed) == len(active_connections):
                # Nothing usable: the same data-source-level failure as before.
                # The stand-ins ride along, so a caller that still runs this
                # source's charts (a reader's run) hands their code a client
                # that fails with this cause, not a missing-key error.
                error = failed[0]["error"]
                stand_ins = dict(clients)
                if len(active_connections) == 1:
                    only_key = f"{data_source.name}:{active_connections[0].name}"
                    if only_key in stand_ins:
                        stand_ins[data_source.name] = stand_ins[only_key]
                await self._attach_former_client_keys(db, data_source, active_connections, stand_ins)
                try:
                    error.unavailable_clients = stand_ins
                except Exception:
                    pass
                raise error
            connection_errors.extend(failed)

        # Backward compatibility: add legacy key aliases for single-connection domains
        if len(active_connections) == 1:
            only_key = f"{data_source.name}:{active_connections[0].name}"
            if only_key in clients:
                clients[data_source.name] = clients[only_key]

        await self._attach_former_client_keys(db, data_source, active_connections, clients)
        return clients

    async def _attach_former_client_keys(
        self, db: AsyncSession, data_source: DataSource, active_connections: list, clients: Dict[str, Any],
    ) -> None:
        """Leave on each client the keys it had before a rename.

        Saved code spells the agent's and the connection's names in its
        client key, so after a rename the old key must keep reaching the
        same client. The old keys are not added to `clients` -- the prompt
        lists that dict, and new code should use the current name -- but
        recorded on the client (client_keys.FORMER_KEYS_ATTR); the code
        executor adds them to what it hands the code
        (client_keys.with_former_keys). Which old keys a source may answer to
        is client_keys.former_client_keys' rule: never one another live
        source carries or used to carry.
        """
        from app.models.former_names import former_bare_connections, former_names, names_of
        from app.services.client_keys import FAST_SUFFIX, FORMER_KEYS_ATTR, former_client_keys

        try:
            source_formers = former_names(data_source)
            connections = [
                (conn.name, former_names(conn), f"{data_source.name}:{conn.name}{FAST_SUFFIX}" in clients,
                 str(conn.id))
                for conn in active_connections
            ]
            if not source_formers and not any(c[1] for c in connections):
                return
            others = (await db.execute(
                select(DataSource.name, DataSource.previous_names).where(
                    DataSource.organization_id == data_source.organization_id,
                    DataSource.deleted_at.is_(None),
                    DataSource.id != data_source.id,
                )
            )).all()
            old_keys = former_client_keys(
                data_source.name, source_formers, connections,
                [(name, names_of(formers, name)) for name, formers in others],
                bare_owners=former_bare_connections(data_source),
            )
            by_current: Dict[str, list] = {}
            for old, current in old_keys.items():
                by_current.setdefault(current, []).append(old)
            for current, olds in by_current.items():
                client = clients.get(current)
                if client is not None:
                    setattr(client, FORMER_KEYS_ATTR, tuple(olds))
        except Exception:
            # A rename's old keys are a convenience for saved code; failing to
            # work them out must not take the source's clients down.
            logger.warning("construct_clients: former client keys failed for %s",
                           getattr(data_source, "id", None), exc_info=True)

    async def _construct_fast_client(self, db: AsyncSession, data_source: DataSource,
                                     connection, row_filter_user: User | None = None):
        """Build the FastQueryClient for the custom tables this agent activated.

        Returns None when the agent has activated none — most agents, most of the
        time — so no extra client appears in the common case.

        `row_filter_user` decides which ROWS come back from any relation carrying
        an RLS policy. It has no permissive default: None resolves to an
        anonymous identity, which sees nothing from a protected relation. A
        background path that legitimately needs rows must name a real user.
        """
        if getattr(connection, "active_company_policy", None) is not None:
            return None
        from app.models.connection_table import ConnectionTable, KIND_BOW
        from app.services.custom_query_service import CustomQueryService

        try:
            rows = (await db.execute(
                select(ConnectionTable)
                .join(
                    DataSourceTable,
                    DataSourceTable.connection_table_id == ConnectionTable.id,
                )
                .where(
                    ConnectionTable.connection_id == str(connection.id),
                    ConnectionTable.kind == KIND_BOW,
                    ConnectionTable.deleted_at.is_(None),
                    DataSourceTable.datasource_id == str(data_source.id),
                    DataSourceTable.is_active.is_(True),
                )
            )).scalars().unique().all()
        except Exception as e:
            logger.error(f"_construct_fast_client: lookup failed: {e}")
            return None

        if not rows:
            return None

        identity = None
        if any(getattr(r, "rls_enabled", False) or getattr(r, "cls_enabled", False) for r in rows):
            # Only pay for identity resolution when something actually needs it.
            from app.services.rls_identity_service import resolve_identity
            identity = await resolve_identity(
                db, row_filter_user, str(data_source.organization_id)
            )
        return CustomQueryService.build_fast_client(
            list(rows), connection_name=connection.name, identity=identity
        )

    async def _attach_stored_table_metadata(self, db: AsyncSession, client, data_source: DataSource, connection, current_user=None) -> None:
        """Inject the persisted (indexed) table metadata into clients that
        resolve query targets from it.

        Some connectors address queries by opaque IDs rather than names — e.g.
        Power BI's executeQueries endpoint needs the dataset GUID. Those GUIDs
        are captured at indexing time in DataSourceTable.metadata_json, but the
        client itself is constructed from connection config/credentials only and
        has no DB access at query time. Without this hook its only fallback is a
        live catalog re-crawl on every query. Clients opt in by exposing
        `attach_table_metadata(tables)`.
        """
        if not hasattr(client, "attach_table_metadata"):
            return
        try:
            from app.models.datasource_table import DataSourceTable
            from app.models.connection_table import ConnectionTable

            # Rows linked to THIS connection, plus every unlinked row. Unlinked
            # covers two cases that both need query-time metadata:
            #   - legacy rows indexed before the connection_table link existed
            #   - user-contributed rows: a semantic model the service principal
            #     cannot see (every RLS model — SPs get 401 on those) enters the
            #     catalog through a user's own discovery and never gets a
            #     ConnectionTable link. An inner join dropped them, so the client
            #     could not resolve their dataset GUID and every query against
            #     them failed with "Could not resolve Power BI dataset".
            # Attaching an unlinked row to a sibling connection's client is
            # harmless — resolution is by name, and a name it does not own simply
            # will not match (this is what the old no-rows fallback already did).
            # Only ACTIVATED rows resolve a query target. Activation is the
            # agent manager's table selection and it must hold at query time
            # too, not just in the prompt: a generated query naming a table the
            # manager left out would otherwise still resolve its dataset GUID
            # and run. A user-discovered delegated dataset gets its canonical
            # row on overlay sync (see _upsert_user_overlay), so activating it
            # in the tables wizard is what makes it queryable — the same rule
            # as a service-principal-indexed table.
            rows = (await db.execute(
                select(DataSourceTable.id, DataSourceTable.name, DataSourceTable.metadata_json, DataSourceTable.is_active)
                .outerjoin(ConnectionTable, DataSourceTable.connection_table_id == ConnectionTable.id)
                .where(
                    DataSourceTable.datasource_id == str(data_source.id),
                    or_(
                        ConnectionTable.connection_id == str(connection.id),
                        DataSourceTable.connection_table_id.is_(None),
                    ),
                )
            )).all()
            attach: dict[str, Any] = {}
            blocked: dict[str, Any] = {}
            active_by_id: dict[str, Any] = {}
            blocked_by_id: dict[str, Any] = {}
            for row_id, name, metadata_json, is_active in rows:
                if is_active:
                    attach[name] = metadata_json
                    active_by_id[str(row_id)] = metadata_json
                    blocked.pop(name, None)
                elif name not in attach:
                    blocked[name] = metadata_json
                    blocked_by_id[str(row_id)] = metadata_json

            # Merge the executing user's overlay metadata for ACTIVATED tables.
            # A delegated dataset is discovered under the user's own creds, so
            # the overlay row can carry a GUID the canonical row lacks (e.g. the
            # service principal never saw the model). Overlay values win for a
            # name the manager activated; a name that is not activated is never
            # made resolvable by the overlay — that would let a user's broader
            # upstream access widen the agent past its manager's selection.
            #
            # Activation follows the overlay's `data_source_table_id` link (the
            # id was matched on dataset/table identity at sync time), with the
            # name as a fallback for unlinked legacy overlays. After a dataset
            # rename the overlay's display name differs from the canonical one
            # the service principal indexed, and it is the overlay's name that
            # the user's schema context shows — so that name must resolve too.
            if current_user is not None:
                from app.models.user_data_source_overlay import UserDataSourceTable
                ov = (await db.execute(
                    select(
                        UserDataSourceTable.table_name,
                        UserDataSourceTable.metadata_json,
                        UserDataSourceTable.data_source_table_id,
                    )
                    .where(
                        UserDataSourceTable.data_source_id == str(data_source.id),
                        UserDataSourceTable.user_id == str(current_user.id),
                        UserDataSourceTable.is_accessible == True,
                    )
                )).all()
                for name, metadata_json, linked_id in ov:
                    linked_id = str(linked_id) if linked_id else None
                    if linked_id and linked_id in active_by_id:
                        attach[name] = metadata_json or active_by_id[linked_id]
                        blocked.pop(name, None)
                    elif linked_id and linked_id in blocked_by_id:
                        if name not in attach:
                            blocked[name] = metadata_json or blocked_by_id[linked_id]
                    elif metadata_json and name in attach:
                        attach[name] = metadata_json

            client.attach_table_metadata(
                [{"name": name, "metadata_json": metadata_json} for name, metadata_json in attach.items()]
            )
            # Clients that address a whole model per query (Power BI: one
            # dataset GUID, any table in its DAX body) also get the NOT
            # activated tables of the catalog, so they can refuse a query body
            # that reaches past the activated set. Opt-in hook.
            if hasattr(client, "attach_blocked_table_metadata"):
                client.attach_blocked_table_metadata(
                    [{"name": name, "metadata_json": metadata_json} for name, metadata_json in blocked.items()]
                )
        except Exception:
            # Non-fatal: the client falls back to live discovery.
            logger.debug("attach_stored_table_metadata failed", exc_info=True)

    async def _agent_connection_overrides(self, db, data_source, conn, run_agents=None) -> Dict[str, Any]:
        """The agent's narrowing of a shared connection, as client params —
        today the Slack channel scope. Every client built here (run start,
        code execution, inspect) carries it, so generated code handed
        ``ds_clients`` can't read past it. In a run, the run's scope (see
        ``construct_clients``); otherwise the agent's own. Empty for every
        other type."""
        if getattr(conn, "type", None) != "slack_messages":
            return {}
        from app.services.slack_channel_scope import client_overrides, run_scope, scope_for_agents
        if run_agents is not None:
            run_ids, pinned = run_agents
            ids = [str(i) for i in (run_ids or [])]
            if str(data_source.id) not in ids:
                ids.append(str(data_source.id))
            return client_overrides(await run_scope(db, str(conn.id), ids, pinned or ()))
        return client_overrides(await scope_for_agents(db, str(conn.id), [str(data_source.id)]))

    async def _attach_runnable_procedures(self, db: AsyncSession, client, data_source: DataSource,
                                          connection) -> None:
        """Attach the procedures this agent may run: the indexed procedures of
        THIS connection that the agent has enabled (app.ai.code_execution.
        procedure_calls). Functions and packages never run this way."""
        from app.ai.code_execution.procedure_calls import RUNNABLE_PROCEDURES_ATTR
        from app.data_sources.routines import PROCEDURE, routine_kind
        from app.models.datasource_table import DataSourceTable
        from app.models.connection_table import ConnectionTable

        rows = (await db.execute(
            select(ConnectionTable.name, ConnectionTable.metadata_json)
            .join(DataSourceTable, DataSourceTable.connection_table_id == ConnectionTable.id)
            .where(
                DataSourceTable.datasource_id == str(data_source.id),
                DataSourceTable.is_active.is_(True),
                ConnectionTable.connection_id == str(connection.id),
            )
        )).all()
        runnable = set()
        for name, meta in rows:
            if routine_kind(meta) != PROCEDURE or not isinstance(name, str) or "." not in name:
                continue
            schema, _, proc = name.partition(".")
            runnable.add((schema.strip("[]").lower(), proc.strip("[]").lower()))
        setattr(client, RUNNABLE_PROCEDURES_ATTR, frozenset(runnable))

    async def _attach_table_scope(self, db: AsyncSession, client, data_source: DataSource, connection) -> None:
        """Attach the agent's table selection to a SQL client so it holds at
        query time (enforced by the code-execution wrapper, see
        app/ai/code_execution/table_scope.py).

        Covers the rows of THIS connection plus unlinked legacy rows, the same
        set `_attach_stored_table_metadata` reads. Nothing is attached when the
        data source has no table rows (never indexed: there is no selection to
        enforce) or the client is not SQL. SQL without a sqlglot dialect
        (guard profile "nonparsing_sql") gets the scope too: its queries are
        checked while the selection disables any table.

        Errors propagate: a client that should be scoped must not be handed
        out unscoped.
        """
        from app.ai.code_execution.client_profiles import guard_profile
        from app.ai.code_execution.sql_guard import dialect_for_client
        from app.ai.code_execution.table_scope import TABLE_SCOPE_ATTR, TableScope
        from app.models.datasource_table import DataSourceTable
        from app.models.connection_table import ConnectionTable

        network_tables = bool(getattr(client, "index_file_tables", False))
        if network_tables:
            from app.data_sources.clients._network_dir_tables import attach_catalog
            selected = (await db.execute(
                select(ConnectionTable.name, ConnectionTable.columns, ConnectionTable.metadata_json)
                .join(DataSourceTable, DataSourceTable.connection_table_id == ConnectionTable.id)
                .where(
                    DataSourceTable.datasource_id == str(data_source.id),
                    DataSourceTable.is_active.is_(True),
                    ConnectionTable.connection_id == str(connection.id),
                    ConnectionTable.metadata_json["network_dir_relation"].as_boolean().is_(True),
                )
            )).all()
            files = (await db.execute(select(
                ConnectionTable.name,
                ConnectionTable.metadata_json["network_dir"]["cache_version"].as_string(),
            ).where(
                ConnectionTable.connection_id == str(connection.id),
                ConnectionTable.metadata_json["network_dir"]["sql_table"].as_string().is_not(None),
            ))).all()
            attach_catalog(client, selected, files)
            return
        profile = guard_profile(client)
        if not dialect_for_client(client) and not (profile is not None and profile.kind == "nonparsing_sql"):
            return
        rows = (await db.execute(
            select(DataSourceTable.name, DataSourceTable.is_active)
            .outerjoin(ConnectionTable, DataSourceTable.connection_table_id == ConnectionTable.id)
            .where(
                DataSourceTable.datasource_id == str(data_source.id),
                or_(
                    ConnectionTable.connection_id == str(connection.id),
                    DataSourceTable.connection_table_id.is_(None),
                ),
            )
        )).all()
        if not rows:
            return
        if getattr(client, "run_procedures", False) is True:
            await self._attach_runnable_procedures(db, client, data_source, connection)
        # Clients that name tables `schema.table` inside a default database
        # (Snowflake) say which one, so a table from another database can't
        # pass for an enabled table with the same schema and name.
        setattr(client, TABLE_SCOPE_ATTR, TableScope.from_names(
            active=[name for name, is_active in rows if is_active],
            inactive=[name for name, is_active in rows if not is_active],
            default_database=getattr(client, "table_scope_default_database", None),
            enforce_databases=bool(getattr(client, "table_scope_enforce_databases", True)),
        ))

    def _attach_client_quota_metadata(self, client, data_source: DataSource, connection, client_key: str) -> None:
        try:
            setattr(client, "_bow_connection_id", str(connection.id))
            setattr(client, "_bow_connection_name", connection.name)
            setattr(client, "_bow_data_source_id", str(data_source.id))
            setattr(client, "_bow_data_source_name", data_source.name)
            setattr(client, "_bow_client_key", client_key)
            # Per-connection query timeout override (read by the code-execution
            # wrapper). Stored on the client so the wrapper does not need DB
            # access to resolve it.
            try:
                conn_config = (
                    json.loads(connection.config)
                    if isinstance(connection.config, str)
                    else (connection.config or {})
                )
                conn_timeout = conn_config.get("query_timeout_seconds") if isinstance(conn_config, dict) else None
                if isinstance(conn_timeout, (int, float)) and conn_timeout > 0:
                    setattr(client, "_bow_connection_query_timeout", int(conn_timeout))
                # Same shape for the per-connection concurrency cap: a fragile
                # source can be held to fewer parallel queries than the org
                # default without a schema change.
                conn_conc = conn_config.get("max_concurrent_queries") if isinstance(conn_config, dict) else None
                if isinstance(conn_conc, (int, float)) and conn_conc > 0:
                    setattr(client, "_bow_connection_max_concurrent_queries", int(conn_conc))
            except Exception:
                pass
        except Exception:
            pass

    async def resolve_credentials_for_connection(
        self,
        db: AsyncSession,
        connection,  # Connection model
        data_source: DataSource,
        current_user: User | None
    ) -> dict:
        """
        Resolve credentials for a specific connection.
        Falls back to system credentials stored on the connection.
        """
        auth_policy = connection.auth_policy or "system_only"

        # For user_required, resolve per-user credentials.
        from app.services.member_identity import member_mapped
        from app.services.member_login_identity import member_email
        if auth_policy == "user_required" and current_user and (member_mapped(connection) or member_email(connection)):
            # Admin-mapped identity, or one taken from the member's own login:
            # stored per-user rows never apply.
            from app.services.connection_service import ConnectionService
            return await ConnectionService().resolve_credentials(db, connection, current_user)
        if auth_policy == "user_required" and current_user:
            # Data-source-level per-user creds (legacy user/pass keyed on the DS).
            from app.services.user_data_source_credentials_service import UserDataSourceCredentialsService
            u_svc = UserDataSourceCredentialsService()
            from fastapi import HTTPException as _HTTPException
            from app.services.connection_identity import KERBEROS_SSO_MODE, member_row_credentials
            try:
                row = await u_svc.get_primary_active_row(db, data_source, current_user)
                # A Kerberos SSO row holds no credential: the identity is
                # derived and re-verified by the connection-level resolver.
                if row and row.auth_mode != KERBEROS_SSO_MODE:
                    # Overlay variants merge over the connection's system
                    # credentials instead of replacing them.
                    from app.schemas.data_source_registry import overlay_system_credentials
                    return overlay_system_credentials(
                        connection, member_row_credentials(connection, row), row.auth_mode
                    )
            except _HTTPException:
                # A row the connector refuses must not fall through to
                # another identity.
                raise
            except Exception:
                pass

            # Connection-level resolution. ConnectionService.resolve_credentials is the
            # single source of truth: it handles delegated/OBO tokens, the admin
            # query-identity toggle (service account vs self), OAuth refresh, the legacy
            # admin system fallback for non-delegated connections, and the
            # "connect required" 403 for a self-identity user with no token.
            from app.services.connection_service import ConnectionService
            return await ConnectionService().resolve_credentials(db, connection, current_user)

        # For system_only or if no user, use system credentials
        return connection.get_credentials() if hasattr(connection, 'get_credentials') else {}

    def _resolve_client_by_type(self, data_source_type: str, config: dict, credentials: dict):
        """Dynamically import and construct the client for a given data source type.
        Mirrors the naming convention used in DataSource.get_client().
        """
        if not data_source_type:
            raise ValueError("Data source type is required")
        try:
            ClientClass = resolve_client_class(data_source_type)

            client_params = merge_client_credentials(config, credentials)

            # Strip meta keys, empty values, and oauth override keys (not part of client signatures)
            meta_keys = {"auth_policy", "allowed_user_auth_modes"} | RUNTIME_CONFIG_KEYS
            client_params = {k: v for k, v in (client_params or {}).items() if v is not None and v != "" and k not in meta_keys and not k.startswith("oauth_")}

            client_params = filter_client_parameters(
                ClientClass, client_params, only={"auth_type"}
            )

            from app.core.egress import check_connection_params
            check_connection_params(data_source_type, client_params)
            return ClientClass(**client_params)
        except (ImportError, AttributeError) as e:
            raise ValueError(f"Unable to load data source client for {data_source_type}: {str(e)}")
    
    async def update_data_source(self, db: AsyncSession, data_source_id: str, organization: Organization, data_source: DataSourceUpdate, current_user: User):
        result = await db.execute(
            select(DataSource)
            .options(
                selectinload(DataSource.data_source_memberships),
                selectinload(DataSource.connections)
            )
            .filter(DataSource.id == data_source_id, DataSource.organization_id == organization.id)
        )
        data_source_db = result.scalar_one_or_none()
        
        if not data_source_db:
            raise HTTPException(status_code=404, detail="Data source not found")

        # Extract the update data
        update_data = data_source.dict(exclude_unset=True)
        
        # Detect if connection-relevant fields are being changed
        connection_fields = {'config', 'credentials', 'auth_policy'}
        connection_updates = {k: update_data.pop(k) for k in list(update_data.keys()) if k in connection_fields}
        connection_changed = bool(connection_updates)

        # An agent with no connection has nothing to write these to; accepting
        # them would drop the change silently.
        if (
            not data_source_db.connections
            and any(v is not None for v in connection_updates.values())
        ):
            raise HTTPException(
                status_code=400,
                detail="This agent has no connection to update. Link a connection first.",
            )

        # Rewriting config/credentials/auth_policy mutates the underlying
        # (possibly shared) Connection, so it needs the same authorization as
        # PUT /connections/{id}: `manage_connection` on that connection.
        # `manage` on the data source alone is not enough.
        if connection_changed and data_source_db.connections:
            from app.core.permissions_decorator import check_resource_permissions
            try:
                await check_resource_permissions(
                    db,
                    str(current_user.id),
                    str(organization.id),
                    "connection",
                    [str(c.id) for c in data_source_db.connections[:1]],
                    "manage_connection",
                )
            except HTTPException:
                raise HTTPException(
                    status_code=403,
                    detail="You don't have permission to modify this connection",
                )

        # Handle membership updates
        newly_added_member_ids: List[str] = []
        if 'member_user_ids' in update_data:
            member_user_ids = update_data.pop('member_user_ids')
            if member_user_ids is not None:
                # Capture the current member set first so we can tell which of the
                # incoming ids are genuinely *new* (this path replaces the whole
                # membership list, so we must not re-notify existing members).
                existing_result = await db.execute(
                    select(DataSourceMembership.principal_id).where(
                        DataSourceMembership.data_source_id == data_source_id,
                        DataSourceMembership.principal_type == PRINCIPAL_TYPE_USER,
                    )
                )
                existing_member_ids = {str(r) for r in existing_result.scalars().all()}
                # New members must belong to this organization. An id that is
                # already on the list but has since left the organization (the
                # form re-sends the whole list) is dropped, not refused.
                member_user_ids = await self._org_member_user_ids(
                    db, organization, member_user_ids, tolerate=existing_member_ids
                )
                newly_added_member_ids = [
                    str(uid) for uid in member_user_ids
                    if str(uid) not in existing_member_ids and str(uid) != str(current_user.id)
                ]
                # Delete existing data_source_memberships
                await db.execute(
                    delete(DataSourceMembership).where(
                        DataSourceMembership.data_source_id == data_source_id
                    )
                )
                # Create new data_source_memberships
                if member_user_ids:
                    await self._create_memberships(db, data_source_db, member_user_ids)
        
        # Handle primary_instruction_id explicitly (allow None to clear it)
        if 'primary_instruction_id' in update_data:
            _primary_id = update_data.pop('primary_instruction_id')
            if _primary_id is not None:
                # The primary instruction must be one of this organization's.
                from app.models.instruction import Instruction
                from app.errors import ErrorCode
                _owned = (await db.execute(
                    select(Instruction.id).where(
                        Instruction.id == str(_primary_id),
                        Instruction.organization_id == organization.id,
                    )
                )).scalar_one_or_none()
                if _owned is None:
                    raise AppError.not_found(ErrorCode.INSTRUCTION_NOT_FOUND, "Instruction not found")
            data_source_db.primary_instruction_id = _primary_id

        # Agent/connector: "auto" clears the explicit choice (derived again).
        if 'kind' in update_data:
            _kind = update_data.pop('kind')
            # A connector is nothing but a line into its connection: an agent
            # with none cannot become one (create and unlink enforce the same).
            if _kind == "connector" and not data_source_db.connections:
                raise HTTPException(status_code=400, detail="A connector needs a connection. Link one first.")
            if _kind is not None:
                data_source_db.kind = None if _kind == "auto" else _kind

        # Handle icon explicitly so an explicit null clears the custom-icon
        # override (the generic loop below skips None values).
        if 'icon' in update_data:
            data_source_db.icon = update_data.pop('icon')

        # Permission-mode cap: "none" clears it.
        if 'max_permission_mode' in update_data:
            _cap = update_data.pop('max_permission_mode')
            if _cap is not None:
                data_source_db.max_permission_mode = None if _cap == "none" else _cap

        # Update remaining domain-specific fields on DataSource
        for field, value in update_data.items():
            if value is not None:
                setattr(data_source_db, field, value)
        
        # Delegate connection-relevant field updates to Connection
        if connection_changed and data_source_db.connections:
            from app.services.connection_service import ConnectionService
            conn_svc = ConnectionService()
            conn = data_source_db.connections[0]
            
            await conn_svc.update_connection(
                db=db,
                connection_id=str(conn.id),
                organization=organization,
                current_user=current_user,
                **connection_updates
            )
        
        try:
            await db.commit()

            # Notify users newly added to this data source (delayed; SMTP-gated).
            if newly_added_member_ids:
                try:
                    from app.services.data_source_member_email import schedule_member_added_email
                    for uid in newly_added_member_ids:
                        schedule_member_added_email(
                            data_source_id=str(data_source_id),
                            user_id=str(uid),
                            added_by_user_id=str(current_user.id),
                            organization_id=str(organization.id),
                        )
                except Exception as e:
                    logger.warning("Could not schedule member-added emails on update: %s", e)

            # Refresh tables if connection fields changed
            if connection_changed and data_source_db.connections:
                conn = data_source_db.connections[0]
                if conn.auth_policy == "system_only":
                    try:
                        # Own session: refresh_schema rolls back on failure, which
                        # would expire this request's objects (data source, org,
                        # user) and break the reads below with greenlet_spawn.
                        from app.dependencies import async_session_maker
                        from app.models.connection import Connection
                        from app.services.connection_service import ConnectionService
                        async with async_session_maker() as refresh_db:
                            refresh_conn = await refresh_db.get(Connection, conn.id)
                            if refresh_conn is not None:
                                await ConnectionService().refresh_schema(
                                    refresh_db, refresh_conn, current_user
                                )
                    except Exception:
                        # Non-fatal: tables refresh can fail without blocking update
                        pass
            
            # Reload the data source with relationships to avoid serialization issues
            stmt = (
                select(DataSource)
                .options(
                    selectinload(DataSource.data_source_memberships),
                    selectinload(DataSource.connections),
                    selectinload(DataSource.git_repository)
                )
                .where(DataSource.id == data_source_db.id)
            )
            result = await db.execute(stmt)
            final_data_source = result.scalar_one()

            # Audit log
            try:
                await audit_service.log(
                    db=db,
                    organization_id=str(organization.id),
                    action="data_source.updated",
                    user_id=str(current_user.id),
                    resource_type="data_source",
                    resource_id=str(final_data_source.id),
                    details={"name": final_data_source.name},
                )
            except Exception:
                pass

            # Return schema with connection info
            return await self.get_data_source(db, str(final_data_source.id), organization, current_user)
        except IntegrityError:
            await db.rollback()
            # Conflict on unique constraint (likely name within organization)
            raise HTTPException(
                status_code=409,
                detail="Another data source with this name already exists in this organization."
            )
        except Exception as e:
            await db.rollback()
            raise HTTPException(status_code=500, detail=f"Failed to update data source: {redact_error(e)}")

    def _extract_fields_from_schema(self, schema: BaseModel):
        main_model_schema = schema.model_json_schema()  # (1)!
        
        # Debug logging
        import logging
        logger = logging.getLogger(__name__)
        logger.debug(f"Extracted schema: {main_model_schema}")

        return main_model_schema

    async def get_data_source_fresh_schema(self, db: AsyncSession, data_source_id: str, organization: Organization, current_user: User = None):
        result = await db.execute(
            select(DataSource)
            .options(selectinload(DataSource.connections))
            .filter(DataSource.id == data_source_id, DataSource.organization_id == organization.id)
        )
        data_source = result.scalar_one_or_none()

        if not data_source:
            raise HTTPException(status_code=404, detail="Data source not found")


        client = await self.construct_client(db=db, data_source=data_source, current_user=current_user)
        try:
            schema = await client.aget_schemas()
            # Empty list is valid (e.g., empty database) - only None indicates an error
            if schema is None:
                raise HTTPException(status_code=500, detail="No schema returned from data source")
            return schema
        except HTTPException:
            raise
        except Exception as e:
            logger.info(f"Error getting data source schema: {e}")
            raise HTTPException(status_code=500, detail=f"Error getting data source schema: {redact_error(e)}")
    
    async def get_data_source_schema(self, db: AsyncSession, data_source_id: str, include_inactive: bool = False, organization: Organization = None, current_user: User = None, with_stats: bool = False):
        tables = await self._get_data_source_schema_unfiltered(
            db, data_source_id, include_inactive=include_inactive, organization=organization,
            current_user=current_user, with_stats=with_stats)
        return await self._reader_catalog(db, organization, current_user, tables)

    async def _reader_catalog(self, db, organization, current_user, tables, *, for_ui: bool = True):
        """Narrow a catalog to the reader's view on connections with live access
        rules, and keep server file paths out of what members see. Connection
        managers get the full catalog: they configure agents and rules from it."""
        from app.services.access_rule_views import can_manage_catalog, reader_view

        if organization is None or tables is None:
            return tables
        if for_ui and await can_manage_catalog(db, organization.id, current_user):
            return tables
        view = await reader_view(db, organization.id, current_user)

        def get(t, key):
            return t.get(key) if isinstance(t, dict) else getattr(t, key, None)

        def put(t, key, value):
            if isinstance(t, dict):
                t[key] = value
            else:
                try:
                    setattr(t, key, value)
                except Exception:
                    pass

        out = []
        for t in tables:
            meta = get(t, "metadata_json")
            if isinstance(meta, dict) and "database" in meta:
                put(t, "metadata_json", {k: v for k, v in meta.items() if k != "database"})
            cid = get(t, "connection_id")
            if view.active and cid is not None and view.is_protected(cid):
                columns = view.keep(cid, get(t, "name") or "", list(get(t, "columns") or []))
                if columns is None:
                    continue
                put(t, "columns", columns)
            out.append(t)
        return out

    async def _get_data_source_schema_unfiltered(self, db: AsyncSession, data_source_id: str, include_inactive: bool = False, organization: Organization = None, current_user: User = None, with_stats: bool = False):
        result = await db.execute(
            select(DataSource)
            .options(selectinload(DataSource.connections))
            .filter(DataSource.id == data_source_id, DataSource.organization_id == organization.id)
        )
        data_source = result.scalar_one_or_none()
        
        if not data_source:
            raise HTTPException(status_code=404, detail="Data source not found")
        
        if getattr(organization, "withhold_unverified_company_content", False) is True:
            from app.ai.context.builders.schema_context_builder import SchemaContextBuilder
            context = await SchemaContextBuilder(db, [data_source], organization, None, user=current_user).build()
            return [table for source in context.data_sources for table in source.tables]

        # Per-connection identity scoping. This used to read auth_policy off
        # `connections[0]` and then return EITHER the caller's overlay OR the
        # canonical catalog for the whole agent. On a mixed agent (delegated
        # Power BI + system_only warehouse) that either/or dropped every table
        # belonging to the other connections.
        #
        # The two halves are not interchangeable and must be merged, not chosen
        # between: overlay rows carry per-user COLUMN masking, canonical rows do
        # not, so serving canonical rows for a delegated connection would widen
        # what that user sees. So: overlay tables for the connections the caller
        # runs delegated on, canonical tables for the open ones.
        delegated_conns = [
            c for c in (data_source.connections or [])
            if (getattr(c, "auth_policy", None) or "system_only") == "user_required"
        ]

        if not delegated_conns or current_user is None:
            return await data_source.get_schemas(
                db=db, include_inactive=include_inactive, with_stats=with_stats
            )

        # Populate-on-first-read: warm the overlay when the caller runs with
        # their own token and has no rows yet, so the first render after
        # connecting isn't empty. A no-op once warm.
        await self._warm_user_overlay_if_empty(db, data_source, current_user, delegated_conns)

        buckets = await self.classify_connection_access(db, data_source, current_user)
        scope = await self._resolve_catalog_scope(
            db, data_source, current_user, buckets=buckets
        )
        visible_ids = {
            str(row) for row in (await db.execute(
                scope(select(DataSourceTable.id).where(
                    DataSourceTable.datasource_id == str(data_source.id)
                ))
            )).scalars().all()
        }
        if not visible_ids:
            return []

        # The overlay speaks ONLY for the connections the caller currently runs
        # delegated on. An overlay row survives a connection moving to a service
        # account (query identity switched to `service_account`, so the
        # classifier now calls it open), and keeping that stale personal row
        # suppressed the canonical schema through `covered` below — the agent
        # kept serving one user's narrowed column set for a connection everyone
        # now shares. Same NULL-provenance rule as the row predicate.
        open_ids, overlay_ids, denied_ids = buckets
        allowed_conn_ids = set(overlay_ids)
        allow_unattributed = bool(overlay_ids) and not denied_ids

        def _overlay_row_allowed(t) -> bool:
            cid = getattr(t, "connection_id", None)
            if not cid:
                return allow_unattributed
            return str(cid) in allowed_conn_ids

        overlay_tables = []
        try:
            overlay_tables = [
                t for t in await self.read_user_data_source_schema(
                    db=db, data_source=data_source, user=current_user,
                    active_only=not include_inactive,
                )
                if str(getattr(t, "id", "")) in visible_ids and _overlay_row_allowed(t)
            ]
        except Exception:
            logger.warning(
                "Overlay read failed for data source %s / user %s; serving open connections only",
                data_source.id, getattr(current_user, "id", None), exc_info=True,
            )

        # Canonical rows for the OPEN connections only. Canonical rows carry the
        # full column set as the service account discovered it, so serving one
        # for a delegated connection hands the caller columns their own token
        # cannot see. Anything a delegated connection owns therefore comes from
        # the overlay list or not at all — including when the overlay read above
        # raised, where falling back to canonical would turn a transient failure
        # into a masking bypass.
        canonical_eligible = await self._open_catalog_table_ids(
            db, data_source, open_ids=open_ids, candidate_ids=visible_ids
        )
        covered = {str(getattr(t, "id", "")) for t in overlay_tables}
        canonical_tables = await data_source.get_schemas(
            db=db, include_inactive=include_inactive, with_stats=with_stats,
            visible_table_ids={i for i in canonical_eligible if i not in covered},
        )

        return overlay_tables + canonical_tables

    async def _open_catalog_table_ids(
        self,
        db: AsyncSession,
        data_source: DataSource,
        open_ids: list[str],
        candidate_ids: set[str],
    ) -> set[str]:
        """Of `candidate_ids`, the rows canonical (unmasked) schema may serve.

        That is: rows belonging to an open connection, plus unlinked legacy rows
        that no delegated user's own sync contributed (`discovered_by != "user"`
        — the shared catalog of a pre-connection agent). A row a delegated user
        discovered under their own token is theirs, has per-user columns, and
        must come from the overlay.
        """
        from app.models.connection_table import ConnectionTable

        if not candidate_ids:
            return set()

        discovered_by = self._json_text(db, DataSourceTable.metadata_json, "discovered_by")
        branches = [
            and_(
                DataSourceTable.connection_table_id.is_(None),
                or_(discovered_by.is_(None), discovered_by != "user"),
            )
        ]
        if open_ids:
            branches.append(DataSourceTable.connection_table_id.in_(
                select(ConnectionTable.id).where(ConnectionTable.connection_id.in_(open_ids))
            ))

        # Filtered by data source rather than by the candidate id list: that
        # list is one bind parameter per table and a delegated catalog runs to
        # tens of thousands, past PostgreSQL's 32767 ceiling. Intersect locally.
        rows = (await db.execute(
            select(DataSourceTable.id).where(
                DataSourceTable.datasource_id == str(data_source.id),
                or_(*branches),
            )
        )).scalars().all()
        return {str(r) for r in rows} & candidate_ids

    async def _warm_user_overlay_if_empty(
        self,
        db: AsyncSession,
        data_source: DataSource,
        current_user: User,
        delegated_conns: list,
    ) -> None:
        """Populate this caller's overlay on first read, PER CONNECTION.

        Warming used to short-circuit on the first overlay row found anywhere on
        the agent, so a delegated connection attached after the user's first
        read stayed permanently un-warmed: its catalog was missing until someone
        hit an explicit refresh. Each connection is now warmed on its own.

        Cheap no-op once warm; failures are non-fatal (the caller falls back to
        whatever the scope predicate admits).
        """
        try:
            rows = (await db.execute(
                select(UserOverlayTable.connection_id).where(
                    UserOverlayTable.data_source_id == str(data_source.id),
                    UserOverlayTable.user_id == str(current_user.id),
                ).distinct()
            )).scalars().all()
            warm_conn_ids = {str(r) for r in rows if r}
            has_legacy_rows = any(r is None for r in rows)

            for conn in delegated_conns:
                conn_id = str(conn.id)
                if conn_id in warm_conn_ids:
                    continue
                # Rows written before overlays were connection-aware carry no
                # connection; on a single-connection agent they ARE that
                # connection's catalog, so warming again would re-crawl a source
                # that is already warm.
                if has_legacy_rows and len(delegated_conns) == 1:
                    continue
                if self._warm_attempted(data_source, current_user, conn_id):
                    # A connection the user legitimately sees nothing on writes
                    # no rows, so "no rows" can never mean "warm". Without this
                    # the read path would re-crawl the source on every request.
                    continue
                eff = await self._resolve_effective_auth(
                    db, data_source, current_user, connection=conn
                )
                if eff != "user":
                    continue
                self._mark_warm_attempted(data_source, current_user, conn_id)
                await self._sync_user_overlay_for_connection(
                    db=db, data_source=data_source, user=current_user, connection=conn
                )
        except Exception:
            logger.warning(
                "Overlay warm failed for data source %s / user %s",
                data_source.id, getattr(current_user, "id", None), exc_info=True,
            )

    def _warm_key(self, data_source: DataSource, user: User, connection_id: str) -> tuple:
        return (str(data_source.id), str(getattr(user, "id", "")), connection_id)

    def _warm_attempted(self, data_source: DataSource, user: User, connection_id: str) -> bool:
        import time

        at = _WARM_ATTEMPTS.get(self._warm_key(data_source, user, connection_id))
        return at is not None and (time.monotonic() - at) < _WARM_RETRY_S

    def _mark_warm_attempted(self, data_source: DataSource, user: User, connection_id: str) -> None:
        import time

        if len(_WARM_ATTEMPTS) > _WARM_ATTEMPTS_MAX:
            _WARM_ATTEMPTS.clear()
        _WARM_ATTEMPTS[self._warm_key(data_source, user, connection_id)] = time.monotonic()

    async def _admin_catalog_access(self, db: AsyncSession, data_source: DataSource, current_user: User) -> bool:
        """May this not-yet-connected caller see the CANONICAL catalog for
        configuration purposes?

        True for the data source's owner and for org admins / manage_connections
        holders — the same audience `connection_identity.is_admin_or_owner`
        grants the query-identity toggle to, and the audience that already sees
        the canonical table list via connection management endpoints. This is a
        DISPLAY fallback only: query execution still resolves per-user
        credentials and fails closed ("Connect required")."""
        try:
            if str(getattr(data_source, "owner_user_id", "")) == str(getattr(current_user, "id", "")):
                return True
        except Exception:
            pass
        try:
            from app.core.permission_resolver import FULL_ADMIN, resolve_permissions
            resolved = await resolve_permissions(
                db, str(current_user.id), str(data_source.organization_id)
            )
            return (
                FULL_ADMIN in resolved.org_permissions
                or resolved.has_org_permission("manage_connections")
            )
        except Exception:
            return False

    async def _resolve_effective_auth(
        self,
        db: AsyncSession,
        data_source: DataSource,
        current_user: User,
        connection=None,
        cred_index=None,
    ) -> str:
        """Classify a user's CURRENT access to a (user_required) CONNECTION.

        Returns one of:
          'user'   — the user has their own active credentials (use their overlay)
          'system' — admin using the service-account fallback (full catalog)
          'none'   — no proven access (use nothing)

        Fails closed to 'none' so a stale overlay can't keep serving tables after
        access is lost. Admins reliably classify as 'system', so the closed
        default never hides the canonical catalog from them.
        """
        try:
            # `connection` is the connection being classified. It defaults to the
            # first one only for legacy single-connection callers; anything that
            # scopes a multi-connection agent MUST pass the connection explicitly,
            # because auth_policy and credentials are per connection.
            conn = connection
            if conn is None:
                conn = data_source.connections[0] if getattr(data_source, "connections", None) else None
            if conn is None:
                return "none"
            from app.services.user_data_source_credentials_service import UserDataSourceCredentialsService
            status = await UserDataSourceCredentialsService().build_user_status_for_connection(
                db, conn, current_user, data_source=data_source, live_test=False,
                cred_index=cred_index,
            )
            return status.effective_auth or "none"
        except Exception:
            return "none"

    @staticmethod
    def _json_text(db: AsyncSession, column, key: str):
        """Cross-dialect JSON text extraction (PostgreSQL ->> vs SQLite json_extract)."""
        bind = db.get_bind()
        dialect_name = bind.dialect.name if bind else "sqlite"
        if dialect_name == "postgresql":
            return column.op('->>')(key)
        return func.json_extract(column, f'$.{key}')

    async def classify_connection_access(
        self,
        db: AsyncSession,
        data_source: DataSource,
        current_user: User,
    ) -> tuple[list[str], list[str], list[str]]:
        """Sort an agent's connections into (open, overlay, denied) for a caller.

          open    — system_only, or delegated-but-effective-auth is 'system'
                    (service account), or an owner/admin viewing a connection
                    they have not personally connected (display fallback; query
                    execution still fails closed in resolve_credentials).
          overlay — delegated and the caller runs with their OWN token: only the
                    tables their per-user overlay marks accessible.
          denied  — delegated, no proven access, not an owner/admin: nothing.

        THE authority on "what may this user see on this agent", shared by the
        tables selector (`_resolve_catalog_scope`) and the agent's schema
        context (`SchemaContextBuilder`). Both used to answer it independently
        from `connections[0]`, and both got it wrong in the same two ways: a
        delegated connection sorting first hid every other connection, and one
        sorting second skipped scoping entirely. One classifier means a third
        call site cannot drift into a third variant of the same bug.
        """
        conns = list(getattr(data_source, "connections", None) or [])
        delegated = [
            c for c in conns
            if (getattr(c, "auth_policy", None) or "system_only") == "user_required"
        ]

        # Load this user's credential rows for EVERY delegated connection up
        # front. Resolving them one connection at a time cost 9 statements per
        # connection (one credential lookup plus the relationship loads it
        # drags behind it), serialized — measured dead linear, so an agent with
        # 100 delegated connections spent ~900 round trips on a question this
        # answers in two. `UserCredentialIndex` is the same prefetch the
        # agent-list endpoints already use for exactly this reason.
        cred_index = None
        if delegated and current_user is not None:
            from app.services.connection_identity import UserCredentialIndex
            cred_index = await UserCredentialIndex.build(
                db, current_user,
                connection_ids=[str(c.id) for c in delegated],
                data_source_ids=[str(data_source.id)],
            )

        # The owner/admin display fallback is a property of the CALLER and the
        # agent, not of any one connection, so resolve it at most once instead
        # of per denied connection (it resolves the full permission set).
        admin_fallback: bool | None = None

        open_ids: list[str] = []
        overlay_ids: list[str] = []
        denied_ids: list[str] = []
        for conn in conns:
            if (getattr(conn, "auth_policy", None) or "system_only") != "user_required":
                open_ids.append(str(conn.id))
                continue
            if current_user is None:
                # No user in context (background job, system caller): the
                # canonical catalog is the right thing to serve.
                open_ids.append(str(conn.id))
                continue
            eff_auth = await self._resolve_effective_auth(
                db, data_source, current_user, connection=conn, cred_index=cred_index,
            )
            if eff_auth == "user":
                overlay_ids.append(str(conn.id))
            elif eff_auth == "none":
                if admin_fallback is None:
                    admin_fallback = await self._admin_catalog_access(
                        db, data_source, current_user
                    )
                if admin_fallback:
                    open_ids.append(str(conn.id))
                else:
                    denied_ids.append(str(conn.id))
            else:  # 'system' — service account / admin SP sees the full catalog
                open_ids.append(str(conn.id))
        return open_ids, overlay_ids, denied_ids

    @staticmethod
    def _overlay_connection_predicate(overlay_ids: list[str], denied_ids: list[str]):
        """Which of a caller's overlay rows their CURRENT access still justifies.

        A row names the connection it describes, except for rows written before
        overlays were connection-aware (and rows the migration could not
        attribute, because the canonical table was never linked). Those keep
        connection_id NULL, which is unknown provenance, not permission — and
        the rule for unknown provenance is what this decides:

          * no delegated connection authorized  -> nothing. The rows only record
            what the caller COULD see before access was revoked.
          * some connection denied              -> named rows on authorized
            connections only. A NULL row may well BE the denied connection's,
            and admitting it on the strength of a different connection the
            caller happens to still hold is exactly the leak: deactivate A's
            credentials while B stays valid and A's legacy models stayed
            visible. They come back when a proven identity rediscovers them.
          * nothing denied                      -> NULL rows too. There is no
            revoked connection for them to have come from, and excluding them
            would drop a legacy single-connection agent's whole catalog.
        """
        if not overlay_ids:
            return sa_false()
        named = UserOverlayTable.connection_id.in_(overlay_ids)
        if denied_ids:
            return named
        return or_(UserOverlayTable.connection_id.is_(None), named)

    async def _resolve_catalog_scope(
        self,
        db: AsyncSession,
        data_source: DataSource,
        current_user: User,
        buckets: tuple[list[str], list[str], list[str]] | None = None,
    ):
        """Build the row predicate for "which of this agent's tables may this
        caller see", resolved per connection.

        `buckets` lets a caller that already ran `classify_connection_access`
        hand the result in rather than pay for it twice.

        Returns a callable that takes a query selecting over DataSourceTable and
        returns it narrowed. Every count, total, page and filter dropdown in the
        tables view runs through the SAME callable, so a row can never be hidden
        from the grid while still being counted in "Showing 1-20 of N" or named
        in the schema dropdown.

        Each connection lands in exactly one bucket:
          open    — system_only, or delegated-but-effective-auth is 'system'
                    (service account), or an owner/admin viewing a connection
                    they have not personally connected (display fallback; query
                    execution still fails closed in resolve_credentials).
          overlay — delegated and the caller runs with their OWN token: only the
                    tables their per-user overlay marks accessible.
          denied  — delegated, no proven access, not an owner/admin: nothing.
        """
        from app.models.connection_table import ConnectionTable

        conns = list(getattr(data_source, "connections", None) or [])
        if current_user is None or not conns:
            return lambda q: q

        open_ids, overlay_ids, denied_ids = buckets or await self.classify_connection_access(
            db, data_source, current_user
        )

        # Nothing delegated in play: the whole catalog is visible, and no extra
        # predicate is added at all (identical SQL to a single system_only agent).
        if not overlay_ids and not denied_ids:
            return lambda q: q

        def _tables_of(conn_ids: list[str]):
            # Connection ids are per agent (a handful), so a bound IN list here
            # costs a handful of parameters — unlike a per-table id list.
            return select(ConnectionTable.id).where(
                ConnectionTable.connection_id.in_(conn_ids)
            )

        # The caller's own accessible overlay rows. A SUBQUERY, not a
        # materialized id list: a delegated source can overlay tens of thousands
        # of tables for one user and `id.in_([...])` spends one bind parameter
        # per row — past PostgreSQL's 32767-parameter ceiling that is a hard
        # InterfaceError, so the entire Tables view would 500 rather than merely
        # slow down. Always filtered by user_id, so anything it admits is the
        # caller's own permitted set.
        overlay_rows = select(UserOverlayTable.data_source_table_id).where(
            UserOverlayTable.data_source_id == str(data_source.id),
            UserOverlayTable.user_id == str(current_user.id),
            UserOverlayTable.is_accessible == True,  # noqa: E712
            UserOverlayTable.data_source_table_id.isnot(None),
        )
        overlay_rows = overlay_rows.where(
            self._overlay_connection_predicate(overlay_ids, denied_ids)
        )

        branches = []
        if open_ids:
            branches.append(DataSourceTable.connection_table_id.in_(_tables_of(open_ids)))
        if overlay_ids:
            branches.append(and_(
                DataSourceTable.connection_table_id.in_(_tables_of(overlay_ids)),
                DataSourceTable.id.in_(overlay_rows),
            ))
        # Rows with no connection link at all fall into two very different
        # groups, and telling them apart matters for both halves of this bug:
        #   * legacy name-keyed rows from the old save_or_update_tables path —
        #     genuine tables, no per-user meaning; keep them visible, exactly as
        #     before, or a mixed agent would lose its legacy catalog.
        #   * rows a delegated user's own sync contributed (tagged
        #     discovered_by="user" in _upsert_user_overlay) — these are ONE
        #     user's Power BI/Fabric models living on a shared agent. Admitting
        #     them unconditionally is how a second user saw the first user's
        #     semantic models whenever the delegated connection was not first.
        discovered_by = self._json_text(db, DataSourceTable.metadata_json, "discovered_by")
        branches.append(and_(
            DataSourceTable.connection_table_id.is_(None),
            or_(
                discovered_by.is_(None),
                discovered_by != "user",
                DataSourceTable.id.in_(overlay_rows),
            ),
        ))

        predicate = or_(*branches) if branches else sa_false()
        return lambda q: q.where(predicate)

    async def get_data_source_schema_paginated(self, db: AsyncSession, data_source_id: str, organization: Organization,
                                               *args, **kwargs):
        response = await self._get_data_source_schema_paginated_unfiltered(db, data_source_id, organization, *args, **kwargs)
        tables = getattr(response, "tables", None)
        if tables:
            response.tables = await self._reader_catalog(db, organization, kwargs.get("current_user"), list(tables))
        return response

    async def _get_data_source_schema_paginated_unfiltered(
        self,
        db: AsyncSession,
        data_source_id: str,
        organization: Organization,
        page: int = 1,
        page_size: int = 100,
        schema_filter: List[str] = None,
        connection_filter: List[str] = None,
        search: str = None,
        sort_by: str = "is_active",
        sort_dir: str = "desc",
        include_inactive: bool = True,
        selected_state: str = None,  # 'selected', 'unselected', or None for all
        with_stats: bool = False,
        current_user: User = None,
        exclude_file_source_types: bool = False,  # hide file-connection catalog rows (they're Files, not Tables)
        restrict_to_active: bool = False,  # caller may only see the agent's selected tables
    ):
        """
        Get paginated tables for a data source with filtering and sorting.
        Returns PaginatedTablesResponse with tables, counts, and metadata.
        """
        from app.schemas.datasource_table_schema import PaginatedTablesResponse, DataSourceTableSchema, ConnectionInfo
        from app.models.connection_table import ConnectionTable
        from app.models.connection import Connection
        from sqlalchemy import func, and_
        import math
        
        # Verify data source exists
        result = await db.execute(
            select(DataSource)
            .options(selectinload(DataSource.connections))
            .filter(
                DataSource.id == data_source_id,
                DataSource.organization_id == organization.id
            )
        )
        data_source = result.scalar_one_or_none()
        if not data_source:
            raise HTTPException(status_code=404, detail="Data source not found")

        if getattr(organization, "withhold_unverified_company_content", False) is True:
            # This selector includes indexed values, usage stats and unselected tables.
            # The schema endpoint above serves the live reader's column-only projection.
            raise HTTPException(status_code=403, detail="Stored table catalog unavailable")

        # Deselected tables are the agent manager's working set, not part of the
        # agent: they are names the manager considered and turned off. Someone
        # who can only read the agent sees what the agent itself reasons over.
        # Forced here rather than only at the route so every count, total and
        # filter dropdown below is computed over the same restricted set —
        # otherwise "Showing 1-2 of 12" and a schema dropdown listing schemas
        # that have no visible row would leak the hidden names right back.
        if restrict_to_active:
            selected_state = 'selected'
            include_inactive = False

        def _active(q):
            return q.where(DataSourceTable.is_active == True) if restrict_to_active else q

        # Identity-aware scoping, resolved PER CONNECTION. For a user_required
        # (delegated) connection the tables selector must show what the CURRENT
        # effective identity can see on THAT connection — the same rule the
        # agent's schema context and query execution follow:
        #   'user'   (toggle = Me, has token) → only the user's overlay tables
        #   'none'   (Me, not connected)      → nothing
        #   'system' (toggle = Service account / admin SP) → full catalog
        #
        # Per connection, not per data source. An agent can hold a delegated
        # Power BI connection AND a system_only warehouse at once. Deciding once
        # from `connections[0]` (as this did) filtered the WHOLE catalog through
        # an overlay that only ever describes ONE connection, so every other
        # connection's tables silently vanished from the rows, the counts and
        # the filter dropdowns — and because `DataSource.connections` has no
        # deterministic order, which connection survived could flip between
        # requests. The reverse ordering leaked instead of hid: with the
        # system_only connection first no scoping was applied at all, so one
        # user saw another user's delegated-catalog tables.
        #
        # Populate-on-first-read, exactly as the unpaginated
        # `get_data_source_schema` does. The scope predicate below filters a
        # delegated connection through a per-user overlay, and on a freshly
        # created agent nothing has written that overlay yet. Only an explicit
        # refresh or the login-time OBO provisioning writes it, so without this
        # warm the tables selector — which ALWAYS paginates, and is therefore
        # the only path real users take — renders "No tables found" and does
        # not heal on its own: the admin saves the agent with zero tables.
        # A no-op once warm.
        delegated_conns = [
            c for c in (data_source.connections or [])
            if (getattr(c, "auth_policy", None) or "system_only") == "user_required"
        ]
        if delegated_conns and current_user is not None:
            await self._warm_user_overlay_if_empty(
                db, data_source, current_user, delegated_conns
            )

        _scope = await self._resolve_catalog_scope(db, data_source, current_user)

        # Exclude file-source catalog rows from the Tables view: a file connection
        # (network_dir / s3 / SharePoint / OneDrive / Drive) is surfaced as Files,
        # NOT as selectable tables — its per-file catalog rows must not leak here.
        # Applied via a subquery on connection_table_id (no extra joins to clash
        # with the conditional joins below). NULL connection_table_id (legacy
        # tables) is kept.
        _FILE_SOURCE_TYPES = [
            "network_dir", "s3", "gcs", "azure_blob", "sharepoint", "sharepoint_onprem", "documentum", "onedrive", "google_drive",
            "outlook_mail", "gmail_mail", "exchange_onprem", "teams_messages", "slack_messages",
            "github_repo", "gitlab_repo", "bitbucket_repo",
            "kms_lighthouse",
            "confluence_dc",
        ]
        _file_ct_subq = None
        # Per-user file catalogs (OneDrive, Outlook, personal Drive) have no
        # shared ConnectionTable, so their DataSourceTable rows carry NO
        # connection link. The exclusion below keeps unlinked rows on purpose —
        # legacy name-keyed rows from the old save_or_update_tables path are
        # genuine tables — but that allowance also let every per-user FILE row
        # through, so a OneDrive agent listed its documents under "Tables"
        # (SharePoint, whose rows ARE linked, was correctly hidden).
        #
        # When every connection on this data source is a file source, nothing it
        # owns can be a table, so unlinked rows are excluded too. Mixed agents
        # keep the legacy allowance.
        _all_conns_are_file_sources = False
        if exclude_file_source_types:
            _conn_types = [
                (getattr(c, "type", None) or "") for c in (data_source.connections or [])
            ]
            _all_conns_are_file_sources = bool(_conn_types) and all(
                t in _FILE_SOURCE_TYPES for t in _conn_types
            )
            _file_ct_subq = (
                select(ConnectionTable.id)
                .join(Connection, ConnectionTable.connection_id == Connection.id)
                .where(Connection.type.in_(_FILE_SOURCE_TYPES),
                       ConnectionTable.metadata_json["network_dir_relation"].as_boolean().is_not(True))
            ).scalar_subquery()

        def _excl(q):
            if _file_ct_subq is None:
                return q
            # Local bind: a later `from sqlalchemy import or_` in this method makes
            # `or_` a function-local name, so reference it locally here.
            from sqlalchemy import or_ as _or
            if _all_conns_are_file_sources:
                # Explicit "must be linked, and not to a file connection".
                # Relying on `NULL NOT IN (subquery)` would be accidental: that
                # is NULL (row dropped) only while the subquery has rows, and
                # TRUE (row kept) when it is empty — so the behaviour would flip
                # depending on whether any file catalog existed elsewhere in the
                # org.
                return q.where(
                    DataSourceTable.connection_table_id.isnot(None),
                    DataSourceTable.connection_table_id.notin_(_file_ct_subq),
                )
            return q.where(_or(
                DataSourceTable.connection_table_id.is_(None),
                DataSourceTable.connection_table_id.notin_(_file_ct_subq),
            ))

        scoped_total = None
        scoped_selected_count = None

        # Get total_tables count first (no filters - for display purposes)
        total_tables_result = await db.execute(
            _active(_excl(_scope(select(func.count(DataSourceTable.id)).where(DataSourceTable.datasource_id == data_source_id))))
        )
        total_tables = total_tables_result.scalar() or 0

        # Build base query
        base_query = _excl(_scope(select(DataSourceTable).where(DataSourceTable.datasource_id == data_source_id)))
        count_query = _excl(_scope(select(func.count(DataSourceTable.id)).where(DataSourceTable.datasource_id == data_source_id)))
        
        # Apply selected_state filter (takes precedence over include_inactive)
        if selected_state == 'selected':
            base_query = base_query.where(DataSourceTable.is_active == True)
            count_query = count_query.where(DataSourceTable.is_active == True)
        elif selected_state == 'unselected':
            base_query = base_query.where(DataSourceTable.is_active == False)
            count_query = count_query.where(DataSourceTable.is_active == False)
        elif not include_inactive:
            # Only apply include_inactive if selected_state is not set
            base_query = base_query.where(DataSourceTable.is_active == True)
            count_query = count_query.where(DataSourceTable.is_active == True)
        
        # Helper for cross-database JSON schema extraction
        # SQLite uses json_extract, PostgreSQL uses ->> operator
        def get_schema_expr():
            bind = db.get_bind()
            dialect_name = bind.dialect.name if bind else "sqlite"
            if dialect_name == "postgresql":
                # PostgreSQL: use ->> operator for JSON text extraction
                return DataSourceTable.metadata_json.op('->>')('schema')
            else:
                # SQLite: use json_extract
                return func.json_extract(DataSourceTable.metadata_json, '$.schema')
        
        # Apply schema filter (from metadata_json->>'schema')
        # Supports prefixed format "connection_name:schema" for multi-connection
        if schema_filter and len(schema_filter) > 0:
            from sqlalchemy import or_
            schema_expr = get_schema_expr()
            # Check if any filter values use the "conn_name:schema" prefix format
            prefixed = [s for s in schema_filter if ':' in s]
            plain = [s for s in schema_filter if ':' not in s]

            schema_conditions = []
            if plain:
                schema_conditions.extend([schema_expr == s for s in plain])
            if prefixed:
                # Need to join connection to filter by both connection name and schema
                if not connection_filter:
                    # Only join if not already joined by connection_filter below
                    base_query = base_query.join(
                        ConnectionTable, DataSourceTable.connection_table_id == ConnectionTable.id, isouter=False
                    ).join(
                        Connection, ConnectionTable.connection_id == Connection.id, isouter=False
                    )
                    count_query = count_query.join(
                        ConnectionTable, DataSourceTable.connection_table_id == ConnectionTable.id, isouter=False
                    ).join(
                        Connection, ConnectionTable.connection_id == Connection.id, isouter=False
                    )
                for pf in prefixed:
                    conn_name, schema_name = pf.split(':', 1)
                    schema_conditions.append(
                        and_(Connection.name == conn_name, schema_expr == schema_name)
                    )
            if schema_conditions:
                base_query = base_query.where(or_(*schema_conditions))
                count_query = count_query.where(or_(*schema_conditions))

        # Apply connection filter. A subquery on connection_table_id rather than
        # a JOIN: the JOIN dropped every unlinked row before the filter could
        # consider it, so a delegated user filtering to their Power BI
        # connection lost exactly the models only they can see. The provenance
        # tag carries those rows.
        if connection_filter and len(connection_filter) > 0:
            _ct_ids = select(ConnectionTable.id).where(
                ConnectionTable.connection_id.in_(connection_filter)
            )
            _discovered = self._json_text(db, DataSourceTable.metadata_json, "discovered_connection_id")
            # Local binds: the conditional `from sqlalchemy import or_` in the
            # schema-filter branch above makes `or_` a function-local name for
            # this whole method, so referencing it here would raise
            # UnboundLocalError whenever no schema filter was supplied.
            from sqlalchemy import or_ as _or_cf, and_ as _and_cf
            _conn_pred = _or_cf(
                DataSourceTable.connection_table_id.in_(_ct_ids),
                _and_cf(
                    DataSourceTable.connection_table_id.is_(None),
                    _discovered.in_(list(connection_filter)),
                ),
            )
            base_query = base_query.where(_conn_pred)
            count_query = count_query.where(_conn_pred)
            # The same two numbers as `total_tables` / `selected_count`, but for
            # the filtered connections only and untouched by search, schema or
            # selection filters. A view that shows one connection of several
            # (one line per connection) needs "N of M" for that connection;
            # the agent-wide pair would repeat the same total on every line.
            _scoped_base = _excl(_scope(select(func.count(DataSourceTable.id)).where(
                DataSourceTable.datasource_id == data_source_id
            ))).where(_conn_pred)
            scoped_total = (await db.execute(_active(_scoped_base))).scalar() or 0
            scoped_selected_count = (await db.execute(
                _scoped_base.where(DataSourceTable.is_active == True)
            )).scalar() or 0

        # Apply search filter
        if search and search.strip():
            search_pattern = f"%{search.strip().lower()}%"
            base_query = base_query.where(func.lower(DataSourceTable.name).like(search_pattern))
            count_query = count_query.where(func.lower(DataSourceTable.name).like(search_pattern))
        
        # Get total count matching filter
        total_result = await db.execute(count_query)
        total = total_result.scalar() or 0
        
        # Get total selected count (across ALL tables, not just filtered).
        # Scoped identically to `total_tables` above — it is the numerator of the
        # same "N/M active" readout, so counting active rows outside the caller's
        # overlay would render impossible ratios like "40/12" on a delegated source.
        selected_count_result = await db.execute(
            _excl(_scope(select(func.count(DataSourceTable.id)).where(
                DataSourceTable.datasource_id == data_source_id,
                DataSourceTable.is_active == True
            )))
        )
        selected_count = selected_count_result.scalar() or 0

        # Get distinct connections for filter dropdown (exclude file sources when
        # they're hidden from the Tables view, so the dropdown matches the rows).
        connections_query = (
            select(Connection.id, Connection.name, Connection.type)
            .select_from(DataSourceTable)
            .join(ConnectionTable, DataSourceTable.connection_table_id == ConnectionTable.id)
            .join(Connection, ConnectionTable.connection_id == Connection.id)
            .where(DataSourceTable.datasource_id == data_source_id)
            .distinct()
        )
        # Scoped identically to the rows. Unscoped, this dropdown listed every
        # connection on the agent while the grid showed one connection's tables —
        # the visible symptom users reported as "it only shows one source".
        connections_query = _active(_scope(connections_query))
        if exclude_file_source_types:
            connections_query = connections_query.where(ConnectionTable.id.notin_(_file_ct_subq))
        connections_result = await db.execute(connections_query)
        distinct_connections = [
            ConnectionInfo(id=str(row[0]), name=row[1], type=row[2])
            for row in connections_result.fetchall()
        ]
        has_multi_connection = len(distinct_connections) > 1

        # Get distinct schemas for filter dropdown (database-agnostic)
        # When multiple connections exist, prefix schema with connection name
        schema_expr = get_schema_expr()
        if has_multi_connection:
            schemas_result = await db.execute(
                _active(_scope(
                    select(schema_expr, Connection.name)
                    .select_from(DataSourceTable)
                    .join(ConnectionTable, DataSourceTable.connection_table_id == ConnectionTable.id)
                    .join(Connection, ConnectionTable.connection_id == Connection.id)
                    .where(DataSourceTable.datasource_id == data_source_id)
                    .where(schema_expr.isnot(None))
                    .distinct()
                ))
            )
            distinct_schemas = [
                f"{row[1]}:{row[0]}" for row in schemas_result.fetchall() if row[0]
            ]
        else:
            schemas_result = await db.execute(
                _active(_scope(
                    select(func.distinct(schema_expr))
                    .where(DataSourceTable.datasource_id == data_source_id)
                    .where(schema_expr.isnot(None))
                ))
            )
            distinct_schemas = [row[0] for row in schemas_result.fetchall() if row[0]]

        # Apply sorting
        sort_column = DataSourceTable.name  # default
        if sort_by == "centrality_score":
            sort_column = DataSourceTable.centrality_score
        elif sort_by == "is_active":
            sort_column = DataSourceTable.is_active
        elif sort_by == "richness":
            sort_column = DataSourceTable.richness
        elif sort_by == "usage_count":
            # Order by the same usage number the grid shows. Usage lives on
            # TableStats, not on DataSourceTable, matched to a row by id and
            # falling back to the name-keyed legacy row — exactly the lookup
            # the per-row stats merge below performs. A correlated scalar
            # subquery (not a join) so the page query can never fan out and
            # inflate the row set, and so this stays a no-op when stats are
            # absent. Covers all rows regardless of `with_stats`, which only
            # decides whether the number is also returned for display.
            from app.models.table_stats import TableStats
            from sqlalchemy import or_ as _or_us, and_ as _and_us
            usage_subq = (
                select(TableStats.usage_count)
                .where(
                    TableStats.report_id.is_(None),
                    TableStats.data_source_id == data_source_id,
                    _or_us(
                        TableStats.datasource_table_id == DataSourceTable.id,
                        _and_us(
                            TableStats.datasource_table_id.is_(None),
                            func.lower(TableStats.table_fqn) == func.lower(DataSourceTable.name),
                        ),
                    ),
                )
                # Prefer the id-matched row over a name-keyed fallback, like the
                # display: is_(None) sorts False (id match) before True.
                .order_by(TableStats.datasource_table_id.is_(None))
                .limit(1)
                .correlate(DataSourceTable)
                .scalar_subquery()
            )
            sort_column = func.coalesce(usage_subq, 0)

        if sort_dir.lower() == "desc":
            base_query = base_query.order_by(sort_column.desc().nullslast())
        else:
            base_query = base_query.order_by(sort_column.asc().nullsfirst())
        
        # Apply pagination
        offset = (page - 1) * page_size
        base_query = base_query.order_by(DataSourceTable.id.asc()).offset(offset).limit(page_size)

        # Add selectinload for connection info
        base_query = base_query.options(
            selectinload(DataSourceTable.connection_table).selectinload(ConnectionTable.connection)
        )

        # Execute query
        tables_result = await db.execute(base_query)
        table_rows = tables_result.scalars().all()
        
        # Fetch stats if requested
        # Stats are matched by row id where the stats row records one, and only
        # fall back to the lowercased name where it doesn't. Name alone is not
        # an identity: a custom table named `album` and a source table named
        # `Album` are different relations that collided into one bucket, so the
        # new relation displayed the other one's usage count. The same applies
        # to two connections on one agent that both have an `orders`.
        _conn_by_id = {str(c.id): c for c in (data_source.connections or [])}
        stats_by_id = {}
        stats_by_name = {}
        if with_stats:
            from app.models.table_stats import TableStats
            stats_result = await db.execute(
                select(TableStats).where(
                    TableStats.report_id == None,
                    TableStats.data_source_id == data_source_id,
                )
            )
            for s in stats_result.scalars().all():
                if s.datasource_table_id:
                    stats_by_id[str(s.datasource_table_id)] = s
                else:
                    stats_by_name[(s.table_fqn or '').lower()] = s

        # Per-column usage for this page's tables only (one query).
        column_stats_by_table: dict = {}
        if with_stats and table_rows:
            from app.services.column_usage_service import ColumnUsageService
            _cs = await ColumnUsageService().load_stats(db, [str(t.id) for t in table_rows])
            for _tid, _by_col in _cs.items():
                column_stats_by_table[_tid] = {
                    s.column_name: {
                        "usage_count": int(s.usage_count or 0),
                        "success_count": int(s.success_count or 0),
                        "failure_count": int(s.failure_count or 0),
                        "pos_feedback_count": int(s.pos_feedback_count or 0),
                        "neg_feedback_count": int(s.neg_feedback_count or 0),
                    }
                    for s in _by_col.values()
                }

        # Convert to schema objects
        tables = []
        for table in table_rows:
            # Get stats for this table
            stats = None
            if with_stats:
                stats = stats_by_id.get(str(table.id))
                if stats is None and str(table.id) not in stats_by_id:
                    # Legacy rows written before datasource_table_id existed.
                    # Ambiguous by construction, so only used when nothing
                    # better exists for this relation.
                    stats = stats_by_name.get((table.name or '').lower())

            # Extract connection info from relationship, falling back to the
            # provenance tag. A table a delegated user discovered with their own
            # token has NO ConnectionTable to link to (the service principal
            # cannot see it), so without this fallback it rendered with a blank
            # connection: unattributable in the grid's connection column and
            # unmatchable by the connection filter, on the very connection the
            # user came to configure.
            conn_id = None
            conn_name = None
            conn_type = None
            if table.connection_table and table.connection_table.connection:
                conn = table.connection_table.connection
                conn_id = str(conn.id)
                conn_name = conn.name
                conn_type = conn.type
            else:
                meta = table.metadata_json if isinstance(table.metadata_json, dict) else {}
                discovered = meta.get("discovered_connection_id")
                if discovered and str(discovered) in _conn_by_id:
                    conn = _conn_by_id[str(discovered)]
                    conn_id = str(conn.id)
                    conn_name = conn.name
                    conn_type = conn.type

            # Column hiding is a manager's curation; readers get the same
            # stripped view the non-paginated path (to_prompt_table) serves.
            # Managers keep every column so the selector can toggle them.
            if restrict_to_active and table.excluded_columns:
                from app.ai.prompt_formatters import filter_columns, filter_fks
                _cols = filter_columns(table.columns, table.excluded_columns)
                _pks = filter_columns(table.pks, table.excluded_columns)
                _fks = filter_fks(table.fks, table.excluded_columns)
                _excluded = None
            else:
                _cols, _pks, _fks = table.columns or [], table.pks or [], table.fks or []
                _excluded = table.excluded_columns or None
            table_schema = DataSourceTableSchema(
                id=str(table.id),
                name=table.name,
                columns=_cols,
                no_rows=table.no_rows or 0,
                datasource_id=str(table.datasource_id),
                pks=_pks,
                fks=_fks,
                is_active=table.is_active,
                metadata_json=table.metadata_json,
                excluded_columns=_excluded,
                column_stats=_visible_column_stats(column_stats_by_table.get(str(table.id)), _cols),
                # Connection info
                connection_id=conn_id,
                connection_name=conn_name,
                connection_type=conn_type,
                custom_query_id=str(table.connection_table.id) if table.connection_table and table.connection_table.kind == "bow" else None,
                connection_table_id=str(table.connection_table.id) if table.connection_table and table.connection_table.kind == "table" else None,
                preview_supported=bool(table.connection_table) and is_previewable_table(conn_type, table.connection_table),
                last_refreshed_at=table.connection_table.last_refreshed_at if table.connection_table and table.connection_table.kind == "bow" else None,
                last_refresh_status=table.connection_table.last_refresh_status if table.connection_table and table.connection_table.kind == "bow" else None,
                rls_enabled=bool(table.connection_table.rls_enabled) if table.connection_table and table.connection_table.kind == "bow" else False,
                # Metrics
                centrality_score=table.centrality_score,
                richness=table.richness,
                degree_in=table.degree_in,
                degree_out=table.degree_out,
                entity_like=table.entity_like,
                metrics_computed_at=table.metrics_computed_at.isoformat() if table.metrics_computed_at else None,
                # Stats fields
                last_used_at=stats.last_used_at if stats else None,
                usage_count=int(stats.usage_count or 0) if stats else None,
                success_count=int(stats.success_count or 0) if stats else None,
                failure_count=int(stats.failure_count or 0) if stats else None,
                pos_feedback_count=int(stats.pos_feedback_count or 0) if stats else None,
                neg_feedback_count=int(stats.neg_feedback_count or 0) if stats else None,
            )
            tables.append(table_schema)
        
        total_pages = math.ceil(total / page_size) if page_size > 0 else 0
        
        return PaginatedTablesResponse(
            tables=tables,
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
            schemas=sorted(distinct_schemas),
            connections=distinct_connections,
            selected_count=selected_count,
            total_tables=total_tables,
            scoped_selected_count=scoped_selected_count,
            scoped_total=scoped_total,
            has_more=page < total_pages,
        )

    async def bulk_update_tables_status(
        self,
        db: AsyncSession,
        data_source_id: str,
        organization: Organization,
        action: str,
        filter_params: dict = None,
        current_user: User = None,
    ):
        """
        Bulk update is_active status for tables matching filter.
        action: "activate" or "deactivate"
        filter_params: {"schema": ["schema1", "schema2"], "search": "..."}
        """
        from sqlalchemy import update, func
        from app.schemas.datasource_table_schema import DeltaUpdateTablesResponse
        
        # Verify data source exists
        result = await db.execute(
            select(DataSource).filter(
                DataSource.id == data_source_id,
                DataSource.organization_id == organization.id
            )
        )
        data_source = result.scalar_one_or_none()
        if not data_source:
            raise HTTPException(status_code=404, detail="Data source not found")
        
        if action not in ("activate", "deactivate"):
            raise HTTPException(status_code=400, detail="Action must be 'activate' or 'deactivate'")
        
        new_status = action == "activate"
        
        # Build update query with filters
        update_query = (
            update(DataSourceTable)
            .where(DataSourceTable.datasource_id == data_source_id)
        )
        
        filter_params = filter_params or {}
        
        # Apply schema filter (database-agnostic JSON extraction)
        # Supports prefixed "conn_name:schema" format for multi-connection
        schema_filter = filter_params.get("schema") or filter_params.get("schemas")
        if schema_filter:
            if isinstance(schema_filter, str):
                schema_filter = [schema_filter]
            if len(schema_filter) > 0:
                from sqlalchemy import or_, and_
                from app.models.connection_table import ConnectionTable
                from app.models.connection import Connection
                # Detect dialect for cross-database JSON extraction
                bind = db.get_bind()
                dialect_name = bind.dialect.name if bind else "sqlite"
                if dialect_name == "postgresql":
                    schema_expr = DataSourceTable.metadata_json.op('->>')('schema')
                else:
                    schema_expr = func.json_extract(DataSourceTable.metadata_json, '$.schema')

                prefixed = [s for s in schema_filter if ':' in s]
                plain = [s for s in schema_filter if ':' not in s]
                schema_conditions = [schema_expr == s for s in plain]

                if prefixed:
                    # Join to connection for prefixed schema filters
                    update_query = update_query.where(
                        DataSourceTable.id.in_(
                            select(DataSourceTable.id)
                            .join(ConnectionTable, DataSourceTable.connection_table_id == ConnectionTable.id)
                            .join(Connection, ConnectionTable.connection_id == Connection.id)
                            .where(
                                DataSourceTable.datasource_id == data_source_id,
                                or_(*[
                                    and_(Connection.name == pf.split(':', 1)[0], schema_expr == pf.split(':', 1)[1])
                                    for pf in prefixed
                                ] + schema_conditions)
                            )
                        )
                    )
                elif schema_conditions:
                    update_query = update_query.where(or_(*schema_conditions))
        
        # Apply connection filter
        connection_filter = filter_params.get("connection")
        if connection_filter:
            if isinstance(connection_filter, str):
                connection_filter = [connection_filter]
            if len(connection_filter) > 0:
                from app.models.connection_table import ConnectionTable as CT2
                update_query = update_query.where(
                    DataSourceTable.id.in_(
                        select(DataSourceTable.id)
                        .join(CT2, DataSourceTable.connection_table_id == CT2.id)
                        .where(
                            DataSourceTable.datasource_id == data_source_id,
                            CT2.connection_id.in_(connection_filter)
                        )
                    )
                )

        # Apply search filter
        search = filter_params.get("search")
        if search and search.strip():
            search_pattern = f"%{search.strip().lower()}%"
            update_query = update_query.where(func.lower(DataSourceTable.name).like(search_pattern))

        # Execute update
        update_query = update_query.values(is_active=new_status)
        result = await db.execute(update_query)
        await db.commit()
        _invalidate_agent_schema_cache(organization)
        
        affected_count = result.rowcount
        
        # Get new total selected count
        selected_count_result = await db.execute(
            select(func.count(DataSourceTable.id)).where(
                DataSourceTable.datasource_id == data_source_id,
                DataSourceTable.is_active == True
            )
        )
        total_selected = selected_count_result.scalar() or 0

        # Loud when an agent crosses the point where its context stops listing
        # every table. Not an error and not a cap: the roster keeps every
        # connection named and describe_tables still reaches any of them. But
        # this is the line past which "the agent didn't see my table" becomes
        # possible, and it should be visible in the logs when it is crossed
        # rather than inferred later from a confused answer.
        if new_status and total_selected > self.CONTEXT_TABLE_SOFT_LIMIT:
            logger.warning(
                "data source %s now has %d active tables, over the %d the schema "
                "context lists individually; past this the agent sees a "
                "round-robin sample per connection plus the <connections> roster, "
                "and reaches the rest through describe_tables",
                data_source_id, total_selected, self.CONTEXT_TABLE_SOFT_LIMIT,
            )

        return DeltaUpdateTablesResponse(
            activated_count=affected_count if new_status else 0,
            deactivated_count=affected_count if not new_status else 0,
            total_selected=total_selected,
        )

    async def update_tables_status_delta(
        self,
        db: AsyncSession,
        data_source_id: str,
        organization: Organization,
        activate: List[str] = None,
        deactivate: List[str] = None,
        current_user: User = None,
        excluded_columns: Optional[Dict[str, List[str]]] = None,
    ):
        """
        Update table is_active status using delta (lists of table names to activate/deactivate).
        More efficient than sending all tables.

        `excluded_columns` maps a table id to the complete list of column
        names hidden from the agent's context for that table.
        """
        from sqlalchemy import update, func
        from app.schemas.datasource_table_schema import DeltaUpdateTablesResponse
        
        # Verify data source exists
        result = await db.execute(
            select(DataSource).filter(
                DataSource.id == data_source_id,
                DataSource.organization_id == organization.id
            )
        )
        data_source = result.scalar_one_or_none()
        if not data_source:
            raise HTTPException(status_code=404, detail="Data source not found")
        
        activate = activate or []
        deactivate = deactivate or []

        activated_count = 0
        deactivated_count = 0

        # Detect whether caller sent table IDs (UUIDs) or legacy table names.
        # IDs are unique per row; names may collide across connections.
        def _looks_like_ids(items: List[str]) -> bool:
            if not items:
                return False
            import re
            uuid_re = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$', re.I)
            return all(uuid_re.match(i) for i in items[:3])

        use_ids = _looks_like_ids(activate) or _looks_like_ids(deactivate)

        # Chunked: the caller sends an explicit selection, and on a large agent
        # that list is catalog-sized. One IN per element would spend one bind
        # parameter each and hard-fail past the driver's ceiling (32767 on
        # PostgreSQL), turning "save my table selection" into a 500.
        from app.core.sql_chunk import chunked

        async def _set_active(items: List[str], new_state: bool) -> int:
            col = DataSourceTable.id if use_ids else DataSourceTable.name
            touched = 0
            for chunk in chunked(items):
                res = await db.execute(
                    update(DataSourceTable)
                    .where(
                        DataSourceTable.datasource_id == data_source_id,
                        col.in_(chunk),
                    )
                    .values(is_active=new_state)
                )
                touched += res.rowcount or 0
            return touched

        if activate:
            activated_count = await _set_active(activate, True)

        if deactivate:
            deactivated_count = await _set_active(deactivate, False)

        columns_updated_count = 0
        if excluded_columns:
            from app.core.sql_chunk import chunked as _chunked
            ids = [str(k) for k in excluded_columns.keys()]
            for chunk in _chunked(ids):
                rows = (await db.execute(
                    select(DataSourceTable).where(
                        DataSourceTable.datasource_id == data_source_id,
                        DataSourceTable.id.in_(chunk),
                    )
                )).scalars().all()
                for row in rows:
                    requested = excluded_columns.get(str(row.id)) or []
                    # Keep only names the table actually has (case-insensitive,
                    # stored with the catalog's spelling). A table with no
                    # canonical columns (e.g. per-user only) keeps the names
                    # as sent: there is nothing to validate against.
                    known = {
                        str(c.get("name")).lower(): str(c.get("name"))
                        for c in (row.columns or []) if isinstance(c, dict) and c.get("name")
                    }
                    cleaned: list[str] = []
                    seen: set[str] = set()
                    for name in requested:
                        if not isinstance(name, str) or not name.strip():
                            continue
                        key = name.lower()
                        if key in seen:
                            continue
                        if known and key not in known:
                            continue
                        seen.add(key)
                        cleaned.append(known.get(key, name))
                    new_value = sorted(cleaned) or None
                    if (row.excluded_columns or None) != new_value:
                        row.excluded_columns = new_value
                        columns_updated_count += 1

        await db.commit()
        _invalidate_agent_schema_cache(organization)
        
        # Get new total selected count
        selected_count_result = await db.execute(
            select(func.count(DataSourceTable.id)).where(
                DataSourceTable.datasource_id == data_source_id,
                DataSourceTable.is_active == True
            )
        )
        total_selected = selected_count_result.scalar() or 0

        # A newly-activated table changes what the agent can use → re-measure.
        # Only fire on activation (newly-in-scope tables); deactivation only
        # shrinks scope and won't introduce new failures worth a loop.
        if activated_count:
            try:
                from app.services.agent_reliability_service import AgentReliabilityService
                from app.models.agent_automation_run import TRIGGER_TABLE_CHANGE
                AgentReliabilityService().schedule(
                    organization_id=str(organization.id),
                    data_source_id=str(data_source_id),
                    trigger=TRIGGER_TABLE_CHANGE,
                    changed_hint=f"{activated_count} table(s) activated",
                )
                # NOTE: intentionally NO "Connection schema changed" review/notification
                # here. Activating tables is a deliberate user action in the table
                # selector — not a backend schema change — so notifying about it is
                # noise. The schema-changed alert is reserved for genuine upstream
                # structural drift detected during a schema sync (see
                # sync_domain_tables, which emits emit_schema_changed on a real
                # table/column structure change).
            except Exception:
                logger.debug("update_tables_status_delta: reliability trigger skipped", exc_info=True)

        return DeltaUpdateTablesResponse(
            activated_count=activated_count,
            deactivated_count=deactivated_count,
            total_selected=total_selected,
            columns_updated_count=columns_updated_count,
        )

    async def read_user_data_source_schema(self, db: AsyncSession, data_source: DataSource, user: User, active_only: bool = False):
        """Return the user's catalog from persisted UserOverlayTable rows.

        Cache-first — does NOT touch the live source. Use this for every
        read-shaped surface: /mentions, prompt builds, /full_schema, list
        renderers. Refreshes happen explicitly via `get_user_data_source_schema`
        (post-OAuth, manual refresh, OBO auto-provision).

        `active_only=True` additionally keeps only tables whose canonical
        DataSourceTable row is activated — the agent manager's selection —
        so a user's broader upstream access never widens an agent-facing
        surface (mentions, prompt schema) past what the manager selected.
        A table with no canonical row is treated as not activated.

        Empty list when the overlay hasn't been populated yet (first sign-in
        before the post-OAuth refresh completes). Callers can decide whether
        to trigger a fresh fetch or surface a "still loading" state.
        """
        from app.ai.prompt_formatters import Table, TableColumn
        from sqlalchemy.orm import selectinload

        rows_q = await db.execute(
            select(UserOverlayTable)
            .options(selectinload(UserOverlayTable.data_source))
            .where(
                UserOverlayTable.data_source_id == str(data_source.id),
                UserOverlayTable.user_id == str(user.id),
                UserOverlayTable.deleted_at.is_(None),
                UserOverlayTable.is_accessible.is_(True),
            )
        )
        overlay_rows = rows_q.scalars().all()
        if overlay_rows and active_only:
            # The overlay's `data_source_table_id` link is the authority (it
            # was matched on dataset/table identity at sync time, and the two
            # rows can carry different display names after a rename); the
            # name is only a fallback for unlinked legacy overlays.
            active_rows = (await db.execute(
                select(DataSourceTable.id, DataSourceTable.name, DataSourceTable.excluded_columns).where(
                    DataSourceTable.datasource_id == str(data_source.id),
                    DataSourceTable.is_active.is_(True),
                )
            )).all()
            active_ids = {str(i) for i, _, _ in active_rows}
            active_names = {n for _, n, _ in active_rows}
            # Agent-facing read: also honour the columns the agent manager hid.
            excluded_by_id = {str(i): ex for i, _, ex in active_rows if ex}
            excluded_by_name = {n: ex for _, n, ex in active_rows if ex}
            overlay_rows = [
                r for r in overlay_rows
                if (
                    str(r.data_source_table_id) in active_ids
                    if r.data_source_table_id
                    else r.table_name in active_names
                )
            ]
        if not overlay_rows:
            return []

        # Load all columns for these overlay rows. Chunked: `overlay_rows` is
        # one row per table this user can see, so a single IN would spend one
        # bind parameter per table and hard-fail past the driver's ceiling
        # (32767 on PostgreSQL) on a large delegated catalog.
        from app.core.sql_chunk import chunked

        cols_by_table: dict[str, list] = {}
        overlay_ids = [str(r.id) for r in overlay_rows]
        for id_chunk in chunked(overlay_ids):
            col_q = await db.execute(
                select(UserOverlayColumn).where(
                    UserOverlayColumn.user_data_source_table_id.in_(id_chunk),
                    UserOverlayColumn.is_accessible.is_(True),
                )
            )
            for c in col_q.scalars().all():
                cols_by_table.setdefault(str(c.user_data_source_table_id), []).append(c)

        from app.ai.prompt_formatters import apply_column_exclusions

        tables: list[Table] = []
        for row in overlay_rows:
            excluded = None
            if active_only:
                excluded = (
                    excluded_by_id.get(str(row.data_source_table_id))
                    if row.data_source_table_id
                    else excluded_by_name.get(row.table_name)
                )
            tables.append(apply_column_exclusions(Table(
                # The CANONICAL DataSourceTable id, not the overlay row's own.
                # Callers that merge this list with canonical rows key off it to
                # tell which tables the overlay already describes; without it
                # every overlay table looked unidentifiable, the merge dropped
                # them all and served the canonical (unmasked) columns instead.
                id=str(row.data_source_table_id) if row.data_source_table_id else None,
                name=row.table_name,
                columns=[
                    TableColumn(name=c.column_name, dtype=c.data_type)
                    for c in cols_by_table.get(str(row.id), [])
                ],
                pks=[],
                fks=[],
                connection_id=str(row.connection_id) if row.connection_id else None,
                metadata_json=row.metadata_json,
            ), excluded))
        return tables

    def _per_user_catalog_connections(self, data_source: DataSource) -> list:
        """The connections whose catalog is per user: delegated (user_required,
        e.g. Power BI / Fabric OBO) and per_user-owned (OneDrive, personal
        Drive). A system_only warehouse on the same agent has one shared
        catalog and is not synced per user."""
        from app.schemas.data_source_registry import connection_catalog_ownership

        out = []
        for conn in (getattr(data_source, "connections", None) or []):
            if (getattr(conn, "auth_policy", None) or "system_only") == "user_required":
                out.append(conn)
                continue
            try:
                if connection_catalog_ownership(conn) == "per_user":
                    out.append(conn)
            except Exception:
                continue
        return out

    async def _construct_user_catalog_client(
        self,
        db: AsyncSession,
        data_source: DataSource,
        connection,
        user: User,
    ):
        """Build a discovery client for ONE connection with that connection's
        own credentials resolved for `user`.

        `construct_client` cannot be used here: it always builds the FIRST
        connection's client, which is why the per-user overlay only ever
        described one connection no matter how many an agent had."""

        ClientClass = resolve_client_class(connection.type)
        config = json.loads(connection.config) if isinstance(connection.config, str) else (connection.config or {})
        creds = await self.resolve_credentials_for_connection(
            db=db, connection=connection, data_source=data_source, current_user=user
        )
        params = merge_client_credentials(config, creds)
        meta_keys = {"auth_policy", "allowed_user_auth_modes"} | RUNTIME_CONFIG_KEYS
        params = {
            k: v for k, v in (params or {}).items()
            if v is not None and k not in meta_keys and not k.startswith("oauth_")
        }
        allowed = filter_client_parameters(ClientClass, params)
        await _acheck_connection_destination(connection.type, params)
        from app.data_sources.clients._duckdb_lockdown import bind_organization
        client = bind_organization(ClientClass(**allowed), getattr(connection, "organization_id", None))
        return await bind_company_reader(db, connection, client, user)

    async def get_user_data_source_schema(
        self,
        db: AsyncSession,
        data_source: DataSource,
        user: User,
        prefetched_tables=None,
        progress_callback=None,
        force_refresh: bool = False,
    ):
        """Sync + return this user's catalog across EVERY per-user connection.

        One agent can hold more than one delegated connection, and each has its
        own token, its own catalog and its own overlay rows. This fans out over
        them and concatenates; per-connection reconciliation lives in
        `_upsert_user_overlay`.

        `prefetched_tables` may be a dict keyed by connection id (what
        `refresh_data_source_schema` collects when it has already crawled with
        this user's credentials) or, for legacy single-connection callers, a
        plain list — which is only reused when there is exactly one per-user
        connection to attribute it to.
        """
        self.last_discovery_diagnostics = []
        conns = self._per_user_catalog_connections(data_source)
        if not conns:
            return []

        if isinstance(prefetched_tables, dict):
            prefetched_by_conn = {str(k): v for k, v in prefetched_tables.items()}
        elif prefetched_tables is not None and len(conns) == 1:
            prefetched_by_conn = {str(conns[0].id): prefetched_tables}
        else:
            # A merged list across connections cannot be attributed safely: it
            # would hand one connection's tables to another connection's
            # overlay, which is how they leak. Re-fetch instead.
            prefetched_by_conn = {}

        tables: list = []
        last_error: Exception | None = None
        failed = 0

        async def _sync_one(conn, sync_db, ds, usr):
            return await self._sync_user_overlay_for_connection(
                db=sync_db, data_source=ds, user=usr, connection=conn,
                prefetched_tables=prefetched_by_conn.get(str(conn.id)),
                progress_callback=progress_callback,
                force_refresh=force_refresh,
            )

        log_connection_ids = {id(conn): str(conn.id) for conn in conns}
        log_data_source_id, log_user_id = str(data_source.id), str(user.id)

        def _note_failure(conn, e):
            nonlocal failed, last_error
            # One unreachable connection must not cost the user the catalogs
            # of the others.
            failed += 1
            last_error = e
            logger.warning(
                "Per-user overlay sync failed for connection %s (data source %s, user %s)",
                log_connection_ids[id(conn)], log_data_source_id, log_user_id,
                exc_info=True,
            )

        if len(conns) <= 1:
            # Single connection: stay on the caller's session. Opening another
            # would not help, and callers whose data_source is still uncommitted
            # in this transaction would not be able to see it from a new one.
            for conn in conns:
                try:
                    tables.extend(await _sync_one(conn, db, data_source, user))
                except Exception as e:
                    _note_failure(conn, e)
        else:
            # Each connection is a live network round trip (a Drive walk, a
            # tenant crawl), so syncing them one after another made a user's
            # first sign-in scale linearly with the agent's connection count —
            # about five minutes for a 100-connection SharePoint agent. Crawl a
            # few at a time, each on its own session: one AsyncSession is not
            # concurrency-safe, and the overlay rows a task writes are scoped to
            # its own connection, so they never collide.
            # Preserve the caller's engine when invoked by background OBO or
            # indexing; the global request pool belongs to a different loop.
            session_factory = async_sessionmaker(db.bind, expire_on_commit=False)
            from app.models.connection import Connection as _Connection

            sem = asyncio.Semaphore(self._RELOAD_CONCURRENCY)
            ds_id, user_id = str(data_source.id), str(user.id)

            async def _run(conn_id: str):
                async with sem:
                    async with session_factory() as sync_db:
                        ds = (await sync_db.execute(
                            select(DataSource)
                            .options(selectinload(DataSource.connections))
                            .where(DataSource.id == ds_id)
                        )).scalars().first()
                        usr = await sync_db.get(User, user_id)
                        conn = await sync_db.get(_Connection, conn_id)
                        if ds is None or usr is None or conn is None:
                            # Not visible from a fresh session (e.g. still
                            # uncommitted): let the caller's session handle it.
                            raise _UncommittedInSession(conn_id)
                        out = await _sync_one(conn, sync_db, ds, usr)
                        await sync_db.commit()
                        return out

            results = await asyncio.gather(
                *(_run(str(c.id)) for c in conns), return_exceptions=True
            )
            for conn, res in zip(conns, results):
                if isinstance(res, _UncommittedInSession):
                    try:
                        tables.extend(await _sync_one(conn, db, data_source, user))
                    except Exception as e:
                        _note_failure(conn, e)
                elif isinstance(res, BaseException):
                    _note_failure(conn, res)
                else:
                    tables.extend(res or [])
        if failed == len(conns) and last_error is not None:
            # Nothing synced at all. Callers distinguish "this user legitimately
            # sees no tables" from "the fetch could not run" by the exception —
            # returning [] here would silently look like revoked access and let
            # a reconciliation revoke a live overlay.
            raise last_error
        return tables

    async def refresh_user_connection_catalog(self, db, connection, user,
                                              progress_callback=None, force_refresh=True,
                                              unit_sink=None, before_publish=None):
        """Discover once, then publish this user's connection overlays atomically.

        Other connections on the same agents are outside this refresh's scope.
        `unit_sink` / `before_publish`: see `ConnectionService.refresh_schema`.
        The sink belongs to THIS user's run, so staged units never reach
        another user's (or the org's) catalog.
        """
        from app.models.domain_connection import domain_connection
        connection_id = str(connection.id)
        agents = (await db.execute(
            select(DataSource).join(domain_connection,
                domain_connection.c.data_source_id == DataSource.id).where(
                domain_connection.c.connection_id == connection_id,
                DataSource.deleted_at.is_(None),
            ).order_by(DataSource.id)
        )).scalars().all()
        self.last_discovery_diagnostics = []
        tables = None
        count = 0
        try:
            from app.data_sources.clients.discovery import ValidatedDiscovery
            self._last_overlay_explicit_complete = False
            self._last_overlay_unprobed = frozenset()
            for agent in agents:
                result = await self._sync_user_overlay_for_connection(
                    db, agent, user, connection, prefetched_tables=tables,
                    progress_callback=progress_callback, force_refresh=force_refresh,
                    commit=False, unit_sink=unit_sink,
                )
                if tables is None:
                    # Reuse the first discovery for the other agents, keeping
                    # whether it explicitly confirmed an empty catalog.
                    tables = ValidatedDiscovery(
                        result, explicit_complete=self._last_overlay_explicit_complete,
                        unprobed_dataset_ids=self._last_overlay_unprobed)
                count += 1
            if progress_callback:
                progress_callback("saving", None, None, None)
            if before_publish is not None:
                await before_publish()
            await db.commit()
        except BaseException:
            await db.rollback()
            raise
        return tables or [], count

    async def _sync_user_overlay_for_connection(
        self, db, data_source, user, connection, prefetched_tables=None,
        progress_callback=None, force_refresh=False, commit=True, unit_sink=None,
    ):
        # Discovery failures have no catalog writes to revert. Avoid rolling
        # back/expiring unrelated caller state in that read-only phase.
        write_state = []
        try:
            return await self._write_user_overlay_for_connection(
                db, data_source, user, connection, prefetched_tables,
                progress_callback, force_refresh, commit, write_state,
                unit_sink=unit_sink,
            )
        except BaseException:
            if commit and write_state:
                await db.rollback()
            raise

    async def _write_user_overlay_for_connection(
        self,
        db: AsyncSession,
        data_source: DataSource,
        user: User,
        connection,
        prefetched_tables: Optional[list] = None,
        progress_callback=None,
        force_refresh: bool = False,
        commit: bool = True,
        write_state: list | None = None,
        unit_sink=None,
    ):
        """Fetch live schema with user creds, persist overlay rows, and return a user-scoped Table list.

        EXPENSIVE — hits the upstream source (Drive walk, SQL describe, etc.).
        Call only when a refresh is intended: post-OAuth, manual /refresh_schema,
        OBO auto-provision. Read-shaped surfaces should call
        `read_user_data_source_schema` instead.

        `prefetched_tables`, when not None, is a schema list already fetched
        with THIS user's credentials in the same request (e.g. by the shared
        catalog refresh that runs just before the overlay sync on a manual
        Reload). It skips the live re-fetch — on tabular OBO sources like
        Power BI that fetch is a full tenant crawl, and doing it twice per
        Reload doubled the wait.

        `progress_callback` is forwarded to the client's discovery (clients that
        accept it) so a background per-user sync can report where it is — and so
        the indexing runner's cancel check reaches inside the fetch.
        """
        logger.info(
            f"get_user_data_source_schema: overlay sync for data source {data_source.id} "
            f"user {user.id} (reusing prefetched catalog: {prefetched_tables is not None})"
        )
        if prefetched_tables is not None:
            fresh = prefetched_tables
        else:
            # Live fetch with the user's own credentials. Hand the canonical
            # catalog to the client as `prior_tables` so catalog-crawling
            # sources (Power BI) only introspect datasets not already indexed:
            # the identity-scoped dataset listing alone determines which of the
            # known tables this user can see. Turns the post-sign-in overlay
            # sync from minutes into seconds on large tenants.
            prior_tables = None
            try:
                rows = (await db.execute(
                    select(DataSourceTable)
                    .options(selectinload(DataSourceTable.connection_table))
                    .where(DataSourceTable.datasource_id == data_source.id)
                )).scalars().all()
                # Only this connection's known tables are a valid "already
                # indexed" hint for this connection's crawl.
                _cid = str(connection.id)
                rows = [
                    r for r in rows
                    if getattr(r, "connection_table", None) is None
                    or str(r.connection_table.connection_id) == _cid
                ]
                prior_tables = {
                    r.name: {
                        "columns": r.columns or [],
                        "pks": r.pks or [],
                        "fks": r.fks or [],
                        "metadata_json": r.metadata_json,
                    }
                    for r in rows if r.metadata_json
                } or None
                if connection.type == "powerbi":
                    from app.utils.powerbi_catalog import powerbi_identity, qualified_powerbi_name
                    # A later sign-in must not overwrite a user's freshly read
                    # columns with an older (or broader) service-account schema.
                    own_tables = [
                        t for t in await self.read_user_data_source_schema(db, data_source, user)
                        if t.connection_id == _cid and powerbi_identity(t.metadata_json) is not None
                    ]
                    canonical = {
                        powerbi_identity(entry["metadata_json"]): entry
                        for entry in (prior_tables or {}).values()
                    }
                    own_models = {powerbi_identity(t.metadata_json)[:2] for t in own_tables}
                    prior_tables = {
                        name: entry for name, entry in (prior_tables or {}).items()
                        if (powerbi_identity(entry["metadata_json"]) or ())[:2] not in own_models
                    }
                    for table in own_tables:
                        entry = canonical.get(powerbi_identity(table.metadata_json)) or {}
                        columns = {c["name"]: c for c in entry.get("columns", [])}
                        same_columns = set(columns) == {c.name for c in table.columns}
                        prior_name = table.name
                        if (prior_name in prior_tables and
                            powerbi_identity(prior_tables[prior_name]["metadata_json"]) != powerbi_identity(table.metadata_json)):
                            prior_name = qualified_powerbi_name(prior_name, table.metadata_json)
                        prior_tables[prior_name] = {
                            "columns": [
                                {**columns.get(c.name, {}), "name": c.name, "dtype": c.dtype}
                                for c in table.columns
                            ],
                            "pks": entry.get("pks", []) if same_columns else [],
                            "fks": entry.get("fks", []) if same_columns else [],
                            "metadata_json": table.metadata_json,
                        }
            except Exception:
                prior_tables = None
            client = await self._construct_user_catalog_client(
                db=db, data_source=data_source, connection=connection, user=user
            )
            from app.data_sources.clients.base import _accepts_kwarg
            # Only pass what the client actually accepts, and only when there is
            # something to pass: a bare `aget_schemas(self)` — every stub client
            # in the test suite, and any custom client that overrides the base
            # wrapper — raises TypeError on an unexpected kwarg, which would fail
            # the sync and leave the user's overlay empty. Callers with no
            # callback (every path except the tracked background job) get exactly
            # the call they made before.
            kwargs = {}
            if force_refresh and _accepts_kwarg(client.aget_schemas, "force_refresh"):
                kwargs["force_refresh"] = True
            if prior_tables and _accepts_kwarg(client.aget_schemas, "prior_tables"):
                kwargs["prior_tables"] = prior_tables
            if progress_callback is not None and _accepts_kwarg(
                client.aget_schemas, "progress_callback"
            ):
                kwargs["progress_callback"] = progress_callback
            if unit_sink is not None and _accepts_kwarg(client.aget_schemas, "unit_sink"):
                kwargs["unit_sink"] = unit_sink
            # This session already read the catalog above, so on Postgres it
            # sits idle in a transaction for as long as the crawl takes (a
            # paced Power BI probe can take minutes); keep it alive the way
            # ConnectionService.refresh_schema does. Nothing else uses `db`
            # until the crawl returns.
            from app.services.connection_service import _SessionKeepalive
            keepalive = _SessionKeepalive(db)
            keepalive.start()
            try:
                fresh = await client.aget_schemas(**kwargs)
            finally:
                await keepalive.stop()
            # Record diagnostics first: an incomplete discovery raises below.
            self.last_discovery_diagnostics.extend(
                getattr(client, "discovery_diagnostics", []) or []
            )
            from app.data_sources.clients.discovery import require_complete_discovery
            fresh = require_complete_discovery(client, fresh)
            self._last_overlay_explicit_complete = getattr(fresh, "explicit_complete", False)
        if fresh is None:
            # No snapshot is not an authoritative empty snapshot. A successful
            # empty list must still reconcile and revoke the previous overlay.
            raise ValueError("Schema discovery returned no snapshot")

        if not fresh:
            from app.data_sources.clients.discovery import reject_unconfirmed_empty
            prior_overlay = (await db.execute(
                select(UserOverlayTable.metadata_json).where(
                    UserOverlayTable.data_source_id == str(data_source.id),
                    UserOverlayTable.user_id == str(user.id),
                    UserOverlayTable.connection_id == str(connection.id),
                    UserOverlayTable.is_accessible.is_(True),
                )
            )).scalars().all()
            # Models whose access this run did not settle (throttled, token
            # running out, past the probe cap) keep their rows, so an empty
            # snapshot that leaves any of them in place does not empty the
            # catalog: it is a partial result, not an unconfirmed empty one.
            unprobed_now = getattr(fresh, "unprobed_dataset_ids", None) or frozenset()
            keeps_some = bool(unprobed_now) and any(
                _unprobed_model(meta, unprobed_now) for meta in prior_overlay
            )
            reject_unconfirmed_empty(fresh, has_existing=bool(prior_overlay) and not keeps_some)

        # Normalize
        from app.schemas.datasource_table_schema import normalize_indexed_columns as normalize_columns

        normalized: dict[str, dict] = {}
        for t in fresh:
            if isinstance(t, dict):
                name = t.get("name")
                if not name:
                    continue
                normalized[name] = {
                    "columns": normalize_columns(t.get("columns", [])),
                    "pks": normalize_columns(t.get("pks", [])),
                    "fks": normalize_overlay_fks(t.get("fks", [])),
                    "metadata_json": t.get("metadata_json"),
                }
            else:
                name = getattr(t, "name", None)
                if not name:
                    continue
                normalized[name] = {
                    "columns": normalize_columns(getattr(t, "columns", [])),
                    "pks": normalize_columns(getattr(t, "pks", [])),
                    "fks": normalize_overlay_fks(getattr(t, "fks", [])),
                    "metadata_json": getattr(t, "metadata_json", None),
                }

        # Persist overlays. Models whose access the crawl did not settle
        # (Power BI's probe cap or a throttled probe) keep their rows as they
        # were: not checked is not revoked.
        unprobed = getattr(fresh, "unprobed_dataset_ids", None) or frozenset()
        self._last_overlay_unprobed = unprobed
        if write_state is not None:
            write_state.append(True)
        await self._upsert_user_overlay(
            db=db, data_source=data_source, user=user, normalized=normalized,
            connection=connection, commit=commit, unprobed_dataset_ids=unprobed,
        )

        # Build Table models compatible with prompt formatters
        from app.ai.prompt_formatters import Table, TableColumn, ForeignKey as PromptForeignKey
        tables: list[Table] = []
        for name, payload in normalized.items():
            columns = [TableColumn(name=c["name"], dtype=c.get("dtype")) for c in (payload.get("columns") or [])]
            pks = [TableColumn(name=c["name"], dtype=c.get("dtype")) for c in (payload.get("pks") or [])]
            fks = []
            for fk in (payload.get("fks") or []):
                try:
                    fks.append(
                        PromptForeignKey(
                            column=TableColumn(name=fk["column"]["name"], dtype=fk["column"].get("dtype")),
                            references_name=fk["references_name"],
                            references_column=TableColumn(name=fk["references_column"]["name"], dtype=fk["references_column"].get("dtype")),
                        )
                    )
                except Exception:
                    continue
            tables.append(Table(name=name, columns=columns, pks=pks, fks=fks, metadata_json=payload.get("metadata_json")))

        return tables

    async def _upsert_user_overlay(
        self,
        db: AsyncSession,
        data_source: DataSource,
        user: User,
        normalized: dict[str, dict],
        connection=None,
        commit: bool = True,
        unprobed_dataset_ids=frozenset(),
    ):
        """Upsert per-user table/column overlay based on normalized schema.

        Tables/columns present in `normalized` are marked accessible. Any rows
        that existed before but are no longer returned are marked
        `is_accessible=False, status='revoked'` so consumers (LLM schema context,
        UI) stop surfacing them when the user loses permissions upstream. Rows
        are kept (not hard-deleted) so audit history survives across syncs.

        `connection` is the connection this snapshot came from, and scopes BOTH
        halves of that reconciliation. Without it, syncing one connection
        revoked every other connection's rows for this user — one agent with two
        delegated connections would flip-flop, each sync revoking the other's
        tables — and the rows it wrote could not be attributed to a connection
        at read time.
        """

        conn_id = str(connection.id) if connection is not None else None

        # Load canonical mapping to link if present.
        existing_q = await db.execute(
            select(DataSourceTable)
            .options(selectinload(DataSourceTable.connection_table))
            .where(DataSourceTable.datasource_id == data_source.id)
        )
        existing_canonical = list(existing_q.scalars().all())

        def _canonical_connection_id(row) -> str | None:
            """Which connection a canonical row belongs to, linked or not."""
            ct = getattr(row, "connection_table", None)
            if ct is not None and getattr(ct, "connection_id", None):
                return str(ct.connection_id)
            meta = getattr(row, "metadata_json", None)
            if isinstance(meta, dict) and meta.get("discovered_connection_id"):
                return str(meta["discovered_connection_id"])
            return None

        # Name alone is not an identity on a multi-connection agent: two
        # connections can each have an `orders`. Linking this user's overlay to
        # whichever row happened to sort first pointed their per-user
        # accessibility at ANOTHER connection's table — so the table they can
        # really query disappeared and one they cannot appeared in its place.
        # Prefer this connection's own row, never adopt another connection's,
        # and fall back to an unattributed (legacy) row.
        canonical_by_name: dict = {}
        for row in existing_canonical:
            row_conn = _canonical_connection_id(row)
            if conn_id is not None and row_conn is not None and row_conn != conn_id:
                continue
            prev = canonical_by_name.get(row.name)
            if prev is None or (
                conn_id is not None
                and row_conn == conn_id
                and _canonical_connection_id(prev) is None
            ):
                canonical_by_name[row.name] = row

        from app.utils.powerbi_catalog import powerbi_identity, reconcile_powerbi_names
        _dataset_table_key = powerbi_identity
        normalized = reconcile_powerbi_names(normalized, canonical_by_name)

        # Connection-scoped on the SAME rule as canonical_by_name, and for the
        # same reason: this index is consulted FIRST, so indexing every row here
        # put both connections' overlays on one canonical row whenever the same
        # semantic model was reachable through two delegated connections —
        # undoing the per-connection attribution, activation and filtering the
        # name index had just established.
        canonical_by_dataset_table: dict = {}
        for row in existing_canonical:
            k = _dataset_table_key(getattr(row, "metadata_json", None))
            if k is None:
                continue
            row_conn = _canonical_connection_id(row)
            if conn_id is not None and row_conn is not None and row_conn != conn_id:
                continue
            prev = canonical_by_dataset_table.get(k)
            if prev is None or (
                conn_id is not None
                and row_conn == conn_id
                and _canonical_connection_id(prev) is None
            ):
                canonical_by_dataset_table[k] = row

        # Decide whether this connection's catalog should be UNIONED with the
        # user's own discovery (create canonical rows on demand from the user's
        # sync) rather than intersected with the admin/SP catalog:
        #
        #   - per_user catalogs (OneDrive, personal Drive): there is no admin
        #     sync at all — the canonical rows would never exist otherwise.
        #   - user_required (delegated/OBO) shared catalogs (Power BI, Fabric):
        #     a model the user's own token can see but the service principal
        #     cannot must still be selectable. Without the on-demand row the
        #     overlay link stays NULL and the table is filtered out of the
        #     selector — the reported "missing semantic models" bug.
        #
        # Either way one org-level canonical row per table is created (keyed by
        # dataset/table identity), so usage/instructions aggregate across users;
        # per-user visibility stays enforced by UserOverlayTable.
        union_user_discovery = False
        is_per_user_catalog = False
        try:
            from app.schemas.data_source_registry import get_entry
            # The connection this snapshot came from. Falls back to the first
            # only for legacy single-connection callers that pass none.
            conn = connection or (data_source.connections or [None])[0]
            if conn is not None:
                from app.schemas.data_source_registry import connection_catalog_ownership
                get_entry(conn.type)  # unknown type → fall through to the except
                is_per_user_catalog = connection_catalog_ownership(conn) == "per_user"
                is_delegated = (conn.auth_policy or "system_only") == "user_required"
                union_user_discovery = is_per_user_catalog or is_delegated
        except Exception:
            pass
        if union_user_discovery:
            # per_user catalogs (OneDrive/Drive) auto-activate the user's fetched
            # files, as before. Delegated shared catalogs (Power BI/Fabric) create
            # the row inactive — the user selects it in the wizard, matching how
            # SP-discovered tables start.
            new_row_active = is_per_user_catalog
            for table_name, payload in normalized.items():
                meta = payload.get("metadata_json")
                dt_key = _dataset_table_key(meta)
                # Already have a canonical row for this table (by dataset/table
                # identity first, then by display name)? Reuse it — no dup.
                if dt_key is not None and dt_key in canonical_by_dataset_table:
                    existing_row = canonical_by_dataset_table[dt_key]
                    # A dataset/table rename keeps the same (datasetId, tableName)
                    # identity but a new display name. Refresh the display name so
                    # the selector (which renders DataSourceTable.name) shows the
                    # current name instead of the stale one — but only for
                    # user-discovered (unlinked) rows; an SP-linked row's name is
                    # owned by the service-principal crawl.
                    if (
                        existing_row.connection_table_id is None
                        and table_name
                        and existing_row.name != table_name
                    ):
                        existing_row.name = table_name
                        db.add(existing_row)
                    canonical_by_name.setdefault(table_name, existing_row)
                    continue
                if table_name in canonical_by_name:
                    continue
                # Tag provenance so the SP's background re-index (which prunes by
                # ConnectionTable membership) leaves this unlinked, user-sourced
                # row alone; it survives until no user can access it.
                row_meta = dict(meta) if isinstance(meta, dict) else {}
                row_meta.setdefault("discovered_by", "user")
                if connection is not None:
                    # Which connection contributed this unlinked row. The row has
                    # no ConnectionTable to link to (the service principal cannot
                    # see it), so this tag is the only provenance the read path
                    # has for grouping and scoping it.
                    row_meta.setdefault("discovered_connection_id", str(connection.id))
                row = DataSourceTable(
                    # Client-side id: the overlay rows below reference it, so
                    # generating it here avoids a flush() per contributed table
                    # (a user granted thousands of tables the service account
                    # cannot see would otherwise pay thousands of round trips).
                    id=str(uuid.uuid4()),
                    datasource_id=str(data_source.id),
                    name=table_name,
                    columns=payload.get("columns") or [],
                    pks=payload.get("pks") or [],
                    fks=payload.get("fks") or [],
                    metadata_json=row_meta,
                    is_active=new_row_active,
                )
                db.add(row)
                canonical_by_name[table_name] = row
                if dt_key is not None:
                    canonical_by_dataset_table[dt_key] = row

        # Load all prior overlay rows for (data_source, user). We need them both to
        # update matches AND to detect tables that disappeared from the latest sync.
        all_prior_q = await db.execute(
            select(UserOverlayTable).where(
                UserOverlayTable.data_source_id == data_source.id,
                UserOverlayTable.user_id == user.id,
                UserOverlayTable.deleted_at.is_(None),
            )
        )
        # Scope the reconciliation to THIS connection. Rows belonging to the
        # agent's other connections are not part of this snapshot and must not
        # be revoked by it. NULL connection_id rows predate connection-aware
        # overlays (or point at a canonical row the service principal never
        # linked, so the migration could not backfill them); the first
        # connection to sync adopts them by stamping its own id, which heals
        # them permanently.
        prior_by_name = {}
        for row in all_prior_q.scalars().all():
            row_conn = str(row.connection_id) if row.connection_id else None
            if conn_id is not None and row_conn is not None and row_conn != conn_id:
                continue
            prior_by_name[row.table_name] = row
            if conn_id is not None and row_conn is None:
                row.connection_id = conn_id
                db.add(row)
        prior_by_identity = {
            _dataset_table_key(row.metadata_json): row for row in prior_by_name.values()
            if _dataset_table_key(row.metadata_json) is not None
        }
        new_table_names = set(normalized.keys())

        # Batch-load every prior column overlay in ONE pass instead of querying
        # per table inside the loop. On a 5k-table warehouse that per-table query
        # was ~2 000 of the ~2 060 statements this sync issued (measured: 1.33s of
        # 1.6s in-SQL). Chunked to stay under driver bind-parameter limits.
        cols_by_table: dict[str, dict[str, UserOverlayColumn]] = {}
        prior_ids = [str(r.id) for r in prior_by_name.values()]
        for i in range(0, len(prior_ids), 500):
            chunk = prior_ids[i:i + 500]
            chunk_q = await db.execute(
                select(UserOverlayColumn).where(
                    UserOverlayColumn.user_data_source_table_id.in_(chunk)
                )
            )
            for c in chunk_q.scalars().all():
                cols_by_table.setdefault(str(c.user_data_source_table_id), {})[c.column_name] = c

        # Two passes: every overlay TABLE row first, then the column rows that
        # reference them. The column rows carry the parent id as a plain FK
        # column (there is no `relationship()` between the two mappers), so the
        # unit of work has no dependency edge to order the two INSERT batches —
        # it falls back to sorting mappers by name, and
        # "UserDataSourceColumn" sorts before "UserDataSourceTable". On Postgres
        # that emitted the children first and the commit died with
        # `user_data_source_columns_user_data_source_table_id_fkey` violated
        # (SQLite doesn't enforce FKs by default, so it only ever failed on PG).
        # One flush between the passes fixes the order without giving back the
        # per-table round trips this loop was rewritten to avoid.
        rows_by_name: dict[str, UserOverlayTable] = {}
        for table_name, payload in normalized.items():
            identity = _dataset_table_key(payload.get("metadata_json"))
            t_row = prior_by_identity.get(identity) if identity is not None else prior_by_name.get(table_name)
            if t_row is not None and t_row.table_name != table_name:
                # Rename in place so selections and per-column state survive.
                prior_by_name.pop(t_row.table_name, None)
                t_row.table_name = table_name
                prior_by_name[table_name] = t_row
            if t_row is None:
                conflicting = prior_by_name.get(table_name)
                if conflicting is not None:
                    historical_name = f"{table_name} [revoked {conflicting.id}]"
                    conflicting.table_name = historical_name
                    prior_by_name[historical_name] = prior_by_name.pop(table_name)
                    await db.flush()
                t_row = UserOverlayTable(
                    # Assign the id up front: the column rows below need it as an
                    # FK, and generating it here removes a per-table `flush()`
                    # round trip (thousands of them on a large catalog).
                    id=str(uuid.uuid4()),
                    data_source_id=str(data_source.id),
                    user_id=str(user.id),
                    connection_id=conn_id,
                    table_name=table_name,
                    data_source_table_id=str(canonical_by_name.get(table_name).id) if canonical_by_name.get(table_name) else None,
                    is_accessible=True,
                    status="accessible",
                    metadata_json=payload.get("metadata_json"),
                )
                db.add(t_row)
            else:
                t_row.metadata_json = payload.get("metadata_json")
                # (Re)link to the CURRENT canonical row for this name. Repairing a
                # STALE link matters as much as filling a missing one: when a
                # canonical DataSourceTable is dropped and later recreated (e.g. a
                # catalog prune followed by a re-index), the overlay keeps pointing
                # at the old id. Reads that scope by
                # `DataSourceTable.id IN (overlay ids)` then silently hide a table
                # the user can actually query, and re-syncing never healed it
                # because the link was non-NULL. Match on identity, not on
                # NULL-ness.
                canonical_row = canonical_by_name.get(table_name)
                if canonical_row is not None and str(t_row.data_source_table_id or "") != str(canonical_row.id):
                    t_row.data_source_table_id = str(canonical_row.id)
                # Re-grant access if this table had been marked revoked on a prior sync
                if not t_row.is_accessible or t_row.status != "accessible":
                    t_row.is_accessible = True
                    t_row.status = "accessible"
                db.add(t_row)
            rows_by_name[table_name] = t_row

        # Parents on disk before any child INSERT is emitted. This also lands the
        # user-discovered canonical `DataSourceTable` rows created above, which
        # the overlay's `data_source_table_id` points at.
        await db.flush()

        for table_name, payload in normalized.items():
            t_row = rows_by_name[table_name]
            # Upsert column overlays for this table (from the batch-loaded map;
            # a freshly created table has none).
            existing_cols = cols_by_table.get(str(t_row.id), {})
            new_col_names = set()
            for col in (payload.get("columns") or []):
                col_name = col.get("name")
                if not col_name:
                    continue
                new_col_names.add(col_name)
                c_row = existing_cols.get(col_name)
                if c_row is None:
                    c_row = UserOverlayColumn(
                        user_data_source_table_id=str(t_row.id),
                        column_name=col_name,
                        is_accessible=True,
                        is_masked=False,
                        data_type=col.get("dtype"),
                    )
                else:
                    c_row.data_type = col.get("dtype")
                    # Re-grant if previously revoked
                    if not c_row.is_accessible:
                        c_row.is_accessible = True
                db.add(c_row)
            # Revoke columns no longer returned for this table
            for existing_name, c_row in existing_cols.items():
                if existing_name not in new_col_names and c_row.is_accessible:
                    c_row.is_accessible = False
                    db.add(c_row)

        # Revoke tables that existed before but are no longer returned. The user
        # has lost access upstream (e.g., SQL GRANT revoked, PowerBI dataset
        # permission removed) and should stop seeing them in LLM context / UI.
        for existing_name, t_row in prior_by_name.items():
            if existing_name in new_table_names:
                continue
            if unprobed_dataset_ids and _unprobed_model(t_row.metadata_json, unprobed_dataset_ids):
                continue  # access not settled this run: keep what was recorded
            if not t_row.is_accessible and t_row.status == "revoked":
                continue  # already revoked, no change
            t_row.is_accessible = False
            t_row.status = "revoked"
            db.add(t_row)
            # Cascade to columns so both layers reflect the revocation (served
            # from the same batch-loaded map — no per-table query).
            for c in cols_by_table.get(str(t_row.id), {}).values():
                if c.is_accessible:
                    c.is_accessible = False
                    db.add(c)

        if commit:
            await db.commit()
        else:
            await db.flush()
    
    async def update_table_status_in_schema(self, db: AsyncSession, data_source_id: str, tables: list[DataSourceTableSchema], organization: Organization):
        data_source = await self.get_data_source(db=db, data_source_id=data_source_id, organization=organization)
        if not data_source:
            raise HTTPException(status_code=404, detail="Data source not found")
        
        for table in tables:
            table_object = await db.execute(select(DataSourceTable).filter(DataSourceTable.datasource_id == data_source_id, DataSourceTable.name == table.name))
            table_object = table_object.scalar_one_or_none()
            if table_object:
                table_object.is_active = table.is_active
                await db.commit()
                await db.refresh(table_object)
        
        return data_source
    
    # How many of an agent's active tables the LLM context can actually carry.
    # Mirrors agent_v2.INDEX_LIMIT: beyond this the schema context lists a
    # round-robin sample across connections rather than every table. Every
    # connection stays named in the <connections> roster and remains reachable
    # with describe_tables, so nothing disappears — but the agent no longer has
    # every table name in front of it.
    #
    # This replaces a `MAX_ACTIVE_TABLES = 500` that was declared here and
    # referenced nowhere: it read like an enforced cap on activation and was
    # not one. Activation is deliberately NOT capped — "Select all" means what
    # it says, and silently activating 500 of 5,000 would be worse than
    # activating them all — so this is a threshold to report, not to enforce.
    CONTEXT_TABLE_SOFT_LIMIT = 1000
    
    # Onboarding: auto-select a focused set of tables
    ONBOARDING_MAX_TABLES = 0

    async def save_or_update_tables(self, db: AsyncSession, data_source: DataSource, organization: Organization = None, should_set_active: bool = True, current_user: User | None = None, force_all_active: bool = False):
        """Diff-based upsert of datasource tables.
        - Insert new tables
        - Update changed tables
        - Deactivate missing tables (keep history)
        - If should_set_active and > ONBOARDING_MAX_TABLES, auto-select top tables via SQL
        - If force_all_active=True, bypass smart selection and activate all tables (for demos)
        """
        from sqlalchemy import update
        import json as json_module
        
        try:
            fresh_tables = await self.get_data_source_fresh_schema(db=db, data_source_id=data_source.id, organization=organization, current_user=current_user)
            if not fresh_tables:
                return

            # Map incoming by name
            from app.schemas.datasource_table_schema import normalize_indexed_columns as normalize_columns

            incoming = {}
            for t in fresh_tables:
                if isinstance(t, dict):
                    name = t.get("name")
                    if not name:
                        continue
                    incoming[name] = {
                        "columns": normalize_columns(t.get("columns", [])),
                        "pks": normalize_columns(t.get("pks", [])),
                        "fks": t.get("fks", []),
                        "metadata_json": t.get("metadata_json")
                    }
                else:
                    name = getattr(t, "name", None)
                    if not name:
                        continue
                    incoming[name] = {
                        "columns": normalize_columns(getattr(t, "columns", [])),
                        "pks": normalize_columns(getattr(t, "pks", [])),
                        "fks": getattr(t, "fks", []) or [],
                        "metadata_json": getattr(t, "metadata_json", None)
                    }

            total_tables = len(incoming)
            # Skip smart selection if force_all_active (e.g., demo data sources)
            needs_smart_selection = should_set_active and total_tables > self.ONBOARDING_MAX_TABLES and not force_all_active

            # Load existing table names only (not full objects for efficiency)
            existing_q = await db.execute(
                select(DataSourceTable.id, DataSourceTable.name)
                .where(DataSourceTable.datasource_id == data_source.id)
            )
            existing_names = {row.name: row.id for row in existing_q.fetchall()}

            # Prepare bulk insert for new tables
            new_tables = []
            for name, payload in incoming.items():
                if name not in existing_names:
                    new_tables.append({
                        "name": name,
                        "columns": json_module.dumps(payload["columns"]),
                        "pks": json_module.dumps(payload["pks"]),
                        "fks": json_module.dumps(payload["fks"]),
                        "datasource_id": str(data_source.id),
                        "is_active": False if needs_smart_selection else bool(should_set_active),
                        "metadata_json": json_module.dumps(payload.get("metadata_json")) if payload.get("metadata_json") else None,
                        "no_rows": 0,
                    })

            # Bulk insert new tables using ORM (database-agnostic)
            if new_tables:
                for table_data in new_tables:
                    db.add(DataSourceTable(
                        name=table_data["name"],
                        columns=json_module.loads(table_data["columns"]),
                        pks=json_module.loads(table_data["pks"]),
                        fks=json_module.loads(table_data["fks"]),
                        datasource_id=table_data["datasource_id"],  # Already a string
                        is_active=table_data["is_active"],
                        metadata_json=json_module.loads(table_data["metadata_json"]) if table_data["metadata_json"] else None,
                        no_rows=table_data["no_rows"],
                    ))
                await db.commit()

            # Update existing tables with new column data
            for name, payload in incoming.items():
                if name in existing_names:
                    table_id = existing_names[name]
                    await db.execute(
                        update(DataSourceTable)
                        .where(DataSourceTable.id == table_id)
                        .values(
                            columns=payload["columns"],
                            pks=payload["pks"],
                            fks=payload["fks"],
                            metadata_json=payload.get("metadata_json"),
                        )
                    )
            
            # Deactivate tables that no longer exist in fresh schema
            missing_tables = set(existing_names.keys()) - set(incoming.keys())
            if missing_tables:
                for table_name in missing_tables:
                    table_id = existing_names[table_name]
                    await db.execute(
                        update(DataSourceTable)
                        .where(DataSourceTable.id == table_id)
                        .values(is_active=False)
                    )
            
            await db.commit()

            # If smart selection needed, use SQL to select top tables (onboarding limit)
            if needs_smart_selection:
                await self._select_active_tables_sql(db, str(data_source.id), self.ONBOARDING_MAX_TABLES)

        except Exception as e:
            logger.info(f"Error saving tables: {e}")
            raise HTTPException(status_code=500, detail=f"Failed to save database tables: {redact_error(e)}")

        # Return full schema including inactive for downstream context
        schemas = await data_source.get_schemas(db=db, include_inactive=True)
        return schemas

    async def _select_active_tables_sql(self, db: AsyncSession, datasource_id: str, max_active: int, *, commit: bool = True):
        """
        Select top tables based on:
        1. Schema distribution (spread across schemas proportionally)
        2. Column count (tables with more columns ranked higher)
        
        Uses efficient SQL with dialect-specific functions for PostgreSQL/SQLite.
        """
        from sqlalchemy import text
        
        # Detect database dialect
        bind = db.get_bind()
        dialect_name = bind.dialect.name if bind else "sqlite"
        is_postgres = dialect_name == "postgresql"
        
        # First, deactivate all tables for this datasource
        await db.execute(
            text("UPDATE datasource_tables SET is_active = :false_val WHERE datasource_id = :ds_id"),
            {"ds_id": datasource_id, "false_val": False}
        )
        
        # Build dialect-specific SQL for table selection
        if is_postgres:
            # PostgreSQL syntax
            json_schema_extract = "COALESCE(metadata_json->>'schema', CASE WHEN position('.' in name) > 0 THEN split_part(name, '.', 1) ELSE '__default__' END)"
            json_array_len = "COALESCE(jsonb_array_length(columns::jsonb), 0)"
            greatest_expr = "GREATEST(1, CAST(ROUND(1.0 * table_count / total_tables * :max_active) AS INTEGER))"
        else:
            # SQLite syntax (no GREATEST function, use MAX or CASE)
            json_schema_extract = "COALESCE(json_extract(metadata_json, '$.schema'), CASE WHEN instr(name, '.') > 0 THEN substr(name, 1, instr(name, '.') - 1) ELSE '__default__' END)"
            json_array_len = "COALESCE(json_array_length(columns), 0)"
            greatest_expr = "MAX(1, CAST(ROUND(1.0 * table_count / total_tables * :max_active) AS INTEGER))"
        
        # SQL to select top tables with proportional schema distribution
        # Uses window functions (standard SQL) to rank tables within each schema
        select_sql = text(f"""
            WITH table_stats AS (
                SELECT 
                    id,
                    name,
                    {json_schema_extract} as schema_name,
                    {json_array_len} as col_count
                FROM datasource_tables
                WHERE datasource_id = :ds_id
            ),
            schema_counts AS (
                SELECT 
                    schema_name,
                    COUNT(*) as table_count,
                    SUM(COUNT(*)) OVER () as total_tables
                FROM table_stats
                GROUP BY schema_name
            ),
            schema_allocations AS (
                SELECT 
                    schema_name,
                    -- Proportional allocation with minimum of 1
                    {greatest_expr} as allocation
                FROM schema_counts
            ),
            ranked_tables AS (
                SELECT 
                    t.id,
                    t.name,
                    t.schema_name,
                    t.col_count,
                    ROW_NUMBER() OVER (PARTITION BY t.schema_name ORDER BY t.col_count DESC, t.name) as rank_in_schema,
                    a.allocation
                FROM table_stats t
                JOIN schema_allocations a ON t.schema_name = a.schema_name
            ),
            selected_by_schema AS (
                SELECT id, col_count, rank_in_schema
                FROM ranked_tables
                WHERE rank_in_schema <= allocation
            )
            SELECT id FROM selected_by_schema
            ORDER BY col_count DESC
            LIMIT :max_active
        """)
        
        result = await db.execute(select_sql, {"ds_id": datasource_id, "max_active": max_active})
        selected_ids = [row[0] for row in result.fetchall()]
        
        # Activate selected tables
        if selected_ids:
            # Build placeholders for IN clause
            placeholders = ", ".join([f":id{i}" for i in range(len(selected_ids))])
            params = {f"id{i}": id_val for i, id_val in enumerate(selected_ids)}
            params["ds_id"] = datasource_id
            params["true_val"] = True
            
            await db.execute(
                text(f"UPDATE datasource_tables SET is_active = :true_val WHERE datasource_id = :ds_id AND id IN ({placeholders})"),
                params
            )
        
        if commit:
            await db.commit()
        else:
            await db.flush()
        
    
    #: How many of an agent's connections a single Reload crawls at once.
    #: The crawl is network-bound, so refreshing them one after another made an
    #: agent-level Reload scale linearly with connection count — 5m17s for a
    #: 100-connection agent, with no progress shown anywhere.
    #: Override with BOW_RELOAD_CONCURRENCY.
    _RELOAD_CONCURRENCY = max(1, int(os.environ.get("BOW_RELOAD_CONCURRENCY", "4")))

    async def _refresh_shared_connections(
        self, shared_conns, current_user: User, caller_id: "str | None",
    ) -> dict:
        """Refresh each shared connection's catalog, a few at a time.

        Every task gets its OWN session and its OWN ConnectionService: a single
        AsyncSession is not safe for concurrent use, and the post-refresh stash
        (`last_refresh_fresh_tables` / `last_refresh_identity_user_id`) is
        instance state that concurrent runs would otherwise overwrite for each
        other. The tasks touch disjoint rows — one connection each — and this
        mirrors what the background indexer already does per job.

        Returns the per-connection prefetch map the overlay sync reuses, so a
        Reload still crawls each source only once.
        """
        from app.dependencies import async_session_maker
        from app.models.connection import Connection
        from app.services.connection_service import ConnectionService
        from app.services.connection_indexing_service import ConnectionIndexingService

        prefetched_by_conn: dict = {}
        sem = asyncio.Semaphore(self._RELOAD_CONCURRENCY)
        timeouts: list = []
        # Connections whose refresh_schema already synced every linked agent.
        self._published_conn_ids = set()

        async def _one(conn_id: str, auth_policy: str) -> None:
            async with sem:
                async with async_session_maker() as conn_db:
                    conn = await conn_db.get(Connection, conn_id)
                    if conn is None:
                        return
                    user_in_session = (
                        await conn_db.get(User, str(current_user.id))
                        if current_user is not None else None
                    )
                    # Wait for any active indexing run before refreshing.
                    try:
                        await ConnectionIndexingService().wait_for_active(conn_db, conn_id)
                    except TimeoutError as exc:
                        timeouts.append(str(exc))
                        return
                    logger.info(
                        f"refresh_data_source_schema: refresh_schema for connection {conn_id} "
                        f"(auth_policy={auth_policy})"
                    )
                    svc = ConnectionService()
                    # Explicit Reload must pick up column-level changes.
                    await svc.refresh_schema(
                        db=conn_db, connection=conn, current_user=user_in_session,
                        introspection="full",
                    )
                    await conn_db.commit()
                    if getattr(svc, "_catalog_discovery_complete", False):
                        self._published_conn_ids.add(conn_id)
                    fetched = getattr(svc, "last_refresh_fresh_tables", None)
                    fetched_as = getattr(svc, "last_refresh_identity_user_id", None)
                    if fetched is not None and fetched_as is not None and fetched_as == caller_id:
                        prefetched_by_conn[conn_id] = fetched

        results = await asyncio.gather(
            *(_one(str(c.id), getattr(c, "auth_policy", None)) for c in shared_conns),
            return_exceptions=True,
        )
        if timeouts:
            raise HTTPException(status_code=504, detail=timeouts[0])
        for r in results:
            if isinstance(r, BaseException):
                # One unreachable connection must not sink the whole Reload —
                # the others' catalogs are still worth returning.
                logger.warning(f"refresh_data_source_schema: connection refresh failed: {r}")
        return prefetched_by_conn

    async def refresh_data_source_schema(self, db: AsyncSession, data_source_id: str, organization: Organization, current_user: User):
        # Get the DataSource model instance with connections eagerly loaded
        result = await db.execute(
            select(DataSource)
            .options(selectinload(DataSource.connections))
            .filter(DataSource.id == data_source_id, DataSource.organization_id == organization.id)
        )
        data_source = result.scalar_one_or_none()

        if not data_source:
            raise HTTPException(status_code=404, detail="Data source not found")

        # First, refresh ConnectionTable from the database (for all linked connections).
        # If a background indexing job is currently in flight for any connection,
        # await it first — both to avoid duplicate work and to ensure deterministic
        # state for the synchronous sync that follows.
        if data_source.connections:
            from app.services.connection_service import ConnectionService
            from app.schemas.data_source_registry import get_entry
            connection_service = ConnectionService()
            logger.info(f"refresh_data_source_schema: Found {len(data_source.connections)} connections for data_source {data_source_id}")

            # Classify by catalog ownership, NOT by auth_policy. Any SHARED catalog
            # — system_only AND user_required (e.g. Fabric) — has an admin/system
            # catalog that should be refreshed via the connection's creds and synced
            # into DataSourceTable LINKED to ConnectionTable. Routing user_required
            # through this path (instead of the old save_or_update_tables fallback)
            # keeps exactly one canonical row per table and never creates name-keyed
            # orphans. Per-user catalogs (OneDrive, personal Drive) have no shared
            # catalog and are fetched per user below.
            # Tool providers (MCP / Custom API) carry no schema at all — their
            # catalog is a tool list, discovered by refresh_tools. Routing them
            # through refresh_schema below reached `McpClient.aget_schemas`,
            # which does not exist, so an agent-level Reload raised
            # AttributeError and the user's only recovery action did nothing.
            from app.schemas.data_source_registry import tool_provider_types
            _tool_types = tool_provider_types()

            shared_conns, per_user_conns, tool_conns = [], [], []
            for conn in (data_source.connections or []):
                if conn.type in _tool_types:
                    tool_conns.append(conn)
                    continue
                ownership = "shared"
                try:
                    from app.schemas.data_source_registry import connection_catalog_ownership
                    get_entry(conn.type)  # unknown type → "shared" via the except
                    ownership = connection_catalog_ownership(conn)
                except Exception:
                    ownership = "shared"
                (per_user_conns if ownership == "per_user" else shared_conns).append(conn)

            # Discover with the CALLER's credentials: for a per-user OAuth
            # connector that is the only identity that has a token at all.
            for conn in tool_conns:
                try:
                    await connection_service.refresh_tools(
                        db=db, connection=conn, current_user=current_user
                    )
                except Exception as e:
                    logger.warning(
                        f"refresh_data_source_schema: tool refresh failed for connection {conn.id}: {e}"
                    )

            # Tool-only agent: there is no schema to return, and no legacy
            # fallback to fall through to (save_or_update_tables would land back
            # on the same missing aget_schemas).
            if tool_conns and not shared_conns and not per_user_conns:
                return []

            if shared_conns:
                # When every shared connection's refresh below runs with the
                # CALLER's own credentials, the fetched catalog is exactly what
                # the per-user overlay sync would re-fetch — collect it so the
                # overlay refresh can reuse it instead of crawling the source a
                # second time in the same request (on Power BI/Fabric OBO each
                # crawl is a full tenant walk; the duplicate doubled Reload time).
                caller_id = str(current_user.id) if current_user is not None else None
                # Keyed BY CONNECTION. Merging every connection's crawl into one
                # list threw away the only thing that made it reusable — which
                # connection each table came from — so it could not be handed to
                # a per-connection overlay sync without cross-contaminating them.
                # Each connection is crawled in its own session, so THIS
                # session waits idle inside its transaction for the whole
                # crawl. On Postgres the server drops such a session after its
                # idle-in-transaction limit (5 minutes), which failed a Reload
                # of any source that takes longer to crawl. Keep it alive.
                from app.services.connection_service import _SessionKeepalive
                keepalive = _SessionKeepalive(db)
                keepalive.start()
                try:
                    prefetched_by_conn: dict[str, list] = await self._refresh_shared_connections(
                        shared_conns, current_user=current_user, caller_id=caller_id,
                    )
                finally:
                    await keepalive.stop()

                prefetched = prefetched_by_conn or None

                # Sync ConnectionTable -> DataSourceTable (linked). Reconciles/heals
                # any legacy unlinked orphan rows; keep existing is_active state.
                # refresh_schema already synced this agent for connections it
                # published; only sync the rest (failed or skipped refreshes).
                for conn in shared_conns:
                    if str(conn.id) in self._published_conn_ids:
                        continue
                    await self.sync_domain_tables_from_connection(
                        db, data_source, conn, max_auto_select=None
                    )
                if not per_user_conns:
                    return await self._reloaded_schema_for(
                        db, data_source, organization, current_user, prefetched
                    )

            # Per-user catalogs (and mixed agents, whose shared side refreshed
            # above): one merged, identity-scoped answer either way.
            if per_user_conns or shared_conns:
                return await self._reloaded_schema_for(
                    db, data_source, organization, current_user,
                    prefetched if shared_conns else None,
                )

        # No connection at all: nothing to refresh. (The legacy direct fetch
        # below needs a connection and failed with a 500 here.)
        if not data_source.connections:
            return []

        # Legacy direct fetch (nothing to link against).
        schemas = await self.save_or_update_tables(db=db, data_source=data_source, organization=organization, should_set_active=False, current_user=current_user)
        return schemas or []

    async def _reloaded_schema_for(
        self,
        db: AsyncSession,
        data_source: DataSource,
        organization: Organization,
        current_user: User,
        prefetched_tables=None,
    ):
        """The answer a Reload returns: every connection this caller may see.

        Warms the caller's per-user overlay for the delegated / per-user
        connections (without this, a caller running on their own token saw ZERO
        tables straight after a reload and only recovered when some unrelated
        path lazily warmed the overlay), then returns ONE merged catalog —
        overlay tables for delegated connections, canonical tables for the open
        ones.

        Returning just one of those two is what made a multi-connection agent
        come back from a Reload looking single-connection.
        """
        from app.services.access_errors import CredentialsRequiredError

        per_user_connections = self._per_user_catalog_connections(data_source)
        if current_user is not None and per_user_connections:
            try:
                await self.get_user_data_source_schema(
                    db=db, data_source=data_source, user=current_user,
                    prefetched_tables=prefetched_tables,
                    force_refresh=True,
                )
            except HTTPException as e:
                # A tokenless caller can still use the system catalog, and so can a
                # refused caller who may see a connection that takes no login: it has
                # nothing to connect, whatever the agent's other connections need.
                # Other discovery/publication failures must propagate, not look
                # successful.
                if not isinstance(e, CredentialsRequiredError) and not (
                    e.status_code == 403
                    and await self._caller_sees_a_no_login_connection(
                        db, data_source, current_user, per_user_connections
                    )
                ):
                    raise
                # Degrading here is deliberate (a live fetch against the user's
                # token can fail for reasons we can't fix), but stay loud: a
                # swallowed error reads downstream as an empty overlay, which is
                # indistinguishable from "user sees nothing".
                logger.warning(
                    "Per-user overlay refresh failed for data source %s / user %s",
                    data_source.id, getattr(current_user, "id", None), exc_info=True,
                )

        return await self.get_data_source_schema(
            db=db,
            data_source_id=str(data_source.id),
            include_inactive=True,
            organization=organization,
            current_user=current_user,
        )

    async def _caller_sees_a_no_login_connection(
        self, db: AsyncSession, data_source: DataSource, current_user: User, connections: list,
    ) -> bool:
        """True if one of `connections` takes no login and this caller's catalog includes it.

        Only decides whether a refusal stands: no credential is resolved here. A
        member the classifier denies gets nothing from the connection, so for
        them the refusal is the honest answer rather than an empty success.
        """
        from app.services.connection_identity import takes_no_login

        open_ids, overlay_ids, _ = await self.classify_connection_access(db, data_source, current_user)
        visible_ids = {*open_ids, *overlay_ids}
        return any(str(c.id) in visible_ids and takes_no_login(c) for c in connections)

    async def get_metadata_resources(self, db: AsyncSession, data_source_id: str, organization: Organization, current_user: User = None):
        result = await db.execute(select(DataSource).filter(DataSource.id == data_source_id, DataSource.organization_id == organization.id))
        data_source = result.scalar_one_or_none()
        if not data_source:
            raise HTTPException(status_code=404, detail="Data source not found")
        metadata_indexing_job = await db.execute(
            select(MetadataIndexingJob)
            .filter(
                MetadataIndexingJob.data_source_id == data_source_id,
                MetadataIndexingJob.status == IndexingJobStatus.COMPLETED.value,
                MetadataIndexingJob.is_active == True
            )
            .order_by(MetadataIndexingJob.created_at.desc())
            .limit(1)
        )
        metadata_indexing_job = metadata_indexing_job.scalar_one_or_none()
        
        if not metadata_indexing_job:
            raise HTTPException(status_code=404, detail="Metadata indexing job not found")
        
        resources = await db.execute(select(MetadataResource).filter(MetadataResource.data_source_id == data_source_id))
        resources = resources.scalars().all()
        
        # Import the schema
        from app.schemas.metadata_indexing_job_schema import MetadataIndexingJobSchema, JobStatus
        
        # Create a dict with all the job attributes
        job_data = {
            "id": metadata_indexing_job.id,
            "name": f"Indexing job for {data_source.name}",
            "description": f"Metadata indexing job for data source {data_source.name}",
            "job_type": "dbt",
            "status": JobStatus(metadata_indexing_job.status),
            "error_message": metadata_indexing_job.error_message,
            "resources_processed": metadata_indexing_job.processed_resources or 0,
            "resources_failed": 0,
            "started_at": metadata_indexing_job.started_at,
            "completed_at": metadata_indexing_job.completed_at,
            "data_source_id": metadata_indexing_job.data_source_id,
            "created_at": metadata_indexing_job.created_at,
            "updated_at": metadata_indexing_job.updated_at,
            "resources": [MetadataResourceSchema.from_orm(resource) for resource in resources],
            "config": {}
        }
        
        return MetadataIndexingJobSchema(**job_data)
    
    async def update_resources_status(self, db: AsyncSession, data_source_id: str, resources: list, organization: Organization, current_user: User = None):
        """Update the active status of DBT resources for a data source"""
        result = await db.execute(select(DataSource).filter(DataSource.id == data_source_id, DataSource.organization_id == organization.id))
        data_source = result.scalar_one_or_none()
        
        if not data_source:
            raise HTTPException(status_code=404, detail="Data source not found")
        
        for resource in resources:
            resource_object = await db.execute(
                select(MetadataResource).filter(
                    MetadataResource.id == resource.get('id'),
                    MetadataResource.data_source_id == data_source_id
                )
            )
            resource_object = resource_object.scalar_one_or_none()
            
            if resource_object:
                resource_object.is_active = resource.get('is_active', True)
                await db.commit()
                await db.refresh(resource_object)
        
        # Return updated resources
        resources = await db.execute(select(MetadataResource).filter(MetadataResource.data_source_id == data_source_id))
        resources = resources.scalars().all()

        # Get the metadata indexing job

        metadata_indexing_job = await self.get_metadata_resources(db=db, data_source_id=data_source_id, organization=organization, current_user=current_user)

        return metadata_indexing_job

    async def add_data_source_member(self, db: AsyncSession, data_source_id: str, member: DataSourceMembershipCreate, organization: Organization, current_user: User):
        """Add a user to data source membership.
        Writes to both DataSourceMembership (legacy) and ResourceGrant (RBAC).
        """
        # Get data source to verify it exists
        await self.get_data_source(db, data_source_id, organization)

        # The principal must belong to this organization.
        from app.services.rbac_service import assert_principal_in_org
        await assert_principal_in_org(db, str(organization.id), member.principal_type, member.principal_id)

        # Check if membership already exists (legacy table)
        existing = await db.execute(
            select(DataSourceMembership).filter(
                DataSourceMembership.data_source_id == data_source_id,
                DataSourceMembership.principal_type == member.principal_type,
                DataSourceMembership.principal_id == member.principal_id
            )
        )
        if existing.scalar_one_or_none():
            raise HTTPException(status_code=400, detail="User is already a member")

        # Create legacy membership
        membership = DataSourceMembership(
            data_source_id=data_source_id,
            principal_type=member.principal_type,
            principal_id=member.principal_id,
            config=member.config
        )
        db.add(membership)

        # Also create resource_grant (RBAC path)
        try:
            from app.models.resource_grant import ResourceGrant
            existing_grant = await db.execute(
                select(ResourceGrant).where(
                    ResourceGrant.resource_type == "data_source",
                    ResourceGrant.resource_id == data_source_id,
                    ResourceGrant.principal_type == member.principal_type,
                    ResourceGrant.principal_id == member.principal_id,
                    ResourceGrant.deleted_at.is_(None),
                )
            )
            if not existing_grant.scalar_one_or_none():
                grant = ResourceGrant(
                    organization_id=str(organization.id),
                    resource_type="data_source",
                    resource_id=data_source_id,
                    principal_type=member.principal_type,
                    principal_id=member.principal_id,
                    permissions=[],
                )
                db.add(grant)
        except Exception:
            pass  # Don't break if resource_grants table doesn't exist yet

        await db.commit()
        await db.refresh(membership)

        # Notify the newly added user (delayed; only if SMTP is configured).
        if member.principal_type == PRINCIPAL_TYPE_USER:
            try:
                from app.services.data_source_member_email import schedule_member_added_email
                schedule_member_added_email(
                    data_source_id=str(data_source_id),
                    user_id=str(member.principal_id),
                    added_by_user_id=str(current_user.id),
                    organization_id=str(organization.id),
                )
            except Exception as e:
                logger.warning("Could not schedule member-added email: %s", e)

        return DataSourceMembershipSchema.from_orm(membership)

    async def remove_data_source_member(
        self,
        db: AsyncSession,
        data_source_id: str,
        principal_id: str,
        organization: Organization,
        current_user: User,
        principal_type: str = PRINCIPAL_TYPE_USER,
    ):
        """Remove a member (user, group or role) from a data source.

        Deletes the RBAC ResourceGrant (what the members list is built from) and
        the legacy DataSourceMembership row, matched on the full
        (principal_type, principal_id) key. Either may exist without the other:
        role grants and grants written via /resource-grants or agent YAML have
        no legacy row, and roles have no legacy representation at all. 404 only
        when neither exists.
        """
        from app.models.resource_grant import ResourceGrant

        await self.get_data_source(db, data_source_id, organization)

        grants = (await db.execute(
            select(ResourceGrant).where(
                ResourceGrant.organization_id == str(organization.id),
                ResourceGrant.resource_type == "data_source",
                ResourceGrant.resource_id == data_source_id,
                ResourceGrant.principal_type == principal_type,
                ResourceGrant.principal_id == principal_id,
                ResourceGrant.deleted_at.is_(None),
            )
        )).scalars().all()
        memberships = (await db.execute(
            select(DataSourceMembership).filter(
                DataSourceMembership.data_source_id == data_source_id,
                DataSourceMembership.principal_type == principal_type,
                DataSourceMembership.principal_id == principal_id,
            )
        )).scalars().all()

        if not grants and not memberships:
            raise HTTPException(status_code=404, detail="Membership not found")

        for row in (*grants, *memberships):
            await db.delete(row)
        await db.commit()
        return {"message": "Member removed successfully"}

    async def get_data_source_members(self, db: AsyncSession, data_source_id: str, organization: Organization, current_user: User):
        """Get all members of a data source.
        Reads from resource_grants (RBAC) with fallback to DataSourceMembership (legacy).
        """
        # Get data source to verify it exists
        await self.get_data_source(db, data_source_id, organization, current_user)

        # Try RBAC path first (resource_grants)
        try:
            from app.models.resource_grant import ResourceGrant
            result = await db.execute(
                select(ResourceGrant).where(
                    ResourceGrant.resource_type == "data_source",
                    ResourceGrant.resource_id == data_source_id,
                    ResourceGrant.organization_id == str(organization.id),
                    ResourceGrant.deleted_at.is_(None),
                )
            )
            grants = result.scalars().all()
            if grants:
                # Resolve principal names
                user_ids = [g.principal_id for g in grants if g.principal_type == "user"]
                group_ids = [g.principal_id for g in grants if g.principal_type == "group"]
                role_ids = [g.principal_id for g in grants if g.principal_type == "role"]

                user_names = {}
                if user_ids:
                    from app.models.user import User
                    user_result = await db.execute(select(User.id, User.name, User.email).where(User.id.in_(user_ids)))
                    for uid, name, email in user_result.all():
                        user_names[uid] = name or email or uid

                group_names = {}
                if group_ids:
                    from app.models.group import Group
                    group_result = await db.execute(select(Group.id, Group.name).where(Group.id.in_(group_ids)))
                    for gid, name in group_result.all():
                        group_names[gid] = name

                role_names = {}
                if role_ids:
                    from app.models.role import Role
                    role_result = await db.execute(select(Role.id, Role.name).where(Role.id.in_(role_ids)))
                    for rid, name in role_result.all():
                        role_names[rid] = name

                def _resolve_name(g):
                    if g.principal_type == "group":
                        return group_names.get(g.principal_id)
                    if g.principal_type == "role":
                        return role_names.get(g.principal_id)
                    return user_names.get(g.principal_id)

                return [
                    DataSourceMembershipSchema(
                        id=g.id,
                        data_source_id=data_source_id,
                        principal_type=g.principal_type,
                        principal_id=g.principal_id,
                        principal_name=_resolve_name(g),
                        permissions=g.permissions if isinstance(g.permissions, list) else [],
                        config=None,
                        created_at=g.created_at,
                        updated_at=g.updated_at,
                    )
                    for g in grants
                ]
        except Exception:
            pass  # Fall through to legacy path

        # Fallback: legacy DataSourceMembership
        result = await db.execute(
            select(DataSourceMembership).filter(
                DataSourceMembership.data_source_id == data_source_id
            )
        )
        data_source_memberships = result.scalars().all()
        return [DataSourceMembershipSchema.from_orm(m) for m in data_source_memberships]

    async def _get_prompt_schema(self, db: AsyncSession, data_source: DataSource, organization: Organization, current_user: User | None) -> str:
        """Resolve a prompt-ready schema string for this data source, scoped to
        what `current_user` may actually see on each of its connections.

        This gated on `data_source.auth_policy` — a field that moved to
        `Connection`, so `getattr(..., "system_only")` always returned the
        default and the per-user branch was unreachable. Dead code that reads
        as live: the delegated path looked handled and never ran, so agent
        summaries, conversation starters, descriptions and the onboarding
        instruction draft were all written from the canonical catalog, ignoring
        per-user access entirely.

        `get_data_source_schema` already merges overlay tables (with their
        per-user column masking) for delegated connections and canonical tables
        for open ones, so route through it rather than re-deriving the rule a
        third time.
        """
        from app.ai.prompt_formatters import TableFormatter

        from app.services.access_rule_views import reader_view
        protected = False
        if organization is not None:
            view = await reader_view(db, organization.id, current_user)
            protected = any(view.is_protected(c.id) for c in (getattr(data_source, "connections", None) or []))
        if protected or getattr(organization, "withhold_unverified_company_content", False) is True:
            # The agent always works as the reader, managers included.
            tables = await self._get_data_source_schema_unfiltered(db, str(data_source.id), organization=organization,
                                                                   current_user=current_user)
            tables = await self._reader_catalog(db, organization, current_user, tables, for_ui=False)
            return TableFormatter(tables).table_str

        delegated = [
            c for c in (getattr(data_source, "connections", None) or [])
            if (getattr(c, "auth_policy", None) or "system_only") == "user_required"
        ]
        if not delegated or current_user is None:
            return await data_source.prompt_schema(db=db, with_stats=False)

        try:
            tables = await self.get_data_source_schema(
                db=db, data_source_id=str(data_source.id), include_inactive=False,
                organization=organization, current_user=current_user,
            )
            return TableFormatter(tables).table_str
        except Exception:
            logger.warning(
                "Scoped prompt schema failed for data source %s / user %s; "
                "falling back to the canonical catalog",
                data_source.id, getattr(current_user, "id", None), exc_info=True,
            )
            return await data_source.prompt_schema(db=db, with_stats=False)

    # ==================== Domain-Connection Architecture Methods ====================

    async def create_domain_with_connection(
        self,
        db: AsyncSession,
        organization: Organization,
        current_user: User,
        data_source_create: DataSourceCreate,
    ):
        """
        Create a DataSource (Domain) along with its Connection.
        This is the new architecture method that creates both in a single transaction.
        Maintains backward compatibility with existing create_data_source.
        """
        from app.services.connection_service import ConnectionService
        from app.models.domain_connection import domain_connection
        
        connection_service = ConnectionService()
        data_source_dict = data_source_create.dict()
        
        # Extract connection-specific fields
        ds_type = data_source_dict.get("type")
        config = data_source_dict.pop("config", {})
        credentials = data_source_dict.pop("credentials", {})
        auth_policy = data_source_dict.get("auth_policy", "system_only")
        allowed_user_auth_modes = data_source_dict.pop("allowed_user_auth_modes", None)
        member_bindings = data_source_dict.pop("member_bindings", None)
        
        # Extract domain-specific fields
        name = data_source_dict.get("name")
        is_public = data_source_dict.get("is_public", False)
        member_user_ids = await self._org_member_user_ids(
            db, organization, data_source_dict.pop("member_user_ids", [])
        )
        generate_summary = data_source_dict.pop("generate_summary", False)
        generate_conversation_starters = data_source_dict.pop("generate_conversation_starters", False)
        data_source_dict.pop("generate_ai_rules", False)
        use_llm_sync = data_source_dict.pop("use_llm_sync", False)
        
        # Create the Connection first
        connection = await connection_service.create_connection(
            db=db,
            organization=organization,
            current_user=current_user,
            name=name,
            type=ds_type,
            config=config,
            credentials=credentials,
            auth_policy=auth_policy,
            allowed_user_auth_modes=allowed_user_auth_modes,
            member_bindings=member_bindings,
        )
        
        # Create the DataSource (Domain) - connection fields are now on Connection model
        new_data_source = DataSource(
            name=name,
            organization_id=organization.id,
            is_public=is_public,
            use_llm_sync=use_llm_sync,
            owner_user_id=current_user.id,
        )
        
        db.add(new_data_source)
        await db.flush()
        
        # Link domain to connection via junction table
        await db.execute(
            domain_connection.insert().values(
                data_source_id=new_data_source.id,
                connection_id=connection.id
            )
        )
        
        await db.commit()
        await db.refresh(new_data_source)
        
        # Create memberships
        await self._create_memberships(db, new_data_source, [current_user.id], permissions=["manage"])
        if member_user_ids and not is_public:
            additional_user_ids = [uid for uid in member_user_ids if uid != current_user.id]
            if additional_user_ids:
                await self._create_memberships(db, new_data_source, additional_user_ids)
                # Notify each newly added member (delayed; only if SMTP configured).
                try:
                    from app.services.data_source_member_email import schedule_member_added_email
                    for uid in additional_user_ids:
                        schedule_member_added_email(
                            data_source_id=str(new_data_source.id),
                            user_id=str(uid),
                            added_by_user_id=str(current_user.id),
                            organization_id=str(organization.id),
                        )
                except Exception as e:
                    logger.warning("Could not schedule member-added emails on create: %s", e)

        # Sync domain tables from connection tables (onboarding: auto-select up to 20)
        await self.sync_domain_tables_from_connection(
            db, new_data_source, connection, 
            max_auto_select=self.ONBOARDING_MAX_TABLES
        )
        
        # Generate AI content if requested
        if auth_policy == "system_only":
            if generate_summary:
                response = await self.generate_data_source_items(db=db, item="summary", data_source_id=new_data_source.id, organization=organization, current_user=current_user)
                new_data_source.description = response.get("summary")
            if generate_conversation_starters:
                response = await self.generate_data_source_items(db=db, item="conversation_starters", data_source_id=new_data_source.id, organization=organization, current_user=current_user)
                new_data_source.conversation_starters = response.get("conversation_starters")
            await db.commit()
            await db.refresh(new_data_source)

        # user_required sources (OneDrive, GDrive, etc.) skip LLM summary gen
        # because their schema is per-user — so the description stays empty.
        # Fall back to the registry entry's static description so the field
        # isn't blank in lists/cards.
        if not new_data_source.description:
            try:
                from app.schemas.data_source_registry import get_entry
                entry = get_entry(ds_type)
                if entry and entry.description:
                    new_data_source.description = entry.description
                    await db.commit()
                    await db.refresh(new_data_source)
            except Exception:
                pass
        
        # Reload with relationships
        stmt = (
            select(DataSource)
            .options(
                selectinload(DataSource.data_source_memberships),
                selectinload(DataSource.connections)
            )
            .where(DataSource.id == new_data_source.id)
        )
        result = await db.execute(stmt)
        return result.scalar_one()

    async def add_connection_to_domain(
        self,
        db: AsyncSession,
        data_source_id: str,
        connection_id: str,
        organization: Organization,
        current_user: User,
        sync_tables: bool = True,
    ):
        """
        Add a connection to an existing domain (M:N relationship).
        """
        from app.models.connection import Connection
        from app.models.domain_connection import domain_connection
        
        # Verify domain exists
        data_source = await db.execute(
            select(DataSource).options(selectinload(DataSource.connections)).filter(
                DataSource.id == data_source_id,
                DataSource.organization_id == organization.id
            )
        )
        data_source = data_source.scalar_one_or_none()
        if not data_source:
            raise HTTPException(status_code=404, detail="Agent not found")

        # Verify connection exists
        connection = await db.execute(
            select(Connection).filter(
                Connection.id == connection_id,
                Connection.organization_id == organization.id
            )
        )
        connection = connection.scalar_one_or_none()
        if not connection:
            raise HTTPException(status_code=404, detail="Connection not found")
        
        # Check if already linked
        existing = await db.execute(
            domain_connection.select().where(
                domain_connection.c.data_source_id == data_source_id,
                domain_connection.c.connection_id == connection_id
            )
        )
        if existing.first():
            raise HTTPException(status_code=400, detail="Connection already linked to this agent")
        
        from app.services.data_source_kind import keep_agent_kind
        keep_agent_kind(data_source, [*data_source.connections, connection])

        # Create link
        await db.execute(
            domain_connection.insert().values(
                data_source_id=data_source_id,
                connection_id=connection_id
            )
        )
        await db.commit()
        
        # Sync domain tables from this connection (no auto-select for existing domains)
        if sync_tables:
            await self.sync_domain_tables_from_connection(
                db, data_source, connection,
                max_auto_select=None  # User must manually select tables
            )
        
        return {"message": "Connection added to agent"}

    async def remove_connection_from_domain(
        self,
        db: AsyncSession,
        data_source_id: str,
        connection_id: str,
        organization: Organization,
        current_user: User,
        notice_kind: str | None = None,
        deferred_notices: list | None = None,
    ):
        """
        Remove a connection from an agent.

        The owners of the published dashboards that use the connection
        through this agent are told afterwards (connection_dependencies):
        ``notice_kind`` says what happened to it, removed from the agent
        (the default) or deleted (ConnectionService.delete_connection).
        With ``deferred_notices`` the notice is appended there instead, for
        the caller to send once its own change is committed.
        """
        # Verify domain exists
        data_source = await db.execute(
            select(DataSource).options(selectinload(DataSource.connections)).filter(
                DataSource.id == data_source_id,
                DataSource.organization_id == organization.id
            )
        )
        data_source = data_source.scalar_one_or_none()
        if not data_source:
            raise HTTPException(status_code=404, detail="Agent not found")

        if connection_id not in {str(c.id) for c in data_source.connections}:
            raise HTTPException(status_code=404, detail="Connection is not linked to this agent")
        # Removing the last connection is allowed: the agent stays, with its
        # instructions, files and description, and can be linked again later.
        losing_last = len(data_source.connections) == 1
        # Not for a connector (someone's mailbox, an MCP preset): it is nothing
        # but its connection, so leaving it without one would strand an empty
        # entry. The manager decides whether to delete it instead.
        from app.services.data_source_kind import is_connector, keep_agent_kind
        if losing_last and is_connector(data_source):
            raise HTTPException(
                status_code=409,
                detail="A connector needs its connection. Delete the connector instead of unlinking it.",
            )

        # The dashboards that use it, found before the link goes (after it,
        # the client key no longer names a connection of the agent).
        # Plain values: the commit below expires the ORM rows, and touching
        # them after it would lazy-load (MissingGreenlet under asyncpg).
        from app.services import connection_dependencies as conn_deps
        organization_id = str(organization.id)
        affected = await conn_deps.dashboards_using_connection(
            db, organization_id, str(data_source_id), str(connection_id))
        agent_name = data_source.name
        connection_name = next((c.name for c in data_source.connections if str(c.id) == str(connection_id)), "")
        remaining = [c.name for c in data_source.connections if str(c.id) != str(connection_id)]
        # From the identity key, not current_user.id: a caller's commit (the
        # connection delete removes connectors first) may have expired it.
        actor_id = _identity_id(current_user)

        # Every stage runs in one transaction. A failure rolls it all back and
        # says which stage failed and why (SQLSTATE, constraint, table), so
        # a refused unlink can be diagnosed from the message alone.
        stage = {"name": "remove_link"}
        try:
            keep_agent_kind(data_source, [c for c in data_source.connections if str(c.id) != str(connection_id)])
            await self._remove_connection_rows(db, data_source_id, connection_id, losing_last, stage)
            stage["name"] = "commit"
            await db.commit()
        except (AppError, HTTPException):
            raise
        except Exception as exc:
            await db.rollback()
            raise _unlink_error(exc, stage["name"], data_source_id, connection_id) from exc
        if affected["sure"]:
            notice = dict(dashboards=affected["sure"], kind=notice_kind or conn_deps.UNLINKED,
                          agent_name=agent_name, connection_name=connection_name, remaining=remaining,
                          actor_id=actor_id)
            if deferred_notices is not None:
                deferred_notices.append(notice)
            else:
                await conn_deps.tell_owners(db, organization_id, **notice)
        return {"message": "Connection removed from agent"}

    async def _remove_connection_rows(
        self,
        db: AsyncSession,
        data_source_id: str,
        connection_id: str,
        losing_last: bool,
        stage: dict,
    ) -> None:
        """The deletes of remove_connection_from_domain, uncommitted.
        ``stage["name"]`` names the step in progress for the error report."""
        from app.models.domain_connection import domain_connection

        # Remove link
        await db.execute(
            domain_connection.delete().where(
                domain_connection.c.data_source_id == data_source_id,
                domain_connection.c.connection_id == connection_id
            )
        )
        
        from app.models.connection_table import ConnectionTable
        from app.models.connection_tool import ConnectionTool
        from app.models.data_source_connection_tool import DataSourceConnectionTool
        from app.models.instruction_reference import InstructionReference
        from app.models.table_feedback_event import TableFeedbackEvent
        from app.models.table_stats import TableStats
        from app.models.table_usage_event import TableUsageEvent

        # The agent's tables that came from this connection. A subquery, not a
        # bound id list: a connection can carry tens of thousands of tables,
        # past PostgreSQL's 32767-parameter ceiling.
        #
        # On the LAST connection every table row of the agent goes: legacy
        # name-keyed rows and a delegated user's own discoveries carry no
        # connection_table_id, so matching through it would leave them behind,
        # and with no delegated connection left to scope them the schema would
        # serve them — columns once visible only through a user's overlay —
        # to everyone with access to the agent.
        if losing_last:
            removed_table_ids = select(DataSourceTable.id).where(
                DataSourceTable.datasource_id == data_source_id,
            )
        else:
            # This connection's rows: those linked to its catalog, plus a
            # delegated user's own discoveries through it, which carry no
            # connection_table_id — only the connection in their provenance.
            # Left behind, they would be read as canonical rows once only
            # system connections remain, showing that user's catalog to every
            # member of the agent.
            discovered_via = self._json_text(db, DataSourceTable.metadata_json, "discovered_connection_id")
            removed_table_ids = select(DataSourceTable.id).where(
                DataSourceTable.datasource_id == data_source_id,
                or_(
                    DataSourceTable.connection_table_id.in_(
                        select(ConnectionTable.id).where(ConnectionTable.connection_id == connection_id)
                    ),
                    and_(
                        DataSourceTable.connection_table_id.is_(None),
                        discovered_via == str(connection_id),
                    ),
                ),
            )

        stage["name"] = "clear_table_history"
        # Clear what hangs off those tables before deleting them. The bulk
        # DELETE below bypasses the ORM delete-orphan cascade declared on
        # DataSourceTable, and these FKs have no ON DELETE rule, so Postgres
        # rejected the unlink (table_stats_datasource_table_id_fkey) as soon as
        # any table had been queried or rated. SQLite never enforced it.
        for model in (TableStats, TableFeedbackEvent):
            await db.execute(
                delete(model).where(model.datasource_table_id.in_(removed_table_ids))
            )
        # A conversation's usage history goes with the table, as before; a
        # published dashboard's rows outlive it, so the dashboard is still
        # found by name (app/services/dashboard_usage.py).
        await db.execute(
            delete(TableUsageEvent).where(
                TableUsageEvent.datasource_table_id.in_(removed_table_ids),
                TableUsageEvent.report_id.isnot(None))
        )
        await db.execute(
            update(TableUsageEvent)
            .where(TableUsageEvent.datasource_table_id.in_(removed_table_ids))
            .values(datasource_table_id=None)
        )
        stage["name"] = "clear_instruction_references"
        # Polymorphic reference (no FK): the table ids are gone for good — a
        # relink creates new rows — so an instruction would point at nothing.
        await db.execute(
            delete(InstructionReference).where(
                InstructionReference.object_type == "datasource_table",
                InstructionReference.object_id.in_(removed_table_ids),
            )
        )
        stage["name"] = "clear_user_overlays"
        # Per-user overlays of this connection within this agent. Legacy rows
        # carry no connection_id; catch those by the table they point at.
        # On the last connection, every overlay of the agent goes with it.
        overlay_filter = (
            UserOverlayTable.data_source_id == data_source_id
            if losing_last else
            and_(
                UserOverlayTable.data_source_id == data_source_id,
                or_(
                    UserOverlayTable.connection_id == connection_id,
                    UserOverlayTable.data_source_table_id.in_(removed_table_ids),
                ),
            )
        )
        await db.execute(
            delete(UserOverlayColumn).where(UserOverlayColumn.user_data_source_table_id.in_(
                select(UserOverlayTable.id).where(overlay_filter)
            ))
        )
        await db.execute(delete(UserOverlayTable).where(overlay_filter))

        stage["name"] = "remove_tables"
        await db.execute(delete(DataSourceTable).where(DataSourceTable.id.in_(removed_table_ids)))

        stage["name"] = "clear_tool_policies"
        # This agent's tool policies for the connection's tools. They only
        # cascade on agent/tool delete, so they outlived the unlink, leaked into
        # the agent's YAML export, and silently came back on a relink.
        await db.execute(
            delete(DataSourceConnectionTool).where(
                DataSourceConnectionTool.data_source_id == data_source_id,
                DataSourceConnectionTool.connection_tool_id.in_(
                    select(ConnectionTool.id).where(ConnectionTool.connection_id == connection_id)
                ),
            )
        )

        stage["name"] = "clear_connection_settings"
        # This agent's settings for the connection (e.g. its Slack channels):
        # same reason — they must not come back silently on a relink.
        from app.models.data_source_connection_setting import DataSourceConnectionSetting
        await db.execute(
            delete(DataSourceConnectionSetting).where(
                DataSourceConnectionSetting.data_source_id == data_source_id,
                DataSourceConnectionSetting.connection_id == connection_id,
            )
        )

        stage["name"] = "reactivate_agent"
        if losing_last:
            # is_active mirrors connection health; with no connection there is
            # nothing to be unhealthy, and nothing would ever reset it. A plain
            # UPDATE: flushing the ORM row would cascade into its loaded table
            # rows, which the bulk deletes above already removed.
            await db.execute(
                update(DataSource).where(DataSource.id == data_source_id).values(is_active=True)
            )


    async def sync_domain_tables_from_connection(
        self,
        db: AsyncSession,
        data_source: DataSource,
        connection,
        max_auto_select: int | None = None,
        *, commit: bool = True, after_commit: list | None = None,
        prior_active_tables: dict | None = None,
        prior_inactive_names: set | None = None,
        activate_new_tables: bool = False,
    ):
        """
        Create DataSourceTable (DomainTable) entries from ConnectionTable entries.

        ``prior_active_tables`` ({name: columns}) is the agent's active tables
        as they were before the caller re-discovered the connection. A table
        dropped upstream has already been pruned by then, so without it the
        schema-change diff could never report a removed table.
        ``prior_inactive_names`` is the same for the tables the agent had off.

        ``activate_new_tables`` lets the agent's own rule for new tables
        (new_table_policy) switch on the ones it matches. Pass it only for a
        catalog read with the connection's own identity: a table one person
        found through their sign-in is not everyone's.
        Links domain tables to connection tables for schema access.
        
        Args:
            max_auto_select: Maximum tables to auto-select.
                - None: No auto-selection, all tables start inactive (for new domains from existing connections)
                - int: Explicit auto-selection cap; zero leaves newly discovered tables inactive.
        """
        from app.models.connection_table import ConnectionTable

        from app.services.powerbi_catalog_service import prepare_powerbi_catalog
        await prepare_powerbi_catalog(db, connection)

        # Get connection tables - ensure connection_id is string.
        # Soft-deleted rows are excluded: a deleted custom table (KIND_BOW) is
        # dropped from the catalog and its agent activations removed, but it
        # keeps its row (deleted_at set). Syncing it back would re-create a
        # DataSourceTable for a relation the list/edit paths already hide (they
        # filter deleted_at), leaving an inactive, un-editable, un-deletable
        # ghost row on every agent. Mirror those paths and skip it.
        connection_id_str = str(connection.id)
        conn_tables = await db.execute(
            select(ConnectionTable).filter(
                ConnectionTable.connection_id == connection_id_str,
                ConnectionTable.deleted_at.is_(None),
            )
            .execution_options(populate_existing=True)
        )
        conn_tables = conn_tables.scalars().all()

        logger.info(f"sync_domain_tables_from_connection: Found {len(conn_tables)} ConnectionTable records for connection {connection_id_str}")

        from app.services.new_table_policy import RefreshRule
        # A network directory's own SQL relations; always useful, so always on.
        from app.data_sources.clients._network_dir_tables import UNION_TABLES
        file_relations = {"indexed_files", *UNION_TABLES}
        new_table_rule = await RefreshRule.load(
            db, str(data_source.id), connection_id_str, may_activate=activate_new_tables)

        if not conn_tables:
            logger.warning(f"sync_domain_tables_from_connection: No ConnectionTable records found, cannot sync")
            new_table_rule.finish(off_before=prior_inactive_names or (), names_now=())
            if commit:
                await db.commit()
            return
        
        # Get existing domain tables keyed by connection_table_id
        # This allows the same table name from different connections to coexist
        existing = await db.execute(
            select(DataSourceTable).filter(DataSourceTable.datasource_id == data_source.id)
            .execution_options(populate_existing=True)
        )
        existing_rows = existing.scalars().all()
        existing_by_conn_table_id = {t.connection_table_id: t for t in existing_rows if t.connection_table_id}

        # Snapshot the per-table column structure BEFORE we overwrite it below,
        # so we can detect a real structural change (added/removed column or a
        # dtype change) after the refresh and trigger the agent-reliability
        # loop. Keyed by table name; value is a stable signature of the columns.
        # Captured for active tables only — the agent only "uses" active tables,
        # so an inactive table's schema drift isn't worth a re-eval.
        # The columns themselves are kept (copied: the rows are updated in place
        # below) so the notification can say WHAT changed, not just which
        # tables; the change-detection signature is derived from them.
        pre_schema_cols = {
            t.name: copy.deepcopy(list(t.columns or []))
            for t in existing_rows
            if getattr(t, "is_active", False)
        }
        # Every table name the agent knew before, active or not — a table not
        # in here after the sync is new on the connection.
        pre_all_names = {t.name for t in existing_rows}
        # Tables refresh_schema already pruned (snapshotted by the caller as a
        # fresh list, so no second copy is needed).
        for name, cols in (prior_active_tables or {}).items():
            if name not in pre_schema_cols:
                pre_schema_cols[name] = list(cols or [])
                pre_all_names.add(name)
        pre_schema_sig = {name: self._column_signature(cols) for name, cols in pre_schema_cols.items()}
        # Unlinked rows (connection_table_id is NULL) keyed by name. These are
        # legacy name-keyed rows from the old save_or_update_tables path. We adopt
        # them below instead of creating a duplicate linked row, which both
        # prevents new duplicates and heals existing orphans on the next sync.
        unlinked_by_name: dict[str, list] = {}
        for t in existing_rows:
            if not t.connection_table_id:
                unlinked_by_name.setdefault(t.name, []).append(t)

        from app.utils.powerbi_catalog import powerbi_identity, reconcile_powerbi_names
        conn_ids = {t.id for t in conn_tables}
        def belongs_here(row):
            if row.connection_table_id:
                return row.connection_table_id in conn_ids
            provenance = (row.metadata_json or {}).get("discovered_connection_id")
            return provenance is None or str(provenance) == connection_id_str

        # An SP can discover a different model with the same label as an
        # existing user-contributed row. Never adopt that row or its selection.
        scoped_existing = {r.name: r for r in existing_rows if belongs_here(r)}
        from copy import deepcopy
        # Keyed by name, so of several ConnectionTable rows sharing one (see
        # below) the last wins. Put a row the agent already links to last:
        # keeping an unlinked twin instead would add a second, same-named
        # table to the agent beside the one users already selected.
        payload_tables = sorted(conn_tables, key=lambda t: t.id in existing_by_conn_table_id)
        domain_payloads = reconcile_powerbi_names(
            {t.name: {"id": t.id, "metadata_json": t.metadata_json, "fks": deepcopy(t.fks or [])}
             for t in payload_tables},
            scoped_existing,
        )
        domain_names = {payload["id"]: name for name, payload in domain_payloads.items()}
        domain_fks = {payload["id"]: payload["fks"] for payload in domain_payloads.values()}
        # The payloads are keyed by name, and a connection can hold more than
        # one ConnectionTable row with the same name (that uniqueness lives in
        # the service layer, not the DB — older installs have duplicates). The
        # name map keeps one of them; the others have no domain name, and
        # looking them up crashed the whole agent sync with a bare
        # ``KeyError: '<table id>'``. Sync the one kept (an already-linked one
        # when there is one); the duplicates stay in ``conn_tables`` so rows
        # already linked to them are not deactivated.
        sync_tables = [t for t in conn_tables if t.id in domain_names]
        if len(sync_tables) != len(conn_tables):
            logger.warning(
                "sync_domain_tables_from_connection: skipped %d duplicate-name "
                "ConnectionTable row(s) for connection %s",
                len(conn_tables) - len(sync_tables), connection_id_str,
            )
        unlinked_by_identity = {
            powerbi_identity(r.metadata_json): r for r in existing_rows
            if r.connection_table_id is None and belongs_here(r)
            and powerbi_identity(r.metadata_json) is not None
        }

        total_tables = len(sync_tables)

        # Determine initial activation:
        # - If max_auto_select is None: all tables start inactive (user must select)
        # - If max_auto_select is set and total <= limit: activate all
        # - If max_auto_select is set and total > limit: start inactive, then smart-select
        if max_auto_select is None:
            should_activate = False
            needs_smart_selection = False
        else:
            should_activate = total_tables <= max_auto_select
            needs_smart_selection = total_tables > max_auto_select

        for conn_table in sync_tables:
            domain_name = domain_names[conn_table.id]
            if conn_table.id in existing_by_conn_table_id:
                # Update existing - refresh schema data (preserves is_active)
                domain_table = existing_by_conn_table_id[conn_table.id]
                domain_table.name = domain_name
                domain_table.columns = conn_table.columns
                domain_table.pks = conn_table.pks
                domain_table.fks = domain_fks[conn_table.id]
                domain_table.no_rows = conn_table.no_rows
                domain_table.metadata_json = conn_table.metadata_json
            else:
                # Reconcile first: if a legacy unlinked (connection_table_id=NULL)
                # row of the same name exists, ADOPT it — link it to this conn_table
                # rather than inserting a duplicate. Preserves its is_active (it may
                # be the row users currently see/select) and its per-user overlay
                # links (UserDataSourceTable.data_source_table_id points at it).
                identity = powerbi_identity(conn_table.metadata_json)
                pool = unlinked_by_name.get(domain_name) or []
                candidate = unlinked_by_identity.pop(identity, None) if identity else None
                if candidate is None:
                    candidate = next((r for r in pool if belongs_here(r)
                                      and powerbi_identity(r.metadata_json) == identity), None)
                if candidate is not None:
                    domain_table = candidate
                    domain_table.name = domain_name
                    if candidate in pool:
                        pool.remove(candidate)
                    domain_table.connection_table_id = conn_table.id
                    domain_table.columns = conn_table.columns
                    domain_table.pks = conn_table.pks
                    domain_table.fks = domain_fks[conn_table.id]
                    domain_table.no_rows = conn_table.no_rows
                    domain_table.metadata_json = conn_table.metadata_json
                    domain_table.centrality_score = conn_table.centrality_score
                    domain_table.richness = conn_table.richness
                    domain_table.degree_in = conn_table.degree_in
                    domain_table.degree_out = conn_table.degree_out
                    domain_table.entity_like = conn_table.entity_like
                    domain_table.metrics_computed_at = conn_table.metrics_computed_at
                    db.add(domain_table)
                else:
                    # Create new domain table linked to connection table
                    is_bow = getattr(conn_table, "kind", None) == "bow"
                    # Seen for the first time by this agent: its rule for new
                    # tables decides (never for a custom table, see below).
                    rule_activates = not is_bow and new_table_rule.take(domain_name)
                    domain_table = DataSourceTable(
                        name=domain_name,
                        datasource_id=data_source.id,
                        connection_table_id=conn_table.id,
                        # A BOW custom table always starts inactive on a new
                        # agent: it is an admin's curated relation for a specific
                        # purpose, not part of the source catalog the auto-select
                        # rule is reasoning about, and enabling it silently would
                        # widen what a brand-new agent can query.
                        is_active=(
                            False
                            if is_bow
                            else should_activate or rule_activates or (
                                connection.type == "network_dir"
                                and conn_table.name in file_relations
                                and (conn_table.metadata_json or {}).get("network_dir_relation") is True
                            )
                        ),
                        # Copy legacy fields for backward compatibility
                        columns=conn_table.columns,
                        pks=conn_table.pks,
                        fks=domain_fks[conn_table.id],
                        no_rows=conn_table.no_rows,
                        metadata_json=conn_table.metadata_json,
                        centrality_score=conn_table.centrality_score,
                        richness=conn_table.richness,
                        degree_in=conn_table.degree_in,
                        degree_out=conn_table.degree_out,
                        entity_like=conn_table.entity_like,
                        metrics_computed_at=conn_table.metrics_computed_at,
                    )
                    db.add(domain_table)

        # Heal pre-existing duplicates: when a name already had BOTH a linked row
        # (matched by connection_table_id above) AND a leftover unlinked orphan,
        # the conn_table matched the linked row so the orphan was never adopted.
        # Re-point any per-user overlays from the orphan to the linked row, carry
        # over the orphan's active state, then delete the orphan — leaving exactly
        # one canonical row per (data_source, name) for this connection.
        await db.flush()
        from sqlalchemy import update as _sql_update, delete as _sql_delete
        from app.models.user_data_source_overlay import UserDataSourceTable as _UDT
        from app.models.table_stats import TableStats as _TStats
        from app.models.table_usage_event import TableUsageEvent as _TUsage
        from app.models.table_feedback_event import TableFeedbackEvent as _TFeedback
        this_conn_linked = (await db.execute(
            select(DataSourceTable)
            .join(ConnectionTable, DataSourceTable.connection_table_id == ConnectionTable.id)
            .where(
                DataSourceTable.datasource_id == data_source.id,
                ConnectionTable.connection_id == connection_id_str,
            )
        )).scalars().all()
        linked_by_name = {}
        for t in this_conn_linked:
            linked_by_name.setdefault(t.name, t)
        if linked_by_name:
            # Match orphans against the linked names with a SUBQUERY, never a
            # bound name list. `linked_by_name` holds one entry per table in the
            # connection's catalog, so `name.in_(list(...))` spent one bind
            # parameter per table and hard-failed past PostgreSQL's 32767-
            # parameter ceiling ("the number of query arguments cannot exceed
            # 32767") — the whole fan-out rolled back and the agent came up with
            # ZERO tables while the connection still showed its full discovered
            # count. Reproduced at exactly 32767 tables; 32766 passed. The
            # subquery form costs no parameters at any catalog size.
            linked_names_subq = (
                select(DataSourceTable.name)
                .join(ConnectionTable, DataSourceTable.connection_table_id == ConnectionTable.id)
                .where(
                    DataSourceTable.datasource_id == data_source.id,
                    ConnectionTable.connection_id == connection_id_str,
                )
            )
            orphan_rows = (await db.execute(
                select(DataSourceTable).where(
                    DataSourceTable.datasource_id == data_source.id,
                    DataSourceTable.connection_table_id.is_(None),
                    DataSourceTable.name.in_(linked_names_subq),
                )
            )).scalars().all()
            for orphan in orphan_rows:
                target = linked_by_name.get(orphan.name)
                if (target is None or str(target.id) == str(orphan.id)
                    or not belongs_here(orphan)
                    or powerbi_identity(orphan.metadata_json) != powerbi_identity(target.metadata_json)):
                    continue
                oid, tid = str(orphan.id), str(target.id)
                # Re-point everything that referenced the orphan onto the canonical
                # linked row before deleting it (these FKs have no ON DELETE rule,
                # so a bare delete would FK-violate). Stats uniqueness is by
                # table_fqn/scope, not table_id, so re-pointing is safe.
                await db.execute(_sql_update(_UDT).where(_UDT.data_source_table_id == oid).values(data_source_table_id=tid))
                await db.execute(_sql_update(_TStats).where(_TStats.datasource_table_id == oid).values(datasource_table_id=tid))
                await db.execute(_sql_update(_TUsage).where(_TUsage.datasource_table_id == oid).values(datasource_table_id=tid))
                await db.execute(_sql_update(_TFeedback).where(_TFeedback.datasource_table_id == oid).values(datasource_table_id=tid))
                if orphan.is_active and not target.is_active:
                    target.is_active = True
                    db.add(target)
                await db.execute(_sql_delete(DataSourceTable).where(DataSourceTable.id == oid))

        # Deactivate domain tables that no longer exist in the connection
        # (table was deleted from the database)
        # IMPORTANT: Only check tables that belong to THIS connection, not all domain tables
        conn_table_ids = {t.id for t in conn_tables}

        # Domain tables linked to THIS connection. `this_conn_linked` above ran
        # exactly this query a few lines earlier and nothing between them inserts
        # DataSourceTable rows (the orphan heal only re-points and deletes), so
        # reuse it instead of re-materializing the whole set — on a 5k-table
        # source that second pass was pure ORM overhead.
        existing_for_this_conn = this_conn_linked

        missing_tables = [t for t in existing_for_this_conn if t.connection_table_id not in conn_table_ids]
        if missing_tables:
            from sqlalchemy import update
            for domain_table in missing_tables:
                await db.execute(
                    update(DataSourceTable)
                    .where(DataSourceTable.id == domain_table.id)
                    .values(is_active=False)
                )

        new_table_rule.finish(off_before=prior_inactive_names or (), names_now=domain_names.values())
        auto_activated = list(new_table_rule.activated)

        if commit:
            await db.commit()
        else:
            await db.flush()

        # If too many tables for auto-select, use smart selection algorithm
        if needs_smart_selection and max_auto_select:
            await self._select_active_tables_sql(db, str(data_source.id), max_auto_select, commit=commit)

        # Detect a structural change vs. the pre-refresh snapshot and fire the
        # agent-reliability loop (debounced to one schedule per sync). Skipped on
        # the initial population (empty pre-snapshot) so onboarding doesn't storm
        # the loop, unless the agent's rule for new tables switched some on:
        # nobody did that by hand, so the managers are told. Best-effort: never let trigger wiring break a schema sync.
        async def notify_schema_change():
            try:
                post_rows = (await db.execute(
                    select(DataSourceTable).where(
                        DataSourceTable.datasource_id == data_source.id,
                        DataSourceTable.is_active == True,  # noqa: E712
                    )
                )).scalars().all()
                post_schema_sig = {t.name: self._column_signature(t.columns) for t in post_rows}
                if pre_schema_sig or auto_activated:
                    changed = sorted({
                        name for name in (set(pre_schema_sig) | set(post_schema_sig))
                        if pre_schema_sig.get(name) != post_schema_sig.get(name)
                    })
                    if auto_activated:
                        # The planner may hold the previous selection.
                        from app.ai.context.context_hub import invalidate_schema_cache
                        invalidate_schema_cache(str(data_source.organization_id))
                    if changed:
                        from app.services.agent_reliability_service import AgentReliabilityService
                        from app.models.agent_automation_run import TRIGGER_TABLE_CHANGE
                        from app.services.schema_diff import compute_schema_diff, summary_line
                        # Tables that appeared on the connection but were not
                        # activated for this agent: listed for context only
                        # (they don't trigger anything on their own).
                        all_post_rows = (await db.execute(
                            select(DataSourceTable.name, DataSourceTable.is_active,
                                   DataSourceTable.columns).where(
                                DataSourceTable.datasource_id == data_source.id,
                            )
                        )).all()
                        new_inactive = {n: list(cols or []) for n, active, cols in all_post_rows
                                        if not active and n not in pre_all_names}
                        diff = compute_schema_diff(
                            pre_schema_cols,
                            {t.name: list(t.columns or []) for t in post_rows},
                            new_inactive_tables=list(new_inactive),
                            # A renamed table comes back inactive: its columns
                            # let the diff say "probably renamed to".
                            new_inactive_columns=new_inactive,
                        )
                        hint = summary_line(diff)
                        AgentReliabilityService().schedule(
                            organization_id=str(data_source.organization_id),
                            data_source_id=str(data_source.id),
                            trigger=TRIGGER_TABLE_CHANGE,
                            changed_hint=hint,
                        )
                        from app.services.review_producers import emit_schema_changed
                        # What the managers' rows say about dashboards now:
                        # emit rebuilds those rows, the still-broken ones are
                        # carried forward (dashboard_dependencies).
                        try:
                            from app.services.dashboard_dependencies import manager_dashboards
                            carried = await manager_dashboards(
                                db, str(data_source.organization_id), str(data_source.id))
                        except Exception:
                            carried = {}
                        await emit_schema_changed(
                            db, str(data_source.organization_id), str(data_source.id), summary=hint,
                            diff=diff, agent_name=getattr(data_source, "name", None),
                            connection_name=getattr(connection, "name", None),
                            connection_id=str(connection.id) if getattr(connection, "id", None) else None,
                            auto_activated=auto_activated,
                        )
                        # The published dashboards that read what was removed:
                        # their owners and the managers hear which.
                        try:
                            from app.services.dashboard_dependencies import notify_affected_dashboards
                            # Matched against the whole diff: the stored one
                            # is capped for display.
                            full_diff = compute_schema_diff(
                                pre_schema_cols,
                                {t.name: list(t.columns or []) for t in post_rows},
                                new_inactive_tables=list(new_inactive),
                                new_inactive_columns=new_inactive,
                                capped=False,
                            )
                            await notify_affected_dashboards(
                                db, str(data_source.organization_id), str(data_source.id), full_diff,
                                agent_name=getattr(data_source, "name", None),
                                connection_name=getattr(connection, "name", None),
                                connection_id=str(connection.id) if getattr(connection, "id", None) else None,
                                carried=carried,
                            )
                        except Exception:
                            logger.warning("sync_domain_tables: affected dashboards not notified", exc_info=True)
                            await db.rollback()
            except Exception:
                logger.warning("sync_domain_tables: schema change not reported", exc_info=True)


        if commit:
            await notify_schema_change()
        elif after_commit is not None:
            after_commit.append(notify_schema_change)

    @staticmethod
    def _column_signature(columns) -> tuple:
        """Stable, order-independent signature of a table's columns for change
        detection: a sorted tuple of (name, dtype). Tolerates missing/None
        column lists and varied dict shapes."""
        sig = []
        for col in (columns or []):
            if isinstance(col, dict):
                sig.append((str(col.get("name", "")), str(col.get("dtype", "") or col.get("type", ""))))
            else:
                sig.append((str(col), ""))
        return tuple(sorted(sig))

    async def get_domain_connections(
        self,
        db: AsyncSession,
        data_source_id: str,
        organization: Organization,
    ):
        """Get all connections linked to an agent."""
        data_source = await db.execute(
            select(DataSource)
            .options(selectinload(DataSource.connections))
            .filter(
                DataSource.id == data_source_id,
                DataSource.organization_id == organization.id
            )
        )
        data_source = data_source.scalar_one_or_none()
        if not data_source:
            raise HTTPException(status_code=404, detail="Agent not found")

        return data_source.connections
