"""Delegation inside eval runs.

An eval report carries its targets (``Report.eval_target_ids``) and every run
on it re-checks them. A delegated child is narrower than the eval on purpose,
so the check applies to the eval's scope, never to the child's share of it.

The real eval API, folder placement, run stream, launcher and agent loop run;
only the LLM boundary is scripted (see test_sub_agents.py).

Run: cd backend && uv run pytest tests/e2e/rbac/test_eval_sub_agents.py -q --db=sqlite
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.dependencies import async_session_maker
from tests.e2e.test_sub_agents import _env, _sub_agents, live_client, scripted_llm  # noqa: F401
from tests.fixtures.aio import run as _run


@pytest.fixture
def eval_env(
    live_client, create_user, login_user, whoami, create_report, create_llm_provider_and_models,  # noqa: F811
    sqlite_data_source, monkeypatch, scripted_llm,  # noqa: F811
):
    """A folder with one agent in it and one in a subfolder, plus a runner that
    executes one eval whose parent turn delegates a single stage."""
    from app.ai.llm.llm import LLM
    from app.services import test_run_service

    # A stuck child must fail the test, not hold it for the 15 minute ceiling.
    monkeypatch.setattr(test_run_service, "CASE_WATCH_TIMEOUT_S", 40)
    scripted_llm(hypotheses=[(f"Stage {uuid.uuid4().hex[:6]}", "summarize orders")])
    _report, headers, org_id, token = _env(
        create_user, login_user, whoami, create_report, create_llm_provider_and_models, monkeypatch)

    def api(method, path, **body):
        r = live_client.request(method, f"/api/{path}", json=body, headers=headers)
        assert r.is_success, r.text
        return r.json()

    folder = api("POST", "folders", name=f"Sales {uuid.uuid4().hex[:6]}")["id"]
    sub = api("POST", "folders", name="Refunds", parent_id=folder)["id"]
    agents = {}
    for name, home in (("orders", folder), ("refunds", sub)):
        agents[name] = sqlite_data_source(name=f"{name}-{uuid.uuid4().hex[:6]}", user_token=token, org_id=org_id)["id"]
        api("PUT", f"folders/items/agent/{agents[name]}/placement", parent_id=home)

    def run_eval(scope, *, pinned=False):
        """Run the eval; the parent delegates with ``scope``. Returns the child."""
        inner = LLM.inference_stream_v2

        async def scoped(self, **kw):
            async for event in inner(self, **kw):
                if getattr(event, "name", None) == "delegate" and hasattr(event, "input"):
                    event.input.update(scope)
                yield event

        monkeypatch.setattr(LLM, "inference_stream_v2", scoped)
        suite = api("POST", "tests/suites", name=f"Sales suite {uuid.uuid4().hex[:6]}")["id"]
        api("POST", f"tests/suites/{suite}/cases", name="Summarize sales",
            prompt_json={"content": "Summarize last month"}, expectations_json={"rules": []},
            data_source_ids_json=sorted(agents.values()) if pinned else [])
        base = f"folders/{folder}/knowledge/evals/{suite}"
        api("PUT", base)
        run_id = api("POST", f"{base}/runs")["id"]
        streamed = live_client.post(f"/api/tests/runs/{run_id}/stream", headers=headers)
        assert streamed.is_success, streamed.text
        result = live_client.get(f"/api/tests/runs/{run_id}/results", headers=headers).json()[0]
        waves = _sub_agents(live_client, result["report_id"], headers)["waves"]
        assert waves, (result, "the parent never delegated")
        return waves[-1]["sub_agents"][0], result

    return {"agents": agents, "folder": folder, "sub": sub, "run_eval": run_eval}


async def _child_error(report_id):
    from app.models.completion import Completion
    async with async_session_maker() as db:
        return [c.completion for c in (await db.execute(select(Completion).where(
            Completion.report_id == report_id, Completion.trigger_source == "sub_agent",
            Completion.role == "system"))).scalars()]


def _record_child_agents(monkeypatch):
    """The agents each background run was really prepared with, in start order."""
    from app.services import completion_service
    real, seen = completion_service.prepare_run_agents, []

    async def recording(*args, **kwargs):
        run_agents, clients = await real(*args, **kwargs)
        seen.append({str(a.id) for a in run_agents})
        return run_agents, clients

    monkeypatch.setattr(completion_service, "prepare_run_agents", recording)
    return seen


@pytest.mark.e2e
@pytest.mark.parametrize("pinned", [False, True], ids=["folder_roster", "pinned_targets"])
@pytest.mark.parametrize("scope", ["agent", "agent_in_subfolder", "subfolder", "whole"])
def test_eval_child_runs_with_the_scope_it_was_given(eval_env, scope, pinned, monkeypatch):
    agents = eval_env["agents"]
    asked, expected = {
        "agent": ({"agent_ids": [agents["orders"]]}, {agents["orders"]}),
        "agent_in_subfolder": ({"agent_ids": [agents["refunds"]]}, {agents["refunds"]}),
        "subfolder": ({"folders": [eval_env["sub"]]}, {agents["refunds"]}),
        "whole": ({}, set(agents.values())),
    }[scope]
    ran_with = _record_child_agents(monkeypatch)
    child, result = eval_env["run_eval"](asked, pinned=pinned)
    assert (child["status"], child["exit_reason"]) == ("finished", "finish_call"), (
        child, _run(_child_error(result["report_id"])))
    assert child["child_execution_id"]
    # The child, then the parent's fan-in turn, which keeps the whole eval.
    assert ran_with == [expected, set(agents.values())]


@pytest.mark.e2e
def test_eval_child_is_refused_at_once_when_a_target_left_the_eval(eval_env, monkeypatch):
    """The scope check still holds for a child, and its refusal is reported
    instead of leaving the child "running" until the wave's deadline."""
    from app.models.data_source import DataSource
    from app.services.completion_service import CompletionService

    agents = eval_env["agents"]
    real_create = CompletionService.create_completion

    async def move_target_then_create(self, *args, **kwargs):
        if kwargs.get("trigger_source") == "sub_agent":
            async with async_session_maker() as db:
                (await db.get(DataSource, agents["refunds"])).folder_id = None
                await db.commit()
        return await real_create(self, *args, **kwargs)

    monkeypatch.setattr(CompletionService, "create_completion", move_target_then_create)
    child, _result = eval_env["run_eval"]({"agent_ids": [agents["orders"]]})
    assert (child["status"], child["exit_reason"]) == ("failed", "error"), child
    assert "Folder eval scope changed" in child["summary"]
