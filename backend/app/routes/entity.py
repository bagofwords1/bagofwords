from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.exc import StatementError
from sqlalchemy.ext.asyncio import AsyncSession
from typing import List, Optional

from app.dependencies import get_async_db, get_current_organization
from app.models.user import User
from app.models.organization import Organization
from app.core.auth import current_user
from app.core.permissions_decorator import requires_permission, check_resource_permissions, require_org_permission
from app.core.code_visibility import require_run_custom_code
from app.errors import AppError, ErrorCode

from app.models.entity import Entity
from app.schemas.entity_schema import (
    EntityCreate,
    EntityUpdate,
    EntityUpdateBody,
    EntitySchema,
    EntityListSchema,
    EntityFromStepCreate,
    EntityFromStepOverwrite,
    EntityOverwriteTargets,
    EntityRunPayload,
    EntityPreviewPayload,
    EntityCodePreviewPayload,
)
from app.schemas.base import checked_update
from app.schemas.query_params import PageOffset
from app.services.entity_service import EntityService, run_edits_definition as _run_edits_definition

router = APIRouter(prefix="/entities", tags=["entities"])
service = EntityService()


async def _entity_schema(db, entity, user, *, viewer_data=None):
    from app.services.protected_entity_read import display_code, public_parameter_specs
    from app.services.viewer_data_policy import entity_has_company_policy

    from app.services.entity_live import rows_outdated

    schema = EntitySchema.model_validate(entity)
    if getattr(entity, "run_scope", None) is None and rows_outdated(entity):
        # The stored rows answer the query as it was before its last edit: show
        # it like one that has not run yet. (With a run_scope the rows are the
        # answer of a run just made, maybe of code that is not saved.)
        schema.data, schema.last_refreshed_at = {}, None
    if entity.protected_read or await entity_has_company_policy(db, entity):
        schema.code = await display_code(db, entity, user)
        schema.data = viewer_data if viewer_data is not None else {}
        schema.snapshot_withheld = viewer_data is None
        schema.applied_params = None
        if not schema.code and schema.parameters:
            schema.parameters = public_parameter_specs(schema.parameters)
        schema.data_model = None
        schema.view = None
    return schema


async def _holds_create_entities(db, user, organization, ds_ids: List[str]) -> bool:
    """Non-raising: does the user hold per-DS `create_entities` on ALL of
    ds_ids (org `manage_entities`/full admin included via implication)?"""
    try:
        await check_resource_permissions(
            db, str(user.id), str(organization.id),
            "data_source", ds_ids, "create_entities",
        )
        return True
    except HTTPException:
        return False


async def _require_ds_access(db, user, organization, ds_ids: List[str]) -> None:
    """403 unless the user can ACCESS every listed data source (member grant,
    public DS, or admin). This is the suggest-tier gate: weaker than the
    per-DS `create_entities` grant that publishing requires."""
    from app.core.permission_resolver import user_can_access_data_source
    from app.models.data_source import DataSource

    for rid in ds_ids:
        ds = await db.get(DataSource, str(rid))
        if (
            ds is None
            or str(ds.organization_id) != str(organization.id)
            or not await user_can_access_data_source(db, str(user.id), str(organization.id), ds)
        ):
            # Echo only the id the caller sent: naming the agent would leak
            # private agent names to anyone who can guess an id.
            raise HTTPException(
                status_code=403,
                detail=f'No access to agent "{rid}".',
            )


def _sends_new_code(code: Optional[str], stored: Optional[str]) -> bool:
    """Whether a request carries code other than the entity's stored code.
    Storing or running that code is caller-supplied code, so it takes
    `run_custom_code`; re-sending the stored code does not."""
    return code is not None and code.strip() != (stored or "").strip()


def _previews_new_code(code: Optional[str], stored: Optional[str]) -> bool:
    """Whether a preview runs code other than the stored code. An empty
    preview code runs the stored code."""
    return bool((code or "").strip()) and _sends_new_code(code, stored)


# The answer to a run whose queries found no free slot on their connection.
_CONNECTION_BUSY = "Too many queries are running on this data source right now. Try again in a moment."


