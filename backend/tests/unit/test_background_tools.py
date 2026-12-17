"""Background tool runs: detach, finalize, stop, sweep, wake, tool time.

docs/design/background-tool-execution.md §9 Loop A.1. The generic machinery is
driven through AgentV2's own background path with the real ToolRunner, the
test-only ``debug_slow_probe`` tool and real rows; only the wake turn itself
(``run_machine_turn``, an LLM run) is replaced by a recorder.

Each test states a general invariant: a call that ends in time is an ordinary
result; one that outlives its wait detaches and later finalizes; a stop, a
failure and a lost worker all end the row and arm the wake; a wake is
delivered once per end and at least once across a crash.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import update

import main  # noqa: F401  (registers models and tools)
from app.ai.agent_v2 import AgentV2
from app.ai.context.durable_transcript import build_durable_transcript
from app.ai.context.parts import Outcome
from app.ai.context.tool_time import format_tool_duration, tool_time_prefix, tool_time_suffix
from app.ai.runner import background as bg
from app.ai.runner.policies import RetryPolicy, TimeoutPolicy
from app.ai.runner.tool_runner import ToolRunner
from app.ai.tools.base import Tool
from app.ai.tools.implementations.debug_slow_probe import DebugSlowProbeTool
from app.ai.tools.metadata import ToolMetadata
from app.ai.tools.schemas.events import ToolEndEvent, ToolStartEvent
from app.dependencies import async_session_maker
from app.models.agent_execution import AgentExecution
from app.models.completion import Completion
from app.models.membership import Membership
from app.models.organization import Organization
from app.models.report import Report
from app.models.tool_execution import ToolExecution
from app.models.user import User
from app.services import tool_job_service


# ---------------------------------------------------------------------------
# Pure: tool time and the wait_s contract
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("ms,text", [
    (0, "0s"), (999, "0s"), (59_999, "59s"), (60_000, "1m00s"), (220_000, "3m40s"),
    (3_599_999, "59m59s"), (3_600_000, "1h00m"), (4_320_000, "1h12m"),
])
def test_format_tool_duration_boundaries(ms, text):
    assert format_tool_duration(ms) == text


def test_fast_calls_add_no_time_and_slow_ones_say_how_long():
    fast = SimpleNamespace(status="success", duration_ms=9_999, background_at=None)
    slow = SimpleNamespace(status="success", duration_ms=10_000, background_at=None)
    failed_slow = SimpleNamespace(status="error", duration_ms=50_000, background_at=None)
    assert tool_time_suffix(fast) == "" and tool_time_prefix(fast) == ""
    assert "took 10s" in tool_time_suffix(slow) and "took 10s" in tool_time_prefix(slow)
    assert "took" not in tool_time_suffix(failed_slow)


def test_background_rows_say_running_or_ran_in_background():
    started = dt.datetime.utcnow() - dt.timedelta(minutes=4)
    running = SimpleNamespace(status="background", started_at=started, background_at=started,
                              duration_ms=None, progress_json={"done": 12400, "total": 40000})
    text = tool_time_suffix(running)
    assert "running in background" in text and "12,400/40,000" in text and "4m" in text
    finished = SimpleNamespace(status="success", duration_ms=41 * 60_000, background_at=started,
                               completed_at=started, progress_json=None)
    assert "ran in background" in tool_time_suffix(finished)
    assert tool_time_prefix(finished).startswith("[ran in background 41m")
    stopped = SimpleNamespace(status="stopped", duration_ms=5_000, background_at=started,
                              error_message="stopped by user", progress_json=None)
    assert "stopped" in tool_time_suffix(stopped)


def test_wait_s_is_injected_clamped_and_never_reaches_the_tool():
    schema = {"type": "object", "properties": {"steps": {"type": "integer"}}}
    injected = bg.with_wait_s(schema)
    assert "wait_s" in injected["properties"] and "wait_s" not in schema["properties"]
    assert injected["properties"]["wait_s"]["maximum"] == bg.WAIT_S_MAX < 300
    spec = DebugSlowProbeTool().spec
    for raw, expected in [(None, spec.default_wait_s), (0, 0), (50, 50), (10_000, bg.WAIT_S_MAX), (-3, 0)]:
        args = {"steps": 1} if raw is None else {"steps": 1, "wait_s": raw}
        assert bg.effective_wait_s(bg.pop_wait_s(args), spec) == expected
        assert "wait_s" not in args


def _te(status, **kw):
    base = dict(id=str(uuid.uuid4()), tool_name="create_data", tool_action=None, arguments_json={},
                agent_execution_id="ae", plan_decision_id=None, provider_call_id=None, provider_name=None,
                provider_signature=None, action_index=0, status=status, result_summary="ok",
                context_summary_json={"summary": "ok", "step_id": "s1"}, result_json=None,
                error_message=None, completion_id="c1", started_at=dt.datetime.utcnow(),
                completed_at=None, duration_ms=None, background_at=None, progress_json=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _replay(te):
    transcript, _ = build_durable_transcript(
        completions=[SimpleNamespace(id="c1", role="system")],
        blocks_by_completion={"c1": [SimpleNamespace(tool_execution_id=te.id, plan_decision_id="pd",
                                                     agent_execution_id="ae", block_index=0)]},
        tool_exec_by_id={te.id: te},
    )
    for turn in transcript.turns:
        for part in getattr(turn, "parts", []):
            if getattr(part, "kind", None) == "tool_result":
                return part
    raise AssertionError("no tool result replayed")


def test_replay_of_a_running_job_is_running_not_unknown_and_not_an_error():
    part = _replay(_te("background", background_at=dt.datetime.utcnow(), result_summary="still running"))
    assert part.outcome is Outcome.RUNNING
    assert not part.is_error
    assert "do not re-run" in part.content and "woken" in part.content


@pytest.mark.parametrize("ms,marked", [(2_000, False), (12_000, True), (300_000, True)])
def test_replay_marks_slow_results_with_their_time(ms, marked):
    part = _replay(_te("success", duration_ms=ms))
    assert part.outcome is Outcome.SUCCESS
    assert ("[took " in part.content) is marked
    if marked:
        assert part.content.startswith(f"[took {format_tool_duration(ms)}] ")


# ---------------------------------------------------------------------------
# DB-backed: the AgentV2 background path with the real runner
# ---------------------------------------------------------------------------

class _Settings:
    def __init__(self, **values):
        self.values = {"enable_background_tools": True, **values}

    def get_config(self, key):
        return SimpleNamespace(value=self.values[key]) if key in self.values else None


async def _seed(*, system_status="success"):
    async with async_session_maker() as db:
        user = User(name="U", email=f"bg-{uuid.uuid4().hex}@example.test", hashed_password="x", is_active=True)
        org = Organization(name=f"org {uuid.uuid4().hex}")
        db.add_all([user, org])
        await db.flush()
        db.add(Membership(user_id=str(user.id), organization_id=str(org.id), role="admin"))
        report = Report(title="R", slug=f"r-{uuid.uuid4().hex[:12]}", user_id=str(user.id),
                        organization_id=str(org.id))
        db.add(report)
        await db.flush()
        head = Completion(report_id=str(report.id), user_id=str(user.id), role="user", status="success",
                          prompt={"content": "go"}, completion={}, turn_index=0)
        db.add(head)
        await db.flush()
        system = Completion(report_id=str(report.id), user_id=str(user.id), role="system", status=system_status,
                            prompt={}, completion={}, parent_id=str(head.id), turn_index=0)
        db.add(system)
        await db.flush()
        execution = AgentExecution(completion_id=str(system.id), organization_id=str(org.id),
                                   user_id=str(user.id), report_id=str(report.id), status="success")
        db.add(execution)
        await db.commit()
        return SimpleNamespace(user=user, org=org, report=report, execution=str(execution.id),
                               system=str(system.id), head=str(head.id))


async def _new_row(seed, *, tool_name="debug_slow_probe", status="in_progress", **values):
    async with async_session_maker() as db:
        te = ToolExecution(agent_execution_id=seed.execution, tool_name=tool_name, arguments_json={},
                           status=status, started_at=dt.datetime.utcnow(), **values)
        db.add(te)
        await db.commit()
        await db.refresh(te)
        db.expunge(te)
        return te


async def _row(te_id):
    async with async_session_maker() as db:
        return await db.get(ToolExecution, te_id)


def _agent(seed, settings=None) -> AgentV2:
    agent = object.__new__(AgentV2)
    agent._session_maker = async_session_maker
    agent._writes = None
    agent._use_single_write_session = lambda: False
    agent._tool_db_lock = asyncio.Lock()
    agent.organization_settings = settings or _Settings()
    agent.organization = seed.org
    agent.report = seed.report
    agent.report_id = str(seed.report.id)
    agent.sigkill_event = asyncio.Event()
    agent.usage_limit_context = None
    agent.is_eval_run = False
    agent._is_sub_agent = False
    agent.system_completion = None
    agent.current_execution = None
    agent.tool_runner = ToolRunner(
        retry=RetryPolicy(max_attempts=2, backoff_ms=10, backoff_multiplier=1.0, jitter_ms=1),
        timeout=TimeoutPolicy(start_timeout_s=10, idle_timeout_s=180, hard_timeout_s=300),
    )
    return agent


def _inv():
    return SimpleNamespace(current_step_id=None, current_step=None, current_query=None,
                           current_visualization=None, current_widget=None)


@pytest.fixture
def wakes(monkeypatch):
    """Record armed wakes instead of scheduling them; speed up the pollers."""
    armed: list[str] = []
    monkeypatch.setattr(tool_job_service, "arm_wake", lambda te_id, **_: armed.append(str(te_id)) or "job")
    monkeypatch.setattr(bg, "DETACH_POLL_S", 0.1)
    monkeypatch.setattr(bg, "STOP_POLL_S", 0.1)
    monkeypatch.setattr(bg, "STOP_GRACE_S", 2.0)
    return armed


async def _run(agent, te, args, *, wait_s):
    tool = DebugSlowProbeTool()
    events: list = []

    async def emit(ev):
        events.append(ev)

    runtime_ctx = {"db": object(), "session_maker": async_session_maker, "sigkill_event": agent.sigkill_event}
    result = await agent._run_backgroundable(tool, "debug_slow_probe", dict(args), runtime_ctx, emit,
                                             te, _inv(), wait_s)
    return result, runtime_ctx, events


async def _finish(te_id, timeout=20):
    """Play the turn's hand-off, then wait for the job's finalizer."""
    job = bg.registry.get(te_id)
    assert job is not None, "a detached job is held by the registry until it ends"
    job.handoff_done.set()
    await asyncio.wait_for(job.finisher, timeout=timeout)




@pytest.mark.db
@pytest.mark.asyncio
@pytest.mark.parametrize("steps,step_s,wait_s", [(2, 0.05, 5), (1, 0.0, 3)])
async def test_a_call_that_ends_in_time_is_an_ordinary_result(wakes, steps, step_s, wait_s):
    seed = await _seed()
    te = await _new_row(seed)
    result, _ctx, _ = await _run(_agent(seed), te, {"steps": steps, "step_s": step_s}, wait_s=wait_s)
    assert not result.get("detached")
    assert result["observation"]["summary"] == "probe done"
    row = await _row(te.id)
    assert row.status != "background" and row.background_at is None
    assert bg.registry.get(te.id) is None
    assert wakes == []


@pytest.mark.db
@pytest.mark.asyncio
@pytest.mark.parametrize("steps,step_s,wait_s", [(6, 0.2, 0), (8, 0.25, 1)])
async def test_a_call_that_outlives_its_wait_detaches_then_finalizes(wakes, steps, step_s, wait_s):
    seed = await _seed()
    te = await _new_row(seed)
    result, ctx, _ = await _run(_agent(seed), te, {"steps": steps, "step_s": step_s}, wait_s=wait_s)

    obs = result["observation"]
    assert result.get("detached") and obs["status"] == "running_in_background"
    assert obs["job_id"] == str(te.id) and "re-run" in obs["guidance"]
    # Once detached, the tool must not reach the agent's session.
    assert ctx["db"] is None and ctx["_tool_detached"] is True
    row = await _row(te.id)
    assert row.status == "background" and row.background_at is not None
    assert row.background_reason == "wait_elapsed" and row.wake_on_finish
    if wait_s == 0:
        assert "progress" not in obs  # detached before the first progress event

    await _finish(te.id)
    row = await _row(te.id)
    assert row.status == "success" and row.success
    assert row.duration_ms >= steps * step_s * 1000 * 0.9
    assert row.progress_json["done"] == steps and row.progress_json["total"] == steps
    assert row.background_at is not None and row.completed_at is not None
    assert wakes == [str(te.id)]
    assert bg.registry.get(te.id) is None


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_run_in_background_request_detaches_an_attached_call(wakes):
    seed = await _seed()
    te = await _new_row(seed)

    async def press_button():
        await asyncio.sleep(0.3)
        async with async_session_maker() as db:
            row = await db.get(ToolExecution, te.id)
            row.background_requested_at = dt.datetime.utcnow()
            await db.commit()

    pressing = asyncio.create_task(press_button())
    t0 = asyncio.get_running_loop().time()
    result, _ctx, _ = await _run(_agent(seed), te, {"steps": 40, "step_s": 0.25}, wait_s=200)
    await pressing
    assert result.get("detached") and result["observation"]["background_reason"] == "user"
    assert "user moved" in result["observation"]["summary"].lower()
    assert asyncio.get_running_loop().time() - t0 < 3
    assert (await _row(te.id)).background_reason == "user"
    bg.registry.request_stop(te.id)
    await _finish(te.id)


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_stop_stamp_ends_a_detached_call_and_still_wakes_the_agent(wakes):
    seed = await _seed()
    te = await _new_row(seed)
    result, _ctx, _ = await _run(_agent(seed), te, {"steps": 200, "step_s": 0.1}, wait_s=0)
    assert result.get("detached")
    # Stamped by a route, as from another worker (not the in-process fast path).
    async with async_session_maker() as db:
        await db.execute(update(ToolExecution).where(ToolExecution.id == te.id)
                         .values(stop_requested_at=dt.datetime.utcnow()))
        await db.commit()
    await _finish(te.id, timeout=10)
    row = await _row(te.id)
    assert row.status == "stopped" and not row.success
    assert row.progress_json is None or row.progress_json.get("done", 0) < 200
    assert wakes == [str(te.id)]


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_failure_in_the_background_is_reported_not_retried(wakes):
    seed = await _seed()
    te = await _new_row(seed)
    result, _ctx, _ = await _run(_agent(seed), te, {"steps": 10, "step_s": 0.1, "fail_at": 4}, wait_s=0)
    assert result.get("detached")
    await _finish(te.id)
    row = await _row(te.id)
    assert row.status == "error" and not row.success and "failed" in (row.error_message or "")
    assert wakes == [str(te.id)]


class _CrashAfterDetach(Tool):
    """Raises once it notices it was detached (a non-idempotent side effect
    would be repeated by a retry)."""
    calls = 0

    @property
    def metadata(self):
        return ToolMetadata(name="crash_probe", description="x", backgroundable=True, idempotent=False)

    async def run_stream(self, tool_input, runtime_ctx):
        type(self).calls += 1
        yield ToolStartEvent(type="tool.start", payload={})
        for _ in range(50):
            await asyncio.sleep(0.05)
            if runtime_ctx.get("_tool_detached"):
                raise RuntimeError("boom after detach")
        yield ToolEndEvent(type="tool.end", payload={"observation": {"summary": "ok"}, "output": {}})


@pytest.mark.db
@pytest.mark.asyncio
async def test_an_exception_after_detach_is_not_replayed(wakes):
    seed = await _seed()
    te = await _new_row(seed, tool_name="crash_probe")
    agent = _agent(seed)
    _CrashAfterDetach.calls = 0
    runtime_ctx = {"db": object(), "sigkill_event": agent.sigkill_event}

    async def emit(ev):
        return None

    result = await agent._run_backgroundable(_CrashAfterDetach(), "crash_probe", {}, runtime_ctx, emit, te, _inv(), 0)
    assert result.get("detached")
    await _finish(te.id)
    assert _CrashAfterDetach.calls == 1
    assert (await _row(te.id)).status == "error"


class _SetupThenWork(Tool):
    """Reads through the agent's session for `setup_s`, then signals it may
    move to the background (detach_after_setup), then works for `work_s`."""

    def __init__(self, setup_s: float, work_s: float):
        self.setup_s, self.work_s = setup_s, work_s
        self.setup_done_at = None

    @property
    def metadata(self):
        return ToolMetadata(name="setup_probe", description="x", backgroundable=True,
                            detach_after_setup=True, idempotent=False)

    async def run_stream(self, tool_input, runtime_ctx):
        yield ToolStartEvent(type="tool.start", payload={})
        await asyncio.sleep(self.setup_s)
        # Still on the agent's session here: a detach must not have happened.
        assert not runtime_ctx.get("_tool_detached"), "detached during setup"
        self.setup_done_at = asyncio.get_running_loop().time()
        runtime_ctx["_background_ready"].set()
        await asyncio.sleep(self.work_s)
        yield ToolEndEvent(type="tool.end", payload={"observation": {"summary": "ok"}, "output": {}})


@pytest.mark.db
@pytest.mark.asyncio
@pytest.mark.parametrize("button", [False, True])
async def test_a_due_detach_waits_for_the_tool_to_finish_its_setup(wakes, button):
    seed = await _seed()
    te = await _new_row(seed, tool_name="setup_probe")
    agent = _agent(seed)
    tool = _SetupThenWork(setup_s=0.6, work_s=2.0)
    runtime_ctx = {"db": object(), "sigkill_event": agent.sigkill_event}

    async def emit(ev):
        return None

    if button:  # "Run in background" pressed during setup
        async def press():
            await asyncio.sleep(0.1)
            bg.registry.get(te.id).detach_event.set()
        pressing = asyncio.create_task(press())
    wait_s = 200 if button else 0
    result = await agent._run_backgroundable(tool, "setup_probe", {}, runtime_ctx, emit, te, _inv(), wait_s)
    detached_at = asyncio.get_running_loop().time()
    if button:
        await pressing
    assert result.get("detached")
    assert result["observation"]["background_reason"] == ("user" if button else "wait_elapsed")
    assert tool.setup_done_at is not None and detached_at >= tool.setup_done_at
    assert detached_at - tool.setup_done_at < 1.0  # left as soon as it was allowed
    await _finish(te.id)
    assert (await _row(te.id)).status == "success"


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_call_that_ends_during_its_setup_is_an_ordinary_result(wakes):
    seed = await _seed()
    te = await _new_row(seed, tool_name="setup_probe")
    agent = _agent(seed)

    class _QuickSetupOnly(_SetupThenWork):
        async def run_stream(self, tool_input, runtime_ctx):
            yield ToolStartEvent(type="tool.start", payload={})
            await asyncio.sleep(0.3)
            yield ToolEndEvent(type="tool.end", payload={"observation": {"summary": "ok"}, "output": {}})

    async def emit(ev):
        return None

    result = await agent._run_backgroundable(_QuickSetupOnly(0, 0), "setup_probe", {},
                                             {"db": object(), "sigkill_event": agent.sigkill_event},
                                             emit, te, _inv(), 0)
    assert not result.get("detached") and result["observation"]["summary"] == "ok"


def test_create_data_detaches_only_after_its_setup():
    from app.ai.tools.implementations.create_data import CreateDataTool

    assert CreateDataTool().metadata.detach_after_setup is True


@pytest.mark.db
@pytest.mark.asyncio
async def test_at_the_cap_a_call_stays_attached(wakes):
    seed = await _seed()
    await _new_row(seed, status="background", heartbeat_at=dt.datetime.utcnow())
    te = await _new_row(seed)
    agent = _agent(seed, _Settings(background_tools_max_per_report=1))
    result, _ctx, _ = await _run(agent, te, {"steps": 3, "step_s": 0.1}, wait_s=0)
    assert not result.get("detached")
    assert result["observation"]["summary"] == "probe done"
    assert (await _row(te.id)).status != "background"


@pytest.mark.db
@pytest.mark.asyncio
async def test_disabled_or_machine_runs_never_detach(wakes):
    seed = await _seed()
    probe = DebugSlowProbeTool()
    off = _agent(seed, _Settings(enable_background_tools=False))
    args = {"steps": 1, "wait_s": 0}
    assert off._background_wait_for(probe, args) is None and "wait_s" not in args
    sub = _agent(seed)
    sub._is_sub_agent = True
    assert sub._background_wait_for(probe, {"steps": 1}) is None
    on = _agent(seed)
    assert on._background_wait_for(probe, {"steps": 1, "wait_s": 7}) == 7


# ---------------------------------------------------------------------------
# Sweep and wake
# ---------------------------------------------------------------------------

@pytest.mark.db
@pytest.mark.asyncio
async def test_the_sweep_interrupts_only_lost_jobs(wakes):
    seed = await _seed()
    old = dt.datetime.utcnow() - dt.timedelta(seconds=bg.STALE_AFTER_S + 30)
    lost = await _new_row(seed, status="background", heartbeat_at=old, background_at=old)
    alive = await _new_row(seed, status="background", heartbeat_at=dt.datetime.utcnow())
    held = await _new_row(seed, status="background", heartbeat_at=old)
    bg.registry.add(bg.BackgroundJob(tool_execution_id=str(held.id), tool_name="debug_slow_probe"))
    try:
        swept = await tool_job_service.sweep_stale_tool_jobs()
    finally:
        bg.registry.remove(str(held.id))
    assert str(lost.id) in swept and str(alive.id) not in swept and str(held.id) not in swept
    row = await _row(lost.id)
    assert row.status == "interrupted" and row.wake_on_finish and row.error_message
    assert (await _row(alive.id)).status == "background"
    assert str(lost.id) in wakes


@pytest.fixture
def machine_turns(monkeypatch):
    turns: list[dict] = []

    async def fake_turn(session, **kwargs):
        turns.append(kwargs)
        return SimpleNamespace(id=str(uuid.uuid4()))

    import app.services.machine_turn as mt
    monkeypatch.setattr(mt, "run_machine_turn", fake_turn)
    monkeypatch.setattr(tool_job_service, "arm_wake", lambda *a, **k: "job")
    return turns


@pytest.mark.db
@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["success", "error", "stopped", "interrupted"])
async def test_a_finished_job_wakes_the_agent_once(machine_turns, status):
    seed = await _seed()
    te = await _new_row(seed, status=status, wake_on_finish=True, duration_ms=125_000,
                        result_summary="labelled 3,000 values")
    assert await tool_job_service.deliver_wake(str(te.id)) is True
    assert await tool_job_service.deliver_wake(str(te.id)) is False
    assert len(machine_turns) == 1
    turn = machine_turns[0]
    assert turn["trigger_source"] == "tool_job" and turn["message_type"] == "tool_job_event"
    assert "[Background tool finished]" in turn["instruction"] and status in turn["instruction"]
    assert "already handled" in turn["instruction"]
    assert turn["meta"]["status"] == status and turn["meta"]["tool_execution_id"] == str(te.id)
    assert turn["user"].id == seed.user.id
    assert not (await _row(te.id)).wake_on_finish


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_wake_lost_before_its_flag_was_cleared_is_delivered_again(machine_turns, monkeypatch):
    seed = await _seed()
    te = await _new_row(seed, status="success", wake_on_finish=True, duration_ms=1_000)
    real_clear = tool_job_service._clear_wake
    crashed = {"n": 0}

    async def crash_once(session, te_id):
        if crashed["n"] == 0:
            crashed["n"] += 1
            raise RuntimeError("worker died after the wake turn")
        await real_clear(session, te_id)

    monkeypatch.setattr(tool_job_service, "_clear_wake", crash_once)
    with pytest.raises(RuntimeError):
        await tool_job_service.deliver_wake(str(te.id))
    assert (await _row(te.id)).wake_on_finish  # still owed
    assert await tool_job_service.deliver_wake(str(te.id)) is True
    assert len(machine_turns) == 2  # at least once


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_wake_queues_behind_a_running_turn(machine_turns, monkeypatch):
    seed = await _seed(system_status="in_progress")
    te = await _new_row(seed, status="success", wake_on_finish=True, duration_ms=1_000)
    rearmed: list = []
    monkeypatch.setattr(tool_job_service, "arm_wake", lambda te_id, **kw: rearmed.append(kw) or "job")
    assert await tool_job_service.deliver_wake(str(te.id)) is False
    assert machine_turns == [] and rearmed and rearmed[0]["attempt"] == 2
    assert (await _row(te.id)).wake_on_finish


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_wake_is_dropped_when_the_user_can_no_longer_act(machine_turns):
    seed = await _seed()
    te = await _new_row(seed, status="success", wake_on_finish=True, duration_ms=1_000)
    async with async_session_maker() as db:
        await db.execute(update(User).where(User.id == seed.user.id).values(is_active=False))
        await db.commit()
    assert await tool_job_service.deliver_wake(str(te.id)) is False
    assert machine_turns == []
    assert not (await _row(te.id)).wake_on_finish


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_wake_turn_that_fails_is_delivered_once(monkeypatch):
    """The wake turn ran and failed (its strip says so): no second wake."""
    seed = await _seed()
    te = await _new_row(seed, status="success", wake_on_finish=True, duration_ms=1_000)
    calls: list = []

    async def failing_turn(session, **kwargs):
        calls.append(kwargs)
        raise RuntimeError("agent could not start")

    import app.services.machine_turn as mt
    monkeypatch.setattr(mt, "run_machine_turn", failing_turn)
    rearmed: list = []
    monkeypatch.setattr(tool_job_service, "arm_wake", lambda *a, **k: rearmed.append(k) or "job")
    monkeypatch.setattr("app.core.scheduler.claim_scheduled_run", lambda job_id: True)
    await tool_job_service.run_tool_job_wake("tooljob:x", str(te.id))
    assert len(calls) == 1 and rearmed == []
    assert not (await _row(te.id)).wake_on_finish
    assert await tool_job_service.deliver_wake(str(te.id)) is False
    assert len(calls) == 1


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_wake_that_fails_before_its_turn_is_tried_again(monkeypatch):
    seed = await _seed()
    te = await _new_row(seed, status="success", wake_on_finish=True, duration_ms=1_000)

    async def broken_snapshot(*a, **k):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(tool_job_service, "_job_snapshot", broken_snapshot)
    rearmed: list = []
    monkeypatch.setattr(tool_job_service, "arm_wake", lambda te_id, **k: rearmed.append(k) or "job")
    monkeypatch.setattr("app.core.scheduler.claim_scheduled_run", lambda job_id: True)
    await tool_job_service.run_tool_job_wake("tooljob:x", str(te.id), attempt=1)
    assert rearmed and rearmed[0]["attempt"] == 2
    assert (await _row(te.id)).wake_on_finish
    rearmed.clear()
    await tool_job_service.run_tool_job_wake("tooljob:x", str(te.id), attempt=tool_job_service.WAKE_ERROR_RETRIES)
    assert rearmed == []  # bounded


# --------------------------------------------------------------------------
# create_data adoption: heartbeat, sandbox budget, metadata
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_heartbeat_ticks_during_silence_and_loses_no_item():
    from app.ai.runner.background import with_heartbeat

    async def slow():
        yield {"type": "progress", "payload": {"stage": "a"}}
        await asyncio.sleep(0.35)
        yield {"type": "done", "payload": {}}

    items = [e async for e in with_heartbeat(slow(), interval_s=0.1)]
    kinds = [e["type"] for e in items]
    assert kinds[0] == "progress" and kinds[-1] == "done"
    assert kinds.count("heartbeat") >= 2
    assert all(k in ("progress", "done", "heartbeat") for k in kinds)


@pytest.mark.asyncio
async def test_heartbeat_silent_when_stream_is_busy():
    from app.ai.runner.background import with_heartbeat

    async def fast():
        for i in range(5):
            yield {"type": "progress", "payload": {"i": i}}

    items = [e async for e in with_heartbeat(fast(), interval_s=5)]
    assert [e["payload"]["i"] for e in items] == list(range(5))


def test_sandbox_with_timeout_only_raises():
    from app.ai.code_execution.sandbox.config import SandboxLimits
    base = SandboxLimits(timeout_seconds=600, memory_mb=512, cpu_seconds=600, require_landlock=False)
    assert base.with_timeout(None) is base
    assert base.with_timeout(300) is base
    up = base.with_timeout(1800)
    assert up.timeout_seconds == 1800 and up.cpu_seconds == 1800 and up.memory_mb == 512
    pinned = SandboxLimits(timeout_seconds=600, memory_mb=512, cpu_seconds=120, require_landlock=False)
    assert pinned.with_timeout(1800).cpu_seconds == 120


def test_create_data_is_backgroundable_with_design_budget():
    from app.ai.tools.implementations.create_data import CreateDataTool
    meta = CreateDataTool().metadata
    assert meta.backgroundable is True
    assert meta.default_wait_s == 120
    assert meta.max_background_s == 1800


@pytest.mark.asyncio
async def test_heartbeat_progress_writes_nothing():
    """A heartbeat must not reach the data-write stages (executing_code etc.)."""
    agent = object.__new__(AgentV2)
    called = []
    agent._writes_session = lambda: called.append(1)  # would be used by a writing stage
    await AgentV2._handle_streaming_event(
        agent, "create_data",
        {"type": "tool.progress", "payload": {"heartbeat": True, "elapsed_s": 30, "timing": False}},
        None,
    )
    assert called == []


@pytest.mark.db
@pytest.mark.asyncio
async def test_a_detached_call_writes_through_the_agent_only_after_the_turn_ends(wakes):
    """Single-writer mode routes row writes through the turn's own session
    until the turn ends: a detached call's persistence must wait for that,
    then replay every event in order before its output handling."""
    seed = await _seed()
    te = await _new_row(seed)
    agent = _agent(seed)
    agent._use_single_write_session = lambda: True  # always so on SQLite
    agent._run_over = asyncio.Event()  # the turn is still running
    writes: list = []

    async def record_event(tool_name, ev, tool_input=None, inv=None):
        writes.append(("event", agent._run_over.is_set(), ev))

    async def record_output(tool_name, tool_input, observation, tool_output, inv=None):
        writes.append(("output", agent._run_over.is_set(), None))

    agent._handle_streaming_event = record_event
    agent._handle_tool_output = record_output
    result, _ctx, seen = await _run(agent, te, {"steps": 4, "step_s": 0.1}, wait_s=0)
    assert result.get("detached")

    job = bg.registry.get(te.id)
    job.handoff_done.set()
    await asyncio.sleep(1.0)  # the tool has ended; the turn has not
    assert not job.finisher.done()
    assert writes == []
    assert len(job.deferred_events) >= 1

    agent._run_over.set()
    await asyncio.wait_for(job.finisher, timeout=10)
    assert writes and all(after for _kind, after, _ev in writes)
    assert [kind for kind, _a, _e in writes][-1] == "output"
    assert len([w for w in writes if w[0] == "event"]) >= 1 and job.deferred_events == []
    assert (await _row(te.id)).status == "success"
    assert wakes == [str(te.id)]


@pytest.mark.db
@pytest.mark.asyncio
async def test_with_a_session_per_writer_a_detached_call_does_not_wait_for_the_turn(wakes):
    """Outside single-writer mode each write opens its own session: the
    detached call's rows are written as it goes and it finalizes at once."""
    seed = await _seed()
    te = await _new_row(seed)
    agent = _agent(seed)  # _use_single_write_session() is False
    agent._run_over = asyncio.Event()  # the turn is still running
    seen: list = []

    async def record_event(tool_name, ev, tool_input=None, inv=None):
        seen.append(ev)

    async def record_output(*a, **k):
        seen.append("output")

    agent._handle_streaming_event = record_event
    agent._handle_tool_output = record_output
    result, _ctx, _ = await _run(agent, te, {"steps": 3, "step_s": 0.1}, wait_s=0)
    assert result.get("detached")
    job = bg.registry.get(te.id)
    job.handoff_done.set()
    await asyncio.wait_for(job.finisher, timeout=10)  # never waited for _run_over
    assert seen and seen[-1] == "output" and not agent._run_over.is_set()
    assert (await _row(te.id)).status == "success"


