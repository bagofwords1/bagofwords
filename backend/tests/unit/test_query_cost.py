"""Query cost: the static check of the final SQL, the rules the coder is
given, and what the query wrapper and the code loop do with a heavy query.

The contract:
  * `lint` names expensive shapes per engine and stays silent on the cheap
    spelling of the same request, on engines the shape does not hurt, and on
    text it cannot read;
  * while the coder can still rewrite, a heavy query is held back before
    anything is sent, once per run and outside the retry budget;
  * saved code that is re-run is never refused;
  * a statement whose timed-out call is still running is not sent again.
"""
import asyncio
import threading
from pathlib import Path

import pandas as pd
import pytest

from app.ai.code_execution import query_cost
from app.ai.code_execution.code_execution import (
    QueryCapturingClientWrapper,
    QueryStillRunningError,
    QueryTimeoutError,
    StreamingCodeExecutor,
)
from app.ai.code_execution.query_cost import ADVISORY, HEAVY, QueryCostError, lint
from app.ai.schemas.codegen import CodeGenContext, CodeGenRequest
from app.data_sources.clients.duckdb_client import DuckDBClient
from app.data_sources.clients.mssql_client import MSSQLClient
from app.data_sources.clients.postgresql_client import PostgresqlClient

GOLDEN = Path(__file__).resolve().parents[1] / "golden" / "sql"


def _codes(sql, dialect, severity=None):
    return {f.code for f in lint(sql, dialect) if severity in (None, f.severity)}


# ---------------------------------------------------------------------------
# The static check
# ---------------------------------------------------------------------------

REREAD_JOINED_CTE = """
WITH items AS (
  SELECT o.id AS order_id, p.name FROM orders o
  JOIN order_items i ON i.order_id = o.id JOIN products p ON p.id = i.product_id)
SELECT a.order_id, COUNT(*) AS n FROM items a JOIN items b ON b.order_id = a.order_id
GROUP BY a.order_id
"""


@pytest.mark.parametrize("dialect", ["tsql", "fabric", "bigquery", "clickhouse"])
def test_expensive_cte_read_twice_is_heavy_where_ctes_are_not_stored(dialect):
    assert "repeated_cte" in _codes(REREAD_JOINED_CTE, dialect, HEAVY)


@pytest.mark.parametrize("dialect", ["postgres", "mysql", "oracle", "snowflake"])
def test_cte_read_twice_is_fine_where_the_engine_stores_it(dialect):
    assert "repeated_cte" not in _codes(REREAD_JOINED_CTE, dialect)


def test_cte_read_through_another_cte_counts_every_run():
    sql = """
    WITH base AS (SELECT a.id, b.v FROM a JOIN b ON b.a_id = a.id),
         top AS (SELECT id FROM base UNION ALL SELECT id FROM base)
    SELECT id FROM top
    """
    finding = next(f for f in lint(sql, "tsql") if f.code == "repeated_cte")
    assert "base" in finding.message and "top" not in finding.message


@pytest.mark.parametrize("sql", [
    # One reference each.
    "WITH x AS (SELECT a.id FROM a JOIN b ON b.a_id = a.id) SELECT id FROM x",
    # A filtered single-table CTE read twice is two seeks, not a plan problem.
    "WITH d AS (SELECT id, v FROM t WHERE day >= 5) SELECT id FROM d UNION ALL SELECT v FROM d",
])
def test_single_reads_and_cheap_ctes_are_not_flagged(sql):
    assert "repeated_cte" not in _codes(sql, "tsql")


def test_an_ordered_cte_read_twice_is_not_cheap():
    # One table, no filter, but every reference sorts it again.
    sql = (
        "WITH s AS (SELECT TOP 100 id FROM sales ORDER BY amount DESC) "
        "SELECT id FROM s UNION ALL SELECT id FROM s"
    )
    assert "repeated_cte" in _codes(sql, "tsql", HEAVY)


@pytest.mark.parametrize("dialect", ["tsql", "postgres", "mysql", "oracle"])
def test_correlated_subquery_in_select_list_is_heavy(dialect):
    sql = "SELECT c.id, (SELECT MAX(o.total) FROM orders o WHERE o.customer_id = c.id) AS top FROM customers c"
    assert "correlated_select_subquery" in _codes(sql, dialect, HEAVY)


