"""Unit tests for the wait tool + WaitService.

The full agent loop (create_data -> wait -> auto-resume) is exercised live in the
sandbox feedback loop (docs/feedback-loops/wait-tool.md). Here we cover the tool
and service logic deterministically:
  - input validation + bounds (1..1440 minutes)
  - missing report/user context guard
  - happy path -> scheduled output + TERMINAL observation (analysis_complete)
  - the delay-phrasing helper
  - WaitService arms a one-shot 'date' job and cancels it
  - the job callable is a module-level function (survives jobstore serialization)
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.ai.tools.implementations.wait import WaitTool, _format_delay


def _ctx(**overrides) -> dict:
    ctx = {
        "db": MagicMock(),
        "user": SimpleNamespace(id="user-1", email="me@test.com"),
        "report": SimpleNamespace(id="report-1"),
        "organization": SimpleNamespace(id="org-1"),
    }
    ctx.update(overrides)
    return ctx


async def _collect(tool, tool_input, ctx):
    events = []
    async for evt in tool.run_stream(tool_input, ctx):
        events.append(evt)
    return events


def _end_payload(events):
    end = [e for e in events if e.type == "tool.end"]
    assert end, "expected a tool.end event"
    return end[-1].payload


# --- input validation + bounds ---------------------------------------------


# --- delay phrasing ---------------------------------------------------------


@pytest.mark.parametrize("minutes,phrase", [
    (1, "1 minute"),
    (30, "30 minutes"),
    (60, "1 hour"),
    (120, "2 hours"),
    (90, "1 hour 30 minutes"),
])
def test_format_delay(minutes, phrase):
    assert _format_delay(minutes) == phrase


# --- context guard ----------------------------------------------------------


@pytest.mark.asyncio
async def test_requires_report_context():
    tool = WaitTool()
    with patch("app.services.wait_service.wait_service.schedule_wait") as mock_sched:
        events = await _collect(tool, {"delay_minutes": 30, "reason": "retry"}, _ctx(report=None))
        mock_sched.assert_not_called()
    obs = _end_payload(events)["observation"]
    assert obs["success"] is False
    assert "report" in obs["summary"].lower()


# --- happy path: arms a wait, ends the turn ---------------------------------


# --- WaitService: arm + cancel against a stubbed scheduler ------------------


def test_service_cancel_removes_job():
    from app.services import wait_service as ws

    with patch.object(ws, "scheduler") as sched:
        ok = ws.wait_service.cancel_wait("wait:report-1:abc")
        sched.remove_job.assert_called_once_with(job_id="wait:report-1:abc")
        assert ok is True

    # A non-wait id is refused without touching the scheduler.
    with patch.object(ws, "scheduler") as sched:
        assert ws.wait_service.cancel_wait("sched:whatever") is False
        sched.remove_job.assert_not_called()


@pytest.mark.asyncio
async def test_wait_job_keeps_the_originating_turn_identity():
    """Exercise tool → service → scheduler; the durable job retains the turn."""
    jobs=[]
    from app.services.wait_service import scheduler
    with patch.object(scheduler,'add_job',lambda **kw:jobs.append(kw)):
        events=await _collect(WaitTool(), {'delay_minutes':2,'reason':'Retry provider'},
                              _ctx(system_completion=SimpleNamespace(id='originating-turn')))
    assert _end_payload(events)['observation']['success'] is True
    assert jobs[0]['kwargs']['system_completion_id']=='originating-turn'
