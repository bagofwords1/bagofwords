"""Context profiles: how much fixed prompt a model is sent on every call.

Design: docs/design/model-context-profiles.md.

Every planner call carries a fixed part before any data or conversation: the
system prompt and the definition of every offered tool. A profile decides that
part only (the transcript, schemas and query rows stay budgeted by the model's
context window):

- ``regular``: today's prompt, unchanged (the org's ``defer_builtin_tools``
  switch still applies, see app.ai.tools.deferred_tools).
- ``compact``: extended tools (scheduling, email, broadcasts, sub-agents, eval
  and prompt authoring) are searchable; conditional tools join once they have
  something to act on; parameter descriptions are shortened; the artifact
  authoring guide is delivered on the first create_artifact call instead of
  sitting in every system prompt.
- ``slim``: only core tools are sent in full, standard tools are searchable,
  extended tools are off; a short system prompt that keeps every rule results
  depend on; shorter parameter descriptions; fewer columns per table.

Where it is set:

- the model: ``LLMModel.config["context_profile"]`` = auto | slim | compact |
  regular (``auto`` follows the organization);
- the organization (AI settings): ``context_profile`` = auto | slim | compact
  | regular (``auto`` picks by the model's context window), and
  ``context_tool_overrides`` = {tool: "always" | "off"} for single tools.

Precedence for a tool, strictest first: the conversation switched it off
(report.tools) -> the organization turned it Off -> the organization set it
Always on -> the model's profile tier -> the conditional rule.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, Iterable, Mapping, Optional

AUTO = "auto"
SLIM = "slim"
COMPACT = "compact"
REGULAR = "regular"
PROFILES = (SLIM, COMPACT, REGULAR)
CHOICES = (AUTO, *PROFILES)

MODEL_CONFIG_KEY = "context_profile"
ORG_PROFILE_KEY = "context_profile"
ORG_OVERRIDES_KEY = "context_tool_overrides"

ALWAYS = "always"
OFF = "off"
OVERRIDE_VALUES = (ALWAYS, OFF)

# ``auto`` at the organization picks by the model's context window. Models
# with no window recorded are treated as large (regular): nothing changes for
# them until an admin chooses.
AUTO_SLIM_BELOW = 48_000
AUTO_COMPACT_BELOW = 100_000

# ── Tool tiers ────────────────────────────────────────────────────────────
# Core: sent in full in every profile. The tools a data question needs, the
# way to read the org's instructions and skills, and the dashboard builder.
CORE_TOOLS = frozenset({
    "route_model",  # The parameter description holds per-candidate routing guidance.
    "create_data",
    "describe_entity",
    "describe_tables",
    "inspect_data",
    "clarify",
    "read_instruction",
    "search_instructions",
    "create_artifact",
    "search_agents",
    "set_report_agents",
})

# Core tools an organization cannot switch off: without them the agent cannot
# answer a data question or read the org's own definitions.
LOCKED_TOOLS = frozenset({
    "create_data",
    "describe_tables",
    "clarify",
    "read_instruction",
    "search_instructions",
})

# Infrastructure, never shaped or overridden: the search path itself, and the
# gateways whose own tools are shaped elsewhere (MCP: tools_max; lists).
UNSHAPED_TOOLS = frozenset({"search_tools", "call_tool", "execute_mcp", "submit_list"})
# Families that are not built-in tools: connector (MCP) tools, the browser
# tools, and structured-output tools. Their availability is decided where
# they are added, never by a profile or an override.
UNSHAPED_PREFIXES = ("mcp__", "submit_", "browser_")


def is_unshaped(name: str) -> bool:
    return name in UNSHAPED_TOOLS or name.startswith(UNSHAPED_PREFIXES)

# Extended: rarely used in a conversation. Searchable in compact, off in slim.
EXTENDED_TOOLS = frozenset({
    "create_scheduled_task", "edit_scheduled_task", "cancel_scheduled_task",
    "create_watch", "edit_watch",
    "wait", "cancel_wait",
    "send_email",
    "create_broadcast", "run_broadcast", "schedule_broadcast",
    "artifact_settings", "manage_artifact_resources",
    "generate_image", "write_csv",
    "request_agent_signin",
    "delete_list_rows",
    "read_artifact_activity",
    "update_branding",
    "delegate", "message_sub_agent", "read_sub_agent", "stop_sub_agent",
})

# Core in a conversation about one app (an app's own chat).
APP_CORE_TOOLS = frozenset({"read_artifact", "edit_artifact", "read_artifact_activity"})

# Sub-agent tools: the system prompt directs the model to delegate whenever
# sub-agents are on, so they are never searchable (a model told to call a tool
# it has no schema for guesses the arguments). Sent in full in compact; off in
# slim, where delegation is not offered at all.
SUB_AGENT_TOOLS = frozenset({"delegate", "message_sub_agent", "read_sub_agent", "stop_sub_agent"})

# Training mode exists to curate instructions and evals: its own tools are
# core there. Its other training tools (eval runs, saved prompts, agents,
# connections) are standard: searchable in slim, never off.
TRAINING_CORE_TOOLS = frozenset({
    "create_instruction",
    "edit_instruction",
    "create_eval",
    "search_evals",
})

# Tools whose schemas are never shortened (see shorten_schema).
FULL_SCHEMA_TOOLS = CORE_TOOLS | TRAINING_CORE_TOOLS | APP_CORE_TOOLS

# Everything else built in is standard: sent in full in compact and regular,
# searchable in slim. Unknown and new tools land here, so a new tool is never
# hidden by default.

# Conditional tools (deferred until there is something for them to act on)
# come from app.ai.tools.deferred_tools.CONDITIONAL.


def tool_tier(name: str, *, app_conversation: bool = False, mode: Optional[str] = None) -> str:
    """core | standard | extended for a built-in tool name."""
    if name in CORE_TOOLS:
        return "core"
    if mode == "training" and name in TRAINING_CORE_TOOLS:
        return "core"
    if app_conversation and name in APP_CORE_TOOLS:
        # An app conversation is about the app: reading it, its activity log
        # (the first thing to read when the user says it is broken) and
        # editing it are what the conversation is for.
        return "core"
    if name in EXTENDED_TOOLS:
        return "extended"
    return "standard"


# ── Resolution ────────────────────────────────────────────────────────────

def _cfg_value(organization_settings, key: str):
    if organization_settings is None:
        return None
    try:
        cfg = organization_settings.get_config(key)
    except Exception:
        return None
    return getattr(cfg, "value", cfg)


def normalize_choice(value: Any) -> Optional[str]:
    if isinstance(value, str) and value.strip().lower() in CHOICES:
        return value.strip().lower()
    return None


def model_choice(model) -> str:
    """The model's own setting (auto when unset)."""
    cfg = getattr(model, "config", None) or {}
    if not isinstance(cfg, Mapping):
        return AUTO
    return normalize_choice(cfg.get(MODEL_CONFIG_KEY)) or AUTO


