import asyncio

from fastapi import APIRouter, Depends, HTTPException, Body, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from app.dependencies import get_async_db, release_request_db
from typing import Optional, List, Union

from pydantic import BaseModel

from app.ee.audit.service import audit_service

from app.models.user import User
from app.models.data_source_connection_setting import DataSourceConnectionSetting  # noqa: F401  (registers DataSource.connection_settings)
from app.core.auth import current_user
from app.models.organization import Organization
from app.dependencies import get_current_organization
from app.schemas.query_params import ClampedLimit, PageNumber, PageOffset
from app.services.custom_query_service import is_accelerable_type
from app.services.data_source_service import DataSourceService
from app.schemas.data_source_schema import DataSourceCreate, DataSourceSchema, DataSourceUpdate, DataSourceMembershipCreate, DataSourceListItemSchema
from app.schemas.table_prompt_schema import TablePromptsResponse
from app.schemas.metadata_indexing_job_schema import MetadataIndexingJobSchema
from app.schemas.data_source_schema import DataSourceMembershipSchema, DataSourceInheritedAccess
from app.schemas.data_source_schema import AgentOwnershipTransferIn, AgentOwnershipTransferOut
from app.schemas.data_source_schema import ConnectorChatPreferenceUpdate, ConnectorChatPreference
from app.schemas.agent_clone_schema import AgentCloneIn, AgentCloneOut
from app.errors.redact import redact_error
from app.schemas.datasource_table_schema import (
    DataSourceTableSchema,
    PaginatedTablesResponse,
    BulkUpdateTablesRequest,
    DeltaUpdateTablesRequest,
    DeltaUpdateTablesResponse,
)
from app.core.permissions_decorator import requires_permission, requires_resource_permission, check_resource_permissions, require_org_permission
from app.core.permission_resolver import resolve_permissions, can_create_agents_somewhere
from app.models.data_source import DataSource

router = APIRouter(tags=["data_sources"])
data_source_service = DataSourceService()

@router.get("/available_data_sources", response_model=list[dict])
async def get_available_data_sources(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    return await data_source_service.get_available_data_sources(db, organization)

@router.get("/connectors/catalog", response_model=list[dict])
async def get_connectors_catalog(
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """Curated catalog of pre-built MCP integrations (Monday, Notion, …) —
    the named presets on the registry's `mcp` entry. Admins add them from the
    Add Connection catalog; the DCR ones need no setup."""
    from app.schemas.data_source_registry import mcp_presets
    return mcp_presets()

@router.get("/connectors/custom-api-presets", response_model=list[dict])
async def get_custom_api_presets(
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """Curated Custom API presets (X Write…) — ready-to-connect REST endpoints
    exposed as tools. The connect form pre-fills base_url / endpoints / OAuth
    defaults; the admin supplies the OAuth client id/secret."""
    from app.schemas.data_source_registry import custom_api_presets
    return custom_api_presets()

@router.get("/data_sources", response_model=list[DataSourceListItemSchema])
async def get_data_sources(
    show_all: bool = Query(False, description="Admin 'show all' view: include every data source in the org (private ones too). Only honored for callers with org-wide data-source governance (full_admin_access / manage_connections); ignored otherwise."),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    result = await data_source_service.get_data_sources(db, current_user, organization, show_all=show_all)
    await release_request_db(db)  # free the pooled connection before serialization (Cause A, Phase 1)
    return result

@router.get("/data_sources/active", response_model=list[DataSourceListItemSchema])
async def get_active_data_sources(
    include_unconnected: bool = Query(False, description="Include user_required data sources the user hasn't connected yet (returned with user_status so the client can offer a Connect action)"),
    show_all: bool = Query(False, description="Admin-only: include every agent in the org (not just the caller's memberships); admin-only entries are flagged with admin_only"),
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    result = await data_source_service.get_active_data_sources(db, organization, current_user, include_unconnected=include_unconnected, show_all=show_all)
    await release_request_db(db)  # free the pooled connection before serialization (Cause A, Phase 1)
    return result

@router.put("/data_sources/{data_source_id}/chat-preference", response_model=ConnectorChatPreference)
@requires_resource_permission('data_source', 'view')
async def set_connector_chat_preference(
    data_source_id: str,
    body: ConnectorChatPreferenceUpdate,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """Remember the user's on/off choice for a personal connector in the chat
    composer. Off = the connector contributes no context or tool definitions on
    the next run (see agent_focus_common.resolve_run_agents). Per user and
    workspace. Only PERSONAL connectors are accepted — the same predicate the
    run-time filter uses — so a shared/org-wide connector (which the filter
    never drops) cannot store a preference that would contradict its behavior."""
    from sqlalchemy import select as _select
    from sqlalchemy.orm import selectinload as _selectinload
    from app.services.connector_preference_service import set_connector_enabled
    from app.ai.tools.implementations.agent_focus_common import _is_personal_connector

    ds = (await db.execute(
        _select(DataSource)
        .options(_selectinload(DataSource.connections))
        .where(DataSource.id == str(data_source_id))
    )).scalars().first()
    if ds is None or str(ds.organization_id) != str(organization.id):
        raise HTTPException(status_code=404, detail="Data source not found")
    if not _is_personal_connector(ds):
        raise HTTPException(status_code=400, detail="The chat toggle applies to personal connectors only")
    await set_connector_enabled(
        db, str(current_user.id), str(organization.id), str(ds.id), body.enabled
    )
    await db.commit()
    return ConnectorChatPreference(data_source_id=str(ds.id), enabled=body.enabled)


@router.get("/data_sources/connected_channels", response_model=list[dict])
async def get_connected_channels(
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    """List the org's channels (Slack/Teams/WhatsApp/email/MCP) annotated with
    whether each is connected. Drives the per-agent channel-availability toggles
    in the new-agent and agent-settings UI."""
    return await data_source_service.get_connected_channels(db, organization)

@router.get("/data_sources/{data_source_id}", response_model=DataSourceSchema)
@requires_resource_permission('data_source', 'view')
async def get_data_source(
    data_source_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization)
):
    return await data_source_service.get_data_source(
        db, data_source_id, organization, current_user,
        include_config=await _can_manage_data_source(db, current_user, organization, data_source_id),
    )


async def _can_manage_data_source(db, current_user, organization, data_source_id) -> bool:
    """Manage authority over the agent (or org-wide connection management).
    View-level members may read the agent and probe it, but neither see the
    connection config nor persist connection state."""
    resolved = await resolve_permissions(db, str(current_user.id), str(organization.id))
    return (
        resolved.has_resource_permission("data_source", str(data_source_id), "manage")
        or resolved.has_org_permission("manage_connections")
    )


@router.get("/data_sources/{data_source_type}/fields", response_model=dict)
async def get_data_source_fields(
    data_source_type: str,
    auth_policy: str = None,
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
    db: AsyncSession = Depends(get_async_db)
):
    return await data_source_service.get_data_source_fields(db, data_source_type, organization, current_user, auth_policy=auth_policy)

@router.post("/data_sources", response_model=DataSourceSchema)
# Two tiers, two distinct permission strings: org-level `create_data_source`
# (build agents anywhere) and per-connection `create_data_sources` (build agents
# on THIS connection). Naming only the org one made the per-connection grant
# unenforceable — the role editor offered a "Create agents" checkbox the route
# could never honour, and the body's connection check below was dead code.
@requires_permission(['create_data_source', 'create_data_sources'], resource_scoped=True)
async def create_data_source(
    data_source: DataSourceCreate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    # Check resource-level permission on connection(s) being linked
    connection_ids = []
    if data_source.connection_ids:
        connection_ids = data_source.connection_ids
    elif data_source.connection_id:
        connection_ids = [data_source.connection_id]
    if connection_ids:
        # Building an agent on an existing connection requires per-connection
        # `create_data_sources` (connection admins & manage_connections pass via
        # implication). ALL-connections semantics: every attached connection
        # must permit it.
        await check_resource_permissions(
            db, str(current_user.id), str(organization.id),
            "connection", connection_ids, "create_data_sources",
        )
    elif data_source.type:
        # Inline config creates a NEW connection: a per-connection grant on
        # some other connection confers nothing here, so this stays an
        # org-level capability.
        await require_org_permission(
            db, str(current_user.id), str(organization.id), "create_data_source",
        )
    else:
        # Connectionless agent (instructions, files, description). It exposes
        # no data, and linking a connection later re-checks per-connection
        # `create_data_sources`, so anyone who may build agents on at least
        # one connection may create one.
        resolved = await resolve_permissions(db, str(current_user.id), str(organization.id))
        if not can_create_agents_somewhere(resolved):
            raise HTTPException(
                status_code=403,
                detail="Creating an agent requires 'create_data_source' or 'create_data_sources' on a connection",
            )
    return await data_source_service.create_data_source(db, organization, current_user, data_source)

@router.delete("/data_sources/{data_source_id}")
@requires_resource_permission('data_source', 'manage')
async def delete_data_source(
    data_source_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization)
):
    return await data_source_service.delete_data_source(db, data_source_id, organization, current_user)

@router.get("/data_sources/{data_source_id}/entity-dashboards")
@requires_resource_permission('data_source', 'manage')
async def get_data_source_entity_dashboards(
    data_source_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization)
):
    """For the warning before an agent is deleted: the published dashboards
    that read a saved query the delete removes (one attached to this agent
    only). Names only of dashboards the caller may open."""
    from app.services.entity_dependencies import (
        agent_scoped_entity_ids, dashboards_reading_any, visible_to,
    )

    ids = await agent_scoped_entity_ids(db, str(organization.id), data_source_id)
    result = await visible_to(db, await dashboards_reading_any(db, str(organization.id), ids), current_user)
    return {**result, "saved_queries": len(ids)}

@router.get("/data_sources/{data_source_id}/test_connection", response_model=dict)
@requires_resource_permission('data_source', 'view')
async def test_data_source_connection(
    data_source_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization)
):
    return await data_source_service.test_data_source_connection(
        db, data_source_id, organization, current_user,
        persist=await _can_manage_data_source(db, current_user, organization, data_source_id),
    )

# Tests unsaved connection params (no stored credentials). The connection form
# calls it before both building an agent and creating a bare connection, so a
# connection creator needs it as much as an agent builder.
@router.post("/data_sources/test_connection", response_model=dict)
@requires_permission(['create_data_source', 'create_connections'])
async def test_new_data_source_connection(
    data_source: DataSourceCreate,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization)
):
    return await data_source_service.test_new_data_source_connection(db=db, data=data_source, organization=organization, current_user=current_user)

@router.get("/data_sources/{data_source_id}/pii_policy", response_model=dict)
@requires_resource_permission('data_source', 'manage')
async def get_data_source_pii_policy(
    data_source_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization)
):
    """The agent's PII policy (agent admins). See docs/design/pii-agent-policies.md."""
    from app.services import pii_agent_policy_service
    return await pii_agent_policy_service.get_agent_pii_policy(db, organization, current_user, data_source_id)


@router.put("/data_sources/{data_source_id}/pii_policy", response_model=dict)
@requires_resource_permission('data_source', 'manage')
async def set_data_source_pii_policy(
    data_source_id: str,
    payload: dict = Body(...),
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization)
):
    """Set the agent's PII policy: a policy id, ":inherit", or ":none" (org admins only)."""
    from app.services import pii_agent_policy_service
    return await pii_agent_policy_service.set_agent_pii_policy(
        db, organization, current_user, data_source_id, (payload or {}).get("policy")
    )


@router.put("/data_sources/{data_source_id}", response_model=DataSourceSchema)
@requires_resource_permission('data_source', 'manage')
async def update_data_source(
    data_source_id: str,
    data_source: DataSourceUpdate,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization)
):
    return await data_source_service.update_data_source(db, data_source_id, organization, data_source, current_user)

