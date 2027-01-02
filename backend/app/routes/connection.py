"""
Connection Routes - Admin-only CRUD for database connections.
Connections are the underlying database connections that Domains (DataSources) link to.
"""
import asyncio
import logging

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from typing import Dict, List, Optional

from app.ee.audit.service import audit_service
from app.routes.query_run import query_run_id
from app.schemas.query_params import ClampedLimit, PageOffset
from app.services import query_run_service
from app.dependencies import get_async_db, release_request_db
from app.models.user import User
from app.core.auth import current_user
from app.models.organization import Organization
from app.models.datasource_table import DataSourceTable
from app.models.connection_table import ConnectionTable, KIND_BOW, KIND_TABLE
from app.models.connection_tool import ConnectionTool
from app.models.data_source import DataSource
from app.dependencies import get_current_organization
from app.data_sources.gateway_headers import mask_config
from app.services import private_content
from app.services.connection_service import ConnectionService, connectors_deleted_with
from app.services.ssh_host_keys import SSHHostKeyRequest, discover_host_keys
from app.core.permissions_decorator import (
    requires_permission, requires_resource_permission, check_resource_permissions, require_org_permission,
)
from app.core.permission_resolver import resolve_permissions, FULL_ADMIN
from app.models.membership import Membership
from app.schemas.connection_schema import (
    ConnectionIndexingRun,
    ConnectionIndexingRunList,
    ConnectionIndexingRunUser,
    ConnectionCreate,
    ConnectionUpdate,
    ConnectionSchema,
    ConnectionDetailSchema,
    ConnectionTableSchema,
    ConnectionTablePreviewSchema,
    ConnectionTablePreviewSqlSchema,
    ConnectionTestOverride,
    ConnectionTestResult,
    ConnectionToolTestRequest,
    ConnectionToolTestResult,
    ConnectionIndexingProgress,
)
from app.schemas.user_data_source_credentials_schema import UserDataSourceCredentialsCreate
from app.services.connection_indexing_service import ConnectionIndexingService
from app.schemas.connection_tool_schema import (
    ConnectionToolSchema,
    ConnectionToolUpdate,
    BatchToolUpdate,
)
from app.schemas.custom_query_schema import (
    CustomQueryStopResult,
    CustomQueryCreate,
    CustomQueryUpdate,
    CustomQueryClsUpdate,
    CustomQueryPreviewRequest,
    CustomQueryPreviewResponse,
    CustomQueryRlsOptions,
    CustomQueryRlsPreviewRequest,
    CustomQueryRlsPreviewResponse,
    CustomQueryRlsUpdate,
    CustomQuerySchema,
    RlsPrincipal,
    CustomQueryCapability,
    CustomQueryFromResult,
    CustomQueryAgent,
    CustomQueryProgress,
    CustomQueryTarget,
    CustomTableRunDetail,
    CustomTableRunList,
)
from app.services import custom_table_runs
from app.services.custom_query_service import custom_query_service, is_accelerable_type
from app.services.table_preview_service import table_preview_service, is_previewable_table
from app.errors import AppError, ErrorCode
from app.services.fabric_company_policy import ConnectionCompanyPolicy, POLICY_CONNECTORS, policy_identity, visible_company_tables
from app.services.member_attributes import require_attribute_admin
from app.services.member_identity import (
    member_mapped,
    preview_member_identity,
    resolve_member_credentials,
    validate_member_bindings,
)


from app.schemas.data_source_registry import connection_catalog_ownership

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/connections", tags=["connections"])
connection_service = ConnectionService()
indexing_service = ConnectionIndexingService()


def _iso_utc(dt) -> "str | None":
    """Serialize a connection/indexing timestamp as an ISO string the browser
    will parse as UTC. These columns are stored as naive `datetime.utcnow()`; a
    bare `.isoformat()` (no offset) is parsed as *local* time by `new Date()`,
    which skews labels like "Last checked" by the viewer's timezone offset. Append
    a `Z` for naive values (matching the event-log timestamps), and normalize
    any tz-aware value to a `Z`-suffixed UTC string.
    """
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.isoformat() + "Z"
    from datetime import timezone
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _strip_unreadable(progress) -> None:
    if progress.scope == "user" or not progress.stats:
        return
    progress.stats = {
        k: v for k, v in progress.stats.items()
        if k not in ("unreadable_datasets", "unreadable_dataset_count")
    }


def _indexing_to_progress(row, include_events: bool = True) -> "ConnectionIndexingProgress | None":
    """Adapt a ConnectionIndexing ORM row to the polling payload. Returns None
    when no row is provided.

    ``include_events=False`` leaves the event log out (and must be paired with
    a row loaded with ``events_json`` deferred, so the log is never fetched) —
    used by the list endpoint, where 50 connections × 200 log entries made the
    response megabytes for a pane that never shows the log.
    """
    if row is None:
        return None
    return ConnectionIndexingProgress(
        id=str(row.id),
        status=row.status,
        scope="user" if getattr(row, "user_id", None) else "org",
        phase=row.phase,
        current_item=row.current_item,
        progress_done=row.progress_done or 0,
        progress_total=row.progress_total or 0,
        started_at=_iso_utc(row.started_at),
        finished_at=_iso_utc(row.finished_at),
        last_activity_at=_iso_utc(getattr(row, "last_activity_at", None)),
        error=row.error,
        stats=row.stats_json,
        events=(row.events_json or []) if include_events else [],
    )


async def _is_org_admin(db: AsyncSession, user: User, organization: Organization) -> bool:
    """Return True if user has admin-level connection/data source access in the org."""
    resolved = await resolve_permissions(db, str(user.id), str(organization.id))
    return (
        FULL_ADMIN in resolved.org_permissions
        or resolved.has_org_permission("manage_connections")
    )


async def _user_can_access_connection(
    db: AsyncSession, user: User, connection
) -> bool:
    """Non-admin accessibility check: user must have access to at least one linked data source."""
    from app.core.permission_resolver import user_can_access_data_source
    org_id = str(connection.organization_id) if getattr(connection, 'organization_id', None) else None
    for ds in (connection.data_sources or []):
        # Public data sources are open to members of the owning organization
        # only; user_can_access_data_source enforces that binding.
        if org_id and await user_can_access_data_source(db, str(user.id), org_id, ds):
            return True
    return False


# ==================== Routes ====================

