"""Stored procedures an admin lets an agent run (SQL Server).

The contract (app/ai/code_execution/procedure_calls.py):

* a procedure runs only when the connection opted in (`run_procedures`, which
  needs routine indexing) AND the procedure is an indexed one the agent
  enabled; everything else that calls a procedure stays refused;
* only one statement shape is accepted: EXEC schema.procedure with literal
  arguments, as the whole statement;
* the call returns every result set, one DataFrame each, and runs in a
  transaction that is always rolled back.

The client is the real MSSQLClient with its transport replaced by a fake
driver (the boundary), so every check runs as it does in production.
"""
import time
from contextlib import contextmanager

import pandas as pd
import pytest

from app.ai.code_execution.code_execution import (
    StreamingCodeExecutor,
    TableAccessError,
    UnsafePythonError,
    UnsafeSQLError,
    estimate_result_size_bytes,
    validate_python_code,
)
from app.ai.code_execution.procedure_calls import (
    RUNNABLE_PROCEDURES_ATTR,
    ProcedureCallRefused,
    check_procedure_call,
    parse_procedure_call,
)
from app.ai.code_execution.sql_guard import ReadOnlyViolation, ensure_read_only
from app.ai.code_execution.table_scope import (
    TABLE_SCOPE_ATTR,
    TableScope,
    TableScopeViolation,
    enforce_table_scope,
)
from app.data_sources.clients.mssql_client import MSSQLClient

# --- the statement shape --------------------------------------------------------

ACCEPTED = [
    ("EXEC dbo.usp_profile @CustomerId = 8", ["dbo", "usp_profile"]),
    ("execute sales.top_artists 2024, 5", ["sales", "top_artists"]),
    ("EXEC [dbo].[usp listening profile] N'Ma''ya', NULL, -1.5e3;", ["dbo", "usp listening profile"]),
    ("  EXEC  rpt.p  @a='x' ,  @b = DEFAULT  ", ["rpt", "p"]),
    ("EXEC dbo.p 'DROP TABLE x; --'", ["dbo", "p"]),  # text inside a literal is an argument
]

REFUSED = [
    "EXEC dbo.p 1 DELETE FROM dbo.t",       # a second statement needs no separator in T-SQL
    "EXEC dbo.p 1; DELETE FROM dbo.t",
    "EXEC dbo.p 1\nGO\nDROP TABLE t",
    "EXEC @proc_name",                       # the procedure named by a variable
    "EXEC dbo.p @a = @b",                    # a variable as an argument
    "EXEC dbo.p @out OUTPUT",
    "EXEC dbo.p 1 WITH RECOMPILE",
    "EXEC dbo.p /* hi */ 1",
    "EXEC dbo.p -- hi\n 1",
    "EXEC ('SELECT 1')",
    "EXEC sp_executesql N'SELECT 1'",        # parses as dbo-less name + text, refused by policy below
    "EXEC #temp_proc 1",
    "EXEC dbo.p \"text\"",
    "SELECT * FROM dbo.t",
]


@pytest.mark.parametrize("sql,parts", ACCEPTED)
def test_the_accepted_shape_names_the_procedure(sql, parts):
    assert parse_procedure_call(sql) == parts


@pytest.mark.parametrize("sql", [s for s in REFUSED if "sp_executesql" not in s])
def test_anything_outside_the_shape_is_not_a_procedure_call(sql):
    assert parse_procedure_call(sql) is None


# --- who may run what -----------------------------------------------------------

def _client(run_procedures=True, runnable=(("dbo", "usp_profile"),), **kwargs):
    client = MSSQLClient("sql.example.test", 1433, "music", user="bow_reader", password="pw",
                         index_routines=True, run_procedures=run_procedures, **kwargs)
    setattr(client, RUNNABLE_PROCEDURES_ATTR, frozenset(runnable))
    return client


def test_an_enabled_procedure_passes_every_check():
    client = _client()
    sql = "EXEC dbo.usp_profile @CustomerId = 12"
    assert check_procedure_call(client, sql).key == ("dbo", "usp_profile")
    assert ensure_read_only(client, sql) == sql
    setattr(client, TABLE_SCOPE_ATTR, TableScope.from_names(active=["dbo.customers"], inactive=[]))
    enforce_table_scope(client, sql)


