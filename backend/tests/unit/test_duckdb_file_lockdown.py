"""Connections over local files (CSV, QVD, PBIX, a Power BI Report Server
report's model) run agent SQL only as one SELECT over their own tables, on
an engine that cannot reach other files, extensions or the network.

Contract:
- the statement is read with DuckDB's own parser on a separate locked
  connection, which never opens a file; anything but one SELECT is refused
  (`ReadOnlyViolation`), and so are file readers, settings reads and
  SQL-in-a-string table functions;
- every table the SELECT reads is one of the connection's tables (or a CTE
  of the statement); anything else is refused (`TableScopeViolation`);
- the query connection itself is locked before agent SQL runs: even a
  statement that skipped the check cannot read another file, write one,
  load an extension or change the settings;
- a refusal keeps its type through the client and becomes the normal
  refusal (`UnsafeSQLError` / `TableAccessError`) through the sandbox, in
  both sandbox modes; a broken file still reports a connection error.

Real embedded DuckDB over scratch files under `tmp_path`; nothing touches
the network.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import duckdb
import pandas as pd
import pytest

import app.data_sources.clients.csv_client as csv_client_mod
import app.data_sources.clients.pbix_client as pbix_client_mod
import app.data_sources.clients.powerbi_report_server_client as pbirs_mod
import app.data_sources.clients.qvd_client as qvd_client_mod
from app.ai.code_execution.code_execution import StreamingCodeExecutor
from app.ai.code_execution.duckdb_guard import check_duckdb_file_query, inspect_duckdb_sql
from app.ai.code_execution.sql_guard import ReadOnlyViolation
from app.ai.code_execution.table_scope import TableScopeViolation
from app.ai.prompt_formatters import Table
from app.data_sources.clients._duckdb_lockdown import lock_connection
from app.data_sources.clients.csv_client import CSVClient
from app.data_sources.clients.pbix_client import PBIXClient
from app.data_sources.clients.powerbi_report_server_client import PowerBIReportServerClient
from app.data_sources.clients.qvd_client import QVDClient

_LINUX = sys.platform.startswith("linux")

_SALES = pd.DataFrame({"id": [1, 2, 3], "amount": [10, 20, 30]})
_CUSTOMERS = pd.DataFrame({"id": [1, 2], "name": ["a", "b"]})


def _sq(path) -> str:
    return str(path).replace("'", "''")


# ------------------------------------------------------------ scratch files

@pytest.fixture
def outside(tmp_path) -> Path:
    """A readable file that belongs to no connection."""
    d = tmp_path / "outside"
    d.mkdir()
    p = d / "other.csv"
    p.write_text("token\nhidden-value\n")
    return p


def _csv(tmp_path) -> CSVClient:
    d = tmp_path / "csv"
    d.mkdir()
    _SALES.to_csv(d / "sales.csv", index=False)
    _CUSTOMERS.to_csv(d / "customers.csv", index=False)
    return CSVClient(file_paths=f"{d}/*.csv")


def _qvd(tmp_path, monkeypatch) -> QVDClient:
    """QVD files whose Parquet cache is already in place (the converter is
    a separate binary; the cache is what queries read)."""
    d = tmp_path / "qvd"
    d.mkdir()
    monkeypatch.setattr(qvd_client_mod, "_CACHE_DIR", tmp_path / "qvd_cache")
    (tmp_path / "qvd_cache").mkdir()
    for name, df in (("sales", _SALES), ("customers", _CUSTOMERS)):
        src = d / f"{name}.qvd"
        src.write_bytes(b"qvd")
        df.to_parquet(QVDClient._cache_key(str(src))[1], index=False)
    return QVDClient(file_paths=f"{d}/*.qvd")


def _pbix(tmp_path, monkeypatch) -> PBIXClient:
    """A .pbix file whose model is already in the Parquet cache."""
    monkeypatch.setattr(pbix_client_mod, "_CACHE_DIR", tmp_path / "pbix_cache")
    f = tmp_path / "model.pbix"
    f.write_bytes(b"pbix")
    c = PBIXClient(str(f))
    cdir = c._cache_key(str(f))[1]
    cdir.mkdir(parents=True)
    for name, df in (("sales", _SALES), ("customers", _CUSTOMERS)):
        df.to_parquet(cdir / f"{name}.parquet", index=False)
    (cdir / "manifest.json").write_text(json.dumps({"sales": "sales.parquet", "customers": "customers.parquet"}))
    return c


class _PbirsReport:
    """A Power BI Report Server connection whose report's model is already in
    the Parquet cache, queried by its table name. Discovery (a server call)
    is the client's cached list."""

    TABLE = "pbix:Shop"

    def __init__(self, tmp_path, monkeypatch):
        monkeypatch.setattr(pbirs_mod, "_PBIX_DATA_CACHE_DIR", tmp_path / "pbirs_cache")
        self.client = PowerBIReportServerClient("http://pbirs.invalid", "u", "p")
        cdir = pbirs_mod._pbix_data_cache_dir("r1", "2026-01-01", self.client._cache_scope())
        cdir.mkdir(parents=True)
        for name, df in (("sales", _SALES), ("customers", _CUSTOMERS)):
            df.to_parquet(cdir / f"{name}.parquet", index=False)
        (cdir / "manifest.json").write_text(json.dumps({"sales": "sales.parquet", "customers": "customers.parquet"}))
        self.client._schemas_cache = [Table(
            name=self.TABLE, columns=[], pks=[], fks=[],
            metadata_json={"powerbi_report_server": {
                "report_type": "PowerBIReport", "report_id": "r1",
                "modified_date": "2026-01-01", "report_name": "Shop"}},
        )]

    def execute_query(self, sql):
        return self.client.execute_query(query=sql, table_name=self.TABLE)


