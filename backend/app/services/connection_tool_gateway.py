"""ConnectionToolGateway — shared resolution/policy/execution for agent tools.

An *agent* (formerly "data source") can have ``mcp`` and ``custom_api``
connections attached. Each such connection exposes a set of tools recorded as
``ConnectionTool`` rows, with org-wide ``is_enabled``/``policy`` defaults that a
per-agent ``DataSourceConnectionTool`` overlay may override.

This service centralizes three things that previously lived inline in the
internal ``execute_mcp`` planner tool, so the external MCP gateway and the
internal planner share one code path:

  1. discovery  — list the effective (overlay-resolved) tools for a set of agents
  2. policy     — resolve effective ``is_enabled`` / ``policy`` per (tool, agent)
  3. execution  — construct the provider client and invoke a tool, enforcing policy

The gateway is transport-agnostic: callers (internal planner, MCP server tools)
own feature-gating, tracking, and result materialization.
"""

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.connection import Connection
from app.models.connection_tool import ConnectionTool
from app.models.data_source import DataSource
from app.models.data_source_connection_tool import DataSourceConnectionTool
from app.models.domain_connection import domain_connection
from app.models.organization import Organization
from app.services.tool_policy_service import (
    ToolPolicyService,
    TOOL_POLICY_ALLOW,
    TOOL_POLICY_ASK,
    TOOL_POLICY_AUTO,
    agent_admin_setting,
    clamp_to_effect,
    is_policy_locked,
)

from app.services.remote_shell_policy import display_policy

logger = logging.getLogger(__name__)

from app.data_sources.clients.connector_actions import CALLABLE_TOOL_CONNECTION_TYPES as TOOL_CONNECTION_TYPES


@dataclass
class GatewayTool:
    """An effective, overlay-resolved tool exposed by an agent's connection."""

    name: str
    description: Optional[str]
    connection_id: str
    connection_name: Optional[str]
    connection_type: Optional[str]
    data_source_id: str
    data_source_name: Optional[str]
    input_schema: Optional[Dict[str, Any]]
    is_enabled: bool
    policy: str  # admin policy: allow | ask | deny | auto
    connection_tool_id: Optional[str] = None
    # Requesting user's own preference and the policy that applies to them
    # (only differs from ``policy`` when list_tools was given a user).
    user_policy: Optional[str] = None
    effective_policy: Optional[str] = None

    def to_summary(self) -> Dict[str, Any]:
        """Compact form (no input_schema) — mirrors the internal <mcp_tools> block."""
        return {
            "name": self.name,
            "description": self.description or "",
            "connection_id": self.connection_id,
            "connection_name": self.connection_name or "",
            "connection_type": self.connection_type or "",
            "data_source_id": self.data_source_id,
            "policy": self.effective_policy or self.policy,
        }

    def to_full(self) -> Dict[str, Any]:
        """Full form with input_schema — for the discovery tool."""
        d = self.to_summary()
        d["input_schema"] = self.input_schema or {}
        return d


@dataclass
class GatewayResult:
    """Outcome of an ``execute`` call."""

    success: bool
    content_type: str = "json"  # tabular | text | json | binary
    data: Any = None
    connection_name: Optional[str] = None
    error: Optional[str] = None
    input_schema: Optional[Dict[str, Any]] = None
    blocked_by_policy: Optional[str] = None  # set to the policy value when blocked

    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "content_type": self.content_type,
            "data": self.data,
            "connection_name": self.connection_name,
            "error": self.error,
            "input_schema": self.input_schema,
            "blocked_by_policy": self.blocked_by_policy,
        }


