"""Looking up one thing by its id from the chat, as a user who investigates
monitoring data does: a run, a reply, a tool call, a file a call saved.

The ids a user has are the ones the Trace and the links show. Each of them
finds what it names, from a key (call_id:, completion_id: ...) or pasted bare
into the query. A query that matches nothing says what it searched, so the
answer can name the reason instead of claiming the item does not exist. A
call's full result reads per call, as its Trace shows it; memory stays private
to its owner. Every read stays inside the caller's monitoring scope.
"""
import asyncio
import os
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, text

pytestmark = pytest.mark.e2e

NOW = datetime.utcnow().replace(microsecond=0)


def _tool(name, **kw):
    return {"name": name, **kw}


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

    ids = {k: str(uuid.uuid4()) for k in ("file", "object", "alpha_file", "other_file")}
    # The remote server's message sits past the 500 characters output_preview keeps.
    message = f"Querying failed: lot {uuid.uuid4().hex[:6]} not found"
    mcp_result = {"success": True, "preview": {"padding": "x" * 900, "message": message}}
    secret = f"my private note {uuid.uuid4().hex[:6]}"

    def run(prompt, hours, **kw):
        return dict(user_id=admin["user_id"], prompt=prompt, created_at=NOW - timedelta(hours=hours),
                    status="success", **kw)

    lookup, memory, other = seed_agent_executions(org_id, r_b["id"], [
        run("which lot is in process 4958", 5, tools=[
            _tool("search_agents", result_json={"agents": []}),
            _tool("execute_mcp", arguments={"tool": "get_lot", "args": {"object_id": ids["object"]}},
                  result_json=mcp_result,
                  summary=f"Executed 'get_lot' → saved as lot.json, file_id={ids['file']}. It holds 0 records."),
            _tool("create_data", result_json={"data": {"rows": [[1]]}, "row_count": 1}),
        ]),
        run("remember this", 4, tools=[
            _tool("create_memory", arguments={"text": secret, "title": "note"},
                  result_json={"success": True, "entry": {"text": secret}}, summary=f"Saved: {secret}"),
        ]),
        run("another question", 3, tools=[
            _tool("execute_mcp", summary=f"Executed 'list' → saved as l.json, file_id={ids['other_file']}."),
        ]),
    ])
    alpha = seed_agent_executions(org_id, r_a["id"], [
        run("alpha question", 2, tools=[
            _tool("execute_mcp", summary=f"Executed 'x' → saved as a.json, file_id={ids['alpha_file']}.")]),
    ])[0]
    rollup_agent_executions()
    by_tool = {}
    for run_id, call_id, tool in _sql(
            "select agent_execution_id, id, tool_name from tool_executions where agent_execution_id in "
            "(:a, :b, :c, :d)", a=lookup, b=memory, c=other, d=alpha):
        by_tool[(run_id, tool)] = call_id
    completions = {r[0]: (r[1], r[2]) for r in _sql(
        "select ae.id, ae.completion_id, c.parent_id from agent_executions ae "
        "join completions c on c.id = ae.completion_id where ae.id = :a", a=lookup)}
    return {"org_id": org_id, "admin": admin, "manager_b": manager_b, "ids": ids, "message": message,
            "secret": secret, "runs": {"lookup": lookup, "memory": memory, "other": other, "alpha": alpha},
            "mcp_call": by_tool[(lookup, "execute_mcp")], "memory_call": by_tool[(memory, "create_memory")],
            "alpha_call": by_tool[(alpha, "execute_mcp")],
            "reply": completions[lookup][0], "user_message": completions[lookup][1],
            "reports": {"b": r_b["id"], "a": r_a["id"]}}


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


def _calls(world, actor, query, **kw):
    return _service(world, actor, {"dataset": "tool_calls", "query": query,
                                   "columns": kw.pop("columns", ["call_id", "run_id", "tool"]), **kw})


def _runs(world, actor, query):
    return _service(world, actor, {"dataset": "runs", "query": query, "columns": ["run_id"]})


# --- an id finds what it names ---------------------------------------------

@pytest.mark.parametrize("actor", ["admin", "manager_b"])
def test_a_pasted_call_id_returns_that_call(world, actor):
    """The tool execution id the Trace shows, pasted bare or as call_id:."""
    for query in (world["mcp_call"], f"call_id:{world['mcp_call']}", world["mcp_call"].upper()):
        calls = _calls(world, actor, query)
        assert list(calls.call_id) == [world["mcp_call"]], query


