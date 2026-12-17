"""Context profiles: settings validation and the overview the settings pages show.

The policy itself lives in app/ai/context_profiles.py.
"""

from __future__ import annotations

import json
import logging
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

from fastapi import HTTPException

from app.ai import context_profiles as cp

logger = logging.getLogger(__name__)

@lru_cache(maxsize=1)
def _builtin_catalog() -> Tuple[Tuple[str, str, str, Optional[str], Tuple[str, ...]], ...]:
    """(name, description, schema json, summary, modes) of every built-in tool."""
    from app.ai.registry import ToolRegistry

    rows = []
    for m in ToolRegistry().list_tools():
        # Browser tools come and go with a verification step, submit_* tools
        # belong to their list, MCP tools have their own setting (Tools max).
        if cp.is_unshaped(m.name):
            continue
        rows.append((
            m.name,
            m.description or "",
            json.dumps(m.input_schema or {}, sort_keys=True),
            getattr(m, "summary", None),
            tuple(getattr(m, "allowed_modes", None) or ()),
        ))
    rows.sort(key=lambda r: r[0])
    return tuple(rows)


def builtin_tool_names() -> frozenset:
    return frozenset(r[0] for r in _builtin_catalog())


def _chat_rows():
    return [r for r in _builtin_catalog() if not r[4] or "chat" in r[4]]


def _tokens(text: str) -> int:
    return max(1, len(text) // 4)


def validate_settings_update(key: str, stored: Any, incoming: Any) -> Any:
    """Normalize an admin update of ``context_profile`` or
    ``context_tool_overrides``; HTTP 400 with the reason when it is wrong."""
    if key == cp.ORG_PROFILE_KEY:
        choice = cp.normalize_choice(incoming)
        if choice is None:
            raise HTTPException(status_code=400, detail="context_profile must be auto, slim, compact or regular.")
        return choice

    if not isinstance(incoming, dict):
        raise HTTPException(status_code=400, detail="context_tool_overrides must be an object of tool name to always, off or default.")
    known = builtin_tool_names()
    merged: Dict[str, str] = dict(cp.clean_overrides(stored if isinstance(stored, dict) else {}))
    for name, value in incoming.items():
        if not isinstance(name, str) or name not in known:
            raise HTTPException(status_code=400, detail=f"Unknown tool: {name}.")
        v = value.strip().lower() if isinstance(value, str) else None
        if v in (None, "", "default"):
            merged.pop(name, None)
            continue
        if v not in cp.OVERRIDE_VALUES:
            raise HTTPException(status_code=400, detail=f"{name}: the override must be always, off or default.")
        if v == cp.OFF and name in cp.LOCKED_TOOLS:
            raise HTTPException(status_code=400, detail=f"{name} is a core tool and cannot be switched off.")
        merged[name] = v
    return dict(sorted(merged.items()))


@lru_cache(maxsize=64)
def _estimate(profile: str, overrides_key: Tuple[Tuple[str, str], ...], legacy_defer: bool) -> Dict[str, int]:
    """Fixed tokens per call for a chat turn in ``profile``: the system prompt
    plus every native tool definition, with every built-in tool the org could
    have (an upper bound: connection tools only appear with their connection)."""
    from app.ai.agents.planner.prompt_builder_v3 import PromptBuilderV3
    from app.ai.tools.deferred_tools import mark_deferred
    from app.schemas.ai.planner import PlannerInput, ToolDescriptor

    rows = _chat_rows()
    names = [r[0] for r in rows]
    shaping = cp.shape_tools(names, profile=profile, mode="chat", overrides=dict(overrides_key),
                             legacy_defer_enabled=legacy_defer)
    catalog = [
        ToolDescriptor(name=n, description=d, schema=json.loads(sj), summary=sm)
        for (n, d, sj, sm, _m) in rows if n not in shaping.off
    ]
    for t in catalog:
        t.conditional = t.name in shaping.conditional
    available = {t.name for t in catalog} | set(cp.UNSHAPED_TOOLS)
    mark_deferred(catalog, shaping.deferred | shaping.conditional, available)
    pi = PlannerInput(
        user_message="", organization_name="Organization", organization_ai_analyst_name="Analyst",
        tool_catalog=catalog, context_profile=None if profile == cp.REGULAR else profile,
    )
    built = PromptBuilderV3.build(pi)
    system = _tokens(built.system)
    tools = _tokens(json.dumps(built.tools))
    return {"system": system, "tools": tools, "total": system + tools, "native_tools": len(built.tools)}


def estimate(profile: str, overrides: Dict[str, str], legacy_defer: bool = False) -> Dict[str, int]:
    try:
        return dict(_estimate(profile, tuple(sorted(cp.clean_overrides(overrides).items())), bool(legacy_defer)))
    except Exception:
        logger.warning("context profile estimate failed for %s", profile, exc_info=True)
        return {"system": 0, "tools": 0, "total": 0, "native_tools": 0}


def overview(organization_settings) -> Dict[str, Any]:
    """What the AI settings page and the model card show."""
    from app.ai.tools.deferred_tools import CONDITIONAL, builtin_deferral_enabled, short_description

    overrides = cp.org_overrides(organization_settings)
    # Regular is today's behaviour, which includes the org's own
    # defer_builtin_tools setting.
    legacy_defer = builtin_deferral_enabled(organization_settings)
    tools: List[Dict[str, Any]] = []
    for (name, desc, schema_json, summary, modes) in _chat_rows():
        tier = cp.tool_tier(name)
        tools.append({
            "name": name,
            "tier": tier,
            "conditional": name in CONDITIONAL,
            "locked": name in cp.LOCKED_TOOLS,
            "tokens": _tokens(desc) + _tokens(schema_json),
            "summary": short_description(desc, summary),
            "override": overrides.get(name, "default"),
            "states": {
                p: _state(name, p, overrides, legacy_defer) for p in cp.PROFILES
            },
        })
    return {
        "organization_profile": cp.org_choice(organization_settings),
        "profiles": {p: estimate(p, overrides, legacy_defer) for p in cp.PROFILES},
        "auto": {"slim_below": cp.AUTO_SLIM_BELOW, "compact_below": cp.AUTO_COMPACT_BELOW},
        "tools": tools,
    }


def _state(name: str, profile: str, overrides: Dict[str, str], legacy_defer: bool = False) -> str:
    """native | searchable | conditional | off for one tool in a chat turn."""
    s = cp.shape_tools([name], profile=profile, mode="chat", overrides=overrides,
                       legacy_defer_enabled=legacy_defer)
    if name in s.off:
        return "off"
    if name in s.conditional:
        return "conditional"
    if name in s.deferred:
        return "searchable"
    return "native"


def model_resolution(model, organization_settings) -> Dict[str, Any]:
    r = cp.resolve(model, organization_settings)
    return {"choice": cp.model_choice(model), "profile": r.profile, "source": r.source}
