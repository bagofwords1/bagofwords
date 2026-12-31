"""A run keeps going when a best-effort write rolls the shared session back.

The rollback expires every ORM object the agent loop holds. The loop's rescue
has to reload all of them, or each retry fails on the same MissingGreenlet and
the user gets "Agent failed: greenlet_spawn ...". Only the LLM is faked.
"""
from pathlib import Path
import json

import pytest
from sqlalchemy import inspect

from tests.e2e.test_forced_build_turn import _Provider
from tests.fixtures.http import auth_headers

pytestmark = pytest.mark.e2e


@pytest.fixture
def provider(monkeypatch):
    from app.ai.llm.llm import LLM

    p = _Provider()

    async def _stream(self, prompt, **kwargs):
        yield "ok"

    monkeypatch.setattr(LLM, "inference_stream_v2", p.stream())
    monkeypatch.setattr(LLM, "inference_stream", _stream)
    monkeypatch.setattr(LLM, "inference", lambda self, prompt, *a, **k: "[]")
    return p


@pytest.fixture(params=["attached", "folder"])
def training_report(request, test_client, create_user, login_user, whoami, create_llm_provider_and_models,
                    create_data_source, upload_csv_file, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY_TEST", "dummy-local-provider-boundary")
    user = create_user()
    token = login_user(user["email"], user["password"])
    org_id = whoami(token)["organizations"][0]["id"]
    create_llm_provider_and_models(user_token=token, org_id=org_id)
    db_path = (Path(__file__).resolve().parent.parent / "config" / "chinook.sqlite").resolve()
    agent = create_data_source(name="Music store", type="sqlite", config={"database": str(db_path)},
                               credentials={}, user_token=token, org_id=org_id)
    headers = auth_headers(token, org_id)
    # A folder chat resolves its agents per run: they are not on the report, so
    # reloading the report does not bring them back.
    scope = {"data_sources": [agent["id"]]}
    if request.param == "folder":
        folder = test_client.post("/api/folders", headers=headers, json={"name": "Shop"}).json()["id"]
        r = test_client.put(f"/api/folders/items/agent/{agent['id']}/placement", headers=headers,
                            json={"parent_id": folder})
        assert r.status_code < 400, r.text
        scope = {"agent_folder_id": folder}
    r = test_client.post("/api/reports", headers=headers, json={"title": "Evals", "mode": "training", **scope})
    assert r.status_code == 200, r.text
    upload_csv_file(user_token=token, org_id=org_id, filename="notes.csv", report_id=r.json()["id"])
    return headers, r.json()["id"]


def _rollback_after(monkeypatch, tool_cls):
    """Roll the run's session back once, right after the tool's first call."""
    original = tool_cls.run_stream
    calls = []

    async def run_stream(self, tool_input, ctx):
        async for ev in original(self, tool_input, ctx):
            yield ev
        calls.append(1)
        if len(calls) == 1:
            await ctx["db"].rollback()

    monkeypatch.setattr(tool_cls, "run_stream", run_stream)
    return calls


@pytest.mark.parametrize("stream", [False, True])
def test_run_finishes_after_the_shared_session_rolls_back(test_client, provider, training_report, monkeypatch, stream):
    from app.ai.tools.implementations.list_eval_suites import ListEvalSuitesTool

    headers, report_id = training_report
    calls = _rollback_after(monkeypatch, ListEvalSuitesTool)
    provider.script = [
        ("tool", "list_eval_suites", {}),
        ("tool", "search_evals", {}),
        ("text", "All done."),
    ]
    url = f"/api/reports/{report_id}/completions"
    body = {"prompt": {"content": "Put my evals in one suite.", "mode": "training"}}
    if stream:
        with test_client.stream("POST", url, json={**body, "stream": True},
                                headers={**headers, "Accept": "text/event-stream"}) as resp:
            assert resp.status_code == 200
            for _ in resp.iter_lines():
                pass
    else:
        r = test_client.post(url, headers=headers, params={"background": False}, json=body)
        assert r.status_code == 200, r.text

    assert calls, "the rollback never happened"
    turn = [c for c in test_client.get(url, headers=headers).json()["completions"] if c["role"] == "system"][-1]
    blob = json.dumps(turn, default=str)
    assert turn["status"] == "success", blob[:3000]
    later = [b["tool_execution"] for b in turn["completion_blocks"]
             if (b.get("tool_execution") or {}).get("tool_name") == "search_evals"]
    assert [t["status"] for t in later] == ["success"], blob[:3000]


@pytest.mark.parametrize("training_report", ["folder"], indirect=True)
def test_moving_folder_evals_is_refused_without_breaking_the_run(test_client, provider, training_report, caplog):
    """Folder evals keep their suite. The refusal reaches the model per case."""
    headers, report_id = training_report
    folder_id = test_client.get(f"/api/reports/{report_id}", headers=headers).json()["agent_folder_id"]
    url = f"/api/reports/{report_id}/completions"

    def ask(content):
        r = test_client.post(url, headers=headers, params={"background": False},
                             json={"prompt": {"content": content, "mode": "training"}})
        assert r.status_code == 200, r.text
        turn = [c for c in test_client.get(url, headers=headers).json()["completions"] if c["role"] == "system"][-1]
        assert turn["status"] == "success", json.dumps(turn, default=str)[:3000]
        return [b["tool_execution"] for b in turn["completion_blocks"] if b.get("tool_execution")]

    provider.script = [
        ("tool", "create_eval", {
            "name": f"Case {i}", "destination": "folder", "folder_id": folder_id,
            "prompt": {"content": f"Question {i}"},
            "expectations": {"rules": [{"type": "tool.calls", "tool": "create_data", "min_calls": 1}]},
        }) for i in range(2)
    ] + [("text", "Created.")]
    case_ids = [t["result_json"]["case_id"] for t in ask("Create two evals for this folder.")]

    provider.script = [None] * len(provider.offered) + [
        ("tool", "move_evals", {"case_ids": case_ids, "suite_name": "All evals", "create_if_missing": True}),
        ("text", "Folder evals stay in the folder."),
    ]
    moves = ask("Put them under a single suite.")
    assert [t["tool_name"] for t in moves] == ["move_evals"]
    rejected = moves[0]["result_json"]["rejected"]
    assert {r["case_id"]: r["reason"] for r in rejected} == {cid: "folder_suite" for cid in case_ids}
    assert "loop iteration" not in caplog.text, "the run crashed and had to be rescued"


@pytest.mark.asyncio
@pytest.mark.parametrize("training_report", ["attached"], indirect=True)
async def test_reload_restores_agents_and_drops_only_deleted_ones(training_report):
    from sqlalchemy import select

    from app.ai.agent_v2 import AgentV2
    from app.dependencies import async_session_maker
    from app.models.data_source import DataSource
    from app.models.report import Report

    _, report_id = training_report
    async with async_session_maker() as db:
        report = (await db.execute(select(Report).where(Report.id == report_id))).scalar_one()
        kept = report.data_sources[0]
        deleted = DataSource(name="Removed agent", organization_id=kept.organization_id)
        db.add(deleted)
        await db.commit()
        await db.refresh(deleted)

        agent = AgentV2.__new__(AgentV2)
        for name in ("organization", "organization_settings", "head_completion", "system_completion",
                     "current_execution", "widget", "step", "model", "small_model", "_fallback_controller"):
            setattr(agent, name, None)
        agent.db, agent.report = db, report
        shared = agent.data_sources = [kept, deleted]

        async with async_session_maker() as other:
            await other.delete(await other.get(DataSource, deleted.id))
            await other.commit()
        await db.rollback()
        assert inspect(kept).expired_attributes

        await agent._reload_expired_run_state()

        assert agent.data_sources is shared
        # Plain attribute reads, as the loop does them: no await, no lazy load.
        assert [d.name for d in shared] == ["Music store"]
        assert [c.name for c in shared[0].connections]
        assert [f.filename for f in report.files] == ["notes.csv"]


@pytest.mark.parametrize("training_report", ["attached"], indirect=True)
def test_a_provider_failure_followed_by_a_broken_session_names_the_provider(
    test_client, provider, training_report, monkeypatch
):
    """The provider refuses the call, then every retry finds the database
    session unusable. The person is told about the provider, never about the
    session, and the conversation goes on afterwards."""
    from sqlalchemy.exc import PendingRollbackError

    from app.ai.context import ContextHub

    headers, report_id = training_report
    url = f"/api/reports/{report_id}/completions"

    def ask():
        test_client.post(url, headers=headers, params={"background": False},
                         json={"prompt": {"content": "Hello", "mode": "training"}})
        return [c for c in test_client.get(url, headers=headers).json()["completions"] if c["role"] == "system"][-1]

    refresh = ContextHub.refresh_warm

    async def broken_after_the_refusal(self, *args, **kwargs):
        if provider.offered:
            raise PendingRollbackError("This Session's transaction has been rolled back")
        return await refresh(self, *args, **kwargs)

    provider.script = [("fail", "Error code: 500 - the model is overloaded")]
    with monkeypatch.context() as m:
        m.setattr(ContextHub, "refresh_warm", broken_after_the_refusal)
        failed = ask()
    assert failed["status"] == "error"
    text = json.dumps(failed["completion"])
    assert "the model is overloaded" in text and "Session" not in text, text

    assert ask()["status"] == "success"


@pytest.mark.parametrize("training_report", ["attached"], indirect=True)
def test_a_database_failure_is_not_shown_verbatim(test_client, provider, training_report, monkeypatch):
    from sqlalchemy.exc import PendingRollbackError

    from app.ai.agent_v2 import AgentV2

    async def crash(self, *args, **kwargs):
        raise PendingRollbackError("This Session's transaction has been rolled back")

    headers, report_id = training_report
    url = f"/api/reports/{report_id}/completions"
    monkeypatch.setattr(AgentV2, "main_execution", crash)
    test_client.post(url, headers=headers, params={"background": False},
                     json={"prompt": {"content": "Hello", "mode": "training"}})
    turn = [c for c in test_client.get(url, headers=headers).json()["completions"] if c["role"] == "system"][-1]
    assert turn["status"] == "error"
    assert turn["completion"]["content"] and "Session" not in turn["completion"]["content"]


@pytest.mark.parametrize("training_report", ["attached"], indirect=True)
def test_an_answer_cut_midway_ends_with_the_reason(test_client, provider, training_report, monkeypatch):
    """The transcript is rebuilt in the background. One that is still being
    written when the turn fails must not replace the reason."""
    import asyncio

    from app.project_manager import ProjectManager

    commit, save_message = ProjectManager._commit_with_timeout, ProjectManager.update_message
    reason_saved, rebuilt = asyncio.Event(), asyncio.Event()

    async def wait(event):
        try:
            await asyncio.wait_for(event.wait(), timeout=0.3)
        except asyncio.TimeoutError:
            pass

    async def commit_after_the_reason(self, db, label="commit"):
        if label == "rebuild_completion_from_blocks":
            await wait(reason_saved)  # runs out when the turn waits for the rebuild, as it should
        await commit(self, db, label)
        if label == "rebuild_completion_from_blocks":
            rebuilt.set()

    async def save_then_let_the_rebuild_land(self, *args, **kwargs):
        saved = await save_message(self, *args, **kwargs)
        rebuilt.clear()
        reason_saved.set()
        await wait(rebuilt)
        return saved

    monkeypatch.setattr(ProjectManager, "_commit_with_timeout", commit_after_the_reason)
    monkeypatch.setattr(ProjectManager, "update_message", save_then_let_the_rebuild_land)
    headers, report_id = training_report
    url = f"/api/reports/{report_id}/completions"
    provider.script = [("cut", "Here is half an ans")] * 6
    test_client.post(url, headers=headers, params={"background": False},
                     json={"prompt": {"content": "Hello", "mode": "training"}})
    turn = [c for c in test_client.get(url, headers=headers).json()["completions"] if c["role"] == "system"][-1]
    assert turn["status"] == "error"
    content = turn["completion"]["content"]
    assert content and "half an ans" not in content, json.dumps(turn, default=str)[:3000]
