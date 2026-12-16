"""The agent-sandbox gates.

Two levels, each off by default:

1. the organization switch "Enable agent sandboxes" on Settings → Sandbox —
   whether sandboxes can be created (:func:`sandboxes_enabled_for_org`);
2. the ``use_agent_sandbox`` permission and the per-environment ``use`` grant
   — whether a given user's agent is offered the tools.

There is no deployment-wide switch: the tables, the routes and the Sandbox
admin section exist everywhere, and nothing runs until an organization's
admin turns the feature on.
"""
from __future__ import annotations

from typing import Any, Optional


# Key inside ``OrganizationSettings.config`` that holds the Sandbox settings
# tab. A plain dict (not a ``FeatureConfig``) so the generic settings pages do
# not list it, and a protected key so only the sandbox routes — gated by
# ``manage_sandboxes`` — can write it.
ORG_SETTINGS_KEY = "agent_sandboxes"

# The feature's org permissions (listed in permissions_registry.PERMISSION_CATEGORIES).
SANDBOX_ORG_PERMISSIONS = frozenset({"use_agent_sandbox", "manage_sandboxes"})
# Resource type of the per-environment `use` grant.
SANDBOX_ENVIRONMENT_RESOURCE = "sandbox_environment"
SANDBOX_RESOURCE_TYPES = frozenset({SANDBOX_ENVIRONMENT_RESOURCE})

# Planner tool names owned by this feature (hidden as a block while the organization switch is off).
SANDBOX_TOOL_NAMES = frozenset({"create_sandbox", "run_in_sandbox", "sandbox_status", "delete_sandbox"})


def org_sandbox_config(organization_settings: Any) -> dict:
    """The raw Sandbox settings dict stored for an organization (may be empty)."""
    config = getattr(organization_settings, "config", None) or {}
    raw = config.get(ORG_SETTINGS_KEY) if isinstance(config, dict) else None
    return raw if isinstance(raw, dict) else {}


def sandboxes_enabled_for_org(organization_settings: Any) -> bool:
    """Level 1: the organization switch."""
    return bool(org_sandbox_config(organization_settings).get("enabled", False))


def stored_instance_id(organization_settings: Any) -> Optional[str]:
    """The stable id of this BoW deployment, once created (see service.ensure_instance_id)."""
    value = org_sandbox_config(organization_settings).get("instance_id")
    return value if isinstance(value, str) and value else None
