from app.errors import AppError, ErrorCode
import logging as _logging
from sqlalchemy import select
from sqlalchemy.orm import lazyload
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import HTTPException
from functools import wraps
from inspect import signature
from app.models.membership import Membership  # noqa: F401 - kept: without it this module, imported on its own, no longer loads models (membership)
from app.models.instruction import Instruction
from app.settings.config import settings
from app.core.permission_resolver import resolve_permissions, principal_belongs_to_org, FULL_ADMIN

_perm_logger = _logging.getLogger(__name__)


async def _audit_access_denied(db, user, organization, permission: str, endpoint: str,
                               reason: str = "missing_permission", resource_type=None, resource_id=None) -> None:
    """Fire-and-forget audit log for permission denials.

    Source context (ip, user agent, request id, session id) comes from the
    ambient audit context the HTTP middleware bound. The attempted resource
    is named when the route identifies one; whether it exists is not
    revealed to the client and is not inferred here.
    """
    try:
        from app.ee.audit.service import audit_service
        perm = permission if isinstance(permission, str) else ",".join(str(p) for p in (permission or ()))
        await audit_service.log(
            db=db,
            organization_id=str(organization.id) if organization else None,
            action="access.denied",
            user_id=str(user.id) if user else None,
            resource_type=resource_type or "permission",
            resource_id=str(resource_id) if resource_id else None,
            details={"permission": perm, "endpoint": endpoint, "reason": reason,
                     "resource_type": resource_type, "resource_id": str(resource_id) if resource_id else None},
            outcome="denied",
            failure_reason=reason,
            actor=user,
            service_account=bool(getattr(user, "is_service_account", False)),
        )
    except Exception:
        _perm_logger.debug("_audit_access_denied failed", exc_info=True)


def _is_view_only_permission(permission) -> bool:
    """True when every required permission is read-only (view_*).

    Gates the full-admin ownership bypass: admins may SEE any object in
    their org, but mutating permissions (update/delete/publish) keep the
    owner-only gate even for admins.
    """
    perms = permission if isinstance(permission, (list, tuple, set)) else (permission,)
    return bool(perms) and all(str(p).startswith("view_") for p in perms)