@pytest.mark.parametrize("sql", [
    "EXEC dbo.usp_purge @Cutoff = '2024-01-01'",       # indexed but not enabled for this agent
    "EXEC DBO.Usp_Purge 1",
    "EXEC otherdb.dbo.usp_profile 1",                  # same name, another database
    "EXEC usp_profile 1",                              # unqualified
    "EXEC sp_executesql N'DELETE FROM dbo.t'",
    "EXEC sys.sp_who",
    "EXEC dbo.xp_cmdshell 'dir'",
])
def test_a_procedure_the_agent_did_not_enable_is_refused_by_every_check(sql):
    client = _client(runnable={("dbo", "usp_profile"), ("dbo", "xp_cmdshell")})
    setattr(client, TABLE_SCOPE_ATTR, TableScope.from_names(active=["dbo.customers"], inactive=[]))
    with pytest.raises(ProcedureCallRefused):
        check_procedure_call(client, sql)
    with pytest.raises(ReadOnlyViolation):
        ensure_read_only(client, sql)
    with pytest.raises(TableScopeViolation):
        enforce_table_scope(client, sql)


@pytest.mark.parametrize("client", [
    pytest.param(lambda: _client(run_procedures=False), id="toggle off"),
    pytest.param(lambda: MSSQLClient("h", 1433, "music", user="u", password="p",
                                     index_routines=False, run_procedures=True), id="indexing off"),
    pytest.param(lambda: _client(runnable=()), id="nothing enabled"),
])
def test_without_the_opt_in_and_an_enabled_procedure_nothing_runs(client):
    c = client()
    for sql in ("EXEC dbo.usp_profile @CustomerId = 12", "EXECUTE dbo.usp_profile 12"):
        with pytest.raises(ReadOnlyViolation):
            ensure_read_only(c, sql)


def test_a_connection_with_access_rules_never_runs_procedures():
    client = _client()
    client.bind_company_reader("policy", "employee")
    with pytest.raises(ReadOnlyViolation):
        ensure_read_only(client, "EXEC dbo.usp_profile 12")


def test_reads_are_checked_as_before_when_procedures_are_on():
    client = _client()
    assert ensure_read_only(client, "SELECT TOP 5 * FROM dbo.Customers")
    for sql in ("DELETE FROM dbo.Customers", "SELECT 1; EXEC dbo.usp_profile 12",
                "EXEC dbo.usp_profile 12 DELETE FROM dbo.Customers"):
        with pytest.raises(ReadOnlyViolation):
            ensure_read_only(client, sql)


# --- the code scan --------------------------------------------------------------

def _code(sql):
    return f'def generate_df(ds_clients, excel_files):\n    return ds_clients["m"].execute_query("{sql}")\n'


def test_the_code_scan_leaves_exec_to_the_guard_only_when_a_client_runs_procedures():
    code = _code("EXEC dbo.usp_profile @CustomerId = 8")
    with pytest.raises(UnsafePythonError):
        validate_python_code(code)
    validate_python_code(code, allow_procedure_calls=True)
    # Every other write pattern is still refused in a string.
    for sql in ("DELETE FROM dbo.Customers", "DROP TABLE dbo.Customers", "INSERT INTO dbo.t VALUES (1)"):
        with pytest.raises(UnsafePythonError):
            validate_python_code(_code(sql), allow_procedure_calls=True)


# --- running it -----------------------------------------------------------------

class _FakeCursor:
    """pyodbc's cursor surface for a procedure that returns `sets` (None is a
    row-count message with no result set)."""

    def __init__(self, server, sets, fail_after=None):
        self.server, self.sets, self.fail_after = server, sets, fail_after
        self.i = -1
        self.description = None

    def execute(self, sql):
        self.server.statements.append(sql)
        if sql.startswith("EXEC"):
            time.sleep(0.02)  # a call takes time, so concurrent calls overlap
        if sql.startswith("EXEC"):
            self.i = -1
            self._next()
        return self

    def _next(self):
        self.i += 1
        if self.fail_after is not None and self.i >= self.fail_after:
            raise RuntimeError("[42000] procedure failed (50000) (SQLExecDirectW)")
        if self.i >= len(self.sets):
            return False
        current = self.sets[self.i]
        self.description = None if current is None else [(c,) for c in current.columns]
        return True

    def fetchall(self):
        return list(self.sets[self.i].itertuples(index=False, name=None))

    def nextset(self):
        return self._next()

    def close(self):
        pass