def _refusal_http_error(exc: Optional[BaseException]) -> Optional[HTTPException]:
    """The answer to a run that was refused, or None for any other failure.

    A refusal declines the caller's request; it is neither a missing entity
    nor a server fault. 403 for the query guard and the code scan, and for
    in-process execution refused on this host; 429 for a connection rate
    limit or a usage quota, and with a fixed try-again text for a connection
    whose query slots are all taken; 503 when this host cannot provide the
    sandbox (the text tells the operator what to change). Each other refusal
    carries its own text. What counts as a refusal is `is_run_refusal`'s call, the test
    the service also applies before it answers a failed viewer run itself."""
    from app.ai.code_execution.code_execution import CodeSecurityError
    from app.ai.code_execution.sandbox.runner import (
        SandboxModeRefused,
        SandboxUnavailableError,
    )
    from app.ai.code_execution.sandbox.runner import SandboxExecutionError
    from app.data_sources.query_concurrency import ConnectionBusyError
    from app.routes.usage_limits import _quota_http_error
    from app.services.connection_rate_limit_service import RateLimitExceeded
    from app.services.entity_service import is_run_refusal
    from app.services.usage_policy_service import UsageLimitExceeded

    if not is_run_refusal(exc):
        return None
    if isinstance(exc, ConnectionBusyError) or (
            isinstance(exc, SandboxExecutionError) and exc.exc_type == "ConnectionBusyError"):
        return HTTPException(status_code=429, detail=_CONNECTION_BUSY)
    if isinstance(exc, (CodeSecurityError, SandboxModeRefused)):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, SandboxUnavailableError):
        return HTTPException(status_code=503, detail=exc.message)
    if isinstance(exc, UsageLimitExceeded):
        return _quota_http_error(exc)
    if isinstance(exc, RateLimitExceeded):
        return HTTPException(status_code=429, detail=exc.detail)
    # Reported by the sandbox child by type name.
    return HTTPException(status_code=429, detail=exc.message)


# EntityRunPayload fields a run persists onto the entity (besides the data).
_RUN_EDIT_FIELDS = ("type", "title", "slug", "description", "code", "view", "status")


async def _require_entity_run_access(db, entity_id: str, organization, user, payload=None) -> None:
    """Body check for run/preview: the entity's owner needs ACCESS to every
    attached data source; anyone else needs per-DS `create_entities` on all of
    them (org admins pass via implication).

    Once an entity is globally approved its owner loses plain edit rights (see
    ``EntityService._determine_update_type``), so a run that also rewrites its
    definition (code, title, status, ...) takes the non-owner bar there too —
    otherwise /run would be a side door around PUT's approval lock."""
    existing = await service.get_entity(db, entity_id, organization, user)
    if not existing:
        raise AppError.not_found(ErrorCode.ENTITY_NOT_FOUND, "Entity not found")
    ds_ids = [str(ds.id) for ds in (existing.data_sources or [])]
    edits_definition = payload is not None and _run_edits_definition(payload, _RUN_EDIT_FIELDS)
    owner_may_edit = not (edits_definition and existing.global_status == "approved")
    if str(existing.owner_id) == str(user.id) and owner_may_edit:
        if ds_ids:
            await _require_ds_access(db, user, organization, ds_ids)
        return
    if not ds_ids:
        # DS-less (org-wide) entity: rewriting its shared snapshot stays an
        # org-admin capability, mirroring publish for DS-less entities.
        from app.core.permission_resolver import resolve_permissions
        resolved = await resolve_permissions(db, str(user.id), str(organization.id))
        if not resolved.has_org_permission("manage_entities"):
            raise HTTPException(
                status_code=403,
                detail="Changing this query's definition needs 'manage_entities'. "
                       "Run it to get your own result.",
            )
        return
    await check_resource_permissions(
        db, str(user.id), str(organization.id),
        "data_source", ds_ids, "create_entities",
    )


async def _may_write_shared_snapshot(db, entity, organization, user) -> bool:
    """Whether a plain Run by `user` writes the shared snapshot everyone sees.

    Org admins and holders of the org-level `manage_entities` do; otherwise
    only a `manage` grant on EVERY agent the query reads (agent owner /
    manager tier) does. A narrower `create_entities` grant is not enough:
    those callers get their own result instead. A query with no agent is
    org-wide, so only the org-level holders write it.

    The one exception is the query's owner while it is still theirs - not yet
    approved (private, suggested or rejected): they keep its result fresh for
    the reviewers who will open it. Once approved it is shared, and only the
    managers above refresh it.
    """
    if str(getattr(entity, "owner_id", "")) == str(user.id) and getattr(entity, "global_status", None) != "approved":
        return True
    from app.core.permission_resolver import resolve_permissions
    resolved = await resolve_permissions(db, str(user.id), str(organization.id))
    if resolved.has_org_permission("manage_entities"):  # full admins included
        return True
    ds_ids = [str(ds.id) for ds in (getattr(entity, "data_sources", None) or [])]
    return bool(ds_ids) and all(
        resolved.has_resource_permission("data_source", ds_id, "manage") for ds_id in ds_ids
    )


async def _require_step_report_view(db, step_id: str, user, organization) -> None:
    from sqlalchemy import select
    from sqlalchemy.orm import lazyload
    from app.models.step import Step
    from app.models.query import Query
    from app.models.report import Report
    from app.services.file_access_service import user_can_view_report
    report = (await db.execute(
        select(Report).options(lazyload("*"))
        .join(Query, Query.report_id == Report.id)
        .join(Step, Step.query_id == Query.id)
        .where(Step.id == str(step_id), Report.organization_id == str(organization.id))
    )).scalar_one_or_none()
    if report is not None and not await user_can_view_report(db, user, organization, report):
        raise HTTPException(status_code=404, detail="Step not found")