@pytest.mark.parametrize("key", ["", "completion_id:"])
def test_the_reply_and_the_user_message_both_name_the_run(world, key):
    for completion in (world["reply"], world["user_message"]):
        runs = _runs(world, "manager_b", f"{key}{completion}")
        assert list(runs.run_id) == [world["runs"]["lookup"]], completion


def test_the_row_shows_both_ids_a_completion_search_matched(world):
    """Found by the user message's id, the row must show that id too, or the
    reader compares it with completion_id (the reply) and calls it no match."""
    row = _service(world, "admin", {"dataset": "runs", "query": f"completion_id:{world['user_message']}",
                                    "columns": ["run_id", "completion_id", "user_message_id"]}).iloc[0]
    assert (row.completion_id, row.user_message_id) == (world["reply"], world["user_message"])
    grouped = _service(world, "admin", {"dataset": "runs", "query": f"run_id:{world['runs']['lookup']}",
                                        "group_by": ["user_message_id"], "metrics": [{"op": "count", "name": "n"}]})
    assert grouped.set_index("user_message_id").n.to_dict() == {world["user_message"]: 1}


def test_a_run_or_conversation_id_returns_all_its_calls(world):
    run = world["runs"]["lookup"]
    for query in (run, f"run_id:{run}"):
        assert sorted(_calls(world, "admin", query).tool) == ["create_data", "execute_mcp", "search_agents"], query
    report = _runs(world, "admin", world["reports"]["b"])
    assert set(report.run_id) == {world["runs"]["lookup"], world["runs"]["memory"], world["runs"]["other"]}


def test_a_file_or_object_id_finds_the_call_that_saved_or_used_it(world):
    for found in (world["ids"]["file"], world["ids"]["object"]):
        assert list(_calls(world, "manager_b", found).call_id) == [world["mcp_call"]], found
        assert list(_runs(world, "manager_b", found).run_id) == [world["runs"]["lookup"]], found


def test_several_ids_with_or_find_each_one(world):
    q = f"({world['ids']['file']} OR {world['ids']['other_file']})"
    assert set(_runs(world, "admin", q).run_id) == {world["runs"]["lookup"], world["runs"]["other"]}


def test_an_id_never_reaches_past_the_callers_scope(world):
    """A manager pasting another agent's call or file id gets nothing back,
    the same answer as for an id that does not exist."""
    for hidden in (world["alpha_call"], world["ids"]["alpha_file"], world["runs"]["alpha"]):
        assert _calls(world, "manager_b", hidden).empty, hidden
        assert _runs(world, "manager_b", hidden).empty, hidden
    assert list(_calls(world, "admin", world["alpha_call"]).call_id) == [world["alpha_call"]]


def test_the_console_search_keeps_its_meaning_for_bare_words(world):
    """The monitoring screen is unchanged: a bare id there still searches the
    prompt and the error messages only."""
    from app.services.diagnosis.compiler import CompileContext, compile_query
    from app.services.diagnosis.grammar import parse
    ast = parse(world["mcp_call"]).ast
    screen = str(compile_query(ast, CompileContext(now=NOW)))
    chat = str(compile_query(ast, CompileContext(now=NOW, chat_source=True)))
    assert "created_step_id" not in screen and "created_step_id" in chat
    assert "parent_id" not in screen and "parent_id" in chat


# --- 0 rows says what was searched -------------------------------------------

def test_an_empty_result_names_the_window_and_what_was_not_searched(world):
    df = _calls(world, "admin", str(uuid.uuid4()), time_range={"relative": "7d"})
    assert df.empty
    notice = df.attrs["bow_notice"]
    assert "0 rows" in notice and "UTC" in notice and "do not say the item does not exist" in notice


def test_an_empty_result_explains_bare_words_and_and(world):
    df = _runs(world, "admin", "lotnumber nowhere")
    notice = df.attrs["bow_notice"]
    assert "'lotnumber'" in notice and "tool.args:" in notice
    assert "must ALL match" in notice and "OR" in notice


def test_a_result_with_rows_carries_no_empty_notice(world):
    df = _runs(world, "admin", world["runs"]["lookup"])
    assert len(df) == 1 and "0 rows" not in df.attrs.get("bow_notice", "")


def test_an_unknown_column_lists_the_columns_that_exist(world):
    with pytest.raises(ValueError) as exc:
        _service(world, "admin", {"dataset": "tool_calls", "columns": ["call_id", "message"]})
    assert "message" in str(exc.value) and "Available:" in str(exc.value) and "output" in str(exc.value)


