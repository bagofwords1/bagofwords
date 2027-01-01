"""Starting an eval run returns the created run, build included.

Every run is stamped with the org's main build. Serializing that run used to
lazy-load its `build` relationship outside the async context, so the endpoints
answered 500 even though the run had been committed — the UI showed "failed"
and a retry started a second run.
"""
import asyncio
import json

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
    assert run["summary_json"] == {"total": 2, "passed": 1, "failed": 0, "errors": 1}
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
    assert run["summary_json"] == {"total": 2, "passed": 0, "failed": 1, "errors": 1}


@pytest.mark.e2e
def test_runs_left_by_a_stopped_server_are_closed(test_client, org_with_main_build):
    """The watcher that finishes a run lives in the server process. Only runs
    too old to still have one are closed."""
    from datetime import datetime, timedelta

    from sqlalchemy import update

    from app.dependencies import async_session_maker
    from app.models.eval import TestRun
    from app.services.test_run_service import STALE_RUN_AFTER_S, sweep_stale_eval_runs

    ctx = org_with_main_build
    body = {"case_ids": [ctx["case"]["id"]], "trigger_reason": "manual"}
    # POST /runs executes nothing until someone streams the run.
    old, fresh = (test_client.post("/api/tests/runs", json=body, headers=ctx["headers"]).json()["id"] for _ in range(2))

    async def restart_later():
        async with async_session_maker() as db:
            await db.execute(update(TestRun).where(TestRun.id == old).values(
                started_at=datetime.utcnow() - timedelta(seconds=STALE_RUN_AFTER_S + 60)))
            await db.commit()
        await sweep_stale_eval_runs()

    asyncio.run(restart_later())

    status = {r["id"]: r["status"] for r in _runs(test_client, ctx)}
    assert status == {old: "error", fresh: "in_progress"}
    [result] = test_client.get(f"/api/tests/runs/{old}/results", headers=ctx["headers"]).json()
    assert result["status"] == "error" and result["failure_reason"]