async def _require_entity_view_access(db, entity_id: str, organization, user) -> None:
    """Body check for viewer-mode (parameter VALUES) runs: the entity must be
    visible to the caller and they need ACCESS to every attached data source
    — the same bar as reading it. get_entity already applies the per-DS
    access filter; the explicit check keeps the error precise."""
    existing = await service.get_entity(db, entity_id, organization, user)
    if not existing:
        raise AppError.not_found(ErrorCode.ENTITY_NOT_FOUND, "Entity not found")
    ds_ids = [str(ds.id) for ds in (existing.data_sources or [])]
    if ds_ids:
        await _require_ds_access(db, user, organization, ds_ids)


async def _resolve_create_tier(db, user, organization, ds_ids: List[str]) -> bool:
    """The two tiers of the report's "Save Query", for a query written by hand.

    Returns ``can_publish``:
    - PUBLISH directly: per-DS `create_entities` on every listed agent (agent
      owners via `manage`, org `manage_entities`, full admins). With no agent
      the query is org-wide, which stays an org-admin capability.
    - SUGGEST (draft pending admin approval): any member who can ACCESS every
      listed agent. Raises 403 when they cannot, or when there is no agent.
    """
    if ds_ids:
        if await _holds_create_entities(db, user, organization, ds_ids):
            return True
        await _require_ds_access(db, user, organization, ds_ids)
        return False
    from app.core.permission_resolver import resolve_permissions
    resolved = await resolve_permissions(db, str(user.id), str(organization.id))
    if resolved.has_org_permission("manage_entities"):
        return True
    raise HTTPException(
        status_code=403,
        detail="A query without an agent is org-wide and needs 'manage_entities'. "
               "Attach it to an agent you can access to suggest it for review.",
    )


async def _authorize_entity_edit(db, existing, new_ds_ids, user, organization) -> bool:
    """The body checks for editing a saved query, shared by PUT and by the
    overwrite from a step. Raises 403 unless the caller may edit `existing`
    and attach it to `new_ds_ids` (None = agents unchanged).

    Returns ``resource_authorized``: the caller holds per-agent
    `create_entities` on every agent the query is attached to, which gives
    them an admin's field control in the service."""
    is_owner_unapproved = (
        str(existing.owner_id) == str(user.id)
        and existing.global_status != 'approved'
    )
    existing_ds_ids = [str(ds.id) for ds in (existing.data_sources or [])]
    resource_authorized = (
        await _holds_create_entities(db, user, organization, existing_ds_ids)
        if existing_ds_ids else False
    )
    if existing_ds_ids and not resource_authorized:
        if is_owner_unapproved:
            await _require_ds_access(db, user, organization, existing_ds_ids)
        else:
            await check_resource_permissions(
                db, str(user.id), str(organization.id),
                "data_source", existing_ds_ids, "create_entities",
            )
    # `is not None`: an empty list is falsy, so a truthiness check let a
    # per-agent author clear the scope and turn their entity into a global one,
    # bypassing the /entities/global gate.
    if new_ds_ids is not None:
        if new_ds_ids:
            if is_owner_unapproved and not resource_authorized:
                await _require_ds_access(db, user, organization, new_ds_ids)
            else:
                await check_resource_permissions(
                    db, str(user.id), str(organization.id),
                    "data_source", new_ds_ids, "create_entities",
                )
        elif existing_ds_ids or not is_owner_unapproved:
            # An empty scope IS org-wide scope. The owner allowance covers
            # editing a draft, not promoting it to every agent: clearing the
            # scope needs the same `manage_entities` as /entities/global.
            await require_org_permission(
                db, str(user.id), str(organization.id), "manage_entities",
            )
    return resource_authorized


def _validate_declared_params(payload) -> None:
    """A declaration list a form sends to save or preview is validated
    strictly (400 with the reason), not silently pruned at run time."""
    raw = getattr(payload, "parameters", None)
    if raw is None:
        return
    from app.ai.code_execution.query_params import ParamError
    try:
        payload.parameters = service.validate_param_specs(raw)
    except ParamError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _same_params(checked: list, stored: list) -> bool:
    from app.ai.code_execution.query_params import ParamError
    try:
        return checked == service.validate_param_specs(stored)
    except ParamError:
        return False


