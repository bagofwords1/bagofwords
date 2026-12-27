"""Monitoring questions about a folder's agents, asked from the chat.

A conversation started in an agent folder works through the folder's agents.
Its run records an agent it used only from calls that succeeded on a
connection one agent owns; an MCP call that failed, or went through a
connection several agents share, leaves the run with no agent. Each call keeps
its own agent (agent_ids), so in the chat agent: and folder: also read the
calls: the conversations whose MCP calls failed are exactly the ones a user
asks about. Calls from before calls recorded their agent have it worked out
when read; one that cannot be placed is reported, not dropped. A group of
tool terms (tool:x (tool.output:a OR tool.output:b)) is a condition on the
call row, and the full-result search stops within a budget with a message.
"""
import asyncio
import os
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, text

pytestmark = pytest.mark.e2e

NOW = datetime.utcnow().replace(microsecond=0)
FAILED = "Querying the server failed: 500 Server Error"
NOT_FOUND = "Object not found"


def _sql(statement, **params):
    url = os.environ["TEST_DATABASE_URL"].replace("sqlite+aiosqlite:", "sqlite:").replace("postgresql+asyncpg:", "postgresql:")
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            result = conn.execute(text(statement), params)
            return result.fetchall() if result.returns_rows else None
    finally:
        engine.dispose()


def _folder(org_id, creator, name, parent=None):
    fid = str(uuid.uuid4())
    _sql("INSERT INTO folders (id, organization_id, parent_id, creator_id, name, inherits_access, is_public, "
         "created_at, updated_at) VALUES (:i, :o, :p, :c, :n, :t, :f, :now, :now)",
         i=fid, o=org_id, p=parent, c=creator, n=name, t=True, f=False, now=NOW)
    return fid


