"""Per-agent tool overlay endpoints.

The page at ``/agents/[id]/tools`` reads/writes overlay rows from this
router. The runtime tool loader (and the YAML apply path) read the same
overlay table — ``data_source_connection_tool`` — and fall back to the
``ConnectionTool`` defaults when no override exists.
"""

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload, selectinload

from app.core.auth import current_user
from app.core.permissions_decorator import requires_permission, requires_resource_permission
from app.ee.audit.service import audit_service
from app.errors import AppError, ErrorCode
from app.dependencies import get_async_db, get_current_organization
from app.models.connection import Connection
from app.models.connection_tool import ConnectionTool
from app.models.data_source import DataSource
from app.models.data_source_connection_tool import DataSourceConnectionTool
from app.models.organization import Organization
from app.models.user import User
from app.services.tool_policy_service import (
    ToolPolicyService,
    agent_admin_setting,
    at_least_as_strict,
    clamp_to_effect,
    is_policy_locked,
    policy_not_allowed_for,
    selectable_policies,
    strictness,
    VALID_TOOL_POLICIES,
    normalize_tool_policy,
)


router = APIRouter(tags=["data_source_tools"])


class AgentToolSchema(BaseModel):
    id: str  # connection_tool_id
    connection_id: str
    connection_name: str
    # Connection type (mcp | custom_api) so the UI can render transport-
    # specific details (HTTP method/path chips for custom_api tools).
    connection_type: Optional[str] = None
    name: str
    description: Optional[str] = None
    # The tool's declared parameter schema — drives the expanded
    # "Parameters" view on the tools page.
    input_schema: Optional[dict] = None
    # Provider extras (custom_api: {"method": "GET", "path": "/orders/{id}"}).
    metadata: Optional[dict] = None
    # Admin state (overlay if present, else ConnectionTool default)
    is_enabled: bool
    policy: str
    # True when a per-agent overlay row exists
    has_overlay: bool
    # The connection-level defaults (so the UI can show "(default)" badges)
    default_is_enabled: bool
    default_policy: str
    # The connection admin locked the policy: this agent and its users can
    # make it stricter, never looser.
    policy_locked: bool = False
    # read | modify | external | destructive (null = unknown)
    effect: Optional[str] = None
    # The requesting user's own preference (null = inherit admin policy) and
    # the policy that would actually apply to THEIR runs.
    user_policy: Optional[str] = None
    effective_policy: str = "allow"
    # What may be picked for the agent, and by the requesting user for
    # themselves: the tool's effect and the connection's lock applied.
    allowed_policies: List[str] = []
    my_allowed_policies: List[str] = []

    class Config:
        from_attributes = True


def _tool_row(
    tool: ConnectionTool,
    conn: Optional[Connection],
    *,
    is_enabled: bool,
    policy: str,
    has_overlay: bool,
    user_policy: Optional[str],
) -> AgentToolSchema:
    """One place that shapes a ConnectionTool (+ overlay state) into the API row."""
    from app.services.remote_shell_policy import display_policy
    # The policy the agent's runs get, not one the tool's effect rules out.
    policy = clamp_to_effect(tool, policy)
    shell = conn is not None and conn.type == "remote_ssh" and tool.name == "execute_shell"
    allowed = selectable_policies(tool, shell=shell)
    return AgentToolSchema(
        id=str(tool.id),
        connection_id=str(tool.connection_id),
        connection_name=conn.name if conn else "",
        connection_type=conn.type if conn else None,
        name=tool.name,
        description=tool.description,
        input_schema=tool.input_schema,
        metadata=tool.metadata_json,
        is_enabled=is_enabled,
        policy=policy,
        has_overlay=has_overlay,
        default_is_enabled=tool.is_enabled,
        default_policy=clamp_to_effect(tool, tool.policy),
        policy_locked=bool(getattr(tool, "policy_locked", False)),
        effect=getattr(tool, "effect", None),
        user_policy=user_policy,
        effective_policy=clamp_to_effect(tool, display_policy(conn, tool.name, policy, user_policy,
                                        locked=bool(getattr(tool, "policy_locked", False)))),
        allowed_policies=allowed,
        my_allowed_policies=at_least_as_strict(allowed, policy) if is_policy_locked(tool) else allowed,
    )