def requires_permission(permission, model=None, owner_only=False, allow_public=False, resource_scoped=False, folder_scoped=False, reads_conversation=False, on_deleted_report=False):
    """
    Enhanced decorator that checks:
    1. User has sufficient role-based permission
    2. User belongs to the organization
    3. If model is provided, checks if object belongs to organization
    4. If owner_only=True, checks if user is the owner of the object
    5. If allow_public=True, allows access to published reports even for non-owners
    6. If resource_scoped=True, skips denial when user lacks org-level permission —
       the route body must call check_resource_permissions() to enforce per-resource access
    7. If reads_conversation=True, the route only shows a conversation (it changes
       nothing), under a permission that also covers changes. Its author may then
       always read it, as on a view_reports route
    8. A deleted (archived) report takes no writes: with model=Report, a permission
       that covers changes is refused (409) once the caller passed every check
       above. on_deleted_report=True lets a route through: one that reads, stops
       or narrows something, or checks for itself

    Usage:
    @requires_permission("delete_reports", model=Report, owner_only=True)  # Only owner can delete
    @requires_permission("view_reports", model=Report, owner_only=True, allow_public=True)  # Owner or public
    @requires_permission("manage_instructions", resource_scoped=True)  # Defers to check_resource_permissions in route
    """
    def decorator(func):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            # Extract arguments
            sig = signature(func)
            bound_args = sig.bind(*args, **kwargs)
            bound_args.apply_defaults()
            all_args = bound_args.arguments

            user = all_args.get('current_user')

            if not user.is_verified and settings.bow_config.features.verify_emails:
                raise HTTPException(status_code=403, detail="User is not verified")

            organization = all_args.get('organization')
            db = all_args.get('db')
            report_id = all_args.get('report_id')  # For routes with object_id parameter
            completion_id = all_args.get('completion_id')  # For routes with object_id parameter
            data_source_id = all_args.get('data_source_id')  # For routes with object_id parameter
            widget_id = all_args.get('widget_id')  # For routes with object_id parameter
            memory_id = all_args.get('memory_id')  # For routes with object_id parameter
            instruction_id = all_args.get('instruction_id')
            query_id = all_args.get('query_id')  # For routes with object_id parameter
            artifact_id = all_args.get('artifact_id')  # For routes with object_id parameter
            entity_id = all_args.get('entity_id')  # For routes with object_id parameter
            platform_id = all_args.get('platform_id')  # ExternalPlatform routes

            object_id = report_id or completion_id or data_source_id or widget_id or memory_id or instruction_id or query_id or artifact_id or entity_id or platform_id
        

            if not all([user, organization, db]):
                raise HTTPException(status_code=400, detail="Missing required parameters")

            # Check that the principal belongs to the organization. Humans bind
            # via a Membership; service accounts bind via a ServiceAccount row.
            if not await principal_belongs_to_org(db, user, organization.id):
                await _audit_access_denied(db, user, organization, permission, func.__name__, "not_a_member",
                                           getattr(model, "__tablename__", None) if model else None, object_id)
                raise HTTPException(status_code=403, detail="User is not a member of this organization")

            from app.services.bow_source_access import guard_route
            try:
                await guard_route(db, user, kwargs, organization, permission,
                                  reads_conversation=reads_conversation)
            except HTTPException as exc:
                if exc.status_code == 404:
                    await _audit_access_denied(db, user, organization, permission, func.__name__, "source_access",
                                               getattr(model, "__tablename__", None) if model else None, object_id)
                raise

            # If model is provided and object_id exists and is not None and is a valid UUID-like string, verify object belongs to organization
            obj = None
            if model and object_id is not None:
                # lazyload("*"): the checks below read scalar columns only
                # (user_id, artifact_visibility, status). Models like Report
                # declare lazy="selectin" on every relationship, which would
                # hydrate the entire object graph (every step version's data
                # JSON, all artifacts, the chat history) on EVERY decorated
                # request just to run this permission check.
                stmt = select(model).options(lazyload("*")).where(
                    model.id == object_id,
                    model.organization_id == organization.id
                )
                result = await db.execute(stmt)
                obj = result.scalar_one_or_none()
                
                if not obj:
                    raise HTTPException(status_code=404, detail="Object not found or access denied")
                
                # Check ownership if required
                if owner_only:
                    # Check if object has user_id field (for ownership)
                    if hasattr(obj, 'user_id'):
                        # Objects without their own visibility that hang off a
                        # report (e.g. Artifact) inherit the parent report's
                        # visibility, and the report's owner counts as their
                        # owner. Load the parent org-scoped so a cross-org id
                        # can never resolve a visibility source.
                        vis_obj = obj
                        if not hasattr(obj, 'artifact_visibility') and hasattr(obj, 'report_id'):
                            from app.models.report import Report
                            vis_result = await db.execute(
                                select(Report).options(lazyload("*")).where(
                                    Report.id == obj.report_id,
                                    Report.organization_id == organization.id,
                                )
                            )
                            vis_obj = vis_result.scalar_one_or_none()

                        is_owner = obj.user_id == user.id or (
                            vis_obj is not None and vis_obj is not obj and vis_obj.user_id == user.id
                        )

                        # Full admins may VIEW any object in their org. The
                        # bypass only applies to read-only (view_*) permissions:
                        # mutations stay owner-only, for admins too.
                        admin_view = False
                        if not is_owner and _is_view_only_permission(permission):
                            resolved_admin = await resolve_permissions(db, str(user.id), str(organization.id))
                            admin_view = FULL_ADMIN in resolved_admin.org_permissions
                            if admin_view:
                                # Not for a report that used someone else's
                                # private connection (a personal mailbox, chat
                                # or drive): see app/services/private_content.py.
                                from app.services import private_content
                                _report_id = obj.id if type(obj).__name__ == 'Report' else getattr(obj, 'report_id', None)
                                if _report_id and await private_content.admin_read_blocked(db, _report_id, user):
                                    admin_view = False

                        # Project collaborators may VIEW any report in a project
                        # they can see (a project is a sharing boundary). Same
                        # read-only scope as the admin bypass: view_* permissions
                        # only — mutations stay owner-only.
                        project_view = False
                        if (not is_owner and not admin_view
                                and _is_view_only_permission(permission)):
                            _proj_src = vis_obj if vis_obj is not None else obj
                            _pid = getattr(_proj_src, 'project_id', None)
                            if _pid:
                                from app.models.project import Project
                                from app.services.project_service import project_service
                                _prow = await db.execute(
                                    select(Project).options(lazyload("*")).where(
                                        Project.id == _pid,
                                        Project.organization_id == organization.id,
                                    )
                                )
                                _pobj = _prow.scalar_one_or_none()
                                if _pobj is not None:
                                    project_view = await project_service.user_can_view_project(db, user, _pobj)

                        # If allow_public, check visibility-based access
                        if admin_view or project_view:
                            pass  # Org admin / project collaborator viewing: skip the ownership gate
                        elif allow_public and vis_obj is not None and hasattr(vis_obj, 'artifact_visibility'):
                            vis = getattr(vis_obj, 'artifact_visibility', 'none') or 'none'
                            if vis != 'none':
                                # Phase 9: a dashboard took over the link; its own
                                # sharing decides, on /d.
                                from app.services.dashboard_legacy import is_link_taken_over
                                if await is_link_taken_over(db, vis_obj.id):
                                    vis = 'none'
                            if vis in ('public', 'internal'):
                                pass  # Allow org members to access
                            elif vis == 'shared':
                                # Check if user is in the report's share list
                                from app.models.report_share import ReportShare
                                share_stmt = select(ReportShare).where(
                                    ReportShare.report_id == vis_obj.id,
                                    ReportShare.user_id == user.id,
                                    ReportShare.share_type == 'artifact',
                                    ReportShare.deleted_at.is_(None),
                                )
                                share_result = await db.execute(share_stmt)
                                if not share_result.scalar_one_or_none() and not is_owner:
                                    await _audit_access_denied(db, user, organization, permission, func.__name__, "not_owner", model.__tablename__, object_id)
                                    raise HTTPException(status_code=403, detail="Only the owner can perform this action")
                            elif not is_owner:
                                await _audit_access_denied(db, user, organization, permission, func.__name__, "not_owner", model.__tablename__, object_id)
                                raise HTTPException(status_code=403, detail="Only the owner can perform this action")
                        elif allow_public and hasattr(obj, 'status') and obj.status == 'published':
                            pass  # Legacy fallback for non-report models
                        elif not is_owner:
                            await _audit_access_denied(db, user, organization, permission, func.__name__, "not_owner", model.__tablename__, object_id)
                            raise HTTPException(status_code=403, detail="Only the owner can perform this action")
                    else:
                        raise HTTPException(status_code=500, detail="Object does not support ownership checks")

            from app.services.connected_application_service import agent_ceiling
            if permission == "manage_settings" and await agent_ceiling(db, str(organization.id)) is not None:
                raise AppError.forbidden(ErrorCode.APPLICATION_MANAGEMENT_FORBIDDEN, "Manage applications directly in BOW")

            # Check role-based permission via RBAC resolver
            # `permission` may be a single string or a list/tuple (ANY-of semantics)
            resolved = await resolve_permissions(db, str(user.id), str(organization.id))

            # Publish this request's code-visibility decision for the sync
            # serializers (see app/core/code_visibility.py). Every RBAC-gated
            # route passes through here, so step payloads, tool results and
            # stream events are all covered without a per-call-site check.
            from app.core.code_visibility import set_code_visibility, can_view_code
            set_code_visibility(can_view_code(resolved))

            if isinstance(permission, (list, tuple, set)):
                has_role_permission = any(resolved.has_org_permission(p) for p in permission)
            else:
                has_role_permission = resolved.has_org_permission(permission)
            if not has_role_permission:
                # Special owner allowance: Entity owner may act on their own
                # entity while it is not globally approved (private drafts and
                # pending suggestions). Mirrors the Instruction allowance below.
                # Approved (catalog) entities stay admin/manager territory.
                if obj is not None and type(obj).__name__ == 'Entity':
                    if (str(getattr(obj, 'owner_id', '')) == str(user.id)
                            and getattr(obj, 'global_status', None) != 'approved'):
                        return await func(*args, **kwargs)
                # Special owner allowance: Instruction owner may modify/delete when not published
                if isinstance(obj, Instruction):
                    is_owner = obj and getattr(obj, 'user_id', None) == user.id
                    not_approved = obj and getattr(obj, 'global_status', None) != 'approved'
                    is_ai_orphan = (getattr(obj, 'user_id', None) is None) and (getattr(obj, 'ai_source', None) is not None)
                    if not_approved and (is_owner or is_ai_orphan):
                        # allow without role permission
                        return await func(*args, **kwargs)
                # resource_scoped: the user lacks org-level permission, but may
                # hold a per-resource grant. Verify they have the permission on
                # at least one resource before deferring the specific-resource
                # check to the route body. This blocks users who have zero
                # grants from creating resources with empty data_source_ids.
                if folder_scoped and resolved.has_any_resource_permission(permission, "folder"):
                    return await func(*args, **kwargs)
                if resource_scoped:
                    # ANY-of, matching the org check above. A route may name an
                    # org-level permission and its per-resource counterpart
                    # together (they are distinct strings — e.g. org
                    # `create_data_source` vs per-connection `create_data_sources`);
                    # holding either must get past the door. Taking only the
                    # first entry made this depend on declaration order, and on
                    # set iteration order when a set was passed.
                    perms_to_check = ([permission] if isinstance(permission, str)
                                      else list(permission))
                    # Honour grant implications (e.g. a `manage` grant implies
                    # manage_instructions) so an agent manager passes this
                    # pre-filter; the specific resource_id is still enforced in
                    # the route body via check_resource_permissions.
                    if any(resolved.has_any_resource_permission(p, "data_source" if p in ("manage_instructions", "manage_evals") else None)
                           for p in perms_to_check):
                        return await func(*args, **kwargs)
                await _audit_access_denied(db, user, organization, permission, func.__name__, "missing_permission",
                                           getattr(model, "__tablename__", None) if model else None, object_id)
                _perm = permission if isinstance(permission, str) else "/".join(permission)
                raise HTTPException(
                    status_code=403,
                    detail=(
                        f"Permission denied: this action needs '{_perm}'"
                        + (" (org-level, or granted on at least one agent)" if resource_scoped else "")
                        + ". Ask an admin for access."
                    ),
                )

            if (type(obj).__name__ == 'Report' and not on_deleted_report and not reads_conversation
                    and permission != 'delete_reports' and not _is_view_only_permission(permission)):
                from app.services.report_lifecycle import assert_live
                assert_live(obj)

            return await func(*args, **kwargs)
        # Expose the required permission for introspection (tests, tooling).
        wrapper._required_permission = permission
        return wrapper
    return decorator