@pytest.mark.parametrize("sql", [
    # Not correlated: runs once.
    "SELECT c.id, (SELECT MAX(o.total) FROM orders o) AS top FROM customers c",
    # Correlated, but a filter (a semi-join), not a per-row projection.
    "SELECT c.id FROM customers c WHERE EXISTS (SELECT 1 FROM orders o WHERE o.customer_id = c.id)",
])
def test_uncorrelated_and_exists_subqueries_are_not_flagged(sql):
    assert "correlated_select_subquery" not in _codes(sql, "postgres")


def test_tsql_xml_concatenation_and_format_are_heavy():
    sql = """
    SELECT g.id, FORMAT(g.created, 'dd/MM/yyyy') AS created,
           STUFF((SELECT ', ' + m.name FROM members m WHERE m.group_id = g.id FOR XML PATH('')), 1, 2, '') AS names
    FROM groups g
    """
    assert {"for_xml_path", "format_function", "correlated_select_subquery"} <= _codes(sql, "tsql", HEAVY)


def test_words_inside_strings_and_other_names_are_not_functions():
    sql = "SELECT 'FORMAT(x) FOR XML PATH' AS note, t.format_code, FORMATMESSAGE('a') AS m FROM t"
    assert not _codes(sql, "tsql", HEAVY)


@pytest.mark.parametrize("on", [
    "l.name COLLATE DATABASE_DEFAULT = o.status COLLATE DATABASE_DEFAULT",
    "LOWER(l.name) = o.status",
    "CAST(l.id AS varchar(20)) = o.status",
])
def test_function_cast_or_collate_on_a_join_key_is_heavy(on):
    sql = f"SELECT o.id, l.label FROM orders o JOIN labels l ON {on}"
    assert "function_on_join_key" in _codes(sql, "tsql", HEAVY)


def test_bare_join_keys_are_not_flagged():
    sql = "SELECT o.id, l.label FROM orders o JOIN labels l ON l.name = o.status AND l.kind = 'S'"
    assert not lint(sql, "tsql")


def test_function_on_a_filtered_column_is_advice_not_a_block():
    codes = lint("SELECT id FROM orders WHERE YEAR(created) = 2026", "tsql")
    assert [f.severity for f in codes if f.code == "function_on_filter_column"] == [ADVISORY]
    # A cast to date is index-friendly on SQL Server and common everywhere.
    assert "function_on_filter_column" not in _codes(
        "SELECT id FROM orders WHERE CAST(created AS date) = CAST(GETDATE() AS date)", "tsql")


def test_literal_date_in_a_filter_is_advice():
    assert "date_literal" in _codes("SELECT id FROM t WHERE created >= '2031-03-09'", "snowflake", ADVISORY)
    assert "date_literal" not in _codes("SELECT id FROM t WHERE code = 'A-17' AND created >= CURRENT_DATE", "snowflake")


@pytest.mark.parametrize("dialect", ["duckdb", "sqlite", None])
def test_in_process_engines_and_non_sql_clients_are_not_checked(dialect):
    assert lint(REREAD_JOINED_CTE, dialect) == []


@pytest.mark.parametrize("sql", ["", "not sql (", "SHOW TABLES", "EXPLAIN SELECT 1"])
def test_text_that_is_not_a_readable_select_has_no_findings(sql):
    assert lint(sql, "mysql") == []


def test_a_dashboard_query_with_every_heavy_shape_is_flagged_on_every_count():
    """One SQL Server statement with an expensive CTE read twice, XML
    concatenation per order, FORMAT, and COLLATE on lookup joins."""
    sql = (GOLDEN / "tsql_reread_cte_xml_concat.sql").read_text()
    assert _codes(sql, "tsql", HEAVY) == {
        "repeated_cte", "correlated_select_subquery", "for_xml_path", "format_function", "function_on_join_key",
    }
    assert {"distinct_over_joins", "date_literal"} <= _codes(sql, "tsql", ADVISORY)


def test_the_same_request_written_cheaply_passes():
    sql = (GOLDEN / "tsql_single_pass_string_agg.sql").read_text()
    assert query_cost.blocking(lint(sql, "tsql")) == []


