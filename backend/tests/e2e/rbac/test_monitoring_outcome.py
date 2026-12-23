"""What monitoring says a call and a run achieved, as the AI's bow source and
the trace read it.

A call can be recorded as a success and still have failed (its result is an
error body) or brought nothing back. ``tool.outcome`` says ok / empty / error
for every call; a run's ``outcome`` is the judge's verdict when it gave one,
else a rule from its steps. The trace marks a call failed only when that was
decided as the call finished; outcomes the backfill wrote for old calls feed
queries but never change an old trace. The chat view never changes.
Every read stays inside the caller's monitoring scope.
"""
import asyncio
import os
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, text

pytestmark = pytest.mark.e2e

NOW = datetime.utcnow().replace(microsecond=0)

ERROR_BODY = {"preview": {"status": "error", "code": f"E{uuid.uuid4().hex[:4]}", "message": "upstream timed out"}}
ROWS = {"data": {"rows": [[1], [2]]}, "row_count": 2}
NO_ROWS = {"data": {"rows": []}, "row_count": 0}
TU = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


def _tool(name, status="success", result=None, error=None):
    return {"name": name, "status": status, "result_json": result, "error": error}


@pytest.fixture
def world(bootstrap_admin, invite_user_to_org, sqlite_data_source, grant_resource, create_report,
          seed_agent_executions, rollup_agent_executions):
    admin = bootstrap_admin("admin")
    org_id = admin["org_id"]
    ds_a = sqlite_data_source(name=f"alpha-{uuid.uuid4().hex[:4]}", user_token=admin["token"], org_id=org_id)
    ds_b = sqlite_data_source(name=f"beta-{uuid.uuid4().hex[:4]}", user_token=admin["token"], org_id=org_id)
    manager_b = invite_user_to_org(org_id=org_id, admin_token=admin["token"])
    grant_resource(resource_type="data_source", resource_id=ds_b["id"], principal_type="user",
                   principal_id=manager_b["user_id"], permissions=["manage"], user_token=admin["token"], org_id=org_id)
    r_a = create_report(title="Alpha only", user_token=admin["token"], org_id=org_id, data_sources=[ds_a["id"]])
    r_b = create_report(title="Beta only", user_token=admin["token"], org_id=org_id, data_sources=[ds_b["id"]])
    answer = f"There were {uuid.uuid4().int % 900 + 100} late orders last week."

    def run(prompt, hours, **kw):
        return dict(user_id=admin["user_id"], prompt=prompt, created_at=NOW - timedelta(hours=hours),
                    status="success", **kw)

    mixed, judged, traced = seed_agent_executions(org_id, r_b["id"], [
        # Four steps: rows, an error body recorded as success, a failed call, no rows.
        run("beta mixed", 5, tools=[_tool("create_data", result=ROWS), _tool("execute_mcp", result=ERROR_BODY),
                                    _tool("execute_mcp", status="error", error="boom"),
                                    _tool("create_data", result=NO_ROWS)]),
        # Clean steps, but the judge read the answer and found it did not answer.
        run("beta judged", 4, tools=[_tool("create_data", result=ROWS)], judge={"answered": "unanswered"}),
        # A run as the trace and the chat show it: steps are planner decisions.
        run("beta traced", 3, decisions=[
            {"tool": "execute_mcp", "result_json": ERROR_BODY, "token_usage": TU},
            {"tool": "create_data", "result_json": ROWS, "token_usage": TU},
            {"token_usage": TU, "content": answer}]),
    ])
    alpha = seed_agent_executions(org_id, r_a["id"], [
        run("alpha secret", 2, tools=[_tool("execute_mcp", result=ERROR_BODY)],
            decisions=[{"token_usage": TU, "content": "alpha secret answer"}])])[0]
    rollup_agent_executions()
    return {"org_id": org_id, "admin": admin, "manager_b": manager_b,
            "runs": {"mixed": mixed, "judged": judged, "traced": traced, "alpha": alpha},
            "reports": {"b": r_b["id"], "a": r_a["id"]}, "answer": answer}


def _service(world, actor, request, after=None):
    from app.models.organization import Organization
    from app.models.user import User
    from app.services.bow_source_service import BowSourceService
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    async def go():
        url = os.environ["TEST_DATABASE_URL"].replace("sqlite://", "sqlite+aiosqlite://", 1).replace(
            "postgresql://", "postgresql+asyncpg://", 1)
        engine = create_async_engine(url)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                if after:
                    return await after(db)
                user = await db.get(User, world[actor]["user_id"])
                org = await db.get(Organization, world["org_id"])
                return await BowSourceService().query(db, org, user, request)
        finally:
            await engine.dispose()
    return asyncio.run(go())


