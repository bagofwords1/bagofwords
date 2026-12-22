"""Per-action timeout: one action that never returns must not hold the run.

Reported shape: a "Planning (action)" block stays in_progress with no tool
attached until the run is stopped by hand, while every sibling action of the
same decision (and every Power BI query) finished. The run waits on that one
action forever.

Contract covered here, through ``AgentV2._dispatch_action_batch`` (the single
place every planner action goes through):

- an action that does not return within its budget is stopped, and the batch
  returns: serial (a lone create_artifact) and concurrent (one of five
  create_data) alike; siblings keep their real results;
- the stopped action becomes an ``action_timeout`` error observation that
  names where it was stuck, so the planner can go on;
- its block and tool row are closed as errors in the database, with the
  reason on the tool row, whether or not the tool had started.
"""

import asyncio
import uuid

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.ai.agent_v2 import AgentV2, _set_action_stage
from app.ai.viz_refinement import VizRefinementTracker


class FakeAction:
    def __init__(self, name, arguments=None):
        self.name = name
        self.arguments = arguments or {}
        self.type = "tool_call"
        self.id = f"call_{uuid.uuid4().hex[:8]}"


async def _noop_async(*_args, **_kwargs):
    return None


def make_agent() -> AgentV2:
    agent = AgentV2.__new__(AgentV2)
    agent.sigkill_event = asyncio.Event()
    agent.current_widget = None
    agent.current_query = None
    agent.current_step = None
    agent.current_step_id = None
    agent.current_visualization = None
    agent._tool_db_lock = asyncio.Lock()
    agent._viz_refinements = VizRefinementTracker(announce=_noop_async, apply=_noop_async)
    return agent


def ok_outcome(idx, action, block_id, inv):
    return {
        "index": idx, "tool_name": action.name, "tool_input": action.arguments, "action": action,
        "observation": {"summary": f"done-{idx}"}, "tool_output": None, "tool_execution": None,
        "block_id": block_id, "inv": inv, "created_widget_id": None, "created_step_id": None,
        "created_visualization_ids": None, "skipped": False,
    }


class HangingRunner:
    """run_one stand-in: the actions in ``hang`` block on a lock nobody
    releases (the realistic shape: a shared-session lock or DB lock wait),
    after marking the stage they are in; the rest finish normally."""

    def __init__(self, hang=(), stage="waiting_db_lock_to_start"):
        self.hang = set(hang)
        self.stage = stage
        self.cancelled = set()
        self._held = asyncio.Lock()

    async def __call__(self, idx, action, block_id, inv):
        if idx in self.hang:
            if not self._held.locked():
                await self._held.acquire()  # held forever by "someone else"
            _set_action_stage(inv, self.stage)
            try:
                async with self._held:
                    pass
            except asyncio.CancelledError:
                self.cancelled.add(idx)
                raise
        await asyncio.sleep(0.01)
        return ok_outcome(idx, action, block_id, inv)


@pytest.fixture
def short_action_timeout(monkeypatch):
    monkeypatch.setenv("BOW_AGENT_ACTION_TIMEOUT_S", "0.3")
    monkeypatch.setenv("BOW_AGENT_TOOL_CONCURRENCY", "4")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tools,hang",
    [
        (["create_artifact"], 0),                      # lone action, serial path
        (["create_data"] * 5, 2),                      # one of five, concurrent path
        (["create_data", "create_artifact"], 1),       # mixed batch, forced serial
    ],
)
async def test_an_action_that_never_returns_is_stopped_and_the_batch_returns(short_action_timeout, tools, hang):
    agent = make_agent()
    runner = HangingRunner(hang={hang})
    actions = [FakeAction(t) for t in tools]

    # Without the timeout this await never returns.
    outcomes = await asyncio.wait_for(
        agent._dispatch_action_batch(actions, [None] * len(actions), runner), timeout=10,
    )

    assert [o["index"] for o in outcomes] == list(range(len(actions)))
    stuck = outcomes[hang]
    assert stuck["tool_name"] == tools[hang]
    assert stuck["observation"]["error"]["code"] == "action_timeout"
    assert stuck["observation"]["success"] is False
    assert hang in runner.cancelled, "the stuck action must be cancelled, not left running"
    for i, o in enumerate(outcomes):
        if i != hang:
            assert o["skipped"] is False
            assert "error" not in o["observation"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["waiting_db_lock_to_start", "saving_output", "recording_result"])