class ConnectionToolGateway:
    """Resolve and execute an agent's MCP / custom-API tools."""

    async def _load_tool_connection_ids(
        self, db: AsyncSession, data_source_ids: List[str]
    ) -> Dict[str, List[Connection]]:
        """Map each data_source_id -> its mcp/custom_api Connection objects.

        Queried via the association table directly so it works in async context
        without relying on lazy relationship loading.
        """
        if not data_source_ids:
            return {}
        rows = await db.execute(
            select(domain_connection.c.data_source_id, Connection)
            .join(Connection, Connection.id == domain_connection.c.connection_id)
            .where(
                domain_connection.c.data_source_id.in_([str(i) for i in data_source_ids]),
                Connection.type.in_(TOOL_CONNECTION_TYPES),
            )
        )
        out: Dict[str, List[Connection]] = {}
        for ds_id, conn in rows.all():
            out.setdefault(str(ds_id), []).append(conn)
        return out

    async def _load_overlays(
        self, db: AsyncSession, data_source_ids: List[str]
    ) -> Dict[tuple, DataSourceConnectionTool]:
        """Map (data_source_id, connection_tool_id) -> overlay row."""
        if not data_source_ids:
            return {}
        rows = await db.execute(
            select(DataSourceConnectionTool).where(
                DataSourceConnectionTool.data_source_id.in_([str(i) for i in data_source_ids])
            )
        )
        return {
            (o.data_source_id, o.connection_tool_id): o for o in rows.scalars().all()
        }

    async def list_tools(
        self,
        db: AsyncSession,
        organization: Organization,
        *,
        data_source_ids: List[str],
        include_disabled: bool = False,
        current_user=None,
    ) -> List[GatewayTool]:
        """List effective tools across the given agents.

        Effective ``is_enabled`` / ``policy`` come from the per-agent overlay
        when present, otherwise the ConnectionTool default. Disabled tools are
        excluded unless ``include_disabled`` is set. When ``current_user`` is
        given, each tool also carries that user's own preference and the
        user-resolved ``effective_policy``.
        """
        data_source_ids = [str(i) for i in (data_source_ids or [])]
        from app.services.connected_application_service import agent_ceiling
        ceiling = await agent_ceiling(db, organization.id)
        if ceiling is not None:
            data_source_ids = [i for i in data_source_ids if i in ceiling]
        if not data_source_ids:
            return []

        conns_by_ds = await self._load_tool_connection_ids(db, data_source_ids)
        if not conns_by_ds:
            return []

        overlays = await self._load_overlays(db, data_source_ids)

        # Resolve agent names for labeling.
        ds_rows = await db.execute(
            select(DataSource.id, DataSource.name).where(
                DataSource.id.in_(list(conns_by_ds.keys()))
            )
        )
        ds_names = {str(i): n for i, n in ds_rows.all()}

        # All relevant connection ids -> their ConnectionTool rows in one query.
        all_conn_ids = {
            str(c.id) for conns in conns_by_ds.values() for c in conns
        }
        ct_rows = await db.execute(
            select(ConnectionTool).where(
                ConnectionTool.connection_id.in_(list(all_conn_ids))
            )
        )
        tools_by_conn: Dict[str, List[ConnectionTool]] = {}
        all_tool_ids: List[str] = []
        for ct in ct_rows.scalars().all():
            tools_by_conn.setdefault(str(ct.connection_id), []).append(ct)
            all_tool_ids.append(str(ct.id))

        user_prefs: Dict[str, str] = {}
        if current_user is not None and all_tool_ids:
            user_prefs = await ToolPolicyService().get_user_preferences(
                db, str(current_user.id), all_tool_ids
            )

        result: List[GatewayTool] = []
        for ds_id, conns in conns_by_ds.items():
            for conn in conns:
                for ct in tools_by_conn.get(str(conn.id), []):
                    overlay = overlays.get((ds_id, str(ct.id)))
                    is_enabled, policy = agent_admin_setting(ct, overlay)
                    if not is_enabled and not include_disabled:
                        continue
                    user_policy = user_prefs.get(str(ct.id))
                    result.append(
                        GatewayTool(
                            name=ct.name,
                            description=ct.description,
                            connection_id=str(conn.id),
                            connection_name=conn.name,
                            connection_type=conn.type,
                            data_source_id=ds_id,
                            data_source_name=ds_names.get(ds_id),
                            input_schema=ct.input_schema,
                            is_enabled=is_enabled,
                            policy=policy,
                            connection_tool_id=str(ct.id),
                            user_policy=user_policy,
                            effective_policy=clamp_to_effect(ct, display_policy(conn, ct.name, policy, user_policy, locked=is_policy_locked(ct))),
                        )
                    )
        return result

    async def execute(
        self,
        db: AsyncSession,
        organization: Organization,
        *,
        data_source_id: str,
        tool_name: str,
        arguments: Dict[str, Any],
        connection_id: Optional[str] = None,
        current_user=None,
        allow_confirm: bool = False,
        organization_settings=None,
    ) -> GatewayResult:
        """Invoke ``tool_name`` on one of ``data_source_id``'s tool connections.

        Enforces effective enablement + policy for ``current_user`` (their
        preference stacks on the admin layers; admin deny is absolute). Only
        ``allow`` tools run by default; ``ask`` is blocked unless
        ``allow_confirm`` is set (there is no interactive prompt over the MCP
        gateway), ``deny`` is always blocked, and ``auto`` delegates the
        decision to the small-model tool-call judge.
        """
        tools = await self.list_tools(
            db, organization, data_source_ids=[str(data_source_id)],
            include_disabled=True, current_user=current_user,
        )
        candidates = [t for t in tools if t.name == tool_name]
        if connection_id:
            candidates = [t for t in candidates if t.connection_id == str(connection_id)]

        if not candidates:
            return GatewayResult(
                success=False,
                content_type="text",
                error=f"Tool '{tool_name}' not found on agent '{data_source_id}'.",
            )
        tool = candidates[0]

        if not tool.is_enabled:
            return GatewayResult(
                success=False,
                content_type="text",
                error=f"Tool '{tool_name}' is disabled for this agent.",
                input_schema=tool.input_schema,
                blocked_by_policy="disabled",
            )

        # Resolve the Connection ORM object and construct a provider client.
        conn = (
            await db.execute(
                select(Connection).where(
                    Connection.id == tool.connection_id,
                    Connection.organization_id == str(organization.id),
                )
            )
        ).scalars().first()
        if not conn:
            return GatewayResult(
                success=False,
                content_type="text",
                error=f"Connection '{tool.connection_id}' not found in organization.",
                input_schema=tool.input_schema,
            )

        # The org's "MCP & Custom API Tools" switch governs external tool
        # providers only; built-in connector actions and remote servers
        # follow their own settings (app/services/tool_availability.py).
        from app.services.tool_availability import connection_type_enabled
        if not connection_type_enabled(conn.type, organization_settings):
            return GatewayResult(
                success=False,
                content_type="text",
                connection_name=conn.name,
                error="MCP tools are disabled for this organization.",
                blocked_by_policy="org_mcp_disabled",
            )

        remote_shell = conn.type == "remote_ssh" and tool_name == "execute_shell"
        if conn.type in ("remote_ssh", "remote_smb"):
            from app.services.remote_server_access import remote_run_access
            if not await remote_run_access(db, conn, current_user, [data_source_id]):
                return GatewayResult(success=False, content_type="text", error="Remote connection access denied", blocked_by_policy="deny")
        # Built-in blocklist first: no policy, not even 'allow', runs these.
        # CPU-bound (sqlglot): run it off the event loop.
        from app.services.tool_blocklist import block_reason
        blocked = await asyncio.to_thread(
            block_reason, tool_name=tool_name, arguments=arguments or {}, remote_shell=remote_shell,
            input_schema=tool.input_schema)
        if blocked:
            return GatewayResult(
                success=False,
                content_type="text",
                error=f"Tool '{tool_name}' was refused by the built-in safety blocklist ({blocked}).",
                input_schema=tool.input_schema,
                blocked_by_policy="blocklist",
            )
        effective = tool.effective_policy or tool.policy
        if remote_shell:
            from app.services.remote_shell_policy import effective_shell_policy
            record = await db.get(ConnectionTool, tool.connection_tool_id)
            resolution = await ToolPolicyService().resolve_for_run(db, tool=record, data_source_ids=[data_source_id], user=current_user)
            effective = await effective_shell_policy(db, conn, record, resolution, current_user, arguments or {})
        if effective == TOOL_POLICY_AUTO:
            # The same judge as an agent run (app/services/tool_call_review.py).
            # Nobody can answer a card over the MCP gateway, so only a verdict
            # of "run" runs: "ask the user" and "refuse" are both declined.
            outcome = await self._review(
                db, organization, organization_settings, current_user, tool, conn, arguments or {},
            )
            if outcome.verdict != "allow":
                return GatewayResult(
                    success=False,
                    content_type="text",
                    error=(
                        f"Tool '{tool_name}' was declined by automatic policy review: "
                        f"{outcome.reason or 'not approved'}."
                    ),
                    input_schema=tool.input_schema,
                    blocked_by_policy=TOOL_POLICY_AUTO,
                )
        elif effective != TOOL_POLICY_ALLOW and not (
            effective == TOOL_POLICY_ASK and allow_confirm and not remote_shell
        ):
            return GatewayResult(
                success=False,
                content_type="text",
                error=(
                    f"Tool '{tool_name}' is blocked by policy '{effective}' and "
                    f"cannot be invoked through the MCP gateway."
                ),
                input_schema=tool.input_schema,
                blocked_by_policy=effective,
            )

        from app.services.connection_service import ConnectionService

        try:
            client = await ConnectionService().construct_client(db, conn, current_user)
            from app.data_sources.clients.mcp_client import McpClient, is_read_only_tool
            if isinstance(client, McpClient):
                raw = await client.acall_tool(
                    tool_name, arguments or {},
                    read_only=is_read_only_tool(getattr(tool, "metadata_json", None)),
                )
            elif remote_shell:
                raw = await client.acall_authorized(tool_name, arguments or {})
            else:
                raw = await client.acall_tool(tool_name, arguments or {})
        except BaseException as e:  # noqa: BLE001 — surface provider errors as data
            logger.error("ConnectionToolGateway.execute failed: %s", e, exc_info=True)
            return GatewayResult(
                success=False,
                content_type="text",
                connection_name=conn.name,
                error=str(e),
                input_schema=tool.input_schema,
            )

        if not raw.get("success"):
            return GatewayResult(
                success=False,
                content_type=raw.get("content_type", "text"),
                connection_name=conn.name,
                error=raw.get("error", "Unknown error"),
                input_schema=tool.input_schema,
            )

        return GatewayResult(
            success=True,
            content_type=raw.get("content_type", "json"),
            data=raw.get("data"),
            connection_name=conn.name,
            input_schema=tool.input_schema,
        )

    async def _review(self, db, organization, organization_settings, current_user, tool: GatewayTool,
                      conn, arguments: Dict[str, Any]):
        """Judge an 'auto' call on the gateway path with the shared reviewer:
        the org's judge resolution, thresholds and effect limits apply here
        exactly as in an agent run. There is no conversation on this path, so
        the judge sees the call alone."""
        from app.services import tool_call_review as review
        from app.services import tool_permission_mode as pm

        if organization_settings is None:
            try:
                organization_settings = await organization.get_settings(db)
            except Exception:
                organization_settings = None
        record = await db.get(ConnectionTool, tool.connection_tool_id) if tool.connection_tool_id else None
        effect = getattr(record, "effect", None)
        if not effect and record is not None:
            from app.data_sources.clients.connector_actions import effect_from_hints
            effect = effect_from_hints(getattr(record, "metadata_json", None))
        ctx = review.ReviewContext(
            tool_name=tool.name,
            arguments=arguments,
            tool_description=tool.description,
            connection_name=tool.connection_name,
            connection_type=getattr(conn, "type", None),
            effect=effect,
            interactive=False,
        )
        return await review.review_tool_call(
            db, organization=organization, org_settings=organization_settings, user=current_user,
            settings=pm.permission_settings(organization_settings), ctx=ctx,
        )
