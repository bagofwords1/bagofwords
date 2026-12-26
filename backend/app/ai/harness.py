"""Harness: which AI settings a named harness may change, and how a run sees them.

A harness (app/models/harness.py) is a set of overrides over the
organization's AI settings. This module holds the two pure parts:

- ``CATALOG``: the settings a harness may change, with their type and bounds.
  A setting is listed only when the value a run reads actually comes from the
  settings object the agent is given, so that an override is not silently
  ignored. Settings read elsewhere (the PII policy, the tool permission mode,
  model routing) are deliberately absent until they are wired through.
- ``HarnessSettings``: wraps the organization's settings for one run.
  ``get_config`` answers a listed key with the harness's value and everything
  else with the organization's. The wrapped row is never modified.

Prompt rate limits are the one group enforced before an agent exists
(app/services/rate_limit_service.py); ``rate_limit_overrides`` hands the
harness's values to that check.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Iterable, Any, Dict, List, Mapping, Optional, Tuple

BOOL = "boolean"
INT = "integer"
CHOICE = "choice"
TEXT = "text"

GROUP_DECISIONS = "decisions"
GROUP_CONTEXT = "context"
GROUP_LOOP = "loop"
GROUP_SUB_AGENTS = "sub_agents"
GROUP_BEHAVIOUR = "behaviour"
GROUP_SAFETY = "safety"
GROUP_LIMITS = "limits"
GROUPS: Tuple[str, ...] = (
    GROUP_DECISIONS, GROUP_CONTEXT, GROUP_LOOP, GROUP_SUB_AGENTS,
    GROUP_BEHAVIOUR, GROUP_SAFETY, GROUP_LIMITS,
)


@dataclass(frozen=True)
class Setting:
    key: str
    group: str
    type: str
    minimum: Optional[int] = None
    maximum: Optional[int] = None
    choices: Tuple[str, ...] = ()
    # 0 means "no limit" (rate limits), shown as an empty field.
    zero_is_unlimited: bool = False
    # Text settings: the longest value accepted.
    max_length: Optional[int] = None
    # Safety and limit settings have a strict direction (STRICT_*): a harness
    # may tighten them freely, loosening takes an organization admin, and when
    # several harnesses apply to a run the strictest value is used.
    strict: Optional[str] = None
    # The value names something the editor offers in a picker.
    picker: Optional[str] = None


STRICT_OFF = "off"      # a switch: off is the strict side
STRICT_LOWER = "lower"  # a number: lower is stricter; 0 = unlimited is the loosest
STRICT_ORDER = "order"  # a choice: later in ``choices`` is stricter

# Organization setting holding the keys an admin locked: no harness changes them.
LOCKS_KEY = "harness_locked_settings"


def _i(key: str, group: str, lo: int, hi: int, **kw) -> Setting:
    return Setting(key=key, group=group, type=INT, minimum=lo, maximum=hi, **kw)


def _b(key: str, group: str, **kw) -> Setting:
    return Setting(key=key, group=group, type=BOOL, **kw)


_SETTINGS: Tuple[Setting, ...] = (
    _b("enable_prehook_decisions", GROUP_DECISIONS),
    # When each decision runs (app.ai.prehook.ACTIONS).
    Setting("decision_choose_model", GROUP_DECISIONS, CHOICE, choices=("off", "turn", "step")),
    Setting("decision_pick_agents", GROUP_DECISIONS, CHOICE, choices=("off", "turn", "step")),
    Setting("decision_load_instructions", GROUP_DECISIONS, CHOICE, choices=("off", "turn", "step")),
    Setting("decision_saved_query", GROUP_DECISIONS, CHOICE, choices=("off", "turn")),
    Setting("decision_clean_context", GROUP_DECISIONS, CHOICE, choices=("off", "turn", "step")),
    # The decision model this harness's decisions are answered by.
    Setting("default_decision_model_id", GROUP_DECISIONS, TEXT, max_length=36, picker="decision_model"),
    Setting("decision_guard", GROUP_DECISIONS, CHOICE, choices=("off", "turn", "step")),
    Setting("decision_guard_condition", GROUP_DECISIONS, TEXT, max_length=500),

    Setting("context_profile", GROUP_CONTEXT, CHOICE, choices=("auto", "slim", "compact", "regular")),
    _b("defer_builtin_tools", GROUP_CONTEXT),
    _b("smart_instructions_on_demand", GROUP_CONTEXT),
    _i("max_instructions_in_context", GROUP_CONTEXT, 1, 500),
    _i("top_k_schema", GROUP_CONTEXT, 1, 200),
    _i("top_k_schema_columns", GROUP_CONTEXT, 1, 500),
    _i("top_k_metadata_resources", GROUP_CONTEXT, 0, 200),
    _i("agent_roster_top_k", GROUP_CONTEXT, 1, 100),

    _i("agent_max_steps", GROUP_LOOP, 1, 500),
    _i("agent_loop_retries", GROUP_LOOP, 0, 10),
    _i("limit_code_retries", GROUP_LOOP, 0, 10),
    _i("ai_tool_concurrency", GROUP_LOOP, 1, 16),
    _i("query_timeout_seconds", GROUP_LOOP, 5, 3600),

    _b("enable_sub_agents", GROUP_SUB_AGENTS),
    Setting("sub_agent_posture", GROUP_SUB_AGENTS, CHOICE, choices=("proactive", "explicit")),
    _i("sub_agent_max_steps", GROUP_SUB_AGENTS, 1, 200),
    _i("sub_agent_max_per_wave", GROUP_SUB_AGENTS, 1, 10),

    _b("enable_follow_ups", GROUP_BEHAVIOUR),
    _b("enable_llm_judgement", GROUP_BEHAVIOUR),
    _b("enable_background_tools", GROUP_BEHAVIOUR),

    _b("enable_web_fetch", GROUP_SAFETY, strict=STRICT_OFF),
    _b("enable_sandbox_web_fetch", GROUP_SAFETY, strict=STRICT_OFF),
    _b("enable_sandbox_browser", GROUP_SAFETY, strict=STRICT_OFF),
    # Loosest first: "no" never requires confinement, "yes" always does.
    Setting("landlock", GROUP_SAFETY, CHOICE, choices=("no", "default", "yes"), strict=STRICT_ORDER),
    _i("limit_row_count", GROUP_SAFETY, 1, 1_000_000, strict=STRICT_LOWER),

    _i("prompt_rate_limit_per_minute", GROUP_LIMITS, 0, 1_000_000, zero_is_unlimited=True, strict=STRICT_LOWER),
    _i("prompt_rate_limit_per_hour", GROUP_LIMITS, 0, 1_000_000, zero_is_unlimited=True, strict=STRICT_LOWER),
    _i("prompt_rate_limit_per_day", GROUP_LIMITS, 0, 1_000_000, zero_is_unlimited=True, strict=STRICT_LOWER),
)
CATALOG: Dict[str, Setting] = {s.key: s for s in _SETTINGS}

RATE_LIMIT_WINDOWS = {
    "minute": "prompt_rate_limit_per_minute",
    "hour": "prompt_rate_limit_per_hour",
    "day": "prompt_rate_limit_per_day",
}


class HarnessConfigError(ValueError):
    """A harness config names an unknown setting or a value outside its bounds."""

    def __init__(self, key: str, message: str):
        super().__init__(f"{key}: {message}")
        self.key = key
        self.message = message


def clean_value(setting: Setting, value: Any) -> Any:
    """``value`` as the setting's type, or HarnessConfigError."""
    if setting.type == BOOL:
        if isinstance(value, bool):
            return value
        raise HarnessConfigError(setting.key, "must be true or false")
    if setting.type == INT:
        # bool is an int in Python; "true" is not a number of steps.
        if isinstance(value, bool) or not isinstance(value, int):
            raise HarnessConfigError(setting.key, "must be a whole number")
        if setting.minimum is not None and value < setting.minimum:
            raise HarnessConfigError(setting.key, f"must be at least {setting.minimum}")
        if setting.maximum is not None and value > setting.maximum:
            raise HarnessConfigError(setting.key, f"must be at most {setting.maximum}")
        return value
    if setting.type == CHOICE:
        if isinstance(value, str) and value in setting.choices:
            return value
        raise HarnessConfigError(setting.key, "must be one of: " + ", ".join(setting.choices))
    if setting.type == TEXT:
        if not isinstance(value, str):
            raise HarnessConfigError(setting.key, "must be text")
        value = value.strip()
        if setting.max_length is not None and len(value) > setting.max_length:
            raise HarnessConfigError(setting.key, f"must be at most {setting.max_length} characters")
        return value
    raise HarnessConfigError(setting.key, "unsupported setting type")