async def test_the_timeout_says_where_the_action_was_stuck(short_action_timeout, stage):
    agent = make_agent()
    outcomes = await asyncio.wait_for(
        agent._dispatch_action_batch([FakeAction("create_artifact")], [None], HangingRunner(hang={0}, stage=stage)),
        timeout=10,
    )
    error = outcomes[0]["observation"]["error"]
    assert error["stage"] == stage
    assert error["timeout_seconds"] >= 0
    assert error["message"]


@pytest.mark.asyncio
async def test_actions_within_budget_keep_their_results(monkeypatch):
    monkeypatch.setenv("BOW_AGENT_ACTION_TIMEOUT_S", "5")
    monkeypatch.setenv("BOW_AGENT_TOOL_CONCURRENCY", "4")
    agent = make_agent()
    actions = [FakeAction("create_data") for _ in range(5)]
    outcomes = await agent._dispatch_action_batch(actions, [None] * 5, HangingRunner())
    assert all(not o["skipped"] and "error" not in o["observation"] for o in outcomes)


@pytest.mark.asyncio
async def test_a_stuck_chart_barrier_is_stopped_too(short_action_timeout):
    """The wait for earlier charts to be saved runs before the action and has
    no limit of its own: it is covered by the same timeout."""
    agent = make_agent()

    async def _hanging_barrier(_tool_name):
        await asyncio.Event().wait()

    agent._viz_barrier = _hanging_barrier
    runner = HangingRunner()
    outcomes = await asyncio.wait_for(
        agent._dispatch_action_batch([FakeAction("create_artifact")], [None], runner), timeout=10,
    )
    assert outcomes[0]["observation"]["error"]["code"] == "action_timeout"
    assert outcomes[0]["observation"]["error"]["stage"] == "waiting_for_charts"


@pytest.mark.asyncio
async def test_a_slow_chart_barrier_does_not_eat_the_actions_own_budget(monkeypatch):
    """Barrier and action each stay within the limit, their sum does not:
    the action must keep its result."""
    monkeypatch.setenv("BOW_AGENT_ACTION_TIMEOUT_S", "1.0")
    agent = make_agent()

    async def _slow_barrier(_tool_name):
        await asyncio.sleep(0.6)

    async def _slow_action(idx, action, block_id, inv):
        await asyncio.sleep(0.6)
        return ok_outcome(idx, action, block_id, inv)

    agent._viz_barrier = _slow_barrier
    outcomes = await agent._dispatch_action_batch([FakeAction("create_artifact")], [None], _slow_action)
    assert outcomes[0]["skipped"] is False
    assert "error" not in outcomes[0]["observation"]


@pytest.mark.asyncio
async def test_after_repeated_timeouts_the_planner_is_told_not_to_retry(short_action_timeout):
    """A timed-out action never reaches the failure breakers, so the run
    itself must stop the planner from retrying a step that keeps hanging."""
    agent = make_agent()
    errors = []
    for _ in range(3):
        outcomes = await asyncio.wait_for(
            agent._dispatch_action_batch([FakeAction("create_artifact")], [None], HangingRunner(hang={0})),
            timeout=10,
        )
        errors.append(outcomes[0]["observation"]["error"])
    assert errors[0]["retry_allowed"] is True
    assert all(e["retry_allowed"] is False for e in errors[1:])


@pytest.mark.asyncio
async def test_a_zero_limit_turns_the_timeout_off(monkeypatch):
    monkeypatch.setenv("BOW_AGENT_ACTION_TIMEOUT_S", "0")
    agent = make_agent()
    task = asyncio.ensure_future(
        agent._dispatch_action_batch([FakeAction("create_artifact")], [None], HangingRunner(hang={0}))
    )
    done, _ = await asyncio.wait({task}, timeout=0.5)
    assert not done, "with the limit off, a stuck action is not stopped"
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