class AgentToolUpdate(BaseModel):
    is_enabled: Optional[bool] = None
    policy: Optional[str] = None  # allow | ask | deny | auto


class MyToolPolicyUpdate(BaseModel):
    policy: str  # allow | ask | deny | auto


# Bulk variants of the three single-tool writes. A connection can expose dozens
# of tools, and setting each one individually is both tedious and N round-trips.
MAX_BULK_TOOLS = 500


class AgentToolBatchUpdate(BaseModel):
    tool_ids: List[str]
    is_enabled: Optional[bool] = None
    policy: Optional[str] = None  # allow | ask | deny | auto


class AgentToolBatchReset(BaseModel):
    tool_ids: List[str]


class MyToolPolicyBatchUpdate(BaseModel):
    tool_ids: List[str]
    # None / "" clears the preference (revert to the admin policy).
    policy: Optional[str] = None


def _check_effect_policies(tools, policy) -> None:
    """400 when ``policy`` is not allowed for a tool's effect (see policy_not_allowed_for)."""
    if not policy:
        return
    for t in tools:
        reason = policy_not_allowed_for(t, policy)
        if reason:
            raise HTTPException(status_code=400, detail=reason)


def _within_lock(tool, policy: Optional[str], floor: Optional[str] = None) -> Optional[str]:
    """``policy``, or the locked policy when that is stricter. Stored this way
    so a looser choice cannot take effect later, when the lock comes off."""
    floor = tool.policy if floor is None else floor
    if policy is None or not is_policy_locked(tool) or strictness(policy) >= strictness(floor):
        return policy
    return normalize_tool_policy(floor)


async def _overlays(db: AsyncSession, data_source_id: str, tools: List[ConnectionTool]) -> dict:
    """This agent's own rows for ``tools``, by tool id."""
    rows = await db.execute(
        select(DataSourceConnectionTool).where(
            DataSourceConnectionTool.data_source_id == data_source_id,
            DataSourceConnectionTool.connection_tool_id.in_([str(t.id) for t in tools]),
        )
    )
    return {str(o.connection_tool_id): o for o in rows.scalars().all()}


def _by_policy(policies: dict) -> dict:
    """``{policy: [tool ids]}`` from ``{tool id: policy}``, for the audit log."""
    out: dict = {}
    for tool_id, policy in policies.items():
        out.setdefault(policy, []).append(tool_id)
    return out


async def _load_agent(db: AsyncSession, data_source_id: str, organization: Organization) -> DataSource:
    q = await db.execute(
        select(DataSource)
        .options(selectinload(DataSource.connections))
        .where(
            DataSource.id == data_source_id,
            DataSource.organization_id == organization.id,
        )
    )
    ds = q.scalar_one_or_none()
    if ds is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    return ds


@router.get("/data_sources/{data_source_id}/tools", response_model=List[AgentToolSchema])
@requires_resource_permission('data_source', 'view')
async def list_agent_tools(
    data_source_id: str,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
) -> List[AgentToolSchema]:
    ds = await _load_agent(db, data_source_id, organization)
    conn_ids = [str(c.id) for c in (ds.connections or [])]
    if not conn_ids:
        return []
    conn_by_id = {str(c.id): c for c in ds.connections}

    tools_q = await db.execute(
        select(ConnectionTool).where(ConnectionTool.connection_id.in_(conn_ids))
    )
    tools = list(tools_q.scalars().all())

    overlay_q = await db.execute(
        select(DataSourceConnectionTool).where(
            DataSourceConnectionTool.data_source_id == data_source_id
        )
    )
    overlay = {str(o.connection_tool_id): o for o in overlay_q.scalars().all()}

    user_prefs = await ToolPolicyService().get_user_preferences(
        db, str(current_user.id), [str(t.id) for t in tools]
    )

    out: List[AgentToolSchema] = []
    for t in tools:
        ov = overlay.get(str(t.id))
        # The connection is the ceiling (off there = off here; a locked
        # policy can only be tightened) — the same rule runs use.
        eff_enabled, eff_policy = agent_admin_setting(t, ov)
        has_overlay = ov is not None
        conn = conn_by_id.get(str(t.connection_id))
        user_policy = user_prefs.get(str(t.id))
        out.append(
            _tool_row(
                t, conn,
                is_enabled=eff_enabled,
                policy=eff_policy,
                has_overlay=has_overlay,
                user_policy=user_policy,
            )
        )
    return out


