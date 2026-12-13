"""Deferred built-in tools: kept out of the native tool list, still callable.

The contract (app.ai.tools.deferred_tools):
- rarely used built-ins leave the tool list in interactive runs and are listed
  by name in <more_tools>;
- search_tools finds them (words, glob, regex) with their full schema;
- call_tool(name=<deferred tool>) runs that tool under its own name;
- off unless the org turns on defer_builtin_tools (BOW_DEFERRED_TOOLS overrides);
- automated runs, sub-agents and knowledge mode defer nothing;
- nothing is deferred when the gateway (search_tools + call_tool) is missing.
"""
import asyncio
from types import SimpleNamespace

import pytest

from app.ai.agent_v2 import AgentV2
from app.ai.agents.planner import PlannerV3
from app.ai.agents.planner.prompt_builder_v3 import PromptBuilderV3
from app.ai.registry import ToolRegistry
from app.ai.tools.deferred_tools import (
    CONDITIONAL,
    GATEWAY_TOOLS,
    builtin_deferral_enabled,
    conditional_tool_names,
    deferred_tool_names,
    is_automated_turn,
    mark_deferred,
    short_description,
)
from app.ai.tools.implementations.search_tools import SearchToolsTool
from app.schemas.ai.planner import PlannerInput, ToolDescriptor

REGISTRY = ToolRegistry()

# Tools a typical turn needs, or the system prompt makes part of a workflow.
# Deferring any of them costs most runs a search round-trip.
NEVER_DEFERRED = {
    "create_data", "describe_tables", "inspect_data", "clarify",
    "create_artifact", "edit_artifact", "read_artifact", "create_doc", "edit_doc",
    "search_instructions", "read_instruction", "create_instruction", "edit_instruction",
    "create_eval", "search_evals", "notify", "create_memory", "search_tools", "call_tool",
}


def _catalog(mode: str):
    dicts = REGISTRY.get_catalog_for_plan_type("action", mode=mode)
    dicts += REGISTRY.get_catalog_for_plan_type("research", mode=mode)
    seen, out = set(), []
    for d in dicts:
        if d["name"] not in seen:
            seen.add(d["name"])
            out.append(ToolDescriptor(**d))
    return out


# ---- policy ---------------------------------------------------------------

@pytest.mark.parametrize("mode", ["chat", "training"])
def test_every_deferred_name_is_a_registered_tool(mode):
    """A typo in the policy would silently defer nothing."""
    for name in deferred_tool_names(mode):
        assert REGISTRY.get_metadata(name) is not None, name


@pytest.mark.parametrize("mode", ["chat", "training", None])
def test_core_tools_are_never_deferred(mode):
    assert not (deferred_tool_names(mode) & NEVER_DEFERRED)


def test_training_defers_a_superset_of_chat():
    chat, training = deferred_tool_names("chat"), deferred_tool_names("training")
    assert chat < training
    assert {"run_eval", "get_eval_run"} <= training - chat


@pytest.mark.parametrize("kwargs", [
    {"automated": True}, {"sub_agent": True}, {"mode": "knowledge"}, {"mode": "subagent"},
])
def test_automated_runs_subagents_and_knowledge_defer_nothing(kwargs):
    mode = kwargs.pop("mode", "chat")
    assert deferred_tool_names(mode, **kwargs) == frozenset()


def test_a_run_whose_org_has_deferral_off_defers_nothing():
    assert deferred_tool_names("training", enabled=False) == frozenset()
    assert conditional_tool_names("chat", enabled=False) == frozenset()


class _Settings:
    """OrganizationSettings stand-in: get_config returns a FeatureConfig-like."""

    def __init__(self, value=None, missing=False):
        self._value, self._missing = value, missing

    def get_config(self, key):
        assert key == "defer_builtin_tools"
        if self._missing:
            raise KeyError(key)
        return SimpleNamespace(value=self._value)