def clean_config(config: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """A harness config with every key known and every value valid.

    A key set to None is dropped: None means "follow the organization"."""
    out: Dict[str, Any] = {}
    for key, value in (config or {}).items():
        setting = CATALOG.get(key)
        if setting is None:
            raise HarnessConfigError(str(key), "is not a setting a harness can change")
        if value is None:
            continue
        out[key] = clean_value(setting, value)
    return out


def effective_overrides(config: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """The overrides to apply at run time. Unlike ``clean_config`` this never
    raises: a stored key that is no longer in the catalog, or a value that no
    longer validates, is skipped so an old harness cannot break a run."""
    out: Dict[str, Any] = {}
    for key, value in (config or {}).items():
        setting = CATALOG.get(key)
        if setting is None or value is None:
            continue
        try:
            out[key] = clean_value(setting, value)
        except HarnessConfigError:
            continue
    return out


# ── strictness: tighten-only, and the strictest of several harnesses ──────

def _strictness(setting: Setting, value: Any) -> Optional[float]:
    """A number that grows as ``value`` gets stricter; None when the value
    cannot be ranked (not a strict setting, or not a value of its type)."""
    if setting.strict == STRICT_OFF:
        return (0.0 if value else 1.0) if isinstance(value, bool) else None
    if setting.strict == STRICT_LOWER:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        if setting.zero_is_unlimited and value <= 0:
            return float("-inf")
        return -float(value)
    if setting.strict == STRICT_ORDER:
        return float(setting.choices.index(value)) if value in setting.choices else None
    return None


def is_looser(setting: Setting, base: Any, value: Any) -> bool:
    """True when ``value`` is less strict than ``base``. An unrankable pair is
    not looser: the type check, not this, refuses a wrong value."""
    a, b = _strictness(setting, base), _strictness(setting, value)
    return a is not None and b is not None and b < a


def stricter(setting: Setting, a: Any, b: Any) -> Any:
    """The stricter of two values; the one that can be ranked when only one can."""
    sa, sb = _strictness(setting, a), _strictness(setting, b)
    if sa is None:
        return b if sb is not None else a
    if sb is None:
        return a
    return b if sb > sa else a


def strictest(configs: Iterable[Optional[Mapping[str, Any]]]) -> Dict[str, Any]:
    """For every strict setting any of ``configs`` sets: its strictest value.
    The floor a run cannot go under when these harnesses also apply to it."""
    out: Dict[str, Any] = {}
    for config in configs:
        for key, value in effective_overrides(config).items():
            setting = CATALOG[key]
            if not setting.strict:
                continue
            out[key] = stricter(setting, out[key], value) if key in out else value
    return out


def locked_keys(base_settings: Any) -> set:
    """The settings the organization's admins locked: no harness changes them."""
    try:
        cfg = base_settings.get_config(LOCKS_KEY) if base_settings is not None else None
        value = getattr(cfg, "value", cfg)
    except Exception:
        return set()
    return {str(k) for k in value if str(k) in CATALOG} if isinstance(value, (list, tuple, set)) else set()


def rate_limit_overrides(config: Optional[Mapping[str, Any]]) -> Dict[str, int]:
    """``{window: limit}`` for the prompt rate limits this harness sets. A
    window it sets to 0 is present with 0: the harness lifts that limit."""
    overrides = effective_overrides(config)
    return {window: int(overrides[key]) for window, key in RATE_LIMIT_WINDOWS.items() if key in overrides}


def _is_locked(feature: Any) -> bool:
    state = getattr(feature, "state", None)
    return getattr(state, "value", state) == "locked"


class HarnessSettings:
    """The organization's settings as one run under a harness sees them.

    Stands in for the ``OrganizationSettings`` row the agent is given:
    ``get_config`` and ``config`` answer with the harness's value for the
    settings it changes, and every other attribute is the row's own. A setting
    the deployment or licence has locked keeps the locked value.
    """

    def __init__(self, base: Any, *, harness_id: str, harness_name: str,
                 config: Optional[Mapping[str, Any]], floors: Optional[Mapping[str, Any]] = None):
        self._base = base
        self.harness_id = str(harness_id)
        self.harness_name = harness_name
        locked = locked_keys(base)
        # A locked setting is the organization's, whatever the harness stored.
        overrides = {k: v for k, v in effective_overrides(config).items() if k not in locked}
        # ``floors``: the strictest values of the other harnesses that apply to
        # this run (its agents' harnesses). A strict setting never goes under them.
        for key, floor in (floors or {}).items():
            setting = CATALOG.get(key)
            if setting is None or not setting.strict or key in locked:
                continue
            current = overrides[key] if key in overrides else getattr(self._base_feature(key), "value", None)
            value = stricter(setting, current, floor)
            if key in overrides or value != current:
                overrides[key] = value
        self._overrides = overrides
        self._merged_config: Optional[dict] = None

    @property
    def overrides(self) -> Dict[str, Any]:
        return dict(self._overrides)

    def _base_feature(self, key: str, default: Any = None) -> Any:
        return self._base.get_config(key, default) if self._base is not None else default

    def get_config(self, key: str, default: Any = None) -> Any:
        if key not in self._overrides:
            return self._base_feature(key, default)
        from app.schemas.organization_settings_schema import FeatureConfig, FeatureState
        base = self._base_feature(key, None)
        if _is_locked(base):
            return base
        value = self._overrides[key]
        state = None
        if isinstance(value, bool):
            state = FeatureState.ENABLED if value else FeatureState.DISABLED
        if isinstance(base, FeatureConfig):
            update = {"value": value}
            if state is not None:
                update["state"] = state
            return base.model_copy(update=update)
        feature = FeatureConfig(value=value, name=key, description="")
        if state is not None:
            feature.state = state
        return feature

    @property
    def config(self) -> dict:
        """The stored settings dict with the harness's values written in, for
        the readers that look at the raw dict. A copy: the row's own dict is
        never touched."""
        if self._merged_config is None:
            merged = copy.deepcopy(getattr(self._base, "config", None) or {})
            for key in self._overrides:
                feature = self.get_config(key)
                merged[key] = feature.model_dump(mode="json") if hasattr(feature, "model_dump") else feature
            self._merged_config = merged
        return self._merged_config

    def __getattr__(self, name: str) -> Any:
        # Only reached for attributes this class does not define.
        return getattr(self._base, name)


# Superseded by custom decisions (a decision with the action "block"). They
# keep working where they are set; the editors stop offering them elsewhere.
RETIRED = frozenset({"decision_guard", "decision_guard_condition"})


def describe_catalog(base_settings: Any) -> List[dict]:
    """The catalog for the editor: each setting with its type, bounds and the
    organization's current value (what a harness that leaves it alone gets)."""
    out = []
    locks = locked_keys(base_settings)
    for setting in _SETTINGS:
        feature = base_settings.get_config(setting.key) if base_settings is not None else None
        out.append({
            "key": setting.key,
            "group": setting.group,
            "type": setting.type,
            "minimum": setting.minimum,
            "maximum": setting.maximum,
            "choices": list(setting.choices),
            "zero_is_unlimited": setting.zero_is_unlimited,
            "max_length": setting.max_length,
            "name": getattr(feature, "name", None) or setting.key,
            "description": getattr(feature, "description", None) or "",
            "organization_value": getattr(feature, "value", feature),
            "strict": setting.strict,
            "retired": setting.key in RETIRED,
            "picker": setting.picker,
            # "system": fixed by the deployment or licence; "organization": an
            # admin locked it for every harness.
            "lock": "system" if _is_locked(feature) else ("organization" if setting.key in locks else None),
            "locked": _is_locked(feature) or setting.key in locks,
        })
    return out