def test_a_request_key_that_does_not_exist_is_named(world):
    from app.data_sources.clients.bow_client import _validate_request
    with pytest.raises(ValueError) as exc:
        _validate_request({"dataset": "runs", "table_description": "x"})
    assert "table_description" in str(exc.value) and "columns" in str(exc.value)


# --- a call's full result ----------------------------------------------------

@pytest.mark.parametrize("actor", ["admin", "manager_b"])
def test_output_is_the_calls_full_result(world, actor):
    df = _calls(world, actor, f"call_id:{world['mcp_call']}", columns=["call_id", "output_preview", "output"])
    row = df.iloc[0]
    assert world["message"] in row.output
    # What the AI could read before: the summary, cut at 500 characters.
    assert world["message"] not in (row.output_preview or "")


def test_output_is_read_per_named_call_only(world):
    with pytest.raises(ValueError) as exc:
        _calls(world, "admin", "tool:execute_mcp", columns=["call_id", "output"])
    assert "call_id:" in str(exc.value)
    whole_run = _calls(world, "admin", f"run_id:{world['runs']['lookup']}", columns=["tool", "output"])
    assert len(whole_run) == 3 and whole_run.output.notna().all()


def test_output_is_withheld_where_the_calls_step_is(world, monkeypatch):
    """A call that created a step shows its result only to readers who may
    see that step's rows: the rule code follows."""
    from app.models.step import Step
    from app.services import viewer_data_policy

    async def make_step(db):
        step = Step(title="t", slug=f"s-{uuid.uuid4().hex}", code="select 1")
        db.add(step)
        await db.commit()
        return str(step.id)
    step_id = _service(world, "admin", None, after=make_step)
    create_data = _sql("select id from tool_executions where agent_execution_id = :r and tool_name = 'create_data'",
                       r=world["runs"]["lookup"])[0][0]
    _sql("update tool_executions set created_step_id = :s where id = :c", s=step_id, c=create_data)

    async def withheld(*a, **k):
        return viewer_data_policy.StepDataResolution(data={}, withheld=True)
    monkeypatch.setattr(viewer_data_policy, "resolve_step_data", withheld)
    df = _calls(world, "admin", f"run_id:{world['runs']['lookup']}", columns=["call_id", "output"]).set_index("call_id")
    assert df.loc[create_data, "output"] is None
    # A call that created no step (the MCP call) still shows, as in its Trace.
    assert world["message"] in df.loc[world["mcp_call"], "output"]


# --- memory is private to its owner ------------------------------------------

def test_memory_text_never_leaves_in_any_column(world):
    secret = world["secret"]
    rows = _calls(world, "admin", f"run_id:{world['runs']['memory']}",
                  columns=["call_id", "tool", "args_preview", "output_preview", "output"])
    assert list(rows.tool) == ["create_memory"]
    assert secret not in rows.to_json()
    grouped = _service(world, "admin", {"dataset": "tool_calls", "query": f"run_id:{world['runs']['memory']}",
                                        "group_by": ["args_preview", "output_preview"],
                                        "metrics": [{"op": "count", "name": "n"}]})
    assert secret not in grouped.to_json()


# --- searching what calls returned -------------------------------------------

def test_a_message_inside_a_calls_full_result_is_found(world):
    """The remote server's message is in the call's full result, not in its
    summary: tool.output finds it, and the query counts like any other."""
    word = world["message"].split(": ")[1]
    calls = _calls(world, "manager_b", f'tool:execute_mcp tool.output:"{word}"')
    assert list(calls.call_id) == [world["mcp_call"]]
    runs = _runs(world, "manager_b", f'tool.output:("{word}" OR "nothing-like-this")')
    assert list(runs.run_id) == [world["runs"]["lookup"]]
    counted = _service(world, "manager_b", {"dataset": "tool_calls", "query": f'tool.output:"{word}"',
                                            "group_by": ["tool"], "metrics": [{"op": "count", "name": "n"}]})
    assert counted.set_index("tool").n.to_dict() == {"execute_mcp": 1}
    assert list(_calls(world, "manager_b", "tool.output:querying*found").call_id) == [world["mcp_call"]]


def test_the_summary_is_still_searched(world):
    assert list(_calls(world, "admin", f"tool.output:{world['ids']['file']}").call_id) == [world["mcp_call"]]