def org_choice(organization_settings) -> str:
    return normalize_choice(_cfg_value(organization_settings, ORG_PROFILE_KEY)) or AUTO


def profile_for_window(window: Optional[int]) -> str:
    """The ``auto`` pick: small windows get the smaller prompt."""
    try:
        w = int(window or 0)
    except (TypeError, ValueError):
        w = 0
    if w <= 0:
        return REGULAR
    if w < AUTO_SLIM_BELOW:
        return SLIM
    if w < AUTO_COMPACT_BELOW:
        return COMPACT
    return REGULAR


@dataclass(frozen=True)
class Resolution:
    profile: str
    source: str  # "model" | "organization" | "context_window"


def resolve(model, organization_settings) -> Resolution:
    """The profile a run uses: the model's setting, else the organization's,
    else picked by the model's context window."""
    m = model_choice(model)
    if m in PROFILES:
        return Resolution(m, "model")
    o = org_choice(organization_settings)
    if o in PROFILES:
        return Resolution(o, "organization")
    return Resolution(profile_for_window(getattr(model, "context_window_tokens", None)), "context_window")


def resolve_profile(model, organization_settings) -> str:
    try:
        return resolve(model, organization_settings).profile
    except Exception:
        return REGULAR


def org_overrides(organization_settings) -> Dict[str, str]:
    """{tool: always|off}, cleaned: unknown values dropped, locked tools never
    off, infrastructure tools never overridden."""
    raw = _cfg_value(organization_settings, ORG_OVERRIDES_KEY)
    return clean_overrides(raw)