_KINDS = ["csv", "qvd", "pbix", "pbirs"]


@pytest.fixture(params=_KINDS)
def files(request, tmp_path, monkeypatch):
    """(kind, client, run): `run(sql)` sends `sql` the way the agent's code
    does for that connection."""
    kind = request.param
    if kind == "csv":
        c = _csv(tmp_path)
        return kind, c, c.execute_query
    if kind == "qvd":
        c = _qvd(tmp_path, monkeypatch)
        return kind, c, c.execute_query
    if kind == "pbix":
        c = _pbix(tmp_path, monkeypatch)
        return kind, c, c.execute_query
    report = _PbirsReport(tmp_path, monkeypatch)
    return kind, report.client, report.execute_query


# ------------------------------------------------------------ reading a statement


@pytest.mark.parametrize("sql", [
    "SELECT 1; SELECT 2",
    "COPY sales TO 'out.csv'",
    "INSTALL httpfs",
    "LOAD httpfs",
    "ATTACH 'other.db'",
    "SET enable_external_access = true",
    "PRAGMA show_tables",
    "EXPLAIN SELECT 1",
    "",
])
def test_anything_but_one_select_is_refused(sql):
    with pytest.raises(ReadOnlyViolation):
        inspect_duckdb_sql(sql)


@pytest.mark.parametrize("sql, refusal", [
    ("SHOW TABLES FROM other_schema", TableScopeViolation),
    ("SHOW TABLES FROM other_db.main", TableScopeViolation),
    ("SHOW TABLES FROM memory.other_schema", TableScopeViolation),
    ("SHOW TABLES FROM main.memory", TableScopeViolation),
    ("SHOW ALL TABLES", ReadOnlyViolation),
])
def test_a_show_of_another_schema_or_of_every_database_is_refused_by_policy(sql, refusal):
    """They name a target beyond the connection's own tables."""
    with pytest.raises(refusal):
        check_duckdb_file_query(sql, _VIEWS)


def _serializing_as(monkeypatch, tree):
    import app.ai.code_execution.duckdb_guard as guard
    monkeypatch.setattr(guard, "_serialize", lambda sql: tree)