def test_findings_have_a_form_without_the_values_in_the_statement():
    """With "Allow LLM to see data" off the coder reads no value the statement
    carries (it may come from an earlier query): functions, columns and CTE
    names only."""
    sql = (
        "SELECT a.id FROM a JOIN b ON COALESCE(a.name, 'private cell') = b.name "
        "WHERE ISNULL(a.code, 'secret code') = 'X' AND a.created >= '2031-03-09'"
    )
    findings = lint(sql, "tsql")
    assert {"function_on_join_key", "function_on_filter_column", "date_literal"} <= {f.code for f in findings}
    shown = query_cost.feedback(findings)
    assert "private cell" in shown and "2031-03-09" in shown
    hidden = query_cost.feedback(findings, show_values=False)
    for value in ("private cell", "secret code", "2031-03-09"):
        assert value not in hidden
    # sqlglot reads T-SQL ISNULL as COALESCE.
    assert "COALESCE on a.name" in hidden and "COALESCE on a.code" in hidden
    assert str(QueryCostError(findings, show_values=False)) == hidden


def test_feedback_tells_the_coder_what_to_change():
    text = query_cost.feedback(lint((GOLDEN / "tsql_reread_cte_xml_concat.sql").read_text(), "tsql"))
    assert "not sent" in text.lower()
    for name in ("bundle_items", "STRING_AGG", "FORMAT", "COLLATE"):
        assert name in text


# ---------------------------------------------------------------------------
# The rules the coder is given
# ---------------------------------------------------------------------------

class _Mssql(MSSQLClient):
    def __init__(self, frame=None):
        self.sent = []
        self._frame = frame if frame is not None else pd.DataFrame({"x": [1]})
        self._bow_connection_id = None

    def execute_query(self, query, *args, **kwargs):
        self.sent.append(query)
        return self._frame


class _Postgres(PostgresqlClient):
    def __init__(self):
        pass


class _Duck(DuckDBClient):
    def __init__(self):
        pass


def test_prompt_rules_follow_the_engines_in_the_call():
    rules = query_cost.dialect_prompt_rules({"crm:mssql": _Mssql(), "dw:pg": _Postgres(), "files": _Duck()})
    assert "SQL Server" in rules and "STRING_AGG" in rules and "crm:mssql" in rules
    assert "PostgreSQL" in rules and "dw:pg" in rules
    assert "files" not in rules
    assert query_cost.dialect_prompt_rules({"files": _Duck(), "other": object()}) == ""
    assert query_cost.dialect_prompt_rules({}) == ""


class _RecordingLLM:
    def __init__(self):
        self.system = self.user = ""

    async def inference_stream_v2(self, messages, system=None, **kwargs):
        self.system, self.user = system or "", messages[0].content
        return
        yield  # pragma: no cover


class _Value:
    def __init__(self, value):
        self.value = value


class _Settings:
    """Organization settings with the "Query cost check" and "Allow LLM to
    see data" switches set."""

    def __init__(self, cost_check=True, see_data=True):
        self.cost_check = cost_check
        self.see_data = see_data

    def get_config(self, key, default=None):
        if key == query_cost.SETTING:
            return _Value(self.cost_check)
        if key == "allow_llm_see_data":
            return _Value(self.see_data)
        return default


async def _coder_prompt(ds_clients, cost_check=True):
    from app.ai.agents.coder.coder import Coder

    coder = Coder.__new__(Coder)
    coder.llm = _RecordingLLM()
    coder.organization_settings = _Settings(cost_check)
    coder.enable_llm_see_data = False
    coder.instruction_context_builder = None
    coder.context_hub = None
    await coder.generate_code(
        data_model=None, prompt="orders by status", interpreted_prompt="orders by status",
        schemas="<schemas/>", ds_clients=ds_clients, excel_files=[], code_and_error_messages=[],
        memories="", previous_messages=[], retries=0,
        context=CodeGenContext(user_prompt="orders by status", schemas_excerpt="<schemas/>"),
    )
    return coder.llm.system, coder.llm.user


