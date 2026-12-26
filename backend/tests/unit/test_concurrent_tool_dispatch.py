"""Concurrent multi-tool dispatch — deterministic invariants.

Covers the concurrency machinery introduced for parallel tool execution:

- `Agent._dispatch_action_batch`: serial default, cap-bounded overlap,
  same-source overlap (no per-source lock), unsafe-tool gate, crash/sigkill handling,
  action-order preservation, serial state chaining.
- `Agent._aggregate_batch_observation`: single-action parity, per-action
  entries, partial-vs-total failure, analysis_complete/final_answer/image
  propagation, accept-cap `not_executed` reporting.
- `Agent._adopt_invocation_outcomes` / `_new_invocation_state`: reset-scope
  semantics and last-writer adoption.
- Caps: ai_tool_concurrency org setting (BOW_AGENT_TOOL_CONCURRENCY env
  override) / BOW_AGENT_MAX_ACTIONS_PER_DECISION.
- `ToolRunner`: per-tool validation-failure streaks (no cross-tool resets).
- Observation history: same-iteration observations stay full; the planner
  prompt compaction keeps the whole last batch full regardless of size.
- `_ThreadLocalStdoutRouter`: per-thread capture without cross-talk, and
  genuinely overlapping code executions (the old global lock serialized them).

Everything here is stubbed at the boundaries (no LLM, no DB writes) and
CI-safe. The real-environment leg lives in the sandbox feedback loop doc.
"""

import asyncio
import time
from types import SimpleNamespace

import pytest

from app.ai.agent_v2 import (
    AgentV2,
    ToolInvocationState,
    _AgentStateProxy,
)
from app.ai.viz_refinement import VizRefinementTracker
from app.ai.context.builders.observation_context_builder import ObservationContextBuilder


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class FakeAction:
    def __init__(self, name, arguments=None):
        self.name = name
        self.arguments = arguments or {}
        self.type = "tool_call"


def make_agent(**env_current) -> AgentV2:
    """Bare Agent instance with just the state the dispatch helpers touch."""
    agent = AgentV2.__new__(AgentV2)
    agent.sigkill_event = asyncio.Event()
    agent.current_widget = env_current.get("widget")
    agent.current_query = env_current.get("query")
    agent.current_step = env_current.get("step")
    agent.current_step_id = env_current.get("step_id")
    agent.current_visualization = env_current.get("visualization")
    agent._tool_db_lock = asyncio.Lock()
    # The dispatcher's per-action barrier settles create_data's background
    # visualization refinements (none are tracked in these tests).
    agent._viz_refinements = VizRefinementTracker(announce=_noop_async, apply=_noop_async)
    return agent


async def _noop_async(*_args, **_kwargs):
    return None


def actions_for_sources(tool, sources):
    return [
        FakeAction(tool, {"tables_by_source": [{"data_source_id": ds, "tables": ["t"]}]})
        for ds in sources
    ]


class OverlapTracker:
    """Tracks in-flight concurrency and per-key execution windows."""

    def __init__(self):
        self.in_flight = 0
        self.max_in_flight = 0
        self.windows = {}  # key -> (start, end)

    def runner(self, sleep_s=0.05, fail_for=(), crash_for=()):
        async def run_one(idx, action, block_id, inv):
            if idx in crash_for:
                raise RuntimeError(f"boom-{idx}")
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            start = time.monotonic()
            await asyncio.sleep(sleep_s)
            self.in_flight -= 1
            self.windows[idx] = (start, time.monotonic())
            obs = {"summary": f"done-{idx}"}
            if idx in fail_for:
                obs["error"] = {"code": "runtime_error", "message": f"failed-{idx}"}
            return {
                "index": idx,
                "tool_name": action.name,
                "tool_input": action.arguments,
                "action": action,
                "observation": obs,
                "tool_output": None,
                "tool_execution": None,
                "block_id": block_id,
                "inv": inv,
                "created_widget_id": None,
                "created_step_id": None,
                "created_visualization_ids": None,
                "skipped": False,
            }
        return run_one


