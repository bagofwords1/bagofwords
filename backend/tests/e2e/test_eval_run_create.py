"""Starting an eval run returns the created run, build included.

Every run is stamped with the org's main build. Serializing that run used to
lazy-load its `build` relationship outside the async context, so the endpoints
answered 500 even though the run had been committed — the UI showed "failed"
and a retry started a second run.
"""
import asyncio
import json
import subprocess
import sys

import pytest
from fastapi import HTTPException


def _configure_default_model(test_client, headers):
    # Starting a run stubs a report that needs a default model. Nothing here
    # calls the model — execution starts only when a client streams the run —
    # so a registered provider with a placeholder endpoint is enough.
    provider = test_client.post("/api/llm/providers", json={
        "name": "Placeholder", "provider_type": "custom",
        "credentials": {"base_url": "http://127.0.0.1:9/v1", "api_key": "sk-placeholder"},
        "models": [{"model_id": "placeholder-model", "name": "Placeholder", "is_custom": True, "is_enabled": True}],
    }, headers=headers)
    assert provider.status_code == 200, provider.text
    models = test_client.get("/api/llm/models", headers=headers).json()
    model = next(m for m in models if m.get("model_id") == "placeholder-model")
    assert test_client.post(f"/api/llm/models/{model['id']}/set_default", headers=headers).status_code == 200


@pytest.fixture
def org_with_main_build(test_client, create_user, login_user, whoami, create_global_instruction, get_main_build,
                        create_test_suite, create_test_case):
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    # A published instruction is what gives the org a main build.
    create_global_instruction(text="Answer in one sentence", user_token=token, org_id=org_id, status="published")
    build = get_main_build(user_token=token, org_id=org_id)
    assert build is not None
    suite = create_test_suite(name="Run creation", user_token=token, org_id=org_id)
    case = create_test_case(suite_id=suite["id"], name="Any case", user_token=token, org_id=org_id)
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    _configure_default_model(test_client, headers)
    return {"headers": headers, "build": build, "suite": suite, "case": case}


def _assert_run_on_build(response, build):
    assert response.status_code == 200, response.text
    run = response.json()
    assert run["id"]
    assert run["build_id"] == build["id"]
    assert run["build_number"] == build["build_number"]


@pytest.mark.e2e
@pytest.mark.parametrize("pin_build", [False, True], ids=["main-build-resolved", "build-pinned"])
def test_starting_a_run_for_cases_returns_the_run(test_client, org_with_main_build, pin_build):
    ctx = org_with_main_build
    body = {"case_ids": [ctx["case"]["id"]], "trigger_reason": "manual"}
    if pin_build:
        body["build_id"] = ctx["build"]["id"]
    response = test_client.post("/api/tests/runs", json=body, headers=ctx["headers"])
    _assert_run_on_build(response, ctx["build"])


@pytest.mark.e2e
def test_starting_a_suite_run_returns_the_run(test_client, org_with_main_build):
    ctx = org_with_main_build
    response = test_client.post(f"/api/tests/suites/{ctx['suite']['id']}/runs", headers=ctx["headers"])
    _assert_run_on_build(response, ctx["build"])


@pytest.mark.e2e
def test_a_started_run_is_listed_once(test_client, org_with_main_build):
    ctx = org_with_main_build
    response = test_client.post(
        "/api/tests/runs", json={"case_ids": [ctx["case"]["id"]], "trigger_reason": "manual"}, headers=ctx["headers"]
    )
    _assert_run_on_build(response, ctx["build"])
    runs = test_client.get(f"/api/tests/runs?suite_id={ctx['suite']['id']}", headers=ctx["headers"]).json()
    assert [r["id"] for r in runs] == [response.json()["id"]]


@pytest.mark.e2e
def test_a_suite_of_only_drafts_says_its_cases_are_drafts(test_client, org_with_main_build, create_test_case):
    # Suite runs take active cases only. A folder holding nothing but drafts
    # used to answer "No test cases found", which read as a bug next to a
    # folder visibly listing them; the error now names the drafts.
    ctx = org_with_main_build
    suite_id = ctx["suite"]["id"]
    token = ctx["headers"]["Authorization"].removeprefix("Bearer ")
    org_id = ctx["headers"]["X-Organization-Id"]
    second = create_test_case(suite_id=suite_id, name="Another case", user_token=token, org_id=org_id)
    for case_id in (ctx["case"]["id"], second["id"]):
        res = test_client.patch(f"/api/tests/cases/{case_id}/status", json={"status": "draft"}, headers=ctx["headers"])
        assert res.status_code == 200, res.text

    response = test_client.post(f"/api/tests/suites/{suite_id}/runs", headers=ctx["headers"])

    assert response.status_code == 400, response.text
    body = response.json()
    assert body["error_code"] == "test_suite.no_active_cases"
    assert body["params"] == {"drafts": 2}


@pytest.mark.e2e
def test_a_streamed_run_keeps_its_routing_context(test_client, org_with_main_build, monkeypatch):
    """Without it the agent stays on the routed starting model and cannot escalate."""
    from app.services import test_run_service
    from app.services.completion_service import CompletionService

    ctx = org_with_main_build
    routing = {"routed": True, "baseline_model_id": "baseline", "specialist_only": True}
    resolve = CompletionService._resolve_completion_models

    async def routed(self, *args, **kwargs):
        model, small, _ = await resolve(self, *args, **kwargs)
        return model, small, routing

    received = []

    class Agent:
        def __init__(self, **kwargs):
            received.append(kwargs.get("routing_meta"))
            raise RuntimeError("The model is never called here")

    monkeypatch.setattr(CompletionService, "_resolve_completion_models", routed)
    monkeypatch.setattr(test_run_service, "AgentV2", Agent)
    run = test_client.post("/api/tests/runs", json={"case_ids": [ctx["case"]["id"]]}, headers=ctx["headers"]).json()
    response = test_client.post(f"/api/tests/runs/{run['id']}/stream", headers=ctx["headers"])
    assert response.status_code == 200, response.text
    assert received == [routing]