def test_the_org_setting_is_off_by_default(monkeypatch):
    from app.schemas.organization_settings_schema import OrganizationSettingsConfig
    monkeypatch.delenv("BOW_DEFERRED_TOOLS", raising=False)
    default = OrganizationSettingsConfig().defer_builtin_tools
    assert default.value is False and default.editable and not default.is_lab
    assert builtin_deferral_enabled(None) is False
    assert builtin_deferral_enabled(_Settings(missing=True)) is False
    assert builtin_deferral_enabled(_Settings(None)) is False


@pytest.mark.parametrize("org_value", [True, False])
def test_the_org_setting_decides_when_the_env_is_unset(monkeypatch, org_value):
    monkeypatch.delenv("BOW_DEFERRED_TOOLS", raising=False)
    assert builtin_deferral_enabled(_Settings(org_value)) is org_value


@pytest.mark.parametrize("env,expected", [
    ("0", False), ("false", False), ("off", False),
    ("1", True), ("true", True), ("on", True),
])
@pytest.mark.parametrize("org_value", [True, False])
def test_the_env_switch_overrides_every_org(monkeypatch, env, expected, org_value):
    monkeypatch.setenv("BOW_DEFERRED_TOOLS", env)
    assert builtin_deferral_enabled(_Settings(org_value)) is expected


def test_app_conversation_keeps_its_activity_log_native():
    assert "read_artifact_activity" in deferred_tool_names("chat")
    assert "read_artifact_activity" not in deferred_tool_names("chat", app_conversation=True)


@pytest.mark.parametrize("head,automated", [
    (None, False),
    (SimpleNamespace(trigger_source=None, scheduled_prompt_id=None, webhook_id=None), False),
    (SimpleNamespace(trigger_source="eval_run", scheduled_prompt_id=None, webhook_id=None), False),
    (SimpleNamespace(trigger_source="checkin", scheduled_prompt_id=None, webhook_id=None), True),
    (SimpleNamespace(trigger_source="wait", scheduled_prompt_id=None, webhook_id=None), True),
    (SimpleNamespace(trigger_source=None, scheduled_prompt_id="sp1", webhook_id=None), True),
    (SimpleNamespace(trigger_source=None, scheduled_prompt_id=None, webhook_id="wh1"), True),
])
def test_automated_turn_detection(head, automated):
    """Eval runs replay a human prompt, so they see the human tool list."""
    assert is_automated_turn(head) is automated


def test_nothing_is_deferred_without_both_gateway_tools():
    catalog = _catalog("chat")
    names = deferred_tool_names("chat")
    for missing in GATEWAY_TOOLS:
        available = {t.name for t in catalog} - {missing}
        assert mark_deferred(catalog, names, available) == 0
        assert not any(t.deferred for t in catalog)


def test_short_description_is_one_bounded_line_for_every_tool():
    for meta in REGISTRY.list_tools():
        line = short_description(meta.description, meta.summary)
        assert line, meta.name
        assert "\n" not in line
        assert len(line) <= 161, (meta.name, line)


def test_short_description_prefers_an_explicit_summary():
    assert short_description("A long description. With more.", "Does X.") == "Does X."
    assert short_description("First sentence. Second one.") == "First sentence."


# ---- prompt ---------------------------------------------------------------

def _planner_input(catalog, mode="chat"):
    return PlannerInput(
        user_message="schedule the sales report every monday",
        organization_name="Acme",
        organization_ai_analyst_name="Ada",
        mode=mode,
        tool_catalog=catalog,
    )


@pytest.mark.parametrize("mode", ["chat", "training"])
def test_deferred_tools_leave_the_tool_list_and_are_named_in_more_tools(mode):
    catalog = _catalog(mode)
    names = deferred_tool_names(mode)
    assert mark_deferred(catalog, names, {t.name for t in catalog}) > 0
    deferred = {t.name for t in catalog if t.deferred}

    built = PromptBuilderV3.build(_planner_input(catalog, mode))
    sent = {t["name"] for t in built.tools}

    assert not (sent & deferred)
    assert set(GATEWAY_TOOLS) <= sent
    assert sent | deferred == {t.name for t in catalog}
    block = built.system.split("<more_tools>\n", 1)[1].split("</more_tools>", 1)[0]
    listed = [line.split(":", 1)[0].lstrip("- ").strip() for line in block.strip().splitlines()]
    assert sorted(listed) == sorted(deferred)