def test_arming_a_wake_is_retried_when_the_job_store_refuses(monkeypatch):
    from app.core.scheduler import scheduler

    calls: list = []

    def flaky_add_job(**kwargs):
        calls.append(kwargs["id"])
        if len(calls) < 3:
            raise RuntimeError("database is locked")

    monkeypatch.setattr(scheduler, "add_job", flaky_add_job)
    monkeypatch.setattr(tool_job_service, "ARM_RETRY_BASE_S", 0.01)

    async def go():
        assert tool_job_service.arm_wake("te-1") is None  # refused now ...
        for _ in range(100):
            if len(calls) >= 3:
                break
            await asyncio.sleep(0.01)

    asyncio.run(go())
    assert calls == ["tooljob:te-1"] * 3  # ... armed on the third try, once


def test_arming_gives_up_after_its_retries(monkeypatch):
    from app.core.scheduler import scheduler

    calls: list = []
    monkeypatch.setattr(scheduler, "add_job", lambda **kw: calls.append(1) or (_ for _ in ()).throw(RuntimeError("locked")))
    monkeypatch.setattr(tool_job_service, "ARM_RETRY_BASE_S", 0.001)

    async def go():
        tool_job_service.arm_wake("te-2")
        await asyncio.sleep(0.5)

    asyncio.run(go())
    assert len(calls) == tool_job_service.ARM_RETRIES  # bounded; the sweep takes over


