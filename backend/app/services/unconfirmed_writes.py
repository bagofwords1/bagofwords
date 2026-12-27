"""Calls that may have reached the provider without a confirmed answer.

A send, post or other non-read call is dispatched once. When its answer never
arrives (a timeout after the request left, a dropped connection, the run's
own watchdog cancelling the wait), the provider may already have acted:
Microsoft Graph, Slack-style webhooks and most REST APIs have no idempotency
key, so sending the same request again can deliver the message twice.

This registry remembers such calls for a while. The same call (same
connection, tool and arguments, in the same conversation) is then never
sent again automatically: the tool-policy layer puts it to a person, or
refuses it when nobody is there to answer (``execute_mcp._enforce_policy``).

In-process and bounded: an automatic retry happens in the process that made
the first attempt (the runner's retry, the planner's next step), which is the
case this exists for. A later turn handled by another worker is a new request
from the user and goes through the normal policy.
"""

import hashlib
import json
import time
from typing import Any, Dict, Optional

_TTL_SECONDS = 30 * 60
_MAX_ENTRIES = 2000
# key -> (expires_at monotonic, state). state: "in_flight" | "unknown"
_entries: Dict[str, tuple] = {}


def call_key(organization_id: Any, scope_id: Any, connection_id: Any, tool_name: str, arguments: Any) -> str:
    """Stable digest of one call within a conversation (``scope_id``)."""
    try:
        args = json.dumps(arguments or {}, sort_keys=True, default=str, ensure_ascii=False)
    except Exception:
        args = str(arguments)
    raw = "\x1f".join([str(organization_id or ""), str(scope_id or ""), str(connection_id or ""), tool_name or "", args])
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()


def _prune(now: float) -> None:
    if len(_entries) < _MAX_ENTRIES:
        expired = [k for k, (exp, _) in _entries.items() if exp <= now]
    else:
        expired = [k for k, (exp, _) in _entries.items() if exp <= now] or sorted(
            _entries, key=lambda k: _entries[k][0])[: _MAX_ENTRIES // 10]
    for k in expired:
        _entries.pop(k, None)


def begin(key: str) -> None:
    """The request is about to leave. Until ``settle`` it counts as unconfirmed,
    so a call cancelled mid-flight is remembered too."""
    now = time.monotonic()
    _prune(now)
    _entries[key] = (now + _TTL_SECONDS, "in_flight")


def mark_unknown(key: str) -> None:
    """The request left and no answer came back."""
    _entries[key] = (time.monotonic() + _TTL_SECONDS, "unknown")


def settle(key: str) -> None:
    """The provider answered (success or a definite refusal): nothing pending."""
    _entries.pop(key, None)


def pending(key: str) -> Optional[str]:
    """``in_flight`` / ``unknown`` when an earlier identical call has no
    confirmed answer, else None."""
    entry = _entries.get(key)
    if entry is None:
        return None
    if entry[0] <= time.monotonic():
        _entries.pop(key, None)
        return None
    return entry[1]


def clear() -> None:
    _entries.clear()


# Exceptions that mean "the request may have left and the answer was lost".
# A failure to connect (the request never left) is not one of them.
_NOT_SENT_NAMES = ("ConnectError", "ConnectTimeout", "PoolTimeout", "ConnectionRefusedError",
                   "ProxyError", "UnsupportedProtocol", "InvalidURL", "LocalProtocolError")
_UNKNOWN_NAMES = ("ReadTimeout", "WriteTimeout", "ReadError", "WriteError", "RemoteProtocolError",
                  "TimeoutException", "TimeoutError", "CancelledError", "ConnectionResetError",
                  "BrokenPipeError", "IncompleteRead", "ChunkedEncodingError", "ServerDisconnectedError",
                  "ClosedResourceError", "BrokenResourceError")


def delivery_unknown(exc: BaseException) -> bool:
    """True when ``exc`` leaves it open whether the provider received the request."""
    seen = set()
    cur: Optional[BaseException] = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        names = {c.__name__ for c in type(cur).__mro__}
        if names & set(_NOT_SENT_NAMES):
            return False
        if names & set(_UNKNOWN_NAMES):
            return True
        cur = cur.__cause__ or cur.__context__
    return False