def _start(test_client, ctx, *case_ids):
    return test_client.post(
        "/api/tests/runs/batch", json={"case_ids": list(case_ids), "trigger_reason": "manual"}, headers=ctx["headers"])


def _runs(test_client, ctx):
    return test_client.get("/api/tests/runs", headers=ctx["headers"]).json()


def _add_case(test_client, ctx, name, *, rules=(), content="q", **prompt):
    r = test_client.post(f"/api/tests/suites/{ctx['suite']['id']}/cases", json={
        "name": name, "prompt_json": {"content": content, **prompt},
        "expectations_json": {"spec_version": 1, "rules": list(rules)},
    }, headers=ctx["headers"])
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _run_to_the_end(test_client, ctx, *case_ids):
    """The settled run and its results by case id. Streams the run: that keeps
    one request open while the cases execute, and test_client cancels anything
    a finished request left running."""
    run = test_client.post("/api/tests/runs", json={"case_ids": list(case_ids), "trigger_reason": "manual"},
                           headers=ctx["headers"])
    assert run.status_code == 200, run.text
    url = f"/api/tests/runs/{run.json()['id']}"
    with test_client.stream("POST", f"{url}/stream", headers={**ctx["headers"], "Accept": "text/event-stream"}) as resp:
        assert resp.status_code == 200
        for _ in resp.iter_lines():
            pass
    results = test_client.get(f"{url}/results", headers=ctx["headers"]).json()
    return test_client.get(url, headers=ctx["headers"]).json(), {r["case_id"]: r for r in results}


@pytest.fixture
def agent_turns(monkeypatch):
    """Fakes the LLM provider. A question containing FAIL is refused by it;
    a judge asked about BROKEN is refused, one asked about NO says no."""
    from app.ai.llm.llm import LLM
    from app.ai.llm.types import MessageStopEvent, TextDeltaEvent

    async def turn(self, *, messages, **kwargs):
        if "FAIL" in str(messages):
            raise RuntimeError("Error code: 401 - invalid api key")
        yield TextDeltaEvent(text="Forty-two.")
        yield MessageStopEvent(stop_reason="end_turn", raw_stop_reason="end_turn")

    async def text(self, prompt, **kwargs):
        yield "ok"

    def judge(self, prompt, *args, **kwargs):
        if "BROKEN" in str(prompt):
            raise RuntimeError("Error code: 402 - out of credit")
        return json.dumps({"passed": "NO" not in str(prompt), "reasoning": "because"})

    monkeypatch.setattr(LLM, "inference_stream_v2", turn)
    monkeypatch.setattr(LLM, "inference_stream", text)
    monkeypatch.setattr(LLM, "inference", judge)


@pytest.mark.e2e
def test_a_refused_run_leaves_nothing_in_progress(test_client, org_with_main_build):
    # Leftover rows used to count against the org's concurrent-run limit, so a
    # few refused requests blocked every later run.
    ctx = org_with_main_build
    provider = test_client.post("/api/llm/providers", json={
        "name": "Retired", "provider_type": "custom",
        "credentials": {"base_url": "http://127.0.0.1:9/v1", "api_key": "sk-placeholder"},
        "models": [{"model_id": "retired-model", "name": "Retired", "is_custom": True, "is_enabled": True}],
    }, headers=ctx["headers"]).json()
    model = next(m for m in test_client.get("/api/llm/models", headers=ctx["headers"]).json()
                 if m["provider_id"] == provider["id"])
    stale = _add_case(test_client, ctx, "Pinned to a retired model", model_id=model["id"])
    assert test_client.delete(f"/api/llm/providers/{provider['id']}", headers=ctx["headers"]).status_code == 200

    refused = _start(test_client, ctx, ctx["case"]["id"], stale)

    assert refused.status_code == 400, refused.text
    assert _runs(test_client, ctx) == []


@pytest.mark.e2e
def test_a_run_whose_start_fails_halfway_ends_as_an_error(test_client, org_with_main_build, agent_turns, monkeypatch):
    from app.services.completion_service import CompletionService

    ctx = org_with_main_build
    second = _add_case(test_client, ctx, "Second")
    create, first_agent = CompletionService.create_completion, set()

    async def fails_on_the_second(self, *args, **kwargs):
        if first_agent:
            # Let it end here: test_client would cancel it in the middle of a query.
            await asyncio.wait(first_agent, timeout=30)
            raise HTTPException(status_code=409, detail="The agent went away")
        before = asyncio.all_tasks()
        created = await create(self, *args, **kwargs)
        first_agent.update(asyncio.all_tasks() - before)
        return created

    monkeypatch.setattr(CompletionService, "create_completion", fails_on_the_second)
    refused = _start(test_client, ctx, ctx["case"]["id"], second)

    assert refused.status_code == 409, refused.text
    [run] = _runs(test_client, ctx)
    assert run["status"] == "error" and run["finished_at"]
    results = test_client.get(f"/api/tests/runs/{run['id']}/results", headers=ctx["headers"]).json()
    assert [r["status"] for r in results] == ["error"]


