"""Actions for built-in connectors (Outlook, Teams, ...): mostly writes.

A built-in connector that can act — not just read — declares a list of
:class:`ConnectorAction`. Each action becomes a ``ConnectionTool`` row on the
connection (``source="native"``), so it goes through exactly the same path as
an MCP or custom-API tool: the connection's Tools tab, per-agent rules, the
run's tool list, policy (allow / ask / auto / deny), the approval card and the
audit trail. Nothing here decides whether a call may run; the policy layer
does that before :meth:`ConnectorActionsMixin.acall_tool` is ever reached.

What each action declares:

- ``effect``: ``modify`` (changes the user's own state, can be undone),
  ``external`` (others see it, cannot be taken back) or ``destructive``.
  The effect sets the tool's default and which policies an admin may pick.
- ``required_scopes``: the permissions the token must carry (any one of each
  inner tuple). A token that lacks them gets a clear refusal, and the Tools
  tab shows what is missing.
- ``preview(args)``: one human-readable line for the approval card.

Writes are never retried: a dropped connection after the request left may
mean it already ran (Graph has no idempotency keys).
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, ClassVar, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

EFFECT_READ = "read"
EFFECT_MODIFY = "modify"
EFFECT_EXTERNAL = "external"
EFFECT_DESTRUCTIVE = "destructive"
EFFECTS = (EFFECT_READ, EFFECT_MODIFY, EFFECT_EXTERNAL, EFFECT_DESTRUCTIVE)

# (enabled on the connection, policy) a newly discovered tool starts with.
EFFECT_DEFAULTS: Dict[str, Tuple[bool, str]] = {
    EFFECT_READ: (True, "allow"),
    EFFECT_MODIFY: (False, "ask"),
    EFFECT_EXTERNAL: (False, "ask"),
    EFFECT_DESTRUCTIVE: (False, "deny"),
}

# Policies an admin, an agent or a user may choose, by effect. This table is
# the one source: the API validates against it and returns it with every tool
# (``allowed_policies``), so the connection's Tools tab, the agent's Tools
# panel, personal preferences and the approval card all offer the same set.
#
# ``auto`` hands the decision to the tool-call judge, which has three
# outcomes: run, ask the user, refuse (app/services/tool_call_review.py).
#   - external (others see it, cannot be taken back): the judge may run a call
#     the user explicitly asked for; an unsolicited one is put to the user.
#   - destructive: never runs silently, so there is no ``allow``; under
#     ``auto`` the judge may refuse or escalate, never approve on its own.
ALLOWED_POLICIES: Dict[str, Tuple[str, ...]] = {
    EFFECT_READ: ("allow", "ask", "auto", "deny"),
    EFFECT_MODIFY: ("allow", "ask", "auto", "deny"),
    EFFECT_EXTERNAL: ("allow", "ask", "auto", "deny"),
    EFFECT_DESTRUCTIVE: ("ask", "auto", "deny"),
}

# Effects whose ``auto`` verdict "run" still goes to a person.
AUTO_NEVER_APPROVES = frozenset({EFFECT_DESTRUCTIVE})


def allowed_policies(effect: Optional[str]) -> Tuple[str, ...]:
    return ALLOWED_POLICIES.get(effect or "", ALLOWED_POLICIES[EFFECT_READ])


def effect_from_hints(metadata: Any) -> Optional[str]:
    """An MCP tool's effect from its annotations (readOnlyHint / destructiveHint)."""
    hints = (metadata or {}).get("annotations") if isinstance(metadata, dict) else None
    if not isinstance(hints, dict):
        return None
    if hints.get("readOnlyHint") is True:
        return EFFECT_READ
    if hints.get("destructiveHint") is True:
        return EFFECT_DESTRUCTIVE
    if hints.get("openWorldHint") is True:
        return EFFECT_EXTERNAL
    if hints.get("readOnlyHint") is False:
        return EFFECT_MODIFY
    return None