def _sql(statement, **params):
    url = os.environ["TEST_DATABASE_URL"].replace("sqlite+aiosqlite:", "sqlite:").replace("postgresql+asyncpg:", "postgresql:")
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            result = conn.execute(text(statement), params)
            return result.fetchall() if result.returns_rows else None
    finally:
        engine.dispose()


def _headers(world, actor):
    return {"Authorization": f"Bearer {world[actor]['token']}", "X-Organization-Id": world["org_id"]}


@pytest.mark.parametrize("actor", ["admin", "manager_b"])
def test_outcome_finds_the_error_bodies_status_misses(world, actor):
    mixed = world["runs"]["mixed"]
    calls = _service(world, actor, {"dataset": "tool_calls", "query": "tool.outcome:error"})
    assert world["runs"]["alpha"] not in set(calls.run_id) or actor == "admin"
    mine = calls[calls.run_id == mixed]
    # Both failures: the error body recorded as success and the failed call.
    assert sorted(mine.status) == ["error", "success"]
    by_status = _service(world, actor, {"dataset": "tool_calls", "query": "tool.status:error"})
    assert list(by_status[by_status.run_id == mixed].status) == ["error"]


def test_a_manager_never_sees_another_agents_calls_by_outcome(world):
    for q in ("tool.outcome:error", "tool.outcome:empty", "tool.outcome:ok", "NOT tool.outcome:ok"):
        calls = _service(world, "manager_b", {"dataset": "tool_calls", "query": q})
        assert world["runs"]["alpha"] not in set(calls.run_id), q
    admin = _service(world, "admin", {"dataset": "tool_calls", "query": "tool.outcome:error"})
    assert world["runs"]["alpha"] in set(admin.run_id)


def test_every_step_of_a_run_has_its_outcome_in_order(world):
    calls = _service(world, "manager_b", {"dataset": "tool_calls", "query": "",
                                         "columns": ["run_id", "tool", "outcome"]})
    mine = calls[calls.run_id == world["runs"]["mixed"]]
    assert list(mine.outcome) == ["ok", "error", "error", "empty"]


def test_run_outcome_is_the_judges_verdict_else_the_steps(world):
    runs = _service(world, "manager_b", {"dataset": "runs", "columns": [
        "run_id", "outcome", "outcome_source", "error_step_count", "empty_step_count"]}).set_index("run_id")
    mixed, judged = runs.loc[world["runs"]["mixed"]], runs.loc[world["runs"]["judged"]]
    assert (mixed.outcome, mixed.outcome_source, mixed.error_step_count, mixed.empty_step_count) == \
        ("partial", "rules", 2, 1)
    assert (judged.outcome, judged.outcome_source) == ("unanswered", "judge")
    # traced failed once, then a later step returned rows: it recovered.
    filtered = _service(world, "manager_b", {"dataset": "runs", "query": "outcome:partial"})
    assert set(filtered.run_id) == {world["runs"]["mixed"]}
    assert runs.loc[world["runs"]["traced"], "outcome"] == "answered"


def test_status_on_tool_calls_comes_with_a_note_and_runs_unchanged(world):
    noted = _service(world, "manager_b", {"dataset": "tool_calls", "query": "status:success"})
    assert "tool.outcome:" in noted.attrs.get("bow_notice", "")
    # status: still means the run's status: every call of the successful runs.
    assert len(noted[noted.run_id == world["runs"]["mixed"]]) == 4
    for request in ({"dataset": "tool_calls", "query": "tool.status:error"},
                    {"dataset": "runs", "query": "status:success"}):
        assert not _service(world, "manager_b", request).attrs.get("bow_notice")


def test_the_answer_column_holds_the_runs_answer_inside_scope(world):
    admin = _service(world, "admin", {"dataset": "runs", "columns": ["run_id", "answer"]}).set_index("run_id")
    assert admin.loc[world["runs"]["traced"], "answer"] == world["answer"]
    assert admin.loc[world["runs"]["alpha"], "answer"] == "alpha secret answer"
    manager = _service(world, "manager_b", {"dataset": "runs", "columns": ["run_id", "answer"]})
    assert world["runs"]["alpha"] not in set(manager.run_id)
    assert world["answer"] in set(manager.answer)