@pytest.mark.e2e
def test_a_provider_failure_is_an_error_and_never_a_pass(test_client, org_with_main_build, agent_turns):
    # The failing case expects nothing, so there is no rule that could fail it.
    ctx = org_with_main_build
    failing = _add_case(test_client, ctx, "Refused", content="FAIL")

    run, results = _run_to_the_end(test_client, ctx, ctx["case"]["id"], failing)

    assert results[ctx["case"]["id"]]["status"] == "pass"
    assert results[failing]["status"] == "error"
    assert "invalid api key" in results[failing]["failure_reason"]
    assert run["status"] == "error"
    assert run["summary_json"] == {"total": 2, "passed": 0, "failed": 0, "errors": 1, "stopped": 0, "unchecked": 1}
    # The build that was tested must not read as verified either.
    builds = test_client.get("/api/builds", headers=ctx["headers"]).json()["items"]
    [build] = [b for b in builds if b["id"] == ctx["build"]["id"]]
    assert (build["test_status"], build["test_failed"], build["test_errors"]) == ("failed", 0, 1)


@pytest.mark.e2e
def test_a_judge_that_cannot_answer_is_an_error_not_a_failure(test_client, org_with_main_build, agent_turns):
    ctx = org_with_main_build
    broken = _add_case(test_client, ctx, "Judge down", rules=[{"type": "judge", "prompt": "BROKEN"}])
    rejected = _add_case(test_client, ctx, "Judge says no", rules=[{"type": "judge", "prompt": "NO"}])

    run, results = _run_to_the_end(test_client, ctx, broken, rejected)

    assert {broken: results[broken]["status"], rejected: results[rejected]["status"]} == {
        broken: "error", rejected: "fail"}
    assert "out of credit" in results[broken]["failure_reason"]
    assert run["summary_json"] == {"total": 2, "passed": 0, "failed": 1, "errors": 1, "stopped": 0, "unchecked": 0}


def _start_page_run(test_client, ctx, *case_ids, **body):
    """What the Run buttons call. Nothing executes: see _run_to_the_end."""
    return test_client.post("/api/tests/runs", json={"case_ids": list(case_ids), "trigger_reason": "manual", **body},
                            headers=ctx["headers"])


async def _backdate(run_id):
    """Backdate a run past the point where a process executing it would have
    reported in."""
    from datetime import datetime, timedelta

    from sqlalchemy import update

    from app.dependencies import async_session_maker
    from app.models.eval import TestRun

    async with async_session_maker() as db:
        long_ago = datetime.utcnow() - timedelta(days=1)
        await db.execute(update(TestRun).where(TestRun.id == run_id).values(
            started_at=long_ago, created_at=long_ago, updated_at=long_ago))
        await db.commit()


def _age(run_id):
    asyncio.run(_backdate(run_id))


@pytest.mark.e2e
def test_runs_left_by_a_stopped_server_are_closed(test_client, org_with_main_build):
    from app.services.test_run_service import sweep_stale_eval_runs

    ctx = org_with_main_build
    other = _add_case(test_client, ctx, "Other")
    old, fresh = (_start_page_run(test_client, ctx, c).json()["id"] for c in (ctx["case"]["id"], other))

    _age(old)
    asyncio.run(sweep_stale_eval_runs())

    status = {r["id"]: r["status"] for r in _runs(test_client, ctx)}
    assert status == {old: "error", fresh: "in_progress"}
    [result] = test_client.get(f"/api/tests/runs/{old}/results", headers=ctx["headers"]).json()
    assert result["status"] == "error" and result["failure_reason"]


@pytest.mark.e2e
def test_runs_nobody_executes_any_more_leave_room_for_new_ones(test_client, org_with_main_build):
    from app.services import test_run_service

    ctx = org_with_main_build
    cases = [_add_case(test_client, ctx, f"Case {i}") for i in range(test_run_service.DEFAULT_MAX_CONCURRENT_EVAL_RUNS + 1)]
    started = [_start(test_client, ctx, c) for c in cases]
    assert [r.status_code for r in started] == [200] * (len(cases) - 1) + [429]

    for run in started[:-1]:
        _age(run.json()["id"])

    assert _start(test_client, ctx, cases[-1]).status_code == 200


@pytest.mark.e2e
@pytest.mark.parametrize("start", ["cases", "suite", "batch"])
def test_every_way_to_start_a_run_keeps_to_the_run_limit(
        test_client, org_with_main_build, import_suite_yaml, get_test_cases, start):
    from app.services import test_run_service

    ctx = org_with_main_build
    org = {"user_token": ctx["headers"]["Authorization"].removeprefix("Bearer "), "org_id": ctx["headers"]["X-Organization-Id"]}
    running = [_start_page_run(test_client, ctx, _add_case(test_client, ctx, f"Case {i}")).json()
               for i in range(test_run_service.DEFAULT_MAX_CONCURRENT_EVAL_RUNS)]
    # Its fixture would publish an instruction: a refused run must not.
    imported = import_suite_yaml("""
name: Seeded
cases:
  - name: One more
    prompt: {content: q}
    expectations: {spec_version: 1, rules: []}
    fixtures: {instructions: [{text: Only for the eval}]}
""", **org)
    assert imported.status_code == 200, imported.text
    [extra] = get_test_cases(imported.json()["suite_id"], **org)

    if start == "suite":
        refused = test_client.post(f"/api/tests/suites/{extra['suite_id']}/runs", headers=ctx["headers"])
    else:
        refused = (_start if start == "batch" else _start_page_run)(test_client, ctx, extra["id"])

    assert refused.status_code == 429, refused.text
    assert {r["id"] for r in _runs(test_client, ctx)} == {r["id"] for r in running}
    assert "Only for the eval" not in test_client.get("/api/instructions", headers=ctx["headers"]).text
    # The same cases again is not one more run.
    case_id = test_client.get(f"/api/tests/runs/{running[0]['id']}/results", headers=ctx["headers"]).json()[0]["case_id"]
    again = _start_page_run(test_client, ctx, case_id)
    assert (again.status_code, again.json()["id"]) == (200, running[0]["id"])