class ActionError(Exception):
    """A refusal or failure to report back to the agent as-is."""


@dataclass(frozen=True)
class ConnectorAction:
    name: str
    description: str
    effect: str
    input_schema: Dict[str, Any]
    # Each inner tuple is satisfied by any one of its scopes.
    required_scopes: Tuple[Tuple[str, ...], ...] = ()
    # Method on the client: (self, **arguments) -> dict (the result payload).
    handler: str = ""
    preview: Callable[[Dict[str, Any]], str] = field(default=lambda args: "")
    # Whether a new connection starts with this action on. None: the effect's
    # default (EFFECT_DEFAULTS). A read action that needs permissions beyond
    # the connector's own sign-in starts off, so turning it on is the admin's
    # decision to ask for them.
    default_enabled: Optional[bool] = None
    # Whether the result is saved with the report as a file, like any tool
    # result. False for reads of the user's private content (a meeting
    # transcript read with their own token): the agent sees it, but no copy is
    # left for anyone the report is shared with to open.
    keep_copy: bool = True

    def scope_names(self) -> List[str]:
        return [alts[0] for alts in self.required_scopes]

    def defaults(self) -> Tuple[bool, str]:
        """(enabled, policy) for a newly discovered row of this action."""
        enabled, policy = EFFECT_DEFAULTS[self.effect]
        return (enabled if self.default_enabled is None else self.default_enabled), policy

    def to_tool(self) -> Dict[str, Any]:
        """The ConnectionTool shape (name/description/schemas + metadata)."""
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
            "effect": self.effect,
            "metadata": {
                "native": True,
                "effect": self.effect,
                "required_scopes": [list(a) for a in self.required_scopes],
                **({} if self.keep_copy else {"keep_copy": False}),
                "annotations": {
                    "readOnlyHint": self.effect == EFFECT_READ,
                    "destructiveHint": self.effect == EFFECT_DESTRUCTIVE,
                    "openWorldHint": self.effect == EFFECT_EXTERNAL,
                },
            },
        }


def _jwt_claims(token: Optional[str]) -> Dict[str, Any]:
    """The unverified claims of a JWT — only to read which scopes it carries.

    Never used to authorize anything: the API verifies the token itself; this
    only lets BOW explain a missing permission before (or instead of) a 403.
    """
    if not token or token.count(".") < 2:
        return {}
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload.encode()))
    except Exception:
        return {}


def scopes_in_token(token: Optional[str]) -> Optional[set]:
    """Delegated ``scp`` and app ``roles`` of a token; None when unreadable
    (an opaque token — permissions unknown, so nothing is refused up front)."""
    claims = _jwt_claims(token)
    if not claims:
        return None
    out = set(str(claims.get("scp") or "").split())
    roles = claims.get("roles")
    if isinstance(roles, list):
        out |= {str(r) for r in roles}
    return out


def missing_scopes(action: ConnectorAction, granted: Optional[Iterable[str]]) -> List[str]:
    if granted is None:
        return []
    have = {g.lower() for g in granted}
    return [alts[0] for alts in action.required_scopes if not any(a.lower() in have for a in alts)]