def test_derived_columns_cannot_be_grouped(world):
    with pytest.raises(ValueError, match="answer"):
        _service(world, "admin", {"dataset": "runs", "group_by": ["answer"],
                                  "metrics": [{"op": "count", "name": "n"}]})


def _trace_steps(test_client, world, actor="admin"):
    resp = test_client.get(f"/api/console/agent_executions/{world['runs']['traced']}", headers=_headers(world, actor))
    assert resp.status_code == 200, resp.text
    return [b["tool_execution"]["status"] for b in resp.json()["completion_blocks"] if b.get("tool_execution")]


def _chat_steps(test_client, world):
    resp = test_client.get(f"/api/reports/{world['reports']['b']}/completions", headers=_headers(world, "admin"))
    assert resp.status_code == 200, resp.text
    out = []
    for c in resp.json()["completions"]:
        for b in c.get("completion_blocks") or []:
            if b.get("tool_execution"):
                out.append(b["tool_execution"]["status"])
    return out


@pytest.mark.parametrize("actor", ["admin", "manager_b"])
def test_trace_marks_a_failed_body_failed_and_the_chat_does_not_change(test_client, world, actor):
    assert _trace_steps(test_client, world, actor) == ["error", "success"]
    assert _chat_steps(test_client, world) == ["success", "success"]


def test_backfilled_outcomes_feed_queries_but_leave_old_traces_alone(test_client, world):
    from app.services.step_outcome import backfill_recent

    traced = world["runs"]["traced"]
    # As before this feature: calls without an outcome.
    _sql("UPDATE tool_executions SET outcome = NULL, outcome_source = NULL WHERE agent_execution_id = :r", r=traced)
    assert _trace_steps(test_client, world) == ["success", "success"]

    done = _service(world, "admin", None, after=lambda db: backfill_recent(db, days=30, organization_id=world["org_id"]))
    assert done["calls"] == 2
    rows = _sql("SELECT outcome, outcome_source FROM tool_executions WHERE agent_execution_id = :r "
                "ORDER BY started_at", r=traced)
    assert [tuple(r) for r in rows] == [("error", "backfill"), ("ok", "backfill")]
    assert _trace_steps(test_client, world) == ["success", "success"]
    calls = _service(world, "admin", {"dataset": "tool_calls", "query": "tool.outcome:error"})
    assert traced in set(calls.run_id)
    # Re-running finds nothing left to do.
    again = _service(world, "admin", None, after=lambda db: backfill_recent(db, days=30, organization_id=world["org_id"]))
    assert again["calls"] == 0


def _snapshot(run_id, view):
    from sqlalchemy.orm import Session
    from app.models.context_snapshot import ContextSnapshot
    url = os.environ["TEST_DATABASE_URL"].replace("sqlite+aiosqlite:", "sqlite:").replace("postgresql+asyncpg:", "postgresql:")
    engine = create_engine(url)
    try:
        with Session(engine) as session:
            session.add(ContextSnapshot(agent_execution_id=run_id, kind="initial", context_view_json=view))
            session.commit()
    finally:
        engine.dispose()


def test_instructions_loaded_lists_what_the_run_was_given(world):
    title = f"Routing rule {uuid.uuid4().hex[:5]}"
    untitled = f"Prefer the {uuid.uuid4().hex[:6]} table for totals"
    # As agent_v2 writes snapshots today, and as older ones held them.
    _snapshot(world["runs"]["traced"], {"static": {"instructions": None}, "instructions_usage": [
        {"id": "i1", "title": title, "text": "long body"},
        {"id": "i2", "text": untitled + "\nsecond line"}]})
    _snapshot(world["runs"]["mixed"], {"static": {"instructions": {"items": [{"id": "i3", "title": title, "text": "x"}]}}})
    runs = _service(world, "manager_b", {"dataset": "runs", "columns": ["run_id", "instructions_loaded"]}).set_index("run_id")
    assert list(runs.loc[world["runs"]["traced"], "instructions_loaded"]) == [title, untitled]
    assert list(runs.loc[world["runs"]["mixed"], "instructions_loaded"]) == [title]
    assert list(runs.loc[world["runs"]["judged"], "instructions_loaded"]) == []


def _hint(world, actor, mode="chat", bow=None):
    from sqlalchemy import select
    from app.data_sources.clients.bow_client import monitoring_hint
    from app.models.organization import Organization
    from app.models.organization_settings import OrganizationSettings
    from app.models.user import User

    async def go(db):
        user = await db.get(User, world[actor]["user_id"])
        org = await db.get(Organization, world["org_id"])
        settings = (await db.execute(select(OrganizationSettings).where(
            OrganizationSettings.organization_id == world["org_id"]))).scalars().first()
        return await monitoring_hint(db, org, user, mode, {"bow": bow} if bow else {}, settings)
    return _service(world, actor, None, after=go)


