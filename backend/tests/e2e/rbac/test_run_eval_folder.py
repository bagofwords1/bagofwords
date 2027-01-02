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

    return {"org": org, "user_id": admin["user_id"], "token": admin["token"], "api": api, "chat": chat,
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
    assert (out["finished"], out["passed"], out["unchecked"]) == (2, 0, 2), out  # the cases have no rules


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


def test_a_folder_case_keeps_what_an_edit_does_not_mention(world):
    a = world["a"]
    base = f"folders/{a['id']}/knowledge/evals/{a['suite']}/cases"
    prompt = {"content": "Question 0", "mode": "deep"}
    world["api"]("PATCH", f"{base}/{a['cases'][0]}", prompt_json=prompt)

    world["api"]("PATCH", f"{base}/{a['cases'][0]}", name="Renamed")

    [case] = [c for c in world["api"]("GET", base) if c["id"] == a["cases"][0]]
    assert case["name"] == "Renamed"
    assert case["prompt_json"] == {**case["prompt_json"], **prompt}


def test_a_running_eval_is_recorded_on_its_tool_call(world, monkeypatch):
    """A reloaded conversation finds the run through its tool call, so the call
    has to name the run while it still waits for it."""
    from app.ai.tools.implementations.run_eval import RunEvalTool
    from app.dependencies import async_session_maker
    from app.models.agent_execution import AgentExecution
    from app.models.completion import Completion
    from app.models.organization import Organization
    from app.models.report import Report
    from app.models.tool_execution import ToolExecution
    from app.models.user import User
    from app.services.test_run_service import TestRunService

    async def _never(self, *args):
        return None

    monkeypatch.setattr(TestRunService, "_execute_run_headless", _never)
    a, report_id = world["a"], world["chat"](world["a"]["id"])

    async def reload_while_it_waits():
        async with async_session_maker() as db:
            turn = Completion(prompt={"content": "run them"}, completion={"content": ""}, role="user", report_id=report_id)
            db.add(turn)
            await db.flush()
            execution = AgentExecution(completion_id=turn.id, report_id=report_id, organization_id=world["org"])
            db.add(execution)
            await db.flush()
            call = ToolExecution(agent_execution_id=execution.id, tool_name="run_eval", arguments_json={}, status="running")
            db.add(call)
            await db.commit()
            call_id = call.id
            stream = RunEvalTool().run_stream({"case_ids": a["cases"], "wait_s": 60}, {
                "db": db, "tool_call_id": call_id, "user": await db.get(User, world["user_id"]),
                "organization": await db.get(Organization, world["org"]), "report": await db.get(Report, report_id)})
            async for event in stream:
                if (event.payload or {}).get("run_id"):
                    break
            await stream.aclose()
            async with async_session_maker() as other:
                return event.payload["run_id"], (await other.get(ToolExecution, call_id)).result_json

    run_id, saved = _run(reload_while_it_waits())
    assert saved["run_id"] == run_id and saved["status"] == "in_progress"
    assert saved["total"] == 2


def test_a_parent_folders_conversation_runs_the_evals_of_a_folder_inside_it(world):
    a, b = world["a"], world["b"]
    world["api"]("PUT", f"folders/items/folder/{b['id']}/placement", parent_id=a["id"])
    out, results, _ = _run(_run_eval(world, {"suite_id": b["suite"]}, world["chat"](a["id"])))
    assert out["success"], out
    assert {(status, folder) for status, _, folder, _ in results} == {("pass", b["id"])}
    assert "Support suite" in out["message"]


def _tool(world, tool, tool_input, report_id):
    from app.dependencies import async_session_maker
    from app.models.organization import Organization
    from app.models.report import Report
    from app.models.user import User

    async def call():
        async with async_session_maker() as db:
            ctx = {"db": db, "user": await db.get(User, world["user_id"]),
                   "organization": await db.get(Organization, world["org"]), "report": await db.get(Report, report_id)}
            return [e async for e in tool.run_stream(tool_input, ctx)][-1].payload["output"]["items"]

    return {item["name"] for item in _run(call())}


def test_narrowing_suites_to_an_agent_keeps_the_conversations_folder_suites(world):
    from app.ai.tools.implementations.list_eval_suites import ListEvalSuitesTool

    a = world["a"]
    tool_input = {"data_source_id": a["agent"]}
    assert "Marketing suite" in _tool(world, ListEvalSuitesTool(), tool_input, world["chat"](a["id"]))
    assert "Marketing suite" not in _tool(world, ListEvalSuitesTool(), tool_input, world["chat"]())


def test_search_finds_the_evals_of_folders_inside_the_conversations_folder(world):
    from app.ai.tools.implementations.search_evals import SearchEvalsTool

    a, b = world["a"], world["b"]
    chat = world["chat"](a["id"])
    assert _tool(world, SearchEvalsTool(), {"suite_id": b["suite"]}, chat) == set()
    world["api"]("PUT", f"folders/items/folder/{b['id']}/placement", parent_id=a["id"])
    assert _tool(world, SearchEvalsTool(), {"suite_id": b["suite"]}, chat) == {"Support 0", "Support 1"}


def test_an_imported_suite_shows_its_evals_next_to_a_folders_instruction(world, import_suite_yaml):
    a, api = world["a"], world["api"]
    imported = import_suite_yaml("""
name: Imported
cases:
  - name: From a file
    prompt: {content: q}
    expectations: {spec_version: 1, rules: []}
  - name: With its own setup
    prompt: {content: q}
    expectations: {spec_version: 1, rules: []}
    fixtures: {instructions: [{text: Only for the eval}]}
""", user_token=world["token"], org_id=world["org"])
    assert imported.status_code == 200, imported.text
    api("PUT", f"folders/{a['id']}/knowledge/evals/{imported.json()['suite_id']}")
    rule = api("POST", f"folders/{a['id']}/knowledge/instructions", title="Rule", text="Be brief")["id"]

    [group] = api("GET", f"instructions/{rule}/resolved-evals")["groups"]

    shown = {s["name"]: [c["name"] for c in s["cases"]] for s in group["suites"]}
    # A case with fixtures can't run in a folder.
    assert shown == {"Imported": ["From a file"], "Marketing suite": ["Marketing 0", "Marketing 1"]}
