"""run_eval from a conversation executes evals that belong to a folder.

They used to be refused with "Select a folder to run this suite" whatever folder
the conversation had selected. Only the LLM is faked: the tool, the run, the
agent loop and the evaluator are real.
"""
import asyncio

import pytest

from tests.e2e.test_smart_instructions_planner_prompt import llm  # noqa: F401 (shared planner fixture)
from tests.fixtures.aio import run as _run

pytestmark = pytest.mark.e2e


async def _run_eval(world, tool_input, report_id, wait_terminal=True):
    """(tool output, [(status, failure_reason, folder_id, targets)], run)"""
    from sqlalchemy import select
    from app.ai.tools.implementations.run_eval import RunEvalTool
    from app.dependencies import async_session_maker
    from app.models.eval import TestResult, TestRun
    from app.models.organization import Organization
    from app.models.report import Report
    from app.models.user import User

    async with async_session_maker() as db:
        ctx = {
            "db": db,
            "user": await db.get(User, world["user_id"]),
            "organization": await db.get(Organization, world["org"]),
            "report": await db.get(Report, report_id),
        }
        events = [e async for e in RunEvalTool().run_stream(tool_input, ctx)]
    assert events[-1].type == "tool.end", events[-1].payload
    out = events[-1].payload["output"]
    if not out["run_id"]:
        return out, [], None
    for _ in range(120):
        async with async_session_maker() as db:
            run = await db.get(TestRun, out["run_id"])
            rows = (await db.scalars(select(TestResult).where(TestResult.run_id == out["run_id"]))).all()
            if run.status != "in_progress" or not wait_terminal:
                return out, [(r.status, r.failure_reason, r.folder_id, r.data_source_ids_json) for r in rows], run
        await asyncio.sleep(0.5)
    raise AssertionError(f"run never finished: {[(r.status, r.failure_reason) for r in rows]}")


@pytest.fixture
def world(test_client, bootstrap_admin, sqlite_data_source, create_llm_provider_and_models, llm, monkeypatch):  # noqa: F811
    from app.services.test_run_service import TestRunService

    monkeypatch.setenv("OPENAI_API_KEY_TEST", "local-test-double")
    # The wake turn belongs to the scheduler; here only that it is owed matters.
    monkeypatch.setattr(TestRunService, "_schedule_eval_wake", lambda self, run_id: None)
    admin = bootstrap_admin("admin")
    org = admin["org_id"]
    create_llm_provider_and_models(user_token=admin["token"], org_id=org)

    def api(method, path, **data):
        r = test_client.request(method, "/api/" + path, json=data, headers={
            "Authorization": "Bearer " + admin["token"], "X-Organization-Id": org})
        assert r.is_success, r.text
        return r.json()

    def folder(name):
        fid = api("POST", "folders", name=name)["id"]
        agent = sqlite_data_source(name=f"{name} agent", user_token=admin["token"], org_id=org)["id"]
        api("PUT", f"folders/items/agent/{agent}/placement", parent_id=fid)
        base = f"folders/{fid}/knowledge/evals"
        suite = api("POST", base, name=f"{name} suite")["id"]
        cases = [api("POST", f"{base}/{suite}/cases", name=f"{name} {i}", prompt_json={"content": f"Question {i}"},
                     expectations_json={"rules": []})["id"] for i in range(2)]
        return {"id": fid, "agent": agent, "suite": suite, "cases": cases}

    def chat(folder_id=None):
        return api("POST", "reports", title="Evals", mode="training", agent_folder_id=folder_id)["id"]

    return {"org": org, "user_id": admin["user_id"], "api": api, "chat": chat,
            "a": folder("Marketing"), "b": folder("Support")}


@pytest.mark.parametrize("selected", [True, False], ids=["folder-selected", "no-folder-selected"])
@pytest.mark.parametrize("target", ["cases", "suite"])
def test_folder_evals_run_from_a_conversation(world, selected, target):
    a = world["a"]
    report = world["chat"](a["id"] if selected else None)
    tool_input = {"case_ids": a["cases"]} if target == "cases" else {"suite_id": a["suite"]}
    out, results, run = _run(_run_eval(world, tool_input, report))
    assert out["success"] and out["detached"], out
    assert results == [("pass", None, a["id"], [a["agent"]])] * 2
    assert run.status == "success"
    assert run.origin_report_id == report and run.wake_on_finish


def test_waiting_for_the_run_returns_its_results(world):
    a = world["a"]
    out, _, _ = _run(_run_eval(world, {"case_ids": a["cases"], "wait_s": 60}, world["chat"](a["id"])))
    assert out["success"] and not out["detached"], out
    assert out["passed"] == 2, out


def test_an_identical_running_folder_run_is_reused(world, monkeypatch):
    from app.services.test_run_service import TestRunService

    async def _never(self, *args):
        return None

    monkeypatch.setattr(TestRunService, "_execute_run_headless", _never)
    a, report = world["a"], world["chat"](world["a"]["id"])

    async def _twice():
        first = await _run_eval(world, {"case_ids": a["cases"]}, report, wait_terminal=False)
        return first, await _run_eval(world, {"case_ids": a["cases"]}, report, wait_terminal=False)

    (first, _, _), (second, _, _) = _run(_twice())
    assert second["run_id"] == first["run_id"] and second["deduped"]


def test_refusals_say_what_to_do(world):
    a, b = world["a"], world["b"]

    def refused(case_ids, folder_id):
        out, _, _ = _run(_run_eval(world, {"case_ids": case_ids}, world["chat"](folder_id)))
        assert not out["success"] and out["rejected_reason"] == "run_not_started", out
        return out["message"]

    assert "not in this conversation's folder" in refused(b["cases"], a["id"])
    assert "different folders" in refused(a["cases"] + b["cases"], None)
    world["api"]("PATCH", f"tests/cases/{a['cases'][0]}/status", status="draft")
    message = refused(a["cases"], a["id"])
    assert "Promote these first: Marketing 0" in message


def test_a_run_that_cannot_start_fails_at_once(world, monkeypatch):
    from app.services.test_run_service import TestRunService

    async def _broken(self, *args):
        raise RuntimeError("boom")

    monkeypatch.setattr(TestRunService, "stream_run", _broken)
    a = world["a"]
    _, results, run = _run(_run_eval(world, {"case_ids": a["cases"]}, world["chat"](a["id"])))
    assert run.status == "error"
    assert {(r[0], r[1]) for r in results} == {("error", "Could not start the agent: boom")}