async def _schema_reader_permissions(db, organization, user, data_source_id):
    from sqlalchemy import select

    rights = await resolve_permissions(db, str(user.id), str(organization.id))
    agent = (await db.execute(select(
        DataSource.id, DataSource.publish_status, DataSource.reliability_status,
    ).where(
        DataSource.id == data_source_id, DataSource.organization_id == organization.id,
        DataSource.deleted_at.is_(None),
    ))).one_or_none()
    if agent is None or not data_source_service.lifecycle_visible(agent, rights):
        raise HTTPException(404, "Data source not found")
    return rights


@router.get("/data_sources/{data_source_id}/schema", response_model=list)
@requires_resource_permission('data_source', 'view')
async def get_data_source_schema(
    data_source_id: str,
    with_stats: bool = Query(False),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)
):
    await _schema_reader_permissions(db, organization, current_user, data_source_id)
    result = await data_source_service.get_data_source_schema(db, data_source_id, include_inactive=False, organization=organization, current_user=current_user, with_stats=with_stats)
    await audit_service.log(
        db=db, organization_id=str(organization.id), action="data_source.schema_viewed", user_id=str(current_user.id),
        resource_type="data_source", resource_id=data_source_id,
        details={"observation": "served", "table_count": len(result) if isinstance(result, list) else None, "with_stats": with_stats},
    )
    return result

@router.get("/data_sources/{data_source_id}/full_schema", response_model=Union[PaginatedTablesResponse, list])
@requires_resource_permission('data_source', 'view_schema')
async def get_data_source_full_schema(
    data_source_id: str,
    with_stats: bool = Query(False),
    # Pagination params (optional - if not provided, returns legacy list response)
    page: Optional[PageNumber] = None,
    page_size: Optional[int] = Query(None, ge=1, le=500, description="Items per page (max 500)"),
    schema_filter: Optional[str] = Query(None, description="Comma-separated schema names to filter"),
    connection_filter: Optional[str] = Query(None, description="Comma-separated connection IDs to filter"),
    search: Optional[str] = Query(None, description="Search tables by name"),
    sort_by: str = Query("name", description="Sort by: name, centrality_score, is_active, richness, usage_count"),
    sort_dir: str = Query("asc", description="Sort direction: asc or desc"),
    selected_state: Optional[str] = Query(None, description="Filter by selection state: 'selected' or 'unselected'"),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)
):
    # `view_schema` is the read tier — it is implicit on any grant and on every
    # public agent, so most callers here cannot manage the agent. Choosing which
    # tables an agent uses is a `manage` act, and so is seeing the ones that were
    # deselected: to a reader the agent is its active tables, and the rest is the
    # manager's private working set. Readers therefore get the selected tables
    # only, and cannot widen that with `selected_state=unselected`.
    resolved = await _schema_reader_permissions(db, organization, current_user, data_source_id)
    restrict_to_active = not resolved.has_resource_permission(
        "data_source", str(data_source_id), "manage"
    )

    # If pagination params provided, use paginated response
    if page is not None or page_size is not None:
        # Default pagination values
        page = page or 1
        page_size = page_size or 100

        # Parse schema filter (comma-separated string to list)
        schema_filter_list = None
        if schema_filter:
            schema_filter_list = [s.strip() for s in schema_filter.split(",") if s.strip()]

        # Parse connection filter (comma-separated string to list)
        connection_filter_list = None
        if connection_filter:
            connection_filter_list = [c.strip() for c in connection_filter.split(",") if c.strip()]

        paginated = await data_source_service.get_data_source_schema_paginated(
            db=db,
            data_source_id=data_source_id,
            organization=organization,
            page=page,
            page_size=page_size,
            schema_filter=schema_filter_list,
            connection_filter=connection_filter_list,
            search=search,
            sort_by=sort_by,
            sort_dir=sort_dir,
            include_inactive=True,
            selected_state=selected_state,
            with_stats=with_stats,
            current_user=current_user,
            # File connections are surfaced as Files, not Tables — keep their
            # per-file catalog rows out of the tables selector.
            exclude_file_source_types=True,
            restrict_to_active=restrict_to_active,
        )
        await release_request_db(db)  # free the pooled connection before serialization (Cause A, Phase 1)
        return paginated

    # Legacy behavior: return full list
    legacy = await data_source_service.get_data_source_schema(db, data_source_id, include_inactive=not restrict_to_active, organization=organization, current_user=current_user, with_stats=with_stats)
    await release_request_db(db)  # free the pooled connection before serialization (Cause A, Phase 1)
    return legacy