@pytest.mark.db
@pytest.mark.asyncio
async def test_the_sweep_rearms_a_wake_that_is_owed_and_not_scheduled(monkeypatch):
    from app.core.scheduler import scheduler

    seed = await _seed()
    old = dt.datetime.utcnow() - dt.timedelta(minutes=10)
    owed = await _new_row(seed, status="success", wake_on_finish=True, completed_at=old)
    queued = await _new_row(seed, status="error", wake_on_finish=True, completed_at=old)
    recent = await _new_row(seed, status="success", wake_on_finish=True, completed_at=dt.datetime.utcnow())
    delivered = await _new_row(seed, status="success", wake_on_finish=False, completed_at=old)
    running = await _new_row(seed, status="background", wake_on_finish=True, completed_at=None)

    # A busy-report retry of `queued` is already scheduled.
    pending = [SimpleNamespace(id=tool_job_service.wake_job_id(str(queued.id), 3))]
    monkeypatch.setattr(scheduler, "get_jobs", lambda: pending)
    armed: list[str] = []
    monkeypatch.setattr(tool_job_service, "arm_wake", lambda te_id, **_: armed.append(str(te_id)) or "job")

    rearmed = await tool_job_service.rearm_owed_wakes()
    assert str(owed.id) in armed and str(owed.id) in rearmed
    for te in (queued, recent, delivered, running):
        assert str(te.id) not in armed


@pytest.mark.db
@pytest.mark.asyncio
async def test_every_sweep_also_rearms_owed_wakes(monkeypatch):
    calls: list = []

    async def fake_rearm(*a, **k):
        calls.append(1)
        return []

    monkeypatch.setattr(tool_job_service, "rearm_owed_wakes", fake_rearm)
    monkeypatch.setattr(tool_job_service, "arm_wake", lambda te_id, **_: "job")
    await tool_job_service.sweep_stale_tool_jobs()
    assert calls == [1]