@pytest.mark.e2e
def test_runs_asked_for_at_the_same_moment_keep_to_the_limit_and_do_not_repeat(test_client, org_with_main_build):
    from app.dependencies import async_session_maker
    from app.models.organization import Organization
    from app.models.user import User
    from app.services.test_run_service import DEFAULT_MAX_CONCURRENT_EVAL_RUNS, TestRunService

    ctx = org_with_main_build
    me = test_client.get("/api/users/whoami", headers=ctx["headers"]).json()["id"]
    cases = [_add_case(test_client, ctx, f"Case {i}") for i in range(DEFAULT_MAX_CONCURRENT_EVAL_RUNS + 1)]

    async def start(case_id):
        async with async_session_maker() as db:
            org = await db.get(Organization, ctx["headers"]["X-Organization-Id"])
            try:
                return (await TestRunService().create_run(db, org, await db.get(User, me), case_ids=[case_id])).id
            except HTTPException as e:
                return e.status_code

    async def at_once(ids):
        return await asyncio.gather(*(start(c) for c in ids))

    double_click = asyncio.run(at_once([cases[0]] * 2))
    others = asyncio.run(at_once(cases[1:]))

    assert len(set(double_click)) == 1
    assert others.count(429) == 1
    assert len(_runs(test_client, ctx)) == DEFAULT_MAX_CONCURRENT_EVAL_RUNS


# One worker of the server: starts the runs it is told to, all at once.
_WORKER = """
import asyncio, json, sys
from app.settings.config import settings
settings.TESTING = True
import main
from fastapi import HTTPException
from app.dependencies import async_session_maker
from app.models.organization import Organization
from app.models.user import User
from app.services.test_run_service import TestRunService

org_id, user_id = sys.argv[1:]

async def start(case_id):
    async with async_session_maker() as db:
        try:
            run = await TestRunService().create_run(
                db, await db.get(Organization, org_id), await db.get(User, user_id), case_ids=[case_id])
            return run.id
        except HTTPException as e:
            return e.status_code

async def all_of(case_ids):
    return await asyncio.gather(*map(start, case_ids))

print("READY", flush=True)
for line in sys.stdin:
    print("DONE " + json.dumps(asyncio.run(all_of(json.loads(line)))), flush=True)
"""


@pytest.mark.e2e
def test_several_server_processes_keep_to_the_limit_and_do_not_repeat_a_run(test_client, org_with_main_build):
    from app.services.test_run_service import DEFAULT_MAX_CONCURRENT_EVAL_RUNS

    ctx = org_with_main_build
    me = test_client.get("/api/users/whoami", headers=ctx["headers"]).json()["id"]
    cases = [_add_case(test_client, ctx, f"Case {i}") for i in range(DEFAULT_MAX_CONCURRENT_EVAL_RUNS + 2)]
    workers = [subprocess.Popen([sys.executable, "-c", _WORKER, ctx["headers"]["X-Organization-Id"], me],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) for _ in range(3)]

    def answer(worker, word):
        for line in worker.stdout:
            if line.startswith(word):
                return line.removeprefix(word)
        raise AssertionError("the worker ended")

    def at_once(*orders):
        for worker, order in zip(workers, orders):
            worker.stdin.write(json.dumps(order) + "\n")
            worker.stdin.flush()
        return [started for worker, _ in zip(workers, orders) for started in json.loads(answer(worker, "DONE "))]

    try:
        for worker in workers:
            answer(worker, "READY")
        same = at_once(*[[cases[0]]] * 3)
        others = at_once(cases[1:3], cases[3:5])
    finally:
        for worker in workers:
            worker.kill()
            worker.communicate()

    assert len(set(same)) == 1, same
    assert others.count(429) == 2, others
    assert len(_runs(test_client, ctx)) == DEFAULT_MAX_CONCURRENT_EVAL_RUNS


@pytest.mark.e2e
def test_a_case_that_cannot_start_does_not_hold_back_the_others(test_client, org_with_main_build, agent_turns, monkeypatch):
    from app.models.completion import Completion
    from app.services.completion_service import CompletionService
    from sqlalchemy import select

    ctx = org_with_main_build
    others = [_add_case(test_client, ctx, f"Case {i}") for i in range(2)]
    resolve, asked = CompletionService._resolve_completion_models, []

    async def fails_first(self, db, *args, **kwargs):
        asked.append(1)
        if len(asked) == 1:
            await db.execute(select(Completion))  # so that the rollback has something to expire
            raise RuntimeError("no model today")
        return await resolve(self, db, *args, **kwargs)

    monkeypatch.setattr(CompletionService, "_resolve_completion_models", fails_first)
    _, results = _run_to_the_end(test_client, ctx, ctx["case"]["id"], *others)

    assert sorted(r["status"] for r in results.values()) == ["error", "pass", "pass"]
    [failed] = [r for r in results.values() if r["status"] == "error"]
    assert "no model today" in failed["failure_reason"]


@pytest.mark.e2e
def test_the_run_list_says_which_tests_verified_nothing(test_client, org_with_main_build, agent_turns, monkeypatch):
    from app.services import test_run_service

    # No model may judge here, so a judge rule is skipped.
    monkeypatch.setattr(test_run_service, "eval_judge_model_allowed", lambda model: False)
    ctx = org_with_main_build
    rule = {"type": "field", "target": {"category": "completion", "field": "text"},
            "matcher": {"type": "text.contains", "value": "Forty-two"}}
    skipped = {"type": "judge", "prompt": "Is it right?"}
    bare = ctx["case"]["id"]
    checked = _add_case(test_client, ctx, "Checked", rules=[rule])
    never = _add_case(test_client, ctx, "Skipped", rules=[skipped])
    run, _ = _run_to_the_end(test_client, ctx, bare, checked, never)
    assert (run["summary_json"]["passed"], run["summary_json"]["unchecked"]) == (1, 2)

    # A later edit says nothing about a run that is over.
    for case_id, rules in ((bare, [rule]), (checked, [])):
        r = test_client.patch(f"/api/tests/cases/{case_id}", json={
            "expectations_json": {"spec_version": 1, "rules": rules}}, headers=ctx["headers"])
        assert r.status_code == 200, r.text

    [listed] = _runs(test_client, ctx)
    assert {r["case_id"]: (r["status"], r["unchecked"]) for r in listed["case_results"]} == {
        bare: ("pass", True), checked: ("pass", False), never: ("pass", True)}