async def _load_agent_tools(
    db: AsyncSession, ds: DataSource, tool_ids: List[str]
) -> List[ConnectionTool]:
    """Resolve the requested tool ids, rejecting any that aren't this agent's.

    All-or-nothing: a stale id in the selection would otherwise be applied as a
    partial success, leaving the UI showing state the user didn't ask for.
    """
    wanted = list(dict.fromkeys(str(t) for t in tool_ids))  # de-dupe, keep order
    if not wanted:
        raise HTTPException(status_code=400, detail="tool_ids must not be empty")
    if len(wanted) > MAX_BULK_TOOLS:
        raise HTTPException(
            status_code=400, detail=f"at most {MAX_BULK_TOOLS} tools per request"
        )
    conn_ids = [str(c.id) for c in (ds.connections or [])]
    if not conn_ids:
        raise HTTPException(status_code=404, detail="Tool not linked to this agent")
    q = await db.execute(
        select(ConnectionTool).where(
            ConnectionTool.id.in_(wanted),
            ConnectionTool.connection_id.in_(conn_ids),
        )
    )
    found = {str(t.id): t for t in q.scalars().all()}
    missing = [i for i in wanted if i not in found]
    if missing:
        raise HTTPException(
            status_code=404,
            detail=f"{len(missing)} tool(s) not linked to this agent: {missing[:5]}",
        )
    return [found[i] for i in wanted]


async def _agent_tools_response(
    db: AsyncSession, ds: DataSource, tools: List[ConnectionTool], current_user: User
) -> List[AgentToolSchema]:
    """Build the rows for several tools at once (two queries, not two per tool)."""
    tool_ids = [str(t.id) for t in tools]
    ov_q = await db.execute(
        select(DataSourceConnectionTool).where(
            DataSourceConnectionTool.data_source_id == str(ds.id),
            DataSourceConnectionTool.connection_tool_id.in_(tool_ids),
        )
    )
    overlays = {str(o.connection_tool_id): o for o in ov_q.scalars().all()}
    user_prefs = await ToolPolicyService().get_user_preferences(
        db, str(current_user.id), tool_ids
    )
    conn_by_id = {str(c.id): c for c in (ds.connections or [])}

    out: List[AgentToolSchema] = []
    for tool in tools:
        overlay = overlays.get(str(tool.id))
        admin_enabled, admin_policy = agent_admin_setting(tool, overlay)
        user_policy = user_prefs.get(str(tool.id))
        conn = conn_by_id.get(str(tool.connection_id))
        out.append(
            _tool_row(
                tool, conn,
                is_enabled=admin_enabled,
                policy=admin_policy,
                has_overlay=overlay is not None,
                user_policy=user_policy,
            )
        )
    return out