@pytest.fixture
def member(world, invite_user_to_org):
    world["member"] = invite_user_to_org(org_id=world["org_id"], admin_token=world["admin"]["token"])
    return world


def test_regular_chat_points_monitoring_users_to_training(member, update_organization_settings):
    world = member
    update_organization_settings(config={"enable_training_mode": {"value": True}},
                                 user_token=world["admin"]["token"], org_id=world["org_id"])
    for actor in ("admin", "manager_b"):
        assert "<monitoring_access>" in (_hint(world, actor) or ""), actor
    # No monitoring access: nothing about it, no hint of what exists, and no
    # "access denied" written for a member who only sent a chat message.
    denied = lambda: len(_sql("SELECT id FROM audit_logs WHERE user_id = :u AND action = 'access.denied'",
                              u=world["member"]["user_id"]))
    before = denied()
    assert _hint(world, "member") is None
    assert denied() == before
    # Already where the data is.
    assert _hint(world, "admin", mode="training") is None
    assert _hint(world, "admin", mode="subagent") is None

    class _HistoryClient:
        _allow_history = True
    assert _hint(world, "admin", bow=_HistoryClient()) is None


def test_no_pointer_when_the_org_turned_training_off(member, update_organization_settings):
    world = member
    update_organization_settings(config={"enable_training_mode": {"value": False}},
                                 user_token=world["admin"]["token"], org_id=world["org_id"])
    for actor in ("admin", "manager_b", "member"):
        assert _hint(world, actor) is None, actor


@pytest.mark.parametrize("query,suggestion", [("tool.outcom:error", "tool.outcome"), ("statu:error", "status")])
def test_a_misspelled_key_comes_back_with_the_fix(world, query, suggestion):
    with pytest.raises(ValueError) as exc:
        _service(world, "manager_b", {"dataset": "tool_calls", "query": query})
    assert suggestion in str(exc.value) and "Did you mean" in str(exc.value)


def test_a_bad_value_names_the_allowed_ones(world):
    with pytest.raises(ValueError) as exc:
        _service(world, "manager_b", {"dataset": "tool_calls", "query": "tool.outcome:failed"})
    assert all(v in str(exc.value) for v in ("ok", "empty", "error"))


def test_step_connection_names_name_the_connection_each_call_read(world, seed_agent_executions, rollup_agent_executions):
    ds_b = world["ds_b"]["id"] if "ds_b" in world else None
    rows = _sql("SELECT dc.connection_id, ct.name, c.name FROM domain_connection dc "
                "JOIN connection_tables ct ON ct.connection_id = dc.connection_id "
                "JOIN connections c ON c.id = dc.connection_id "
                "WHERE dc.data_source_id = (SELECT data_source_id FROM report_data_source_association WHERE report_id = :r LIMIT 1)",
                r=world["reports"]["b"])
    assert rows, "the beta agent's connection has tables"
    conn_id, table, conn_name = rows[0]
    agent = _sql("SELECT data_source_id FROM report_data_source_association WHERE report_id = :r", r=world["reports"]["b"])[0][0]
    run = seed_agent_executions(world["org_id"], world["reports"]["b"], [dict(
        user_id=world["admin"]["user_id"], prompt="beta fallback", created_at=NOW - timedelta(hours=1), status="success",
        tools=[{"name": "execute_mcp", "status": "error", "error": "timeout", "arguments": {"connection_id": conn_id}},
               {"name": "create_data", "status": "success", "result_json": ROWS,
                "arguments": {"tables_by_source": [{"data_source_id": agent, "tables": [table]}]}},
               {"name": "create_data", "status": "success", "result_json": ROWS,
                "arguments": {"tables_by_source": [{"data_source_id": agent, "tables": ["no_such_table"]}]}}])])[0]
    rollup_agent_executions()
    calls = _service(world, "manager_b", {"dataset": "tool_calls", "query": f"run_id:{run}",
                                         "columns": ["tool", "outcome", "step_connection_names", "step_number"]})
    assert [list(v) for v in calls.step_connection_names] == [[conn_name], [conn_name], []]
    assert list(calls.step_number) == [1, 2, 3]
    # Positions count the whole run, also when the query returns only some calls.
    later = _service(world, "manager_b", {"dataset": "tool_calls", "query": f"run_id:{run} tool:create_data",
                                         "columns": ["step_number"]})
    assert list(later.step_number) == [2, 3]