@pytest.mark.e2e
def test_a_rule_on_the_answer_reads_it_before_its_copy_is_composed(test_client, org_with_main_build, agent_turns, monkeypatch):
    """The reply's text is put together from its blocks in the background, and
    can land after the case is evaluated."""
    from app.project_manager import ProjectManager

    async def late(self, db, completion, agent_execution):
        return completion

    monkeypatch.setattr(ProjectManager, "rebuild_completion_from_blocks", late)
    ctx = org_with_main_build
    case_id = _add_case(test_client, ctx, "Says it", rules=[{
        "type": "field", "target": {"category": "completion", "field": "text"},
        "matcher": {"type": "text.contains", "value": "Forty-two"}}])

    _, results = _run_to_the_end(test_client, ctx, case_id)

    assert results[case_id]["status"] == "pass", results[case_id]["result_json"]["rule_results"]


@pytest.mark.e2e
def test_a_run_stopped_halfway_does_not_mark_its_build_as_passed(test_client, org_with_main_build):
    from app.dependencies import async_session_maker
    from app.models.eval import TestResult
    from sqlalchemy import update

    ctx = org_with_main_build
    done = ctx["case"]["id"]
    run = _start_page_run(test_client, ctx, done, _add_case(test_client, ctx, "Other"), build_id=ctx["build"]["id"]).json()

    async def finish_one():
        async with async_session_maker() as db:
            await db.execute(update(TestResult).where(TestResult.run_id == run["id"], TestResult.case_id == done).values(
                status="pass", result_json={"totals": {"total": 1, "passed": 1, "failed": 0}}))
            await db.commit()

    asyncio.run(finish_one())
    assert test_client.post(f"/api/tests/runs/{run['id']}/stop", headers=ctx["headers"]).status_code == 200

    [build] = [b for b in test_client.get("/api/builds", headers=ctx["headers"]).json()["items"] if b["test_run_id"] == run["id"]]
    assert (build["test_passed"], build["test_status"]) == (1, None)


@pytest.mark.e2e
def test_a_run_reports_in_while_its_cases_are_still_being_started(test_client, org_with_main_build, agent_turns, monkeypatch):
    from app.dependencies import async_session_maker
    from app.models.eval import TestRun
    from app.services import test_run_service

    ctx = org_with_main_build
    start, alive = test_run_service.TestRunService._start_result, []

    async def slow(self, db, organization, user, run_id, *args, **kwargs):
        if not alive:
            await _backdate(run_id)
        for _ in range(50):
            await asyncio.sleep(0.1)
            async with async_session_maker() as own:
                if test_run_service.run_is_alive(await own.get(TestRun, run_id)):
                    break
        else:
            alive.append(False)
            raise AssertionError("the run looks abandoned")
        alive.append(True)
        return await start(self, db, organization, user, run_id, *args, **kwargs)

    monkeypatch.setattr(test_run_service, "RUN_HEARTBEAT_S", 0.2)
    monkeypatch.setattr(test_run_service.TestRunService, "_start_result", slow)
    _run_to_the_end(test_client, ctx, ctx["case"]["id"], _add_case(test_client, ctx, "Other"))

    assert alive == [True, True]


@pytest.fixture
def agent_id(test_client, org_with_main_build, create_data_source, dynamic_sqlite_db):
    headers = org_with_main_build["headers"]
    return create_data_source(name="Sales", type="sqlite", config={"database": dynamic_sqlite_db},
                              user_token=headers["Authorization"].removeprefix("Bearer "),
                              org_id=headers["X-Organization-Id"])["id"]


def _check_agent(test_client, ctx, agent_id):
    """What "Run now" in Self Learning does, and the agent's status after it."""
    r = test_client.post(f"/api/data_sources/{agent_id}/automation/run?wait=true", headers=ctx["headers"])
    assert r.status_code == 200, r.text

    async def status():
        from app.dependencies import async_session_maker
        from app.models.data_source import DataSource
        async with async_session_maker() as db:
            return (await db.get(DataSource, agent_id)).reliability_status

    return r.json(), asyncio.run(status())


@pytest.mark.e2e
@pytest.mark.parametrize("with_rule", [False, True])
def test_self_learning_calls_an_agent_healthy_only_after_a_verdict(
        test_client, org_with_main_build, agent_turns, agent_id, with_rule):
    ctx = org_with_main_build  # its one case has no rules
    if with_rule:
        _add_case(test_client, ctx, "Checked", rules=[{"type": "judge", "prompt": "Is it right?"}])

    check, health = _check_agent(test_client, ctx, agent_id)

    assert check["detail"]["baseline"] == {
        "total": 1 + with_rule, "passed": int(with_rule), "failed": 0, "errored": 0, "unchecked": 1}
    assert (check["status"], health == "ok") == (("passed", True) if with_rule else ("no_evals", False))