@pytest.mark.asyncio
async def test_coder_prompt_carries_cost_rules_and_the_engine_of_the_call():
    system, user = await _coder_prompt({"crm:mssql": _Mssql()})
    assert query_cost.general_prompt_rules() in system
    assert "several smaller queries combined in pandas" in system
    assert "STRING_AGG" in user and "crm:mssql" in user
    # The system half is the cached prefix: it must not vary with the engine.
    other_system, other_user = await _coder_prompt({"dw:pg": _Postgres()})
    assert other_system == system
    assert "STRING_AGG" not in other_user and "PostgreSQL" in other_user


@pytest.mark.asyncio
async def test_coder_prompt_has_no_cost_rules_with_the_setting_off():
    system, user = await _coder_prompt({"crm:mssql": _Mssql()}, cost_check=False)
    assert "Query cost" not in system and "Query cost" not in user
    assert "STRING_AGG" not in user
    # The rule the coder had before the check existed.
    assert "one query per connection when the source can aggregate" in system


def test_the_setting_is_off_by_default():
    from app.models.organization_settings import OrganizationSettings
    from app.schemas.organization_settings_schema import OrganizationSettingsConfig

    assert OrganizationSettingsConfig().enable_query_cost_check.value is False
    # An organization whose stored settings predate the switch.
    assert query_cost.enabled(OrganizationSettings(config={})) is False
    assert query_cost.enabled(None) is False
    stored = {query_cost.SETTING: {"value": True, "name": "Query cost check", "description": ""}}
    assert query_cost.enabled(OrganizationSettings(config=stored)) is True


def test_wrapped_clients_resolve_to_their_engine():
    wrapped = QueryCapturingClientWrapper(_Mssql(), [], [])
    assert query_cost.dialect_of(wrapped) == "tsql"


# ---------------------------------------------------------------------------
# The query wrapper
# ---------------------------------------------------------------------------

HEAVY_SQL = "SELECT o.id, l.label FROM orders o JOIN labels l ON LOWER(l.name) = o.status"
LIGHT_SQL = "SELECT o.id, l.label FROM orders o JOIN labels l ON l.name = o.status"


def _wrapper(client, judge_query_cost=True, **kwargs):
    timings = []
    return QueryCapturingClientWrapper(
        client, [], timings, client_key="crm", judge_query_cost=judge_query_cost, **kwargs), timings


def test_nothing_is_judged_with_the_setting_off():
    client = _Mssql()
    # Even where the code loop would hold a heavy query back.
    wrapper, timings = _wrapper(client, judge_query_cost=False, hold_heavy_queries=True)
    assert len(wrapper.execute_query(HEAVY_SQL)) == 1
    assert client.sent == [HEAVY_SQL]
    assert "cost_findings" not in timings[0]


def test_wrappers_follow_the_organization_setting():
    from app.ai.code_execution.code_execution import wrap_clients_for_capture

    for settings, judged in ((None, False), (_Settings(False), False), (_Settings(True), True)):
        wrapped = wrap_clients_for_capture({"crm": _Mssql()}, [], [], organization_settings=settings)
        assert wrapped["crm"]._judge_query_cost is judged


def test_heavy_query_is_held_back_while_the_coder_can_rewrite():
    client = _Mssql()
    wrapper, timings = _wrapper(client, hold_heavy_queries=True)
    with pytest.raises(QueryCostError):
        wrapper.execute_query(HEAVY_SQL)
    assert client.sent == []
    assert timings[0]["error_type"] == "query_cost"
    assert {f["code"] for f in timings[0]["cost_findings"]} == {"function_on_join_key"}

    wrapper.execute_query(LIGHT_SQL)
    assert client.sent == [LIGHT_SQL]
    assert "cost_findings" not in timings[1]


def test_rerun_of_saved_code_is_never_refused_and_records_the_findings():
    client = _Mssql()
    wrapper, timings = _wrapper(client)
    assert len(wrapper.execute_query(HEAVY_SQL)) == 1
    assert client.sent == [HEAVY_SQL]
    assert timings[0]["cost_findings"] == [{"code": "function_on_join_key", "severity": HEAVY}]