# NOTE: the /batch routes must be declared before /{tool_id}, or "batch" is
# captured as a tool id and every bulk call 404s.
@router.put("/data_sources/{data_source_id}/tools/batch", response_model=List[AgentToolSchema])
@requires_resource_permission('data_source', 'manage')
async def update_agent_tools_batch(
    data_source_id: str,
    data: AgentToolBatchUpdate,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
) -> List[AgentToolSchema]:
    """Enable/disable and/or set the admin policy on many tools at once."""
    if data.is_enabled is None and data.policy is None:
        raise HTTPException(
            status_code=400, detail="provide is_enabled and/or policy"
        )
    policy = None
    if data.policy is not None:
        policy = normalize_tool_policy(data.policy, default=None)
        if policy is None:
            raise HTTPException(
                status_code=400,
                detail=f"policy must be one of {sorted(VALID_TOOL_POLICIES)}",
            )

    ds = await _load_agent(db, data_source_id, organization)
    tools = await _load_agent_tools(db, ds, data.tool_ids)
    _check_effect_policies(tools, policy)

    overlays = await _overlays(db, data_source_id, tools)

    # What was really stored, for the audit log: not always what was asked.
    switched: List[str] = []
    off_on_connection: List[str] = []
    policies: dict = {}
    for tool in tools:
        overlay = overlays.get(str(tool.id))
        # A tool that is off on the connection cannot be switched on here: it
        # is skipped (the returned row says so) rather than stored as "on",
        # which would go live unasked once the connection turns it on.
        is_enabled = None if data.is_enabled and not tool.is_enabled else data.is_enabled
        if is_enabled is not None:
            switched.append(str(tool.id))
        elif data.is_enabled is not None:
            off_on_connection.append(str(tool.id))
        tool_policy = _within_lock(tool, policy)
        if tool_policy is not None:
            policies[str(tool.id)] = tool_policy
        if is_enabled is None and tool_policy is None:
            continue
        if overlay is None:
            # Seed the untouched side from the connection default so the new
            # overlay doesn't silently change it.
            db.add(
                DataSourceConnectionTool(
                    data_source_id=data_source_id,
                    connection_tool_id=str(tool.id),
                    is_enabled=tool.is_enabled if is_enabled is None else is_enabled,
                    policy=tool.policy if tool_policy is None else tool_policy,
                )
            )
        else:
            if is_enabled is not None:
                overlay.is_enabled = is_enabled
            if tool_policy is not None:
                overlay.policy = tool_policy
            db.add(overlay)
    await db.commit()

    try:
        await audit_service.log(
            db=db, organization_id=organization.id,
            action="data_source.tool_overlay_bulk_updated",
            user_id=current_user.id, resource_type="data_source",
            resource_id=str(data_source_id),
            details={
                "requested": {"tool_ids": [str(t.id) for t in tools],
                              "is_enabled": data.is_enabled, "policy": policy},
                "applied": {"count": len({*switched, *policies}),
                            "is_enabled": {str(data.is_enabled).lower(): switched} if switched else {},
                            "policy": _by_policy(policies)},
                "skipped": {"off_on_connection": off_on_connection},
            },
            request=request,
        )
    except Exception:
        pass

    return await _agent_tools_response(db, ds, tools, current_user)


@router.post("/data_sources/{data_source_id}/tools/batch/reset", response_model=List[AgentToolSchema])
@requires_resource_permission('data_source', 'manage')
async def reset_agent_tools_batch(
    data_source_id: str,
    data: AgentToolBatchReset,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
) -> List[AgentToolSchema]:
    """Drop the per-agent overlay on many tools; they revert to connection defaults."""
    ds = await _load_agent(db, data_source_id, organization)
    tools = await _load_agent_tools(db, ds, data.tool_ids)

    overlays = list((await _overlays(db, data_source_id, tools)).values())
    for overlay in overlays:
        await db.delete(overlay)
    if overlays:
        await db.commit()

    try:
        await audit_service.log(
            db=db, organization_id=organization.id,
            action="data_source.tool_overlay_bulk_reset",
            user_id=current_user.id, resource_type="data_source",
            resource_id=str(data_source_id),
            details={"requested": {"tool_ids": [str(t.id) for t in tools]},
                     "applied": {"count": len(overlays),
                                 "tool_ids": [str(o.connection_tool_id) for o in overlays]}},
            request=request,
        )
    except Exception:
        pass

    return await _agent_tools_response(db, ds, tools, current_user)


@router.put("/data_sources/{data_source_id}/tools/batch/my_policy", response_model=List[AgentToolSchema])
@requires_resource_permission('data_source', 'view')
async def set_my_tool_policies_batch(
    data_source_id: str,
    data: MyToolPolicyBatchUpdate,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
) -> List[AgentToolSchema]:
    """Set (or clear, with an empty policy) the caller's own policy on many tools.

    Any member who can view the agent may do this for themselves; it only
    affects their own runs and can never relax an admin 'deny'.
    """
    normalized = None
    if data.policy:
        normalized = normalize_tool_policy(data.policy, default=None)
        if normalized is None:
            raise HTTPException(
                status_code=400,
                detail=f"policy must be one of {sorted(VALID_TOOL_POLICIES)}",
            )

    ds = await _load_agent(db, data_source_id, organization)
    tools = await _load_agent_tools(db, ds, data.tool_ids)
    _check_effect_policies(tools, normalized)

    policy_svc = ToolPolicyService()
    overlays = await _overlays(db, data_source_id, tools) if normalized else {}
    applied: dict = {}
    for tool in tools:
        if normalized is None:
            if await policy_svc.clear_user_preference(db, str(current_user.id), str(tool.id)):
                applied[str(tool.id)] = "cleared"
        else:
            own = _within_lock(tool, normalized, agent_admin_setting(tool, overlays.get(str(tool.id)))[1])
            await policy_svc.set_user_preference(db, str(current_user.id), str(tool.id), own)
            applied[str(tool.id)] = own
    if applied:
        await db.commit()

    try:
        await audit_service.log(
            db=db, organization_id=organization.id,
            action="data_source.tool_user_policy_bulk_updated",
            user_id=current_user.id, resource_type="data_source",
            resource_id=str(data_source_id),
            details={
                "requested": {"tool_ids": [str(t.id) for t in tools], "policy": normalized},
                "applied": {"count": len(applied), "policy": _by_policy(applied)},
            },
            request=request,
        )
    except Exception:
        pass

    return await _agent_tools_response(db, ds, tools, current_user)