@pytest.mark.parametrize("tree", [
    {"error": False, "statements": [{}]},
    {"error": False, "statements": [{"node": {}}]},
    {"error": False, "statements": [{"node": {"type": "SOME_FUTURE_NODE"}}]},
    {"error": False, "statements": ["SELECT 1"]},
])
def test_a_statement_whose_root_is_not_a_query_node_is_refused(monkeypatch, tree):
    _serializing_as(monkeypatch, tree)
    with pytest.raises(ReadOnlyViolation):
        check_duckdb_file_query("SELECT 1", _VIEWS)


def test_a_broken_inspector_connection_is_logged_and_rebuilt(monkeypatch, caplog):
    """The statement that met it is refused; the next one gets a working
    inspector instead of the same failure for the life of the process."""
    import logging

    import app.ai.code_execution.duckdb_guard as guard

    closed = duckdb.connect(":memory:")
    closed.close()
    monkeypatch.setattr(guard, "_CONNECTION", closed)
    logging.getLogger(guard.__name__).disabled = False
    with caplog.at_level(logging.ERROR, logger=guard.__name__):
        with pytest.raises(ReadOnlyViolation):
            inspect_duckdb_sql("SELECT * FROM sales")
    errors = [r for r in caplog.records if r.name == guard.__name__ and r.levelno == logging.ERROR]
    assert errors and "ConnectionException" in errors[0].getMessage()
    assert inspect_duckdb_sql("SELECT * FROM sales").tables == frozenset({("", "", "sales")})


# ------------------------------------------------------------ the check

_VIEWS = ["sales", "customers"]
# A USING KEY recursive CTE whose recursive part also reads the rows kept so
# far (recurring.r); it stops after n = 3.
_KEYED_RECURSIVE = (
    "WITH RECURSIVE r USING KEY (n) AS (SELECT 1 AS n UNION "
    "SELECT r.n + 1 FROM r JOIN recurring.r k ON k.n = r.n WHERE r.n < 3) SELECT n FROM r ORDER BY n"
)


@pytest.mark.parametrize("sql", [
    "WITH t AS (SELECT * FROM sales) SELECT * FROM t",
    "WITH a AS (SELECT * FROM sales), b AS (SELECT * FROM a) SELECT * FROM b",
    "WITH sales AS (SELECT * FROM sales WHERE amount > 10) SELECT * FROM sales",
    "WITH t AS (SELECT * FROM sales) SELECT (SELECT count(*) FROM t) AS n FROM t",
    "WITH t AS (SELECT * FROM sales) SELECT * FROM (WITH u AS (SELECT * FROM t) SELECT * FROM u)",
    "WITH t AS (SELECT 1 AS v) SELECT * FROM (WITH t AS (SELECT * FROM t) SELECT * FROM t)",
    "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM r WHERE n < 3) SELECT * FROM r",
    "WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n + 1 FROM (SELECT * FROM r) q WHERE n < 3), "
    "s AS (SELECT * FROM r) SELECT * FROM s",
    "WITH RECURSIVE r USING KEY (n) AS (SELECT 1 AS n UNION SELECT n + 1 FROM r WHERE n < 3) SELECT * FROM r",
    _KEYED_RECURSIVE,
    "WITH t AS (SELECT * FROM sales) SELECT * FROM sales UNION ALL SELECT * FROM t",
])
def test_ctes_in_their_scope_pass(sql):
    check_duckdb_file_query(sql, _VIEWS)


# ------------------------------------------------------------ the locked engine


_LOCK_REFUSED = "Refusing to query files without the engine locked"
# lock_connection's keyword for each setting it locks.
_KWARG = {"allowed_paths": "paths", "allowed_directories": "directories"}
# A path DuckDB cannot take: its NUL ends the quoted literal.
_UNSETTABLE = "/a" + chr(0) + "b/"


@pytest.mark.parametrize("locked", [False, True], ids=["fresh_engine", "engine_locked_already"])
@pytest.mark.parametrize("setting", ["allowed_paths", "allowed_directories"])
def test_a_setting_duckdb_cannot_take_is_refused_under_its_own_name(setting, locked):
    con = duckdb.connect(":memory:", config={"lock_configuration": True} if locked else {})
    try:
        with pytest.raises(RuntimeError, match=rf"{_LOCK_REFUSED} \({setting}\)"):
            lock_connection(con, **{_KWARG[setting]: [_UNSETTABLE]})
    finally:
        con.close()