class _FakeServer:
    def __init__(self, sets, fail_after=None):
        self.sets, self.fail_after, self.statements = sets, fail_after, []

    def install(self, client):
        server = self

        class _Raw:
            def cursor(self):
                return _FakeCursor(server, server.sets, server.fail_after)

        class _Conn:
            connection = _Raw()

            def invalidate(self):
                server.statements.append("<invalidated>")

        @contextmanager
        def connect():
            yield _Conn()

        client.connect = connect
        return client


PROFILE = pd.DataFrame({"CustomerId": [8], "LifetimeValue": [77.4]})
GENRES = pd.DataFrame({"Genre": ["Jazz", "Rock", "Hip Hop"], "Spend": [38.7, 25.8, 12.9]})
NO_INVOICES = pd.DataFrame({"InvoiceId": pd.Series([], dtype="int64")})


@pytest.mark.parametrize("sets", [
    [PROFILE, GENRES, NO_INVOICES],
    [None, GENRES],                      # a row-count message before the first result set
    [PROFILE],
])
def test_a_call_returns_every_result_set_and_is_rolled_back(sets):
    server = _FakeServer(sets)
    client = server.install(_client())
    frames = client.execute_query("EXEC dbo.usp_profile @CustomerId = 8")
    expected = [s for s in sets if s is not None]
    assert isinstance(frames, list) and len(frames) == len(expected)
    for got, want in zip(frames, expected, strict=True):
        assert list(got.columns) == list(want.columns) and len(got) == len(want)
    begin = server.statements.index("BEGIN TRANSACTION")
    call = server.statements.index("EXEC dbo.usp_profile @CustomerId = 8")
    assert begin < call < len(server.statements) - 1
    assert "ROLLBACK" in server.statements[-1]


def test_a_repeated_call_in_the_same_run_reuses_its_result_sets():
    server = _FakeServer([PROFILE, GENRES])
    client = server.install(_client())
    first = client.execute_query("EXEC dbo.usp_profile @CustomerId = 8")
    first[1]["Spend"] = 0  # a step changing its copy must not change what the next step gets
    again = client.execute_query("EXEC dbo.usp_profile @CustomerId = 8")
    other = client.execute_query("EXEC dbo.usp_profile @CustomerId = 9")
    calls = [s for s in server.statements if s.startswith("EXEC")]
    assert calls == ["EXEC dbo.usp_profile @CustomerId = 8", "EXEC dbo.usp_profile @CustomerId = 9"]
    assert list(again[1]["Spend"]) == list(GENRES["Spend"]) and len(other) == 2


def test_identical_calls_sent_at_once_run_the_procedure_once():
    import threading
    from concurrent.futures import ThreadPoolExecutor

    server = _FakeServer([PROFILE, GENRES])
    client = server.install(_client())
    started = threading.Barrier(4)

    def call(_):
        started.wait()
        return client.execute_query("EXEC dbo.usp_profile @CustomerId = 8")

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(call, range(4)))
    assert [s for s in server.statements if s.startswith("EXEC")] == ["EXEC dbo.usp_profile @CustomerId = 8"]
    assert all(len(r) == 2 for r in results)


def test_a_failing_call_is_still_rolled_back():
    server = _FakeServer([PROFILE, GENRES], fail_after=1)
    client = server.install(_client())
    with pytest.raises(RuntimeError, match="procedure failed"):
        client.execute_query("EXEC dbo.usp_profile @CustomerId = 8")
    assert "ROLLBACK" in server.statements[-1]


def test_the_client_refuses_a_call_the_guard_would_refuse():
    server = _FakeServer([PROFILE])
    client = server.install(_client())
    with pytest.raises(ProcedureCallRefused):
        client.execute_query("EXEC dbo.usp_purge 1")
    assert server.statements == []