@router.get("", response_model=List[ConnectionSchema])
async def list_connections(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """List connections the user has access to.

    Admins (manage_connections or full_admin_access) see all connections.
    Members see connections they have an explicit resource grant on, or
    connections backing a data source they can access (public DSes or DSes
    with an explicit grant).
    """
    connections = await connection_service.get_connections(db, organization)

    # Filter by user access unless admin
    resolved = await resolve_permissions(db, str(current_user.id), str(organization.id))
    is_admin = FULL_ADMIN in resolved.org_permissions or resolved.has_org_permission("manage_connections")

    # None ⇒ admin, every attached agent is viewable. A set ⇒ the agent ids a
    # member may view, used both to filter the list and to narrow each
    # connection's `data_source_ids` below (so a picker never hands a browse/
    # search call a private agent id the member can't view — that would 403 and
    # show an empty drive).
    viewable_ds_ids: Optional[set[str]] = None
    if not is_admin:
        granted_conn_ids = {
            rid for (rtype, rid) in resolved.resource_permissions
            if rtype == "connection"
        }
        granted_ds_ids = {
            rid for (rtype, rid) in resolved.resource_permissions
            if rtype == "data_source"
        }
        # Public DSes in this org are visible to every member.
        public_ds_rows = await db.execute(
            select(DataSource.id).where(
                DataSource.organization_id == str(organization.id),
                DataSource.is_public.is_(True),
            )
        )
        accessible_ds_ids = granted_ds_ids | {str(r) for (r,) in public_ds_rows.all()}
        viewable_ds_ids = accessible_ds_ids

        def _conn_visible(c):
            if str(c.id) in granted_conn_ids:
                return True
            if c.data_sources:
                return any(str(ds.id) in accessible_ds_ids for ds in c.data_sources)
            return False

        connections = [c for c in connections if _conn_visible(c)]

    # ── Batched lookups (one grouped query each, instead of 2-4 queries per
    # connection — with ~50 connections the per-row loop was 100-200 round
    # trips per page load) ────────────────────────────────────────────────
    from sqlalchemy.orm import defer
    from app.models.connection_indexing import ConnectionIndexing
    from app.schemas.data_source_registry import tool_provider_types, data_shape_for, catalog_nouns_override
    from app.services.data_source_service import _conn_connector_key, _conn_icon
    _TOOL_PROVIDER_TYPES = tool_provider_types()

    conn_ids = [str(c.id) for c in connections]

    # Catalog table count per connection (all available tables in the database).
    # Scoped to introspected, live rows: BOW custom tables are counted
    # separately below, and soft-deleted rows must not inflate either count.
    catalog_count_by_conn: dict = {}
    custom_query_count_by_conn: dict = {}
    if conn_ids:
        count_rows = await db.execute(
            select(ConnectionTable.connection_id, func.count(ConnectionTable.id))
            .where(
                ConnectionTable.connection_id.in_(conn_ids),
                ConnectionTable.kind == KIND_TABLE,
                ConnectionTable.deleted_at.is_(None),
            )
            .group_by(ConnectionTable.connection_id)
        )
        catalog_count_by_conn = {str(cid): (n or 0) for cid, n in count_rows.all()}

        cq_rows = await db.execute(
            select(ConnectionTable.connection_id, func.count(ConnectionTable.id))
            .where(
                ConnectionTable.connection_id.in_(conn_ids),
                ConnectionTable.kind == KIND_BOW,
                ConnectionTable.deleted_at.is_(None),
            )
            .group_by(ConnectionTable.connection_id)
        )
        custom_query_count_by_conn = {str(cid): (n or 0) for cid, n in cq_rows.all()}

    # Fallback for legacy connections with an empty catalog: count from
    # DataSourceTable (existing domains using this connection), grouped per
    # data source and summed per connection below.
    legacy_ds_ids = {
        str(ds.id)
        for c in connections
        if catalog_count_by_conn.get(str(c.id), 0) == 0
        for ds in (c.data_sources or [])
    }
    legacy_count_by_ds: dict = {}
    if legacy_ds_ids:
        legacy_rows = await db.execute(
            select(DataSourceTable.datasource_id, func.count(DataSourceTable.id))
            .where(DataSourceTable.datasource_id.in_(legacy_ds_ids))
            .group_by(DataSourceTable.datasource_id)
        )
        legacy_count_by_ds = {str(dsid): (n or 0) for dsid, n in legacy_rows.all()}

    # Latest indexing row per connection (portable MAX(created_at) join), with
    # the event log deferred — the list payload doesn't include it.
    #
    # Two scopes are fetched: the org-shared run (`user_id IS NULL`) and the
    # CALLER's own per-user catalog sync. The caller's own run wins where both
    # exist — for a per-user catalog (OneDrive, personal Drive) the shared run is
    # a no-op, so showing it would leave the card idle while the user's drive is
    # actually being indexed. Kept as two grouped queries rather than one: a
    # single MAX(created_at) across both scopes would hide the user's run
    # whenever the shared row happened to be newer.
    indexing_by_conn: dict = {}
    if conn_ids:
        async def _latest_by_conn(scope_clause):
            latest_subq = (
                select(
                    ConnectionIndexing.connection_id,
                    func.max(ConnectionIndexing.created_at).label("max_created"),
                )
                .where(ConnectionIndexing.connection_id.in_(conn_ids), scope_clause)
                .group_by(ConnectionIndexing.connection_id)
                .subquery()
            )
            idx_rows = await db.execute(
                select(ConnectionIndexing)
                .options(defer(ConnectionIndexing.events_json))
                .where(scope_clause)
                .join(
                    latest_subq,
                    (ConnectionIndexing.connection_id == latest_subq.c.connection_id)
                    & (ConnectionIndexing.created_at == latest_subq.c.max_created),
                )
            )
            return {str(r.connection_id): r for r in idx_rows.scalars().all()}

        indexing_by_conn = await _latest_by_conn(ConnectionIndexing.user_id.is_(None))
        indexing_by_conn.update(
            await _latest_by_conn(ConnectionIndexing.user_id == str(current_user.id))
        )

    # Tool count per tool-provider connection.
    tool_count_by_conn: dict = {}
    tool_conn_ids = [str(c.id) for c in connections if c.type in _TOOL_PROVIDER_TYPES]
    if tool_conn_ids:
        tool_rows = await db.execute(
            select(ConnectionTool.connection_id, func.count(ConnectionTool.id))
            .where(ConnectionTool.connection_id.in_(tool_conn_ids))
            .group_by(ConnectionTool.connection_id)
        )
        tool_count_by_conn = {str(cid): (n or 0) for cid, n in tool_rows.all()}

    result = []
    for conn in connections:
        table_count = catalog_count_by_conn.get(str(conn.id), 0)
        if table_count == 0 and conn.data_sources:
            table_count = sum(
                legacy_count_by_ds.get(str(ds.id), 0) for ds in conn.data_sources
            )

        # Inline latest indexing for the dot status / polling (no event log —
        # the detail modal fetches GET /connections/{id}/indexing for that).
        indexing_payload = _indexing_to_progress(
            indexing_by_conn.get(str(conn.id)), include_events=False
        )
        if indexing_payload is not None and not (
            is_admin or resolved.has_resource_permission("connection", str(conn.id), "manage_connection")
        ):
            _strip_unreadable(indexing_payload)

        tool_count = tool_count_by_conn.get(str(conn.id), 0) if conn.type in _TOOL_PROVIDER_TYPES else 0

        # Per-user auth status (so the UI can show Connected/Disconnect vs Connect
        # for user_required connections). Cached (live_test=False) — cheap.
        user_status_payload = None
        if conn.auth_policy == "user_required":
            try:
                from app.services.user_data_source_credentials_service import UserDataSourceCredentialsService
                status = await UserDataSourceCredentialsService().build_user_status_for_connection(
                    db, conn, current_user, live_test=False
                )
                user_status_payload = status.model_dump() if hasattr(status, "model_dump") else (
                    status.dict() if hasattr(status, "dict") else status
                )
            except Exception:
                user_status_payload = None

        # User-scoped table count: for a user_required connection the UI should
        # show what THIS user can actually see (their per-user overlay), not the
        # org catalog. Mirrors the per-connection count in
        # DataSourceService._build_connections_list.
        #   'user' → count the user's accessible overlay tables
        #   'none' → 0 (no proven access)
        #   else   → keep the canonical catalog count above
        if conn.auth_policy == "user_required" and current_user and user_status_payload:
            eff_auth = user_status_payload.get("effective_auth") if isinstance(user_status_payload, dict) else None
            if eff_auth == "none":
                table_count = 0
            elif eff_auth == "user":
                from app.models.user_data_source_overlay import UserDataSourceTable
                ds_ids = [str(ds.id) for ds in (conn.data_sources or [])]
                if ds_ids:
                    user_count_result = await db.execute(
                        select(func.count(func.distinct(UserDataSourceTable.table_name)))
                        .where(
                            UserDataSourceTable.data_source_id.in_(ds_ids),
                            UserDataSourceTable.user_id == str(current_user.id),
                            UserDataSourceTable.is_accessible == True,
                        )
                    )
                    table_count = user_count_result.scalar() or 0
                else:
                    table_count = 0

        result.append(ConnectionSchema(
            id=str(conn.id),
            name=conn.name,
            type=conn.type,
            is_active=conn.is_active,
            auth_policy=conn.auth_policy,
            monitoring_level=getattr(conn, "monitoring_level", None) or "full",
            allowed_user_auth_modes=conn.allowed_user_auth_modes,
            last_synced_at=_iso_utc(conn.last_synced_at),
            organization_id=str(conn.organization_id),
            table_count=0 if conn.type in _TOOL_PROVIDER_TYPES else table_count,
            tool_count=tool_count,
            custom_queries_count=custom_query_count_by_conn.get(str(conn.id), 0),
            custom_queries_supported=(
                is_accelerable_type(conn.type)
                and (conn.auth_policy or "system_only") == "system_only"
            ),
            agent_count=len(conn.data_sources) if conn.data_sources else 0,
            agent_names=[ds.name for ds in conn.data_sources] if conn.data_sources else [],
            data_source_ids=[
                str(ds.id) for ds in (conn.data_sources or [])
                if viewable_ds_ids is None or str(ds.id) in viewable_ds_ids
            ],
            indexing=indexing_payload.model_dump() if indexing_payload else None,
            user_status=user_status_payload,
            connector_key=_conn_connector_key(conn),
            icon=_conn_icon(conn),
            data_shape=data_shape_for(conn.type),
        catalog_ownership=connection_catalog_ownership(conn),
            catalog_nouns=catalog_nouns_override(conn.type),
        ))
    await release_request_db(db)  # free the pooled connection before serialization (Cause A, Phase 1)
    return result


# `create_connections` lets a member create connections; the creator owns what
# they create (manage it + build/manage agents on it). Org `manage_connections`
# implies it.
@router.post("", response_model=ConnectionSchema)
@requires_permission(['manage_connections', 'create_connections'])
async def create_connection(
    data: ConnectionCreate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Create a new database connection."""
    connection = await connection_service.create_connection(
        db=db,
        organization=organization,
        current_user=current_user,
        name=data.name,
        type=data.type,
        config=data.config,
        credentials=data.credentials,
        auth_policy=data.auth_policy,
        allowed_user_auth_modes=data.allowed_user_auth_modes,
        member_bindings=data.member_bindings,
        monitoring_level=data.monitoring_level,
    )
    
    # Inline the latest indexing run so the modal can show progress
    # immediately without a second roundtrip.
    from app.schemas.data_source_registry import tool_provider_types, data_shape_for, catalog_nouns_override; _TOOL_PROVIDER_TYPES = tool_provider_types()
    # Counts come from one grouped aggregate rather than len() over the
    # eager-loaded catalog: that collection is the entire source schema
    # (50k+ rows on a large warehouse) and materializing it to produce two
    # integers dominated this endpoint's latency.
    _catalog_tables, _catalog_custom_queries = await connection_service.count_catalog_rows(
        db, str(connection.id)
    )
    from app.services.data_source_service import _conn_connector_key, _conn_icon
    indexing_row = await indexing_service.get_latest(db, str(connection.id))
    indexing_payload = _indexing_to_progress(indexing_row)
    return ConnectionSchema(
        id=str(connection.id),
        name=connection.name,
        type=connection.type,
        is_active=connection.is_active,
        auth_policy=connection.auth_policy,
        monitoring_level=getattr(connection, "monitoring_level", None) or "full",
        # Echo the resolved per-user auth modes. The service defaults them for
        # user_required OBO types, so a caller that sent none still needs to see
        # what was stored — omitting it made API-driven setup look like it had
        # silently failed (the list endpoint returns it, create/update did not).
        allowed_user_auth_modes=connection.allowed_user_auth_modes,
        last_synced_at=_iso_utc(connection.last_synced_at),
        organization_id=str(connection.organization_id),
        table_count=0 if connection.type in _TOOL_PROVIDER_TYPES else _catalog_tables,
        custom_queries_count=_catalog_custom_queries,
        custom_queries_supported=(
            is_accelerable_type(connection.type)
            and connection.auth_policy == "system_only"
        ),
        tool_count=len(connection.connection_tools) if connection.type in _TOOL_PROVIDER_TYPES and connection.connection_tools else 0,
        agent_count=len(connection.data_sources) if connection.data_sources else 0,
        indexing=indexing_payload.model_dump() if indexing_payload else None,
        connector_key=_conn_connector_key(connection),
        icon=_conn_icon(connection),
        data_shape=data_shape_for(connection.type),
        catalog_ownership=connection_catalog_ownership(connection),
        catalog_nouns=catalog_nouns_override(connection.type),
    )


@router.get("/{connection_id}", response_model=ConnectionDetailSchema)
@requires_resource_permission('connection', 'manage_connection')
async def get_connection(
    connection_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Get connection details. Non-admins get a redacted view (no config/credentials) and must have access to at least one linked data source."""
    connection = await connection_service.get_connection(db, connection_id, organization)

    # Two tiers. Connection managers (org connection admin, or a per-connection
    # `manage_connection` grant — which includes the member who created the
    # connection) can PUT its config, so they see it to edit it. Saved
    # credential identifiers (credentials_meta / has_credentials) stay with
    # org-level admins only.
    is_admin = await _is_org_admin(db, current_user, organization)
    can_manage = is_admin or await _can_manage_connection(db, organization, current_user, connection)
    if not can_manage:
        if not await _user_can_access_connection(db, current_user, connection):
            raise HTTPException(status_code=403, detail="Access denied to this connection")

    # Parse config if it's a string
    import json
    config = connection.config
    if isinstance(config, str):
        try:
            config = json.loads(config)
        except:
            config = {}

    # Strip sensitive fields for non-managers; credential metadata is admin-only.
    credentials_meta = None
    if not can_manage:
        config = {}
        allowed_user_auth_modes = []
        has_credentials = False
    elif not is_admin:
        allowed_user_auth_modes = connection.allowed_user_auth_modes
        has_credentials = False
    else:
        allowed_user_auth_modes = connection.allowed_user_auth_modes
        has_credentials = bool(connection.credentials)
        # Expose only the NON-secret credential fields so the edit form can
        # pre-fill identity fields and OAuth settings. Secrets are excluded
        # by allowlist — client_secret / token / api_key never leave the server.
        if connection.credentials:
            try:
                _creds = connection.decrypt_credentials()
                _NON_SECRET = (
                    "authorize_url", "token_url", "client_id", "scopes", "audience",
                    "api_key_header", "token_endpoint_auth_method", "tenant_id",
                    "user", "username", "principal", "oauth_tenant_id", "oauth_client_id",
                    # Qlik on-prem: which account the certificate acts as.
                    "user_directory", "user_id",
                    # Keyless Google auth: which service account is impersonated,
                    # and the marker, so an unchanged form sends no credentials.
                    "target_service_account", "use_application_default_credentials",
                    # What DCR discovery derived from the server, so the edit
                    # form can show "Detected: …" next to the override field.
                    "discovered_scopes", "scopes_source",
                )
                _meta = {k: _creds[k] for k in _NON_SECRET if _creds.get(k) not in (None, "")}
                credentials_meta = _meta or None
            except Exception:
                credentials_meta = None

    from app.schemas.data_source_registry import tool_provider_types, data_shape_for, catalog_nouns_override; _TOOL_PROVIDER_TYPES = tool_provider_types()
    # Counts come from one grouped aggregate rather than len() over the
    # eager-loaded catalog: that collection is the entire source schema
    # (50k+ rows on a large warehouse) and materializing it to produce two
    # integers dominated this endpoint's latency.
    _catalog_tables, _catalog_custom_queries = await connection_service.count_catalog_rows(
        db, str(connection.id)
    )
    from app.services.connection_identity import management_requires_user_auth
    personal_management = management_requires_user_auth(connection)
    query_limits = await _query_limit_fields(db, organization, config if can_manage else {})
    from app.services.connection_alerts import org_email_enabled
    return ConnectionDetailSchema(
        id=str(connection.id),
        name=connection.name,
        type=connection.type,
        is_active=connection.is_active,
        auth_policy=connection.auth_policy,
        monitoring_level=getattr(connection, "monitoring_level", None) or "full",
        allowed_user_auth_modes=allowed_user_auth_modes,
        member_bindings=(connection.member_bindings or None) if can_manage else None,
        config=mask_config(config or {}),
        last_synced_at=_iso_utc(connection.last_synced_at),
        organization_id=str(connection.organization_id),
        table_count=0 if connection.type in _TOOL_PROVIDER_TYPES else _catalog_tables,
        custom_queries_count=_catalog_custom_queries,
        custom_queries_supported=(
            is_accelerable_type(connection.type)
            and connection.auth_policy == "system_only"
        ),
        tool_count=len(connection.connection_tools) if connection.type in _TOOL_PROVIDER_TYPES and connection.connection_tools else 0,
        agent_count=len(connection.data_sources) if connection.data_sources else 0,
        agent_names=[ds.name for ds in connection.data_sources] if connection.data_sources else [],
        connectors_deleted_with_it=[name for _, name in await connectors_deleted_with(db, connection)],
        has_credentials=has_credentials,
        management_auth="user" if personal_management else "system",
        last_connection_status=None if personal_management else connection.last_connection_status,
        last_connection_checked_at=(None if personal_management else _iso_utc(connection.last_connection_checked_at)),
        credentials_meta=credentials_meta,
        auto_reindex_enabled=bool(connection.auto_reindex_enabled),
        reindex_interval_hours=connection.reindex_interval_hours,
        reindex_schedule_mode=connection.reindex_schedule_mode or "interval",
        reindex_interval_minutes=connection.reindex_interval_minutes,
        reindex_at_time=connection.reindex_at_time,
        next_retry_at=_iso_utc(connection.next_retry_at),
        last_reindex_error=connection.last_reindex_error,
        rate_limit_enabled=bool(connection.rate_limit_enabled),
        rate_limit_per_minute=connection.rate_limit_per_minute,
        rate_limit_per_hour=connection.rate_limit_per_hour,
        rate_limit_per_day=connection.rate_limit_per_day,
        alert_emails_enabled=connection.alert_emails_enabled is not False,
        org_alert_emails_enabled=await org_email_enabled(db, str(organization.id)),
        admins_may_reveal_private=await private_content.admins_may_reveal(db, organization.id),
        monitoring_level_enforced=(
            private_content.is_personal_connector(connection.type, connection.auth_policy)
            and await private_content.connectors_enforced(db, organization.id)
        ),
        **query_limits,
        data_shape=data_shape_for(connection.type),
        catalog_ownership=connection_catalog_ownership(connection),
        catalog_nouns=catalog_nouns_override(connection.type),
    )


async def _query_limit_fields(db: AsyncSession, organization: Organization, config: dict) -> dict:
    """The connection's query-limit overrides plus the org defaults they replace."""
    from app.ai.code_execution.code_execution import DEFAULT_QUERY_TIMEOUT_SECONDS
    from app.data_sources.query_concurrency import DEFAULT_MAX_CONCURRENT_QUERIES

    def _positive(value):
        return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else None

    def _org_value(settings, key, fallback):
        try:
            cfg = settings.get_config(key) if settings is not None else None
            return _positive(cfg.value if hasattr(cfg, "value") else cfg) or fallback
        except Exception:
            return fallback

    try:
        settings = await organization.get_settings(db)
    except Exception:
        settings = None
    config = config if isinstance(config, dict) else {}
    return {
        "query_timeout_seconds": _positive(config.get("query_timeout_seconds")),
        "max_concurrent_queries": _positive(config.get("max_concurrent_queries")),
        "default_query_timeout_seconds": _org_value(settings, "query_timeout_seconds", DEFAULT_QUERY_TIMEOUT_SECONDS),
        "default_max_concurrent_queries": _org_value(
            settings, "max_concurrent_queries_per_connection", DEFAULT_MAX_CONCURRENT_QUERIES),
    }


@router.put("/{connection_id}", response_model=ConnectionSchema)
@requires_resource_permission('connection', 'manage_connection')
async def update_connection(
    connection_id: str,
    data: ConnectionUpdate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Update a connection."""
    updates = data.dict(exclude_unset=True)
    before = await connection_service.get_connection(db, connection_id, organization)
    previous_bindings = dict(before.member_bindings or {})
    previous_mapped = member_mapped(before)
    connection = await connection_service.update_connection(
        db=db,
        connection_id=connection_id,
        organization=organization,
        current_user=current_user,
        **updates,
    )
    after_bindings = dict(connection.member_bindings or {})
    if after_bindings != previous_bindings or member_mapped(connection) != previous_mapped:
        # Bindings decide which account every member acts as on this source.
        try:
            await audit_service.log(
                db=db,
                organization_id=str(organization.id),
                action="connection.member_identity_changed",
                user_id=str(current_user.id),
                resource_type="connection",
                resource_id=str(connection.id),
                details={
                    "connection_name": connection.name,
                    "before": {"enabled": previous_mapped, "bindings": previous_bindings},
                    "after": {"enabled": member_mapped(connection), "bindings": after_bindings},
                },
            )
        except Exception:
            pass
    
    from app.schemas.data_source_registry import tool_provider_types, data_shape_for, catalog_nouns_override; _TOOL_PROVIDER_TYPES = tool_provider_types()
    # Counts come from one grouped aggregate rather than len() over the
    # eager-loaded catalog: that collection is the entire source schema
    # (50k+ rows on a large warehouse) and materializing it to produce two
    # integers dominated this endpoint's latency.
    _catalog_tables, _catalog_custom_queries = await connection_service.count_catalog_rows(
        db, str(connection.id)
    )
    return ConnectionSchema(
        id=str(connection.id),
        name=connection.name,
        type=connection.type,
        is_active=connection.is_active,
        auth_policy=connection.auth_policy,
        monitoring_level=getattr(connection, "monitoring_level", None) or "full",
        allowed_user_auth_modes=connection.allowed_user_auth_modes,
        last_synced_at=_iso_utc(connection.last_synced_at),
        organization_id=str(connection.organization_id),
        table_count=0 if connection.type in _TOOL_PROVIDER_TYPES else _catalog_tables,
        custom_queries_count=_catalog_custom_queries,
        custom_queries_supported=(
            is_accelerable_type(connection.type)
            and connection.auth_policy == "system_only"
        ),
        tool_count=len(connection.connection_tools) if connection.type in _TOOL_PROVIDER_TYPES and connection.connection_tools else 0,
        agent_count=len(connection.data_sources) if connection.data_sources else 0,
        data_shape=data_shape_for(connection.type),
        catalog_ownership=connection_catalog_ownership(connection),
        catalog_nouns=catalog_nouns_override(connection.type),
    )


@router.get("/{connection_id}/dashboards")
@requires_resource_permission('connection', 'manage_connection')
async def get_connection_delete_dashboards(
    connection_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """For the warning before a connection is deleted: the published
    dashboards that use it through any agent it is linked to (names only of
    those the caller may open), and how many more may."""
    from app.services.connection_dependencies import dashboards_using_connection_anywhere, visible_to

    found = await dashboards_using_connection_anywhere(db, str(organization.id), connection_id)
    return await visible_to(db, found, current_user)


@router.delete("/{connection_id}")
@requires_resource_permission('connection', 'manage_connection')
async def delete_connection(
    connection_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Delete a connection. Agents linked to it are unlinked and kept; one that
    had no other connection is left with none."""
    return await connection_service.delete_connection(
        db=db,
        connection_id=connection_id,
        organization=organization,
        current_user=current_user,
    )


@router.post("/ssh/host-keys")
@requires_permission(['manage_connections', 'create_connections'])
async def fetch_ssh_host_keys(
    data: SSHHostKeyRequest,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Discover candidate keys only. No login credentials are accepted or used."""
    import asyncio
    return await asyncio.to_thread(discover_host_keys, data)


@router.post("/{connection_id}/ssh/host-keys")
@requires_resource_permission('connection', 'manage_connection')
async def fetch_existing_ssh_host_keys(
    connection_id: str,
    data: SSHHostKeyRequest,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Allow a scoped connection manager to verify a replacement destination."""
    import asyncio
    connection = await connection_service.get_connection(db, connection_id, organization)
    if connection.type != 'remote_ssh':
        raise AppError.bad_request(ErrorCode.VALIDATION, 'SSH connection required')
    return await asyncio.to_thread(discover_host_keys, data)


@router.post("/test-params")
@requires_permission(['manage_connections', 'create_connections'])
async def test_connection_params(
    data: ConnectionCreate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Test connection parameters before saving. Works for all types including MCP/API."""
    result = await connection_service.test_connection_params(
        data_source_type=data.type,
        config=data.config,
        credentials=data.credentials,
        shared_credentials=getattr(data, "auth_policy", None) != "user_required",
        form_config=True,
        current_user=current_user,
    )
    return result


class OpenAPIImportRequest(BaseModel):
    """Exactly one of ``spec`` (JSON or YAML text) or ``url``."""
    spec: Optional[str] = None
    url: Optional[str] = None


@router.post("/custom-api/openapi-import")
@requires_permission(['manage_connections', 'create_connections', 'manage_connection'], resource_scoped=True)
async def import_custom_api_openapi(
    data: OpenAPIImportRequest,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Parse an OpenAPI 3.x / Swagger 2.0 spec into candidate Custom API tools.

    Read-only: returns the operations converted to endpoint definitions plus a
    suggested base URL and auth type; the connect form lets the admin pick
    which ones become tools and saves them through the normal create/update.
    Open to anyone who can create a connection or manage one (the edit form
    imports too). A URL is fetched server-side under the admin egress policy."""
    from app.services.openapi_import import OpenAPIImportError, import_openapi
    try:
        return await import_openapi(spec=data.spec, url=data.url)
    except OpenAPIImportError as e:
        code = {
            "fetch_failed": ErrorCode.OPENAPI_IMPORT_FETCH_FAILED,
            "too_large": ErrorCode.OPENAPI_IMPORT_TOO_LARGE,
        }.get(e.reason, ErrorCode.OPENAPI_IMPORT_INVALID)
        raise AppError.bad_request(code, e.detail, detail=e.detail)


@router.post("/test-tool", response_model=ConnectionToolTestResult)
@requires_permission(['manage_connections', 'create_connections', 'manage_connection'], resource_scoped=True)
async def test_connection_tool(
    data: ConnectionToolTestRequest,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Run one tool (endpoint) with sample arguments — pre- or post-save.

    Pre-save (no ``connection_id``) is part of creating a connection; against a
    saved connection it needs ``manage_connection`` on THAT connection, since it
    runs with the connection's stored credentials."""
    import json as _json
    if data.connection_id:
        await check_resource_permissions(
            db, str(current_user.id), str(organization.id),
            "connection", [str(data.connection_id)], "manage_connection",
        )
    else:
        await require_org_permission(
            db, str(current_user.id), str(organization.id), "create_connections",
        )
    config = data.config or {}
    credentials = data.credentials or {}
    if data.connection_id and not credentials:
        # Edit mode: the form doesn't hold the saved secret, so merge the
        # stored connection underneath what the form sent.
        connection = await connection_service.get_connection(db, data.connection_id, organization)
        if connection.active_company_policy is not None:
            raise HTTPException(status_code=403, detail="Tool testing unavailable on a protected connection")
        stored_config = connection.config
        if isinstance(stored_config, str):
            stored_config = _json.loads(stored_config or "{}")
        config = {**(stored_config or {}), **config}
        if connection.credentials:
            credentials = connection.decrypt_credentials()
    result = await connection_service.test_tool_params(
        data_source_type=data.type,
        config=config,
        credentials=credentials,
        tool_name=data.tool_name,
        arguments=data.arguments,
    )
    return result


@router.post("/{connection_id}/test", response_model=ConnectionTestResult)
@requires_resource_permission('connection', 'manage_connection')
async def test_connection(
    connection_id: str,
    overrides: ConnectionTestOverride = None,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Test management credentials independently of the caller's query identity."""
    from app.services.connection_identity import management_requires_user_auth
    connection = await connection_service.get_connection(db, connection_id, organization)
    if connection.active_company_policy is not None and overrides and (overrides.config or overrides.credentials):
        # Live access rules pin the destination and credentials to what is
        # saved (construct_client refuses overrides too); say so plainly
        # instead of reporting it as a connection failure.
        raise AppError.bad_request(
            ErrorCode.CONNECTION_PROTECTED_TEST_SAVED_SETTINGS,
            "Live access rules are on for this connection, so Test connection uses the saved settings. "
            "Save your changes, then test again.",
        )
    result = await connection_service.test_connection(
        db=db,
        connection_id=connection_id,
        organization=organization,
        current_user=current_user if management_requires_user_auth(connection, overrides.config if overrides else None) else None,
        config_overrides=overrides.config if overrides else None,
        credential_overrides=overrides.credentials if overrides else None,
        test_as_email=overrides.test_as_email if overrides else None,
    )
    
    return ConnectionTestResult(
        success=result.get("success", False),
        message=result.get("message", ""),
        connectivity=result.get("connectivity", result.get("success", False)),
        schema_access=result.get("schema_access", False),
        table_count=result.get("table_count", 0),
        timings=result.get("timings"),
        details=result.get("details"),
        member_refused=bool(result.get("member_refused")),
        warning=bool(result.get("warning")),
    )


@router.post("/{connection_id}/kms-diagnostics")
@requires_resource_permission('connection', 'manage_connection')
async def run_kms_diagnostics(
    connection_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """On-site diagnostics of a KMS Lighthouse connection: a report, also when the run fails."""
    from app.data_sources.clients.kms_lighthouse_diagnostics import (
        build_failure_report, route_seconds, start_run, timed_out_report,
    )
    connection = await connection_service.get_connection(db, connection_id, organization)
    if connection.type != "kms_lighthouse":
        raise AppError.bad_request(ErrorCode.CONNECTION_KMS_ONLY, "Diagnostics apply to KMS Lighthouse connections only.")
    config, run_key = connection.config, str(connection.id)
    try:
        client = await connection_service.construct_client(db, connection, current_user)
    except Exception as exc:
        return build_failure_report(config, exc)
    # The run may take 90 s against a remote host: it must not hold a pooled DB connection.
    await release_request_db(db)
    run = start_run(run_key, client)
    if run is None:
        raise AppError.conflict(ErrorCode.CONNECTION_KMS_DIAGNOSTICS_RUNNING,
                                "Diagnostics are already running for this connection.")
    try:
        return await asyncio.wait_for(asyncio.shield(run), route_seconds())
    except asyncio.TimeoutError:
        return timed_out_report(config)


class MemberIdentityPreviewRequest(BaseModel):
    # Unsaved bindings to preview; omit to preview the saved ones.
    member_bindings: Optional[Dict[str, str]] = None


@router.post("/{connection_id}/member-identity/preview")
@requires_resource_permission('connection', 'manage_connection')
async def preview_connection_member_identity(
    connection_id: str,
    body: MemberIdentityPreviewRequest,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Which account each member acts as on this connection, and who is
    blocked for a missing attribute. Full admins only: it reveals member
    attributes."""
    await require_attribute_admin(db, current_user.id, organization.id)
    connection = await connection_service.get_connection(db, connection_id, organization)
    bindings = None
    if body.member_bindings is not None:
        config = connection.config
        if isinstance(config, str):
            import json
            config = json.loads(config or "{}")
        bindings = validate_member_bindings(
            connection.type, (config or {}).get("auth_type"), body.member_bindings
        )
    return await preview_member_identity(db, connection, bindings)


class MemberIdentityTestRequest(BaseModel):
    user_id: str
    # Unsaved bindings to test; omit to test the saved ones.
    member_bindings: Optional[Dict[str, str]] = None


@router.post("/{connection_id}/member-identity/test", response_model=ConnectionTestResult)
@requires_resource_permission('connection', 'manage_connection')
async def test_connection_member_identity(
    connection_id: str,
    body: MemberIdentityTestRequest,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Test the connection as one member: the saved bindings resolved from
    that member's attributes. Full admins only."""
    await require_attribute_admin(db, current_user.id, organization.id)
    connection = await connection_service.get_connection(db, connection_id, organization)
    import json
    config = connection.config
    if isinstance(config, str):
        config = json.loads(config or "{}")
    config = config or {}
    bindings = None
    if body.member_bindings is not None:
        bindings = validate_member_bindings(connection.type, config.get("auth_type"), body.member_bindings)
    elif not member_mapped(connection):
        raise HTTPException(status_code=400, detail="This connection does not map member identities.")
    member = await db.get(User, body.user_id)
    in_org = member is not None and (await db.execute(
        select(Membership.id).where(
            Membership.user_id == str(member.id),
            Membership.organization_id == str(organization.id),
            Membership.deleted_at.is_(None),
        )
    )).first() is not None
    if not in_org:
        raise HTTPException(status_code=404, detail="Member not found")
    try:
        credentials = await resolve_member_credentials(db, connection, member, bindings)
    except AppError as e:
        return ConnectionTestResult(success=False, message=e.message, connectivity=False)
    result = await connection_service.test_connection_params(
        data_source_type=connection.type, config=config, credentials=credentials,
        shared_credentials=False,
    )
    return ConnectionTestResult(
        success=result.get("success", False),
        message=result.get("message", ""),
        connectivity=result.get("connectivity", result.get("success", False)),
        schema_access=result.get("schema_access", False),
        table_count=result.get("table_count", 0),
        timings=result.get("timings"),
        details=result.get("details"),
    )


@router.get("/{connection_id}/kerberos-access")
@requires_resource_permission('connection', 'manage_connection')
async def list_kerberos_access(
    connection_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Admin roster: per-member Kerberos SSO verification status for a connection.

    Since Kerberos SSO stores no secret, this reports the status-only marker
    rows (resolved principal, last verified time, last error) so an admin can
    see, per member, whether delegated access has been confirmed.
    """
    connection = await connection_service.get_connection(db, connection_id, organization)
    return await connection_service.list_kerberos_access(db=db, connection=connection)


@router.post("/{connection_id}/test-my-credentials", response_model=ConnectionTestResult)
async def test_my_connection_credentials(
    connection_id: str,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Test a connection using the current user's saved credentials."""
    connection = await connection_service.get_connection(db, connection_id, organization)
    await _ensure_can_read_connection(db, organization, user, connection)
    result = await connection_service.test_user_connection(
        db=db,
        connection_id=connection_id,
        organization=organization,
        current_user=user,
    )
    return ConnectionTestResult(
        success=result.get("success", False),
        message=result.get("message", ""),
        connectivity=result.get("connectivity", result.get("success", False)),
        schema_access=result.get("schema_access", False),
        table_count=result.get("table_count", 0),
        timings=result.get("timings"),
        details=result.get("details"),
    )


@router.post("/{connection_id}/my-credentials")
async def save_my_connection_credentials(
    connection_id: str,
    data: UserDataSourceCredentialsCreate,
    request: Request,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Save on-prem Windows credentials in the same store runtime reads.

    The legacy datasource credential endpoint writes a different table; new
    file connections must use the canonical connection-scoped credential row.
    OAuth and existing credential flows are deliberately unchanged.
    """
    connection = await connection_service.get_connection(db, connection_id, organization)
    await _ensure_can_read_connection(db, organization, user, connection)
    result = await connection_service.save_windows_user_credentials(db, connection, user, data)
    try:
        await audit_service.log(db=db, organization_id=organization.id,
            action="credentials.updated", user_id=user.id, resource_type="connection",
            resource_id=connection_id, request=request)
    except Exception:
        pass
    return result


@router.delete("/{connection_id}/my-credentials")
async def delete_my_connection_credentials(
    connection_id: str,
    request: Request,
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Disconnect: delete the current user's saved credentials for this connection."""
    connection = await connection_service.get_connection(db, connection_id, organization)
    await _ensure_can_read_connection(db, organization, user, connection)
    result = await connection_service.delete_user_credentials(
        db=db,
        connection_id=connection_id,
        organization=organization,
        current_user=user,
    )
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="connection.my_credentials_deleted",
            user_id=user.id, resource_type="connection", resource_id=str(connection_id),
            request=request,
        )
    except Exception:
        pass
    return result


class QueryIdentityUpdate(BaseModel):
    query_identity: str  # "self" | "service_account"


@router.patch("/{connection_id}/query-identity")
async def set_connection_query_identity(
    connection_id: str,
    data: QueryIdentityUpdate,
    request: Request,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Set the admin/owner query-identity for a delegated connection: run queries as
    the service account or as the user themselves. Persisted per (user, connection).
    """
    from app.services.connection_identity import (
        VALID_IDENTITIES,
        QUERY_IDENTITY_SERVICE,
        SERVICE_ACCOUNT_MARKER_MODE,
        supports_user_token,
        is_admin_or_owner,
        get_user_conn_cred_row,
    )
    from app.models.user_connection_credentials import UserConnectionCredentials
    from app.services.user_data_source_credentials_service import UserDataSourceCredentialsService

    identity = (data.query_identity or "").strip()
    if identity not in VALID_IDENTITIES:
        raise HTTPException(status_code=400, detail="query_identity must be 'self' or 'service_account'")

    connection = await connection_service.get_connection(db, connection_id, organization)
    # Authorize before saying anything about the connection's auth mode; a
    # caller who may not manage it gets the same 404 as an unknown id.
    if not await is_admin_or_owner(db, connection, current_user):
        raise HTTPException(status_code=404, detail="Connection not found")
    if (connection.auth_policy or "system_only") != "user_required" or not supports_user_token(connection):
        raise HTTPException(status_code=400, detail="This connection does not support query-identity selection")
    # Nothing stored on such a connection can read without a signed-in user
    # (resolve_credentials ignores the toggle for it), so a service-account
    # choice would only make the status lie about a run that cannot happen.
    from app.services.connection_identity import management_requires_user_auth
    if identity == QUERY_IDENTITY_SERVICE and management_requires_user_auth(connection):
        raise HTTPException(status_code=400, detail="This connection has no service account: each user must sign in")

    from app.services.credential_coordination import lock_credential_writes
    await lock_credential_writes(db, str(current_user.id))
    row = await get_user_conn_cred_row(db, connection, current_user)
    if row is None:
        # "self" is the default and needs no row. Only persist when choosing the
        # service account before ever connecting — a lightweight marker row.
        if identity == QUERY_IDENTITY_SERVICE:
            row = UserConnectionCredentials(
                connection_id=str(connection.id),
                user_id=str(current_user.id),
                organization_id=str(connection.organization_id),
                auth_mode=SERVICE_ACCOUNT_MARKER_MODE,
                is_active=True,
                is_primary=True,
                metadata_json={"query_identity": QUERY_IDENTITY_SERVICE},
            )
            row.encrypt_credentials({})
            db.add(row)
            await db.commit()
    else:
        md = dict(row.metadata_json) if isinstance(row.metadata_json, dict) else {}
        md["query_identity"] = identity
        row.metadata_json = md
        db.add(row)
        await db.commit()

    await db.commit()  # also release the lock for an unchanged default identity

    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="connection.query_identity_changed",
            user_id=current_user.id, resource_type="connection", resource_id=str(connection_id),
            details={"query_identity": identity}, request=request,
        )
    except Exception:
        pass

    status = await UserDataSourceCredentialsService().build_user_status_for_connection(
        db, connection, current_user, live_test=False
    )
    return status.model_dump() if hasattr(status, "model_dump") else (
        status.dict() if hasattr(status, "dict") else status
    )


@router.post("/{connection_id}/refresh")
@requires_resource_permission('connection', 'manage_connection')
async def refresh_connection_schema(
    connection_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Kick off a background indexing job to refresh the connection's schema.

    Returns immediately with the indexing row. Poll `GET /connections/{id}/indexing`
    to observe progress. Idempotent — re-firing while a job is running returns
    the in-flight row.
    """
    connection = await connection_service.get_connection(db, connection_id, organization)
    row = await indexing_service.start(
        db=db, connection=connection, trigger="manual", triggered_by=str(current_user.id),
    )
    progress = _indexing_to_progress(row)
    return {
        "message": "Schema indexing started." if row.status == "pending" else "Schema indexing in progress.",
        "indexing": progress.model_dump() if progress else None,
    }


@router.post("/{connection_id}/reindex")
@requires_resource_permission('connection', 'manage_connection')
async def reindex_connection(
    connection_id: str,
    force: bool = False,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Kick off a background indexing job.

    Idempotent by default — returns the in-flight row if one exists.
    Pass `?force=true` to cancel any stuck row and start fresh.
    """
    connection = await connection_service.get_connection(db, connection_id, organization)

    # A per-user OAuth connector has no credentials of its own to crawl with —
    # only the OAuth client. Run the discovery as the admin who pressed the
    # button, using their own token, instead of kicking a system-context run
    # that can only 401. (Tool catalogs are a flat list, so "this user's view"
    # and "the connection's view" are the same thing.)
    from app.schemas.data_source_registry import tool_provider_types
    from app.services.connection_identity import (
        get_user_conn_cred_row,
        catalog_requires_user_sign_in,
        row_has_token,
    )

    index_as_user = None
    if connection.type in tool_provider_types() and catalog_requires_user_sign_in(connection):
        row = await get_user_conn_cred_row(db, connection, current_user)
        if row_has_token(row):
            index_as_user = str(current_user.id)
        # Nobody has signed in yet: leave it a system-scoped run, which completes
        # with "discovered when a user signs in" rather than 403-ing on a token
        # the caller was never asked for.

    if force:
        # Stop the run being replaced — not just relabel it. Left running, it
        # kept crawling next to its replacement and the slower of the two
        # published last, over the newer catalog.
        await indexing_service.request_cancel(
            db, connection_id, user_id=index_as_user,
            reason="Cancelled by user reindex request",
        )

    # A forced reindex starts from scratch; a plain one continues an
    # interrupted run of the same crawl, if there is one to continue.
    row = await indexing_service.start(
        db=db, connection=connection, user_id=index_as_user, resume=not force,
        trigger="manual", triggered_by=str(current_user.id),
    )
    progress = _indexing_to_progress(row)
    return {
        "message": "Schema indexing started." if row.status == "pending" else "Schema indexing in progress.",
        "indexing": progress.model_dump() if progress else None,
    }


@router.post("/{connection_id}/my-schema/refresh")
async def refresh_my_connection_schema(
    connection_id: str,
    background: bool = False,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Re-fetch the CURRENT user's accessible schema for a user_required
    connection (their per-user overlay), using their own credentials.

    This is the per-user counterpart to /reindex — which re-indexes the shared
    catalog via the service principal and is admin-only. Here each user refreshes
    only what they can see, so a Fabric/OBO user can pull in tables they gained
    access to without an admin reindex.
    """
    connection = await connection_service.get_connection(db, connection_id, organization)
    await _ensure_can_read_connection(db, organization, current_user, connection)

    if background:
        row = await indexing_service.start(
            db=db, connection=connection, user_id=str(current_user.id), force_refresh=True,
            trigger="manual", triggered_by=str(current_user.id),
        )
        progress = _indexing_to_progress(row)
        return {"indexing": progress.model_dump() if progress else None}

    from app.services.data_source_service import DataSourceService
    from app.models.user_data_source_overlay import UserDataSourceTable
    ds_service = DataSourceService()
    await ds_service.refresh_user_connection_catalog(db, connection, current_user)
    unreadable = ds_service.last_discovery_diagnostics

    # Recompute the user's accessible table count for this connection.
    ds_ids = [str(ds.id) for ds in (connection.data_sources or [])]
    table_count = 0
    if ds_ids:
        result = await db.execute(
            select(func.count(func.distinct(UserDataSourceTable.table_name)))
            .where(
                UserDataSourceTable.data_source_id.in_(ds_ids),
                UserDataSourceTable.user_id == str(current_user.id),
                UserDataSourceTable.is_accessible == True,
            )
        )
        table_count = result.scalar() or 0
    return {"message": "Schema refreshed", "table_count": table_count, "unreadable_datasets": unreadable}


@router.get("/{connection_id}/indexing", response_model=ConnectionIndexingProgress)
async def get_connection_indexing(
    connection_id: str,
    scope: str = "auto",
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Return the latest indexing row for this connection. 404 if none exists.

    `scope` selects which run to report:
      - `auto` (default) — the caller's own per-user catalog run if they have
        one (OneDrive / personal Drive after sign-in), else the org-shared run.
      - `user` — only the caller's per-user run.
      - `org` — only the org-shared run.
    """
    connection = await connection_service.get_connection(db, connection_id, organization)
    await _ensure_can_read_connection(db, organization, current_user, connection)
    row = None
    if scope in ("auto", "user"):
        row = await indexing_service.get_latest(
            db, connection_id, user_id=str(current_user.id)
        )
    if row is None and scope in ("auto", "org"):
        row = await indexing_service.get_latest(db, connection_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No indexing runs found for this connection")
    progress = _indexing_to_progress(row)
    if not await _can_manage_connection(db, organization, current_user, connection):
        # A non-manager only learns about what they can see: the linked-agent
        # count is the caller's visible agents, and the run's raw event log and
        # unreadable-dataset diagnostics (catalog/agent internals) are withheld.
        # The caller's own per-user run is theirs and is returned unredacted.
        if progress.scope != "user":
            stats = dict(progress.stats or {})
            if "synced_domains" in stats:
                stats["synced_domains"] = min(
                    int(stats["synced_domains"] or 0),
                    len(await visible_linked_agents(db, organization, current_user, connection)),
                )
            progress.stats = stats if progress.stats is not None else None
            _strip_unreadable(progress)
            progress.events = []
    return progress


async def _indexing_run_users(db: AsyncSession, rows) -> dict:
    """`{user id: ConnectionIndexingRunUser}` for everyone the runs mention."""
    ids = {
        str(v) for row in rows
        for v in (getattr(row, "user_id", None), getattr(row, "triggered_by_user_id", None)) if v
    }
    if not ids:
        return {}
    found = (await db.execute(select(User.id, User.name, User.email).where(User.id.in_(ids)))).all()
    return {
        str(uid): ConnectionIndexingRunUser(id=str(uid), name=(name or email or None))
        for uid, name, email in found
    }


def _indexing_run(row, users: dict, include_log: bool = False) -> ConnectionIndexingRun:
    stats = row.stats_json or {}
    count = stats.get("table_count", stats.get("tool_count"))
    end = row.finished_at or (datetime.utcnow() if row.started_at and row.is_active() else None)
    duration = (
        max(0.0, round((end - row.started_at).total_seconds(), 1))
        if row.started_at and end else None
    )
    unreadable = stats.get("unreadable_datasets")
    return ConnectionIndexingRun(
        id=str(row.id),
        status=row.status,
        scope="user" if row.user_id else "org",
        scope_user=users.get(str(row.user_id)) if row.user_id else None,
        trigger=row.trigger_source,
        # A person who has since been removed still triggered the run.
        triggered_by=(
            users.get(str(row.triggered_by_user_id))
            or ConnectionIndexingRunUser(id=str(row.triggered_by_user_id))
        ) if row.triggered_by_user_id else None,
        created_at=_iso_utc(row.created_at),
        started_at=_iso_utc(row.started_at),
        finished_at=_iso_utc(row.finished_at),
        last_activity_at=_iso_utc(row.last_activity_at),
        duration_s=duration,
        phase=row.phase,
        progress_done=row.progress_done or 0,
        progress_total=row.progress_total or 0,
        error=row.error,
        item_count=int(count) if isinstance(count, (int, float)) and row.status == "completed" else None,
        item_noun=stats.get("item_noun"),
        item_noun_plural=stats.get("item_noun_plural"),
        skipped_count=int(
            stats.get("unreadable_dataset_count")
            or (len(unreadable) if isinstance(unreadable, list) else 0)
        ),
        attempt=row.attempt or 1,
        stats=stats if include_log else None,
        events=(row.events_json or []) if include_log else None,
    )


@router.get("/{connection_id}/indexing/runs", response_model=ConnectionIndexingRunList)
@requires_resource_permission('connection', 'manage_connection')
async def list_connection_indexing_runs(
    connection_id: str,
    limit: int = Query(20, ge=1, le=100),
    offset: PageOffset = 0,
    status: Optional[str] = Query(None, pattern="^(pending|running|completed|failed|cancelled)$"),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """The connection's indexing runs, newest first: what started each one,
    who asked for it, how it ended. Connection managers only — the history
    covers every scope, including other people's personal catalog runs.

    The log of a run is read with `GET …/indexing/runs/{run_id}`.
    """
    await connection_service.get_connection(db, connection_id, organization)
    rows, total = await indexing_service.list_runs(
        db, connection_id, limit=limit, offset=offset, status=status,
    )
    users = await _indexing_run_users(db, rows)
    return ConnectionIndexingRunList(
        runs=[_indexing_run(row, users) for row in rows],
        total=total, limit=limit, offset=offset,
    )


@router.get("/{connection_id}/indexing/runs/{run_id}", response_model=ConnectionIndexingRun)
@requires_resource_permission('connection', 'manage_connection')
async def get_connection_indexing_run(
    connection_id: str,
    run_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """One indexing run with its log and statistics. 404 when the run is not
    one of this connection's."""
    await connection_service.get_connection(db, connection_id, organization)
    row = await indexing_service.get_run(db, connection_id, run_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Indexing run not found")
    users = await _indexing_run_users(db, [row])
    return _indexing_run(row, users, include_log=True)


@router.post("/{connection_id}/my-schema/indexing/cancel")
async def cancel_my_connection_indexing(
    connection_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Stop the caller's OWN catalog sync for this connection (the run started
    by sign-in or `my-schema/refresh`). Any user who can read the connection
    may stop their own run; nobody else's. 404 when it is not running."""
    connection = await connection_service.get_connection(db, connection_id, organization)
    await _ensure_can_read_connection(db, organization, current_user, connection)
    row = await indexing_service.request_cancel(db, connection_id, user_id=str(current_user.id))
    if row is None:
        raise HTTPException(status_code=404, detail="No active catalog sync to cancel")
    progress = _indexing_to_progress(row)
    return {
        "message": "Catalog sync cancellation requested.",
        "indexing": progress.model_dump() if progress else None,
    }


@router.post("/{connection_id}/indexing/cancel")
@requires_resource_permission('connection', 'manage_connection')
async def cancel_connection_indexing(
    connection_id: str,
    user_id: Optional[str] = None,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Stop the in-flight indexing run for this connection.

    Signals the background runner to abort cooperatively — killing a long
    QVD→Parquet convert mid-stream — and marks the run `cancelled`. Works
    whichever worker serves it (the run watches its row). Idempotent: 404 only
    when there is no active run to stop.

    Without `user_id` this stops the org-shared run; with it, that user's own
    catalog sync (connection managers only). What the run finished is kept and
    the next reindex continues from it.
    """
    await connection_service.get_connection(db, connection_id, organization)
    row = await indexing_service.request_cancel(db, connection_id, user_id=user_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No active indexing to cancel")
    progress = _indexing_to_progress(row)
    return {
        "message": "Indexing cancellation requested.",
        "indexing": progress.model_dump() if progress else None,
    }


async def _ensure_can_read_connection(db, organization, current_user, connection):
    """Allow read if user is admin, has an explicit connection grant, or the
    connection backs a data source the user can access (public DS or DS grant).
    Raises 403 otherwise.
    """
    resolved = await resolve_permissions(db, str(current_user.id), str(organization.id))
    if FULL_ADMIN in resolved.org_permissions or resolved.has_org_permission("manage_connections"):
        return
    if resolved.has_resource_permission("connection", str(connection.id), "view"):
        return
    # Connection managers (incl. its owner) can read what they manage.
    if resolved.has_resource_permission("connection", str(connection.id), "manage_connection"):
        return
    granted_ds_ids = {
        rid for (rtype, rid) in resolved.resource_permissions if rtype == "data_source"
    }
    public_rows = await db.execute(
        select(DataSource.id).where(
            DataSource.organization_id == str(organization.id),
            DataSource.is_public.is_(True),
        )
    )
    accessible_ds_ids = granted_ds_ids | {str(r) for (r,) in public_rows.all()}
    if connection.data_sources and any(str(ds.id) in accessible_ds_ids for ds in connection.data_sources):
        return
    raise HTTPException(status_code=403, detail="Access denied to this connection")


async def _can_manage_connection(db, organization, current_user, connection) -> bool:
    """Connection managers (full admin, org ``manage_connections``, or a
    per-connection ``manage_connection`` grant) see the whole connection:
    every catalog table, every linked agent, the raw indexing log."""
    resolved = await resolve_permissions(db, str(current_user.id), str(organization.id))
    return (
        FULL_ADMIN in resolved.org_permissions
        or resolved.has_org_permission("manage_connections")
        or resolved.has_resource_permission("connection", str(connection.id), "manage_connection")
    )


async def visible_linked_agents(db, organization, current_user, connection) -> list:
    """The agents linked to ``connection`` that this caller may see.

    The one visibility rule every connection read surface shares
    (accessible-agents, indexing, tables): connection managers see every
    linked agent; everyone else sees an agent only when they can access it
    (public, or a direct/group/role grant) AND its publishing lifecycle shows
    it to them (``filter_live_data_sources``: no disabled/inactive agents,
    drafts only to their managers, development agents only to agent admins) —
    the same rules as the agent list.
    """
    linked = [
        ds for ds in (connection.data_sources or [])
        if getattr(ds, "deleted_at", None) is None
    ]
    if await _can_manage_connection(db, organization, current_user, connection):
        return linked
    from app.core.permission_resolver import get_accessible_data_source_ids
    from app.services.data_source_service import DataSourceService
    all_access, accessible_ids = await get_accessible_data_source_ids(
        db, str(current_user.id), str(organization.id)
    )
    allowed = set(map(str, accessible_ids))
    accessible = [
        ds for ds in linked
        if all_access or getattr(ds, "is_public", False) or str(ds.id) in allowed
    ]
    return await DataSourceService().filter_live_data_sources(
        db, accessible, current_user, organization
    )


@router.get("/{connection_id}/accessible-agents")
async def get_connection_accessible_agents(
    connection_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Linked agents visible to this viewer, without exposing hidden agent names."""
    connection = await connection_service.get_connection(db, connection_id, organization)
    await _ensure_can_read_connection(db, organization, current_user, connection)
    agents = [
        {"id": str(agent.id), "name": agent.name, "icon": agent.icon}
        for agent in await visible_linked_agents(db, organization, current_user, connection)
    ]
    return sorted(agents, key=lambda agent: (agent["name"].casefold(), agent["id"]))


@router.get("/{connection_id}/tables", response_model=List[ConnectionTableSchema])
async def get_connection_tables(
    connection_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Get tables for a connection."""
    # The only caller that genuinely walks the catalog, so it is the only one
    # that asks for it to be loaded.
    connection = await connection_service.get_connection(
        db, connection_id, organization, with_tables=True
    )
    await _ensure_can_read_connection(db, organization, current_user, connection)

    # Non-managers see only the tables their visible agents have selected:
    # a table deselected on every agent they can use is not theirs to browse.
    selected_ids = None
    can_manage = await _can_manage_connection(db, organization, current_user, connection)
    if not can_manage:
        resolved = await resolve_permissions(db, str(current_user.id), str(organization.id))
        linked_ids = {str(ds.id) for ds in (connection.data_sources or [])}
        manages_linked_agent = any(
            resolved.has_resource_permission("data_source", ds_id, "manage")
            for ds_id in linked_ids
        )
        if not manages_linked_agent:
            agent_ids = [
                str(ds.id) for ds in
                await visible_linked_agents(db, organization, current_user, connection)
            ]
            selected_ids = set()
            if agent_ids:
                rows = await db.execute(
                    select(DataSourceTable.connection_table_id).where(
                        DataSourceTable.datasource_id.in_(agent_ids),
                        DataSourceTable.is_active.is_(True),
                        DataSourceTable.connection_table_id.isnot(None),
                    )
                )
                selected_ids = {str(r) for (r,) in rows.all()}

    result = []
    visible = await visible_company_tables(db, connection)
    from app.services.fabric_company_policy import reader_columns
    allowed_columns = await reader_columns(db, connection, current_user) if visible is not None else {}
    for table in (connection.connection_tables or []):
        if visible is not None and table.name not in visible:
            continue
        # BOW custom tables are served by their own endpoint; they are not
        # introspected source tables and must not appear here. Soft-deleted
        # rows must not appear either.
        if table.kind == KIND_BOW or table.deleted_at is not None:
            continue
        if selected_ids is not None and str(table.id) not in selected_ids:
            continue
        result.append(ConnectionTableSchema(
            id=str(table.id),
            name=table.name,
            column_count=len(allowed_columns.get(table.name, table.columns or [])),
            preview_supported=can_manage and is_previewable_table(connection.type, table),
        ))
    return result


@router.get("/{connection_id}/completions")
@requires_resource_permission('connection', 'manage_connection')
async def get_connection_completions(
    connection_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Table and column names for the query editor's suggestions.

    Gated like the editors that use it (table preview, custom tables): only a
    connection manager writes queries against the source here. Each name comes
    with the text to insert, quoted only where the dialect needs it.
    """
    connection = await connection_service.get_connection(db, connection_id, organization)
    return await table_preview_service.completions(db, connection, current_user)


@router.get(
    "/{connection_id}/tables/{table_id}/preview/sql",
    response_model=ConnectionTablePreviewSqlSchema,
)
@requires_resource_permission('connection', 'manage_connection')
async def preview_connection_table_sql(
    connection_id: str,
    table_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """The preview query for one table, built from the catalog but *not run*.

    The modal fetches this on open so it can show what would run; the source is
    only queried once the manager presses Run (GET .../preview). No row data is
    read here, so there is nothing to audit.
    """
    connection = await connection_service.get_connection(db, connection_id, organization)
    table = await table_preview_service.get_table(db, connection, table_id)
    return table_preview_service.sql_only(connection, table)


@router.get(
    "/{connection_id}/tables/{table_id}/preview",
    response_model=ConnectionTablePreviewSchema,
)
@requires_resource_permission('connection', 'manage_connection')
async def preview_connection_table(
    connection_id: str,
    table_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    run_id: Optional[str] = Depends(query_run_id),
):
    """Sample rows from one introspected table, for connection managers.

    The query is built server-side from the catalog row (quoted for the
    source's dialect) — the caller only names which table. With
    ``X-Query-Run-Id`` the caller can stop it (``/api/query-runs/{id}/stop``).
    """
    connection = await connection_service.get_connection(db, connection_id, organization)
    table = await table_preview_service.get_table(db, connection, table_id)
    result = await query_run_service.run(
        run_id, lambda: table_preview_service.preview(db, connection, table, current_user),
        user_id=str(current_user.id), organization_id=str(organization.id), kind="table_preview",
    )
    try:
        # Reading source rows is data access, not configuration: record it.
        await audit_service.log(
            db, organization_id=str(organization.id), user_id=str(current_user.id),
            action="connection.table.previewed",
            resource_type="connection", resource_id=str(connection.id),
            details={"connection": connection.name, "table": table.name},
        )
    except Exception:
        pass
    return result


# ==================== Custom Tables (BOW-managed, materialized) ====================
#
# A custom table is admin-authored SQL on a connection, materialized to an
# encrypted local artifact on a schedule and served to agents from there instead
# of the source. Connection-scoped by ownership (one artifact shared by every
# agent that activates it), gated on `manage_connection`.

async def _active_agent_count(db: AsyncSession, connection_table_id: str) -> int:
    row = await db.execute(
        select(func.count(DataSourceTable.id)).where(
            DataSourceTable.connection_table_id == str(connection_table_id),
            DataSourceTable.is_active.is_(True),
        )
    )
    return int(row.scalar() or 0)


@router.get("/{connection_id}/custom-queries", response_model=List[CustomQuerySchema])
@requires_resource_permission('connection', 'manage_connection')
async def list_custom_queries(
    connection_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    await custom_query_service.ensure_enabled(db, organization)
    connection = await connection_service.get_connection(db, connection_id, organization)
    rows = await custom_query_service.list_custom_queries(db, str(connection.id))
    ids = [r.id for r in rows]
    active = await custom_table_runs.active_runs(db, ids)
    retries = await custom_table_runs.pending_retries(db, ids)
    return [
        CustomQuerySchema.from_model(
            r,
            await _active_agent_count(db, r.id),
            next_run_at=custom_query_service.next_run_at(str(r.id)),
            refresh_progress=_refresh_progress(active.get(str(r.id))),
            active_run=active.get(str(r.id)),
            next_retry=retries.get(str(r.id)),
        )
        for r in rows
    ]


def _refresh_progress(run: Optional[dict]) -> Optional[dict]:
    """How far a running refresh has got, in the shape the table list reads."""
    if not run or run.get("status") != "running":
        return None
    return {"rows": run.get("rows") or 0, "source_rows": run.get("source_rows"),
            "started_at": run["started_at"].isoformat() if run.get("started_at") else None,
            "trigger": run.get("trigger")}


async def _custom_query_schema(db: AsyncSession, cq) -> CustomQuerySchema:
    """One table with its run in flight and any retry that is waiting."""
    active = await custom_table_runs.active_runs(db, [cq.id])
    retries = await custom_table_runs.pending_retries(db, [cq.id])
    return CustomQuerySchema.from_model(
        cq, await _active_agent_count(db, cq.id),
        next_run_at=custom_query_service.next_run_at(str(cq.id)),
        refresh_progress=_refresh_progress(active.get(str(cq.id))),
        active_run=active.get(str(cq.id)),
        next_retry=retries.get(str(cq.id)),
    )


@router.post("/{connection_id}/custom-queries/preview", response_model=CustomQueryPreviewResponse)
@requires_resource_permission('connection', 'manage_connection')
async def preview_custom_query(
    connection_id: str,
    payload: CustomQueryPreviewRequest,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    run_id: Optional[str] = Depends(query_run_id),
):
    """Run the admin's SQL bounded to 100 rows, plus an estimate of what
    materializing it unbounded would cost. With ``X-Query-Run-Id`` the caller
    can stop it (``/api/query-runs/{id}/stop``)."""
    await custom_query_service.ensure_enabled(db, organization)
    connection = await connection_service.get_connection(db, connection_id, organization)
    return await query_run_service.run(
        run_id,
        lambda: custom_query_service.preview(
            db, connection, payload.definition_sql, current_user, target=payload.target,
            refresh_config=payload.refresh_config.model_dump() if payload.refresh_config else None,
            schedule=payload.model_dump(
                include={"refresh_schedule_mode", "refresh_interval_minutes", "refresh_at_time", "refresh_cron"}),
        ),
        user_id=str(current_user.id), organization_id=str(organization.id), kind="custom_query_preview",
    )


@router.get("/{connection_id}/custom-queries/targets", response_model=List[CustomQueryTarget])
@requires_resource_permission('connection', 'manage_connection')
async def list_custom_query_targets(
    connection_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Where a custom table on this connection can run — Power BI semantic
    models from the indexed catalog. Empty for connectors that need no target."""
    await custom_query_service.ensure_enabled(db, organization)
    connection = await connection_service.get_connection(db, connection_id, organization)
    return await custom_query_service.list_targets(db, connection)


@router.get("/{connection_id}/custom-queries/capability", response_model=CustomQueryCapability)
@requires_resource_permission('connection', 'manage_connection')
async def custom_query_capability(
    connection_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Whether this connection can host a custom table right now. For callers
    deciding whether to offer one (the result card's "save as cached table"):
    answered from the connection alone, so a connection admin gets an answer
    without also managing an agent that uses it."""
    connection = await connection_service.get_connection(db, connection_id, organization)
    try:
        await custom_query_service.ensure_enabled(db, organization)
    except HTTPException:
        # Switched off for the organization: an answer, not an error, so the
        # caller simply does not offer the action.
        return custom_query_service.capability(connection, enabled=False)
    return custom_query_service.capability(connection, enabled=True)


@router.get("/{connection_id}/custom-queries/progress", response_model=CustomQueryProgress)
@requires_resource_permission('connection', 'manage_connection')
async def custom_query_progress(
    connection_id: str,
    name: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """One custom table's load state, by name. What a saving dialog polls: its
    cost does not grow with the number of custom tables on the connection."""
    await custom_query_service.ensure_enabled(db, organization)
    connection = await connection_service.get_connection(db, connection_id, organization)
    return await custom_query_service.progress_of(db, str(connection.id), name)


@router.get("/{connection_id}/custom-queries/from-result/{tool_execution_id}",
            response_model=CustomQueryFromResult)
@requires_resource_permission('connection', 'manage_connection')
async def custom_query_from_result(
    connection_id: str,
    tool_execution_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """The query behind a result the agent produced, to start a custom table
    from ("save as cached table"). Nothing is created here."""
    await custom_query_service.ensure_enabled(db, organization)
    connection = await connection_service.get_connection(db, connection_id, organization)
    definition = await custom_query_service.definition_from_result(
        db, connection, organization, current_user, tool_execution_id)
    return CustomQueryFromResult(definition_sql=definition)


def _column_edits(payload):
    """The admin's column edits as plain dicts holding only the fields that
    were actually sent, or None when the payload does not carry any."""
    if payload.columns is None:
        return None
    return [c.model_dump(exclude_unset=True) for c in payload.columns]


async def _manageable_agent_ids(db, organization, user, connection) -> set:
    """The agents on `connection` that `user` may manage.

    Managing a connection does not make someone a manager of every agent
    built on it: a private agent's tables are its owner's choice. Only these
    agents are listed for, and can be given, a new custom table."""
    from app.core.permission_resolver import get_ds_ids_with_permission

    on_connection = {str(ds.id) for ds in (connection.data_sources or [])
                     if getattr(ds, "deleted_at", None) is None}
    everything, ids = await get_ds_ids_with_permission(db, str(user.id), str(organization.id), "manage")
    return on_connection if everything else on_connection & {str(i) for i in ids}


@router.get("/{connection_id}/custom-queries/agents", response_model=List[CustomQueryAgent])
@requires_resource_permission('connection', 'manage_connection')
async def list_custom_query_agents(
    connection_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """The agents on this connection, for the "Add to agents" list of the
    custom table save dialog."""
    await custom_query_service.ensure_enabled(db, organization)
    connection = await connection_service.get_connection(db, connection_id, organization)
    manageable = await _manageable_agent_ids(db, organization, current_user, connection)
    agents = [CustomQueryAgent(id=str(ds.id), name=ds.name or "")
              for ds in (connection.data_sources or []) if str(ds.id) in manageable]
    return sorted(agents, key=lambda a: a.name.lower())


@router.post("/{connection_id}/custom-queries", response_model=CustomQuerySchema)
@requires_resource_permission('connection', 'manage_connection')
async def create_custom_query(
    connection_id: str,
    payload: CustomQueryCreate,
    wait: bool = False,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    await custom_query_service.ensure_enabled(db, organization)
    connection = await connection_service.get_connection(db, connection_id, organization)
    asked = [i for i in (payload.activate_for_datasource_ids or []) if i]
    if payload.activate_for_datasource_id:
        asked.append(payload.activate_for_datasource_id)
    if asked:
        # Agents of other connections are ignored (they never get the table);
        # an agent on this one that the person does not manage is refused.
        on_connection = {str(ds.id) for ds in (connection.data_sources or [])}
        manageable = await _manageable_agent_ids(db, organization, current_user, connection)
        if any(str(i) in on_connection and str(i) not in manageable for i in asked):
            raise HTTPException(status_code=403,
                                detail="You can add the table only to agents you manage.")
    cq = await custom_query_service.create(
        db, connection,
        name=payload.name,
        definition_sql=payload.definition_sql,
        description=payload.description,
        refresh_schedule_mode=payload.refresh_schedule_mode,
        refresh_interval_minutes=payload.refresh_interval_minutes,
        refresh_at_time=payload.refresh_at_time,
        refresh_cron=payload.refresh_cron,
        current_user=current_user,
        organization=organization,
        activate_for_datasource_id=payload.activate_for_datasource_id,
        activate_for_datasource_ids=payload.activate_for_datasource_ids,
        target=payload.target,
        refresh_mode=payload.refresh_mode,
        refresh_config=payload.refresh_config.model_dump(exclude_unset=True) if payload.refresh_config else None,
        columns=_column_edits(payload),
        wait=wait,
    )
    try:
        await audit_service.log(
            db, organization_id=str(organization.id), user_id=str(current_user.id),
            action="connection.custom_query.created",
            resource_type="connection", resource_id=str(connection.id),
            details={"connection": connection.name, "name": cq.name, "rows": cq.no_rows,
                     "refresh_mode": cq.refresh_mode},
        )
    except Exception:
        pass
    return await _custom_query_schema(db, cq)


@router.put("/{connection_id}/custom-queries/{cq_id}", response_model=CustomQuerySchema)
@requires_resource_permission('connection', 'manage_connection')
async def update_custom_query(
    connection_id: str,
    cq_id: str,
    payload: CustomQueryUpdate,
    wait: bool = False,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    await custom_query_service.ensure_enabled(db, organization)
    connection = await connection_service.get_connection(db, connection_id, organization)
    cq = await custom_query_service.get_custom_query(db, str(connection.id), cq_id)
    cq = await custom_query_service.update(
        db, connection, cq,
        name=payload.name,
        definition_sql=payload.definition_sql,
        description=payload.description,
        refresh_schedule_mode=payload.refresh_schedule_mode,
        refresh_interval_minutes=payload.refresh_interval_minutes,
        refresh_at_time=payload.refresh_at_time,
        refresh_cron=payload.refresh_cron,
        current_user=current_user,
        wait=wait,
        organization_timezone=await custom_query_service._org_timezone(db, organization),
        refresh_mode=payload.refresh_mode,
        refresh_config=payload.refresh_config.model_dump(exclude_unset=True) if payload.refresh_config else None,
        columns=_column_edits(payload),
        **({"target": payload.target} if "target" in payload.model_fields_set else {}),
    )
    try:
        await audit_service.log(
            db, organization_id=str(organization.id), user_id=str(current_user.id),
            action="connection.custom_query.updated",
            resource_type="connection", resource_id=str(connection.id),
            details={"connection": connection.name, "name": cq.name},
        )
    except Exception:
        pass
    return await _custom_query_schema(db, cq)


@router.post("/{connection_id}/custom-queries/{cq_id}/refresh", response_model=CustomQuerySchema)
@requires_resource_permission('connection', 'manage_connection')
async def refresh_custom_query(
    connection_id: str,
    cq_id: str,
    full: bool = False,
    wait: bool = False,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Refresh now. `full=true` rebuilds an incremental table from scratch
    instead of reading only what is new.

    Returns at once with the refresh queued as a job (`active_run`); follow it
    through the table list or its runs. `wait=true` runs it inside this
    request instead and answers when it is done (400 with the error if it
    fails), for scripts that want one call.
    """
    await custom_query_service.ensure_enabled(db, organization)
    connection = await connection_service.get_connection(db, connection_id, organization)
    cq = await custom_query_service.get_custom_query(db, str(connection.id), cq_id)
    if wait:
        cq = await custom_query_service.refresh_now(db, connection, cq, current_user=current_user, full=full)
    else:
        await custom_query_service.submit(db, connection, cq, current_user=current_user, full=full)
        await db.refresh(cq)
    return await _custom_query_schema(db, cq)


@router.post("/{connection_id}/custom-queries/{cq_id}/refresh/stop", response_model=CustomQueryStopResult)
@requires_resource_permission('connection', 'manage_connection')
async def stop_custom_query_refresh(
    connection_id: str,
    cq_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Stop the table's refresh in flight, whichever worker runs it, or call
    off a retry that is waiting. The previous data keeps being served."""
    await custom_query_service.ensure_enabled(db, organization)
    connection = await connection_service.get_connection(db, connection_id, organization)
    cq = await custom_query_service.get_custom_query(db, str(connection.id), cq_id)
    run = await custom_query_service.stop(db, cq, current_user=current_user)
    if run is None:
        return CustomQueryStopResult(stopped=False)
    try:
        await audit_service.log(
            db, organization_id=str(organization.id), user_id=str(current_user.id),
            action="connection.custom_query.refresh_stopped",
            resource_type="connection", resource_id=str(connection.id),
            details={"connection": connection.name, "name": cq.name, "run_id": run.get("id")},
        )
    except Exception:
        pass
    return CustomQueryStopResult(stopped=True, run=run)


@router.get("/{connection_id}/custom-queries/{cq_id}/runs", response_model=CustomTableRunList)
@requires_resource_permission('connection', 'manage_connection')
async def list_custom_query_runs(
    connection_id: str,
    cq_id: str,
    limit: ClampedLimit = 20,
    before: Optional[str] = None,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """The table's refresh history, newest first."""
    await custom_query_service.ensure_enabled(db, organization)
    connection = await connection_service.get_connection(db, connection_id, organization)
    cq = await custom_query_service.get_custom_query(db, str(connection.id), cq_id)
    return await custom_table_runs.list_runs(db, str(cq.id), limit=max(1, min(limit, 100)), before=before)


@router.get("/{connection_id}/custom-queries/{cq_id}/runs/{run_id}", response_model=CustomTableRunDetail)
@requires_resource_permission('connection', 'manage_connection')
async def get_custom_query_run(
    connection_id: str,
    cq_id: str,
    run_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """One refresh in full: the query as sent, each window, and its log."""
    await custom_query_service.ensure_enabled(db, organization)
    connection = await connection_service.get_connection(db, connection_id, organization)
    cq = await custom_query_service.get_custom_query(db, str(connection.id), cq_id)
    run = await custom_table_runs.get_run(db, str(cq.id), run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return run


@router.delete("/{connection_id}/custom-queries/{cq_id}")
@requires_resource_permission('connection', 'manage_connection')
async def delete_custom_query(
    connection_id: str,
    cq_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    await custom_query_service.ensure_enabled(db, organization)
    connection = await connection_service.get_connection(db, connection_id, organization)
    cq = await custom_query_service.get_custom_query(db, str(connection.id), cq_id)
    name = cq.name
    res = await custom_query_service.delete(db, connection, cq)
    try:
        await audit_service.log(
            db, organization_id=str(organization.id), user_id=str(current_user.id),
            action="connection.custom_query.deleted",
            resource_type="connection", resource_id=str(connection.id),
            details={"connection": connection.name, "name": name},
        )
    except Exception:
        pass
    return res


# ==================== Custom Table RLS ====================

@router.get("/{connection_id}/custom-queries/rls-options", response_model=CustomQueryRlsOptions)
@requires_resource_permission('connection', 'manage_connection')
async def custom_query_rls_options(
    connection_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """What the policy editor can offer — drawn from what this org actually has.

    Profile attribute keys come from the memberships that have synced, not from
    a hardcoded Entra list: binding a policy to an attribute the org does not
    sync produces an empty relation under default-deny, and the editor should
    make that impossible rather than diagnosable.
    """
    await custom_query_service.ensure_enabled(db, organization)
    custom_query_service.ensure_rls_licensed()
    await connection_service.get_connection(db, connection_id, organization)

    from app.models.group import Group
    from app.models.membership import Membership
    from app.models.role import Role
    from app.models.user import User as UserModel
    from app.services.rls_identity_service import available_attribute_keys

    groups = (await db.execute(
        select(Group.id, Group.name).where(Group.organization_id == str(organization.id))
    )).all()
    roles = (await db.execute(
        select(Role.id, Role.name).where(Role.organization_id == str(organization.id))
    )).all()
    members = (await db.execute(
        select(UserModel.id, UserModel.email)
        .join(Membership, Membership.user_id == UserModel.id)
        .where(Membership.organization_id == str(organization.id))
    )).all()

    return CustomQueryRlsOptions(
        attribute_keys=await available_attribute_keys(db, str(organization.id)),
        custom_attribute_keys=await available_attribute_keys(db, str(organization.id), custom=True),
        groups=[RlsPrincipal(id=str(i), name=n or "") for i, n in groups],
        roles=[RlsPrincipal(id=str(i), name=n or "") for i, n in roles],
        members=[RlsPrincipal(id=str(i), name=e or "") for i, e in members],
    )


@router.put("/{connection_id}/custom-queries/{cq_id}/rls", response_model=CustomQuerySchema)
@requires_resource_permission('connection', 'manage_connection')
async def set_custom_query_rls(
    connection_id: str,
    cq_id: str,
    payload: CustomQueryRlsUpdate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    await custom_query_service.ensure_enabled(db, organization)
    connection = await connection_service.get_connection(db, connection_id, organization)
    cq = await custom_query_service.get_custom_query(db, str(connection.id), cq_id)
    before = {
        "rls_enabled": bool(cq.rls_enabled),
        "rls_mode": cq.rls_mode,
        "rls_policy": cq.rls_policy,
        "rls_default_deny": bool(cq.rls_default_deny),
    }
    cq = await custom_query_service.set_rls(
        db, cq,
        rls_enabled=payload.rls_enabled,
        rls_mode=payload.rls_mode,
        rls_policy=payload.rls_policy,
        rls_default_deny=payload.rls_default_deny,
    )
    try:
        # Who changed a row policy, and from what to what. This is the record an
        # auditor asks for, so it carries both sides rather than just the new one.
        await audit_service.log(
            db, organization_id=str(organization.id), user_id=str(current_user.id),
            action="connection.custom_query.rls_changed",
            resource_type="connection", resource_id=str(connection.id),
            details={
                "connection": connection.name,
                "name": cq.name,
                "before": before,
                "after": {
                    "rls_enabled": bool(cq.rls_enabled),
                    "rls_mode": cq.rls_mode,
                    "rls_policy": cq.rls_policy,
                    "rls_default_deny": bool(cq.rls_default_deny),
                },
            },
        )
    except Exception:
        pass
    return CustomQuerySchema.from_model(
        cq, await _active_agent_count(db, cq.id),
        next_run_at=custom_query_service.next_run_at(str(cq.id)),
    )


@router.put("/{connection_id}/custom-queries/{cq_id}/cls", response_model=CustomQuerySchema)
@requires_resource_permission('connection', 'manage_connection')
async def set_custom_query_cls(
    connection_id: str,
    cq_id: str,
    payload: CustomQueryClsUpdate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """Store which columns each person sees on this relation."""
    await custom_query_service.ensure_enabled(db, organization)
    connection = await connection_service.get_connection(db, connection_id, organization)
    cq = await custom_query_service.get_custom_query(db, str(connection.id), cq_id)
    before = {
        "cls_enabled": bool(cq.cls_enabled),
        "cls_policy": cq.cls_policy,
    }
    cq = await custom_query_service.set_cls(
        db, cq,
        cls_enabled=payload.cls_enabled,
        cls_policy=payload.cls_policy,
    )
    try:
        # Who changed a column policy, and from what to what — the record an
        # auditor asks for, carrying both sides rather than just the new one.
        await audit_service.log(
            db, organization_id=str(organization.id), user_id=str(current_user.id),
            action="connection.custom_query.cls_changed",
            resource_type="connection", resource_id=str(connection.id),
            details={
                "connection": connection.name,
                "name": cq.name,
                "before": before,
                "after": {
                    "cls_enabled": bool(cq.cls_enabled),
                    "cls_policy": cq.cls_policy,
                },
            },
        )
    except Exception:
        logging.getLogger(__name__).exception("audit log failed for connection.custom_query.cls_changed")
    return CustomQuerySchema.from_model(
        cq, await _active_agent_count(db, cq.id),
        next_run_at=custom_query_service.next_run_at(str(cq.id)),
    )


@router.post("/{connection_id}/custom-queries/{cq_id}/rls/preview",
             response_model=CustomQueryRlsPreviewResponse)
@requires_resource_permission('connection', 'manage_connection')
async def preview_custom_query_as_user(
    connection_id: str,
    cq_id: str,
    payload: CustomQueryRlsPreviewRequest,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """See the rows one member would get — optionally under an unsaved policy."""
    await custom_query_service.ensure_enabled(db, organization)
    connection = await connection_service.get_connection(db, connection_id, organization)
    cq = await custom_query_service.get_custom_query(db, str(connection.id), cq_id)
    return await custom_query_service.preview_as_user(
        db, organization, cq, payload.user_id,
        overrides={
            "rls_enabled": payload.rls_enabled,
            "rls_mode": payload.rls_mode,
            "rls_policy": payload.rls_policy,
            "rls_default_deny": payload.rls_default_deny,
            "cls_enabled": payload.cls_enabled,
            "cls_policy": payload.cls_policy,
        },
    )


# ==================== Tool Management Routes (MCP / Custom API) ====================


def _tool_schema(t) -> ConnectionToolSchema:
    return ConnectionToolSchema(
        id=str(t.id),
        name=t.name,
        description=t.description,
        is_enabled=t.is_enabled,
        policy=t.policy,
        policy_locked=bool(getattr(t, "policy_locked", False)),
        effect=getattr(t, "effect", None),
        source=getattr(t, "source", None),
        connection_id=str(t.connection_id),
        input_schema=t.input_schema,
        output_schema=t.output_schema,
    )

@router.post("/{connection_id}/refresh-tools", response_model=List[ConnectionToolSchema])
@requires_resource_permission('connection', 'manage_connection')
async def refresh_connection_tools(
    connection_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Refresh/discover tools for an MCP or Custom API connection."""
    connection = await connection_service.get_connection(db, connection_id, organization)
    tools = await connection_service.refresh_tools(db, connection, current_user)
    return [
        _tool_schema(t)
        for t in tools
    ]


@router.get("/{connection_id}/tools", response_model=List[ConnectionToolSchema])
async def get_connection_tools_list(
    connection_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Get all tools for a connection."""
    connection = await connection_service.get_connection(db, connection_id, organization)
    await _ensure_can_read_connection(db, organization, current_user, connection)
    tools = await connection_service.get_connection_tools(db, connection_id)
    # A built-in action the code no longer has stays as a switched-off row
    # (history points at it) but is not offered for management.
    return [
        _tool_schema(t)
        for t in tools
        if not (t.metadata_json or {}).get("stale")
    ]


@router.get("/{connection_id}/tools/permissions")
async def get_connection_tool_permissions(
    connection_id: str,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Which permissions each built-in write action is missing for the caller.

    Reads the scopes on the token the caller's calls would use (their own
    Microsoft sign-in, or the connection's app). ``known`` is False when no
    token is available yet (not signed in) or it cannot be read; nothing is
    refused on that basis — the call itself reports the provider's answer.
    """
    import asyncio
    from app.data_sources.clients.connector_actions import (
        NATIVE_ACTION_TYPES, actions_for_type, missing_scopes,
    )
    from app.errors.redact import redact_error
    connection = await connection_service.get_connection(db, connection_id, organization)
    await _ensure_can_read_connection(db, organization, current_user, connection)
    if connection.type not in NATIVE_ACTION_TYPES:
        return {"known": False, "granted": [], "missing": {}}
    try:
        client = await connection_service.construct_client(db, connection, current_user)
        if hasattr(client, "_token"):
            await asyncio.to_thread(client._token)
        granted = client.granted_scopes() if hasattr(client, "granted_scopes") else None
    except Exception as e:
        return {"known": False, "granted": [], "missing": {}, "reason": redact_error(e)[:200]}
    if granted is None:
        return {"known": False, "granted": [], "missing": {}}
    return {
        "known": True,
        "granted": sorted(granted),
        "missing": {a.name: missing_scopes(a, granted) for a in actions_for_type(connection.type)},
    }


@router.put("/{connection_id}/tools/batch", response_model=List[ConnectionToolSchema])
@requires_resource_permission('connection', 'manage_connection')
async def batch_update_connection_tools(
    connection_id: str,
    data: BatchToolUpdate,
    request: Request,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Batch enable/disable tools."""
    await connection_service.get_connection(db, connection_id, organization)
    tools = await connection_service.batch_update_tools(
        db, data.tool_ids, data.is_enabled, connection_id=str(connection_id),
    )
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="connection.tools_batch_updated",
            user_id=current_user.id, resource_type="connection", resource_id=str(connection_id),
            details={"tool_ids": list(data.tool_ids or []), "is_enabled": data.is_enabled},
            request=request,
        )
    except Exception:
        pass
    return [
        _tool_schema(t)
        for t in tools
    ]


@router.put("/{connection_id}/tools/{tool_id}", response_model=ConnectionToolSchema)
@requires_resource_permission('connection', 'manage_connection')
async def update_tool(
    connection_id: str,
    tool_id: str,
    data: ConnectionToolUpdate,
    request: Request,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Enable/disable a tool or update its policy."""
    await connection_service.get_connection(db, connection_id, organization)
    tool = await connection_service.update_connection_tool(
        db, tool_id, is_enabled=data.is_enabled, policy=data.policy,
        policy_locked=data.policy_locked, connection_id=str(connection_id),
    )
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="connection.tool_updated",
            user_id=current_user.id, resource_type="connection", resource_id=str(connection_id),
            details={"tool_id": str(tool_id), "is_enabled": data.is_enabled, "policy": data.policy,
                     "policy_locked": data.policy_locked},
            request=request,
        )
    except Exception:
        pass
    return _tool_schema(tool)


# ── Queries view: what BOW is running / has run on this connection ──────────
# Connection managers only (manage_connection on this connection, or the
# org-level manage_connections permission). See app/data_sources/query_executions.py.


@router.get("/{connection_id}/queries")
@requires_resource_permission('connection', 'manage_connection')
async def list_connection_queries(
    connection_id: str,
    scope: str = "history",
    status: Optional[str] = None,
    user_id: Optional[str] = None,
    search: Optional[str] = None,
    limit: ClampedLimit = 50,
    offset: PageOffset = 0,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Running queries (``scope=running``) or a page of the query history.

    Every item is the exact query BOW sent to the source — rendered SQL or the
    native query, never the generated Python — with who and what issued it,
    how long it waited for a slot and ran, and how it ended.
    """
    from app.services import query_execution_service

    from app.services.viewer_data_policy import org_has_company_policy
    held = await org_has_company_policy(db, organization.id)
    if held:
        custom_query_service.ensure_rls_licensed()
        await require_org_permission(db, str(current_user.id), str(organization.id), "full_admin_access")
    statuses = [s.strip() for s in (status or "").split(",") if s.strip()]
    return await query_execution_service.list_queries(
        db, organization, connection_id,
        scope="running" if scope == "running" else "history",
        statuses=statuses or None,
        user_id=user_id,
        search=(search or None),
        limit=limit,
        offset=offset,
        viewer=current_user, policy_only=held,
    )


@router.post("/{connection_id}/queries/{query_execution_id}/kill")
@requires_resource_permission('connection', 'manage_connection')
async def kill_connection_query(
    connection_id: str,
    query_execution_id: str,
    request: Request,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Cancel a queued or running query. The source is asked to stop it.

    The worker that runs the query notices within about a second (at once if
    it is this worker), cancels the statement at the source, and the run that
    issued it gets a terminal "cancelled by a connection admin" error — it is
    not retried.
    """
    from app.services import query_execution_service

    item, requested = await query_execution_service.kill_query(
        db, organization, connection_id, query_execution_id, current_user,
    )
    if not requested:
        # A repeat click, someone else's kill already on record, or closing a
        # dead worker's row: nothing was killed by this call, so no audit entry.
        return item
    try:
        await audit_service.log(
            db=db, organization_id=str(organization.id), action="connection.query_killed",
            user_id=str(current_user.id), resource_type="connection", resource_id=str(connection_id),
            details={
                "query_execution_id": str(query_execution_id),
                "status": item.get("status"),
                "query_user_id": (item.get("user") or {}).get("id"),
                "report_id": item.get("report_id"),
            },
            request=request,
        )
    except Exception:
        pass
    return item


# A staged mapping can be exercised with the signed-in manager's identity.
# Keep activation separate from authoring so saving an incomplete mapping
# cannot advertise a security guarantee to report readers.


async def _fabric_policy_connection(db, connection_id, organization):
    connection = await connection_service.get_connection(db, connection_id, organization)
    if connection.type.lower() not in POLICY_CONNECTORS:
        raise HTTPException(status_code=400, detail="Unsupported access policy connector")
    return connection


@router.get("/{connection_id}/company-policy")
@requires_resource_permission("connection", "manage_connection")
async def get_access_rules(connection_id: str, current_user: User = Depends(current_user),
                           db: AsyncSession = Depends(get_async_db), organization: Organization = Depends(get_current_organization)):
    from app.services.fabric_company_policy import policy_revision
    custom_query_service.ensure_rls_licensed()
    conn = await _fabric_policy_connection(db, connection_id, organization)
    draft, live = conn.company_policy, conn.active_company_policy
    return {"policy": draft or live, "live": live, "unpublished": draft is not None and draft != live,
            "revision": policy_revision(draft, live)}


@router.delete("/{connection_id}/company-policy", status_code=204)
@requires_resource_permission("connection", "manage_connection")
async def turn_off_access_rules(connection_id: str, revision: str,
                                current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
                                organization: Organization = Depends(get_current_organization)):
    """Stop enforcing a connection's access rules. The rules stay as the draft.

    Needs no license: a lapsed license must never trap an organization behind
    its own filter (see docs/design/custom-query-rls.md).
    """
    from app.services.fabric_company_policy import deactivate_company_policy
    await require_org_permission(db, str(current_user.id), str(organization.id), "manage_connections")
    await _fabric_policy_connection(db, connection_id, organization)
    await deactivate_company_policy(db, organization, connection_id, current_user, revision=revision)


@router.put("/{connection_id}/company-policy")
@requires_resource_permission("connection", "manage_connection")
async def save_access_rules(connection_id: str, payload: ConnectionCompanyPolicy, revision: str,
                            current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
                            organization: Organization = Depends(get_current_organization)):
    from app.services.fabric_company_policy import PolicyProblems, activate_company_policy, policy_revision
    from app.settings.config import settings
    custom_query_service.ensure_rls_licensed()
    await require_org_permission(db, str(current_user.id), str(organization.id), "manage_connections")
    if not settings.bow_config.features.fabric_company_rls_activation:
        raise HTTPException(404, "Publishing access rules is disabled")
    try:
        await activate_company_policy(db, organization, connection_id, payload, current_user, revision=revision)
    except PolicyProblems as exc:
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=400, content=exc.content())
    data = payload.model_dump(mode="json")
    return {"policy": data, "revision": policy_revision(data, data)}


@router.get("/{connection_id}/company-policy/draft", response_model=ConnectionCompanyPolicy | None)
@requires_resource_permission("connection", "manage_connection")
async def get_company_policy_draft(
    connection_id: str, current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db), organization: Organization = Depends(get_current_organization),
):
    connection = await _fabric_policy_connection(db, connection_id, organization)
    custom_query_service.ensure_rls_licensed()
    return connection.company_policy


@router.put("/{connection_id}/company-policy/draft", response_model=ConnectionCompanyPolicy)
@requires_resource_permission("connection", "manage_connection")
async def save_company_policy_draft(
    connection_id: str, payload: ConnectionCompanyPolicy, current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db), organization: Organization = Depends(get_current_organization),
):
    custom_query_service.ensure_rls_licensed()
    connection = await _fabric_policy_connection(db, connection_id, organization)
    from app.services.fabric_company_policy import check_policy_names
    try:
        check_policy_names(payload, connection.type)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    connection.company_policy = payload.model_dump(mode="json")
    await audit_service.log(db, organization_id=str(organization.id), user_id=str(current_user.id),
                            action="connection.company_policy.drafted", resource_type="connection",
                            resource_id=str(connection.id), details={"tables": len(payload.tables)}, commit=False)
    await db.commit()
    return payload


@router.post("/{connection_id}/company-policy/activate", status_code=204)
@requires_resource_permission("connection", "manage_connection")
async def activate_saved_company_policy(
    connection_id: str, payload: ConnectionCompanyPolicy, current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db), organization: Organization = Depends(get_current_organization),
):
    from app.services.fabric_company_policy import PolicyProblems, activate_company_policy
    from app.settings.config import settings

    if not settings.bow_config.features.fabric_company_rls_activation:
        raise HTTPException(404, "Activation unavailable")
    await require_org_permission(db, str(current_user.id), str(organization.id), "manage_connections")
    custom_query_service.ensure_rls_licensed()
    try:
        await activate_company_policy(db, organization, connection_id, payload, current_user)
    except PolicyProblems as exc:
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=400, content=exc.content())


@router.post("/{connection_id}/company-policy/check")
@requires_resource_permission("connection", "manage_connection")
async def check_access_rules(
    connection_id: str, payload: ConnectionCompanyPolicy, current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db), organization: Organization = Depends(get_current_organization),
):
    """What publishing `payload` would do, checked on the live warehouse without publishing:
    how many tables each kind of rule covers and the tables that need attention."""
    from app.data_sources.fabric_company_rls import PolicyMappingError
    from app.services.fabric_company_policy import coverage_counts, policy_problems
    custom_query_service.ensure_rls_licensed()
    await require_org_permission(db, str(current_user.id), str(organization.id), "manage_connections")
    connection = await _fabric_policy_connection(db, connection_id, organization)
    if connection.auth_policy != "system_only":
        raise HTTPException(409, "A system-credential connection is required")
    try:
        expansion, problems = await policy_problems(db, connection, payload, current_user)
    except PolicyMappingError as exc:
        raise HTTPException(400, str(exc)) from None
    except ValueError:
        raise HTTPException(400, "Verify the mapped tables and columns, their key types, and the configured member identity.") from None
    return {"counts": coverage_counts(expansion), "problems": problems}


@router.get("/{connection_id}/company-policy/draft/preview")
@requires_resource_permission("connection", "manage_connection")
async def preview_company_policy_draft(
    connection_id: str, table: str, member_email: str | None = None, checked_column: str | None = None,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db), organization: Organization = Depends(get_current_organization),
):
    custom_query_service.ensure_rls_licensed()
    connection = await _fabric_policy_connection(db, connection_id, organization)
    if not connection.company_policy:
        raise HTTPException(status_code=404, detail="No saved mapping")
    policy = ConnectionCompanyPolicy.model_validate(connection.company_policy)
    return await _preview_access_rules(db, connection, organization, current_user, policy, table, member_email, checked_column)


@router.post("/{connection_id}/company-policy/preview")
@requires_resource_permission("connection", "manage_connection")
async def preview_access_rules(connection_id: str, payload: ConnectionCompanyPolicy, table: str,
                               member_email: str | None = None, checked_column: str | None = None,
                               current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
                               organization: Organization = Depends(get_current_organization)):
    custom_query_service.ensure_rls_licensed()
    connection = await _fabric_policy_connection(db, connection_id, organization)
    return await _preview_access_rules(db, connection, organization, current_user, payload, table, member_email, checked_column)


async def _preview_access_rules(db, connection, organization, current_user, policy, table, member_email, checked_column):
    from app.services.fabric_company_policy import effective_rules
    # A table covered by the default rule previews with the rule derived for it.
    requested = policy
    policy = await effective_rules(db, connection, policy)
    rule = next((r for r in policy.tables if r.table == table), None)
    if rule is None:
        raise HTTPException(status_code=404, detail="Table unavailable")
    if connection.active_company_policy and requested != ConnectionCompanyPolicy.model_validate(connection.active_company_policy):
        await require_org_permission(db, str(current_user.id), str(organization.id), "full_admin_access")
    reader = current_user
    if member_email and member_email.casefold() != current_user.email.casefold():
        await require_org_permission(db, str(current_user.id), str(organization.id), "full_admin_access")
        from app.models.membership import Membership
        reader = await db.scalar(select(User).join(Membership, Membership.user_id == User.id).where(
            func.lower(User.email) == member_email.lower(), Membership.organization_id == organization.id,
            Membership.deleted_at.is_(None), User.is_active.is_(True)))
        if reader is None:
            raise HTTPException(404, "Member unavailable")
    try:
        employee, identity = await policy_identity(db, organization.id, reader, policy)
    except ValueError:
        raise HTTPException(status_code=403, detail="Sign in with the configured Entra tenant") from None
    if connection.auth_policy != "system_only":
        raise HTTPException(409, "A system-credential connection is required")
    from app.data_sources.fabric_company_rls import row_exemption
    # Rows are unfiltered for this reader when an exception names them, one of
    # their groups or one of their roles. Column limits still apply.
    exemption = row_exemption(policy, identity)
    await audit_service.log(db, organization_id=str(organization.id), user_id=str(current_user.id),
                            action="connection.access_policy.preview", resource_type="connection",
                            resource_id=str(connection.id), details={"member_id": str(reader.id), "table": table})
    client = await connection_service.construct_client(db, connection, reader,
                                                        policy_preview=(policy, employee, identity))
    try:
        import json
        from sqlglot import exp
        from app.data_sources.fabric_company_rls import preview_projection, table_expression
        from app.utils.jsonable import bytes_columns_as_text

        catalog = await asyncio.to_thread(client._validated_policy_catalog, policy.model_copy(update={"tables": (rule,)}))
        visible_count, columns = preview_projection(catalog[table], rule, employee, identity, checked_column)
        result = {"columns": [], "data": []}
        state = "no_columns"
        if columns:
            dialect = getattr(client, "policy_dialect", "fabric")
            sql = exp.select("*").from_(table_expression(table, dialect)).limit(10).sql(dialect=dialect, identify=True)
            frame = await asyncio.to_thread(client.execute_company_query, sql, policy, employee, identity,
                                           preview_columns=columns)
            result = json.loads(bytes_columns_as_text(frame).to_json(orient="split", index=False, date_format="iso"))
            state = "rows"
            if frame.empty:
                if rule.company_column is None or exemption is not None:
                    state = "empty"
                elif rule.row_values is not None:
                    state = "empty" if rule.listed_values(identity) else "denied"
                elif rule.row_attribute:
                    from app.data_sources.fast.rls import resolve_source
                    # An identity value can match zero rows. Only a missing value proves denial.
                    has_values = identity is not None and bool(resolve_source(rule.row_attribute, identity))
                    state = "empty" if has_values else "denied"
                else:
                    grant = await asyncio.to_thread(client.has_company_grant, rule)
                    state = "empty" if grant else "denied"
    except ValueError:
        raise HTTPException(status_code=400, detail="Company-filtered preview unavailable") from None
    # How many rows this reader can reach, not just the sample size.
    row_count = None
    if state == "rows":
        try:
            count_dialect = getattr(client, "policy_dialect", "fabric")
            count_sql = exp.select(exp.Count(this=exp.Star()).as_("n")).from_(table_expression(table, count_dialect)).sql(
                dialect=count_dialect, identify=True)
            counted = await asyncio.to_thread(client.execute_company_query, count_sql, policy, employee, identity)
            row_count = int(counted.iloc[0, 0])
        except Exception:
            row_count = None
    elif state in ("empty", "denied"):
        row_count = 0
    await audit_service.log(db, organization_id=str(organization.id), user_id=str(current_user.id),
                            action="connection.company_policy.previewed", resource_type="connection",
                            resource_id=str(connection.id), details={"table": table})
    from fastapi.responses import JSONResponse
    checked_visible = checked_column in columns if checked_column else None
    return JSONResponse(content={**result, "access_status": state, "visible_column_count": visible_count,
                                 "row_count": row_count,
                                 "checked_visible": checked_visible,
                                 "row_exemption": exemption.model_dump(mode="json") if exemption else None},
                        headers={"Cache-Control": "no-store"})


@router.get("/{connection_id}/company-policy/columns")
@requires_resource_permission("connection", "manage_connection")
async def company_policy_columns(connection_id: str, table: str, current_user: User = Depends(current_user),
                                db: AsyncSession = Depends(get_async_db),
                                organization: Organization = Depends(get_current_organization)):
    """Read one indexed schema for the policy editor without expanding the catalog page."""
    custom_query_service.ensure_rls_licensed()
    connection = await _fabric_policy_connection(db, connection_id, organization)
    if connection.active_company_policy is not None:
        await require_org_permission(db, str(current_user.id), str(organization.id), "full_admin_access")
    columns = await db.scalar(select(ConnectionTable.columns).where(
        ConnectionTable.connection_id == connection_id, ConnectionTable.name == table,
        ConnectionTable.kind == KIND_TABLE, ConnectionTable.deleted_at.is_(None)))
    return [column["name"] for column in columns or [] if isinstance(column, dict) and column.get("name")]


_COVERAGE_FILTERS = {"all", "protected", "missing", "pending",
                     "rule", "default", "all_rows", "hidden", "excluded", "conflict", "none"}


class CoverageRequest(BaseModel):
    # The editor's unpublished draft; the saved draft is used when omitted.
    policy: ConnectionCompanyPolicy | None = None


@router.get("/{connection_id}/company-policy/coverage")
@requires_resource_permission("connection", "manage_connection")
async def access_policy_coverage(connection_id: str, search: str = "", status: str = "all",
                                 inventory_only: bool = False, offset: PageOffset = 0, limit: ClampedLimit = 50,
                                 current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
                                 organization: Organization = Depends(get_current_organization)):
    """Count and page the indexed connection catalog independently of agent selection."""
    return await _access_policy_coverage(db, organization, connection_id, None, search, status,
                                         inventory_only, offset, limit)


@router.post("/{connection_id}/company-policy/coverage")
@requires_resource_permission("connection", "manage_connection")
async def access_policy_draft_coverage(connection_id: str, body: CoverageRequest, search: str = "", status: str = "all",
                                       inventory_only: bool = False, offset: PageOffset = 0, limit: ClampedLimit = 50,
                                       current_user: User = Depends(current_user), db: AsyncSession = Depends(get_async_db),
                                       organization: Organization = Depends(get_current_organization)):
    """Coverage of the editor's unpublished draft: where each table's access would come from."""
    return await _access_policy_coverage(db, organization, connection_id, body.policy, search, status,
                                         inventory_only, offset, limit)


async def _access_policy_coverage(db, organization, connection_id, draft_policy, search, status,
                                  inventory_only, offset, limit):
    """Each indexed table with the source of its access under the draft (`status`:
    rule, default, all_rows, hidden, excluded, conflict, lookup or none) and
    whether the live policy protects it. Default rules resolve against the whole
    catalog, so counting and paging happen here rather than in SQL."""
    from app.services.fabric_company_policy import connection_catalog, effective_policy
    from app.settings.config import settings
    custom_query_service.ensure_rls_licensed()
    if status not in _COVERAGE_FILTERS:
        raise HTTPException(400, "Unknown coverage filter")
    conn = await _fabric_policy_connection(db, connection_id, organization)
    catalog = await connection_catalog(db, conn.id)
    live_data = conn.active_company_policy
    draft_data = draft_policy if draft_policy is not None else (conn.company_policy or live_data)
    live = await effective_policy(db, conn.id, conn.type, live_data)
    draft = await effective_policy(db, conn.id, conn.type, draft_data)
    live_rules = {r.table: r for r in live.policy.tables} if live else {}
    draft_rules = {r.table: r for r in draft.policy.tables} if draft else {}
    draft_status = draft.status if draft and draft.status else {}

    def shared_settings(policy):
        return policy.model_dump(exclude={"tables", "inventory", "default_rule"}) if policy else {}
    pending = {n for n in live_rules.keys() | draft_rules.keys() if live_rules.get(n) != draft_rules.get(n)}
    if live and draft and shared_settings(live.policy) != shared_settings(draft.policy):
        pending.update(live_rules.keys() | draft_rules.keys())

    inventory = list((draft.policy.inventory if draft else ()) or ())
    unresolved = set(inventory) - set(catalog)
    names = sorted(catalog)
    if inventory_only:
        wanted = set(inventory)
        names = [n for n in names if n in wanted]
    if search:
        needle = search[:256].casefold()
        names = [n for n in names if needle in n.casefold()]
    grant_table = draft.policy.grants_table if draft else None
    mapped = set(live_rules) | ({grant_table} if grant_table else set())

    def effective(name):
        if name in draft_status:
            return draft_status[name]
        if grant_table and name == grant_table:
            return "lookup"
        return "rule" if name in draft_rules else "none"
    tests = {
        "protected": lambda n: n in live_rules,
        "missing": lambda n: n not in mapped,
        "pending": lambda n: n in pending,
    }
    counts = {"all": len(names)}
    for key, test in tests.items():
        counts[key] = sum(1 for n in names if test(n))
    effective_of = {n: effective(n) for n in names}
    for key in ("rule", "default", "all_rows", "hidden", "excluded", "conflict", "none", "lookup"):
        counts[key] = sum(1 for n in names if effective_of[n] == key)
    if status in tests:
        names = [n for n in names if tests[status](n)]
    elif status != "all":
        names = [n for n in names if effective_of[n] == status]
    start = max(0, offset)
    page = names[start:start + min(max(limit, 1), 100)]
    from app.services.rls_identity_service import available_attribute_keys
    properties = ["user.email", "groups", "roles"]
    for custom in (False, True):
        keys = await available_attribute_keys(db, str(organization.id), custom=custom)
        properties.extend(("custom." if custom else "profile.") + key for key in keys)
    filter_columns = draft.filter_column if draft else {}
    return {"counts": counts, "pending_total": len(pending), "pending_tables": sorted(pending)[:12],
            "unresolved_total": len(unresolved), "unresolved": sorted(unresolved)[:50], "properties": properties, "activation_enabled": settings.bow_config.features.fabric_company_rls_activation,
            "active": bool(live_data), "tables": [
                {"table": name, "protected": name in live_rules, "pending": name in pending,
                 "status": effective_of[name], "filter_column": filter_columns.get(name),
                 "projected_columns": len(live_rules[name].columns) if name in live_rules and live_rules[name].columns is not None else None}
                for name in page]}
