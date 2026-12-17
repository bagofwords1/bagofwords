"""
Schema Context Builder - builds TablesSchemaContext object for schemas
"""
from typing import List, Optional, Dict, Any
import logging
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy import select, func, and_, or_
from app.ai.context.sections.tables_schema_section import TablesSchemaContext, MCPToolItem
from app.schemas.data_source_schema import DataSourceSummarySchema
from app.ai.prompt_formatters import Table as PromptTable, TableColumn as PromptTableColumn, ForeignKey as PromptForeignKey
from app.models.table_stats import TableStats
from app.utils.safe_regex import compile_bounded_all
from app.core.sql_chunk import chunked
from app.models.organization import Organization
from app.models.report import Report
from app.models.data_source import DataSource
from app.models.datasource_table import DataSourceTable
from app.models.connection_table import ConnectionTable
from app.models.instruction_reference import InstructionReference
from app.models.user_data_source_overlay import UserDataSourceTable, UserDataSourceColumn
from app.ai.prompt_formatters import excluded_column_set, filter_columns, filter_fks


# A BOW custom table is materialized to a local artifact and served by the
# connection's ``::fast`` sibling client, NOT by the source client. The coder is
# told to map a table's <connection name> onto the client_key suffix
# (coder.py "Connection-Table Mapping"), so attributing a cached relation to the
# source connection sends generated SQL to the wrong client and the relation is
# not found there. Present it under the fast client's own name/type instead.
FAST_CLIENT_SUFFIX = "::fast"


# Source metadata fields that describe PEOPLE and ARTEFACTS rather than the
# table itself. They are captured by the system identity's crawl, which has
# broader reach than any individual user, so they are withheld when serving a
# per-user catalog: the owner's address is personal data the agent never needs,
# and the report inventory can name reports the user has no access to.
_REDACTED_SOURCE_METADATA_KEYS = ("configuredBy", "reports")


def _prune_unresolvable_fks(normalized):
    """Drop edges pointing outside the tables this context actually emits.

    A foreign key is rendered as DDL — `foreign key (region_code) references
    ref.regions(code)` — which the agent reads as a fact about what it can
    join. If the referenced table was deselected by the agent's owner, filtered
    out, or hidden from this user by an access overlay, that line invites a
    join no query can satisfy: the agent writes it, execution fails, and
    nothing in the context explains why.

    Reachable only since SQL sources began reporting foreign keys. Previously
    just semantic sources carried edges, and their tables tend to be selected
    as a unit; now any partial selection of a relational schema produces
    dangling ones, which is the normal case rather than the exotic one.

    Applied to the finished list so the invariant holds for both population
    paths from one place — the per-user overlay branch filters against its own
    visible set as well, and this is a no-op there. Mutates in place; only ever
    removes edges leaving the emitted set.
    """
    emitted_names = {item.get("name") for item in normalized}
    # A column the agent manager hid on the REFERENCED table must not come back
    # through the DDL of the referencing one (`references orders(secret_col)`).
    excluded_by_name = {
        item.get("name"): excluded_column_set(item.get("excluded_columns"))
        for item in normalized
    }

    def _keep(fk):
        ref = fk.get("references_name") if isinstance(fk, dict) else getattr(fk, "references_name", None)
        if ref not in emitted_names:
            return False
        ref_col = fk.get("references_column") if isinstance(fk, dict) else getattr(fk, "references_column", None)
        ref_col_name = (ref_col.get("name") if isinstance(ref_col, dict) else getattr(ref_col, "name", None)) or ""
        return ref_col_name.lower() not in excluded_by_name.get(ref, frozenset())

    for item in normalized:
        item_fks = item.get("fks") or []
        if not item_fks:
            continue
        item["fks"] = [fk for fk in item_fks if _keep(fk)]


# Connector bookkeeping read by the CLIENT at query time (attach_table_metadata
# reads the DB rows directly), never needed by the prompt — and each of these
# names columns, including ones an agent manager excluded or a member cannot
# see: the title map, a subform table's column-origin map and access path, and
# the mandatory-column list.
_CLIENT_ONLY_METADATA = {"priority_erp": ("column_titles", "columns", "path", "mandatory")}

# Namespaces whose column metadata `title` is a fixed label (identical for every
# user who can open the form), safe to carry into a per-user schema.
_FIXED_COLUMN_TITLE_NAMESPACES = ("priority_erp",)


def _fixed_column_title(table_metadata, column_metadata):
    """The column title a per-user schema may carry over from the canonical
    catalog: only a connector-declared fixed label, never free text."""
    if not isinstance(table_metadata, dict) or not isinstance(column_metadata, dict):
        return None
    if not any(isinstance(table_metadata.get(ns), dict) for ns in _FIXED_COLUMN_TITLE_NAMESPACES):
        return None
    title = column_metadata.get("title")
    return title if isinstance(title, str) and title.strip() else None


def _strip_client_only_metadata(metadata_json):
    """Drop client-only keys from table metadata bound for the prompt/UI."""
    if not isinstance(metadata_json, dict):
        return metadata_json
    out = None
    for ns, keys in _CLIENT_ONLY_METADATA.items():
        blob = metadata_json.get(ns)
        if isinstance(blob, dict) and any(k in blob for k in keys):
            out = dict(metadata_json) if out is None else out
            out[ns] = {k: v for k, v in blob.items() if k not in keys}
    return out if out is not None else metadata_json


def _redact_source_metadata(metadata_json):
    """Strip owner identity and artefact inventories from per-user schema.

    Returns the input unchanged when there is nothing to redact, so the shared
    (system-identity) path keeps serving the full metadata it always has.
    """
    if not isinstance(metadata_json, dict):
        return metadata_json
    redacted = None
    for source_key, payload in metadata_json.items():
        if not isinstance(payload, dict):
            continue
        present = [k for k in _REDACTED_SOURCE_METADATA_KEYS if payload.get(k)]
        if not present:
            continue
        if redacted is None:
            redacted = {k: (dict(v) if isinstance(v, dict) else v)
                        for k, v in metadata_json.items()}
        for k in present:
            redacted[source_key].pop(k, None)
    return redacted if redacted is not None else metadata_json


def _connection_identity_for(ct, conn):
    """(name, type) the agent should associate this table's connection with."""
    from app.models.connection_table import KIND_BOW
    if getattr(ct, "kind", None) == KIND_BOW:
        return f"{conn.name}{FAST_CLIENT_SUFFIX}", "duckdb"
    return conn.name, conn.type


def _cached_meta_for(ct):
    """(is_cached, as_of, next_refresh, description) for a backing ConnectionTable.

    The description is admin-authored and is the only place the agent learns
    what a custom table actually contains — the relation name alone rarely says
    whether `revenue_summary` is per-order, per-region or per-month.

    `as_of` and `next_refresh` are the two halves of the same fact, and one
    without the other is misleading. "As of 09:00" reads as badly stale at 17:00
    if the refresh is hourly and merely means nothing has changed since; it reads
    as perfectly current if the schedule is daily at 09:00. Only the pair lets
    the agent tell a user whether a figure is worth re-checking, which is the
    question a cache invites.
    """
    from app.models.connection_table import KIND_BOW
    if getattr(ct, "kind", None) != KIND_BOW:
        return False, None, None, None
    ts = getattr(ct, "last_refreshed_at", None)
    # No description from the admin: say what the columns themselves establish
    # (grain, measures and whether each may be summed, source, schedule).
    meta = getattr(ct, "metadata_json", None)
    generated = meta.get("generated_description") if isinstance(meta, dict) else None
    return (
        True,
        ts.isoformat(timespec="minutes") if ts else None,
        _next_refresh_for(ct),
        (getattr(ct, "description", None) or "").strip() or generated or None,
    )


def _next_refresh_for(ct):
    """When this relation refreshes next, as an ISO string, or None.

    Read off APScheduler's shared job store rather than recomputed from the
    schedule columns: the store is the same row the settings screen renders, so
    the agent cannot quote a time that disagrees with what the admin sees. A
    second derivation would also have to reproduce the interval anchor and the
    jitter, and would drift from the real fire time the moment either changed.

    None whenever the job is absent (paused, never scheduled, mid-migration).
    Missing is honest; a guess is not.
    """
    try:
        from app.services.custom_query_service import next_run_at
        ts = next_run_at(str(ct.id))
        return ts.isoformat(timespec="minutes") if ts else None
    except Exception:
        return None


def _cached_first(tables):
    """Put cached relations ahead of the raw tables they summarize.

    The composite score cannot do this on its own, and gets it backwards. It is
    built from usage history, feedback and FK-derived centrality/richness — a
    freshly authored custom table has none of those (no usage, no feedback, no
    foreign keys), so it scores near zero and sorts BELOW the very tables it
    exists to replace. `prompt_builder_v3` tells the planner to prefer
    `cached="true"` tables; an instruction cannot help if the relation is
    ranked twentieth.

    Ranking them first is deterministic rather than a tuned weight, and it
    reflects where the signal actually comes from: an admin authored this query
    and put it on a schedule. That is a stronger statement about what to use
    than any amount of accumulated click history on a raw table.

    Stable, so the existing score still orders within each group.
    """
    cached = [t for t in tables if getattr(t, "is_cached", False)]
    if not cached:
        return tables
    return cached + [t for t in tables if not getattr(t, "is_cached", False)]


def _cap_keeping_cached(tables, top_k: int):
    """Apply a top_k cap without ever truncating a cached relation away.

    Being dropped from the excerpt is worse than being ranked low: the planner
    cannot prefer what it cannot see, and it will happily rebuild the same
    figures by scanning the raw tables — which is the load this whole feature
    exists to avoid. Cached relations are few by construction (an admin writes
    them one at a time), so keeping all of them cannot blow up the prompt.
    """
    if top_k is None or top_k <= 0:
        return tables
    cached = [t for t in tables if getattr(t, "is_cached", False)]
    rest = [t for t in tables if not getattr(t, "is_cached", False)]
    return cached + rest[: max(0, top_k - len(cached))]