@router.put("/data_sources/{data_source_id}/update_schema", response_model=DataSourceSchema)
@requires_resource_permission('data_source', 'manage')
async def update_table_status_in_schema(
    data_source_id: str,
    tables: list[DataSourceTableSchema],
    http_request: Request,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)
):
    result = await data_source_service.update_table_status_in_schema(db, data_source_id, tables, organization)
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="data_source.tables_updated",
            user_id=current_user.id, resource_type="data_source", resource_id=str(data_source_id),
            details={"table_count": len(tables or [])}, request=http_request,
        )
    except Exception:
        pass
    return result


@router.post("/data_sources/{data_source_id}/bulk_update_tables", response_model=DeltaUpdateTablesResponse)
@requires_resource_permission('data_source', 'manage')
async def bulk_update_tables(
    data_source_id: str,
    request: BulkUpdateTablesRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)
):
    """
    Bulk activate/deactivate tables matching filter criteria.

    - action: "activate" or "deactivate"
    - filter: {"schema": ["schema1", "schema2"], "search": "pattern"}
    """
    result = await data_source_service.bulk_update_tables_status(
        db=db,
        data_source_id=data_source_id,
        organization=organization,
        action=request.action,
        filter_params=request.filter,
        current_user=current_user,
    )
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="data_source.tables_bulk_updated",
            user_id=current_user.id, resource_type="data_source", resource_id=str(data_source_id),
            details={"action": request.action, "filter": request.filter}, request=http_request,
        )
    except Exception:
        pass
    return result


@router.put("/data_sources/{data_source_id}/update_tables_status", response_model=DeltaUpdateTablesResponse)
@requires_resource_permission('data_source', 'manage')
async def update_tables_status_delta(
    data_source_id: str,
    request: DeltaUpdateTablesRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)
):
    """
    Update table is_active status using delta (efficient for large table counts).

    - activate: list of table names to set is_active=True
    - deactivate: list of table names to set is_active=False
    """
    result = await data_source_service.update_tables_status_delta(
        db=db,
        data_source_id=data_source_id,
        organization=organization,
        activate=request.activate,
        deactivate=request.deactivate,
        current_user=current_user,
        excluded_columns=request.excluded_columns,
    )
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="data_source.tables_updated",
            user_id=current_user.id, resource_type="data_source", resource_id=str(data_source_id),
            details={"activated": len(request.activate or []),
                     "deactivated": len(request.deactivate or []),
                     "columns_updated": result.columns_updated_count}, request=http_request,
        )
    except Exception:
        pass
    return result


@router.get("/data_sources/{data_source_id}/generate_items", response_model=dict)
@requires_resource_permission('data_source', 'manage')
async def generate_data_source_items(
    data_source_id: str,
    item: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)
):
    return await data_source_service.generate_data_source_items(db, item, data_source_id, organization, current_user)

@router.post("/data_sources/{data_source_id}/llm_sync", response_model=dict)
@requires_resource_permission('data_source', 'manage')
async def llm_sync(
    data_source_id: str,
    http_request: Request,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)
):
    result = await data_source_service.llm_sync(db=db, data_source_id=data_source_id, organization=organization, current_user=current_user)
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="data_source.llm_synced",
            user_id=current_user.id, resource_type="data_source", resource_id=str(data_source_id),
            request=http_request,
        )
    except Exception:
        pass
    return result

@router.get("/data_sources/{data_source_id}/refresh_schema", response_model=list)
@requires_resource_permission('data_source', 'view_schema')
async def refresh_data_source_schema(
    data_source_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)
):
    await _schema_reader_permissions(db, organization, current_user, data_source_id)
    return await data_source_service.refresh_data_source_schema(db, data_source_id, organization, current_user)

@router.get("/data_sources/{data_source_id}/metadata_resources", response_model=MetadataIndexingJobSchema)
@requires_resource_permission('data_source', 'view')
async def get_metadata_resources(
    data_source_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)
):
    return await data_source_service.get_metadata_resources(db, data_source_id, organization, current_user)

@router.put("/data_sources/{data_source_id}/update_metadata_resources", response_model=MetadataIndexingJobSchema)
@requires_resource_permission('data_source', 'manage')
async def update_metadata_resources(
    data_source_id: str,
    http_request: Request,
    resources: list = Body(...),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)
):
    """Update the active status of metadata resources for a data source"""
    result = await data_source_service.update_resources_status(
        db=db,
        data_source_id=data_source_id,
        resources=resources,
        organization=organization,
        current_user=current_user
    )
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="data_source.metadata_resources_updated",
            user_id=current_user.id, resource_type="data_source", resource_id=str(data_source_id),
            details={"resource_count": len(resources or [])}, request=http_request,
        )
    except Exception:
        pass
    return result


@router.get("/data_sources/{data_source_id}/members", response_model=list[DataSourceMembershipSchema])
@requires_resource_permission('data_source', 'view')
async def get_data_source_members(
    data_source_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)
):
    return await data_source_service.get_data_source_members(db, data_source_id, organization, current_user)

@router.get("/data_sources/{data_source_id}/inherited_access", response_model=DataSourceInheritedAccess)
@requires_resource_permission('data_source', 'view')
async def get_data_source_inherited_access(
    data_source_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)
):
    """Principals that reach this agent through a folder or connection grant
    rather than a grant on the agent (which is what /members lists)."""
    from app.services.agent_inherited_access import inherited_agent_access
    return await inherited_agent_access(db, organization, current_user, data_source_id)


@router.post("/data_sources/{data_source_id}/members", response_model=DataSourceMembershipSchema)
@requires_resource_permission('data_source', 'manage')
async def add_data_source_member(
    data_source_id: str,
    member: DataSourceMembershipCreate,
    http_request: Request,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)
):
    result = await data_source_service.add_data_source_member(db, data_source_id, member, organization, current_user)
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="data_source.member_added",
            user_id=current_user.id, resource_type="data_source", resource_id=str(data_source_id),
            details={"user_id": getattr(member, "user_id", None)}, request=http_request,
        )
    except Exception:
        pass
    return result