@router.post("", response_model=EntitySchema)
@requires_permission('create_reports')
async def create_private_entity(
    payload: EntityCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """Create an entity by hand (the agent panel's "New query").

    Same two tiers as ``/from_step``: holders of per-agent `create_entities`
    publish (or keep a draft) directly; any other member with access to the
    agents saves a SUGGESTION — `(published, suggested, draft)` — that an
    admin reviews, regardless of the `status` they sent.
    """
    # The entity's code is caller-supplied code that later runs.
    await require_run_custom_code(db, current_user, organization)
    ds_ids = [str(i) for i in (payload.data_source_ids or []) if i]
    can_publish = await _resolve_create_tier(db, current_user, organization, ds_ids)
    _validate_declared_params(payload)
    entity = await service.create_entity(
        db, payload, current_user, organization, creator_can_publish=can_publish,
    )
    return await _entity_schema(db, entity, current_user)


@router.post("/preview")
@requires_permission('create_reports')
async def preview_code(
    payload: EntityCodePreviewPayload,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """Run code against the chosen agents WITHOUT an entity row — the "try
    before save" step of the "New query" form. Same tiers as creating one:
    anyone who may at least suggest a query on these agents (access to every
    one of them) may preview it; execution always uses the CALLER's
    credentials, and nothing is persisted. Declared before the
    `/{entity_id}/...` routes on purpose."""
    ds_ids = [str(i) for i in (payload.data_source_ids or []) if i]
    await _resolve_create_tier(db, current_user, organization, ds_ids)
    # Executes caller-supplied code against the source — same trust boundary as
    # a builder-mode query run, so it takes the same permission.
    await require_run_custom_code(db, current_user, organization)
    if not (payload.code or "").strip():
        raise HTTPException(status_code=400, detail="Code is required")
    _validate_declared_params(payload)
    from app.ai.code_execution.query_params import ParamError
    try:
        return await service.preview_code(
            db, payload.code, ds_ids, organization, current_user=current_user,
            parameters=payload.parameters, params=payload.params,
        )
    except ParamError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/global", response_model=EntitySchema)
@requires_permission('create_entities', resource_scoped=True)
async def create_global_entity(
    payload: EntityCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """Create a new global entity (admin only) - Global Draft/Published: null, approved, draft/published"""
    await require_run_custom_code(db, current_user, organization)
    # The same check as the ordinary create: two parameters of one name were
    # stored here, and a run could not tell which value was meant.
    _validate_declared_params(payload)
    if payload.data_source_ids:
        await check_resource_permissions(
            db, str(current_user.id), str(organization.id),
            "data_source", payload.data_source_ids, "create_entities",
        )
    else:
        # Truly org-wide (no data source) → stays an org-level capability.
        await require_org_permission(
            db, str(current_user.id), str(organization.id), "create_entities",
        )
    entity = await service.create_entity(db, payload, current_user, organization)
    return await _entity_schema(db, entity, current_user)


# No org-level perm gate: entity visibility is derived from data_source
# access (public DSes are visible to every member). The service applies
# user-permission-based filtering internally.
@router.get("", response_model=List[EntityListSchema])
async def list_entities(
    q: Optional[str] = Query(None),
    type: Optional[str] = Query(None),
    owner_id: Optional[str] = Query(None),
    data_source_id: Optional[str] = Query(None, description="Filter by single agent ID (deprecated, use data_source_ids)"),
    data_source_ids: Optional[str] = Query(None, description="Comma-separated agent IDs to filter by"),
    skip: PageOffset = 0,
    limit: int = Query(100, ge=1, le=1000),
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """List entities filtered by user's data source access"""
    # Parse data_source_ids from comma-separated string
    parsed_data_source_ids = None
    if data_source_ids:
        parsed_data_source_ids = [ds_id.strip() for ds_id in data_source_ids.split(',') if ds_id.strip()]
    elif data_source_id:
        parsed_data_source_ids = [data_source_id]
    
    entities = await service.list_entities(
        db,
        organization,
        current_user,
        q=q,
        type=type,
        owner_id=owner_id,
        data_source_ids=parsed_data_source_ids,
        skip=skip,
        limit=limit,
    )
    return [EntityListSchema.model_validate(e) for e in entities]


# Declared BEFORE /{entity_id} so "deleted" is not swallowed as an entity id.
@router.get("/deleted", response_model=List[EntityListSchema])
async def list_deleted_entities(
    limit: int = Query(100, ge=1, le=500),
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """Deleted saved queries the caller may restore: their own, or every one
    for an org `manage_entities` holder. Deletion is soft; see restore."""
    entities = await service.list_deleted_entities(db, organization, current_user, limit=limit)
    return [EntityListSchema.model_validate(e) for e in entities]


@router.post("/{entity_id}/restore", response_model=EntitySchema)
async def restore_entity(
    entity_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """Undo a deletion. Its owner may; so may who could delete it: an org
    `manage_entities` holder, or `create_entities` on every agent it is still
    attached to. Anyone else gets the same 404 as for a missing id."""
    entity = await service.get_deleted_entity(db, entity_id, organization)
    if entity is None:
        raise AppError.not_found(ErrorCode.ENTITY_NOT_FOUND, "Entity not found")
    allowed = str(entity.owner_id) == str(current_user.id)
    if not allowed:
        from app.core.permission_resolver import resolve_permissions
        rights = await resolve_permissions(db, str(current_user.id), str(organization.id))
        ds_ids = [str(ds.id) for ds in (entity.data_sources or [])]
        allowed = rights.has_org_permission("manage_entities") or (
            bool(ds_ids) and await _holds_create_entities(db, current_user, organization, ds_ids))
    if not allowed:
        raise AppError.not_found(ErrorCode.ENTITY_NOT_FOUND, "Entity not found")
    restored = await service.restore_entity(db, entity, organization, current_user)
    return await _stored_entity_schema(db, restored, current_user)


# Declared BEFORE /{entity_id} so "counts" is not swallowed as an entity id.
@router.get("/counts")
async def get_entity_counts(
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """Per-agent badge counts for the /agents tree — one cheap grouped query,
    no rows. Same visibility rules as the list, so the badge matches what a
    lazy per-agent fetch returns."""
    return await service.get_entity_counts(db, organization, current_user)


@router.get("/{entity_id}", response_model=EntitySchema)
async def get_entity(
    entity_id: str,
    response: Response,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    response.headers["Cache-Control"] = "private, no-store"
    entity = await service.get_entity(db, entity_id, organization, current_user)
    if not entity:
        raise AppError.not_found(ErrorCode.ENTITY_NOT_FOUND, "Entity not found or access denied")
    return await _readable_entity_schema(db, entity, organization, current_user)


@router.get("/{entity_id}/dashboards")
async def get_entity_dashboards(
    entity_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """The published dashboards that read this saved query, for the warning
    shown before it is edited, unpublished, sent for approval, rejected or
    deleted. Names only of dashboards the caller may open; a count for the
    rest. Never blocks anything."""
    from app.services.entity_dependencies import dashboards_reading, visible_to

    entity = await service.get_entity(db, entity_id, organization, current_user)
    if not entity:
        raise AppError.not_found(ErrorCode.ENTITY_NOT_FOUND, "Entity not found or access denied")
    return await visible_to(db, await dashboards_reading(db, str(organization.id), entity_id), current_user)


async def _stored_entity_schema(db, entity, current_user):
    """The entity with its stored rows, or none where the viewer-data policy
    withholds them from `current_user`. Runs nothing."""
    from app.services.viewer_data_policy import entity_data_withheld
    schema = await _entity_schema(db, entity, current_user)
    # The materialized snapshot of an entity that reads a
    # credential-differentiated source (user_required / RLS) is one identity's
    # row slice and must not be served to other readers.
    if not entity.protected_read and await entity_data_withheld(db, entity, current_user):
        schema.data = {}
        schema.snapshot_withheld = True
    return schema


async def _readable_entity_schema(db, entity, organization, current_user):
    """The entity as GET /entities/{id} serves it to `current_user`."""
    schema = await _stored_entity_schema(db, entity, current_user)
    if entity.protected_read:
        from app.ai.code_execution.query_params import missing_required_inputs
        from app.schemas.param_schema import parse_param_specs
        from app.services.dashboard_runs import needs_input_frame
        missing = missing_required_inputs(parse_param_specs(entity.parameters), {})
        schema.data = (needs_input_frame(None, missing) if missing else
                       await service.resolve_entity_data_for_user(db, entity, organization, current_user) or {})
        schema.snapshot_withheld = False
    return schema


@router.put("/{entity_id}", response_model=EntitySchema)
@requires_permission(['manage_entities', 'create_entities'], model=Entity, resource_scoped=True)
async def update_entity(
    entity_id: str,
    body: EntityUpdateBody,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """Update an entity. Org `manage_entities` admins bypass; per-DS
    `create_entities` holders (agent owners via `manage`) may edit entities on
    their agents; the entity's own owner may edit it while it is not globally
    approved (decorator owner allowance) provided they still have access to
    its data sources."""
    existing = await service.get_entity(db, entity_id, organization, current_user)
    if not existing:
        raise AppError.not_found(ErrorCode.ENTITY_NOT_FOUND, "Entity not found")
    payload = checked_update(EntityUpdate, body.model_dump(exclude_unset=True), existing)
    if _sends_new_code(payload.code, existing.code):
        await require_run_custom_code(db, current_user, organization)
    resource_authorized = await _authorize_entity_edit(
        db, existing, payload.data_source_ids, current_user, organization)
    _validate_declared_params(payload)
    if payload.parameters and existing.parameters and _same_params(payload.parameters, existing.parameters):
        # Written another way, but the same: keep what is stored, or its rows
        # would count as those of another definition.
        payload.parameters = existing.parameters
    # Leaving "published": the dashboards that read it stop finding it. Found
    # before the change (once unpublished, refs no longer resolve to it).
    from app.services.entity_dependencies import UNAVAILABLE, dashboards_reading, tell_owners
    leaving = existing.status == "published" and payload.status is not None and payload.status != "published"
    readers = await dashboards_reading(db, str(organization.id), entity_id) if leaving else []
    entity = await service.update_entity(
        db, entity_id, payload, organization, current_user,
        resource_authorized=resource_authorized,
    )
    if not entity:
        raise AppError.not_found(ErrorCode.ENTITY_NOT_FOUND, "Entity not found")
    if readers and entity.status != "published":
        await tell_owners(db, str(organization.id), entity, readers, kind=UNAVAILABLE, reason="unpublished",
                          actor_id=str(current_user.id))
    return await _stored_entity_schema(db, entity, current_user)


@router.delete("/{entity_id}")
@requires_permission(['manage_entities', 'create_entities'], model=Entity, resource_scoped=True)
async def delete_entity(
    entity_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    existing = await service.get_entity(db, entity_id, organization, current_user)
    if not existing:
        raise AppError.not_found(ErrorCode.ENTITY_NOT_FOUND, "Entity not found")
    is_owner_unapproved = (
        str(existing.owner_id) == str(current_user.id)
        and existing.global_status != 'approved'
    )
    existing_ds_ids = [str(ds.id) for ds in (existing.data_sources or [])]
    if existing_ds_ids and not is_owner_unapproved:
        await check_resource_permissions(
            db, str(current_user.id), str(organization.id),
            "data_source", existing_ds_ids, "create_entities",
        )
    ok = await service.delete_entity(db, entity_id, organization)
    if not ok:
        raise AppError.not_found(ErrorCode.ENTITY_NOT_FOUND, "Entity not found")
    return {"message": "Entity deleted successfully"}


@router.get("/from_step/{step_id}/data_sources")
@requires_permission('create_reports')
async def suggested_data_sources_for_step(
    step_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """The agents a query saved from this step links to when the save names
    none: the agents its code queries, else the conversation's agents, else
    the agents @-mentioned in it (`step_report_data_source_ids`).

    The Save Query dialog starts from this list, so it shows the agents the
    save will link. It used to start from the conversation's agents: empty in
    an Auto conversation (yet the save linked the queried agent), and every
    attached agent in a conversation with several, which the save then sent
    back as an explicit choice and linked them all."""
    await _require_step_report_view(db, step_id, current_user, organization)
    return {"data_source_ids": await service.step_report_data_source_ids(db, step_id, organization)}


@router.get("/from_step/{step_id}/overwrite_targets", response_model=EntityOverwriteTargets)
@requires_permission('create_reports')
async def overwrite_targets_for_step(
    step_id: str,
    q: Optional[str] = Query(None, max_length=200),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """The saved queries the caller may overwrite with this step - the Save
    Query dialog's "Update existing" picker - and the one to offer first
    (`suggested_entity_id`). Only queries the caller may edit are listed; the
    overwrite route checks again."""
    await _require_step_report_view(db, step_id, current_user, organization)
    try:
        found = await service.list_overwrite_targets(
            db, step_id, current_user, organization, q=q, limit=limit)
    except ValueError:
        # A step that cannot be saved has nothing to overwrite.
        return EntityOverwriteTargets()
    return EntityOverwriteTargets(
        targets=[EntityListSchema.model_validate(e) for e in found["targets"]],
        suggested_entity_id=found["suggested_entity_id"],
        suggested_reason=found["suggested_reason"],
    )


@router.put("/{entity_id}/from_step/{step_id}", response_model=EntitySchema)
@requires_permission(['manage_entities', 'create_entities'], model=Entity, resource_scoped=True)
async def overwrite_entity_from_step(
    entity_id: str,
    step_id: str,
    payload: EntityFromStepOverwrite,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """Overwrite an existing saved query with a successful step: the Save
    Query dialog's "Update existing".

    The caller must be allowed to EDIT the query, by the same rules as PUT
    (org `manage_entities`; per-agent `create_entities` on every attached
    agent; or its owner while it is not approved), and to read the step's
    report, as for saving a new query from it. The query keeps its id, slug,
    owner and status; its code, parameters and result become the step's."""
    existing = await service.get_entity(db, entity_id, organization, current_user)
    if not existing:
        raise AppError.not_found(ErrorCode.ENTITY_NOT_FOUND, "Entity not found")
    new_ds_ids = None
    if payload.data_source_ids is not None:
        new_ds_ids = [str(i) for i in payload.data_source_ids if i]
    resource_authorized = await _authorize_entity_edit(
        db, existing, new_ds_ids, current_user, organization)
    # The step's code and rows belong to its report (see create_entity_from_step).
    await _require_step_report_view(db, step_id, current_user, organization)
    try:
        entity = await service.overwrite_entity_from_step(
            db, entity_id, step_id, current_user, organization,
            type_override=payload.type,
            title_override=payload.title,
            description_override=payload.description,
            data_source_ids_override=new_ds_ids,
            resource_authorized=resource_authorized,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not entity:
        raise AppError.not_found(ErrorCode.ENTITY_NOT_FOUND, "Entity not found")
    return await _entity_schema(db, entity, current_user)


@router.post("/from_step/{step_id}", response_model=EntitySchema)
@requires_permission('create_reports')
async def create_entity_from_step(
    step_id: str,
    payload: EntityFromStepCreate,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """Create an entity from a successful step.

    Two tiers, mirroring the dual-status workflow:
    - SUGGEST (draft pending admin approval): any member who can ACCESS every
      data source the entity will attach — saving your own query for review
      is baseline product usage, not an admin capability.
    - PUBLISH directly: per-DS `create_entities` on every attached data source
      (agent owners via `manage`, org `manage_entities`, full admins).
    """
    # Resolve the target data sources up front so the permission check matches
    # exactly what the service will attach (payload override, else the step
    # report's data sources).
    target_ds_ids = [str(i) for i in (payload.data_source_ids or []) if i]
    if not target_ds_ids:
        target_ds_ids = await service.step_report_data_source_ids(db, step_id, organization)

    if target_ds_ids:
        can_publish = await _holds_create_entities(db, current_user, organization, target_ds_ids)
    else:
        # DS-less entity → org-wide: publishing stays an org-admin capability.
        from app.core.permission_resolver import resolve_permissions
        resolved = await resolve_permissions(db, str(current_user.id), str(organization.id))
        can_publish = resolved.has_org_permission("manage_entities")

    if payload.publish and not can_publish:
        raise HTTPException(
            status_code=403,
            detail="Publishing an entity needs 'create_entities' on every attached agent. "
                   "You can still save it as a suggestion for review.",
        )
    if not can_publish and target_ds_ids:
        await _require_ds_access(db, current_user, organization, target_ds_ids)

    # The step's code, SQL and saved rows belong to its report: cloning them
    # needs read access to that report (owner, full admin, or its visibility /
    # project admits the caller). Agent access alone is not enough — the rows
    # may come from the owner's personal credentials or identity-bound params.
    await _require_step_report_view(db, step_id, current_user, organization)

    try:
        entity = await service.create_entity_from_step(
            db,
            step_id,
            current_user,
            organization,
            type_override=payload.type,
            title_override=payload.title,
            slug_override=payload.slug,
            description_override=payload.description,
            publish=bool(payload.publish or False),
            # Pass the RESOLVED target set (payload override or report/mention
            # fallback) so the service attaches exactly what was checked.
            data_source_ids_override=(payload.data_source_ids or target_ds_ids or None),
            creator_can_publish=can_publish,
            live_settings=payload,
        )
        return await _entity_schema(db, entity, current_user)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.post("/{entity_id}/run", response_model=EntitySchema)
@requires_permission('view_reports', model=Entity)
async def run_entity(
    entity_id: str,
    response: Response,
    payload: EntityRunPayload,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """Run an entity. Execution always uses the CALLER's credentials.

    - With parameter VALUES (`params`): viewer-mode, the caller's own result;
      needs only read access (the entity visible + access to its agents).
    - Plain Run (no values, no definition fields): needs only read access.
      It rewrites the shared snapshot only for org admins / `manage_entities`
      holders / `manage` on every agent, or the owner of a not-yet-approved
      query (_may_write_shared_snapshot), and
      only when the snapshot-identity guard allows it; anyone else gets their
      own result with the defaults. The response's `run_scope` says which.
    - With definition fields (code, title, view, ...): the editor's save-run,
      gated by _require_entity_run_access (create_entities holders, admins,
      or the owner), which writes the shared snapshot."""
    response.headers["Cache-Control"] = "private, no-store"
    existing = await service.get_entity(db, entity_id, organization, current_user)
    protected_viewer_run = bool(existing and existing.protected_read and not _run_edits_definition(payload))
    # A plain Run: no parameter values and no definition edits. It needs only
    # read access; it rewrites the shared snapshot only for those who manage
    # the query's agents (see _may_write_shared_snapshot) and is the caller's
    # own run with the defaults for everyone else.
    plain_run = not payload.params and not _run_edits_definition(payload)
    if payload.auto and not plain_run:
        raise HTTPException(status_code=400, detail="auto runs carry no parameter values or edits")
    personal = False
    if payload.params or protected_viewer_run:
        await _require_entity_view_access(db, entity_id, organization, current_user)
    elif plain_run:
        await _require_entity_view_access(db, entity_id, organization, current_user)
        personal = not await _may_write_shared_snapshot(db, existing, organization, current_user)
    else:
        await _require_entity_run_access(db, entity_id, organization, current_user, payload)
        # Running (and saving) code other than the stored code is custom code.
        existing = await service.get_entity(db, entity_id, organization, current_user)
        if _sends_new_code(payload.code, existing.code):
            await require_run_custom_code(db, current_user, organization)
    if payload.auto and existing is None:
        raise AppError.not_found(ErrorCode.ENTITY_NOT_FOUND, "Entity not found")
    if payload.auto:
        # The query's page opened (app.services.entity_live): only a live
        # query runs, and only when the rows the caller would see are past
        # its max age. A personal run reuses the caller's own fresh result
        # (run_entity_for_user honours the max age).
        from app.services.entity_live import is_fresh, is_live, rows_outdated
        if not is_live(existing) or (
            not personal and not protected_viewer_run
            and not rows_outdated(existing) and is_fresh(existing, existing.last_refreshed_at)
        ):
            return await _readable_entity_schema(db, existing, organization, current_user)
    from app.ai.code_execution.query_params import ParamError
    try:
        entity = await service.run_entity_with_update(
            db, entity_id, payload, organization, current_user=current_user, personal=personal,
        )
        return await _entity_schema(db, entity, current_user, viewer_data=entity.data if entity.protected_read else None)
    except ParamError as e:
        # Bad parameter VALUES (unknown name, identity-locked, required
        # missing, wrong type) are a client error, not a missing entity.
        raise HTTPException(status_code=400, detail=str(e))
    except ValueError as e:
        # A builder run reports a failed execution as ValueError, caused by
        # the original error, which keeps its own status: a refusal its
        # refusal status, a typed error (query timeout 408, swallowed query
        # failure 422, ...) the one its handler gives. Any other failure of
        # the code or its queries is a 422 with its reason. For a warehouse
        # client's SQLAlchemy error the reason is the driver's own text,
        # without the [SQL: ...] and [parameters: ...] SQLAlchemy appends;
        # the driver's text itself may quote the statement, which is the
        # builder's own query, shown only to them and never logged. (A failed
        # save of the result is not a ValueError: the service answers it
        # itself.)
        cause = e.__cause__
        refusal = _refusal_http_error(cause)
        if refusal is not None:
            raise refusal from e
        if isinstance(cause, AppError):
            raise cause
        if isinstance(cause, StatementError) and cause.orig is not None:
            raise HTTPException(status_code=422, detail=f"{type(cause).__name__}: {cause.orig}") from e
        raise HTTPException(status_code=422, detail=str(e)) from e
    except Exception as e:
        # A viewer run (params) answers a failure of the saved code's
        # execution itself (422 entity.run_failed, without the error's text):
        # that keeps the owner's code error, and the SQL and values it can
        # quote, out of another reader's answer and out of the log. A refusal
        # reaches here unchanged and gets its own status.
        refusal = _refusal_http_error(e)
        if refusal is not None:
            raise refusal from e
        raise


@router.post("/{entity_id}/preview")
@requires_permission(['manage_entities', 'create_entities'], model=Entity, resource_scoped=True)
async def preview_entity(
    entity_id: str,
    payload: EntityPreviewPayload,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """Preview (execute without persisting) — same access tier as run."""
    await _require_entity_run_access(db, entity_id, organization, current_user)
    # Caller-supplied code that differs from the stored code is custom code —
    # same trust boundary as /preview-code and builder-mode query runs, so it
    # takes the same permission. Previewing the stored code stays at the run tier.
    existing = await service.get_entity(db, entity_id, organization, current_user)
    if _previews_new_code(payload.code, existing.code):
        await require_run_custom_code(db, current_user, organization)
    _validate_declared_params(payload)
    from app.ai.code_execution.query_params import ParamError
    try:
        result = await service.preview_entity(db, entity_id, payload, organization, current_user=current_user)
        return result
    except ParamError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


# Suggestion workflow endpoints
@router.post("/{entity_id}/suggest", response_model=EntitySchema)
@requires_permission('create_reports')
async def suggest_entity(
    entity_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """User promotes their private entity to suggestion - Private Published -> Suggested"""
    # Sending a published saved query for approval takes it out of
    # "published" until it is approved: its dashboards are told.
    from app.services.entity_dependencies import UNAVAILABLE, dashboards_reading, tell_owners
    readers = await dashboards_reading(db, str(organization.id), entity_id)
    entity = await service.suggest_entity(db, entity_id, current_user, organization)
    if readers and entity is not None and entity.status != "published":
        await tell_owners(db, str(organization.id), entity, readers, kind=UNAVAILABLE, reason="suggested",
                          actor_id=str(current_user.id))
    return await _stored_entity_schema(db, entity, current_user)


@router.post("/{entity_id}/withdraw", response_model=EntitySchema)
@requires_permission('create_reports')
async def withdraw_suggestion(
    entity_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """User withdraws their suggestion back to private - Suggested -> Private Published"""
    entity = await service.withdraw_suggestion(db, entity_id, current_user, organization)
    return await _stored_entity_schema(db, entity, current_user)


@router.post("/{entity_id}/approve", response_model=EntitySchema)
@requires_permission('manage_entities')
async def approve_suggestion(
    entity_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """Admin approves suggestion, making it global - Suggested -> Global Published"""
    # Use update with status change to trigger approval
    entity = await service.update_entity(
        db, 
        entity_id, 
        EntityUpdate(status="published", is_admin_approval=True), 
        organization, 
        current_user
    )
    if not entity:
        raise AppError.not_found(ErrorCode.ENTITY_NOT_FOUND, "Entity not found")
    return await _stored_entity_schema(db, entity, current_user)


@router.post("/{entity_id}/reject", response_model=EntitySchema)
@requires_permission('manage_entities')
async def reject_suggestion(
    entity_id: str,
    db: AsyncSession = Depends(get_async_db),
    current_user: User = Depends(current_user),
    organization: Organization = Depends(get_current_organization),
):
    """Admin rejects suggestion, returning it to private - Suggested -> Private Archived"""
    # Use update with status change to trigger rejection
    entity = await service.update_entity(
        db, 
        entity_id, 
        EntityUpdate(status="archived", is_admin_approval=True), 
        organization, 
        current_user
    )
    if not entity:
        raise AppError.not_found(ErrorCode.ENTITY_NOT_FOUND, "Entity not found")
    return await _stored_entity_schema(db, entity, current_user)