def test_no_more_tools_block_when_nothing_is_deferred():
    built = PromptBuilderV3.build(_planner_input(_catalog("chat")))
    assert "<more_tools>" not in built.system


def test_deferral_shrinks_the_tool_definitions():
    import json
    catalog = _catalog("chat")
    before = len(json.dumps(PromptBuilderV3.build(_planner_input(catalog)).tools))
    mark_deferred(catalog, deferred_tool_names("chat"), {t.name for t in catalog})
    after = len(json.dumps(PromptBuilderV3.build(_planner_input(catalog)).tools))
    assert after < before * 0.9


# ---- search_tools ---------------------------------------------------------

def _builtin_entries(names):
    out = []
    for n in sorted(names):
        m = REGISTRY.get_metadata(n)
        out.append({"name": n, "description": m.description, "summary": m.summary,
                    "input_schema": m.input_schema})
    return out


def _search(query, *, builtin=None, mcp=None, limit=10):
    async def run():
        events = [e async for e in SearchToolsTool().run_stream(
            {"query": query, "limit": limit},
            {"deferred_builtin_tools": builtin or [], "deferred_mcp_tools": mcp or []},
        )]
        return events[-1].payload["output"]
    return asyncio.run(run())


TRAINING_ENTRIES = _builtin_entries(deferred_tool_names("training"))


@pytest.mark.parametrize("query,expected", [
    ("edit_*", {"edit_eval", "edit_prompt", "edit_scheduled_task"}),
    ("/^get_eval/", {"get_eval_run", "get_eval_runs"}),
    ("^(run|stop)_eval", {"run_eval", "stop_eval_run"}),
])
def test_glob_and_regex_match_built_in_names(query, expected):
    found = {t["name"] for t in _search(query, builtin=TRAINING_ENTRIES)["tools"]}
    assert found == expected


def test_an_exact_name_comes_first_with_its_schema():
    out = _search("send_email", builtin=TRAINING_ENTRIES, limit=1)
    assert out["tools"][0]["name"] == "send_email"
    assert out["tools"][0]["input_schema"] == REGISTRY.get_metadata("send_email").input_schema


def test_built_ins_and_mcp_tools_are_searched_together():
    mcp = [{"name": "mcp__jira__issue_create", "tool_name": "issue_create",
            "description": "Create a Jira issue", "connection_name": "Jira",
            "input_schema": {"type": "object", "properties": {}}}]
    names = {t["name"] for t in _search(None, builtin=TRAINING_ENTRIES, mcp=mcp, limit=50)["tools"]}
    assert "mcp__jira__issue_create" in names and "run_eval" in names


def test_a_broad_search_keeps_the_users_own_tools_within_the_limit():
    """Built-ins are named in <more_tools> already; a broad search must not
    push an MCP tool past the limit with them. An exact built-in name still
    comes first."""
    mcp = [{"name": "mcp__jira__issue_create", "tool_name": "issue_create",
            "description": "Create a Jira issue", "connection_name": "Jira",
            "input_schema": {"type": "object", "properties": {}}}]
    broad = [t["name"] for t in _search(None, builtin=TRAINING_ENTRIES, mcp=mcp, limit=1)["tools"]]
    assert broad == ["mcp__jira__issue_create"]
    exact = [t["name"] for t in _search("run_eval", builtin=TRAINING_ENTRIES, mcp=mcp, limit=1)["tools"]]
    assert exact == ["run_eval"]


# ---- conditional tools ------------------------------------------------------

def test_conditional_tools_are_registered_and_never_always_deferred():
    for name in CONDITIONAL:
        assert REGISTRY.get_metadata(name) is not None, name
    assert not (set(CONDITIONAL) & deferred_tool_names("training"))