@router.delete("/data_sources/{data_source_id}/members/{principal_id}", status_code=204)
@requires_resource_permission('data_source', 'manage')
async def remove_data_source_member(
    data_source_id: str,
    principal_id: str,
    http_request: Request,
    # Not limited to today's kinds: a row stored with any other must stay removable.
    principal_type: str = Query(
        "user", description="Kind of member to remove (user, group or role); defaults to user for older clients."
    ),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)
):
    result = await data_source_service.remove_data_source_member(
        db, data_source_id, principal_id, organization, current_user, principal_type=principal_type,
    )
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="data_source.member_removed",
            user_id=current_user.id, resource_type="data_source", resource_id=str(data_source_id),
            details={"principal_type": principal_type, "principal_id": str(principal_id)},
            request=http_request,
        )
    except Exception:
        pass
    return result


@router.post("/data_sources/{data_source_id}/transfer", response_model=AgentOwnershipTransferOut)
@requires_resource_permission('data_source', 'manage')
async def transfer_data_source_ownership(
    data_source_id: str,
    payload: AgentOwnershipTransferIn,
    http_request: Request,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)
):
    """Make another active member of the organization the agent's owner.

    Open to the owner and to full admins (not to other managers); see
    app/services/agent_ownership_service.py for what moves and what stays.
    """
    from app.services.agent_ownership_service import transfer_agent_ownership

    result = await transfer_agent_ownership(
        db, data_source_id=data_source_id, new_owner_id=payload.user_id,
        actor=current_user, organization=organization, request=http_request,
    )
    return AgentOwnershipTransferOut(
        data_source_id=str(result.data_source.id),
        owner_user_id=result.owner_user_id,
        previous_owner_user_id=result.previous_owner_user_id,
        changed=result.changed,
    )


# ==================== Domain-Connection Routes ====================

@router.get("/data_sources/{data_source_id}/file-connections")
@requires_resource_permission('data_source', 'view')
async def get_domain_file_connections(
    data_source_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    """Member-safe file scope metadata; not the admin connection configuration."""
    return await data_source_service.get_domain_file_connections(db, data_source_id, organization)


@router.get("/data_sources/{data_source_id}/connections")
@requires_resource_permission('data_source', 'manage')
async def get_domain_connections(
    data_source_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)
):
    """Get all connections linked to an agent."""
    connections = await data_source_service.get_domain_connections(db, data_source_id, organization)
    # Expose the non-secret config (credentials live encrypted + separate) so
    # the agent UI can show a file connection's scope (path/prefix, globs,
    # indexing) without a second round-trip. This endpoint already requires the
    # 'manage' permission on the data source.
    def _safe_config(conn):
        cfg = conn.config
        if isinstance(cfg, str):
            try:
                import json as _json
                cfg = _json.loads(cfg)
            except Exception:
                cfg = {}
        return cfg if isinstance(cfg, dict) else {}
    # Include auth policy + the caller's per-connection auth status so the
    # tables selector can prompt "Connect your account" for delegated (OBO)
    # connections instead of rendering an unexplained empty list.
    from app.services.user_data_source_credentials_service import UserDataSourceCredentialsService
    from app.schemas.data_source_registry import get_entry
    _status_svc = UserDataSourceCredentialsService()

    network_ids = [str(conn.id) for conn in connections if conn.type == "network_dir"]
    indexed_dirs = set()
    if network_ids:
        from sqlalchemy import select
        from app.models.connection_table import ConnectionTable
        indexed_dirs = set((await db.scalars(select(ConnectionTable.connection_id).where(
            ConnectionTable.connection_id.in_(network_ids),
            ConnectionTable.name == "indexed_files",
            ConnectionTable.metadata_json["network_dir_relation"].as_boolean().is_(True),
        ))).all())

    def _catalog_shape(conn):
        try:
            entry = get_entry(conn.type)
            from app.schemas.data_source_registry import connection_catalog_ownership
            return {"data_shape": entry.data_shape, "catalog_ownership": connection_catalog_ownership(conn)}
        except Exception:
            return {"data_shape": "tables", "catalog_ownership": "shared"}

    async def _user_status(conn):
        if (conn.auth_policy or "system_only") != "user_required":
            return None
        try:
            status = await _status_svc.build_user_status_for_connection(
                db, conn, current_user, live_test=False
            )
            return status.model_dump()
        except Exception:
            return None

    return [
        {
            "id": str(conn.id),
            "name": conn.name,
            "type": conn.type,
            **_catalog_shape(conn),
            "has_file_tables": str(conn.id) in indexed_dirs,
            "is_active": conn.is_active,
            "config": _safe_config(conn),
            "auth_policy": conn.auth_policy,
            "allowed_user_auth_modes": conn.allowed_user_auth_modes,
            "user_status": await _user_status(conn),
            # Whether this connection can host BOW custom tables (accelerable
            # connector type + shared credentials). Drives the "Add Custom"
            # affordance in the tables selector.
            "custom_queries_supported": (
                is_accelerable_type(conn.type)
                and (conn.auth_policy or "system_only") == "system_only"
            ),
        }
        for conn in connections
    ]


async def _attached_connection(db: AsyncSession, data_source_id: str, connection_id: str, organization: Organization):
    conns = await data_source_service.get_domain_connections(db, data_source_id, organization)
    conn = next((c for c in conns if str(c.id) == str(connection_id)), None)
    if conn is None:
        raise HTTPException(status_code=404, detail="Connection not attached to this agent")
    return conn


async def _agent_scope_overrides(db: AsyncSession, data_source_id: str, conn) -> Optional[dict]:
    """This agent's narrowing of a shared connection, as client config
    overrides (today: the Slack channel scope). None for other types."""
    if getattr(conn, "type", None) != "slack_messages":
        return None
    from app.services.slack_channel_scope import client_overrides, get_scope
    return client_overrides(await get_scope(db, data_source_id, str(conn.id)))


async def _agent_scope_kwargs(db: AsyncSession, data_source_id: str, conn) -> dict:
    """``construct_client`` kwargs for this agent's narrowing — empty for every
    type that has none, so those calls stay exactly as they were."""
    overrides = await _agent_scope_overrides(db, data_source_id, conn)
    return {"config_overrides": overrides} if overrides else {}


class SlackChannelRef(BaseModel):
    id: str
    # Ignored on save: the name and privacy are read from Slack (see
    # put_channel_scope), never taken from the request.
    name: str = ""


class SlackChannelScope(BaseModel):
    allowed_channels: List[SlackChannelRef] = []
    include_direct_messages: bool = True


def _require_slack(conn) -> None:
    from app.errors import AppError, ErrorCode
    if getattr(conn, "type", None) != "slack_messages":
        raise AppError.bad_request(
            ErrorCode.SLACK_CHANNELS_NOT_SLACK, "Channel selection is only available for Slack connections")


async def _callers_slack_channels(db: AsyncSession, conn, user) -> Optional[List[dict]]:
    """The caller's own Slack channels, live: ``[{id, name, is_private}]``,
    or None when they haven't signed in with Slack. DMs are left out."""
    import asyncio
    from app.errors import AppError, ErrorCode
    from app.services.connection_service import ConnectionService
    try:
        client = await ConnectionService().construct_client(
            db, conn, user, config_overrides={"include_direct_messages": False})
    except HTTPException as he:
        if he.status_code in (401, 403):
            return None  # not signed in with Slack yet
        raise AppError(ErrorCode.SLACK_CHANNELS_UNAVAILABLE, "Slack connection unavailable",
                       status_code=502, params={"detail": redact_error(he.detail)})
    except Exception as e:
        # Anything else is a real failure, not "sign in": say so.
        raise AppError(ErrorCode.SLACK_CHANNELS_UNAVAILABLE, f"Slack connection unavailable: {redact_error(e)}",
                       status_code=502, params={"detail": redact_error(e)})
    if not getattr(client, "access_token", None):
        return None
    try:
        rows = await asyncio.to_thread(client.list_conversations)
    except Exception as e:
        raise AppError(ErrorCode.SLACK_CHANNELS_UNAVAILABLE, f"Slack didn't answer: {redact_error(e)}",
                       status_code=502, params={"detail": redact_error(e)})
    return [
        {"id": r["channel_id"], "name": r.get("channel") or r["name"].lstrip("#"),
         "is_private": r.get("kind") == "private channel"}
        for r in rows if r.get("kind") in ("channel", "private channel")
    ]