@pytest.fixture
def world(bootstrap_admin, invite_user_to_org, sqlite_data_source, grant_resource, create_report,
          seed_agent_executions, rollup_agent_executions):
    admin = bootstrap_admin("admin")
    org_id, token = admin["org_id"], admin["token"]
    tag = uuid.uuid4().hex[:4]
    mfg = sqlite_data_source(name=f"Orders {tag}", user_token=token, org_id=org_id)
    eng = sqlite_data_source(name=f"Billing {tag}", user_token=token, org_id=org_id)
    other = sqlite_data_source(name=f"Finance {tag}", user_token=token, org_id=org_id)
    manager = invite_user_to_org(org_id=org_id, admin_token=token)
    grant_resource(resource_type="data_source", resource_id=other["id"], principal_type="user",
                   principal_id=manager["user_id"], permissions=["manage"], user_token=token, org_id=org_id)

    folder = _folder(org_id, admin["user_id"], f"Operations {tag}")
    sub = _folder(org_id, admin["user_id"], f"Planning {tag}", parent=folder)
    _sql("UPDATE data_sources SET folder_id = :f WHERE id IN (:a, :b)", f=folder, a=mfg["id"], b=eng["id"])

    # One MCP server shared by the folder's agents, as one server often is.
    shared = _sql("SELECT connection_id FROM domain_connection WHERE data_source_id = :d", d=mfg["id"])[0][0]
    _sql("INSERT INTO domain_connection (data_source_id, connection_id) VALUES (:d, :c)", d=eng["id"], c=shared)
    eng_own = _sql("SELECT connection_id FROM domain_connection WHERE data_source_id = :d AND connection_id != :c",
                   d=eng["id"], c=shared)[0][0]

    r_folder = create_report(title="Folder chat", user_token=token, org_id=org_id, data_sources=[])
    r_sub = create_report(title="Subfolder chat", user_token=token, org_id=org_id, data_sources=[])
    r_other = create_report(title="Finance chat", user_token=token, org_id=org_id, data_sources=[other["id"]])
    _sql("UPDATE reports SET agent_folder_id = :f WHERE id = :r", f=folder, r=r_folder["id"])
    _sql("UPDATE reports SET agent_folder_id = :f WHERE id = :r", f=sub, r=r_sub["id"])

    def mcp(tool, body, conn=shared):
        return {"name": "execute_mcp", "arguments": {"connection_id": conn, "tool_name": tool},
                "result_json": {"success": True, "preview": body}}

    def run(prompt, hours, tools):
        return dict(user_id=admin["user_id"], prompt=prompt, created_at=NOW - timedelta(hours=hours),
                    status="success", tools=tools)

    failed, empty = seed_agent_executions(org_id, r_folder["id"], [
        run("open orders", 2, [mcp("query_orders", {"error": FAILED}),
                                          mcp("list_items", {"rows": [[1]], "row_count": 1})]),
        run("order 1234 status", 1, [mcp("get_order", {"message": NOT_FOUND})]),
    ])
    in_sub = seed_agent_executions(org_id, r_sub["id"], [run("plan next week", 1, [mcp("plan", {"error": FAILED})])])[0]
    old = seed_agent_executions(org_id, r_folder["id"], [
        run("an order three weeks ago", 24 * 20, [mcp("get_order", {"message": NOT_FOUND}, conn=eng_own)])])[0]
    finance = seed_agent_executions(org_id, r_other["id"], [
        run("finance question", 1, [mcp("ledger", {"rows": [[1]], "row_count": 1},
                                        conn=_sql("SELECT connection_id FROM domain_connection WHERE data_source_id = :d",
                                                  d=other["id"])[0][0])])])[0]
    rollup_agent_executions()

    for run_id, folder_id in ((failed, folder), (empty, folder), (in_sub, sub), (old, folder)):
        _sql("UPDATE agent_executions SET starting_folder_id = :f WHERE id = :r", f=folder_id, r=run_id)
        # A folder run whose calls failed or shared a connection records no agent.
        _sql("DELETE FROM folder_execution_agents WHERE execution_id = :r", r=run_id)
    # What the server recorded as each call ran: the sub-agent that made it.
    _sql("UPDATE tool_executions SET agent_ids = :a WHERE agent_execution_id IN (:r1, :r2)",
         a=f'["{mfg["id"]}"]', r1=failed, r2=in_sub)
    # The empty call went through the shared server with no agent pinned: unplaced.
    _sql("UPDATE tool_executions SET agent_ids = NULL WHERE agent_execution_id = :r", r=empty)
    # Before calls recorded their agent (and outcome), past the window filled on upgrade.
    _sql("UPDATE tool_executions SET agent_ids = NULL, outcome = NULL, outcome_source = NULL "
         "WHERE agent_execution_id = :r", r=old)
    calls = {(r, t): c for c, r, t in _sql(
        "SELECT te.id, te.agent_execution_id, json_extract(te.arguments_json, '$.tool_name') FROM tool_executions te "
        "WHERE te.agent_execution_id IN (:a, :b, :c, :d, :e)", a=failed, b=empty, c=in_sub, d=old, e=finance)}
    return {"org_id": org_id, "admin": admin, "manager": manager, "folder": f"Operations {tag}",
            "sub": f"Planning {tag}", "mfg": mfg["name"], "eng": eng["name"], "other": other["name"],
            "runs": {"failed": failed, "empty": empty, "sub": in_sub, "old": old, "finance": finance},
            "calls": {"failed": calls[(failed, "query_orders")], "ok": calls[(failed, "list_items")],
                      "empty": calls[(empty, "get_order")], "sub": calls[(in_sub, "plan")],
                      "old": calls[(old, "get_order")], "finance": calls[(finance, "ledger")]}}


def _service(world, actor, request):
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
                user = await db.get(User, world[actor]["user_id"])
                org = await db.get(Organization, world["org_id"])
                return await BowSourceService().query(db, org, user, request)
        finally:
            await engine.dispose()
    return asyncio.run(go())


def _calls(world, query, actor="admin", columns=("call_id",)):
    return _service(world, actor, {"dataset": "tool_calls", "query": query, "columns": list(columns),
                                   "time_range": {"relative": "30d"}})


def _ids(df):
    return set(df.call_id)


# --- agent: and folder: find the conversations whose MCP calls failed --------

