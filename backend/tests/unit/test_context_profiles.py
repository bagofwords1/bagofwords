"""Context profiles: how much fixed prompt a model is sent.

The contract (app.ai.context_profiles):
- a model's own setting wins, then the organization's, then the model's
  context window picks one (an unknown window keeps regular);
- regular is exactly today's prompt and tool list;
- compact and slim send fewer tools in full and a shorter prompt, but every
  tool stays reachable (search_tools) unless the profile or the org turns it
  off, and core tools are always sent in full;
- an organization's Always on / Off overrides the profile, and core tools
  that answer a data question can never be switched off;
- shortening changes only prose: types, enums, required fields and the
  schema's shape are the same in every profile;
- automated turns, sub-agents and knowledge mode are never shaped;
- the critical rules (instructions first, grounding, clarify, citations,
  trust in tool output) are in every profile's system prompt.
"""
import json
from types import SimpleNamespace

import pytest

from app.ai import context_profiles as cp
from app.ai.agents.planner.prompt_builder_v3 import PromptBuilderV3
from app.ai.registry import ToolRegistry
from app.ai.tools.deferred_tools import CONDITIONAL, mark_deferred
from app.schemas.ai.planner import PlannerInput, ToolDescriptor

REGISTRY = ToolRegistry()


def _catalog(mode="chat"):
    dicts = REGISTRY.get_catalog_for_plan_type("action", mode=mode)
    dicts += REGISTRY.get_catalog_for_plan_type("research", mode=mode)
    seen, out = set(), []
    for d in dicts:
        if d["name"] not in seen:
            seen.add(d["name"])
            out.append(ToolDescriptor(**d))
    return out


class _Settings:
    def __init__(self, **values):
        self._values = values

    def get_config(self, key):
        if key not in self._values:
            return None
        return SimpleNamespace(value=self._values[key])


def _model(window=None, profile=None):
    cfg = {"context_profile": profile} if profile else {}
    return SimpleNamespace(config=cfg, context_window_tokens=window)


def _render(profile, mode="chat", overrides=None, catalog=None, guide_loaded=False):
    catalog = [t.model_copy() for t in (catalog or _catalog(mode))]
    names = [t.name for t in catalog]
    shaping = cp.shape_tools(names, profile=profile, mode=mode, overrides=overrides)
    catalog = [t for t in catalog if t.name not in shaping.off]
    for t in catalog:
        t.conditional = t.name in shaping.conditional
    mark_deferred(catalog, shaping.deferred | shaping.conditional,
                  {t.name for t in catalog} | {"search_tools", "call_tool"})
    pi = PlannerInput(
        user_message="How many orders last week?", organization_name="Acme",
        organization_ai_analyst_name="Ana", tool_catalog=catalog, mode=mode,
        context_profile=None if profile == cp.REGULAR else profile,
        authoring_guide_loaded=guide_loaded,
    )
    return shaping, PromptBuilderV3.build(pi)


def _size(built):
    return len(built.system) + len(json.dumps(built.tools))


# ---- resolution -------------------------------------------------------------

@pytest.mark.parametrize("window,expected", [
    (8_000, cp.SLIM), (32_768, cp.SLIM), (cp.AUTO_SLIM_BELOW - 1, cp.SLIM),
    (cp.AUTO_SLIM_BELOW, cp.COMPACT), (64_000, cp.COMPACT), (cp.AUTO_COMPACT_BELOW - 1, cp.COMPACT),
    (cp.AUTO_COMPACT_BELOW, cp.REGULAR), (128_000, cp.REGULAR), (1_000_000, cp.REGULAR),
    (None, cp.REGULAR), (0, cp.REGULAR),
])
def test_auto_picks_by_context_window(window, expected):
    assert cp.resolve(_model(window), None).profile == expected


@pytest.mark.parametrize("model_choice", [cp.SLIM, cp.COMPACT, cp.REGULAR])
@pytest.mark.parametrize("org_choice", [cp.AUTO, cp.SLIM, cp.REGULAR])
def test_the_models_own_setting_wins(model_choice, org_choice):
    r = cp.resolve(_model(1_000_000, model_choice), _Settings(context_profile=org_choice))
    assert r.profile == model_choice


@pytest.mark.parametrize("org_choice", [cp.SLIM, cp.COMPACT, cp.REGULAR])
@pytest.mark.parametrize("window", [16_000, 64_000, 200_000, None])
def test_the_organizations_setting_applies_to_models_on_auto(org_choice, window):
    assert cp.resolve(_model(window), _Settings(context_profile=org_choice)).profile == org_choice