class ConnectorActionsMixin:
    """Gives a built-in client the tool-provider surface execute_mcp calls."""

    actions: ClassVar[Sequence[ConnectorAction]] = ()

    @classmethod
    def action_by_name(cls, name: str) -> Optional[ConnectorAction]:
        return next((a for a in cls.actions if a.name == name), None)

    @classmethod
    def action_tools(cls) -> List[Dict[str, Any]]:
        return [a.to_tool() for a in cls.actions]

    def granted_scopes(self) -> Optional[set]:
        token = getattr(self, "access_token", None)
        return scopes_in_token(token)

    def missing_scopes_message(self, missing: List[str]) -> str:
        """What the agent is told when the sign-in lacks an action's scope."""
        return (
            f"The connection's Microsoft sign-in does not include {', '.join(missing)}. "
            "An admin must grant it in the Entra app registration, then the user signs in again "
            "from the connection's Tools tab."
        )

    def call_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        action = self.action_by_name(tool_name)
        if action is None:
            return {"success": False, "error": f"Unknown action '{tool_name}'.", "content_type": "text"}
        try:
            # Mint (or read) the token first, so the permission check sees it.
            if hasattr(self, "_token"):
                self._token()
            missing = missing_scopes(action, self.granted_scopes())
            if missing:
                # Its own code, so the chat can say "a permission is missing"
                # (and which) rather than a generic refusal.
                return {"success": False, "error": self.missing_scopes_message(missing), "content_type": "text",
                        "error_code": "missing_scopes", "missing_scopes": missing}
            data = getattr(self, action.handler)(**(arguments or {}))
            return {"success": True, "data": data,
                    "content_type": "text" if isinstance(data, str) else "json", "error": None}
        except ActionError as e:
            return {"success": False, "error": str(e), "content_type": "text", "error_code": "refused"}
        except TypeError as e:
            return {"success": False, "error": f"Invalid arguments for {tool_name}: {e}", "content_type": "text"}
        except Exception as e:  # surfaced to the agent, never retried
            logger.warning("connector action %s failed: %s", tool_name, e)
            from app.services.unconfirmed_writes import delivery_unknown
            if action.effect != EFFECT_READ and delivery_unknown(e):
                # The request left and no answer came back: the provider may
                # have acted. Reported as its own outcome so nothing (the
                # runner, the planner) sends it a second time.
                return {"success": False, "content_type": "text", "error_code": "delivery_unknown",
                        "error": f"{tool_name}: no answer from the provider ({type(e).__name__}); "
                                 "the request may already have been carried out."}
            return {"success": False, "error": f"{tool_name} failed: {e}", "content_type": "text"}

    async def acall_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        return await asyncio.to_thread(self.call_tool, tool_name, arguments)


def client_actions(client_cls) -> Sequence[ConnectorAction]:
    return getattr(client_cls, "actions", ()) or ()


# Kept explicit (not discovered by importing every client): adding actions to a
# connector means adding its type here, next to the client change.
_ACTION_TYPES_HINT = {"outlook_mail", "teams_messages", "gitlab", "exchange_onprem"}


def actions_for_type(conn_type: str) -> Sequence[ConnectorAction]:
    if conn_type == "outlook_mail":
        from app.data_sources.clients.graph_mail_client import GraphMailClient
        return client_actions(GraphMailClient)
    if conn_type == "teams_messages":
        from app.data_sources.clients.graph_teams_client import GraphTeamsClient
        return client_actions(GraphTeamsClient)
    if conn_type == "gitlab":
        from app.data_sources.clients.gitlab_client import GitLabClient
        return client_actions(GitLabClient)
    if conn_type == "exchange_onprem":
        from app.data_sources.clients.exchange_onprem_client import ExchangeOnpremClient
        return client_actions(ExchangeOnpremClient)
    return ()


NATIVE_ACTION_TYPES = frozenset(_ACTION_TYPES_HINT)

# Tool providers whose whole tool list is these built-in actions (defined in
# code, no discovery call): their rows are kept by sync_native_actions, so the
# tools exist — reads on, writes off — before anyone signs in.
NATIVE_TOOL_PROVIDER_TYPES = frozenset({"gitlab"})

# Connection types whose ConnectionTool rows the agent may call through
# execute_mcp: external tool providers plus built-in connectors with actions.
TOOL_PROVIDER_TYPES = ("mcp", "custom_api", "remote_ssh", "remote_smb", "gitlab")
CALLABLE_TOOL_CONNECTION_TYPES = TOOL_PROVIDER_TYPES + tuple(sorted(NATIVE_ACTION_TYPES - set(TOOL_PROVIDER_TYPES)))