def test_agent_finds_a_folder_run_whose_mcp_call_failed(world):
    """The run recorded no agent (its call failed on a shared server); the
    call recorded the sub-agent that made it."""
    found = _ids(_calls(world, f'agent:"{world["mfg"]}" tool:execute_mcp'))
    assert world["calls"]["failed"] in found
    assert world["calls"]["sub"] in found
    assert world["calls"]["finance"] not in found


def test_agent_on_runs_finds_it_too(world):
    runs = _service(world, "admin", {"dataset": "runs", "query": f'agent:"{world["mfg"]}"', "columns": ["run_id"],
                                     "time_range": {"relative": "30d"}})
    assert {world["runs"]["failed"], world["runs"]["sub"]} <= set(runs.run_id)
    assert world["runs"]["finance"] not in set(runs.run_id)


def test_folder_finds_its_runs_and_its_subfolders(world):
    found = _ids(_calls(world, f'folder:"{world["folder"]}" tool:execute_mcp'))
    assert found == {world["calls"][k] for k in ("failed", "ok", "empty", "sub", "old")}


def test_folder_on_a_subfolder_finds_only_that_subfolder(world):
    assert _ids(_calls(world, f'folder:"{world["sub"]}" tool:execute_mcp')) == {world["calls"]["sub"]}


def test_folder_matches_a_run_that_drew_on_an_agent_inside_it(world):
    """A conversation outside the folder that used one of its agents."""
    _sql("UPDATE agent_executions SET starting_folder_id = NULL WHERE id = :r", r=world["runs"]["failed"])
    assert world["calls"]["failed"] in _ids(_calls(world, f'folder:"{world["folder"]}"'))


def test_folder_takes_a_wildcard_and_ignores_case(world):
    prefix = world["folder"].split()[0].lower()
    assert world["calls"]["failed"] in _ids(_calls(world, f"folder:{prefix}* tool:execute_mcp"))


def test_folder_does_not_widen_what_a_scoped_manager_sees(world):
    """folder: only narrows: a manager of another agent sees none of the folder's runs."""
    found = _ids(_calls(world, f'folder:"{world["folder"]}"', actor="manager"))
    assert not found & {world["calls"][k] for k in ("failed", "ok", "empty", "sub", "old")}


def test_the_console_search_reads_each_call_agent_too(world):
    """The monitoring screen's agent: (and the tried-agent chip it pivots to)
    finds the same runs as the chat."""
    from app.services.diagnosis.compiler import CompileContext, compile_query
    from app.services.diagnosis.service import diagnosis_service
    ast = diagnosis_service._parse(f'agent:"{world["mfg"]}"').ast
    assert "agent_ids" in str(compile_query(ast, CompileContext(now=NOW)))
    runs = {i["id"] for i in _list(world, f'agent:"{world["mfg"]}"')["items"]}
    assert {world["runs"]["failed"], world["runs"]["sub"]} <= runs
    assert world["runs"]["finance"] not in runs


# --- the monitoring list: folder and tried agents ----------------------------

def _list(world, q="", scope_ids=None):
    from app.services.diagnosis.service import RunQueryParams, diagnosis_service
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    async def go():
        url = os.environ["TEST_DATABASE_URL"].replace("sqlite://", "sqlite+aiosqlite://", 1).replace(
            "postgresql://", "postgresql+asyncpg://", 1)
        engine = create_async_engine(url)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                p = RunQueryParams(q=q, start=NOW - timedelta(days=30), end=NOW + timedelta(hours=1),
                                   include={"items"}, folder_report_ids=None)
                return await diagnosis_service.run_query(db, world["org_id"], scope_ids, p)
        finally:
            await engine.dispose()
    return asyncio.run(go())


def _row(world, run):
    return next(i for i in _list(world)["items"] if i["id"] == world["runs"][run])


def test_a_folder_run_shows_its_folder(world):
    assert _row(world, "failed")["folder"]["name"] == world["folder"]
    assert _row(world, "sub")["folder"]["name"] == world["sub"]
    assert _row(world, "finance")["folder"] is None


def test_a_run_whose_mcp_call_failed_shows_the_agent_it_tried(world):
    """Credited with no agent (its call failed on a shared server), it shows
    the sub-agent the call recorded, with how many of its calls failed."""
    row = _row(world, "failed")
    assert row["agents"] == []
    assert [(a["name"], a["calls"], a["failed"]) for a in row["tried_agents"]] == [(world["mfg"], 2, 1)]