@router.put("/data_sources/{data_source_id}/tools/{tool_id}", response_model=AgentToolSchema)
@requires_resource_permission('data_source', 'manage')
async def update_agent_tool(
    data_source_id: str,
    tool_id: str,
    data: AgentToolUpdate,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
) -> AgentToolSchema:
    ds = await _load_agent(db, data_source_id, organization)
    conn_ids = [str(c.id) for c in (ds.connections or [])]

    # Validate the tool belongs to one of the agent's connections
    t_q = await db.execute(
        select(ConnectionTool).where(
            ConnectionTool.id == tool_id,
            ConnectionTool.connection_id.in_(conn_ids),
        )
    )
    tool = t_q.scalar_one_or_none()
    if tool is None:
        raise HTTPException(status_code=404, detail="Tool not linked to this agent")

    if data.policy is not None:
        normalized = normalize_tool_policy(data.policy, default=None)
        if normalized is None:
            raise HTTPException(
                status_code=400,
                detail=f"policy must be one of {sorted(VALID_TOOL_POLICIES)}",
            )
        _check_effect_policies([tool], normalized)
        data.policy = _within_lock(tool, normalized)
    if data.is_enabled and not tool.is_enabled:
        raise AppError.bad_request(
            ErrorCode.TOOL_OFF_ON_CONNECTION,
            "This tool is off on the connection. Turn it on there first.",
        )

    # Upsert overlay
    ov_q = await db.execute(
        select(DataSourceConnectionTool).where(
            DataSourceConnectionTool.data_source_id == data_source_id,
            DataSourceConnectionTool.connection_tool_id == tool_id,
        )
    )
    overlay = ov_q.scalar_one_or_none()
    if overlay is None:
        overlay = DataSourceConnectionTool(
            data_source_id=data_source_id,
            connection_tool_id=tool_id,
            is_enabled=tool.is_enabled if data.is_enabled is None else data.is_enabled,
            policy=tool.policy if data.policy is None else data.policy,
        )
        db.add(overlay)
    else:
        if data.is_enabled is not None:
            overlay.is_enabled = data.is_enabled
        if data.policy is not None:
            overlay.policy = data.policy
        db.add(overlay)
    await db.commit()
    await db.refresh(overlay)

    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="data_source.tool_overlay_updated",
            user_id=current_user.id, resource_type="data_source", resource_id=str(data_source_id),
            details={"tool_id": str(tool_id), "is_enabled": overlay.is_enabled, "policy": overlay.policy},
            request=request,
        )
    except Exception:
        pass

    return (await _agent_tools_response(db, ds, [tool], current_user))[0]