def clean_overrides(raw: Any) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not isinstance(raw, Mapping):
        return out
    for name, value in raw.items():
        if not isinstance(name, str) or is_unshaped(name):
            continue
        v = value.strip().lower() if isinstance(value, str) else None
        if v not in OVERRIDE_VALUES:
            continue
        if v == OFF and name in LOCKED_TOOLS:
            continue
        out[name] = v
    return out


# ── Shaping ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Shaping:
    """What a run does with its built-in tools."""
    profile: str
    deferred: FrozenSet[str] = frozenset()     # searchable: named in <more_tools>, reached with search_tools
    conditional: FrozenSet[str] = frozenset()  # deferred until their condition holds
    off: FrozenSet[str] = frozenset()          # not offered at all
    always: FrozenSet[str] = field(default_factory=frozenset)


def shape_tools(
    catalog_names: Iterable[str],
    *,
    profile: str,
    mode: Optional[str],
    overrides: Optional[Mapping[str, str]] = None,
    legacy_defer_enabled: bool = False,
    automated: bool = False,
    sub_agent: bool = False,
    app_conversation: bool = False,
) -> Shaping:
    """Decide, for one run, which tools are native, searchable, conditional or off.

    Automated turns (scheduled runs, webhooks, wakes, check-ins), sub-agents
    and knowledge mode keep every tool native, as they do today: they run a
    known task, often exactly a tool a conversation would defer (send_email
    for a scheduled report). An organization's Off still applies to them.
    """
    from app.ai.tools.deferred_tools import CONDITIONAL, deferred_tool_names, conditional_tool_names

    names = {n for n in (catalog_names or ()) if isinstance(n, str)}
    overrides = clean_overrides(overrides or {})
    org_off = frozenset(n for n, v in overrides.items() if v == OFF)
    always = frozenset(n for n, v in overrides.items() if v == ALWAYS)
    profile = profile if profile in PROFILES else REGULAR
    m = mode or "chat"

    if automated or sub_agent or m in ("subagent", "knowledge"):
        return Shaping(profile=profile, off=org_off, always=always)

    if profile == REGULAR:
        scope = dict(enabled=legacy_defer_enabled, automated=automated,
                     sub_agent=sub_agent, app_conversation=app_conversation)
        deferred = set(deferred_tool_names(m, **scope))
        conditional = set(conditional_tool_names(m, **scope))
        profile_off: set = set()
    else:
        conditional = set(CONDITIONAL)
        if app_conversation:
            conditional.discard("edit_artifact")
        deferred = set()
        profile_off = set()
        for n in names:
            if is_unshaped(n) or n in conditional:
                continue
            tier = tool_tier(n, app_conversation=app_conversation, mode=m)
            if tier == "core":
                continue
            if profile == COMPACT:
                if tier == "extended" and n not in SUB_AGENT_TOOLS:
                    deferred.add(n)
            else:  # slim
                if tier == "extended":
                    profile_off.add(n)
                else:
                    deferred.add(n)

    deferred -= always
    conditional -= always
    profile_off -= always
    off = frozenset(org_off | profile_off)
    deferred -= off
    conditional -= off
    return Shaping(
        profile=profile,
        deferred=frozenset(deferred),
        conditional=frozenset(conditional),
        off=off,
        always=always,
    )


# ── Schema shortening ─────────────────────────────────────────────────────
# Parameter descriptions are 60-75% of a tool schema's size. Compact and slim
# shorten their wording; types, enums, formats, defaults, required fields and
# the schema's shape stay exactly as they are (a test enforces it).