def test_a_credited_agent_is_not_shown_again_as_tried(world):
    row = _row(world, "finance")
    assert [a["name"] for a in row["agents"]] == [world["other"]]
    assert row["tried_agents"] == []


def _finance_run_also_calls_the_folder_agent(world):
    """A run the scoped manager may see (credited to their agent) with a call
    recorded on an agent outside their scope. Written directly: the call's
    agent is recorded by the server as a call runs, which seeding does not do."""
    mfg_id = _sql("SELECT id FROM data_sources WHERE name = :n", n=world["mfg"])[0][0]
    _sql("UPDATE tool_executions SET agent_ids = :a WHERE agent_execution_id = :r",
         a=f'["{mfg_id}"]', r=world["runs"]["finance"])
    return [r[0] for r in _sql("SELECT id FROM data_sources WHERE name = :n", n=world["other"])]


def test_tried_agents_stay_within_a_scoped_readers_agents(world):
    scope = _finance_run_also_calls_the_folder_agent(world)
    tried = lambda items: {a["name"] for i in items if i["id"] == world["runs"]["finance"] for a in i["tried_agents"]}
    assert tried(_list(world)["items"]) == {world["mfg"]}
    assert tried(_list(world, scope_ids=scope)["items"]) == set()


@pytest.mark.parametrize("term", ['agent:"{mfg}"', 'agent:{mfg_prefix}*', 'folder:"{folder}"'])
def test_a_scoped_reader_cannot_search_by_an_agent_outside_their_scope(world, term):
    """A call on an agent the reader does not manage is not something their
    search can find a run by, in the list or from the chat."""
    scope = _finance_run_also_calls_the_folder_agent(world)
    q = term.format(mfg=world["mfg"], mfg_prefix=world["mfg"].split()[0], folder=world["folder"])
    assert world["runs"]["finance"] in {i["id"] for i in _list(world, q)["items"]}
    assert _list(world, q, scope_ids=scope)["items"] == []
    assert world["calls"]["finance"] in _ids(_calls(world, q))
    assert _ids(_calls(world, q, actor="manager")) == set()


@pytest.mark.parametrize("query, expected", [
    ('folder:"{folder}" OR folder:"{sub}"', ("failed", "empty", "sub", "old")),
    ('folder:"{folder}" -folder:"{sub}"', ("failed", "empty", "old")),
    ('folder:"{sub}" folder:"{folder}"', ("sub",)),
    # A run that started in no folder is not in the folder either.
    ('-folder:"{folder}"', ("finance",)),
])
def test_a_query_can_name_more_than_one_folder(world, query, expected):
    """Two folder: terms in one query (as the folder chip adds to a query that
    already has one), in the list and from the chat."""
    q = query.format(folder=world["folder"], sub=world["sub"])
    assert {i["id"] for i in _list(world, q)["items"]} == {world["runs"][k] for k in expected}
    runs = _service(world, "admin", {"dataset": "runs", "query": q, "columns": ["run_id"], "time_range": {"relative": "30d"}})
    assert set(runs.run_id) == {world["runs"][k] for k in expected}


def test_the_folder_chip_query_returns_the_folder_runs(world):
    runs = {i["id"] for i in _list(world, f'folder:"{world["folder"]}"')["items"]}
    assert runs == {world["runs"][k] for k in ("failed", "empty", "sub", "old")}


# --- the sub-agent of each call ----------------------------------------------

def test_an_old_call_gets_its_sub_agent_worked_out_when_read(world):
    df = _calls(world, f"call_id:{world['calls']['old']}", columns=("call_id", "step_agent_names"))
    assert list(df.step_agent_names) == [[world["eng"]]]
    # Read only: nothing is written back.
    assert _sql("SELECT agent_ids FROM tool_executions WHERE id = :c", c=world["calls"]["old"])[0][0] is None


