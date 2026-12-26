"""Who sees the detail of a decision step.

A decision step (``ToolExecution.kind == "decision"``) records every question
asked, the probability of each answer and the model that answered. That is
what an admin needs to tune a rule, and what someone probing a rule should
not get: a list of the organization's checks with a score for each attempt.

So the conversation gets a public projection: no probabilities, no model
name, no checks that did not match, and of an organization's own checks only
the ones it chose to show. The full record is served to the trace of someone
who administers the organization's AI settings or its harnesses.

Per request, like code visibility (app/core/code_visibility.py): nothing set
means the public projection.
"""
from contextvars import ContextVar
from typing import Any, Optional

_detail_visible: ContextVar[bool] = ContextVar("decision_detail_visible", default=False)

# Never sent with the public projection, at any depth.
_HIDDEN_KEYS = frozenset({
    "probability", "probabilities", "confidence", "decision_model", "latency_ms", "yes_at",
    "stop_below", "clear_below", "threshold", "options", "asked", "min_confidence", "answered_by", "answered_by_kind",
    "answered_by_fallback", "answerers", "by_rule",
})


def set_decision_detail_visible(allowed: bool) -> None:
    _detail_visible.set(bool(allowed))


def decision_detail_visible() -> bool:
    return bool(_detail_visible.get())


async def may_see_decision_detail(db: Any, user: Any, organization: Any) -> bool:
    """Whether ``user`` may see the full record: the people who write the
    rules (organization AI settings, or every harness)."""
    try:
        from app.core.permission_resolver import resolve_permissions
        resolved = await resolve_permissions(db, str(user.id), str(organization.id))
        return bool(resolved.has_org_permission("manage_settings") or resolved.has_org_permission("manage_harnesses"))
    except Exception:
        return False


async def allow_decision_detail_for(db: Any, user: Any, organization: Any) -> bool:
    """Set this request's answer for ``user`` (see may_see_decision_detail)."""
    allowed = await may_see_decision_detail(db, user, organization)
    set_decision_detail_visible(allowed)
    return allowed


def _strip(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _strip(v) for k, v in value.items() if k not in _HIDDEN_KEYS}
    if isinstance(value, list):
        return [_strip(v) for v in value]
    return value


def public_result(result: Optional[dict]) -> dict:
    """What the conversation is given of a decision step's ``result_json``."""
    if not isinstance(result, dict):
        return {}
    out = _strip(result)
    if result.get("decision") == "custom":
        shown = [
            {k: c[k] for k in ("question", "action", "target", "applied") if c.get(k) is not None}
            for c in (result.get("checks") or [])
            if isinstance(c, dict) and c.get("yes") and c.get("show")
        ]
        out["checks"] = shown
        # With nothing to show there is nothing to render: a blocked run is
        # just its message.
        out["changed"] = bool(shown)
        out["stopped"] = bool(result.get("stopped")) and any(c.get("action") == "block" for c in shown)
    return out