@pytest.mark.parametrize("bad", ["huge", "", 3, None, {"x": 1}])
def test_an_unreadable_setting_falls_back_to_auto(bad):
    r = cp.resolve(_model(16_000, bad), _Settings(context_profile=bad))
    assert r.profile == cp.SLIM


# ---- regular is today -------------------------------------------------------

@pytest.mark.parametrize("mode", ["chat", "training"])
def test_regular_sends_every_tool_in_full_by_default(mode):
    shaping, built = _render(cp.REGULAR, mode)
    assert not shaping.off and not shaping.deferred
    assert {t["name"] for t in built.tools} >= {t.name for t in _catalog(mode)} - shaping.conditional


@pytest.mark.parametrize("mode", ["chat", "training"])
def test_regular_renders_like_no_profile(mode):
    catalog = _catalog(mode)
    _, regular = _render(cp.REGULAR, mode, catalog=catalog)
    pi = PlannerInput(user_message="How many orders last week?", organization_name="Acme",
                      organization_ai_analyst_name="Ana", tool_catalog=[t.model_copy() for t in catalog], mode=mode,
                      context_profile="regular")
    explicit = PromptBuilderV3.build(pi)
    assert explicit.system == regular.system and explicit.tools == regular.tools


# ---- smaller profiles -------------------------------------------------------

@pytest.mark.parametrize("mode", ["chat", "training"])
def test_each_profile_is_smaller_than_the_one_above(mode):
    sizes = {p: _size(_render(p, mode)[1]) for p in (cp.SLIM, cp.COMPACT, cp.REGULAR)}
    assert sizes[cp.SLIM] < sizes[cp.COMPACT] < sizes[cp.REGULAR]
    assert sizes[cp.SLIM] < sizes[cp.REGULAR] / 3


@pytest.mark.parametrize("profile", [cp.SLIM, cp.COMPACT])
@pytest.mark.parametrize("mode", ["chat", "training"])
def test_core_tools_are_always_sent_in_full(profile, mode):
    shaping, built = _render(profile, mode)
    sent = {t["name"] for t in built.tools}
    present = {t.name for t in _catalog(mode)}
    # A conditional core tool (describe_entity) joins once its condition holds.
    core = {n for n in present if cp.tool_tier(n, mode=mode) == "core"} - shaping.conditional
    assert core and core <= sent


@pytest.mark.parametrize("profile", [cp.SLIM, cp.COMPACT])
def test_every_unsent_tool_is_named_for_search_or_off(profile):
    shaping, built = _render(profile)
    sent = {t["name"] for t in built.tools}
    for t in _catalog():
        if t.name in sent or t.name in shaping.off:
            continue
        assert t.name in shaping.deferred | shaping.conditional, t.name
        if t.name in shaping.deferred:
            assert t.name in built.system, t.name


def test_compact_turns_nothing_off_and_slim_only_rarely_used_tools():
    names = [t.name for t in _catalog()]
    assert not cp.shape_tools(names, profile=cp.COMPACT, mode="chat").off
    slim_off = cp.shape_tools(names, profile=cp.SLIM, mode="chat").off
    assert slim_off and all(cp.tool_tier(n) == "extended" for n in slim_off)


def test_training_tools_are_core_in_training_mode():
    names = [t.name for t in _catalog("training")]
    slim = cp.shape_tools(names, profile=cp.SLIM, mode="training")
    for name in cp.TRAINING_CORE_TOOLS & set(names):
        assert name not in slim.deferred | slim.off | slim.conditional, name


@pytest.mark.parametrize("profile", [cp.SLIM, cp.COMPACT])
def test_conditional_tools_wait_for_their_condition(profile):
    names = [t.name for t in _catalog()]
    shaping = cp.shape_tools(names, profile=profile, mode="chat")
    assert (set(CONDITIONAL) & set(names)) <= shaping.conditional
    # An app conversation reads and edits the app it is about.
    app = cp.shape_tools(names, profile=profile, mode="chat", app_conversation=True)
    for name in {"edit_artifact", "read_artifact", "read_artifact_activity"} & set(names):
        assert name not in app.conditional | app.deferred | app.off, name


@pytest.mark.parametrize("prefix", ["mcp__crm__", "browser_", "submit_"])
@pytest.mark.parametrize("profile", [cp.SLIM, cp.COMPACT, cp.REGULAR])
def test_connector_browser_and_list_tools_are_never_shaped(prefix, profile):
    name = f"{prefix}lookup"
    s = cp.shape_tools([name, "search_tools", "call_tool"], profile=profile, mode="chat",
                       overrides={name: "off", "search_tools": "off"})
    assert name not in s.off | s.deferred | s.conditional
    assert "search_tools" not in s.off