# ---------------------------------------------------------------------------
# The stuck action's rows are closed as errors
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def session_maker():
    from app.models.base import Base
    from app.models.completion import Completion

    Completion.__table__.c.sigkill.nullable = True
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    await engine.dispose()


async def _seed_hung_block(maker, *, tool_started: bool):
    """A decision's block as the reports show it: in_progress, no tool
    attached; with tool_started, the action had already written its
    in_progress tool row (not yet linked to the block)."""
    from app.models.agent_execution import AgentExecution
    from app.models.completion import Completion
    from app.models.completion_block import CompletionBlock
    from app.models.organization import Organization
    from app.models.plan_decision import PlanDecision
    from app.models.report import Report
    from app.models.tool_execution import ToolExecution
    from app.models.user import User

    async with maker() as db:
        user = User(name="U", email=f"u-{uuid.uuid4()}@x.dev", hashed_password="x")
        org = Organization(name=f"Org-{uuid.uuid4()}")
        db.add_all([user, org])
        await db.flush()
        report = Report(title="R", slug=f"r-{uuid.uuid4()}", user_id=str(user.id), organization_id=str(org.id))
        db.add(report)
        await db.flush()
        completion = Completion(prompt={"content": ""}, completion={}, status="in_progress", model="test",
                                role="system", message_type="ai_completion", report_id=str(report.id))
        db.add(completion)
        await db.flush()
        ae = AgentExecution(completion_id=str(completion.id), organization_id=str(org.id),
                            user_id=str(user.id), report_id=str(report.id), status="in_progress")
        db.add(ae)
        await db.flush()
        pd = PlanDecision(agent_execution_id=str(ae.id), seq=2, loop_index=0, plan_type="action",
                          action_name="create_artifact")
        db.add(pd)
        await db.flush()
        if tool_started:
            db.add(ToolExecution(agent_execution_id=str(ae.id), plan_decision_id=str(pd.id), tool_name="create_artifact",
                                 arguments_json={}, status="in_progress", success=False, action_index=0))
        block = CompletionBlock(completion_id=str(completion.id), agent_execution_id=str(ae.id), source_type="decision",
                                plan_decision_id=str(pd.id), block_index=200, loop_index=0,
                                title="Planning (action)", status="in_progress")
        db.add(block)
        await db.commit()
        return str(block.id), str(completion.id), ae


@pytest.mark.db
@pytest.mark.asyncio
@pytest.mark.parametrize("tool_started", [False, True])
async def test_a_stopped_actions_block_and_tool_row_end_as_errors(short_action_timeout, session_maker, tool_started):
    from sqlalchemy import select
    from app.models.completion_block import CompletionBlock
    from app.models.tool_execution import ToolExecution
    from app.project_manager import ProjectManager

    block_id, completion_id, ae = await _seed_hung_block(session_maker, tool_started=tool_started)
    agent = make_agent()
    agent._session_maker = session_maker
    agent.project_manager = ProjectManager()
    agent.db = None
    agent.current_execution = ae
    agent.system_completion_id = completion_id
    events = []

    async def _capture(ev):
        events.append(ev)

    agent._emit_sse_event = _capture

    outcomes = await asyncio.wait_for(
        agent._dispatch_action_batch([FakeAction("create_artifact")], [block_id], HangingRunner(hang={0})),
        timeout=10,
    )
    assert outcomes[0]["observation"]["error"]["code"] == "action_timeout"

    async with session_maker() as db:
        block = await db.get(CompletionBlock, block_id)
        assert block.status == "error"
        assert block.completed_at is not None
        assert block.tool_execution_id, "the block must show the failed tool, not an empty Planning (action)"
        rows = (await db.execute(select(ToolExecution))).scalars().all()
        assert len(rows) == 1, "an existing in_progress row is closed, not duplicated"
        te = rows[0]
        assert str(te.id) == block.tool_execution_id
        assert te.status == "error" and te.success is False
        assert te.error_message
        assert te.result_json["error"]["code"] == "action_timeout"

    upserts = [e for e in events if e.event == "block.upsert"]
    assert upserts and upserts[-1].data["block"]["status"] == "error"