@pytest.mark.parametrize("steps,expected", [
    # A fallback that brought rows back: the request was answered.
    ([("execute_mcp", "error", None), ("create_data", "success", ROWS)], "answered"),
    ([("execute_mcp", "success", NO_ROWS), ("execute_mcp", "success", ROWS)], "answered"),
    # The fallback came back empty too, or the failure came last.
    ([("execute_mcp", "error", None), ("create_data", "success", NO_ROWS)], "partial"),
    ([("create_data", "success", ROWS), ("execute_mcp", "success", ERROR_BODY)], "partial"),
    # A later step that holds no rows (a message) is no recovery.
    ([("execute_mcp", "error", None), ("clarify", "success", {"message": "which order?"})], "partial"),
])
def test_a_failure_made_up_for_by_a_later_step_does_not_make_the_run_partial(
        world, seed_agent_executions, rollup_agent_executions, steps, expected):
    run = seed_agent_executions(world["org_id"], world["reports"]["b"], [dict(
        user_id=world["admin"]["user_id"], prompt="beta recovery", created_at=NOW - timedelta(minutes=30),
        status="success", tools=[_tool(n, status=st, result=r, error="boom" if st == "error" else None)
                                 for n, st, r in steps])])[0]
    rollup_agent_executions()
    runs = _service(world, "manager_b", {"dataset": "runs", "query": f"run_id:{run}",
                                        "columns": ["outcome", "outcome_source"]})
    assert (runs.outcome[0], runs.outcome_source[0]) == (expected, "rules")


def test_an_upgrade_fills_recent_outcomes_on_start_with_no_manual_step(world, monkeypatch):
    """Calls recorded before outcomes existed get one from the server's own
    startup pass: no one has to run the backfill script. A later start finds
    nothing to do."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.services.diagnosis import sweep

    mixed = world["runs"]["mixed"]
    # As an older version left them: calls and the run without an outcome.
    _sql("UPDATE tool_executions SET outcome = NULL, outcome_source = NULL, agent_ids = NULL "
         "WHERE agent_execution_id = :r", r=mixed)
    _sql("UPDATE agent_executions SET outcome = NULL, outcome_source = NULL WHERE id = :r", r=mixed)
    monkeypatch.setattr(sweep, "INITIAL_DELAY_SECONDS", 0)
    monkeypatch.setattr(sweep, "PAUSE_SECONDS", 0)
    url = os.environ["TEST_DATABASE_URL"].replace("sqlite://", "sqlite+aiosqlite://", 1).replace(
        "postgresql://", "postgresql+asyncpg://", 1)

    async def start():
        engine = create_async_engine(url)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            await sweep._guarded(factory)  # what start_background_sweep runs on boot
            return await sweep.run_outcome_backfill(factory, pause_seconds=0)  # the next boot
        finally:
            await engine.dispose()
    again = asyncio.run(start())

    rows = _sql("SELECT outcome, outcome_source FROM tool_executions WHERE agent_execution_id = :r "
                "ORDER BY started_at", r=mixed)
    assert [r[0] for r in rows] == ["ok", "error", "error", "empty"]
    assert {r[1] for r in rows} == {"backfill"}
    run = _sql("SELECT outcome, step_error_count, step_empty_count FROM agent_executions WHERE id = :r", r=mixed)[0]
    assert tuple(run) == ("partial", 2, 1)
    assert again == {"calls": 0, "runs": 0}


def test_the_startup_pass_reads_only_the_recent_window(world, monkeypatch):
    from app.services.diagnosis import sweep
    assert sweep.OUTCOME_DAYS == 30
    old = world["runs"]["judged"]
    _sql("UPDATE tool_executions SET outcome = NULL, outcome_source = NULL, created_at = :t "
         "WHERE agent_execution_id = :r", r=old, t=NOW - timedelta(days=45))
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    url = os.environ["TEST_DATABASE_URL"].replace("sqlite://", "sqlite+aiosqlite://", 1).replace(
        "postgresql://", "postgresql+asyncpg://", 1)

    async def go():
        engine = create_async_engine(url)
        try:
            return await sweep.run_outcome_backfill(async_sessionmaker(engine, expire_on_commit=False), pause_seconds=0)
        finally:
            await engine.dispose()
    asyncio.run(go())
    assert _sql("SELECT outcome FROM tool_executions WHERE agent_execution_id = :r", r=old)[0][0] is None