@pytest.mark.parametrize("profile", [cp.SLIM, cp.COMPACT, cp.REGULAR])
@pytest.mark.parametrize("scope", [{"automated": True}, {"sub_agent": True}, {"mode": "knowledge"}, {"mode": "subagent"}])
def test_known_tasks_keep_every_tool(profile, scope):
    scope = dict(scope)
    mode = scope.pop("mode", "chat")
    names = [t.name for t in _catalog()]
    s = cp.shape_tools(names, profile=profile, mode=mode, overrides={"send_email": "off"}, **scope)
    assert not s.deferred and not s.conditional
    assert s.off == {"send_email"}  # the org's Off still applies


# ---- overrides --------------------------------------------------------------

@pytest.mark.parametrize("profile", [cp.SLIM, cp.COMPACT, cp.REGULAR])
def test_always_on_sends_a_tool_in_full_in_every_profile(profile):
    names = [t.name for t in _catalog()]
    picks = {"send_email", "edit_artifact", "create_doc", "search_reports"} & set(names)
    s = cp.shape_tools(names, profile=profile, mode="chat", overrides={n: "always" for n in picks})
    assert not (picks & (s.off | s.deferred | s.conditional))


@pytest.mark.parametrize("profile", [cp.SLIM, cp.COMPACT, cp.REGULAR])
def test_off_removes_a_tool_in_every_profile(profile):
    names = [t.name for t in _catalog()]
    picks = {"inspect_data", "create_doc", "send_email"} & set(names)
    s = cp.shape_tools(names, profile=profile, mode="chat", overrides={n: "off" for n in picks})
    assert picks <= s.off
    assert not (picks & (s.deferred | s.conditional))


def test_locked_tools_can_never_be_switched_off():
    names = [t.name for t in _catalog()]
    s = cp.shape_tools(names, profile=cp.SLIM, mode="chat", overrides={n: "off" for n in cp.LOCKED_TOOLS})
    assert not (s.off & cp.LOCKED_TOOLS)
    assert cp.clean_overrides({n: "off" for n in cp.LOCKED_TOOLS}) == {}
    assert cp.clean_overrides({"create_data": "always", "send_email": "OFF", "x": "maybe"}) == {
        "create_data": "always", "send_email": "off"}


# ---- schema shortening ------------------------------------------------------

@pytest.mark.parametrize("profile", [cp.SLIM, cp.COMPACT])
def test_shortening_keeps_every_schema_constraint(profile):
    for t in _catalog():
        short = cp.shorten_schema(t.schema, profile)
        assert cp.schema_structure(short) == cp.schema_structure(t.schema), t.name


def test_shortening_shortens_and_never_grows():
    full = sum(len(json.dumps(t.schema)) for t in _catalog())
    compact = sum(len(json.dumps(cp.shorten_schema(t.schema, cp.COMPACT))) for t in _catalog())
    slim = sum(len(json.dumps(cp.shorten_schema(t.schema, cp.SLIM))) for t in _catalog())
    assert slim < compact < full
    assert cp.shorten_schema({"type": "object", "description": "x"}, cp.REGULAR) == {"type": "object", "description": "x"}


# ---- critical rules ---------------------------------------------------------

CRITICAL = [
    "read_instruction",          # instructions and skills are read before acting
    "Never invent schema",       # grounding
    "Never fabricate",
    "clarify",
]


@pytest.mark.parametrize("profile", [cp.SLIM, cp.COMPACT, cp.REGULAR])
@pytest.mark.parametrize("mode", ["chat", "training"])
def test_every_profile_keeps_the_critical_rules(profile, mode):
    _, built = _render(profile, mode)
    for marker in CRITICAL:
        assert marker in built.system, (profile, marker)
    if profile != cp.REGULAR:
        assert "search_tools" in built.system  # how to reach searchable tools
    if mode == "training":
        assert "builtin:bow" in built.system