@pytest.mark.e2e
@pytest.mark.parametrize("with_rule", [False, True])
def test_a_suggestion_goes_live_by_itself_only_after_a_verdict(
        test_client, org_with_main_build, agent_turns, agent_id, with_rule):
    from app.dependencies import async_session_maker
    from app.models.data_source import DataSource
    from app.models.instruction_build import InstructionBuild
    from app.models.organization import Organization
    from app.models.user import User
    from app.schemas.instruction_schema import InstructionCreate
    from app.services.agent_reliability_service import AgentReliabilityService
    from app.services.instruction_service import InstructionService
    from sqlalchemy import select

    ctx = org_with_main_build  # its one case has no rules
    if with_rule:
        _add_case(test_client, ctx, "Checked", rules=[{"type": "judge", "prompt": "Is it right?"}])
    me = test_client.get("/api/users/whoami", headers=ctx["headers"]).json()["id"]

    async def suggest():
        async with async_session_maker() as db:
            org = await db.get(Organization, ctx["headers"]["X-Organization-Id"])
            user = await db.get(User, me)
            (await db.get(DataSource, agent_id)).automation_settings = {"mode": "eval_auto"}
            await db.commit()
            await InstructionService().create_instruction(
                db, InstructionCreate(text="Say please", status="published", category="general",
                                      data_source_ids=[agent_id]),
                current_user=user, organization=org, force_global=True, auto_finalize=False)
            await db.commit()
            draft = select(InstructionBuild.id).where(InstructionBuild.status == "draft")
            build_id = (await db.scalars(draft)).one()
            [record] = await AgentReliabilityService().run_for_suggestion(db, org, build_id)
            status = record.status
        async with async_session_maker() as db:
            build = await db.get(InstructionBuild, build_id)
            return status, build.status, build.approved_at is not None, build.is_main

    assert asyncio.run(suggest()) == (
        ("passed", "approved", True, True) if with_rule else ("no_evals", "pending_approval", False, False))


@pytest.mark.e2e
@pytest.mark.parametrize("with_rule, said", [
    (False, "status no checks (0/1 passed, 1 without checks"),
    (True, "status success (1/2 passed, 1 without checks"),
], ids=["nothing-checked", "some-checked"])
def test_a_finished_run_tells_its_chat_what_was_not_checked(
        test_client, org_with_main_build, agent_turns, monkeypatch, with_rule, said):
    from app.dependencies import async_session_maker
    from app.models.eval import TestResult, TestRun
    from app.services import machine_turn
    from app.services.test_run_service import TestRunService
    from sqlalchemy import select

    ctx = org_with_main_build
    cases = [ctx["case"]["id"]]
    if with_rule:
        cases.append(_add_case(test_client, ctx, "Checked", rules=[{"type": "judge", "prompt": "Is it right?"}]))
    run, _ = _run_to_the_end(test_client, ctx, *cases)
    told = []

    async def turn(*args, **kwargs):
        told.append(kwargs)

    monkeypatch.setattr(machine_turn, "run_machine_turn", turn)

    async def wake():
        async with async_session_maker() as db:
            row = await db.get(TestRun, run["id"])
            result = (await db.scalars(select(TestResult).where(TestResult.run_id == row.id))).first()
            row.origin_report_id, row.wake_on_finish = str(result.report_id), True
            row.origin_user_id = test_client.get("/api/users/whoami", headers=ctx["headers"]).json()["id"]
            await db.commit()
        await TestRunService()._fire_eval_wake(run["id"])

    asyncio.run(wake())

    [turn_args] = told
    assert said in turn_args["instruction"]
    assert {k: turn_args["meta"][k] for k in ("passed", "unchecked", "total")} == {
        "passed": int(with_rule), "unchecked": 1, "total": 1 + with_rule}


@pytest.mark.e2e
def test_self_learning_waits_for_a_free_run_slot(test_client, org_with_main_build, agent_turns, agent_id, monkeypatch):
    from app.services import agent_reliability_service, test_run_service

    ctx = org_with_main_build
    _add_case(test_client, ctx, "Checked", rules=[{"type": "judge", "prompt": "Is it right?"}])
    busy = [_start_page_run(test_client, ctx, _add_case(test_client, ctx, f"Case {i}")).json()["id"]
            for i in range(test_run_service.DEFAULT_MAX_CONCURRENT_EVAL_RUNS)]
    monkeypatch.setattr(agent_reliability_service, "RUN_SLOT_WAIT_S", 0)
    check, health = _check_agent(test_client, ctx, agent_id)
    assert (check["status"], health == "ok") == ("error", False)  # nothing was checked, and it says so

    real_sleep = asyncio.sleep

    async def one_ends(delay, *args):
        if delay == agent_reliability_service.RUN_SLOT_POLL_S:
            await _backdate(busy[0])
            delay = 0
        await real_sleep(delay, *args)

    monkeypatch.setattr(agent_reliability_service, "RUN_SLOT_WAIT_S", 60)
    monkeypatch.setattr(agent_reliability_service.asyncio, "sleep", one_ends)
    check, health = _check_agent(test_client, ctx, agent_id)
    assert (check["status"], health) == ("passed", "ok")


@pytest.mark.e2e
def test_starting_the_same_cases_twice_is_one_run(test_client, org_with_main_build):
    ctx = org_with_main_build
    first, second = (_start_page_run(test_client, ctx, ctx["case"]["id"]).json() for _ in range(2))
    assert second["id"] == first["id"]
    assert len(_runs(test_client, ctx)) == 1


@pytest.mark.e2e
@pytest.mark.parametrize("start", ["cases", "batch"])
def test_an_edited_case_is_run_again_while_its_old_run_is_going(test_client, org_with_main_build, start):
    ctx = org_with_main_build
    case_id = ctx["case"]["id"]
    first = _start_page_run(test_client, ctx, case_id).json()
    edited = test_client.patch(f"/api/tests/cases/{case_id}", json={"prompt_json": {"content": "Another question"}},
                               headers=ctx["headers"])
    assert edited.status_code == 200, edited.text

    r = (_start if start == "batch" else _start_page_run)(test_client, ctx, case_id)

    assert r.status_code == 200, r.text
    second = r.json().get("id") or r.json()["run_id"]
    assert second != first["id"]
    # The new one is the one a second click returns.
    assert _start_page_run(test_client, ctx, case_id).json()["id"] == second


