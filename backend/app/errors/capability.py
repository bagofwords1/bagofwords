"""Why a connection tool call could not do its job, as a stable kind.

A failed call used to reach the chat as one sentence, whatever went wrong: a
missing Microsoft permission, a switched-off tool, a denied policy and an
unreachable server all read as "the tool failed", and the agent retried with
other arguments. Each kind here has a fix that is not "try again", so the
agent is told what would fix it and the chat shows it as its own state.

Kinds (``failure_kind`` on the tool output and observation):

- ``missing_scopes``: the sign-in lacks a permission the action needs.
- ``sign_in_required``: the user has not signed in to this connection, or
  the sign-in expired.
- ``connection_unavailable``: the connection is gone, off, not reachable
  from this conversation, or its server does not answer.
- ``tool_disabled``: switched off on the connection or for this agent.
- ``policy_denied``: a policy, the judge or the blocklist refused it.
- ``approval_unavailable``: it needs a person and nobody can answer here.
- ``feature_disabled``: the organization turned MCP / custom API tools off.
- ``delivery_unknown``: the request left and no answer came back.
"""

from typing import Any, Optional

MISSING_SCOPES = "missing_scopes"
SIGN_IN_REQUIRED = "sign_in_required"
CONNECTION_UNAVAILABLE = "connection_unavailable"
TOOL_DISABLED = "tool_disabled"
POLICY_DENIED = "policy_denied"
APPROVAL_UNAVAILABLE = "approval_unavailable"
FEATURE_DISABLED = "feature_disabled"
DELIVERY_UNKNOWN = "delivery_unknown"

FAILURE_KINDS = (
    MISSING_SCOPES, SIGN_IN_REQUIRED, CONNECTION_UNAVAILABLE, TOOL_DISABLED,
    POLICY_DENIED, APPROVAL_UNAVAILABLE, FEATURE_DISABLED, DELIVERY_UNKNOWN,
)

_GUIDANCE = {
    MISSING_SCOPES: (
        "This is a missing permission on the connection's sign-in, not a problem with the arguments: "
        "do not retry. Tell the user which permission is missing and that an admin must grant it, "
        "after which they sign in to the connection again."
    ),
    SIGN_IN_REQUIRED: (
        "The user is not signed in to this connection (or the sign-in expired): do not retry. "
        "Tell them to sign in to the connection, then ask again."
    ),
    CONNECTION_UNAVAILABLE: (
        "The connection could not be reached: do not retry with other arguments. "
        "Tell the user the connection is unavailable and that an admin can test it in its settings."
    ),
}

_SCOPE_WORDS = ("insufficient privileges", "insufficient_scope", "insufficient scope", "missing scope",
                "authorization_requestdenied", "erroraccessdenied", "accessdenied", "does not include",
                "required scopes", "missing permission")
_SIGN_IN_WORDS = ("sign in", "sign-in", "signed in", "not authenticated", "unauthenticated", "invalid_grant",
                  "token expired", "token has expired", "invalidauthenticationtoken", "reauth", "login required",
                  "no credentials", "credentials are required", "user credentials", "connect required",
                  "connect your account")
_UNREACHABLE_WORDS = ("connection refused", "name or service not known", "temporary failure in name resolution",
                      "nodename nor servname", "no route to host", "network is unreachable", "failed to connect",
                      "all connection attempts failed", "cannot connect", "could not connect")
_UNREACHABLE_NAMES = ("ConnectError", "ConnectTimeout", "ConnectionRefusedError", "gaierror")


def guidance_for(kind: Optional[str]) -> str:
    return _GUIDANCE.get(kind or "", "")


def classify_text(text: Any, status_code: Optional[int] = None) -> Optional[str]:
    """A failure kind from an error message and (when known) HTTP status."""
    low = str(text or "").lower()
    if any(w in low for w in _SCOPE_WORDS):
        return MISSING_SCOPES
    if status_code == 401 or any(w in low for w in _SIGN_IN_WORDS):
        return SIGN_IN_REQUIRED
    if any(w in low for w in _UNREACHABLE_WORDS):
        return CONNECTION_UNAVAILABLE
    return None


def classify_exception(exc: BaseException) -> Optional[str]:
    """A failure kind for an exception raised while calling a tool, or None
    (an ordinary failure: the arguments or the provider's own answer)."""
    seen = set()
    cur: Optional[BaseException] = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if {c.__name__ for c in type(cur).__mro__} & set(_UNREACHABLE_NAMES):
            return CONNECTION_UNAVAILABLE
        if type(cur).__name__ == "CredentialsRequiredError":
            return SIGN_IN_REQUIRED
        cur = cur.__cause__ or cur.__context__
    code = getattr(exc, "error_code", None)
    code = getattr(code, "value", code)
    if isinstance(code, str) and ("user_auth" in code or "sign_in" in code or code == "unauthorized"):
        return SIGN_IN_REQUIRED
    return classify_text(exc, getattr(exc, "status_code", None))


def classify_result(result: Any) -> Optional[str]:
    """A failure kind for a provider client's ``{"success": False, ...}``."""
    if not isinstance(result, dict):
        return None
    code = result.get("error_code")
    if code == MISSING_SCOPES or result.get("missing_scopes"):
        return MISSING_SCOPES
    if code == DELIVERY_UNKNOWN:
        return None  # handled as its own outcome by the caller
    return classify_text(result.get("error"), result.get("status_code"))