def test_conditional_scope_follows_deferral_scope():
    assert conditional_tool_names("chat") == set(CONDITIONAL)
    assert conditional_tool_names("chat", automated=True) == frozenset()
    assert conditional_tool_names("knowledge") == frozenset()
    # An app conversation edits the app it is about.
    assert "edit_artifact" not in conditional_tool_names("chat", app_conversation=True)


def _conditional_agent(unmet, mode="chat"):
    agent = _Agent(_catalog(mode), mode=mode)
    agent._unmet_conditional_tools = set(unmet)
    agent._apply_builtin_tool_deferral()
    return agent


@pytest.mark.parametrize("unmet", [set(), {"edit_artifact", "read_query"}, {"edit_note", "describe_entity"}])
def test_only_unmet_conditional_tools_leave_the_tool_list(unmet):
    agent = _conditional_agent(unmet)
    present = {t.name for t in agent.planner.tool_catalog}
    unmet = unmet & present
    sent = {t["name"] for t in PromptBuilderV3.build(_planner_input(agent.planner.tool_catalog)).tools}
    assert not (sent & unmet)
    assert (set(CONDITIONAL) & present) - unmet <= sent
    # Still reachable: search_tools finds them, call_tool runs them.
    assert unmet <= {e["name"] for e in agent._deferred_builtin_entries()}


def test_the_prompt_does_not_change_when_a_conditional_tool_joins():
    """Joining mid-run changes the tool list once, never the system prompt."""
    before = _conditional_agent(set(CONDITIONAL))
    after = _conditional_agent(set())
    sys_before = PromptBuilderV3.build(_planner_input(before.planner.tool_catalog)).system
    sys_after = PromptBuilderV3.build(_planner_input(after.planner.tool_catalog)).system
    assert sys_before == sys_after
    for name in set(CONDITIONAL) & {t.name for t in after.planner.tool_catalog}:
        assert name in sys_after


def test_more_tools_lists_only_the_always_deferred():
    agent = _conditional_agent(set(CONDITIONAL))
    system = PromptBuilderV3.build(_planner_input(agent.planner.tool_catalog)).system
    block = system.split("<more_tools>\n", 1)[1].split("</more_tools>", 1)[0]
    assert not any(line.lstrip("- ").startswith(tuple(CONDITIONAL)) for line in block.splitlines())


def test_refresh_moves_a_tool_in_once_its_condition_holds():
    agent = _conditional_agent({"edit_artifact", "read_query"})

    async def only_read_query_waits(names):
        return {"read_query"} & set(names)
    agent._unmet_conditions = only_read_query_waits
    asyncio.run(AgentV2._refresh_conditional_tools(agent))
    deferred = set(agent._deferred_builtin_tools())
    assert "edit_artifact" not in deferred and "read_query" in deferred


# ---- agent: deferral + call_tool -------------------------------------------

class _Agent:
    _deferral_scope = AgentV2._deferral_scope
    _apply_builtin_tool_deferral = AgentV2._apply_builtin_tool_deferral
    _deferred_builtin_tools = AgentV2._deferred_builtin_tools
    _deferred_builtin_entries = AgentV2._deferred_builtin_entries
    _rewrite_deferred_builtin_action = AgentV2._rewrite_deferred_builtin_action

    def __init__(self, catalog, *, mode="chat", head=None, disabled=(), sub_agent=False,
                 org_deferral=True):
        self.organization_settings = _Settings(org_deferral)
        self.planner = PlannerV3.__new__(PlannerV3)
        self.planner.tool_catalog = catalog
        self.mode = mode
        self.head_completion = head
        self._is_sub_agent = sub_agent
        self._disabled_tools = frozenset(disabled)
        self.platform_context = None
        # What MCP registration keeps aside: the gateway tools, even when no
        # MCP tool needed them (they were taken out of the catalog).
        self._mcp_gateway_tools = {t.name: t for t in catalog if t.name in GATEWAY_TOOLS}
        self.planner.tool_catalog = [t for t in catalog if t.name not in GATEWAY_TOOLS]