class NewTablesRuleIn(BaseModel):
    """What a manager chose for tables that appear later on one connection."""
    auto_activate: bool = False
    include: List[str] = []
    exclude: List[str] = []
    # Also switch on the tables that match and are off now. One time, on save.
    activate_matching: bool = False


class NewTablesPreviewIn(BaseModel):
    include: List[str] = []
    exclude: List[str] = []


def _new_table_patterns(body) -> dict:
    from app.errors import AppError, ErrorCode
    from app.services.new_table_policy import MAX_PATTERN_LENGTH, MAX_PATTERNS, clean_patterns
    out = {"include": clean_patterns(body.include), "exclude": clean_patterns(body.exclude)}
    if any(len(v) > MAX_PATTERNS or any(len(p) > MAX_PATTERN_LENGTH for p in v) for v in out.values()):
        raise AppError.bad_request(
            ErrorCode.NEW_TABLES_PATTERNS_INVALID,
            f"At most {MAX_PATTERNS} patterns of up to {MAX_PATTERN_LENGTH} characters each",
            max=MAX_PATTERNS, length=MAX_PATTERN_LENGTH)
    return out


def _require_stored_catalog(organization: Organization) -> None:
    # Same rule as GET full_schema: these routes read the stored table list too.
    if getattr(organization, "withhold_unverified_company_content", False) is True:
        raise HTTPException(status_code=403, detail="Stored table catalog unavailable")


async def _new_tables_connection(db: AsyncSession, data_source_id: str, connection_id: str, organization: Organization):
    from app.errors import AppError, ErrorCode
    from app.services.new_table_policy import supports
    _require_stored_catalog(organization)
    conn = await _attached_connection(db, data_source_id, connection_id, organization)
    if not supports(conn):
        raise AppError.bad_request(
            ErrorCode.NEW_TABLES_UNSUPPORTED, "This connection has no shared list of tables")
    return conn


async def _matching_tables(db: AsyncSession, data_source_id: str, connection_id: str, patterns: dict, user: User) -> tuple:
    """The agent's tables on the connection as (id, name, is_active), and the
    ones among them the patterns take."""
    from app.services.new_table_policy import NameMatcher, catalog_rows
    data_source = (await db.execute(
        select(DataSource).options(selectinload(DataSource.connections)).where(DataSource.id == data_source_id)
    )).scalar_one()
    rows = await catalog_rows(db, data_source, connection_id, user)
    matcher = NameMatcher(patterns["include"], patterns["exclude"])
    return rows, [r for r in rows if matcher.matches(r.name)]


