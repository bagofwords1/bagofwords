"""MCP run_completion: a full agent run over MCP, with progress, tasks and cancel.

What an MCP client sees when it asks Bag of Words a question end to end:

- tools/list declares run_completion as task-capable with the run viewer UI;
- a plain tools/call waits for the run and returns the answer as text and as
  structuredContent; the run is an ordinary report turn in the app;
- over SSE with a progressToken, notifications/progress arrive before the
  result, carry the token, and strictly increase;
- task-augmented calls answer at once with a task; tasks/get, tasks/list,
  tasks/result and tasks/cancel follow the 2025-11-25 tasks spec;
- runs are the caller's own: a colleague's task, run or stop reads as missing;
- list_models names models without credentials.

Only the LLM boundary is scripted (``LLM.inference_stream_v2`` for the planner
and the plain inference calls for titles); routes, services, the agent loop
and persistence run for real.

Run:
    cd backend
    TESTING=true uv run pytest tests/e2e/test_mcp_run_completion.py --db=sqlite
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid

import pytest

ANSWER = "Rock earns the most: $826.65 across 2,000 invoice lines."
SLOW_SECONDS = 6.0


TRAINING_RULE = (
    "Net revenue means invoice amount minus refunds. Report net revenue unless the user asks for gross, "
    "and say which one a number is."
)
TRAINING_ANSWER = "I drafted an instruction defining net revenue; it is waiting for approval."


def _scripted_planner():
    from app.ai.llm.types import (
        MessageStopEvent, TextDeltaEvent, ToolUseCompleteEvent, ToolUseStartEvent, UsageEvent,
    )

    async def scripted(self, *, model_id=None, messages, system=None, tools=None, **kwargs):
        text = json.dumps([getattr(m, "content", None) if not isinstance(m, dict) else m.get("content")
                           for m in messages or []], default=str)
        if "Mode: Training" in (system or ""):
            # Training: draft one instruction through the real tool, then answer.
            if '"tool_result"' not in text and "tool_result" not in text:
                yield ToolUseStartEvent(id="tu_train", name="create_instruction")
                yield ToolUseCompleteEvent(id="tu_train", name="create_instruction", input={
                    "destination": "global", "title": "Net revenue", "text": TRAINING_RULE, "category": "general",
                    "confidence": 0.9,
                })
                yield MessageStopEvent(stop_reason="tool_use", raw_stop_reason="tool_use")
                yield UsageEvent(input_tokens=100, output_tokens=20)
                return
            yield TextDeltaEvent(text=TRAINING_ANSWER)
            yield MessageStopEvent(stop_reason="end_turn", raw_stop_reason="end_turn")
            yield UsageEvent(input_tokens=100, output_tokens=20)
            return
        if "SLOW" in text:
            await asyncio.sleep(SLOW_SECONDS)
        yield TextDeltaEvent(text=ANSWER)
        yield MessageStopEvent(stop_reason="end_turn", raw_stop_reason="end_turn")
        yield UsageEvent(input_tokens=100, output_tokens=20)

    return scripted


async def _plain_text_stream(self, prompt, **kwargs):
    yield "Genre revenue"


def _plain_text(self, prompt, *args, **kwargs):
    return "ok"


@pytest.fixture
def live_client():
    """One event loop for the whole test, as the real server has: the agent
    run is a background task that must outlive the request that started it."""
    from fastapi.testclient import TestClient
    from main import app
    with TestClient(app) as client:
        yield client


@pytest.fixture
def mcp_env(monkeypatch, live_client, create_user, login_user, whoami, enable_mcp, create_api_key,
            create_llm_provider_and_models, update_organization_settings):
    """make() → the org admin first, then same-org members, each with an API key."""
    from app.ai.llm.llm import LLM
    monkeypatch.setattr(LLM, "inference_stream_v2", _scripted_planner())
    monkeypatch.setattr(LLM, "inference_stream", _plain_text_stream)
    monkeypatch.setattr(LLM, "inference", _plain_text)
    monkeypatch.setenv("OPENAI_API_KEY_TEST", "dummy-local-provider-boundary")
    admin: dict = {}

    def make():
        if not admin:
            user = create_user()
            token = login_user(user["email"], user["password"])
            org_id = whoami(token)["organizations"][0]["id"]
            enable_mcp(user_token=token, org_id=org_id)
            create_llm_provider_and_models(user_token=token, org_id=org_id)
            admin.update(token=token, org_id=org_id)
            admin["enable_training"] = lambda on=True: update_organization_settings(
                config={"enable_training_mode": {"value": on}}, user_token=token, org_id=org_id)
        else:
            org_id = admin["org_id"]
            email = f"mcp-run-{uuid.uuid4().hex[:8]}@example.com"
            r = live_client.post(f"/api/organizations/{org_id}/members",
                                 json={"organization_id": org_id, "email": email, "role": "member"},
                                 headers={"Authorization": f"Bearer {admin['token']}", "X-Organization-Id": org_id})
            assert r.status_code == 200, r.text
            user = create_user(email=email)
            token = login_user(user["email"], user["password"])
        key = create_api_key(user_token=token, org_id=org_id)["key"]
        caller = Caller(live_client, key, token, org_id)
        caller.enable_training = admin["enable_training"]
        return caller

    return make


class Caller:
    def __init__(self, client, key, token, org_id):
        self.client, self.key, self.token, self.org_id = client, key, token, org_id

    def rpc(self, method, params=None, *, id_=1):
        body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if id_ is not None:
            body["id"] = id_
        r = self.client.post("/api/mcp", json=body, headers={"X-API-Key": self.key})
        if r.status_code == 202:
            return r
        assert r.status_code == 200, r.text
        return r.json()

    def call(self, name, arguments, **params):
        return self.rpc("tools/call", {"name": name, "arguments": arguments, **params})

    def data(self, name, arguments):
        result = self.call(name, arguments)["result"]
        return result, json.loads(result["content"][0]["text"])

    def sse(self, name, arguments, token):
        progress, final = [], None
        body = {"jsonrpc": "2.0", "id": "sse-1", "method": "tools/call",
                "params": {"name": name, "arguments": arguments, "_meta": {"progressToken": token}}}
        with self.client.stream("POST", "/api/mcp", json=body,
                                headers={"X-API-Key": self.key, "Accept": "application/json, text/event-stream"}) as r:
            assert r.status_code == 200
            assert r.headers["content-type"].startswith("text/event-stream")
            for line in r.iter_lines():
                if not line.startswith("data:"):
                    continue
                msg = json.loads(line[5:])
                if msg.get("method") == "notifications/progress":
                    progress.append(msg["params"])
                elif msg.get("id") == "sse-1":
                    final = msg
        return progress, final


def _wait(pred, timeout=30.0, what="condition"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = pred()
        if last:
            return last
        time.sleep(0.5)
    raise AssertionError(f"timed out waiting for {what}; last={last!r}")


# ─────────────────────────────────────────────────────────────────────────────


def test_tools_list_declares_run_completion_as_task_capable_with_a_viewer(mcp_env):
    me = mcp_env()
    tools = {t["name"]: t for t in me.rpc("tools/list")["result"]["tools"]}
    run = tools["run_completion"]
    assert run["execution"] == {"taskSupport": "optional"}
    assert run["_meta"]["ui"]["resourceUri"] == "ui://bagofwords/completion"
    for param in ("prompt", "report_id", "model_id", "agent_folder_ids", "data_source_ids", "reasoning_effort", "wait"):
        assert param in run["inputSchema"]["properties"], param
    assert tools["get_completion"]["annotations"]["readOnlyHint"] is True
    assert "execution" not in tools["list_models"]
    caps = me.rpc("initialize", {"protocolVersion": "2025-11-25", "capabilities": {}})["result"]["capabilities"]
    assert caps["tasks"]["requests"]["tools"]["call"] == {}

    viewer = me.rpc("resources/read", {"uri": "ui://bagofwords/completion"})["result"]["contents"][0]
    assert viewer["mimeType"].startswith("text/html")
    assert "get_completion" in viewer["text"]


@pytest.mark.parametrize("role", ["admin", "member"])
def test_run_completion_returns_the_answer_and_is_a_report_turn(mcp_env, role):
    admin = mcp_env()
    me = admin if role == "admin" else mcp_env()
    result, out = me.data("run_completion", {"prompt": "Which genre earns the most?", "title": "Genres"})

    assert result["isError"] is False
    assert result["structuredContent"] == out
    assert out["status"] == "success" and out["finished"] is True
    assert out["answer"] == ANSWER
    assert out["report_url"].endswith(f"/reports/{out['report_id']}")

    # It is an ordinary turn of the caller's report in the app.
    r = me.client.get(f"/api/reports/{out['report_id']}/completions",
                      headers={"Authorization": f"Bearer {me.token}", "X-Organization-Id": me.org_id})
    assert r.status_code == 200, r.text
    turns = r.json()["completions"]
    assert [t["role"] for t in turns] == ["user", "system"]
    assert turns[1]["id"] == out["completion_id"]

    # A follow-up in the same report, started without waiting, then awaited.
    _, started = me.data("run_completion", {"prompt": "And the second?", "report_id": out["report_id"], "wait": False})
    assert started["finished"] is False and started["report_id"] == out["report_id"]
    _, done = me.data("get_completion", {"completion_id": started["completion_id"], "wait_seconds": 30})
    assert done["status"] == "success" and done["answer"] == ANSWER
    _, report = me.data("get_report", {"report_id": out["report_id"]})
    assert [t["prompt"] for t in report["recent_turns"]] == ["Which genre earns the most?", "And the second?"]


def test_sse_call_streams_progress_with_the_token_before_the_result(mcp_env):
    me = mcp_env()
    progress, final = me.sse("run_completion", {"prompt": "Which genre earns the most?"}, token="tok-7")

    assert final is not None and final["result"]["structuredContent"]["status"] == "success"
    assert len(progress) >= 2
    assert all(p["progressToken"] == "tok-7" for p in progress)
    values = [p["progress"] for p in progress]
    assert values == sorted(values) and len(set(values)) == len(values)
    assert all(isinstance(p.get("message"), str) and p["message"] for p in progress)


def test_task_call_answers_at_once_and_follows_the_tasks_spec(mcp_env):
    me = mcp_env()
    created = me.call("run_completion", {"prompt": "Which genre earns the most?"}, task={"ttl": 60000})
    task = created["result"]["task"]
    assert task["status"] == "working" and task["ttl"] == 60000 and task["pollInterval"] > 0
    task_id = task["taskId"]

    assert any(t["taskId"] == task_id for t in me.rpc("tasks/list")["result"]["tasks"])

    result = me.rpc("tasks/result", {"taskId": task_id})["result"]
    assert result["structuredContent"]["answer"] == ANSWER
    assert result["_meta"]["io.modelcontextprotocol/related-task"] == {"taskId": task_id}
    assert me.rpc("tasks/get", {"taskId": task_id})["result"]["status"] == "completed"

    # A finished task cannot be cancelled.
    assert me.rpc("tasks/cancel", {"taskId": task_id})["error"]["code"] == -32602
    # Tools without task support refuse a task-augmented call.
    assert me.call("list_models", {}, task={})["error"]["code"] == -32601


def test_cancelling_a_live_task_stops_the_run(mcp_env):
    me = mcp_env()
    task_id = me.call("run_completion", {"prompt": "SLOW question"}, task={})["result"]["task"]["taskId"]
    _wait(lambda: me.rpc("tasks/get", {"taskId": task_id})["result"]["status"] == "working", what="working")

    cancelled = me.rpc("tasks/cancel", {"taskId": task_id})["result"]
    assert cancelled["status"] == "cancelled"
    assert me.rpc("tasks/get", {"taskId": task_id})["result"]["status"] == "cancelled"
    _, run = me.data("get_completion", {"completion_id": task_id})
    assert run["status"] == "stopped"


def test_stop_completion_stops_a_run_and_notifications_get_202(mcp_env):
    me = mcp_env()
    _, started = me.data("run_completion", {"prompt": "SLOW question", "wait": False})
    _, stopped = me.data("stop_completion", {"completion_id": started["completion_id"]})
    assert stopped["stopped"] is True
    _, run = me.data("get_completion", {"completion_id": started["completion_id"]})
    assert run["status"] == "stopped"

    r = me.rpc("notifications/cancelled", {"requestId": "nope", "reason": "user"}, id_=None)
    assert r.status_code == 202 and r.content == b""


def test_a_colleagues_run_reads_as_missing(mcp_env):
    owner = mcp_env()
    colleague = mcp_env()
    task_id = owner.call("run_completion", {"prompt": "SLOW question"}, task={})["result"]["task"]["taskId"]

    for method in ("tasks/get", "tasks/result", "tasks/cancel"):
        assert colleague.rpc(method, {"taskId": task_id})["error"]["code"] == -32602, method
    assert all(t["taskId"] != task_id for t in colleague.rpc("tasks/list")["result"]["tasks"])

    result, run = colleague.data("get_completion", {"completion_id": task_id})
    assert result["isError"] is True and run["found"] is False and "answer" not in run
    result, stop = colleague.data("stop_completion", {"completion_id": task_id})
    assert result["isError"] is True and stop["stopped"] is False

    # The owner's run was untouched by the colleague's stop.
    _, mine = owner.data("get_completion", {"completion_id": task_id, "wait_seconds": 30})
    assert mine["status"] == "success"


def test_list_models_names_models_without_credentials_and_unknown_model_is_refused(mcp_env):
    me = mcp_env()
    _, listed = me.data("list_models", {})
    assert listed["models"], listed
    assert listed["default_model_id"] in {m["id"] for m in listed["models"]}
    text = json.dumps(listed)
    assert "credentials" not in text and "api_key" not in text and "dummy-local-provider-boundary" not in text

    chosen = listed["models"][0]
    _, out = me.data("run_completion", {"prompt": "Which genre?", "model_id": chosen["model_id"]})
    assert out["status"] == "success" and out["model"] == chosen["model_id"]

    result = me.call("run_completion", {"prompt": "Which genre?", "model_id": "no-such-model"})["result"]
    assert result["isError"] is True
    assert "list_models" in result["content"][0]["text"]


# ── Training mode ────────────────────────────────────────────────────────────


def test_a_training_run_drafts_changes_that_wait_for_approval(mcp_env):
    me = mcp_env()
    me.enable_training()
    # A published instruction gives the org a live main build: the run reads
    # from it, and the result must still report the run's own draft build.
    published = me.call("create_instruction", {
        "title": "Fiscal year", "text": "The fiscal year starts on February 1st; quarters follow it.",
        "scope": "global"})["result"]
    assert published["isError"] is False, published
    result, out = me.data("run_completion", {"prompt": "Document how we compute net revenue", "mode": "training"})

    assert result["isError"] is False, out
    assert out["status"] == "success" and out["answer"] == TRAINING_ANSWER
    training = out["training"]
    assert training["build_id"] and training["build_status"] in ("draft", "pending_approval")
    assert [i["title"] for i in training["instructions"]] == ["Net revenue"]
    assert training["review_url"] == out["report_url"]
    _, report = me.data("get_report", {"report_id": out["report_id"]})
    assert report.get("mode", "training") == "training"

    # Nothing is live until a person approves the build.
    _, listed = me.data("list_instructions", {})
    drafted = [i for i in listed["instructions"] if i["title"] == "Net revenue"]
    assert [i["status"] for i in drafted] == ["draft"], drafted

    # A follow-up on the report stays a training run; asking for chat there is refused.
    _, again = me.data("run_completion", {"prompt": "Anything else to document?", "report_id": out["report_id"]})
    assert "training" in again
    refused = me.call("run_completion", {"prompt": "x", "report_id": out["report_id"], "mode": "chat"})["result"]
    assert refused["isError"] is True and "training mode" in refused["content"][0]["text"]


def test_training_needs_the_org_flag_and_instruction_rights(mcp_env):
    admin = mcp_env()
    member = mcp_env()

    # Org flag off (it is on by default): refused, and no report is left behind.
    admin.enable_training(False)
    before = admin.data("list_reports", {})[1]["total"]
    off = admin.call("run_completion", {"prompt": "train", "mode": "training"})["result"]
    assert off["isError"] is True
    assert admin.data("list_reports", {})[1]["total"] == before

    admin.enable_training()
    _, chat = member.data("run_completion", {"prompt": "Which genre earns the most?"})
    assert chat["status"] == "success" and "training" not in chat
    denied = member.call("run_completion", {"prompt": "train", "mode": "training"})["result"]
    assert denied["isError"] is True

    # A chat report cannot be turned into a training run by a message.
    refused = admin.call("run_completion", {"prompt": "train", "report_id": chat["report_id"], "mode": "training"})
    assert refused["result"]["isError"] is True


def test_create_report_can_start_a_training_report(mcp_env):
    me = mcp_env()
    me.enable_training()
    _, created = me.data("create_report", {"title": "Teach revenue", "mode": "training"})
    assert created["mode"] == "training"
    _, plain = me.data("create_report", {"title": "Ask"})
    assert plain["mode"] == "chat"


def test_a_run_that_delegated_is_not_finished_until_the_turn_after_its_sub_agents(mcp_env):
    """A caller with nobody watching (an automation posting a ticket) needs the
    answer of the turn that runs when the sub-agents return. It used to get
    the first turn's "started, I will report back" with finished=true."""
    import asyncio
    from sqlalchemy import update
    from app.dependencies import async_session_maker
    from app.models.sub_agent import SubAgentWave, WAVE_DONE, WAVE_RUNNING, WAVE_STOPPED

    me = mcp_env()
    _, first = me.data("run_completion", {"prompt": "Run the workflow", "title": "Flow"})
    assert first["finished"] is True

    # A wave of sub-agents launched by that turn. Written directly: the
    # scripted model here cannot call delegate, and only the rows matter.
    async def wave(**values):
        async with async_session_maker() as db:
            if "id" not in values:
                row = SubAgentWave(organization_id=me.org_id, report_id=first["report_id"],
                                   parent_completion_id=first["completion_id"], status=WAVE_RUNNING, total=1, remaining=1)
                db.add(row)
                await db.commit()
                return str(row.id)
            wave_id = values.pop("id")
            await db.execute(update(SubAgentWave).where(SubAgentWave.id == wave_id).values(**values))
            await db.commit()

    wave_id = asyncio.run(wave())
    _, waiting = me.data("get_completion", {"completion_id": first["completion_id"], "wait_seconds": 1})
    assert waiting["finished"] is False and waiting["completion_id"] == first["completion_id"]

    # The sub-agents return: a machine turn is created and answered.
    _, second = me.data("run_completion", {"prompt": "results are in", "report_id": first["report_id"]})
    turns = me.client.get(f"/api/reports/{first['report_id']}/completions",
                          headers={"Authorization": f"Bearer {me.token}", "X-Organization-Id": me.org_id}).json()["completions"]
    event = [t for t in turns if t["role"] == "user"][-1]["id"]
    asyncio.run(wave(id=wave_id, status=WAVE_DONE, fan_in_completion_id=event, remaining=0))
    _, done = me.data("get_completion", {"completion_id": first["completion_id"], "wait_seconds": 5})
    assert done["finished"] is True and done["completion_id"] == second["completion_id"]

    # A wave someone stopped has no later turn: the run ends where it was.
    asyncio.run(wave(id=wave_id, status=WAVE_STOPPED, fan_in_completion_id=None))
    _, stopped = me.data("get_completion", {"completion_id": first["completion_id"], "wait_seconds": 1})
    assert stopped["finished"] is True and stopped["completion_id"] == first["completion_id"]