def test_agent_defers_and_offers_the_gateway_when_mcp_did_not():
    agent = _Agent(_catalog("chat"))
    agent._apply_builtin_tool_deferral()
    names = {t.name for t in agent.planner.tool_catalog}
    deferred = set(agent._deferred_builtin_tools())
    assert deferred == deferred_tool_names("chat") & names
    assert set(GATEWAY_TOOLS) <= names
    assert {e["name"] for e in agent._deferred_builtin_entries()} == deferred


def test_agent_of_an_org_with_deferral_off_sends_every_tool(monkeypatch):
    monkeypatch.delenv("BOW_DEFERRED_TOOLS", raising=False)
    agent = _Agent(_catalog("chat"), org_deferral=False)
    agent._unmet_conditional_tools = set(CONDITIONAL)
    agent._apply_builtin_tool_deferral()
    assert agent._deferred_builtin_tools() == {}
    catalog = agent.planner.tool_catalog
    sent = {t["name"] for t in PromptBuilderV3.build(_planner_input(catalog)).tools}
    assert {t.name for t in catalog} <= sent
    assert "<more_tools>" not in PromptBuilderV3.build(_planner_input(catalog)).system


def test_the_org_setting_is_read_once_per_run(monkeypatch):
    """An admin flipping the setting mid-run does not change that run's tools."""
    monkeypatch.delenv("BOW_DEFERRED_TOOLS", raising=False)
    agent = _Agent(_catalog("chat"), org_deferral=True)
    agent._apply_builtin_tool_deferral()
    first = set(agent._deferred_builtin_tools())
    agent.organization_settings = _Settings(False)
    agent._apply_builtin_tool_deferral()
    assert first and set(agent._deferred_builtin_tools()) == first


@pytest.mark.parametrize("kwargs", [
    {"disabled": ("call_tool",)},
    {"head": SimpleNamespace(trigger_source=None, scheduled_prompt_id="sp", webhook_id=None)},
    {"sub_agent": True},
])
def test_agent_defers_nothing_when_it_must_not(kwargs):
    agent = _Agent(_catalog("chat"), **kwargs)
    agent._apply_builtin_tool_deferral()
    assert agent._deferred_builtin_tools() == {}


def test_call_tool_runs_a_deferred_built_in_under_its_own_name():
    agent = _Agent(_catalog("chat"))
    agent._apply_builtin_tool_deferral()
    args = {"name": "Weekly sales", "prompt": "sales by region", "cron": "0 9 * * 1"}
    name, tool_input = agent._rewrite_deferred_builtin_action(
        "call_tool", {"name": "create_scheduled_task", "arguments": args, "title": "Scheduling"},
    )
    assert name == "create_scheduled_task"
    # call_tool's label never becomes tool data (a scheduled task's title is real data).
    assert tool_input == args


@pytest.mark.parametrize("call", [
    {"name": "create_data", "arguments": {}},           # native: not behind call_tool
    {"name": "mcp__jira__issue_create", "arguments": {}},  # MCP: its own rewrite
    {"name": "no_such_tool", "arguments": {}},
    {"arguments": {}},
])
def test_call_tool_for_anything_else_is_left_alone(call):
    agent = _Agent(_catalog("chat"))
    agent._apply_builtin_tool_deferral()
    assert agent._rewrite_deferred_builtin_action("call_tool", call) == ("call_tool", call)


def test_a_switched_off_deferred_tool_is_not_reachable_through_call_tool():
    agent = _Agent(_catalog("chat"), disabled=("send_email",))
    agent._apply_builtin_tool_deferral()
    call = {"name": "send_email", "arguments": {}}
    assert agent._rewrite_deferred_builtin_action("call_tool", call) == ("call_tool", call)
    assert "send_email" not in {e["name"] for e in agent._deferred_builtin_entries()}