@pytest.mark.e2e
def test_starting_a_run_keeps_what_the_chat_has_loaded_of_its_agents(test_client, org_with_main_build, agent_id):
    """A chat tool starts runs in the session its agent works in."""
    from app.dependencies import async_session_maker
    from app.models.data_source import DataSource
    from app.models.eval import TestCase
    from app.models.organization import Organization
    from app.models.user import User
    from app.services.test_run_service import TestRunService
    from sqlalchemy import inspect, select
    from sqlalchemy.orm import selectinload

    ctx = org_with_main_build
    me = test_client.get("/api/users/whoami", headers=ctx["headers"]).json()["id"]

    async def unloaded_by_the_start():
        async with async_session_maker() as db:
            agent = (await db.scalars(select(DataSource).where(DataSource.id == agent_id).options(
                selectinload(DataSource.files), selectinload(DataSource.instructions)))).one()
            case = await db.get(TestCase, ctx["case"]["id"])
            case.data_source_ids_json = [agent_id]
            before = set(inspect(agent).unloaded)
            assert not before & {"files", "instructions"}
            await TestRunService()._check_startable(
                db, await db.get(Organization, ctx["headers"]["X-Organization-Id"]), await db.get(User, me), [case])
            return set(inspect(agent).unloaded) - before

    assert asyncio.run(unloaded_by_the_start()) == set()


@pytest.mark.e2e
def test_a_stopped_run_stays_stopped(test_client, org_with_main_build, agent_turns):
    ctx = org_with_main_build
    run = _start_page_run(test_client, ctx, ctx["case"]["id"]).json()
    url = f"/api/tests/runs/{run['id']}"
    assert test_client.post(f"{url}/stop", headers=ctx["headers"]).status_code == 200

    # Opening the run afterwards must not execute it.
    assert test_client.post(f"{url}/stream", headers=ctx["headers"]).status_code == 200

    stopped = test_client.get(url, headers=ctx["headers"]).json()
    [result] = test_client.get(f"{url}/results", headers=ctx["headers"]).json()
    assert (stopped["status"], result["status"]) == ("stopped", "stopped")
    assert stopped["summary_json"] == {"total": 1, "passed": 0, "failed": 0, "errors": 0, "stopped": 1, "unchecked": 0}


@pytest.mark.e2e
def test_an_archived_case_does_not_run_and_does_not_hold_back_the_others(test_client, org_with_main_build):
    ctx = org_with_main_build
    archived = _add_case(test_client, ctx, "Retired")
    assert test_client.patch(f"/api/tests/cases/{archived}/status", json={"status": "archived"},
                             headers=ctx["headers"]).status_code == 200

    alone = _start_page_run(test_client, ctx, archived, skip_unrunnable=True)
    together = _start_page_run(test_client, ctx, archived, ctx["case"]["id"], skip_unrunnable=True)

    assert alone.status_code == 400, alone.text
    assert together.status_code == 200, together.text
    run = together.json()
    assert run["skipped_count"] == 1
    assert [(c["case_id"], bool(c["reason"])) for c in run["skipped_cases"]] == [(archived, True)]
    results = test_client.get(f"/api/tests/runs/{run['id']}/results", headers=ctx["headers"]).json()
    assert [r["case_id"] for r in results] == [ctx["case"]["id"]]


@pytest.fixture
def llm_calls(agent_turns, monkeypatch):
    """What reached the faked provider: the agent's messages, and the model
    each judge verdict was asked of."""
    from app.ai.llm.llm import LLM

    seen = {"messages": [], "judges": []}
    turn, judge = LLM.inference_stream_v2, LLM.inference

    async def recorded_turn(self, *, messages, **kwargs):
        seen["messages"].append(str(messages))
        async for event in turn(self, messages=messages, **kwargs):
            yield event

    def recorded_judge(self, prompt, *args, **kwargs):
        seen["judges"].append(self.model.model_id)
        return judge(self, prompt, *args, **kwargs)

    monkeypatch.setattr(LLM, "inference_stream_v2", recorded_turn)
    monkeypatch.setattr(LLM, "inference", recorded_judge)
    return seen


@pytest.mark.e2e
def test_the_judge_a_rule_names_gives_its_only_verdict(test_client, org_with_main_build, llm_calls):
    ctx = org_with_main_build
    provider = test_client.post("/api/llm/providers", json={
        "name": "Second opinion", "provider_type": "custom",
        "credentials": {"base_url": "http://127.0.0.1:9/v1", "api_key": "sk-placeholder"},
        "models": [{"model_id": "strict-judge", "name": "Strict", "is_custom": True, "is_enabled": True}],
    }, headers=ctx["headers"])
    assert provider.status_code == 200, provider.text
    case = _add_case(test_client, ctx, "Judged", rules=[{"type": "judge", "prompt": "Is it polite?", "model": "strict-judge"}])

    _, results = _run_to_the_end(test_client, ctx, case)

    assert results[case]["status"] == "pass"
    assert llm_calls["judges"] == ["strict-judge"]


@pytest.mark.e2e
def test_the_files_of_a_case_reach_the_agent(test_client, org_with_main_build, llm_calls):
    ctx = org_with_main_build
    upload = test_client.post("/api/files", files={"file": ("harbour_fees.csv", b"port,fee\nOslo,12\n", "text/csv")},
                              headers=ctx["headers"])
    assert upload.status_code == 200, upload.text
    case = _add_case(test_client, ctx, "With a file", files=[upload.json()["id"]])

    _, results = _run_to_the_end(test_client, ctx, case)

    assert results[case]["status"] == "pass"
    assert "harbour_fees.csv" in "".join(llm_calls["messages"])