logger = logging.getLogger(__name__)


class _CanonicalRef:
    """A canonical row's identity and activation flag, without the row.

    Enough to resolve an overlay row to its canonical row and apply the
    activation gate; the rows that survive are loaded whole afterwards.
    Every other attribute reads as absent (the builder reads canonical rows
    through ``getattr`` with defaults), so a row deleted between the two
    reads degrades to an unenriched table rather than an error."""

    __slots__ = ("id", "name", "is_active")

    def __init__(self, id: str, name: str, is_active: bool):
        self.id, self.name, self.is_active = id, name, is_active


def _since_stamp(connection) -> Optional[str]:
    """When an unreachable connection went down, as a stable UTC minute."""
    from app.ai.tools.implementations.agent_focus_common import format_since
    return format_since(getattr(connection, "unreachable_since", None))


class SchemaContextBuilder:
    """
    Builds database schema context for agent execution as a structured object.
    """
    
    def __init__(self, db: AsyncSession, data_sources: List[DataSource], organization: Organization, report: Report, user=None, organization_settings=None, mode=None, include_bow_history=False):
        self.db = db
        # The conversation switched off "mcp" (report.tools): advertising its
        # MCP tools would only send the planner into refused calls. Derived
        # from the report here so every builder of this report agrees.
        from app.schemas.report_api_settings import mcp_tools_hidden
        self.hide_mcp_tools = mcp_tools_hidden(report)
        self.organization = organization
        self.report = report
        self.mode = mode if mode is not None else getattr(report, "mode", None)
        self.include_bow_history = include_bow_history
        self.data_sources = data_sources
        self.user = user
        # Needed to resolve native MCP registration the same way the planner
        # does; without it the renderer falls back to inlining schemas, which is
        # the safe direction (a schema present twice, never absent).
        self.organization_settings = organization_settings

    # A per-user run that failed or was stopped is not restarted from here
    # more often than this. Read from the run history, so it holds across
    # workers and restarts.
    _OVERLAY_INDEX_RETRY_S = 300.0

    async def _start_unbuilt_overlay_runs(self, ds, overlay_conn_ids) -> None:
        """Start this user's background catalog run for each delegated
        connection on `ds` whose part of the overlay was never built.

        A member who saved credentials before sign-in started a sync, or whose
        sync failed, would otherwise face an agent with no tables from that
        connection until they press Re-index. This only STARTS the same
        background run a sign-in starts (`start_member_catalog_sync`): no crawl
        here, no waiting, and nothing committed or rolled back on the caller's
        session, so it is safe on every path that builds schema context
        (prompts, @-mentions, MCP `get_context`). The tables appear on a later
        build once the run finishes.

        Checked per connection, so one warm connection does not hide another
        that never indexed. Skipped for a connection with a run in flight, one
        whose last run completed with nothing for this user (they see nothing
        there: not a reason to crawl again), and one whose last run ended within
        `_OVERLAY_INDEX_RETRY_S`. Table catalogs only: a file source's catalog
        is not rendered as tables here, so an empty table overlay says nothing
        about it (its sign-in run covers it). Best-effort throughout.
        """
        from datetime import datetime, timedelta
        from sqlalchemy.ext.asyncio import async_sessionmaker
        from app.models.connection import Connection
        from app.models.connection_indexing import ConnectionIndexingStatus
        from app.models.user import User
        from app.models.user_connection_overlay import UserConnectionTable
        from app.services.connection_indexing_service import (
            ConnectionIndexingService, start_member_catalog_sync,
        )

        candidates = [
            str(c.id) for c in (ds.connections or [])
            if str(c.id) in overlay_conn_ids
            and getattr(c, "type", None) not in self._FILE_SOURCE_TYPES
        ]
        if not candidates:
            return
        user_id = str(self.user.id)
        try:
            # Which candidates already have rows: a plain read on the caller's
            # session, in a savepoint so a failure cannot leave its
            # transaction aborted (Postgres) for the rest of the build.
            async with self.db.begin_nested():
                have = set((await self.db.execute(
                    select(UserDataSourceTable.connection_id).where(
                        UserDataSourceTable.data_source_id == str(ds.id),
                        UserDataSourceTable.user_id == user_id,
                        UserDataSourceTable.is_accessible == True,
                        or_(
                            UserDataSourceTable.connection_id.in_(candidates),
                            UserDataSourceTable.connection_id.is_(None),
                        ),
                    ).distinct()
                )).scalars().all())
        except Exception:
            logger.warning("schema_context: overlay lookup failed for data source %s", ds.id, exc_info=True)
            return
        # Rows written before overlays were connection-aware carry no
        # connection; on a single-connection agent they ARE that connection's
        # catalog (same rule as `_warm_user_overlay_if_empty`).
        if None in have and len(overlay_conn_ids) == 1:
            return
        unbuilt = [cid for cid in candidates if cid not in {str(r) for r in have if r}]
        if not unbuilt:
            return
        indexing = ConnectionIndexingService()
        try:
            # Run bookkeeping on a separate session: `start` commits.
            factory = async_sessionmaker(self.db.bind, class_=AsyncSession, expire_on_commit=False)
            async with factory() as s:
                user = None
                for cid in unbuilt:
                    if await indexing.get_active(s, cid, user_id=user_id) is not None:
                        continue
                    latest = await indexing.get_latest(s, cid, user_id=user_id)
                    if latest is not None:
                        if latest.status == ConnectionIndexingStatus.COMPLETED.value:
                            # Completed with no connection-level rows either: the
                            # member sees nothing there. With some, the run's
                            # results never reached this agent (e.g. it was
                            # linked afterwards), so index again.
                            has_rows = (await s.execute(
                                select(UserConnectionTable.id).where(
                                    UserConnectionTable.connection_id == cid,
                                    UserConnectionTable.user_id == user_id,
                                    UserConnectionTable.is_accessible == True,
                                ).limit(1)
                            )).first() is not None
                            if not has_rows:
                                continue
                        ended = latest.finished_at or latest.created_at
                        if ended is not None and datetime.utcnow() - ended < timedelta(seconds=self._OVERLAY_INDEX_RETRY_S):
                            continue
                    conn = (await s.execute(
                        select(Connection).options(selectinload(Connection.data_sources)).where(Connection.id == cid)
                    )).scalar_one_or_none()
                    user = user or await s.get(User, user_id)
                    if conn is None or user is None:
                        continue
                    await start_member_catalog_sync(s, conn, user, supersede=False)
        except Exception:
            logger.warning("schema_context: could not start member catalog runs for data source %s", ds.id, exc_info=True)

    async def build(
        self,
        with_stats: bool = True,
        top_k: Optional[int] = None,
        *,
        data_source_ids: Optional[List[str]] = None,
        connection_ids: Optional[List[str]] = None,
        table_names: Optional[List[str]] = None,
        name_patterns: Optional[List[str]] = None,
        active_only: bool = True,
        sort: str = "score",  # "score" | "usage" | "centrality" | "alpha"
        split_file_scopes: bool = True,
    ) -> TablesSchemaContext:
        """Return TablesSchemaContext with optional filtering and sorting.

        Args:
            with_stats: Include usage statistics for tables.
            top_k: Limit number of tables returned.
            data_source_ids: Filter to specific data sources.
            connection_ids: Filter to specific connections (UUID strings).
            table_names: Filter to specific table names (exact match).
            name_patterns: Filter tables by regex patterns.
            active_only: If True (default), only return active tables. If False, include inactive.
            sort: Sort order for tables.
            split_file_scopes: If True (default), file-source connections render
                as scope descriptors and their per-file rows leave `tables`.
                False keeps them as tables (for callers resolving a table by id).
        """
        if getattr(self.organization, "withhold_unverified_company_content", False) is True:
            return await self._company_schema(data_source_ids, connection_ids, table_names, name_patterns, top_k)
        ds_sections: List[TablesSchemaContext.DataSource] = []

        ds_filter = set(str(x) for x in (data_source_ids or [])) if data_source_ids else None
        for ds in self.data_sources:
            if ds_filter and str(ds.id) not in ds_filter:
                continue
            # Stats keyed by the row they belong to, falling back to the
            # lowercased name only for rows written before `datasource_table_id`
            # existed. Name alone is not an identity: a custom table `album`
            # and a source table `Album` are different relations that folded
            # into one bucket, so the planner was shown one relation's usage on
            # the other — and usage is an input it ranks tables by.
            stats_by_id: Dict[str, TableStats] = {}
            stats_map: Dict[str, TableStats] = {}
            if with_stats:
                res = await self.db.execute(
                    select(TableStats).where(
                        TableStats.report_id == None,
                        TableStats.data_source_id == str(ds.id),
                    )
                )
                for s in res.scalars().all():
                    if s.datasource_table_id:
                        stats_by_id[str(s.datasource_table_id)] = s
                    else:
                        stats_map[(s.table_fqn or '').lower()] = s

            # Canonical (org-level) source - load with connection relationships
            ds_tables_query = (
                select(DataSourceTable)
                .options(
                    selectinload(DataSourceTable.connection_table)
                    .selectinload(ConnectionTable.connection)
                )
                .where(DataSourceTable.datasource_id == str(ds.id))
            )
            # Push active filter into SQL to avoid loading thousands of inactive rows
            if active_only:
                ds_tables_query = ds_tables_query.where(DataSourceTable.is_active == True)
            # Apply connection filter if provided
            if connection_ids:
                conn_id_set = set(str(x) for x in connection_ids)
                ds_tables_query = ds_tables_query.join(
                    ConnectionTable, DataSourceTable.connection_table_id == ConnectionTable.id
                ).where(ConnectionTable.connection_id.in_(conn_id_set))
            ds_tables_result = await self.db.execute(ds_tables_query)
            ds_tables = ds_tables_result.scalars().all()
            canonical_by_name: Dict[str, DataSourceTable] = {getattr(t, 'name', ''): t for t in ds_tables}

            # Choose the source PER CONNECTION. auth_policy, the token and the
            # catalog all belong to a connection, not to the agent, so one
            # verdict for the whole data source is wrong on any agent with more
            # than one connection — and `connections[0]` decided which way it
            # was wrong. A delegated connection sorting first replaced the whole
            # catalog with an overlay that describes only that connection, so
            # the agent lost every other connection's tables and told users it
            # had one connection when it had three. A delegated connection
            # sorting second skipped scoping altogether, putting another user's
            # delegated tables into this user's prompt.
            #
            #   overlay → this user's own token on that connection: their
            #             per-user overlay rows (which also carry column masking)
            #   open    → system_only, or service-account/admin: canonical rows
            #   denied  → delegated with no proven access: nothing
            #
            # The classification is DataSourceService.classify_connection_access,
            # the same one the tables selector scopes with, so the agent reasons
            # over exactly the tables the user can see in the UI.
            from app.services.data_source_service import DataSourceService as _DSS
            open_conn_ids, overlay_conn_ids, denied_conn_ids = (
                await _DSS().classify_connection_access(self.db, ds, self.user)
            )
            if connection_ids:
                _requested = set(str(x) for x in connection_ids)
                open_conn_ids = [c for c in open_conn_ids if c in _requested]
                overlay_conn_ids = [c for c in overlay_conn_ids if c in _requested]
                denied_conn_ids = [c for c in denied_conn_ids if c in _requested]
            use_overlay = bool(overlay_conn_ids)
            # Unlinked canonical rows have no connection to classify. Keep the
            # historical allowance (they are legacy name-keyed rows) only while
            # nothing is restricted; once a delegated connection is in play they
            # are served through the overlay branch instead, so one user's
            # discovered tables stop reaching another user's prompt.
            _restricted = bool(overlay_conn_ids or denied_conn_ids)

            def _row_is_open(t, _open=frozenset(open_conn_ids), _restricted=_restricted):
                """Does this canonical row belong to a connection served
                canonically (rather than through this user's overlay)?"""
                ct = getattr(t, 'connection_table', None)
                cid = str(ct.connection_id) if ct is not None and getattr(ct, 'connection_id', None) else None
                if cid is not None:
                    return cid in _open
                meta = getattr(t, 'metadata_json', None)
                discovered = meta.get('discovered_connection_id') if isinstance(meta, dict) else None
                if discovered:
                    # A delegated user's own discovery: served by the overlay
                    # branch for that user, and withheld from everyone else.
                    return str(discovered) in _open
                return not _restricted

            # Normalize into a common shape for downstream rendering
            # Each entry: { name, columns: [{name,dtype}], pks: [{name,dtype}], fks: [fk], metadata_json, metrics, is_active }
            normalized: List[Dict[str, Any]] = []
            # Connections whose tables we withhold because the connection is
            # flagged unhealthy (Connection.is_active is False). Collected so the
            # renderer can keep the data source and flag them, instead of the
            # source silently vanishing when one of several connections is down.
            unhealthy_conns: Dict[str, Dict[str, Any]] = {}

            if use_overlay:
                # Only the three fields the build reads (identity, name, link),
                # not whole ORM rows: this is one row per table the user can
                # reach, and materializing tens of thousands of entities was
                # most of the build's time on a large delegated catalog.
                _overlay_cols = (
                    UserDataSourceTable.id,
                    UserDataSourceTable.table_name,
                    UserDataSourceTable.data_source_table_id,
                )
                overlays_q = await self.db.execute(
                    select(*_overlay_cols).where(
                        UserDataSourceTable.data_source_id == str(ds.id),
                        UserDataSourceTable.user_id == str(self.user.id),
                        UserDataSourceTable.is_accessible == True,
                        # Only the connections this user actually runs delegated
                        # on. A NULL connection_id predates connection-aware
                        # overlays (or the migration could not attribute it):
                        # unknown provenance, which is not permission. While a
                        # connection on this agent is DENIED, such a row may be
                        # that connection's, so being authorized on a different
                        # one does not justify it — same rule as the tables
                        # selector (`_overlay_connection_predicate`).
                        _DSS._overlay_connection_predicate(
                            overlay_conn_ids, denied_conn_ids
                        ),
                    )
                )
                overlay_tables = overlays_q.all()
                from app.services.connection_identity import supports_user_kerberos_sso
                _kerberos = any(supports_user_kerberos_sso(c) for c in (ds.connections or []))
                if not overlay_tables and _kerberos:
                    # Kerberos has no OAuth callback to initialize a user's
                    # catalog. Discover on first prompt under the verified
                    # caller identity; never substitute the service catalog.
                    from app.services.data_source_service import DataSourceService
                    await DataSourceService().get_user_data_source_schema(
                        db=self.db, data_source=ds, user=self.user,
                    )
                    overlay_tables = (await self.db.execute(
                        select(*_overlay_cols).where(
                            UserDataSourceTable.data_source_id == str(ds.id),
                            UserDataSourceTable.user_id == str(self.user.id),
                            UserDataSourceTable.is_accessible == True,
                        )
                    )).all()
                elif not _kerberos:
                    # A member who saved a token or login but whose catalog
                    # was never indexed (credentials saved before sign-in
                    # started a sync, or that sync failed) would otherwise
                    # face an agent with no tables from that connection until
                    # they press Re-index. Start that run in the background.
                    await self._start_unbuilt_overlay_runs(ds, overlay_conn_ids)
                # Every table this user can actually see. Relationships are read
                # from the canonical row, which was indexed by a broader
                # identity, so one can point at a table absent from this user's
                # catalog — which both discloses that the table exists and hands
                # the agent a join target it cannot query.
                visible_table_names = {
                    (getattr(ot, 'table_name', '') or '') for ot in overlay_tables
                }

                # Canonical enrichment lookup for the overlay tables, WITHOUT the
                # active filter. For a user_required source the canonical catalog
                # is built by the service principal, which by design has no access
                # to a delegated dataset — so its canonical row is typically
                # inactive or absent (see canonical_by_name, filtered to
                # is_active==True). The overlay's is_accessible flag is the real
                # per-user access authority here; the canonical row is used only
                # to enrich column/relationship descriptors, so load it directly
                # by name regardless of is_active rather than dropping the table.
                overlay_names = [n for n in visible_table_names if n]
                canonical_all_by_name: Dict[str, "DataSourceTable | _CanonicalRef"] = dict(canonical_by_name)
                # Canonical rows by id as well: an overlay row is linked to its
                # canonical row by `data_source_table_id` (matched on dataset /
                # table identity at sync time), and the two can carry different
                # display names — a renamed Power BI dataset keeps the
                # service-principal-indexed canonical name while the user's
                # overlay shows the new one. The id link is the authority;
                # the name is only a fallback for unlinked legacy overlays.
                canonical_by_id: Dict[str, "DataSourceTable | _CanonicalRef"] = {
                    str(t.id): t for t in canonical_by_name.values() if getattr(t, 'id', None)
                }
                linked_ids = {
                    str(ot.data_source_table_id)
                    for ot in overlay_tables if getattr(ot, 'data_source_table_id', None)
                }
                missing_ids = [i for i in linked_ids if i not in canonical_by_id]
                def _scoped(q):
                    """Honor the connection_ids contract the main query
                    applies: enrich only from rows on a target connection or
                    unlinked rows (a delegated dataset's canonical row is
                    typically unlinked). Never pull a row owned by another
                    named connection — that would mis-attribute the overlay
                    table."""
                    q = q.where(DataSourceTable.datasource_id == str(ds.id))
                    if connection_ids:
                        conn_id_set = set(str(x) for x in connection_ids)
                        q = (
                            q.outerjoin(
                                ConnectionTable,
                                DataSourceTable.connection_table_id == ConnectionTable.id,
                            )
                            .where(or_(
                                ConnectionTable.connection_id.in_(conn_id_set),
                                DataSourceTable.connection_table_id.is_(None),
                            ))
                        )
                    return q

                if overlay_names or missing_ids:
                    # Resolve on (id, name, is_active) alone. Deciding which
                    # canonical row an overlay maps to, and whether the agent
                    # activated it, needs nothing more — and a user's catalog
                    # is one row per table they can reach, most of which the
                    # gate below drops. Loading every such row whole (JSON
                    # columns plus its connection graph) only to read one flag
                    # dominated the build on a large catalog. The rows that
                    # render are loaded whole after the gate.
                    #
                    # Chunked: both lookups are one entry per table this user
                    # can see. One IN per element blew past the driver's bind
                    # ceiling (32767 on PostgreSQL) and failed the whole schema
                    # build. Ids first: the id link is the authority, so its
                    # rows take the name buckets first, deterministically,
                    # rather than in whatever order one OR query returned them.
                    def _absorb(rows):
                        # DataSourceTable.name is non-null; key directly (avoid
                        # an empty-string bucket collapsing distinct rows).
                        for row in rows:
                            ref = _CanonicalRef(str(row.id), row.name, bool(row.is_active))
                            canonical_all_by_name.setdefault(ref.name, ref)
                            canonical_by_id.setdefault(ref.id, ref)

                    _ref_cols = (DataSourceTable.id, DataSourceTable.name, DataSourceTable.is_active)
                    for chunk in chunked(missing_ids):
                        _absorb((await self.db.execute(
                            _scoped(select(*_ref_cols)).where(DataSourceTable.id.in_(chunk))
                        )).all())
                    # The name is only the fallback for an overlay whose id
                    # link did not resolve (unlinked legacy rows, or a link to
                    # a row outside this scope), so only those names are read.
                    missing_names = sorted({
                        (getattr(ot, 'table_name', '') or '')
                        for ot in overlay_tables
                        if not (
                            getattr(ot, 'data_source_table_id', None)
                            and str(ot.data_source_table_id) in canonical_by_id
                        )
                    } - {''} - set(canonical_all_by_name))
                    for chunk in chunked(missing_names):
                        _absorb((await self.db.execute(
                            _scoped(select(*_ref_cols)).where(DataSourceTable.name.in_(chunk))
                        )).all())

                def _canonical_for(ot, _by_id=canonical_by_id, _by_name=canonical_all_by_name):
                    """The overlay row's canonical row: by id link first, by
                    name for unlinked legacy overlays."""
                    linked = getattr(ot, 'data_source_table_id', None)
                    if linked and str(linked) in _by_id:
                        return _by_id[str(linked)]
                    return _by_name.get(getattr(ot, 'table_name', '') or '')

                # Activation is inherited from the canonical row. The overlay
                # answers "can this user reach the table upstream" (their own
                # credentials); the canonical `is_active` flag answers "did the
                # agent manager select it for this agent". A table has to pass
                # BOTH: a user's broader upstream access must not widen the
                # agent beyond what its manager activated. A user-discovered
                # delegated table gets its canonical row created on sync (see
                # DataSourceService._upsert_user_overlay), so there is always
                # a row to activate in the tables wizard; a row that is still
                # missing is treated as not activated.
                if active_only:
                    overlay_tables = [
                        ot for ot in overlay_tables
                        if bool(getattr(_canonical_for(ot), 'is_active', False))
                    ]
                    # Join targets are restricted to what survives the gate, so
                    # a relationship never points at a table the agent hides.
                    # Relationships name the CANONICAL table, so carry that
                    # name too when it differs from the overlay's.
                    visible_table_names = set()
                    for ot in overlay_tables:
                        visible_table_names.add(getattr(ot, 'table_name', '') or '')
                        _c = _canonical_for(ot)
                        if _c is not None and getattr(_c, 'name', None):
                            visible_table_names.add(_c.name)

                # Load whole only the canonical rows the surviving overlay rows
                # resolved to (descriptors, keys, connection), and swap them in
                # for their references. Same scope as the lookup above.
                _wanted = sorted({
                    c.id for c in (_canonical_for(ot) for ot in overlay_tables)
                    if isinstance(c, _CanonicalRef)
                })
                _full: dict[str, DataSourceTable] = {}
                for chunk in chunked(_wanted):
                    for t in (await self.db.execute(
                        _scoped(select(DataSourceTable).options(
                            selectinload(DataSourceTable.connection_table)
                            .selectinload(ConnectionTable.connection)
                        )).where(DataSourceTable.id.in_(chunk))
                    )).scalars().all():
                        _full[str(t.id)] = t
                if _full:
                    for _map in (canonical_by_id, canonical_all_by_name):
                        for k, v in list(_map.items()):
                            if isinstance(v, _CanonicalRef) and v.id in _full:
                                _map[k] = _full[v.id]

                # Only columns this user can still reach. A sync keeps the row
                # of a column the user lost (is_accessible=False) rather than
                # deleting it, so an unfiltered read put revoked columns back in
                # the prompt. Same rule as read_user_data_source_schema.
                #
                # Read AFTER the activation gate, so only the tables that will
                # render are loaded, and chunked: `overlay_tables` is one row
                # per table this user can see, and a single IN spent one bind
                # parameter per table, failing the build outright past the
                # driver's ceiling (32767 on PostgreSQL) on a large delegated
                # catalog.
                cols_by_table: Dict[str, list[UserDataSourceColumn]] = {}
                for chunk in chunked([str(ot.id) for ot in overlay_tables]):
                    cols_q = await self.db.execute(
                        select(UserDataSourceColumn).where(
                            UserDataSourceColumn.user_data_source_table_id.in_(chunk),
                            UserDataSourceColumn.is_accessible.is_(True),
                        )
                    )
                    for c in cols_q.scalars().all():
                        cols_by_table.setdefault(str(c.user_data_source_table_id), []).append(c)

                for ot in overlay_tables:
                    name = getattr(ot, 'table_name', '') or ''
                    overlay_cols = cols_by_table.get(str(ot.id), [])
                    base = _canonical_for(ot)
                    _base_meta = getattr(base, 'metadata_json', None) if base is not None else None
                    # The overlay decides WHICH columns this user may see; the
                    # canonical row describes WHAT they are. Column descriptors
                    # (measure role, hidden flag, return type) are model-level
                    # facts, identical for every user with access, so they are
                    # read from the canonical table rather than duplicated per
                    # user — one copy to keep fresh instead of one per user.
                    #
                    # Only STRUCTURAL keys are carried across. Free text
                    # (descriptions, measure expressions) can name tables the
                    # user cannot see, and the canonical row was indexed by a
                    # system identity with broader access, so it stays behind.
                    #
                    # NOTE: do NOT use getattr(c, 'metadata') — c is a SQLAlchemy
                    # ORM instance whose `.metadata` is the declarative MetaData
                    # registry, not column metadata. It would fail PromptTableColumn
                    # validation and abort the whole schema build.
                    canonical_cols = {
                        (col.get("name") or ""): col
                        for col in (getattr(base, 'columns', None) or [])
                        if isinstance(col, dict)
                    } if base is not None else {}
                    columns = []
                    for c in overlay_cols:
                        col_name = getattr(c, 'column_name', '')
                        canon = canonical_cols.get(col_name) or {}
                        canon_meta = canon.get("metadata")
                        safe_meta = None
                        if isinstance(canon_meta, dict):
                            safe_meta = {
                                k: canon_meta[k]
                                for k in ("role", "kind", "hidden", "is_partition",
                                          "relationship_key", "returns", "format_string",
                                          "data_category", "display_folder", "sort_by_column",
                                          "summarize_by", "contents", "from_form",
                                          "additive", "additive_reason", "source")
                                if k in canon_meta
                            } or None
                        columns.append({
                            "name": col_name,
                            # A measure carries no data_type in the overlay; fall
                            # back to the canonical dtype so it still renders as
                            # a measure rather than an untyped column.
                            "dtype": getattr(c, 'data_type', None) or canon.get("dtype"),
                            # Free text stays behind (see above), but a column
                            # TITLE a connector records as structured metadata
                            # (Priority's form-column label, identical for every
                            # user who can open the form) is carried across.
                            "description": _fixed_column_title(_base_meta, canon_meta),
                            "metadata": safe_meta,
                        })
                    # Reported activation is the canonical flag (already gated
                    # above when active_only; with active_only=False inactive
                    # rows are emitted and flagged, mirroring the system path).
                    canonical_is_active = bool(getattr(base, 'is_active', False)) if base is not None else False
                    pks = getattr(base, 'pks', []) if base is not None else []
                    fks = [
                        fk for fk in (getattr(base, 'fks', None) or [])
                        if (fk.get('references_name') if isinstance(fk, dict) else None)
                        in visible_table_names
                    ] if base is not None else []
                    # Columns the agent manager hid for this agent. Applied on
                    # top of the user's own access: a delegated user sees the
                    # intersection of what they can reach and what the agent
                    # exposes, never more than either.
                    excluded = getattr(base, 'excluded_columns', None) if base is not None else None
                    columns = filter_columns(columns, excluded)
                    pks = filter_columns(pks, excluded)
                    fks = filter_fks(fks, excluded)
                    metadata_json = _strip_client_only_metadata(_redact_source_metadata(
                        getattr(base, 'metadata_json', None) if base is not None else None
                    ))
                    # Extract connection info from the base table
                    conn_id = None
                    conn_name = None
                    conn_type = None
                    conn_is_active = True
                    is_cached = False
                    cached_as_of = None
                    cached_next_refresh = None
                    cached_description = None
                    if base is not None and getattr(base, 'connection_table', None):
                        ct = base.connection_table
                        (is_cached, cached_as_of, cached_next_refresh,
                         cached_description) = _cached_meta_for(ct)
                        if getattr(ct, 'connection', None):
                            conn_id = str(ct.connection.id)
                            conn_name, conn_type = _connection_identity_for(ct, ct.connection)
                            conn_is_active = bool(getattr(ct.connection, 'is_active', True))
                    # Skip tables whose backing connection is flagged unhealthy.
                    # Connection.is_active is a cached reachability flag; a dead
                    # connection has no client (see construct_clients), so showing
                    # its tables would invite the model to query a source it
                    # cannot reach. Record it so the source is flagged (and kept)
                    # rather than silently emptied.
                    if active_only and not conn_is_active:
                        if conn_id:
                            unhealthy_conns.setdefault(conn_id, {
                                "name": conn_name, "type": conn_type,
                                "since": _since_stamp(getattr(ct, 'connection', None)),
                            })
                        continue

                    normalized.append({
                        "name": name,
                        "table_id": str(base.id) if base is not None else None,
                        "columns": columns,
                        "pks": pks,
                        "fks": fks,
                        "metadata_json": metadata_json,
                        "centrality_score": getattr(base, 'centrality_score', None) if base is not None else None,
                        "richness": getattr(base, 'richness', None) if base is not None else None,
                        "degree_in": getattr(base, 'degree_in', None) if base is not None else None,
                        "degree_out": getattr(base, 'degree_out', None) if base is not None else None,
                        "entity_like": getattr(base, 'entity_like', None) if base is not None else None,
                        "excluded_columns": excluded or None,
                        "is_active": canonical_is_active,
                        "connection_id": conn_id,
                        "connection_name": conn_name,
                        "connection_type": conn_type,
                        "is_cached": is_cached,
                        "cached_as_of": cached_as_of,
                        "cached_next_refresh": cached_next_refresh,
                        "description": cached_description,
                    })
            # Canonical rows for the OPEN connections. This runs ALONGSIDE the
            # overlay branch above rather than instead of it — that either/or is
            # exactly what dropped a mixed agent's warehouse tables the moment
            # the caller had their own token on its Power BI connection.
            _canonical_rows = [t for t in ds_tables if _row_is_open(t)]
            if _canonical_rows:
                for t in _canonical_rows:
                    table_is_active = bool(getattr(t, 'is_active', False))
                    # Skip inactive tables when active_only is True
                    if active_only and not table_is_active:
                        continue
                    excluded = getattr(t, 'excluded_columns', None)
                    columns = [{"name": col.get("name"), "dtype": col.get("dtype", "unknown"), "description": col.get("description"), "metadata": col.get("metadata")} for col in filter_columns(getattr(t, 'columns', []) or [], excluded)]

                    # Extract connection info
                    conn_id = None
                    conn_name = None
                    conn_type = None
                    conn_is_active = True
                    is_cached = False
                    cached_as_of = None
                    cached_next_refresh = None
                    cached_description = None
                    if getattr(t, 'connection_table', None):
                        ct = t.connection_table
                        (is_cached, cached_as_of, cached_next_refresh,
                         cached_description) = _cached_meta_for(ct)
                        if getattr(ct, 'connection', None):
                            conn_id = str(ct.connection.id)
                            conn_name, conn_type = _connection_identity_for(ct, ct.connection)
                            conn_is_active = bool(getattr(ct.connection, 'is_active', True))
                    # Skip tables whose backing connection is flagged unhealthy
                    # (mirrors construct_clients, which builds no client for it).
                    # Record it so the source is flagged (and kept) rather than
                    # silently emptied when a sibling connection is still live.
                    if active_only and not conn_is_active:
                        if conn_id:
                            unhealthy_conns.setdefault(conn_id, {
                                "name": conn_name, "type": conn_type,
                                "since": _since_stamp(getattr(ct, 'connection', None)),
                            })
                        continue

                    normalized.append({
                        "name": getattr(t, 'name', ''),
                        "table_id": str(t.id) if getattr(t, 'id', None) else None,
                        "columns": columns,
                        "pks": filter_columns(getattr(t, 'pks', []) or [], excluded),
                        "fks": filter_fks(getattr(t, 'fks', []) or [], excluded),
                        "excluded_columns": excluded or None,
                        "metadata_json": _strip_client_only_metadata(getattr(t, 'metadata_json', None)),
                        "centrality_score": getattr(t, 'centrality_score', None),
                        "richness": getattr(t, 'richness', None),
                        "degree_in": getattr(t, 'degree_in', None),
                        "degree_out": getattr(t, 'degree_out', None),
                        "entity_like": getattr(t, 'entity_like', None),
                        "is_active": table_is_active,
                        "connection_id": conn_id,
                        "connection_name": conn_name,
                        "connection_type": conn_type,
                        "is_cached": is_cached,
                        "cached_as_of": cached_as_of,
                        "cached_next_refresh": cached_next_refresh,
                        "description": cached_description,
                    })

            _prune_unresolvable_fks(normalized)

            # Batch-query instruction reference counts for all tables in this data source
            instruction_ref_counts: Dict[str, int] = {}
            table_ids_for_ref = [item["table_id"] for item in normalized if item.get("table_id")]
            if table_ids_for_ref:
                try:
                    # Chunked: one id per rendered table, so a single IN failed
                    # past the driver's bind ceiling on a large catalog — and
                    # the failure was swallowed below, silently dropping the
                    # counts the planner ranks tables by.
                    for chunk in chunked(table_ids_for_ref):
                        ref_count_result = await self.db.execute(
                            select(
                                InstructionReference.object_id,
                                func.count(InstructionReference.id)
                            ).where(
                                and_(
                                    InstructionReference.object_type == 'datasource_table',
                                    InstructionReference.object_id.in_(chunk),
                                    InstructionReference.deleted_at.is_(None),
                                )
                            ).group_by(InstructionReference.object_id)
                        )
                        for object_id, count in ref_count_result.all():
                            instruction_ref_counts[str(object_id)] = count
                except Exception:
                    pass  # Non-critical - continue without counts

            # Common rendering and scoring
            scored: List[tuple[float, PromptTable]] = []
            tables: List[PromptTable] = []
            for item in normalized:
                columns = [
                    PromptTableColumn(name=c.get("name"), dtype=c.get("dtype"), description=c.get("description"), metadata=c.get("metadata"))
                    for c in (item.get("columns") or [])
                ]
                pks = [
                    PromptTableColumn(name=pk.get("name"), dtype=pk.get("dtype"))
                    for pk in (item.get("pks") or [])
                ]
                fks = [
                    PromptForeignKey(
                        column=PromptTableColumn(name=fk.get('column', {}).get('name'), dtype=fk.get('column', {}).get('dtype')),
                        references_name=fk.get('references_name'),
                        references_column=PromptTableColumn(name=fk.get('references_column', {}).get('name'), dtype=fk.get('references_column', {}).get('dtype')),
                    )
                    for fk in (item.get("fks") or [])
                ]

                tbl = PromptTable(
                    id=item.get("table_id"),
                    name=item.get("name", ""),
                    columns=columns,
                    pks=pks,
                    fks=fks,
                    is_active=bool(item.get("is_active", False)),  # Default False for safety
                    description=item.get("description"),
                    connection_id=item.get("connection_id"),
                    connection_name=item.get("connection_name"),
                    connection_type=item.get("connection_type"),
                    is_cached=bool(item.get("is_cached")),
                    cached_as_of=item.get("cached_as_of"),
                    cached_next_refresh=item.get("cached_next_refresh"),
                    centrality_score=item.get("centrality_score"),
                    richness=item.get("richness"),
                    degree_in=item.get("degree_in"),
                    degree_out=item.get("degree_out"),
                    entity_like=item.get("entity_like"),
                    metadata_json=item.get("metadata_json"),
                    referenced_instructions_count=instruction_ref_counts.get(item.get("table_id", ""), None) or None,
                    excluded_columns=item.get("excluded_columns"),
                )

                if with_stats:
                    table_id = str(item.get("table_id") or "")
                    s = stats_by_id.get(table_id)
                    if s is None and table_id not in stats_by_id:
                        s = stats_map.get((item.get("name", "") or '').lower())
                    if s:
                        usage_count = int(s.usage_count or 0)
                        success_count = int(s.success_count or 0)
                        failure_count = int(s.failure_count or 0)
                        weighted_usage_count = float(s.weighted_usage_count or 0.0)
                        pos_feedback_count = int(s.pos_feedback_count or 0)
                        neg_feedback_count = int(s.neg_feedback_count or 0)
                        last_used_at = s.last_used_at.isoformat() if s.last_used_at else None
                        last_feedback_at = s.last_feedback_at.isoformat() if s.last_feedback_at else None
                        success_rate = (success_count / max(1, usage_count)) if usage_count > 0 else 0.0
                        from datetime import datetime, timezone
                        now = datetime.now(timezone.utc)
                        if s.last_used_at:
                            age_days = max(0.0, (now - s.last_used_at.replace(tzinfo=timezone.utc)).total_seconds() / 86400.0)
                        else:
                            age_days = 365.0
                        recency = pow(2.718281828, -age_days / 14.0)
                        usage_signal = (weighted_usage_count)**0.5
                        feedback_signal = (float(s.weighted_pos_feedback or 0.0) - float(s.weighted_neg_feedback or 0.0))
                        structural_signal = (float(item.get("centrality_score") or 0.0) + float(item.get("richness") or 0.0) + (0.5 if item.get("entity_like") else 0.0))
                        score = 0.35 * (usage_signal * recency) + 0.25 * success_rate + 0.2 * feedback_signal + 0.2 * structural_signal - 0.2 * (failure_count**0.5)
                        tbl.usage_count = usage_count
                        tbl.success_count = success_count
                        tbl.failure_count = failure_count
                        tbl.weighted_usage_count = weighted_usage_count
                        tbl.pos_feedback_count = pos_feedback_count
                        tbl.neg_feedback_count = neg_feedback_count
                        tbl.last_used_at = last_used_at
                        tbl.last_feedback_at = last_feedback_at
                        tbl.success_rate = round(success_rate, 4)
                        tbl.score = float(round(score, 6))
                        scored.append((tbl.score or 0.0, tbl))
                    else:
                        structural_signal = (float(item.get("centrality_score") or 0.0) + float(item.get("richness") or 0.0) + (0.5 if item.get("entity_like") else 0.0))
                        score = 0.1 * structural_signal
                        tbl.score = float(round(score, 6))
                        scored.append((tbl.score or 0.0, tbl))
                else:
                    tables.append(tbl)

            # Default ordering by composite score when stats are present
            if with_stats:
                scored.sort(key=lambda x: x[0], reverse=True)
                tables = [t for (_, t) in scored]

            # Apply alternate sorts if requested
            try:
                if sort == "alpha":
                    tables.sort(key=lambda t: (t.name or '').lower())
                elif sort == "usage":
                    tables.sort(key=lambda t: (getattr(t, 'weighted_usage_count', 0.0) or 0.0, getattr(t, 'usage_count', 0) or 0), reverse=True)
                elif sort == "centrality":
                    def _cent(t):
                        di = float(getattr(t, 'degree_in', 0.0) or 0.0)
                        do = float(getattr(t, 'degree_out', 0.0) or 0.0)
                        cs = float(getattr(t, 'centrality_score', 0.0) or 0.0)
                        return di + do + cs
                    tables.sort(key=_cent, reverse=True)
            except Exception:
                pass

            # Apply table-level filters (name matching only - active filtering already done above)
            if table_names or name_patterns:
                name_set = set((table_names or []))
                # name_patterns carry model-written regex (describe_tables,
                # create_widget) — matched with a timeout, never stdlib re.
                patterns = compile_bounded_all(name_patterns)
                def _match(n: str) -> bool:
                    if name_set and n in name_set:
                        return True
                    for rp in patterns:
                        if rp.search(n or ''):
                            return True
                    return (not name_set) and (not patterns)
                filtered = []
                for t in tables:
                    if not _match(getattr(t, 'name', '')):
                        continue
                    filtered.append(t)
                tables = filtered

            # Pull file-source connections OUT of the table pool: they render as
            # compact scope descriptors, not per-file <table> rows — so they
            # never consume the top_k budget or bloat the prompt.
            if split_file_scopes:
                file_scopes, tables = self._build_file_scopes(ds, tables)
                await self._stamp_index_times(file_scopes)
                await self._stamp_slack_scopes(ds, file_scopes)
            else:
                file_scopes = []

            tables = _cached_first(tables)

            # Apply top_k cap last (to the remaining structured tables only)
            if top_k is not None and top_k > 0:
                tables = _cap_keeping_cached(tables, top_k)

            # Column cap: stamp the budget on every table and rank
            # the columns of the wide ones that will be rendered. Runs after
            # every column filter above (excluded_columns, per-user overlay),
            # so it only ever narrows what this user may already see.
            await self._rank_wide_table_columns(
                tables, with_stats=with_stats, top_k=top_k,
                filtered=bool(table_names or name_patterns),
            )

            # Query MCP tools for this data source's MCP/custom_api connections
            mcp_tools = [] if self.hide_mcp_tools else await self._build_mcp_tools(ds)

            ds_sections.append(
                TablesSchemaContext.DataSource(
                    info=DataSourceSummarySchema(
                        id=str(ds.id),
                        name=ds.name,
                        # Support both Pydantic schemas (ds.type) and ORM objects (ds.connections[0].type)
                        type=getattr(ds, 'type', None) or (ds.connections[0].type if getattr(ds, 'connections', None) else None),
                        # Prefer the richer human-written description when available; fallback to context
                        context=(getattr(ds, 'description', None) or getattr(ds, 'context', None)),
                        # Manager-set publishing lifecycle (published/draft/disabled).
                        publish_status=getattr(ds, 'publish_status', None),
                        # Reliability-loop lifecycle (ok/training/development) — a
                        # published source can still be "training", which sets a
                        # distinct clarify posture in the planner prompt.
                        reliability_status=getattr(ds, 'reliability_status', None),
                    ),
                    tables=tables,
                    mcp_tools=mcp_tools,
                    file_scopes=file_scopes,
                    browser_scope=self._browser_scope(ds),
                    # ORM rows always carry `connections`; a caller passing a
                    # shape without it is not claiming the agent has none.
                    # Standing context only: a lookup filtered to tables or
                    # connections is not asking about this agent.
                    no_connections=(
                        hasattr(ds, 'connections') and not (ds.connections or [])
                        and not (table_names or name_patterns or connection_ids)
                    ),
                    # Only flag connections as unavailable when at least one other
                    # connection is live — if EVERY connection is down the source
                    # renders nothing and is dropped as before (an all-dead agent
                    # has nothing to offer). This is what keeps "some ok, some not"
                    # showing the ok ones and marking the not-ok ones.
                    unhealthy_connections=(
                        list(unhealthy_conns.values())
                        if (tables or file_scopes) else []
                    ),
                )
            )

        # Built-in history is available in training and authenticated MCP contexts.
        if (self.mode == "training" or self.include_bow_history) and self.user is not None and not connection_ids:
            from app.core.console_access import resolve_console_scope
            from app.services.bow_source_service import catalog, column_type
            from app.schemas.bow_source_schema import SOURCE_ID
            from app.data_sources.clients.bow_client import BowClient
            try:
                await resolve_console_scope(self.db, self.organization, self.user)
                bow_allowed = True
            except Exception:
                bow_allowed = False
            if bow_allowed and (not ds_filter or SOURCE_ID in ds_filter):
                bow_tables = []
                bow_patterns = compile_bounded_all(name_patterns)
                for name, columns in catalog().items():
                    if table_names and name not in table_names:
                        continue
                    if name_patterns and not any(p.search(name) for p in bow_patterns):
                        continue
                    bow_tables.append(PromptTable(
                        name=name, columns=[PromptTableColumn(name=c, dtype=column_type(c)) for c in columns],
                        pks=[], fks=[], connection_name="bow", connection_type="bow",
                        description="One row per " + ("run" if name == "bow.runs" else "tool call") + ". " + BowClient.description,
                    ))
                ds_sections.append(TablesSchemaContext.DataSource(
                    info=DataSourceSummarySchema(id=SOURCE_ID, name="BOW", type="bow", context=BowClient.description_for(getattr(self.report, "id", None))),
                    tables=bow_tables,
                ))

        # Agent Lists: bow.<agent>.lists.<list> tables, in every mode, for lists
        # on this report's agents that the user can view. Not gated on
        # connection_ids: a list belongs to the agent, not to a connection, so a
        # files-only agent (sharepoint/network_dir) or a connection-scoped
        # rebuild must still see the lists it can read back.
        if self.user is not None:
            try:
                await self._append_list_tables(ds_sections, ds_filter, table_names, name_patterns)
            except Exception as exc:
                logger.warning("agent list tables skipped: %s", exc)

        return await self._apply_reader_view(TablesSchemaContext(data_sources=ds_sections))

    async def _apply_reader_view(self, context):
        """Connections with live access rules show the reader only the tables that
        have a rule and the columns it lets them see (app/services/access_rule_views)."""
        from app.services.access_rule_views import reader_view

        org_id = getattr(self.organization, "id", None)
        if org_id is None:
            return context
        view = await reader_view(self.db, org_id, self.user)
        if not view.active:
            return context
        for section in context.data_sources or []:
            kept = []
            for table in section.tables or []:
                cid = getattr(table, "connection_id", None)
                if cid is None or not view.is_protected(cid):
                    kept.append(table)
                    continue
                section.access_rules = True
                columns = view.keep(cid, getattr(table, "name", ""), list(getattr(table, "columns", None) or []))
                if columns is None:
                    continue
                table.columns = columns
                kept.append(table)
            section.tables = kept
        return context

    async def _company_schema(self, source_ids, connection_ids, names, patterns, top_k):
        """Only selected physical names and column types can enter protected schema context."""
        from app.models.connection import Connection
        from app.services.fabric_company_policy import effective_policy, policy_identity

        sections = []
        for source in self.data_sources:
            if source_ids and str(source.id) not in source_ids:
                continue
            stmt = (select(Connection.id, Connection.name, Connection.type, Connection.active_company_policy,
                           ConnectionTable.name, ConnectionTable.columns, DataSourceTable.excluded_columns)
                    .select_from(DataSourceTable)
                    .join(ConnectionTable, ConnectionTable.id == DataSourceTable.connection_table_id)
                    .join(Connection, Connection.id == ConnectionTable.connection_id)
                    .where(DataSourceTable.datasource_id == source.id, DataSourceTable.is_active.is_(True),
                           Connection.organization_id == self.organization.id,
                           Connection.active_company_policy.is_not(None),
                           ConnectionTable.deleted_at.is_(None), DataSourceTable.deleted_at.is_(None))
                    .order_by(ConnectionTable.name))
            if connection_ids:
                stmt = stmt.where(Connection.id.in_(connection_ids))
            if names:
                stmt = stmt.where(ConnectionTable.name.in_(names))
            tables = []
            regexes = compile_bounded_all(patterns or [])
            employees = {}
            mappings = {}
            for cid, connection, connection_type, policy, name, columns, excluded in (await self.db.execute(stmt)).all():
                if cid not in mappings:
                    resolved = (await effective_policy(self.db, cid, connection_type, policy)).policy
                    mappings[cid] = (resolved, {r.table: r for r in resolved.tables})
                mapping, rules = mappings[cid]
                rule = rules.get(name)
                if rule is None:
                    continue
                if patterns and not any(pattern.search(name) for pattern in regexes):
                    continue
                if rule.columns is not None:
                    if cid not in employees:
                        try:
                            employees[cid] = await policy_identity(self.db, self.organization.id, self.user, mapping)
                        except ValueError:
                            employees[cid] = None
                    if not employees[cid]:
                        continue
                    visible = set(rule.visible_columns(*employees[cid]))
                    columns = [c for c in columns or [] if c.get("name") in visible]
                    if not columns:
                        continue
                fields = [PromptTableColumn(name=c["name"], dtype=c.get("dtype"))
                          for c in filter_columns(columns or [], excluded_column_set(excluded))]
                tables.append(PromptTable(name=name, columns=fields, pks=[], fks=[], connection_id=str(cid),
                                          connection_name=connection, connection_type=connection_type))
            if tables:
                sections.append(TablesSchemaContext.DataSource(
                    info=DataSourceSummarySchema(id=str(source.id), name=source.name, type=tables[0].connection_type),
                    tables=tables[:top_k] if top_k else tables))
        return TablesSchemaContext(data_sources=sections)

    # Upper bound set by the run's context profile (app.ai.context_profiles):
    # slim and compact show fewer columns of a wide table in full. None = the
    # org setting alone decides.
    column_budget_cap: Optional[int] = None

    def _column_budget(self) -> int:
        budget = self._org_column_budget()
        cap = self.column_budget_cap
        if isinstance(cap, int) and cap > 0 and budget > cap:
            return cap
        return budget

    def _org_column_budget(self) -> int:
        from app.ai.context.column_ranking import DEFAULT_COLUMN_BUDGET
        try:
            if self.organization_settings is not None:
                v = self.organization_settings.get_config("top_k_schema_columns")
                v = v.value if hasattr(v, "value") else v
                if isinstance(v, (int, float)):
                    return int(v)
        except Exception:
            pass
        return DEFAULT_COLUMN_BUDGET

    def _top_k_hint(self) -> int:
        try:
            if self.organization_settings is not None:
                v = self.organization_settings.get_config("top_k_schema")
                v = v.value if hasattr(v, "value") else v
                if isinstance(v, (int, float)) and v > 0:
                    return int(v)
        except Exception:
            pass
        return 10

    async def _rank_wide_table_columns(self, tables, *, with_stats: bool, top_k: Optional[int], filtered: bool) -> None:
        """Rank the columns of wide tables (more columns than the budget).

        Bounded on purpose: usage is loaded only for the wide tables that the
        planner render will show in full (the top-k by table score, plus cached
        relations), or for every matched table on a filtered build
        (describe_tables / create_data name patterns). A few bounded queries for
        the column stats and the instruction column references (chunked under
        the driver's bind-parameter ceiling) — so the cost does not grow with
        ``column_stats`` rows elsewhere in the org or with the size of the catalog. Tables outside that set
        rank structurally, lazily, if a render ever reaches them.
        """
        from app.ai.context.column_ranking import rank_table_columns
        from app.data_sources.routines import is_routine

        budget = self._column_budget()
        for t in tables:
            t.column_budget = budget
        if budget <= 0 or not with_stats:
            return
        wide = [t for t in tables if len(t.columns or []) > budget and not is_routine(t)]
        if not wide:
            return
        if not filtered:
            k = top_k if (top_k is not None and top_k > 0) else self._top_k_hint()
            render_ids = {id(t) for t in tables[:k]} | {id(t) for t in tables if getattr(t, "is_cached", False)}
            wide = [t for t in wide if id(t) in render_ids]
        ids = [str(t.id) for t in wide if getattr(t, "id", None)]
        if not ids:
            return
        stats: Dict[str, Dict[str, Any]] = {}
        instr_cols: Dict[str, set] = {}
        try:
            from app.services.column_usage_service import ColumnUsageService
            # Bounded per table: only the top rows by usage can rank into the
            # budget (4x headroom covers recency reordering).
            stats = await ColumnUsageService().load_stats(self.db, ids, per_table_limit=max(4 * budget, 200))
            # Chunked: a filtered build (name patterns) can match a
            # catalog's worth of wide tables, one bind parameter each.
            for chunk in chunked(ids):
                rows = await self.db.execute(
                    select(InstructionReference.object_id, InstructionReference.column_name).where(
                        InstructionReference.object_type == 'datasource_table',
                        InstructionReference.object_id.in_(chunk),
                        InstructionReference.column_name.isnot(None),
                        InstructionReference.deleted_at.is_(None),
                    )
                )
                for oid, col in rows.all():
                    if col:
                        instr_cols.setdefault(str(oid), set()).add(str(col).lower())
        except Exception as exc:
            logger.warning("column stats load failed; ranking structurally: %s", exc)
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        for t in wide:
            rank_table_columns(t, stats.get(str(t.id)), instr_cols.get(str(t.id)), now)

    async def _append_list_tables(self, ds_sections, ds_filter, table_names, name_patterns) -> None:
        from app.schemas.bow_source_schema import SOURCE_ID
        from app.services.agent_lists.bow_lists import describe_table, list_tables

        if ds_filter and SOURCE_ID not in ds_filter:
            return
        ds_ids = [str(getattr(d, "id", "")) for d in (self.data_sources or [])]
        entries = await list_tables(self.db, self.user, self.organization, ds_ids)
        tables = []
        list_patterns = compile_bounded_all(name_patterns)
        for e in entries:
            if table_names and e["name"] not in table_names:
                continue
            if name_patterns and not any(p.search(e["name"]) for p in list_patterns):
                continue
            tables.append(PromptTable(
                name=e["name"],
                columns=[PromptTableColumn(name=c, dtype=t) for c, t in e["columns"]],
                pks=[PromptTableColumn(name="_row_id", dtype="string")], fks=[],
                connection_name="bow", connection_type="bow",
                description=describe_table(e),
                is_active=True,
            ))
        if not tables:
            return
        existing = next((s for s in ds_sections if str(s.info.id) == SOURCE_ID), None)
        if existing is not None:
            existing.tables = list(existing.tables or []) + tables
            return
        ds_sections.append(TablesSchemaContext.DataSource(
            info=DataSourceSummarySchema(
                id=SOURCE_ID, name="BOW", type="bow",
                context=("Built-in BOW source. Agent Lists (records the agents saved with their submit_* tools) "
                         "are tables here. In create_data use tables_by_source=[{data_source_id:'builtin:bow', "
                         "tables:['bow.<agent>.lists.<list>']}] and query via ds_clients['bow'] with the table's list_id."),
            ),
            tables=tables,
        ))

    # File-source connectors and which of them have a native search API.
    _FILE_SOURCE_TYPES = {
        "sharepoint_onprem",
        "documentum",
        "network_dir", "s3", "gcs", "azure_blob", "sharepoint", "onedrive", "google_drive",
        "outlook_mail", "gmail_mail", "exchange_onprem", "onenote", "teams_messages", "slack_messages",
        "github_repo", "gitlab_repo", "bitbucket_repo",
        "kms_lighthouse",
        "confluence_dc",
    }
    _NATIVE_SEARCH_TYPES = {
        "sharepoint_onprem",
        "documentum",
        "sharepoint", "onedrive", "google_drive", "outlook_mail", "gmail_mail", "exchange_onprem",
        # OneNote search is local (over the walked hierarchy), not a provider
        # call, but it is still a first-class search the agent should prefer
        # over paging the whole catalog.
        "onenote",
        "kms_lighthouse",
        # Confluence Data Center: CQL full-text search, as the connection's identity.
        "confluence_dc",
        # Teams: Microsoft Search over chatMessage, as the signed-in user.
        "teams_messages",
        # Slack: search.messages, as the signed-in user.
        "slack_messages",
    }
    # Token-scoped sources: no admin-side path/glob boundary — the user's OAuth
    # account IS the scope. Everything else enforces a path/glob scope.
    _TOKEN_SCOPED_TYPES = {"onedrive", "google_drive", "outlook_mail", "gmail_mail", "exchange_onprem", "teams_messages", "slack_messages"}

    async def _stamp_slack_scopes(self, ds, file_scopes) -> None:
        """Tell the model which Slack channels this run reads, so it doesn't
        go looking in the others."""
        slack = [fs for fs in file_scopes if fs.type == "slack_messages" and fs.connection_id]
        if not slack:
            return
        try:
            # The same scope the run's Slack client gets (run_scope): the
            # union across this run's agents, pinned agents winning — not this
            # agent's own choice alone, or the note and the client disagree.
            from app.services.slack_channel_scope import describe_scope, run_scope
            run_ids = [str(getattr(d, "id", "")) for d in (self.data_sources or [])]
            pinned = [str(getattr(d, "id", "")) for d in (getattr(self.report, "data_sources", None) or [])]
            for fs in slack:
                fs.note = describe_scope(await run_scope(self.db, str(fs.connection_id), run_ids, pinned))
        except Exception:  # context is best-effort; never fail the build
            logger.debug("slack channel scope note unavailable", exc_info=True)

    async def _stamp_index_times(self, file_scopes) -> None:
        """Attach each file scope's last completed shared index time, so the
        model knows how fresh the catalog behind list_files/search_files is."""
        ids = [fs.connection_id for fs in file_scopes if fs.connection_id]
        if not ids:
            return
        try:
            from sqlalchemy import func, select

            from app.models.connection_indexing import ConnectionIndexing, ConnectionIndexingStatus
            rows = (await self.db.execute(
                select(ConnectionIndexing.connection_id, func.max(ConnectionIndexing.finished_at)).where(
                    ConnectionIndexing.connection_id.in_(ids),
                    ConnectionIndexing.user_id.is_(None),
                    ConnectionIndexing.status == ConnectionIndexingStatus.COMPLETED.value,
                ).group_by(ConnectionIndexing.connection_id)
            )).all()
        except Exception:
            return
        latest = {str(cid): ts for cid, ts in rows if ts is not None}
        for fs in file_scopes:
            ts = latest.get(str(fs.connection_id))
            if ts is not None:
                fs.indexed_at = ts.replace(microsecond=0).isoformat() + "Z"

    def _build_file_scopes(self, ds, tables):
        """Turn the data source's file-source connections into compact scope
        descriptors and remove their per-file rows from `tables`.

        Returns (file_scopes, remaining_tables)."""
        import json as _json
        import re as _re
        from collections import defaultdict
        from app.ai.context.sections.tables_schema_section import FileScopeItem

        conns = getattr(ds, 'connections', None) or []
        file_conns = [c for c in conns if getattr(c, 'type', None) in self._FILE_SOURCE_TYPES]
        hybrid_scopes = self._hybrid_document_scopes(conns)
        if not file_conns:
            return hybrid_scopes, tables

        file_conn_ids = {str(c.id) for c in file_conns}
        by_conn = defaultdict(list)
        remaining = []
        for t in (tables or []):
            cid = str(getattr(t, 'connection_id', '') or '')
            meta = getattr(t, "metadata_json", None)
            is_file_relation = isinstance(meta, dict) and meta.get("network_dir_relation") is True
            if is_file_relation and t.name == "packets":
                from app.data_sources.clients._pcap_parquet import FRAME_SCHEMA
                t.columns = [col for col in t.columns if col.name in FRAME_SCHEMA.names]
            if cid in file_conn_ids and not is_file_relation:
                by_conn[cid].append(t)
            else:
                remaining.append(t)

        scopes = []
        for c in file_conns:
            cfg = c.config
            if isinstance(cfg, str):
                try:
                    cfg = _json.loads(cfg or "{}")
                except Exception:
                    cfg = {}
            cfg = cfg or {}
            globs = [g.strip() for g in _re.split(r"[,\n]", str(cfg.get("include_globs") or "")) if g.strip()]
            index_mode = cfg.get("index_mode") or ("content" if cfg.get("index_content", True) else "metadata")
            base = (f"s3://{cfg.get('bucket')}/{cfg.get('prefix') or ''}"
                    if cfg.get("bucket") else cfg.get("root_path"))
            if c.type == "sharepoint_onprem":
                base = " / ".join(str(cfg[k]) for k in ("site_url", "drive_name", "folder_path") if cfg.get(k))
            elif c.type == "documentum":
                base = " / ".join(str(cfg[k]) for k in ("rest_url", "repository", "root_path") if cfg.get(k))
            elif c.type == "exchange_onprem":
                base = " / ".join(str(cfg[k]) for k in ("ews_url", "shared_mailboxes") if cfg.get(k))
            elif c.type == "kms_lighthouse":
                # Folder id 0 is a real id; only a missing or blank value is left out.
                base = " / ".join(str(cfg[k]) for k in ("base_url", "root_folder_id") if cfg.get(k) not in (None, ""))
            elif c.type == "confluence_dc":
                base = " / ".join(str(cfg[k]) for k in ("base_url", "spaces") if cfg.get(k))
            cid = str(c.id)
            ftabs = by_conn.get(cid, [])
            sample = [t.name for t in ftabs[:5] if getattr(t, 'name', None)]
            topics, seen = [], set()
            for t in ftabs:
                mj = getattr(t, 'metadata_json', None) or {}
                sub = (mj.get("network_dir") or mj.get("s3") or mj.get("gcs") or mj.get("azure_blob") or mj.get("graph") or mj.get("sharepoint_onprem") or mj.get("documentum")
                       or mj.get("google_drive") or {}) if isinstance(mj, dict) else {}
                for kw in (sub.get("keywords") or []):
                    k = str(kw).lower()
                    if k not in seen:
                        seen.add(k); topics.append(kw)
                    if len(topics) >= 12:
                        break
                if len(topics) >= 12:
                    break
            supports_search = (c.type in self._NATIVE_SEARCH_TYPES) or (index_mode in ("content", "fulltext"))
            # Per-user OAuth connection: each user reads with their own token, so
            # the cached sample/count (if any) is not a global truth. Flag it so
            # the descriptor tells the model discovery is per-user + live.
            per_user = (getattr(c, "auth_policy", None) == "user_required"
                        and "oauth" in (getattr(c, "allowed_user_auth_modes", None) or []))
            enforces_scope = c.type not in self._TOKEN_SCOPED_TYPES
            note = None
            if c.type == "kms_lighthouse":
                # The root folder limits browsing only (search covers the whole
                # identity), so no "else denied" scope; the note says how to browse.
                from app.data_sources.clients.kms_lighthouse_client import planner_scope_note
                enforces_scope = False
                note = planner_scope_note(cfg)
            if c.type == "confluence_dc":
                # The space list (when set) is a hard scope the client enforces on
                # search, browse and read; with no list the identity is the scope.
                from app.data_sources.clients.confluence_dc_client import planner_scope_note as _confluence_note
                note = _confluence_note(cfg)
            if c.type == "exchange_onprem":
                # Says whose mail this is: one shared service account, or each
                # user's own sign-in. The tool surface alone cannot tell.
                from app.data_sources.clients.exchange_onprem_client import planner_scope_note as _mail_note
                note = _mail_note(cfg, getattr(c, "auth_policy", None) == "user_required")
            if c.type == "outlook_mail":
                # A named shared mailbox is not the asking user's own mail.
                from app.data_sources.clients.graph_mail_client import planner_scope_note as _outlook_note
                note = _outlook_note(cfg) or None
            if c.type in ("outlook_mail", "exchange_onprem"):
                from app.schemas.data_source_registry import has_shared_mail_index_for
                index_mode = "fulltext" if has_shared_mail_index_for(c.type, cfg) else "none"
            try:
                cap = int(cfg.get("max_catalog_objects") or 0)
            except (TypeError, ValueError):
                cap = 0
            scopes.append(FileScopeItem(
                connection_id=cid, name=c.name, type=c.type, base=base,
                globs=globs, index_mode=index_mode, file_count=len(ftabs),
                capped=bool(cap and len(ftabs) >= cap), sample=sample, topics=topics,
                supports_search=supports_search, writable=bool(cfg.get("writable")),
                per_user=bool(per_user), enforces_scope=enforces_scope, note=note,
            ))
        return scopes + hybrid_scopes, remaining

    # Table connectors that also serve documents through the file tools, live.
    # Their tables stay in the schema (unlike _FILE_SOURCE_TYPES, whose catalog
    # rows ARE files); they only add a document descriptor so the planner knows
    # the documents exist and how to reach them.
    _HYBRID_DOCUMENT_TYPES = {"teamcenter", "qvd"}

    def _hybrid_document_scopes(self, conns):
        import json as _json
        from app.ai.context.sections.tables_schema_section import FileScopeItem
        scopes = []
        for c in conns:
            if getattr(c, "type", None) not in self._HYBRID_DOCUMENT_TYPES:
                continue
            cfg = c.config
            if isinstance(cfg, str):
                try:
                    cfg = _json.loads(cfg or "{}")
                except Exception:
                    cfg = {}
            cfg = cfg or {}
            if c.type == "qvd":
                # QVD paths that can match Qlik apps (.qvf): the apps'
                # definitions are read through the file tools, next to the
                # QVD tables. Paths pinned to .qvd add nothing.
                from app.data_sources.clients.qvd_client import _patterns_may_match_apps, _split_patterns
                patterns = _split_patterns(cfg.get("file_paths"))
                if not _patterns_may_match_apps(patterns):
                    continue
                scopes.append(FileScopeItem(
                    connection_id=str(c.id), name=c.name, type=c.type,
                    globs=[p for p in patterns if not p.lower().endswith(".qvd")],
                    index_mode="none", supports_search=True, enforces_scope=True,
                ))
                continue
            if cfg.get("include_documents") is False:
                continue
            per_user = getattr(c, "auth_policy", None) == "user_required"
            scopes.append(FileScopeItem(
                connection_id=str(c.id), name=c.name, type=c.type, base=cfg.get("base_url"),
                index_mode="none", supports_search=True, per_user=bool(per_user), enforces_scope=False,
            ))
        return scopes

    def _browser_scope(self, ds) -> Optional[dict]:
        """Extract {url_patterns, allow_downloads} from a data source's browser
        connection, or None if it has none. Config may be a dict, a JSON string,
        or a double-encoded JSON string depending on the create path."""
        import json as _json
        for conn in (getattr(ds, "connections", None) or []):
            if getattr(conn, "type", None) != "browser":
                continue
            cfg = getattr(conn, "config", None) or {}
            for _ in range(2):
                if isinstance(cfg, str):
                    try:
                        cfg = _json.loads(cfg)
                    except Exception:
                        cfg = {}
                        break
                else:
                    break
            if not isinstance(cfg, dict):
                cfg = {}
            return {
                "url_patterns": list(cfg.get("url_patterns") or []),
                "allow_downloads": bool(cfg.get("allow_downloads", True)),
            }
        return None

    async def _build_mcp_tools(self, ds) -> List[MCPToolItem]:
        """Query effective MCP/custom_api tools for a data source's connections.

        Enablement + policy are resolved through all three layers (per-agent
        overlay > connection default, then the run user's own preference).
        Tools whose effective policy is 'deny' — or which are disabled at
        either admin layer — are excluded so the planner never plans around
        tools it cannot call; 'ask'/'auto' tools are annotated instead.
        """
        from app.models.connection_tool import ConnectionTool
        from app.models.connection import Connection
        from app.models.data_source_connection_tool import DataSourceConnectionTool
        from app.services.tool_policy_service import (
            ToolPolicyService, resolve_effective_policy, normalize_tool_policy,
        )

        from app.data_sources.clients.connector_actions import CALLABLE_TOOL_CONNECTION_TYPES
        from app.services.tool_policy_service import agent_admin_setting, clamp_to_effect, is_policy_locked

        mcp_conn_ids = []
        for conn in (getattr(ds, 'connections', None) or []):
            # Tool providers and built-in connectors with write actions — the
            # same set the run's tool catalog draws from.
            if getattr(conn, 'type', None) in CALLABLE_TOOL_CONNECTION_TYPES:
                mcp_conn_ids.append(str(conn.id))
        if not mcp_conn_ids:
            return []

        try:
            result = await self.db.execute(
                select(ConnectionTool)
                .options(selectinload(ConnectionTool.connection))
                .where(ConnectionTool.connection_id.in_(mcp_conn_ids))
            )
            tools = result.scalars().all()

            overlay_rows = await self.db.execute(
                select(DataSourceConnectionTool).where(
                    DataSourceConnectionTool.data_source_id == str(ds.id)
                )
            )
            overlays = {str(o.connection_tool_id): o for o in overlay_rows.scalars().all()}

            user_prefs = {}
            if self.user is not None and tools:
                user_prefs = await ToolPolicyService().get_user_preferences(
                    self.db, str(self.user.id), [str(t.id) for t in tools]
                )

            items: List[MCPToolItem] = []
            from app.services.mcp_apps import model_visible
            for t in tools:
                # MCP Apps: app-only tools are never shown to the agent.
                if not model_visible(getattr(t, "metadata_json", None)):
                    continue
                overlay = overlays.get(str(t.id))
                # This agent's own rule under the connection's ceiling (off
                # there = off here; a locked policy only tightens), then the
                # effect's limits — the same resolution the run uses.
                is_enabled, admin_policy = agent_admin_setting(t, overlay)
                if not is_enabled:
                    continue
                from app.services.remote_shell_policy import display_policy
                effective = clamp_to_effect(t, display_policy(
                    t.connection, t.name, admin_policy, user_prefs.get(str(t.id)), locked=is_policy_locked(t)))
                if effective == "deny":
                    continue
                # Carry the argument schema through, minus admin-locked
                # metadata fields (server-injected — the model must never see
                # them as arguments it can set).
                visible_schema = None
                try:
                    import json as _json
                    from app.services.mcp_context_injection import filter_locked_from_schema
                    _cfg = getattr(t.connection, 'config', None)
                    if isinstance(_cfg, str):
                        _cfg = _json.loads(_cfg)
                    visible_schema = filter_locked_from_schema(t.input_schema, _cfg or {})
                except Exception:
                    visible_schema = t.input_schema
                items.append(
                    MCPToolItem(
                        name=t.name,
                        description=t.description,
                        connection_id=str(t.connection_id),
                        connection_name=getattr(t.connection, 'name', None),
                        policy=effective,
                        input_schema=visible_schema if isinstance(visible_schema, dict) else None,
                    )
                )
            return items
        except Exception:
            return []

    # Backward-compatibility helpers (temporary; will be removed after full migration)
    async def get_data_source_count(self) -> int:
        data_sources = getattr(self.report, 'data_sources', []) or []
        return len(data_sources)

    async def get_file_count(self) -> int:
        files = getattr(self.report, 'files', []) or []
        return len(files)