def test_a_call_that_cannot_be_placed_is_reported_not_dropped(world):
    df = _calls(world, f'folder:"{world["folder"]}" tool:execute_mcp', columns=("call_id", "step_agent_names"))
    rows = dict(zip(df.call_id, df.step_agent_names))
    assert rows[world["calls"]["empty"]] == []
    assert "1 of these calls have no step agent" in df.attrs["bow_notice"]
    assert "unattributed" in df.attrs["bow_notice"]


def test_calls_past_the_inference_limit_are_reported(world, monkeypatch):
    """Working out old calls' agents stops at a limit; the calls past it are
    counted in a note, not left looking like calls with no agent."""
    from app.services import bow_source_service
    monkeypatch.setattr(bow_source_service, "MAX_INFERRED_AGENTS", 0)
    df = _calls(world, f"call_id:{world['calls']['old']}", columns=("call_id", "step_agent_names"))
    assert list(df.step_agent_names) == [[]]
    assert "1 of these calls" in df.attrs["bow_notice"] and "not worked out" in df.attrs["bow_notice"]


def test_a_call_listed_once_per_credited_agent_counts_once_against_the_limit(world, monkeypatch):
    """Asking for agent_name lists a call once per agent its run is credited
    with. Each such call is worked out once and fills every one of its rows."""
    from app.services import bow_source_service
    for name in (world["mfg"], world["eng"]):
        # The run's credited agents are written by a live run only.
        _sql("INSERT INTO folder_execution_agents (execution_id, agent_id) SELECT :r, id FROM data_sources WHERE name = :n",
             r=world["runs"]["old"], n=name)
    monkeypatch.setattr(bow_source_service, "MAX_INFERRED_AGENTS", 1)
    df = _calls(world, f"call_id:{world['calls']['old']}", columns=("call_id", "agent_name", "step_agent_names"))
    assert sorted(df.agent_name) == sorted([world["mfg"], world["eng"]])
    assert list(df.step_agent_names) == [[world["eng"]], [world["eng"]]]
    assert "not worked out" not in (df.attrs.get("bow_notice") or "")


def test_agent_names_how_many_calls_predate_per_call_agents(world):
    df = _calls(world, f'agent:"{world["eng"]}" tool:execute_mcp')
    assert "1 calls in this window were made before each call recorded its agent" in df.attrs["bow_notice"]
    assert "agent_ids" not in df.attrs["bow_notice"]


def test_no_agent_notice_without_agent_or_folder(world):
    df = _calls(world, "tool:execute_mcp")
    assert "before each call recorded its agent" not in (df.attrs.get("bow_notice") or "")


# --- a group of tool terms names one call ------------------------------------

def test_messages_joined_with_or_return_the_calls_that_said_them(world):
    """Not every call of a run where one did: the ok call of the same run stays out."""
    found = _ids(_calls(world, f'folder:"{world["folder"]}" tool:execute_mcp '
                               f'(tool.output:"Querying the server failed" OR tool.output:"{NOT_FOUND}")'))
    assert found == {world["calls"][k] for k in ("failed", "empty", "sub", "old")}


def test_the_documented_failed_or_empty_query_counts_calls(world):
    found = _ids(_calls(world, f'folder:"{world["folder"]}" tool:execute_mcp '
                               f'(tool.outcome:error OR tool.output:("{NOT_FOUND}"))'))
    assert world["calls"]["ok"] not in found
    assert {world["calls"]["failed"], world["calls"]["empty"]} <= found


def test_the_full_result_search_reads_each_call_once_for_all_messages(world, monkeypatch):
    from app.services import bow_source_service as svc
    reads = []
    real = svc._searchable_text
    monkeypatch.setattr(svc, "_searchable_text", lambda r: reads.append(1) or real(r))
    _calls(world, 'tool:execute_mcp (tool.output:"Querying the server failed" OR tool.output:"Object not found" OR '
                  'tool.output:error)')
    assert len(reads) == 6  # the six MCP calls, once each


def test_the_full_result_search_stops_with_a_message_past_its_budget(world, monkeypatch):
    from app.services import bow_source_service as svc
    monkeypatch.setattr(svc, "RESULT_SCAN_SECONDS", -1)
    with pytest.raises(ValueError, match="Narrow the time window"):
        _calls(world, 'tool:execute_mcp tool.output:"Object not found"')