_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z(`'\"\[])")
_LIMITS = {COMPACT: (2, 280), SLIM: (1, 160)}
# Keys whose string value is prose (safe to shorten). Everything else is kept.
_PROSE_KEYS = ("description",)
# Keys dropped in slim: illustrative only, never a constraint.
_SLIM_DROP = ("examples",)


def _shorten_text(text: str, sentences: int, limit: int) -> str:
    body = " ".join(text.split())
    if not body:
        return body
    parts = _SENTENCE.split(body)
    short = " ".join(parts[:sentences])
    if len(short) > limit:
        cut = short[:limit].rsplit(" ", 1)[0].rstrip(",;:—-")
        short = cut + "…"
    return short


def shorten_schema(schema: Optional[Dict[str, Any]], profile: str, tool_name: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """A copy of ``schema`` with shorter parameter descriptions for ``profile``.

    Only ``description`` strings nested inside the schema change (the tool's
    own description is not part of the schema). Regular returns the schema
    unchanged (same object), and so does a core tool in every profile: its
    parameter text carries rules a turn depends on (every create_data call
    names its data source, the artifact build spec), and shortening it made
    small models fail calls they get right in regular.
    """
    if not isinstance(schema, dict) or profile not in _LIMITS or tool_name in FULL_SCHEMA_TOOLS:
        return schema
    sentences, limit = _LIMITS[profile]
    out = copy.deepcopy(schema)

    def walk(node: Any, top: bool) -> None:
        if isinstance(node, dict):
            for key in list(node.keys()):
                val = node[key]
                if key in _PROSE_KEYS and isinstance(val, str) and not top:
                    node[key] = _shorten_text(val, sentences, limit)
                elif profile == SLIM and key in _SLIM_DROP and isinstance(val, list):
                    # The JSON-schema keyword (a list); a parameter that happens
                    # to be called "examples" is a dict and is kept.
                    node.pop(key, None)
                else:
                    walk(val, False)
        elif isinstance(node, list):
            for item in node:
                walk(item, False)

    walk(out, True)
    return out


def schema_structure(schema: Any) -> Any:
    """The schema with every prose description and slim-dropped key removed:
    what must be identical between profiles."""
    if isinstance(schema, dict):
        return {
            k: schema_structure(v) for k, v in schema.items()
            if not (k in _PROSE_KEYS and isinstance(v, str)) and not (k in _SLIM_DROP and isinstance(v, list))
        }
    if isinstance(schema, list):
        return [schema_structure(x) for x in schema]
    return schema


# ── Data-source context ───────────────────────────────────────────────────
# Columns of a wide table shown in full (the rest are named by prefix in
# <more_columns> and found with describe_tables). The org's
# top_k_schema_columns still applies when it is lower.
COLUMN_CAP = {SLIM: 20, COMPACT: 40}


def column_cap(profile: str) -> Optional[int]:
    return COLUMN_CAP.get(profile)


# ── Artifact authoring guide on first use ─────────────────────────────────
# In compact and slim the authoring guide is not in the system prompt. The
# first create_artifact call of a turn returns it instead of building (nothing
# is saved); the model then calls again with code written against it.
# Compact and slim carry the artifact essentials (skeleton, data access,
# parameters, provenance) instead of the ~11K-token authoring reference. The
# first build is a normal build; when a build or edit fails, the reference
# joins the system prompt for the rest of the run (agent_v2,
# PlannerInput.authoring_guide_loaded).
GUIDE_TOOLS = frozenset({"create_artifact", "edit_artifact"})


def guide_on_failure(profile: Optional[str]) -> bool:
    return profile in (SLIM, COMPACT)


AUTHORING_GUIDE_LOADED_NOTE = (
    "Nothing was saved. The full ARTIFACT AUTHORING REFERENCE is now in your system "
    "prompt: fix exactly what the error names, using it, and call the tool again."
)


def with_authoring_guide_note(observation: dict) -> dict:
    """A failed artifact build/edit, told that the reference is now loaded."""
    summary = (observation.get("summary") or "").rstrip()
    return {**observation, "summary": f"{summary} {AUTHORING_GUIDE_LOADED_NOTE}".strip()}