@router.get("/data_sources/{data_source_id}/new-tables")
@requires_resource_permission('data_source', 'manage')
async def get_new_tables_rules(
    data_source_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    """Per connection with a shared list of tables: whether this agent
    activates the tables that appear on it later, and which ones."""
    from app.services.new_table_policy import get_rules, rule_of, supports
    _require_stored_catalog(organization)
    conns = await data_source_service.get_domain_connections(db, data_source_id, organization)
    rules = await get_rules(db, data_source_id)
    return [
        {"connection_id": str(c.id), "connection_name": c.name, "connection_type": c.type,
         # Tables found only through one person's sign-in are never activated.
         "personal_sign_in": (c.auth_policy or "system_only") == "user_required",
         **rules.get(str(c.id), rule_of(None))}
        for c in sorted(conns, key=lambda c: ((c.name or "").lower(), str(c.id))) if supports(c)
    ]


@router.post("/data_sources/{data_source_id}/connections/{connection_id}/new-tables/preview")
@requires_resource_permission('data_source', 'manage')
async def preview_new_tables_rule(
    data_source_id: str,
    connection_id: str,
    body: NewTablesPreviewIn,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    """How many of the tables here now the patterns would take. Saves nothing."""
    await _new_tables_connection(db, data_source_id, connection_id, organization)
    rows, matching = await _matching_tables(
        db, data_source_id, connection_id, _new_table_patterns(body), current_user)
    return {
        "total": len(rows), "matching": len(matching),
        "matching_inactive": sum(1 for r in matching if not r.is_active),
        # Past this an agent answers slower and less precisely; a warning only.
        "soft_limit": data_source_service.CONTEXT_TABLE_SOFT_LIMIT,
    }


@router.put("/data_sources/{data_source_id}/connections/{connection_id}/new-tables")
@requires_resource_permission('data_source', 'manage')
async def put_new_tables_rule(
    data_source_id: str,
    connection_id: str,
    body: NewTablesRuleIn,
    http_request: Request,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    """Set the rule. It concerns tables that appear from now on: tables the
    agent already has keep their state, except the matching inactive ones when
    `activate_matching` asks for them."""
    from app.services.new_table_policy import set_rule
    patterns = _new_table_patterns(body)
    await _new_tables_connection(db, data_source_id, connection_id, organization)
    saved = await set_rule(db, data_source_id, connection_id, auto_activate=body.auto_activate, **patterns)
    activated = 0
    if body.auto_activate and body.activate_matching:
        _, matching = await _matching_tables(db, data_source_id, connection_id, patterns, current_user)
        ids = [str(r.id) for r in matching if not r.is_active]
        if ids:
            result = await data_source_service.update_tables_status_delta(
                db=db, data_source_id=data_source_id, organization=organization,
                activate=ids, current_user=current_user)
            activated = result.activated_count
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="data_source.new_tables_rule_updated",
            user_id=current_user.id, resource_type="data_source", resource_id=str(data_source_id),
            details={"connection_id": str(connection_id), "auto_activate": saved["auto_activate"],
                     "include": saved["include"], "exclude": saved["exclude"], "activated_count": activated},
            request=http_request,
        )
    except Exception:
        pass
    return {"connection_id": str(connection_id), **saved, "activated_count": activated}


@router.get("/data_sources/{data_source_id}/connections/{connection_id}/channel-scope")
@requires_resource_permission('data_source', 'view')
async def get_channel_scope(
    data_source_id: str,
    connection_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    """Which Slack channels this agent reads (empty = all of the user's), and
    whether it also reads the user's DMs. Private channels come back without
    their name: whoever can view the agent sees this, member of them or not."""
    from app.services.slack_channel_scope import get_scope, redact_private_names
    conn = await _attached_connection(db, data_source_id, connection_id, organization)
    _require_slack(conn)
    return redact_private_names(await get_scope(db, data_source_id, connection_id))


@router.put("/data_sources/{data_source_id}/connections/{connection_id}/channel-scope")
@requires_resource_permission('data_source', 'manage')
async def put_channel_scope(
    data_source_id: str,
    connection_id: str,
    body: SlackChannelScope,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    """Set the agent's Slack channels (by Slack channel id — a rename never
    breaks it) and DM choice. It only narrows: each user still reads only the
    channels they belong to.

    Each channel's name and whether it is private come from the saving
    manager's own Slack, never from the request; a channel they aren't in
    keeps what was recorded when it was chosen, and one never seen counts
    as private (its name is then never shown)."""
    from app.errors import AppError, ErrorCode
    from app.services.slack_channel_scope import MAX_CHANNELS, get_scope, redact_private_names, set_scope
    from app.data_sources.clients.slack_messages_client import SCOPE_CHANNEL_ID_RE
    conn = await _attached_connection(db, data_source_id, connection_id, organization)
    _require_slack(conn)
    if len(body.allowed_channels) > MAX_CHANNELS:
        raise AppError.bad_request(
            ErrorCode.SLACK_CHANNELS_TOO_MANY, f"At most {MAX_CHANNELS} channels per agent", max=MAX_CHANNELS)
    bad = [c.id for c in body.allowed_channels if not SCOPE_CHANNEL_ID_RE.match(c.id or "")]
    if bad:
        # Ids only: a name would match by name and break on a rename.
        raise AppError.bad_request(
            ErrorCode.SLACK_CHANNELS_NOT_IDS, f"Not Slack channel ids: {', '.join(bad[:5])}",
            ids=", ".join(bad[:5]))
    live = {}
    if body.allowed_channels:
        live = {c["id"]: c for c in (await _callers_slack_channels(db, conn, current_user) or [])}
    before = {c["id"]: c for c in (await get_scope(db, data_source_id, connection_id))["allowed_channels"]}
    channels = [
        live.get(c.id) or before.get(c.id) or {"id": c.id, "name": "", "is_private": True}
        for c in body.allowed_channels
    ]
    saved = await set_scope(db, data_source_id, connection_id, {
        "allowed_channels": channels, "include_direct_messages": body.include_direct_messages})
    return redact_private_names(saved)


@router.get("/data_sources/{data_source_id}/connections/{connection_id}/conversations")
@requires_resource_permission('data_source', 'view')
async def list_connection_conversations(
    data_source_id: str,
    connection_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    """The caller's Slack channels, live, for the agent's channel picker —
    every channel they belong to (not narrowed by the agent's current choice,
    so a choice can be widened again). DMs are not listed: they are one
    switch, not a per-conversation choice."""
    conn = await _attached_connection(db, data_source_id, connection_id, organization)
    _require_slack(conn)
    channels = await _callers_slack_channels(db, conn, current_user)
    if channels is None:
        return {"connect_required": True, "reason": "Sign in with Slack to choose channels.", "channels": []}
    return {"connect_required": False, "channels": sorted(channels, key=lambda c: c["name"].lower())}


@router.get("/data_sources/{data_source_id}/connections/{connection_id}/files")
@requires_resource_permission('data_source', 'view')
async def list_connection_files(
    data_source_id: str,
    connection_id: str,
    limit: ClampedLimit = 200,
    offset: PageOffset = 0,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    """Browse a file connection's files — the SAME live path the agent's
    list_files tool uses (scoped by globs, bounded by the connection's cap).

    This is the single source of truth for "what files does this connection
    expose", so the UI browse never diverges from what the agent sees. It's
    live for cheap-to-list sources (network_dir/S3) and reflects the real
    source — so `none`-mode connections show their files (not an empty cache).
    """
    from app.services.connection_service import ConnectionService
    conn = await _attached_connection(db, data_source_id, connection_id, organization)
    # How the browser should word this source: a mailbox lists "messages", a
    # Teams workspace lists "messages" grouped by conversation. `live` marks a
    # per-user source with no catalog — read with the caller's own access,
    # nothing stored — so the UI doesn't describe it as an indexed scope.
    try:
        from app.schemas.data_source_registry import get_entry
        _entry = get_entry(conn.type)
        nouns = list(_entry.catalog_nouns) if _entry.catalog_nouns else None
        live = (
            _entry.catalog_ownership == "per_user"
            and _entry.type in {"outlook_mail", "gmail_mail", "teams_messages", "slack_messages"}
        ) or _entry.type == "exchange_onprem"
    except Exception:
        nouns, live = None, False
    try:
        client = await ConnectionService().construct_client(
            db, conn, current_user, **await _agent_scope_kwargs(db, data_source_id, conn))
        entries = await client.alist_files(recursive=True)
    except HTTPException as he:
        # Per-user OAuth sources raise 403 when the caller hasn't linked their
        # account. Surface that as a structured "connect required" state (not a
        # generic failure) so the UI can prompt sign-in instead of showing an
        # error. Any other HTTPException is a real error — re-raise it.
        detail = str(getattr(he, "detail", "") or "")
        if he.status_code == 403 and "connect" in detail.lower():
            return {
                "connection_id": str(connection_id),
                "connect_required": True,
                "reason": detail,
                "files": [], "total": 0, "offset": offset, "limit": limit, "has_more": False,
                "catalog_nouns": nouns, "live": live,
            }
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to list files: {redact_error(e)}")
    files = [e for e in (entries or []) if not e.get("is_folder")]
    total = len(files)
    # Every call walks the whole scope, so paging only multiplies that walk.
    # The file browser asks for everything at once (it builds the folder tree
    # from `path`); the cap matches the connectors' default max_catalog_objects.
    effective_limit = max(1, min(limit, 5000))
    page = files[max(0, offset): max(0, offset) + effective_limit]
    return {
        "connection_id": str(connection_id),
        "files": [{"id": f.get("id"), "name": f.get("name"), "path": f.get("path"),
                   "size": f.get("size"), "modified_at": f.get("modified_at"),
                   "mime_type": f.get("mime_type"), "web_url": f.get("web_url")} for f in page],
        "total": total,
        "offset": offset,
        "limit": effective_limit,
        "has_more": offset + len(page) < total,
        # Only clients that hand out the ORIGINAL bytes can be previewed. Mail
        # connectors don't — a message would reach the viewer as serialized
        # text typed by its subject line.
        "preview_supported": hasattr(client, "read_raw_bytes"),
        "catalog_nouns": nouns,
        "live": live,
    }


@router.get("/data_sources/{data_source_id}/connections/{connection_id}/files/search")
@requires_resource_permission('data_source', 'view')
async def search_connection_files(
    data_source_id: str,
    connection_id: str,
    q: str,
    limit: ClampedLimit = 20,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    """Type-to-search a file connection's files — the live-provider search that
    backs the prompt-box file picker's Drive/OneDrive sections.

    Mirrors `list_connection_files` (same access gate, same construct_client,
    same structured "connect required" state), but runs the provider's own
    name+content search (`search_files`) instead of a full scope walk, so the
    picker can match a filename as the user types. Only sources that declare
    SEARCH_FILES back this; others return an empty result rather than erroring,
    so the picker can offer a plain browse fallback.
    """
    from app.services.connection_service import ConnectionService
    from app.data_sources.clients.base import Capability
    conn = await _attached_connection(db, data_source_id, connection_id, organization)
    query = (q or "").strip()
    if not query:
        return {"connection_id": str(connection_id), "files": [], "total": 0,
                "limit": limit, "query": query}
    effective_limit = max(1, min(limit, 100))
    try:
        client = await ConnectionService().construct_client(
            db, conn, current_user, **await _agent_scope_kwargs(db, data_source_id, conn))
        if Capability.SEARCH_FILES not in getattr(client, "capabilities", set()):
            return {"connection_id": str(connection_id), "files": [], "total": 0,
                    "limit": effective_limit, "query": query, "search_supported": False}
        results = await client.asearch_files(query)
    except HTTPException as he:
        # Per-user OAuth sources raise 403 when the caller hasn't linked their
        # account — surface the same structured "connect required" state the
        # browse endpoint uses so the picker prompts sign-in, not an error.
        detail = str(getattr(he, "detail", "") or "")
        if he.status_code == 403 and "connect" in detail.lower():
            return {"connection_id": str(connection_id), "connect_required": True,
                    "reason": detail, "files": [], "total": 0,
                    "limit": effective_limit, "query": query}
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to search files: {redact_error(e)}")
    files = [f for f in (results or []) if not f.get("is_folder")]
    page = files[:effective_limit]
    return {
        "connection_id": str(connection_id),
        "files": [{"id": f.get("id"), "name": f.get("name"), "path": f.get("path"),
                   "size": f.get("size"), "modified_at": f.get("modified_at"),
                   "mime_type": f.get("mime_type"), "web_url": f.get("web_url")} for f in page],
        "total": len(files),
        "limit": effective_limit,
        "has_more": len(files) > effective_limit,
        "query": query,
    }


_PREVIEW_TABLE_ROWS = 200
# Concurrent LibreOffice conversions for previews (per worker process).
_OFFICE_PREVIEW_SLOTS = asyncio.Semaphore(2)
_PREVIEW_TABLE_EXTS = (".csv", ".tsv", ".xlsx", ".xls", ".xlsm")


def _table_preview(content: bytes, name: str, sheet: Optional[str]) -> dict:
    """First rows of a CSV / Excel file as CSV text, plus its real size.

    Parsed the way the file clients parse it for the agent (header=None, then
    trim leading blank rows/columns and promote the first row), so the preview
    shows the same table the agent reads.
    """
    import io
    import pandas as pd
    from app.data_sources.clients.graph_drive_client import _trim_to_data

    lower = name.lower()
    sheets: List[str] = []
    chosen: Optional[str] = None
    if lower.endswith((".xlsx", ".xls", ".xlsm")):
        book = pd.ExcelFile(io.BytesIO(content))
        sheets = [str(s) for s in book.sheet_names]
        chosen = sheet if sheet in sheets else (sheets[0] if sheets else None)
        raw = book.parse(chosen, header=None) if chosen is not None else pd.DataFrame()
    else:
        raw = pd.read_csv(
            io.BytesIO(content), sep="\t" if lower.endswith(".tsv") else ",",
            header=None, dtype=str, encoding_errors="replace",
        )
    df = _trim_to_data(raw)
    return {
        "csv": df.head(_PREVIEW_TABLE_ROWS).to_csv(index=False),
        "row_count": len(df),
        "col_count": len(df.columns),
        "sheets": sheets,
        "sheet": chosen,
    }


@router.get("/data_sources/{data_source_id}/connections/{connection_id}/files/content")
@requires_resource_permission('data_source', 'view')
async def get_connection_file_content(
    data_source_id: str,
    connection_id: str,
    request: Request,
    file_id: str = Query(..., min_length=1),
    format: str = Query("raw", pattern="^(raw|table|pdf|cad)$"),
    sheet: Optional[str] = None,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    """One file's content, for the agent file browser's preview.

    Reads through the same client and scope check the agent's read_file uses:
    a file outside the include-globs is denied (403) and audited, and
    per-user connections read with the caller's own credentials. Nothing is
    copied into BOW (unlike read_file's viewer, which keeps the original as a
    File). `format=table` returns the first rows of a CSV / Excel file as CSV
    text; `format=pdf` converts a Word / PowerPoint document to PDF with
    LibreOffice — the converter read_file's vision fallback uses. `format=cad`
    returns what a browser can draw of a CAD file: the 3D model (GLB) of a STEP
    file, the picture saved in a SOLIDWORKS file.
    """
    from app.services.connection_service import ConnectionService
    from app.data_sources.clients._file_source_common import FileTooLargeError, GlobScopeError
    from app.ai.tools.implementations._file_tool_common import (
        _PREVIEW_MAX_BYTES, audit_file_access_denied, read_source_bytes,
    )
    from app.routes.file import CAD_PREVIEW_MAX_BYTES, cad_preview_or_http_error

    # Only the picture of a CAD file reaches the browser, so the source may be
    # larger than a document that is sent whole.
    max_bytes = CAD_PREVIEW_MAX_BYTES if format == "cad" else _PREVIEW_MAX_BYTES

    conn = await _attached_connection(db, data_source_id, connection_id, organization)
    try:
        client = await ConnectionService().construct_client(
            db, conn, current_user, **await _agent_scope_kwargs(db, data_source_id, conn))
    except HTTPException:
        # e.g. the 403 "connect your account" of a per-user connection.
        raise
    except Exception as e:
        # Malformed saved config, unknown type, a constructor rejecting its
        # settings — a 400 with the reason, as the listing endpoint returns.
        raise HTTPException(status_code=400, detail=f"Failed to open the connection: {redact_error(e)}")
    if not hasattr(client, "read_raw_bytes"):
        # Mail connectors: no original bytes, only a serialized message.
        raise HTTPException(status_code=400, detail="Preview isn't available for this connection.")
    try:
        # max_bytes lets the client reject an oversize file from its reported
        # size, before downloading it.
        content, name, mime = await read_source_bytes(client, file_id, max_bytes=max_bytes)
    except GlobScopeError as e:
        # Off-glob AND root/prefix escapes (ScopeEscapeError) — both audited,
        # and neither echoes the requested path back.
        await audit_file_access_denied(
            {"db": db, "organization": organization, "user": current_user}, connection_id, file_id, str(e),
        )
        raise HTTPException(status_code=403, detail="This file is outside the connection's scope.")
    except FileTooLargeError:
        raise HTTPException(status_code=413, detail="File is too large to preview.")
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to read file: {redact_error(e)}")

    # Backstop for readers that report no size up front (OneNote pages,
    # Google-native exports).
    if len(content) > max_bytes:
        raise HTTPException(status_code=413, detail="File is too large to preview.")

    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="file.viewed",
            user_id=current_user.id, resource_type="connection", resource_id=str(connection_id),
            details={"file_id": file_id, "filename": name, "data_source_id": str(data_source_id)},
            request=request,
        )
    except Exception:
        pass

    if format == "table":
        if not name.lower().endswith(_PREVIEW_TABLE_EXTS):
            raise HTTPException(status_code=400, detail="Table preview is only available for CSV and Excel files.")
        try:
            # pandas parsing is CPU-bound — a 20 MB workbook would stall this worker's event loop.
            return await asyncio.to_thread(_table_preview, content, name, sheet)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Could not read the table: {redact_error(e)}")

    if format == "pdf":
        from app.data_sources.clients._office_convert import CONVERTIBLE_EXTS, office_to_pdf_bytes
        if name.rsplit(".", 1)[-1].lower() not in CONVERTIBLE_EXTS:
            raise HTTPException(status_code=400, detail="PDF preview is only available for Office documents.")
        # Each conversion is a LibreOffice process for up to 90 s; clicking
        # through a folder of .docx must not fan out into dozens of them.
        async with _OFFICE_PREVIEW_SLOTS:
            converted = await asyncio.to_thread(office_to_pdf_bytes, content, name)
        if not converted:
            # LibreOffice missing (a dev machine) or the document would not convert.
            raise HTTPException(status_code=422, detail="This document can't be previewed on this server.")
        content, name, mime = converted, f"{name.rsplit('.', 1)[0]}.pdf", "application/pdf"

    if format == "cad":
        content, name, mime = await cad_preview_or_http_error(content, name)

    from app.routes.file import _content_disposition
    import mimetypes
    return Response(
        content=content,
        media_type=mime or mimetypes.guess_type(name)[0] or "application/octet-stream",
        headers={
            # Source files are untrusted: never let a browser render one on our
            # origin if the URL is opened directly. The preview builds its own
            # typed blob from these bytes instead.
            "Content-Disposition": _content_disposition("attachment", name),
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
        },
    )


@router.post("/data_sources/{data_source_id}/connections/{connection_id}")
@requires_resource_permission('data_source', 'manage')
async def add_connection_to_domain(
    data_source_id: str,
    connection_id: str,
    http_request: Request,
    sync_tables: bool = True,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)
):
    """Add a connection to an agent (M:N relationship).

    Two independent capabilities are required, matching the "build an agent on a
    connection" model:
      - The `data_source:manage` decorator proves the caller owns/manages this
        agent.
      - Per-connection `create_data_sources` proves they may build agents on the
        connection being attached — the SAME check `create_data_source` runs when
        an agent is created directly on a connection. Connection admins /
        `manage_connections` pass via implication.
    """
    await check_resource_permissions(
        db, str(current_user.id), str(organization.id),
        "connection", [connection_id], "create_data_sources",
    )

    result = await data_source_service.add_connection_to_domain(
        db=db,
        data_source_id=data_source_id,
        connection_id=connection_id,
        organization=organization,
        current_user=current_user,
        sync_tables=sync_tables,
    )
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="data_source.connection_linked",
            user_id=current_user.id, resource_type="data_source", resource_id=str(data_source_id),
            details={"connection_id": str(connection_id)}, request=http_request,
        )
    except Exception:
        pass
    return result


@router.get("/data_sources/{data_source_id}/connections/{connection_id}/dashboards")
@requires_resource_permission('data_source', 'manage')
async def get_connection_unlink_dashboards(
    data_source_id: str,
    connection_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)
):
    """For the warning before a connection is removed from an agent: the
    published dashboards that use it through this agent (names only of those
    the caller may open), and how many more may (code that cannot be read)."""
    from app.services.connection_dependencies import dashboards_using_connection, visible_to

    found = await dashboards_using_connection(db, str(organization.id), data_source_id, connection_id)
    return await visible_to(db, found, current_user)


@router.delete("/data_sources/{data_source_id}/connections/{connection_id}")
@requires_resource_permission('data_source', 'manage')
async def remove_connection_from_domain(
    data_source_id: str,
    connection_id: str,
    http_request: Request,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)
):
    """Remove a connection from an agent."""
    result = await data_source_service.remove_connection_from_domain(
        db=db,
        data_source_id=data_source_id,
        connection_id=connection_id,
        organization=organization,
        current_user=current_user,
    )
    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="data_source.connection_unlinked",
            user_id=current_user.id, resource_type="data_source", resource_id=str(data_source_id),
            details={"connection_id": str(connection_id)}, request=http_request,
        )
    except Exception:
        pass
    return result


# One bundle build per agent at a time, same pattern as the report PDF export
# (_pdf_export_locks in report.py): concurrent clicks on the same agent would
# run the full instruction/evals serialization side by side for an identical
# result. The outer timeout bounds a request queued behind a wedged build so
# the client gets a clear 504 instead of sitting at a spinner forever.
import asyncio as _asyncio
from collections import defaultdict as _defaultdict
_bundle_export_locks: dict[str, "_asyncio.Lock"] = _defaultdict(_asyncio.Lock)
_BUNDLE_EXPORT_TIMEOUT_SECONDS = 60


@router.post("/data_sources/{data_source_id}/clone", response_model=AgentCloneOut, status_code=201)
@requires_resource_permission('data_source', 'manage')
async def clone_data_source(
    data_source_id: str,
    payload: AgentCloneIn,
    request: Request,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Create a new agent from this one: the same connections, tables, tool
    policies, prompts and files, plus its instructions copied, shared or left
    out, its published saved queries and its evals copied or left out, and
    either the same people or only the caller. One transaction: nothing is
    created if any part fails.

    Needs ``manage`` on this agent and the right to build an agent on its
    connections (the same check as creating one)."""
    from sqlalchemy import select as _select

    from app.models.domain_connection import domain_connection
    from app.services.agent_clone_service import clone_agent

    connection_ids = [str(c) for c in (await db.execute(
        _select(domain_connection.c.connection_id).where(domain_connection.c.data_source_id == str(data_source_id))
    )).scalars().all()]
    if connection_ids:
        await check_resource_permissions(
            db, str(current_user.id), str(organization.id),
            "connection", connection_ids, "create_data_sources",
        )
    else:
        await require_org_permission(db, str(current_user.id), str(organization.id), "create_data_source")
    clone_id, summary = await clone_agent(db, organization, current_user, data_source_id, payload, request=request)
    created = await data_source_service.get_data_source(db, clone_id, organization, current_user)
    return AgentCloneOut(data_source=created, summary=summary)


@router.get("/data_sources/{data_source_id}/instructions/export")
@requires_resource_permission('data_source', 'manage')
async def export_agent_instructions(
    data_source_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    """Download this agent as a portable zip bundle: instructions (markdown),
    agent.yaml (the manifest), evals/*.yaml (test suites scoped to the agent),
    and queries/*.yaml (saved queries scoped to the agent).

    Gated on per-agent ``manage`` (full admins pass via the wildcard). ``manage``
    implies ``manage_instructions`` and ``manage_evals``, so it authorizes every
    section of the bundle. Per-agent only — global/agent-less instructions are
    excluded.
    """
    import re as _re
    from urllib.parse import quote as _quote
    from fastapi.responses import StreamingResponse
    from app.services.instruction_service import InstructionService

    async def _build_locked() -> tuple[bytes, str]:
        async with _bundle_export_locks[str(data_source_id)]:
            return await InstructionService().export_agent_bundle_zip(
                db, organization, current_user, data_source_id
            )

    try:
        zip_bytes, agent_name = await _asyncio.wait_for(
            _build_locked(), timeout=_BUNDLE_EXPORT_TIMEOUT_SECONDS
        )
    except _asyncio.TimeoutError:
        raise HTTPException(
            status_code=504,
            detail="Agent export timed out. Please try again.",
        )
    # Response headers must be latin-1 (Starlette encodes them as such), but an
    # agent name can be any script (Hebrew, Arabic, ...). RFC 5987: send an
    # ASCII-only filename= fallback plus a percent-encoded UTF-8 filename*= —
    # browsers prefer the latter, so the download keeps the real name.
    ascii_stem = _re.sub(r"[^A-Za-z0-9.-]+", "-", agent_name).strip("-") or "agent"
    utf8_stem = _re.sub(r"[^\w.-]+", "-", agent_name, flags=_re.UNICODE).strip("-") or "agent"
    utf8_filename = _quote(f"{utf8_stem}-agent-export.zip", safe="")
    return StreamingResponse(
        iter([zip_bytes]),
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{ascii_stem}-agent-export.zip"; '
                f"filename*=UTF-8''{utf8_filename}"
            )
        },
    )


@router.get('/data_sources/{data_source_id}/tables/{table_id}/recent-prompts', response_model=TablePromptsResponse)
@requires_resource_permission('data_source', 'manage')
async def get_table_recent_prompts(
    data_source_id: str,
    table_id: str,
    offset: int = Query(0, ge=0, le=10000),
    limit: int = Query(5, ge=1, le=20),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
):
    from app.services.table_prompt_service import get_table_prompts
    return await get_table_prompts(db, str(organization.id), data_source_id, table_id, offset, limit)