def test_advice_alone_never_holds_a_query_back():
    client = _Mssql()
    wrapper, timings = _wrapper(client, hold_heavy_queries=True)
    wrapper.execute_query("SELECT id FROM orders WHERE YEAR(created) = 2026")
    assert len(client.sent) == 1
    assert [f["severity"] for f in timings[0]["cost_findings"]] == [ADVISORY]


class _Blocking(MSSQLClient):
    """A source whose first call hangs until released, like a statement the
    database keeps running after BOW stopped waiting."""

    def __init__(self):
        self.release = threading.Event()
        self.started = threading.Event()
        self.sent = []
        self._bow_connection_id = None

    def execute_query(self, query, *args, **kwargs):
        self.sent.append(query)
        if len(self.sent) == 1:
            self.started.set()
            self.release.wait(30)
        return pd.DataFrame({"x": [1]})


def test_statement_still_running_after_a_timeout_is_not_sent_again():
    client = _Blocking()
    wrapper, timings = _wrapper(client, query_timeout_seconds=1)
    sql = "SELECT id FROM big_table"
    try:
        with pytest.raises(QueryTimeoutError):
            wrapper.execute_query(sql)
        # Same statement, same connection.
        with pytest.raises(QueryStillRunningError):
            wrapper.execute_query(sql)
        assert timings[-1]["error_type"] == "still_running"
        assert len(client.sent) == 1
        # A different statement is unaffected.
        wrapper.execute_query("SELECT TOP 5 id FROM big_table")
        assert len(client.sent) == 2
    finally:
        client.release.set()
    # Once the first call has returned, the statement may run again.
    deadline = threading.Event()
    for _ in range(200):
        if not any(t.name == "bow_query_timeout_guard" and t.is_alive() for t in threading.enumerate()):
            break
        deadline.wait(0.01)
    wrapper.execute_query(sql)
    assert client.sent[-1] == sql


def test_whitespace_inside_a_literal_makes_a_different_statement():
    client = _Blocking()
    wrapper, _timings = _wrapper(client, query_timeout_seconds=1)
    try:
        with pytest.raises(QueryTimeoutError):
            wrapper.execute_query("SELECT id FROM t WHERE name = 'A  B'")
        wrapper.execute_query("SELECT id FROM t WHERE name = 'A B'")
        assert client.sent[-1] == "SELECT id FROM t WHERE name = 'A B'"
    finally:
        client.release.set()


def test_a_timed_out_statement_may_be_sent_again_with_the_setting_off():
    client = _Blocking()
    wrapper, _timings = _wrapper(client, judge_query_cost=False, query_timeout_seconds=1)
    sql = "SELECT id FROM big_table"
    try:
        with pytest.raises(QueryTimeoutError):
            wrapper.execute_query(sql)
        wrapper.execute_query(sql)
        assert client.sent == [sql, sql]
    finally:
        client.release.set()


# ---------------------------------------------------------------------------
# The code loop
# ---------------------------------------------------------------------------

def _code(sql, guarded=False):
    call = f'ds_clients["crm"].execute_query("""{sql}""")'
    if guarded:
        return (
            "def generate_df(ds_clients, excel_files):\n"
            "    import pandas as pd\n"
            "    try:\n"
            f"        return {call}\n"
            "    except Exception:\n"
            "        return pd.DataFrame({'x': [0]})\n"
        )
    return f"def generate_df(ds_clients, excel_files):\n    return {call}\n"


def _run_loop(codes, client, retries=2, cost_check=True, see_data=True, events_out=None):
    calls = []

    async def _gen(**kwargs):
        calls.append(list(kwargs["code_and_error_messages"]))
        return codes[min(len(calls) - 1, len(codes) - 1)]

    async def go():
        return [ev async for ev in StreamingCodeExecutor(
            organization_settings=_Settings(cost_check, see_data)).generate_and_execute_stream_v2(
            request=CodeGenRequest(context=CodeGenContext(user_prompt="x", schemas_excerpt=""), retries=retries),
            ds_clients={"crm": client},
            excel_files=[],
            code_generator_fn=_gen,
        )]

    events = asyncio.run(go())
    if events_out is not None:
        events_out.extend(events)
    return calls, next(e["payload"] for e in events if e["type"] == "done")