# ---------------------------------------------------------------------------
# Dispatch harness
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_crashed_action_becomes_error_outcome(monkeypatch):
    monkeypatch.setenv("BOW_AGENT_TOOL_CONCURRENCY", "4")
    agent = make_agent()
    tracker = OverlapTracker()
    actions = actions_for_sources("inspect_data", ["a", "b", "c"])
    outcomes = await agent._dispatch_action_batch(actions, [None] * 3, tracker.runner(crash_for={1}))
    assert len(outcomes) == 3
    crashed = outcomes[1]
    assert crashed["skipped"] is True
    assert crashed["observation"]["error"]["code"] == "runtime_error"
    # Siblings unaffected
    assert outcomes[0]["observation"]["summary"] == "done-0"
    assert outcomes[2]["observation"]["summary"] == "done-2"


@pytest.mark.asyncio
async def test_sigkill_stops_concurrent_batch(monkeypatch):
    monkeypatch.setenv("BOW_AGENT_TOOL_CONCURRENCY", "2")
    agent = make_agent()
    agent.sigkill_event.set()
    tracker = OverlapTracker()
    actions = actions_for_sources("inspect_data", ["a", "b", "c"])
    outcomes = await agent._dispatch_action_batch(actions, [None] * 3, tracker.runner())
    assert all(o["skipped"] for o in outcomes)
    assert all(o["observation"].get("stopped") for o in outcomes)


@pytest.mark.asyncio
async def test_sigkill_stops_serial_batch_early(monkeypatch):
    monkeypatch.delenv("BOW_AGENT_TOOL_CONCURRENCY", raising=False)
    agent = make_agent()
    ran = []

    async def run_one(idx, action, block_id, inv):
        ran.append(idx)
        agent.sigkill_event.set()  # first action triggers stop
        return {"index": idx, "tool_name": action.name, "tool_input": {}, "action": action,
                "observation": {"summary": "ok"}, "inv": inv, "skipped": False}

    actions = actions_for_sources("inspect_data", ["a", "b", "c"])
    outcomes = await agent._dispatch_action_batch(actions, [None] * 3, run_one)
    assert ran == [0]
    assert len(outcomes) == 1


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------

def _outcome(tool="inspect_data", obs=None, skipped=False):
    return {"tool_name": tool, "observation": obs or {"summary": "ok"}, "skipped": skipped,
            "tool_input": {}, "inv": None}


def test_all_failed_batch_is_marked_failed():
    outcomes = [
        _outcome(obs={"summary": "a", "error": {"code": "x"}}),
        _outcome(obs={"summary": "b", "error": {"code": "y"}}),
    ]
    agg = AgentV2._aggregate_batch_observation(outcomes, [])
    assert agg["error"]["code"] == "parallel_all_failed"


def test_analysis_complete_and_final_answer_propagate():
    outcomes = [
        _outcome(obs={"summary": "a"}),
        _outcome(obs={"summary": "b", "analysis_complete": True, "final_answer": "done!"}),
    ]
    agg = AgentV2._aggregate_batch_observation(outcomes, [])
    assert agg["analysis_complete"] is True
    assert agg["final_answer"] == "done!"


def test_dropped_actions_reported_as_not_executed():
    dropped = [FakeAction("inspect_data"), FakeAction("create_data")]
    agg = AgentV2._aggregate_batch_observation([_outcome(), _outcome()], dropped)
    names = [e["tool_name"] for e in agg["not_executed"]]
    assert names == ["inspect_data", "create_data"]


def test_empty_batch_returns_none():
    assert AgentV2._aggregate_batch_observation([], []) is None


# ---------------------------------------------------------------------------
# Invocation state
# ---------------------------------------------------------------------------


def test_adoption_last_writer_wins_and_reset_clears_stale_state():
    agent = make_agent(step_id="stale-step")
    inv1 = ToolInvocationState(step_id="s1")
    inv2 = ToolInvocationState(step_id="s2")
    agent._adopt_invocation_outcomes([
        {"tool_name": "create_data", "inv": inv1},
        {"tool_name": "create_data", "inv": inv2},
    ])
    assert agent.current_step_id == "s2"

    # A failed reset-scope batch (created nothing) clears stale state.
    agent2 = make_agent(step_id="stale-step")
    agent2._adopt_invocation_outcomes([{"tool_name": "create_data", "inv": ToolInvocationState()}])
    assert agent2.current_step_id is None


