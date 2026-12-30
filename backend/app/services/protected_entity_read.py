"""Server-owned bindings for saved entity definitions. Never persist a viewer result."""
import hashlib
import json

from app.ai.code_execution.query_params import ParamError
from app.data_sources.fabric_company_rls import saved_read


class ProtectedReadUnavailable(ParamError):
    """A verified source could not return a result for this reader."""


async def resolve_read(db, sources, user, code, *, pinned=None, parameter_names=(), declarations=None):
    from app.services.data_source_service import DataSourceService
    from app.core.permission_resolver import user_can_access_data_source

    message = "This saved query requires a verified live source and a supported query definition."
    if not user or not sources:
        raise ParamError(message)
    definition = json.dumps([code, declarations or []], sort_keys=True, separators=(",", ":"))
    fingerprint = hashlib.sha256(definition.encode()).hexdigest()
    if pinned is not None and pinned.get("definition") != fingerprint:
        raise ParamError(message)
    clients = {}
    for source in sources:
        if pinned is not None and str(source.id) != pinned.get("data_source_id"):
            continue
        if not await user_can_access_data_source(db, str(user.id), str(source.organization_id), source):
            raise ParamError(message)
        built = await DataSourceService().construct_clients(
            db, source, current_user=user, row_filter_user=user, connection_errors=[])
        if clients.keys() & built.keys():
            raise ParamError(message)
        clients.update(built)
    try:
        client, sql = saved_read(code, clients, connection_id=pinned["connection_id"] if pinned else None,
                                 parameter_names=parameter_names)
        binding = {"definition": fingerprint, "connection_id": client._bow_connection_id,
                   "data_source_id": client._bow_data_source_id}
        if not all(binding.values()) or (pinned is not None and binding != pinned):
            raise ValueError(message)
    except (AttributeError, KeyError, ValueError):
        raise ParamError(message) from None
    return client, sql, binding


async def initialize(db, entity, sources, user):
    from app.services.viewer_data_policy import entity_has_company_policy

    if not await entity_has_company_policy(db, entity):
        return
    entity.data = {}
    entity.original_data_model = {}
    entity.view = None
    entity.applied_params = None
    entity.protected_read = None
    if not entity.code or not sources:
        return
    try:
        _, _, entity.protected_read = await resolve_read(
            db, sources, user, entity.code,
            parameter_names=[p["name"] for p in entity.parameters or []], declarations=entity.parameters,
        )
    except ParamError:
        # Unverified and legacy definitions are still withheld.
        return


async def verify_first(db, entity, user) -> bool:
    """Verify a saved query that was stored but never got to it: a cloned
    agent's copy whose first run was lost. Only as its owner, whose definition
    it is, and only one that never ran (an older definition stays withheld
    until it is edited). True when it is verified now; the caller commits."""
    from app.services.entity_live import never_ran

    if entity.protected_read or user is None or str(entity.owner_id) != str(user.id) or not never_ran(entity):
        return False
    await initialize(db, entity, list(entity.data_sources), user)
    await db.flush()
    return bool(entity.protected_read)


async def read(db, entity, user, resolved=None):
    from app.data_sources.query_tag import query_tag_defaults

    if not entity.protected_read:
        raise ParamError("This saved query has no verified viewer execution.")
    client, sql, _ = await resolve_read(
        db, entity.data_sources, user, entity.code, pinned=entity.protected_read,
        parameter_names=resolved or {}, declarations=entity.parameters,
    )
    with query_tag_defaults(source="entity_viewer_run", entity_id=str(entity.id),
                            org_id=str(entity.organization_id), user_id=str(user.id)):
        return await execute_read(client, sql, resolved)


async def execute_read(client, sql, values=None):
    from copy import copy
    from app.ai.code_execution.code_execution import StreamingCodeExecutor

    if values:
        # This private client copy is scoped to this single viewer execution.
        client = copy(client)
        client._protected_query_values = dict(values)
    executor = StreamingCodeExecutor()
    # Use the normal executor for concurrency, history and submitted SQL capture.
    code = f"def generate_df(ds_clients, excel_files):\n    return ds_clients['source'].execute_query({sql!r})"
    try:
        frame, _, _ = await executor.execute_code_async(code=code, ds_clients={"source": client}, excel_files=[])
    except Exception:
        # Driver diagnostics may contain private relation names or parameter values.
        raise ProtectedReadUnavailable("The protected query could not be run for this viewer.") from None
    return executor.format_df_for_widget(frame)


def public_parameter_specs(specs):
    return [{key: spec[key] for key in ("name", "type", "source", "required") if key in spec}
            for spec in specs or [] if isinstance(spec, dict)]


async def display_code(db, entity, user):
    """A protected object's consumer can run it without inspecting the author's code."""
    from fastapi import HTTPException
    from app.core.permissions_decorator import check_resource_permissions
    from app.core.permission_resolver import resolve_permissions
    from app.services.viewer_data_policy import entity_has_company_policy

    if not getattr(entity, "protected_read", None) and not await entity_has_company_policy(db, entity):
        return entity.code
    if not user:
        return ""
    org = str(entity.organization_id)
    permissions = await resolve_permissions(db, str(user.id), org)
    from app.core.code_visibility import can_view_code
    if not can_view_code(permissions):
        return ""
    if str(entity.owner_id) == str(user.id) or "manage_entities" in permissions.org_permissions:
        return entity.code
    ids = [str(item.id) for item in entity.data_sources or []]
    if ids:
        try:
            await check_resource_permissions(db, str(user.id), org, "data_source", ids, "create_entities")
            return entity.code
        except HTTPException:
            pass
    return ""