# Map resource_type to the route parameter name holding the resource ID.
# Extend when new resource types land (post-MVP: connection, report).
_RESOURCE_PARAM_MAP = {
    "data_source": "data_source_id",
    "connection": "connection_id",
    "harness": "harness_id",
}


def _resource_model(resource_type: str):
    """ORM model for a resource type whose rows carry `organization_id`."""
    if resource_type == "data_source":
        from app.models.data_source import DataSource
        return DataSource
    if resource_type == "connection":
        from app.models.connection import Connection
        return Connection
    if resource_type == "folder":
        from app.models.folder import Folder
        return Folder
    if resource_type == "harness":
        from app.models.harness import Harness
        return Harness
    return None


async def _has_foreign_resource(db, org_id: str, resource_type: str, resource_ids) -> bool:
    """True when any of `resource_ids` names a row of another organization.

    Role and org-level permissions are granted inside one organization, so
    they never extend to another organization's resources — this runs before
    every allow tier. Ids with no row at all are left to the caller (history
    snapshots legitimately reference rows that were since deleted).
    """
    model = _resource_model(resource_type)
    ids = [str(r) for r in (resource_ids or []) if r]
    if model is None or not ids:
        return False
    row = await db.execute(
        select(model.id).where(
            model.id.in_(ids),
            model.organization_id != str(org_id),
        ).limit(1)
    )
    return row.first() is not None


