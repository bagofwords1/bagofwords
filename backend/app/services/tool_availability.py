"""Which connection tools a run may be offered, and why one is not.

One place for two questions every tool surface asks:

* **Is this connection's tool surface switched on for the organization?**
  ``enable_mcp_tools`` ("MCP & Custom API Tools") governs external tool
  providers only: MCP servers and custom API endpoints. Built-in connectors
  with actions (Outlook, Teams, Exchange, GitLab) and remote servers
  (SSH / SMB) are not external tool providers: they follow their own
  connection settings, per-tool policy and, for remote servers, the server's
  own access and shell rules. Turning the MCP switch off must not take a
  mailbox's "send" action or a GitLab read away.

* **Why is a configured tool not available to this user?** The reason is a
  stable code (``UNAVAILABLE_*``) the UI localizes, naming the layer that
  switched the tool off, so an admin does not have to guess which of the
  org switch, the connection, the agent or a personal preference did it.
"""

from typing import Any, Iterable, Optional, Tuple

# Connection types whose tools need the org's "MCP & Custom API Tools" switch.
MCP_GATED_CONNECTION_TYPES = frozenset({"mcp", "custom_api"})

# Reason codes, most fundamental layer first (the order ``unavailable_reason``
# checks them in): the first layer that blocks is the one reported.
UNAVAILABLE_ORG_SWITCH = "org_mcp_disabled"
UNAVAILABLE_CONNECTION_INACTIVE = "connection_inactive"
UNAVAILABLE_SHELL_DISABLED = "shell_disabled"
UNAVAILABLE_RETIRED = "retired"
UNAVAILABLE_APP_ONLY = "app_only"
UNAVAILABLE_OFF_ON_CONNECTION = "disabled_on_connection"
UNAVAILABLE_OFF_FOR_AGENT = "disabled_for_agent"
UNAVAILABLE_DENIED_ON_CONNECTION = "denied_on_connection"
UNAVAILABLE_DENIED_FOR_AGENT = "denied_for_agent"
UNAVAILABLE_DENIED_BY_USER = "denied_by_user"

UNAVAILABLE_REASONS = (
    UNAVAILABLE_ORG_SWITCH,
    UNAVAILABLE_CONNECTION_INACTIVE,
    UNAVAILABLE_SHELL_DISABLED,
    UNAVAILABLE_RETIRED,
    UNAVAILABLE_APP_ONLY,
    UNAVAILABLE_OFF_ON_CONNECTION,
    UNAVAILABLE_OFF_FOR_AGENT,
    UNAVAILABLE_DENIED_ON_CONNECTION,
    UNAVAILABLE_DENIED_FOR_AGENT,
    UNAVAILABLE_DENIED_BY_USER,
)


def mcp_tools_enabled(organization_settings: Any) -> bool:
    """The org's "MCP & Custom API Tools" switch. On unless an admin turned
    it off (a missing or unreadable setting reads as on, the schema default)."""
    if organization_settings is None:
        return True
    try:
        cfg = organization_settings.get_config("enable_mcp_tools")
    except Exception:
        return True
    value = getattr(cfg, "value", cfg)
    return value is not False


def is_mcp_gated(connection_type: Optional[str]) -> bool:
    return connection_type in MCP_GATED_CONNECTION_TYPES


def connection_type_enabled(connection_type: Optional[str], organization_settings: Any) -> bool:
    """Whether tools of this connection type may be offered in the org."""
    return not is_mcp_gated(connection_type) or mcp_tools_enabled(organization_settings)


def offered_connection_types(organization_settings: Any) -> Tuple[str, ...]:
    """The callable tool connection types the org's settings leave on."""
    from app.data_sources.clients.connector_actions import CALLABLE_TOOL_CONNECTION_TYPES

    return tuple(t for t in CALLABLE_TOOL_CONNECTION_TYPES if connection_type_enabled(t, organization_settings))


def _config(connection: Any) -> dict:
    cfg = connection.get("config") if isinstance(connection, dict) else getattr(connection, "config", None)
    if isinstance(cfg, str):
        import json
        try:
            cfg = json.loads(cfg)
        except Exception:
            cfg = {}
    return cfg if isinstance(cfg, dict) else {}


def _attr(obj: Any, name: str, default: Any = None) -> Any:
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def unavailable_reason(
    tool: Any,
    connection: Any = None,
    *,
    organization_settings: Any = None,
    overlay: Any = None,
    user_policy: Optional[str] = None,
    agent_scoped: bool = False,
) -> Optional[str]:
    """Why a run would not be offered ``tool``, or None when it would be.

    ``overlay`` is the agent's own row for the tool (None: the agent uses the
    connection's setting); ``user_policy`` the caller's own preference.
    ``agent_scoped`` is False for the connection's own Tools tab, which
    reports only the connection-level layers.
    """
    from app.services.tool_policy_service import (
        TOOL_POLICY_DENY, agent_admin_setting, normalize_tool_policy,
    )

    conn_type = _attr(connection, "type") if connection is not None else None
    if connection is not None:
        if not connection_type_enabled(conn_type, organization_settings):
            return UNAVAILABLE_ORG_SWITCH
        if _attr(connection, "is_active", True) is False or _attr(connection, "deleted_at") is not None:
            return UNAVAILABLE_CONNECTION_INACTIVE
        if (conn_type == "remote_ssh" and _attr(tool, "name") == "execute_shell"
                and _config(connection).get("enable_shell", True) is False):
            return UNAVAILABLE_SHELL_DISABLED

    metadata = _attr(tool, "metadata_json") or {}
    if isinstance(metadata, dict) and metadata.get("stale"):
        return UNAVAILABLE_RETIRED
    try:
        from app.services.mcp_apps import model_visible
        if not model_visible(metadata):
            return UNAVAILABLE_APP_ONLY
    except Exception:
        pass

    if not bool(_attr(tool, "is_enabled", True)):
        return UNAVAILABLE_OFF_ON_CONNECTION
    conn_policy = normalize_tool_policy(_attr(tool, "policy"))
    if not agent_scoped:
        return UNAVAILABLE_DENIED_ON_CONNECTION if conn_policy == TOOL_POLICY_DENY else None

    enabled, admin_policy = agent_admin_setting(tool, overlay)
    if not enabled:
        return UNAVAILABLE_OFF_FOR_AGENT
    if admin_policy == TOOL_POLICY_DENY:
        return UNAVAILABLE_DENIED_ON_CONNECTION if overlay is None or conn_policy == TOOL_POLICY_DENY \
            else UNAVAILABLE_DENIED_FOR_AGENT
    if normalize_tool_policy(user_policy, default=None) == TOOL_POLICY_DENY:
        return UNAVAILABLE_DENIED_BY_USER
    return None


def gated_types_off(types: Iterable[str], organization_settings: Any) -> bool:
    """True when every one of ``types`` is switched off by the org."""
    types = list(types)
    return bool(types) and all(not connection_type_enabled(t, organization_settings) for t in types)