class _FailsOnCall:
    """A connection whose `fail_at`-th statement (counting from 0) fails as
    DuckDB fails; every other one runs on `con`."""

    def __init__(self, con, fail_at=None):
        self._con, self._fail_at, self.calls = con, fail_at, 0

    def execute(self, sql, *args):
        n, self.calls = self.calls, self.calls + 1
        if n == self._fail_at:
            raise duckdb.IOException("the engine went away")
        return self._con.execute(sql, *args)


def test_any_statement_of_lock_down_that_fails_is_a_refusal(tmp_path):
    own = tmp_path / "own.csv"
    _SALES.to_csv(own, index=False)

    def fresh():
        return duckdb.connect(":memory:")

    counting = _FailsOnCall(fresh())
    lock_connection(counting, paths=[str(own)], directories=[f"{tmp_path}/"])
    counting._con.close()
    assert counting.calls > 0
    for fail_at in range(counting.calls):
        con = fresh()
        try:
            with pytest.raises(RuntimeError, match=_LOCK_REFUSED):
                lock_connection(_FailsOnCall(con, fail_at), paths=[str(own)],
                          directories=[f"{tmp_path}/"])
        finally:
            con.close()


# ------------------------------------------------------------ through each client


def test_each_connection_refuses_a_copy_onto_its_own_file(files):
    kind, client, run = files
    with pytest.raises(ReadOnlyViolation):
        run("COPY (SELECT 1 AS id) TO 'copied.csv'")


def test_a_qvd_table_whose_cache_is_not_built_is_named_as_not_ready(tmp_path, monkeypatch):
    client = _qvd(tmp_path, monkeypatch)
    pending = tmp_path / "qvd" / "orders.qvd"
    pending.write_bytes(b"qvd")  # listed by discovery, no Parquet cache yet
    assert "orders" in [t.name for t in client.get_tables()]
    with pytest.raises(TableScopeViolation, match="not built yet") as info:
        client.execute_query("SELECT * FROM orders")
    assert "orders" in str(info.value)
    assert client.execute_query("SELECT count(*) AS n FROM sales")["n"].tolist() == [3]


def test_a_pbix_table_whose_cache_could_not_be_built_is_named_as_not_ready(tmp_path, monkeypatch):
    """A second file whose model discovery already read, but whose Parquet
    cache the query path cannot build (here: over the size limit)."""
    client = _pbix(tmp_path, monkeypatch)
    pending = tmp_path / "pending.pbix"
    pending.write_bytes(b"pbix-pending")
    pdir = client._cache_key(str(pending))[1]
    pdir.mkdir(parents=True)
    (pdir / "schema.json").write_text(json.dumps(
        {"tables": [{"name": "orders", "columns": [{"name": "id", "dtype": "int64"}]}], "relationships": []}))
    client = PBIXClient(f"{client.file_paths_raw}\n{pending}")
    monkeypatch.setattr(pbix_client_mod, "PBIX_MAX_BYTES", len(b"pbix-pending") - 1)
    assert "orders" in [t.name for t in client.get_tables()]
    with pytest.raises(TableScopeViolation, match="not built yet") as info:
        client.execute_query("SELECT * FROM orders")
    assert "orders" in str(info.value)
    assert client.execute_query("SELECT count(*) AS n FROM sales")["n"].tolist() == [3]


# ------------------------------------------------------------ the code loop

_COUNT = "SELECT count(*) AS n FROM sales"


def _code(statement: str) -> str:
    return f"def generate_df(ds_clients, excel_files):\n    return ds_clients['files'].execute_query({statement!r})\n"


class _DataHidden:
    """Organization settings with "Allow LLM to see data" off; every other
    setting is left at its default."""

    class _Off:
        value = False

    def get_config(self, key, default=None):
        return self._Off() if key == "allow_llm_see_data" else default