def requires_resource_permission(resource_type: str, permission: str):
    """
    Decorator for resource-level permission checks.

    MVP logic (two-tier OR, mirrors check_resource_permissions):
    1. full_admin_access wildcard → allow
    2. Org-level `permission` held → allow (blanket)
    3. Per-resource grant for (resource_type, resource_id, permission) → allow
    4. Otherwise → 403

    Resource ID is pulled from the route path parameter named in _RESOURCE_PARAM_MAP.
    If the resource_type has no mapping, raises at decoration time.

    Usage:
        @requires_resource_permission("data_source", "view")
        @requires_resource_permission("data_source", "manage")
    """
    if resource_type not in _RESOURCE_PARAM_MAP:
        raise ValueError(
            f"requires_resource_permission: unknown resource_type {resource_type!r}. "
            f"Add it to _RESOURCE_PARAM_MAP."
        )

    def decorator(func):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            sig = signature(func)
            bound_args = sig.bind(*args, **kwargs)
            bound_args.apply_defaults()
            all_args = bound_args.arguments

            user = all_args.get('current_user')
            organization = all_args.get('organization')
            db = all_args.get('db')

            if not all([user, organization, db]):
                raise HTTPException(status_code=400, detail="Missing required parameters")

            if not user.is_verified and settings.bow_config.features.verify_emails:
                raise HTTPException(status_code=403, detail="User is not verified")

            # Org membership check (Membership for humans, ServiceAccount for SAs)
            if not await principal_belongs_to_org(db, user, organization.id):
                await _audit_access_denied(db, user, organization, permission, func.__name__, "not_a_member",
                                           resource_type, all_args.get(_RESOURCE_PARAM_MAP[resource_type]))
                raise HTTPException(status_code=403, detail="User is not a member of this organization")

            _route_resource_id = all_args.get(_RESOURCE_PARAM_MAP[resource_type])
            if await _has_foreign_resource(db, organization.id, resource_type, [_route_resource_id]):
                await _audit_access_denied(db, user, organization, permission, func.__name__,
                                           "resource_not_in_organization", resource_type, _route_resource_id)
                raise HTTPException(status_code=404, detail="Resource not found")

            if resource_type == "data_source":
                from app.services.connected_application_service import agent_ceiling
                ceiling = await agent_ceiling(db, str(organization.id))
                if ceiling is not None and str(all_args.get(_RESOURCE_PARAM_MAP[resource_type])) not in ceiling:
                    raise AppError.forbidden(ErrorCode.APPLICATION_AGENT_FORBIDDEN, "Application has no access to this agent")

            resolved = await resolve_permissions(db, str(user.id), str(organization.id))

            # Tier 1: full_admin_access wildcard
            if FULL_ADMIN in resolved.org_permissions:
                return await func(*args, **kwargs)

            # Tier 2: org-level permission grants blanket access
            if resolved.has_org_permission(permission):
                return await func(*args, **kwargs)

            # Tier 3: per-resource grant
            param_name = _RESOURCE_PARAM_MAP[resource_type]
            resource_id = all_args.get(param_name)
            if not resource_id:
                await _audit_access_denied(db, user, organization, permission, func.__name__, "missing_resource_id", resource_type, None)
                raise HTTPException(
                    status_code=400,
                    detail=f"Missing {param_name} in route for resource permission check",
                )

            if resolved.has_resource_permission(resource_type, str(resource_id), permission):
                return await func(*args, **kwargs)

            # Tier 4: public data sources are readable by any org member
            if resource_type == "data_source" and permission in ("view", "view_schema"):
                from app.models.data_source import DataSource
                ds_row = await db.execute(
                    select(DataSource).where(DataSource.id == str(resource_id))
                )
                ds_obj = ds_row.scalar_one_or_none()
                if ds_obj is not None and getattr(ds_obj, "is_public", False) and str(ds_obj.organization_id) == str(organization.id):
                    return await func(*args, **kwargs)

            await _audit_access_denied(db, user, organization, permission, func.__name__, "missing_permission", resource_type, resource_id)
            raise HTTPException(status_code=403, detail="Access denied to this resource")

        return wrapper
    return decorator