@router.delete("/data_sources/{data_source_id}/tools/{tool_id}", response_model=AgentToolSchema)
@requires_resource_permission('data_source', 'manage')
async def reset_agent_tool(
    data_source_id: str,
    tool_id: str,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
) -> AgentToolSchema:
    """Remove the per-agent overlay; the tool reverts to connection defaults."""
    ds = await _load_agent(db, data_source_id, organization)
    conn_ids = [str(c.id) for c in (ds.connections or [])]

    t_q = await db.execute(
        select(ConnectionTool).where(
            ConnectionTool.id == tool_id,
            ConnectionTool.connection_id.in_(conn_ids),
        )
    )
    tool = t_q.scalar_one_or_none()
    if tool is None:
        raise HTTPException(status_code=404, detail="Tool not linked to this agent")

    ov_q = await db.execute(
        select(DataSourceConnectionTool).where(
            DataSourceConnectionTool.data_source_id == data_source_id,
            DataSourceConnectionTool.connection_tool_id == tool_id,
        )
    )
    overlay = ov_q.scalar_one_or_none()
    if overlay is not None:
        await db.delete(overlay)
        await db.commit()

    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="data_source.tool_overlay_reset",
            user_id=current_user.id, resource_type="data_source", resource_id=str(data_source_id),
            details={"tool_id": str(tool_id)}, request=request,
        )
    except Exception:
        pass

    return (await _agent_tools_response(db, ds, [tool], current_user))[0]


async def _load_agent_tool(
    db: AsyncSession, ds: DataSource, tool_id: str
) -> ConnectionTool:
    conn_ids = [str(c.id) for c in (ds.connections or [])]
    t_q = await db.execute(
        select(ConnectionTool).where(
            ConnectionTool.id == tool_id,
            ConnectionTool.connection_id.in_(conn_ids),
        )
    )
    tool = t_q.scalar_one_or_none()
    if tool is None:
        raise HTTPException(status_code=404, detail="Tool not linked to this agent")
    return tool


async def _my_policy_response(
    db: AsyncSession, ds: DataSource, tool: ConnectionTool, current_user: User
) -> AgentToolSchema:
    """Build the AgentToolSchema for a tool after a my-policy change."""
    rows = await _agent_tools_response(db, ds, [tool], current_user)
    return rows[0]


@router.put("/data_sources/{data_source_id}/tools/{tool_id}/my_policy", response_model=AgentToolSchema)
@requires_resource_permission('data_source', 'view')
async def set_my_tool_policy(
    data_source_id: str,
    tool_id: str,
    data: MyToolPolicyUpdate,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
) -> AgentToolSchema:
    """Set the requesting user's own policy for a tool (allow | ask | deny | auto).

    Any member who can view the agent may set their personal preference; it
    only affects their own runs and can never relax an admin 'deny'.
    """
    ds = await _load_agent(db, data_source_id, organization)
    tool = await _load_agent_tool(db, ds, tool_id)

    normalized = normalize_tool_policy(data.policy, default=None)
    if normalized is None:
        raise HTTPException(
            status_code=400,
            detail=f"policy must be one of {sorted(VALID_TOOL_POLICIES)}",
        )
    _check_effect_policies([tool], normalized)
    overlay = (await _overlays(db, data_source_id, [tool])).get(str(tool.id))
    normalized = _within_lock(tool, normalized, agent_admin_setting(tool, overlay)[1])

    await ToolPolicyService().set_user_preference(db, str(current_user.id), str(tool.id), normalized)
    await db.commit()

    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="data_source.tool_user_policy_updated",
            user_id=current_user.id, resource_type="data_source", resource_id=str(data_source_id),
            details={"tool_id": str(tool_id), "policy": normalized},
            request=request,
        )
    except Exception:
        pass

    return await _my_policy_response(db, ds, tool, current_user)


@router.delete("/data_sources/{data_source_id}/tools/{tool_id}/my_policy", response_model=AgentToolSchema)
@requires_resource_permission('data_source', 'view')
async def reset_my_tool_policy(
    data_source_id: str,
    tool_id: str,
    request: Request,
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user),
) -> AgentToolSchema:
    """Remove the requesting user's own policy; their runs revert to the admin policy."""
    ds = await _load_agent(db, data_source_id, organization)
    tool = await _load_agent_tool(db, ds, tool_id)

    removed = await ToolPolicyService().clear_user_preference(db, str(current_user.id), str(tool.id))
    if removed:
        await db.commit()

    try:
        await audit_service.log(
            db=db, organization_id=organization.id, action="data_source.tool_user_policy_reset",
            user_id=current_user.id, resource_type="data_source", resource_id=str(data_source_id),
            details={"tool_id": str(tool_id)},
            request=request,
        )
    except Exception:
        pass

    return await _my_policy_response(db, ds, tool, current_user)