def _code_loop(client, statements, organization_settings=None):
    """generate_and_execute with the coder (the LLM) stubbed: attempt i
    gets the code for statements[i]. Everything below the coder is real."""
    return _program_loop(client, [_code(s) for s in statements], organization_settings)


def _program_loop(client, programs, organization_settings=None):
    """As _code_loop, with attempt i getting programs[i] as written."""
    import asyncio

    from app.ai.schemas.codegen import CodeGenContext, CodeGenRequest

    calls = []

    async def coder(**kwargs):
        calls.append(kwargs)
        return programs[min(len(calls), len(programs)) - 1]

    async def go():
        executor = StreamingCodeExecutor(organization_settings=organization_settings)
        return [ev async for ev in executor.generate_and_execute_stream_v2(
            request=CodeGenRequest(context=CodeGenContext(user_prompt="x", schemas_excerpt=""), retries=3),
            ds_clients={"files": client}, excel_files=[], code_generator_fn=coder,
        )]

    events = asyncio.run(go())
    return events[-1]["payload"], events, calls


# The last names a table whose name redaction cuts: the name the agent wrote
# is hidden, and the list still reaches the coder and the planner.
_CUT_NAME = 'SELECT * FROM "sa (les"'
_LISTS_THE_TABLES = ["DESCRIBE sales", "SELECT * FROM salez", _CUT_NAME]


@pytest.mark.parametrize("statement", _LISTS_THE_TABLES)
def test_with_data_hidden_the_planner_and_its_replay_keep_the_table_list(mode, tmp_path, statement):
    from app.ai.context.hidden_data import hide_data_for_replay
    from app.ai.tools.implementations.create_data import CreateDataTool

    done, _events, _calls = _code_loop(_csv(tmp_path), [statement], organization_settings=_DataHidden())
    observation = CreateDataTool.build_execution_failure_observation(done["errors"], done["query_timings"])
    assert "customers, sales" in observation["error"]["db_message"], observation
    replayed = hide_data_for_replay({"observation": observation}, "create_data")["observation"]
    assert "customers, sales" in replayed["error"]["db_message"], replayed


# Code that catches a refusal and carries on. The refusal still ends the
# attempt: no retry, no rows, and it is audited as when it escapes.
_REFUSED = {
    "table_access": "SELECT * FROM salez",
    "unsafe_sql": "COPY (SELECT 1) TO 'copied.csv'",
}
_AFTER_THE_CATCH = {
    "raises_a_fixable_error": "    return ds_clients['files'].execute_query('SELEC 1')\n",
    "returns_rows": f"    return ds_clients['files'].execute_query({_COUNT!r})\n",
    "returns_none": "    return None\n",
}


def _catching(statement: str, after: str) -> str:
    return (
        "def generate_df(ds_clients, excel_files):\n"
        "    try:\n"
        f"        ds_clients['files'].execute_query({statement!r})\n"
        "    except Exception:\n"
        "        pass\n"
        f"{after}"
    )


def _create_data_run(client, program, monkeypatch):
    """CreateDataTool's public stream with the coder stubbed and the audit
    writer recorded; the code loop and the connection are real."""
    import asyncio

    from app.ai.tools.implementations import create_data as create_data_module

    audits = []

    class _Coder:
        def __init__(self, **_kwargs):
            self.reasoning_ms = None

        async def generate_code(self, **_kwargs):
            return program

    async def _audit(_runtime_ctx, action, *args, **kwargs):
        audits.append((action, kwargs.get("details") or (args[2] if len(args) > 2 else None)))

    class _SchemaBuilder:
        """The connection's schema, as the context hub would build it."""

        async def build(self, **_kwargs):
            ds = SimpleNamespace(info=SimpleNamespace(id="ds-files"), tables=[SimpleNamespace(name="sales")])
            return SimpleNamespace(data_sources=[ds], render_combined=lambda **_kw: "sales(id, amount)")

    monkeypatch.setattr(create_data_module, "Coder", _Coder)
    monkeypatch.setattr(create_data_module, "log_tool_audit", _audit)
    runtime_ctx = {
        "ds_clients": {"files": client}, "excel_files": [],
        "context_hub": SimpleNamespace(schema_builder=_SchemaBuilder(), db=None),
    }

    async def go():
        tool = create_data_module.CreateDataTool()
        return [e async for e in tool.run_stream({
            "title": "Sales", "user_prompt": "Count sales", "interpreted_prompt": "Count sales",
            "tables_by_source": [{"data_source_id": "ds-files", "tables": ["sales"]}],
        }, runtime_ctx)]

    return asyncio.run(go()), audits