@pytest.mark.parametrize("profile", [cp.SLIM, cp.COMPACT])
def test_essentials_first_and_the_reference_after_a_failed_build(profile):
    from app.ai.agents.planner.artifact_authoring import (
        build_artifact_authoring_reference,
        build_artifact_essentials,
    )
    reference = build_artifact_authoring_reference()
    essentials = build_artifact_essentials()
    _, before = _render(profile)
    _, after = _render(profile, guide_loaded=True)
    _, regular = _render(cp.REGULAR)
    assert cp.guide_on_failure(profile) and not cp.guide_on_failure(cp.REGULAR)
    assert {"create_artifact", "edit_artifact"} <= cp.GUIDE_TOOLS
    # A first build needs the skeleton, data access, the params contract and
    # provenance: the essentials carry them; the reference waits for a failure.
    assert essentials and essentials in before.system
    assert reference[:200] not in before.system
    for marker in ("createRoot", "vizById", "useParams", "setParam", "PROVENANCE", "never import"):
        assert marker.lower() in essentials.lower(), marker
    assert len(essentials) < len(reference) / 4
    # After a failure the reference replaces the essentials.
    assert reference in after.system and "ARTIFACT ESSENTIALS" not in after.system
    assert reference[:200] in regular.system
    assert after.tools == before.tools


def test_essentials_are_cut_from_the_reference():
    """Sliced, not copied: a reworded reference cannot leave stale essentials."""
    from app.ai.agents.planner.artifact_authoring import (
        _ESSENTIAL_SECTIONS,
        build_artifact_authoring_reference,
    )
    reference = build_artifact_authoring_reference()
    for start, end in _ESSENTIAL_SECTIONS:
        i = reference.find(start)
        assert i >= 0 and reference.find(end, i + 1) > i, start


def test_a_failed_build_says_the_reference_is_loaded():
    failed = {"summary": "Artifact 'Sales' failed render validation.", "error": {"code": "validation", "message": "x"}}
    noted = cp.with_authoring_guide_note(failed)
    assert noted["error"] == failed["error"]
    assert noted["summary"].startswith(failed["summary"])
    assert "ARTIFACT AUTHORING REFERENCE is now in your system prompt" in noted["summary"]
    assert "Nothing was saved" in noted["summary"]


def test_slim_keeps_the_fix_and_retry_rule_for_artifacts():
    _, built = _render(cp.SLIM)
    assert "fix exactly what the error names and call again" in built.system


def test_the_guide_flag_does_not_change_regular():
    _, plain = _render(cp.REGULAR)
    _, flagged = _render(cp.REGULAR, guide_loaded=True)
    assert plain.system == flagged.system


def test_describe_entity_is_core_and_joins_when_entities_exist():
    """describe_entity is core (full schema, never searchable) yet stays out
    of the list until the run's agents have saved entities to describe."""
    assert cp.tool_tier("describe_entity") == "core"
    assert "describe_entity" in cp.FULL_SCHEMA_TOOLS
    names = [t.name for t in _catalog()]
    for profile in (cp.SLIM, cp.COMPACT):
        shaping = cp.shape_tools(names, profile=profile, mode="chat")
        assert "describe_entity" in shaping.conditional
        assert "describe_entity" not in shaping.deferred | shaping.off


@pytest.mark.parametrize("profile", [cp.SLIM, cp.COMPACT])
def test_core_tools_keep_their_full_parameter_text(profile):
    """A core tool's parameters carry rules every turn depends on (create_data
    names its data source); shortening them made small models fail calls."""
    _, built = _render(profile)
    full = {t.name: t.schema for t in _catalog()}
    sent = {t["name"]: t for t in built.tools}
    for name in cp.CORE_TOOLS & set(sent):
        assert json.dumps(full[name], sort_keys=True) in json.dumps(sent[name], sort_keys=True), name


def test_sub_agent_tools_are_never_searchable():
    """The prompt directs the model to delegate when sub-agents are on: a
    searchable delegate is called without its schema and fails."""
    names = [t.name for t in _catalog()] + sorted(cp.SUB_AGENT_TOOLS)
    compact = cp.shape_tools(names, profile=cp.COMPACT, mode="chat")
    slim = cp.shape_tools(names, profile=cp.SLIM, mode="chat")
    assert not (cp.SUB_AGENT_TOOLS & (compact.deferred | compact.off))
    assert cp.SUB_AGENT_TOOLS <= slim.off


@pytest.mark.parametrize("profile,tool,shown,due", [
    (cp.SLIM, "create_artifact", False, True),
    (cp.COMPACT, "edit_artifact", False, True),
    (cp.SLIM, "create_artifact", True, False),   # loaded once per run
    (cp.REGULAR, "create_artifact", False, False),  # regular always has it
    (cp.SLIM, "create_data", False, False),
])
def test_which_failures_load_the_reference(profile, tool, shown, due):
    from app.ai.agent_v2 import AgentV2

    class _Agent:
        _authoring_guide_due = AgentV2._authoring_guide_due
        _authoring_guide_shown = shown
        def _prompt_context_profile(self):
            return profile

    assert _Agent()._authoring_guide_due(tool) is due