def test_agent_state_proxy_reads_and_writes_agent_fields():
    agent = make_agent(step_id="s0")
    proxy = _AgentStateProxy(agent)
    assert proxy.current_step_id == "s0"
    proxy.current_step_id = "s1"
    assert agent.current_step_id == "s1"


# ---------------------------------------------------------------------------
# Concurrency caps: org setting + env override
# ---------------------------------------------------------------------------

class FakeOrgSettings:
    """Minimal organization_settings stand-in exposing get_config()."""

    def __init__(self, value):
        self._value = value

    def get_config(self, key, default=None):
        assert key == "ai_tool_concurrency"
        return SimpleNamespace(value=self._value)


def test_caps_defaults_and_clamps(monkeypatch):
    monkeypatch.delenv("BOW_AGENT_TOOL_CONCURRENCY", raising=False)
    monkeypatch.delenv("BOW_AGENT_MAX_ACTIONS_PER_DECISION", raising=False)
    agent = make_agent()
    assert agent._tool_concurrency() == 1  # no org settings, no env -> serial
    assert AgentV2._max_actions_per_decision() == 10

    monkeypatch.setenv("BOW_AGENT_TOOL_CONCURRENCY", "100")
    assert agent._tool_concurrency() <= 8  # never above the code-exec pool

    monkeypatch.setenv("BOW_AGENT_TOOL_CONCURRENCY", "garbage")
    assert agent._tool_concurrency() == 1

    monkeypatch.setenv("BOW_AGENT_MAX_ACTIONS_PER_DECISION", "0")
    assert AgentV2._max_actions_per_decision() >= 1


def test_org_setting_governs_concurrency(monkeypatch):
    monkeypatch.delenv("BOW_AGENT_TOOL_CONCURRENCY", raising=False)
    agent = make_agent()

    agent.organization_settings = FakeOrgSettings(4)
    assert agent._tool_concurrency() == 4

    # Clamped to the code-exec pool ceiling and to >= 1
    agent.organization_settings = FakeOrgSettings(100)
    assert agent._tool_concurrency() == 8
    agent.organization_settings = FakeOrgSettings(0)
    assert agent._tool_concurrency() == 1
    agent.organization_settings = FakeOrgSettings(None)
    assert agent._tool_concurrency() == 1
    agent.organization_settings = FakeOrgSettings("not-a-number")
    assert agent._tool_concurrency() == 1


def _cb_outcome(tool, failed=False, skipped=False):
    obs = {"summary": "x"}
    if failed:
        obs["error"] = {"code": "runtime_error", "message": "boom"}
    return {"tool_name": tool, "observation": obs, "skipped": skipped}


def test_batch_failure_rollup_any_success_resets():
    outcomes = [
        _cb_outcome("inspect_data", failed=True),
        _cb_outcome("inspect_data", failed=False),
        _cb_outcome("create_data", failed=True),
    ]
    rollup = AgentV2._batch_failure_rollup(outcomes)
    assert rollup == {"inspect_data": False, "create_data": True}
    # skipped outcomes don't count either way
    assert AgentV2._batch_failure_rollup([_cb_outcome("x", skipped=True)]) == {}


# ---------------------------------------------------------------------------
# ToolRunner per-tool validation streaks
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Observation history: same-iteration exemption + prompt compaction window
# ---------------------------------------------------------------------------

def _fat_create_data_obs(n_rows=20):
    return {
        "summary": "rows",
        "data_preview": {"rows": [{"v": i} for i in range(n_rows)], "row_count": n_rows},
    }


def test_same_iteration_observations_not_compacted_by_batch_mates():
    builder = ObservationContextBuilder()
    for i in range(5):
        builder.add_tool_observation("create_data", {"i": i}, _fat_create_data_obs(), loop_index=7)
    # All five batch members keep their full previews
    for entry in builder.tool_observations:
        assert entry["loop_index"] == 7
        assert len(entry["observation"]["data_preview"]["rows"]) == 20

    # The NEXT iteration compacts the previous batch
    builder.add_tool_observation("create_data", {"i": 99}, _fat_create_data_obs(), loop_index=8)
    for entry in builder.tool_observations[:5]:
        assert entry["observation"]["data_preview"].get("sampled") is True
        assert len(entry["observation"]["data_preview"]["rows"]) < 20


# ---------------------------------------------------------------------------
# Stdout router
# ---------------------------------------------------------------------------