@pytest.mark.parametrize("caught", [False, True], ids=["escaped", "caught"])
@pytest.mark.parametrize("violation", sorted(_REFUSED))
def test_create_data_audits_a_refusal_whether_or_not_the_code_caught_it(mode, tmp_path, monkeypatch, violation, caught):
    program = (_catching(_REFUSED[violation], _AFTER_THE_CATCH["returns_rows"]) if caught
               else _code(_REFUSED[violation]))
    events, audits = _create_data_run(_csv(tmp_path), program, monkeypatch)
    blocked = [details for action, details in audits if action == "security.unsafe_sql_blocked"]
    assert [d["violation_type"] for d in blocked] == [violation], audits
    assert events[-1].payload["output"]["success"] is False


@pytest.mark.parametrize("kind", ["csv", "qvd", "pbix"])
def test_the_query_connection_is_locked_before_any_statement(kind, tmp_path, monkeypatch, outside):
    """Statements that skip the check meet a locked engine: the client's
    own connection cannot read another file, write its own, or unlock."""
    client = {"csv": lambda: _csv(tmp_path), "qvd": lambda: _qvd(tmp_path, monkeypatch),
              "pbix": lambda: _pbix(tmp_path, monkeypatch)}[kind]()
    # A file one of the connection's tables reads.
    own = next(p for p in sorted(tmp_path.rglob("*"))
               if p.suffix in (".csv", ".parquet") and "outside" not in p.parts)
    before = own.read_bytes()
    with client.connect() as con:
        assert con.execute("SELECT count(*) FROM sales").fetchone()[0] == 3
        with pytest.raises(duckdb.Error):
            con.execute(f"SELECT * FROM read_csv_auto('{_sq(outside)}')")
        with pytest.raises(duckdb.Error):
            con.execute(f"COPY (SELECT 1) TO '{_sq(own)}'")
        with pytest.raises(duckdb.Error):
            con.execute("SET enable_external_access = true")
    assert own.read_bytes() == before


@pytest.mark.parametrize("kind", ["csv", "qvd", "pbix"])
def test_a_connection_that_cannot_be_locked_is_never_handed_out(kind, tmp_path, monkeypatch):
    client = {"csv": lambda: _csv(tmp_path), "qvd": lambda: _qvd(tmp_path, monkeypatch),
              "pbix": lambda: _pbix(tmp_path, monkeypatch)}[kind]()
    module = {"csv": csv_client_mod, "qvd": qvd_client_mod, "pbix": pbix_client_mod}[kind]
    real_connect = duckdb.connect

    def connect_locked(*args, **kwargs):
        return real_connect(":memory:", config={"lock_configuration": True})

    monkeypatch.setattr(module.duckdb, "connect", connect_locked)
    with pytest.raises(RuntimeError, match="Error connecting to"):
        with client.connect():
            raise AssertionError("an unlocked connection was handed out")


# ------------------------------------------------------------ through the sandbox

@pytest.fixture(params=[
    "inprocess",
    pytest.param("subprocess", marks=pytest.mark.skipif(not _LINUX, reason="sandbox child needs Linux")),
])
def mode(request, monkeypatch):
    monkeypatch.setenv("BOW_CODE_SANDBOX", request.param)
    if request.param == "inprocess":
        # In-process mode is for local development only; CI runs with
        # ENVIRONMENT=production, so the test names the environment itself.
        monkeypatch.setenv("ENVIRONMENT", "development")
    return request.param
