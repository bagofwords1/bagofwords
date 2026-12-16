"""A lost caller transaction ends the run at once; nothing else does.

Contract: only an exception that says it ends the agent run
(`ends_agent_run`: the caller's transaction is gone, so its session can
commit nothing more) comes back as a terminal observation that completes the
analysis with the error's own fixed message. An error that is terminal for
one code attempt only (`terminal_execution_error`: a refused table, a busy
connection, a query an admin cancelled, a sandbox that cannot run) reaches
the planner as an ordinary error observation, so it can explain and carry on
with other work. The runner retries neither kind: the tool is called once,
so a query an admin cancelled is never sent again by a tool retry. Any other
failure keeps the retry policy.
"""
from __future__ import annotations

from collections.abc import AsyncIterator

import pytest

from app.ai.code_execution.code_execution import TableAccessError
from app.ai.code_execution.sandbox.runner import SandboxModeRefused, SandboxUnavailableError
from app.ai.runner.policies import RetryPolicy
from app.ai.runner.tool_runner import ToolRunner
from app.data_sources.clients.bow_client import BowInfrastructureError
from app.data_sources.query_executions import ConnectionBusyError, QueryKilledError, QueryRunStoppedError
from app.services.entity_service import CallerTransactionLost


class _FailingTool:
    name = "failing_tool"
    spec = None
    metadata = None
    input_model = None
    output_model = None

    def __init__(self, error: Exception):
        self.error = error
        self.calls = 0

    async def run_stream(self, tool_input, runtime_ctx) -> AsyncIterator[dict]:
        self.calls += 1
        yield {"type": "tool.progress", "payload": {"stage": "working"}}
        raise self.error


async def _run(tool):
    events = []

    async def emit(event):
        events.append(event)

    runner = ToolRunner(retry=RetryPolicy(max_attempts=3, backoff_ms=1, jitter_ms=0))
    return await runner.run(tool, {}, {"mode": "chat"}, emit), events


@pytest.mark.asyncio
async def test_a_lost_caller_transaction_ends_the_run_without_a_retry():
    tool = _FailingTool(CallerTransactionLost())
    result, events = await _run(tool)

    assert tool.calls == 1
    assert result["success"] is False
    assert result["terminal_execution_error"] is True
    assert result["analysis_complete"] is True
    assert result["final_answer"] == "The run's result could not be saved."
    assert result["error"]["message"] == "The run's result could not be saved."
    assert [e["type"] for e in events].count("tool.error") == 1


@pytest.mark.asyncio
async def test_an_ordinary_failure_is_still_retried():
    tool = _FailingTool(RuntimeError("temporary"))
    result, _events = await _run(tool)

    assert tool.calls == 3
    assert result["retry_exhausted"] is True
    assert "analysis_complete" not in result
    assert "terminal_execution_error" not in result


ATTEMPT_ONLY_ERRORS = [
    lambda: TableAccessError("Table access denied: PAYROLL is not enabled for this agent."),
    lambda: ConnectionBusyError("warehouse", 2, 3.0, running=2),
    lambda: QueryKilledError("cancelled"),
    lambda: QueryRunStoppedError(),
    lambda: SandboxUnavailableError("Landlock is not available"),
    lambda: SandboxModeRefused("in-process execution is refused here"),
    lambda: BowInfrastructureError("the service did not answer"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("make_error", ATTEMPT_ONLY_ERRORS, ids=lambda make: type(make()).__name__)
async def test_an_error_that_ends_one_code_attempt_reaches_the_planner_as_an_error_observation(make_error):
    error = make_error()
    assert error.terminal_execution_error is True  # terminal for the code attempt, as before
    tool = _FailingTool(error)
    result, events = await _run(tool)

    # Not retried: the tool ran once, although the policy allows 3 attempts.
    assert tool.calls == 1
    assert [e["type"] for e in events].count("tool.start") == 1
    assert [e["type"] for e in events].count("tool.error") == 1
    assert result["error"]["attempts"] == 1
    # The run goes on: no final answer is forced, the planner gets the error.
    assert "analysis_complete" not in result
    assert "final_answer" not in result
    assert "terminal_execution_error" not in result
    assert result["success"] is False
    assert result["error"]["type"] == "runtime_error"
    assert result["error"]["message"] == str(error)


@pytest.mark.asyncio
async def test_an_error_merely_marked_terminal_does_not_end_the_run():
    class MarkedTerminal(RuntimeError):
        terminal_execution_error = True

    tool = _FailingTool(MarkedTerminal("refused"))
    result, _events = await _run(tool)
    assert tool.calls == 1
    assert "analysis_complete" not in result and "final_answer" not in result


class _FailsOnceTool:
    """Its first call raises; a second call would succeed."""

    name = "query_tool"
    spec = None
    metadata = None
    input_model = None
    output_model = None

    def __init__(self, first_error: Exception):
        self.first_error = first_error
        self.calls = 0

    async def run_stream(self, tool_input, runtime_ctx) -> AsyncIterator[dict]:
        self.calls += 1
        yield {"type": "tool.progress", "payload": {"stage": "working"}}
        if self.calls == 1:
            raise self.first_error
        yield {
            "type": "tool.end",
            "payload": {"observation": {"summary": "3 rows"}, "output": {"success": True, "rows": 3}},
        }


@pytest.mark.asyncio
async def test_a_query_an_admin_cancelled_is_not_sent_again_by_a_tool_retry():
    tool = _FailsOnceTool(QueryKilledError("cancelled"))
    result, _events = await _run(tool)

    # The second call would have succeeded and replaced the cancellation.
    assert tool.calls == 1
    assert "output" not in result
    assert result["success"] is False
    assert result["error"]["message"].startswith("Query cancelled by a connection admin.")
    assert "analysis_complete" not in result and "final_answer" not in result


@pytest.mark.asyncio
async def test_an_ordinary_failure_that_then_succeeds_returns_the_success():
    tool = _FailsOnceTool(RuntimeError("temporary"))
    result, _events = await _run(tool)

    assert tool.calls == 2
    assert result["output"] == {"success": True, "rows": 3}