def test_result_sets_are_sized_as_the_sum_of_their_frames():
    assert estimate_result_size_bytes([PROFILE, GENRES]) == (
        estimate_result_size_bytes(PROFILE) + estimate_result_size_bytes(GENRES))


# --- through the real code-execution path ----------------------------------------

RUN_CODE = (
    "def generate_df(ds_clients, excel_files):\n"
    "    profile, genres, invoices = ds_clients['music'].execute_query(\n"
    "        \"EXEC dbo.usp_profile @CustomerId = 8\")\n"
    "    return genres.assign(customer=int(profile['CustomerId'].iloc[0]), invoices=len(invoices))\n"
)


def test_generated_code_gets_every_result_set_of_an_enabled_procedure():
    server = _FakeServer([PROFILE, GENRES, NO_INVOICES])
    client = server.install(_client())
    setattr(client, TABLE_SCOPE_ATTR, TableScope.from_names(active=["dbo.customers"], inactive=[]))
    df, _, queries = StreamingCodeExecutor().execute_code(code=RUN_CODE, ds_clients={"music": client},
                                                          excel_files=[])
    assert list(df["Genre"]) == ["Jazz", "Rock", "Hip Hop"]
    assert set(df["customer"]) == {8} and set(df["invoices"]) == {0}
    assert len(queries) == 1 and "usp_profile" in queries[0]


@pytest.mark.parametrize("sets,flagged", [([PROFILE, GENRES, NO_INVOICES], True), ([GENRES], False)])
def test_the_planner_is_told_when_a_call_returned_several_result_sets(sets, flagged):
    from app.ai.code_execution.code_execution import collect_query_notices

    server = _FakeServer(sets)
    client = server.install(_client())
    timings: list = []
    code = ("def generate_df(ds_clients, excel_files):\n"
            "    return ds_clients['music'].execute_query('EXEC dbo.usp_profile @CustomerId = 8')[0]\n")
    StreamingCodeExecutor().execute_code(code=code, ds_clients={"music": client}, excel_files=[],
                                         captured_timings=timings)
    notices = collect_query_notices(timings)
    assert bool(notices) is flagged
    if flagged:
        assert str(len(sets)) in notices[0]


@pytest.mark.parametrize("client", [
    pytest.param(lambda: _client(run_procedures=False), id="toggle off"),
    pytest.param(lambda: _client(runnable={("dbo", "other")}), id="not enabled"),
])
def test_generated_code_cannot_run_a_procedure_without_the_opt_in(client):
    server = _FakeServer([PROFILE, GENRES, NO_INVOICES])
    c = server.install(client())
    with pytest.raises((UnsafePythonError, UnsafeSQLError, TableAccessError)):
        StreamingCodeExecutor().execute_code(code=RUN_CODE, ds_clients={"music": c}, excel_files=[])
    assert not any(s.startswith("EXEC") for s in server.statements)


# --- what the agent is told ------------------------------------------------------

def _schema_with(procedure_meta):
    from app.ai.context.sections.tables_schema_section import TablesSchemaContext
    from app.ai.prompt_formatters import Table, TableColumn
    from app.schemas.data_source_schema import DataSourceSummarySchema

    tables = [
        Table(name="dbo.Customers", columns=[TableColumn(name="CustomerId", dtype="int")], pks=[], fks=[]),
        Table(name="dbo.usp_profile", columns=[], pks=[], fks=[], metadata_json=procedure_meta),
    ]
    info = DataSourceSummarySchema(id="ds1", name="Music", type="mssql", context=None)
    return TablesSchemaContext(data_sources=[TablesSchemaContext.DataSource(info=info, tables=tables)]
                               ).render_combined(top_k_per_ds=10)


def test_the_schema_marks_only_runnable_procedures_and_says_how_to_call_them():
    base = {"type": "routine", "routine": {"kind": "procedure", "signatures": ["dbo.usp_profile(@CustomerId int)"]}}
    runnable = {"type": "routine", "routine": {**base["routine"], "runnable": True}}
    plain = _schema_with(base)
    marked = _schema_with(runnable)
    assert 'runnable="true"' not in plain and "execute_query(" not in plain
    assert 'runnable="true"' in marked and "LIST of DataFrames" in marked