@pytest.mark.parametrize("guarded", [False, True], ids=["error escapes", "code catches the error"])
def test_heavy_query_gets_one_rewrite_with_the_reason(guarded):
    client = _Mssql()
    calls, done = _run_loop([_code(HEAVY_SQL, guarded), _code(LIGHT_SQL)], client)
    assert client.sent == [LIGHT_SQL]
    assert len(calls) == 2
    _failed_code, reason = calls[1][-1]
    assert "LOWER(l.name)" in reason
    assert done["errors"] == [] and len(done["df"]) == 1


def test_rewrite_is_outside_the_retry_budget():
    client = _Mssql()
    _calls, done = _run_loop([_code(HEAVY_SQL), _code(LIGHT_SQL)], client, retries=1)
    assert client.sent == [LIGHT_SQL]
    assert done["errors"] == []


def test_a_coder_that_cannot_avoid_the_shape_still_gets_an_answer():
    client = _Mssql()
    calls, done = _run_loop([_code(HEAVY_SQL)], client, retries=1)
    assert len(calls) == 2
    assert client.sent == [HEAVY_SQL]
    assert done["errors"] == [] and len(done["df"]) == 1
    assert done["query_timings"][0]["cost_findings"]


def test_the_loop_sends_a_heavy_query_as_written_with_the_setting_off():
    client = _Mssql()
    calls, done = _run_loop([_code(HEAVY_SQL), _code(LIGHT_SQL)], client, cost_check=False)
    assert len(calls) == 1
    assert client.sent == [HEAVY_SQL]
    assert done["errors"] == [] and len(done["df"]) == 1
    assert "cost_findings" not in done["query_timings"][0]


def test_the_rewrite_request_quotes_no_runtime_value_when_data_is_hidden():
    # The join's fallback value comes from an earlier query's rows.
    client = _Mssql(pd.DataFrame({"name": ["private cell"], "x": [1]}))
    leaky = (
        "def generate_df(ds_clients, excel_files):\n"
        "    v = ds_clients['crm'].execute_query('SELECT TOP 1 name FROM people')['name'][0]\n"
        "    return ds_clients['crm'].execute_query(\n"
        "        f\"SELECT a.id FROM a JOIN b ON COALESCE(a.name, '{v}') = b.name\")\n"
    )
    events = []
    calls, done = _run_loop([leaky, _code(LIGHT_SQL)], client, see_data=False, events_out=events)
    assert len(calls) == 2
    _failed_code, reason = calls[1][-1]
    assert "COALESCE on a.name" in reason
    assert "private cell" not in reason
    stdout = [str(e["payload"]) for e in events if e["type"] == "stdout"]
    assert stdout and not any("private cell" in text for text in stdout)
    assert done["errors"] == []


class _Cancelling(_Mssql):
    """An admin cancels every statement that reaches the source."""

    def execute_query(self, query, *args, **kwargs):
        from app.data_sources.query_executions import QueryKilledError

        self.sent.append(query)
        raise QueryKilledError(cancellation="cancelled")


@pytest.mark.parametrize("swallow_cancel", [False, True], ids=["cancel escapes", "code catches the cancel"])
def test_an_admin_cancellation_after_a_held_query_ends_the_run(swallow_cancel):
    """The code catches the cost refusal and runs a fallback that an admin
    cancels: the run ends there, with no rewrite and nothing sent again."""
    fallback = f'ds_clients["crm"].execute_query("""{LIGHT_SQL}""")'
    if swallow_cancel:
        fallback_block = (
            "        try:\n"
            f"            return {fallback}\n"
            "        except Exception:\n"
            "            return pd.DataFrame({'x': [0]})\n"
        )
    else:
        fallback_block = f"        return {fallback}\n"
    code = (
        "def generate_df(ds_clients, excel_files):\n"
        "    import pandas as pd\n"
        "    try:\n"
        f'        return ds_clients["crm"].execute_query("""{HEAVY_SQL}""")\n'
        "    except Exception:\n"
        + fallback_block
    )
    client = _Cancelling()
    calls, done = _run_loop([code, _code(LIGHT_SQL)], client)
    assert len(calls) == 1
    assert client.sent == [LIGHT_SQL]
    assert done["errors"] and done["df"] is None
