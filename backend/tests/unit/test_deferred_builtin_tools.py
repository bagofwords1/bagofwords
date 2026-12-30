"""Deferred built-in tools: kept out of the native tool list, still callable.

The contract (app.ai.tools.deferred_tools):
- rarely used built-ins leave the tool list in interactive runs and are listed
  by name in <more_tools>;
- search_tools finds them (words, glob, regex) with their full schema;
- call_tool(name=<deferred tool>) runs that tool under its own name;
- off unless the org turns on defer_builtin_tools;
- automated runs, sub-agents and knowledge mode defer nothing;
- nothing is deferred when the gateway (search_tools + call_tool) is missing.
"""
import asyncio
from types import SimpleNamespace

import pytest

from app.ai.agent_v2 import AgentV2
from app.ai.agents.planner import PlannerV3
from app.ai.registry import ToolRegistry
from app.ai.tools.deferred_tools import (
    CONDITIONAL,
    GATEWAY_TOOLS,
    builtin_deferral_enabled,
    conditional_tool_names,
    deferred_tool_names,
    is_automated_turn,
)
from app.ai.tools.implementations.search_tools import SearchToolsTool
from app.schemas.ai.planner import ToolDescriptor

REGISTRY = ToolRegistry()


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


class _Settings:
    """OrganizationSettings stand-in: get_config returns a FeatureConfig-like."""

    def __init__(self, value=None, missing=False):
        self._value, self._missing = value, missing

    def get_config(self, key):
        assert key == "defer_builtin_tools"
        if self._missing:
            raise KeyError(key)
        return SimpleNamespace(value=self._value)


def test_the_org_setting_is_off_by_default():
    from app.schemas.organization_settings_schema import OrganizationSettingsConfig
    default = OrganizationSettingsConfig().defer_builtin_tools
    assert default.value is False and default.editable and not default.is_lab
    assert builtin_deferral_enabled(None) is False
    assert builtin_deferral_enabled(_Settings(missing=True)) is False
    assert builtin_deferral_enabled(_Settings(None)) is False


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


# ---- prompt ---------------------------------------------------------------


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
    ("edit_*", {"edit_eval", "edit_prompt", "edit_scheduled_task", "edit_watch"}),
    ("/^get_eval/", {"get_eval_run", "get_eval_runs"}),
    ("^(run|stop)_eval", {"run_eval", "stop_eval_run"}),
])
def test_glob_and_regex_match_built_in_names(query, expected):
    found = {t["name"] for t in _search(query, builtin=TRAINING_ENTRIES)["tools"]}
    assert found == expected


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
    _context_shaping = AgentV2._context_shaping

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


def test_a_switched_off_deferred_tool_is_not_reachable_through_call_tool():
    agent = _Agent(_catalog("chat"), disabled=("send_email",))
    agent._apply_builtin_tool_deferral()
    call = {"name": "send_email", "arguments": {}}
    assert agent._rewrite_deferred_builtin_action("call_tool", call) == ("call_tool", call)
    assert "send_email" not in {e["name"] for e in agent._deferred_builtin_entries()}