@pytest.mark.e2e
@pytest.mark.parametrize("rule,reason", [
    ({"type": "judge", "prompt": "  "}, "judge_prompt"),
    ({"type": "tool.calls", "tool": "create_data", "min_calls": 3, "max_calls": 1}, "calls_range"),
    ({"type": "tool.calls", "tool": "no_such_tool"}, "tool"),
    ({"type": "ordering", "sequence": []}, "ordering_empty"),
    ({"type": "field", "target": {"category": "completion", "field": "text"},
      "matcher": {"type": "text.regex", "pattern": "(unclosed"}}, "regex"),
    ({"type": "field", "target": {"category": "completion", "field": "text"},
      "matcher": {"type": "text.contains", "value": ""}}, "empty_value"),
    ({"type": "field", "target": {"category": "weather", "field": "text"},
      "matcher": {"type": "text.contains", "value": "x"}}, "target"),
])
def test_a_rule_that_can_never_be_checked_is_refused_when_it_is_saved(test_client, org_with_main_build, rule, reason):
    ctx = org_with_main_build
    body = {"expectations_json": {"spec_version": 1, "rules": [rule]}}
    url = f"/api/tests/cases/{ctx['case']['id']}"

    refused = test_client.patch(url, json=body, headers=ctx["headers"])

    assert refused.status_code == 400, refused.text
    assert (refused.json()["error_code"], refused.json()["params"]["reason"]) == ("test_case.invalid", reason)
    assert test_client.get(url, headers=ctx["headers"]).json()["expectations_json"]["rules"] == []


@pytest.mark.e2e
def test_a_case_without_a_prompt_is_refused_with_a_reason(test_client, org_with_main_build):
    ctx = org_with_main_build
    r = test_client.post(f"/api/tests/suites/{ctx['suite']['id']}/cases", json={
        "name": "Nothing to ask", "prompt_json": {"content": " "}, "expectations_json": {"rules": []},
    }, headers=ctx["headers"])
    assert (r.status_code, r.json().get("error_code")) == (400, "test_case.prompt_required")


@pytest.mark.e2e
def test_what_a_training_eval_drafts_is_not_kept(test_client, org_with_main_build, agent_turns, monkeypatch):
    """Its agent may propose an instruction; the eval only checks that it does."""
    from app.ai.llm.llm import LLM
    from app.ai.llm.types import MessageStopEvent, TextDeltaEvent, ToolUseCompleteEvent, ToolUseStartEvent

    calls = []

    async def drafts_once(self, *, messages, **kwargs):
        if calls:
            yield TextDeltaEvent(text="Drafted.")
            yield MessageStopEvent(stop_reason="end_turn", raw_stop_reason="end_turn")
            return
        calls.append(1)
        yield ToolUseStartEvent(id="t1", name="create_instruction")
        yield ToolUseCompleteEvent(id="t1", name="create_instruction", input={
            "title": "Round harbour fees", "text": "Always round harbour fees to whole euros.", "category": "general",
            "destination": "global", "confidence": 0.9, "evidence": "The user said so"})
        yield MessageStopEvent(stop_reason="tool_use", raw_stop_reason="tool_use")

    monkeypatch.setattr(LLM, "inference_stream_v2", drafts_once)
    ctx = org_with_main_build
    case = _add_case(test_client, ctx, "Drafts a rule", mode="training",
                     rules=[{"type": "tool.calls", "tool": "create_instruction", "min_calls": 1},
                            {"type": "ordering", "sequence": [{"tool_or_bind": "create_instruction"}]}])

    _, results = _run_to_the_end(test_client, ctx, case)

    assert results[case]["status"] == "pass", results[case]
    listed = test_client.get("/api/instructions?limit=100&include_drafts=true&status=draft", headers=ctx["headers"])
    assert listed.status_code == 200, listed.text
    assert "harbour fees" not in listed.text


@pytest.mark.e2e
@pytest.mark.parametrize("starts, status", [(True, "pass"), (False, "error")], ids=["it-answers", "it-cannot-start"])
def test_a_background_run_ends_after_its_follow_up_turn(
        test_client, org_with_main_build, agent_turns, monkeypatch, starts, status):
    from sqlalchemy import select
    from app.dependencies import async_session_maker
    from app.models.eval import TestCase, TestResult, TestRun
    from app.models.organization import Organization
    from app.models.user import User
    from app.services.completion_service import CompletionService
    from app.services.test_run_service import TestRunService

    ctx = org_with_main_build
    user_id = test_client.get("/api/users/whoami", headers=ctx["headers"]).json()["id"]
    create, asked = CompletionService.create_completion, []

    async def counted(self, *args, **kwargs):
        asked.append(kwargs["completion_data"].prompt.content)
        if len(asked) > 1 and not starts:
            raise HTTPException(status_code=409, detail="The agent went away")
        return await create(self, *args, **kwargs)

    monkeypatch.setattr(CompletionService, "create_completion", counted)

    async def run_it():
        async with async_session_maker() as db:
            case = await db.get(TestCase, ctx["case"]["id"])
            case.additional_turns_json = [{"prompt": {"content": "And in total?"}}]
            await db.commit()
            run, _ = await TestRunService().create_and_execute_background(
                db, await db.get(Organization, ctx["headers"]["X-Organization-Id"]), await db.get(User, user_id),
                case_ids=[case.id])
            run_id = run.id
            db.expire_all()  # as the request does when it ends
        for _ in range(60):
            await asyncio.sleep(0.25)
            async with async_session_maker() as db:
                if (await db.get(TestRun, run_id)).status != "in_progress":
                    return (await db.scalars(select(TestResult).where(TestResult.run_id == run_id))).one()
        raise AssertionError("the run never ended")

    result = asyncio.run(run_it())

    assert asked[1] == "And in total?"
    assert result.status == status, result.failure_reason
    assert starts or "The agent went away" in result.failure_reason