def test_the_blocking_completions_call_can_wait_for_sub_agent_turns(mcp_env):
    """POST /reports/{id}/completions answers when the turn ends, which for a
    turn that delegates is "started, I will report back". ?wait=sub_agents
    holds the answer until the turns the sub-agents cause are over, and says
    whether that happened within the time given."""
    import asyncio
    from sqlalchemy import update
    from app.dependencies import async_session_maker
    from app.models.sub_agent import SubAgentWave, WAVE_RUNNING, WAVE_STOPPED

    me = mcp_env()
    headers = {"Authorization": f"Bearer {me.token}", "X-Organization-Id": me.org_id}
    _, first = me.data("run_completion", {"prompt": "Run the workflow", "title": "Flow"})
    url = f"/api/reports/{first['report_id']}/completions"
    ask = {"prompt": {"content": "and then?", "mode": "chat"}}

    plain = me.client.post(url, json=ask, headers=headers)
    assert plain.status_code == 200 and "settled" not in plain.json()
    nothing_pending = me.client.post(url + "?wait=sub_agents", json=ask, headers=headers)
    assert nothing_pending.status_code == 200 and nothing_pending.json()["settled"] is True

    # A wave still running (written directly: the scripted model cannot delegate).
    async def wave(status):
        async with async_session_maker() as db:
            row = SubAgentWave(organization_id=me.org_id, report_id=first["report_id"],
                               parent_completion_id=first["completion_id"], status=status, total=1, remaining=1)
            db.add(row)
            await db.commit()
            return str(row.id)

    async def stop(wave_id):
        async with async_session_maker() as db:
            await db.execute(update(SubAgentWave).where(SubAgentWave.id == wave_id).values(status=WAVE_STOPPED))
            await db.commit()

    wave_id = asyncio.run(wave(WAVE_RUNNING))
    waiting = me.client.post(url + "?wait=sub_agents&wait_seconds=1", json=ask, headers=headers)
    assert waiting.status_code == 200 and waiting.json()["settled"] is False
    assert waiting.json()["completions"], "what has been said so far still comes back"
    asyncio.run(stop(wave_id))
    done = me.client.post(url + "?wait=sub_agents&wait_seconds=5", json=ask, headers=headers)
    assert done.json()["settled"] is True