@router.get("/data_sources/{data_source_id}/tools/{tool_id}/my_shell_rules")
@requires_resource_permission('data_source', 'view')
async def get_my_shell_rules(data_source_id: str, tool_id: str, request: Request,
    db: AsyncSession = Depends(get_async_db), organization: Organization = Depends(get_current_organization),
    current_user: User = Depends(current_user)):
    from app.services.remote_shell_policy import user_shell_rules
    ds = await _load_agent(db, data_source_id, organization)
    tool = await _load_agent_tool(db, ds, tool_id)
    return await user_shell_rules(db, current_user.id, tool.id)


@router.put("/data_sources/{data_source_id}/tools/{tool_id}/my_shell_rules")
@requires_resource_permission('data_source', 'view')
async def replace_my_shell_rules(data_source_id: str, tool_id: str, request: Request,
    rules: List[dict], db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization), current_user: User = Depends(current_user)):
    from app.schemas.data_sources.remote_server import ShellRule
    from app.services.remote_shell_policy import shell_rule_row
    ds = await _load_agent(db, data_source_id, organization)
    tool = await _load_agent_tool(db, ds, tool_id)
    conn = next(c for c in ds.connections if str(c.id) == str(tool.connection_id))
    if conn.type != 'remote_ssh' or tool.name != 'execute_shell':
        raise AppError.bad_request(ErrorCode.SHELL_RULES_TOOL_REQUIRED, "Command rules require a remote shell tool")
    try:
        if len(rules) > 200:
            raise ValueError('Too many rules')
        validated = [ShellRule.model_validate(r).model_dump() for r in rules]
    except ValueError:
        raise AppError.bad_request(ErrorCode.SHELL_RULES_INVALID, "Invalid command rules")
    row = await shell_rule_row(db, current_user.id, tool.id)
    row.command_rules = validated
    db.add(row)
    await db.commit()
    await audit_service.log(db=db, organization_id=organization.id,
        action="data_source.shell_user_rules_updated", user_id=current_user.id,
        resource_type="data_source", resource_id=str(data_source_id),
        details={"tool_id": str(tool.id), "rule_count": len(validated)}, request=request)
    return validated


class SessionToolSummaryRequest(BaseModel):
    # The report the prompt box belongs to; none on the home page.
    report_id: Optional[str] = None
    # The prompt box's pinned agents; none or empty = Auto.
    data_source_ids: Optional[List[str]] = None


class SessionToolSummary(BaseModel):
    # True when the run would be offered a connection tool that can change
    # something (not read-only); null when that could not be worked out.
    has_non_read_tools: Optional[bool] = None


@router.post("/tools/session_summary", response_model=SessionToolSummary)
@requires_permission("view_reports")
async def session_tool_summary(
    body: SessionToolSummaryRequest,
    current_user: User = Depends(current_user),
    db: AsyncSession = Depends(get_async_db),
    organization: Organization = Depends(get_current_organization),
):
    """Whether this chat session has tools the permission mode can matter for.

    The prompt box shows its Ask / Auto / Allow all chip only when it does.
    Uses the run's own agent set and tool catalog (see
    ``app/services/session_tool_summary.py``), as the requesting user.
    """
    from app.models.report import Report
    from app.routes.report import _require_report_viewer
    from app.services.organization_settings_service import OrganizationSettingsService
    from app.services.session_tool_summary import has_non_read_tools

    report = None
    if body.report_id:
        await _require_report_viewer(db, body.report_id, current_user, organization, "session_tool_summary")
        # Only what resolve_run_agents and the catalog read: the attached
        # agents (with connections) and the folders, not the conversation's
        # graph (its steps' rows).
        report = (await db.execute(
            select(Report)
            .options(lazyload("*"), selectinload(Report.data_sources).selectinload(DataSource.connections),
                     selectinload(Report.additional_folders))
            .where(Report.id == str(body.report_id), Report.organization_id == str(organization.id))
        )).scalar_one_or_none()
    try:
        settings = await OrganizationSettingsService().get_settings(db, organization, current_user)
    except Exception:
        settings = None
    value = await has_non_read_tools(
        db, organization, current_user, report=report,
        data_source_ids=body.data_source_ids, organization_settings=settings,
    )
    return SessionToolSummary(has_non_read_tools=value)