async def check_resource_permissions(
    db: AsyncSession,
    user_id: str,
    org_id: str,
    resource_type: str,
    resource_ids: list[str],
    permission: str,
    *,
    name_resource: bool = True,
) -> None:
    """
    Imperative resource-permission check for cases where resource IDs come
    from the request body rather than route params.

    Three-tier OR logic (mirrors @requires_resource_permission):
    1. full_admin_access wildcard → allow
    2. Org-level `permission` held → allow on ALL resources (blanket)
    3. Per-resource grant must include `permission` for every resource_id

    Admin bypasses (e.g. `manage_instructions` ⇒ all `manage_instructions`)
    are handled inside `resolved.has_resource_permission` via the
    ORG_PERM_IMPLIES_RESOURCE map in permission_resolver.

    Raises HTTPException 403 if the user lacks the permission on ANY of
    the listed resources. Fails the whole batch on the first miss.

    ``name_resource=False`` keeps the 403 generic. Use it when the caller
    did not pick the ids (e.g. agents a build snapshot touches): naming them
    would disclose agents the caller cannot see.
    """
    if not resource_ids:
        return

    # Before any allow tier: an admin role or org-level permission is scoped
    # to `org_id` and never covers another organization's resources.
    if await _has_foreign_resource(db, org_id, resource_type, resource_ids):
        raise HTTPException(status_code=404, detail="Resource not found")

    if resource_type == "data_source":
        from app.services.connected_application_service import agent_ceiling
        ceiling = await agent_ceiling(db, org_id)
        if ceiling is not None and any(str(rid) not in ceiling for rid in resource_ids):
            raise AppError.forbidden(ErrorCode.APPLICATION_AGENT_FORBIDDEN, "Application has no access to this agent")

    resolved = await resolve_permissions(db, user_id, org_id)

    # Tier 1: full_admin_access wildcard
    if FULL_ADMIN in resolved.org_permissions:
        return

    # Tier 2: org-level permission grants blanket access
    if resolved.has_org_permission(permission):
        return

    # Tier 3: per-resource grant check (admin implications handled in resolver)
    for rid in resource_ids:
        if not resolved.has_resource_permission(resource_type, str(rid), permission):
            if not name_resource:
                raise HTTPException(status_code=403, detail="Access denied to this resource")
            # Name the resource: "Access denied to data_source 3f2c…" tells the
            # user nothing actionable. Best-effort — a lookup failure falls
            # back to the id rather than masking the 403.
            label = str(rid)
            if resource_type == "data_source":
                try:
                    from app.models.data_source import DataSource
                    ds = await db.get(DataSource, str(rid))
                    if ds is not None and getattr(ds, "name", None):
                        label = f'agent "{ds.name}"'
                except Exception:
                    pass
            raise HTTPException(
                status_code=403,
                detail=(
                    f"No access to {label}: this action needs '{permission}' on it. "
                    "Remove it from the selection or ask an admin for access."
                ),
            )


async def require_org_permission(
    db: AsyncSession,
    user_id: str,
    org_id: str,
    permission: str,
) -> None:
    """Raise 403 unless the user holds `permission` at the org level.

    `full_admin_access` bypasses. Used for org-wide actions that have no
    per-resource scope — e.g. creating a *global* (data-source-less)
    instruction or entity, which must stay an org-admin capability even
    though the per-resource (`resource_scoped`) routes that share the same
    handler let agent managers act on their own data sources.
    """
    resolved = await resolve_permissions(db, user_id, org_id)
    if not resolved.has_org_permission(permission):
        raise HTTPException(
            status_code=403,
            detail=f"Org-level '{permission}' required",
        )