def test_full_result_search_stays_in_scope_and_skips_private_and_step_results(world):
    assert _calls(world, "manager_b", 'tool.output:"alpha"').empty
    # Memory: private to its owner, even as a search hit.
    assert _calls(world, "admin", f'tool.output:"{world["secret"]}"').empty
    assert _calls(world, "admin", f'tool.args:"{world["secret"]}"').empty
    # A call that created a data step: its rows follow the step's visibility.
    _sql("update tool_executions set created_step_id = NULL where agent_execution_id = :r", r=world["runs"]["lookup"])
    assert len(_calls(world, "admin", "tool.output:rows")) >= 1
    create_data = _sql("select id from tool_executions where agent_execution_id = :r and tool_name = 'create_data'",
                       r=world["runs"]["lookup"])[0][0]

    async def make_step(db):
        from app.models.step import Step
        step = Step(title="t", slug=f"s-{uuid.uuid4().hex}", code="select 1")
        db.add(step)
        await db.commit()
        return str(step.id)
    _sql("update tool_executions set created_step_id = :s where id = :c",
         s=_service(world, "admin", None, after=make_step), c=create_data)
    assert create_data not in set(_calls(world, "admin", "tool.output:rows").call_id)


def test_a_search_that_would_read_too_many_results_asks_to_narrow(world, monkeypatch):
    from app.services import bow_source_service
    monkeypatch.setattr(bow_source_service, "MAX_RESULT_SCAN", 1)
    with pytest.raises(ValueError) as exc:
        _calls(world, "admin", 'tool.output:"anything"')
    assert "tool:" in str(exc.value)
    # Narrowed by a tool term in the same group, it reads fewer results.
    monkeypatch.setattr(bow_source_service, "MAX_RESULT_SCAN", 3)
    word = world["message"].split(": ")[1]
    assert list(_calls(world, "admin", f'tool:execute_mcp tool.output:"{word}"').call_id) == [world["mcp_call"]]


def test_the_console_search_still_reads_summaries_only(world):
    from app.services.diagnosis.compiler import CompileContext, compile_query
    from app.services.diagnosis.grammar import parse
    sql = str(compile_query(parse('tool.output:"x"').ast, CompileContext(now=NOW)))
    assert "result_summary" in sql and "tool_executions.id IN" not in sql


@pytest.fixture
def encrypted(monkeypatch):
    from app.ee.encryption import types
    monkeypatch.setattr(types, "encryption_active", lambda: True)


def test_full_results_encrypted_at_rest_are_still_searched(encrypted, world):
    word = world["message"].split(": ")[1]
    stored = _sql("select result_json from tool_executions where id = :c", c=world["mcp_call"])[0][0]
    assert word not in str(stored)  # ciphertext in the database
    assert list(_calls(world, "admin", f'tool.output:"{word}"').call_id) == [world["mcp_call"]]


def test_the_word_error_matches_what_a_tool_said_not_the_envelope(world):
    """Every stored result carries BOW's own "error_message" field, null on
    success. Searching "error" must find the calls whose tool said error (in a
    value, or as a key of its own response), never every call by that field."""
    import json
    clean = json.dumps({"success": True, "error_message": None, "connection_name": "x", "agents": []})
    said_it = json.dumps({"success": True, "error_message": None, "preview": {"error": "ERR-4031: not authorized"}})
    search = _sql("select id from tool_executions where agent_execution_id = :r and tool_name = 'search_agents'",
                  r=world["runs"]["lookup"])[0][0]
    other = _sql("select id from tool_executions where agent_execution_id = :r", r=world["runs"]["other"])[0][0]
    _sql("update tool_executions set result_json = :j where id = :c", j=clean, c=search)
    _sql("update tool_executions set result_json = :j where id = :c", j=said_it, c=other)
    found = set(_calls(world, "admin", 'tool.output:"error"').call_id)
    assert search not in found
    assert other in found
    # Envelope values still count: a call is found by its connection's name.
    assert search in set(_calls(world, "admin", "tool.output:x").call_id)


def test_an_agent_name_that_matches_nothing_lists_the_agents(world):
    """A folder's name in agent: matched nothing and read as "no calls"."""
    df = _calls(world, "manager_b", 'tool:execute_mcp agent:"Customer Folder*"')
    assert df.empty
    notice = df.attrs["bow_notice"]
    assert "matches no agent" in notice and "beta-" in notice
    # Only agents the reader may see are named.
    assert "alpha-" not in notice
    assert "matches no agent" not in _calls(world, "admin", "agent:beta* tool:nothing").attrs.get("bow_notice", "")
