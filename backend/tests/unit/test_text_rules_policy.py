"""Which per-engine text rules refuse a query and which only log
(`app/ai/code_execution/text_rules.py`).

The contract, through `ensure_read_only` and `enforce_table_scope`:

- the core refuses on every SQL connection, whatever the policy: a write,
  two statements, a NUL;
- a text rule only logs (rule, family, connection; never the query text)
  on a connection whose database refuses every write itself (SQLite opened
  read-only, file connectors not unrestricted), and the query passes;
- everywhere else a text rule refuses: every engine whose database does not
  refuse writes (a misread text can hide one there), a connection whose
  table selection disables a table, DuckDB, `features.sql_text_rules_enforced`
  on, and a check outside a client's policy.

Every per-rule refusal itself is pinned in `test_sql_guard_dialects.py`.
"""

from __future__ import annotations

import importlib
import logging

import pytest

from app.ai.code_execution import text_rules
from app.ai.code_execution.client_profiles import _CLIENT_TABLE
from app.ai.code_execution.sql_guard import ReadOnlyViolation, check_sql, ensure_read_only
from app.ai.code_execution.table_scope import (
    TABLE_SCOPE_ATTR,
    TableScope,
    TableScopeViolation,
    enforce_table_scope,
)
from app.settings.config import settings

LOG_LINE = "sql_guard.text_rule_log_only"
TEXT_RULES_LOGGER = "app.ai.code_execution.text_rules"
EM_QUAD = chr(0x2001)
VT = chr(0x0B)
CR = chr(0x0D)
NUL = chr(0)
BS = chr(0x5C)


def _client(family: str, *, scope: TableScope | None = None, connection_id: str = "conn-1"):
    """A real client of the registered family, with no connection."""
    for (module, name), entry in _CLIENT_TABLE.items():
        if entry.family == family:
            client = object.__new__(getattr(importlib.import_module(module), name))
            if family == "DuckDBClient":
                client.__init__(database="/data/warehouse.duckdb")
            client._bow_connection_id = connection_id
            if scope is not None:
                setattr(client, TABLE_SCOPE_ATTR, scope)
            return client
    raise KeyError(family)


def _families(kind: str) -> list[str]:
    return sorted(e.family for e in _CLIENT_TABLE.values() if e.profile is not None and e.profile.kind == kind)


SQL_FAMILIES = _families("sql")
NONPARSING_FAMILIES = _families("nonparsing_sql")
LEXED_FAMILIES = {"AwsRedshiftClient", "PostgresqlClient"}
DUCKDB_FAMILIES = {"DuckDBClient", "IcebergClient", "PostgresqlMultiClient"}
# Families whose database refuses writes, so their text rules may log only.
BACKSTOPPED = {"SqliteClient"}
UNBACKSTOPPED_SQL = sorted(set(SQL_FAMILIES) - LEXED_FAMILIES - BACKSTOPPED)

PARTIAL = TableScope.from_names(active=["orders", "events"], inactive=["secret"])
FULL = TableScope.from_names(active=["orders", "events", "secret"], inactive=[])


@pytest.fixture(autouse=True)
def _rules_follow_the_policy(monkeypatch):
    monkeypatch.setattr(settings.bow_config.features, "sql_text_rules_enforced", False)
    monkeypatch.setattr("app.data_sources.clients._duckdb_lockdown.unrestricted", lambda: False)


def _logged(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith(LOG_LINE)]


def _text_rule_only(family: str) -> str:
    """A read that only a text rule refuses on `family` (the core passes it)."""
    if family in NONPARSING_FAMILIES:
        return "SELECT id" + VT + "FROM orders"
    if family == "MSSQLClient":
        # SQL Server reads every space outside ASCII as one.
        return "SELECT $1 AS a FROM orders"
    if family in DUCKDB_FAMILIES:
        # DuckDB reads U+2001 as a space, and a zero-width space as one too,
        # where sqlglot reads part of a name.
        return "SELECT id" + chr(0x200B) + "FROM orders"
    return "SELECT id" + EM_QUAD + "FROM orders"


# A text rule that hides a write from the core, on engines whose database
# does not refuse it: SQL Server reads a money constant and SELECT ... INTO,
# which creates the table (run on SQL Server 2019 in the feedback loop);
# the engines without a parser dialect read the DELETE after `//`, after a
# nested comment's first end, or after a line break other than a newline.
HIDDEN_WRITES = [
    ("MSSQLClient", "SELECT x = $1.into t3 FROM orders"),
    ("MsFabricClient", "SELECT x = $1.into t3 FROM orders"),
    ("SybaseClient", "SELECT 1 // '\n; DELETE FROM orders --'"),
    ("PinotClient", "SELECT 1 // '\n; DELETE FROM orders --'"),
    ("Db2Client", "SELECT 1 FROM SYSIBM.SYSDUMMY1 /* /* */ ' */ ; DELETE FROM T --'"),
    ("VerticaClient", "SELECT $$'$$ AS a; DROP TABLE orders --'"),
] + [(family, "SELECT 1 FROM t -- x" + CR + "; DELETE FROM orders") for family in NONPARSING_FAMILIES]


# ----------------------------------------------------------------- the core

CORE_REFUSED = [
    "DELETE FROM orders",
    "SELECT 1; DELETE FROM orders",
    "UPDATE orders SET id = 1",
    "DROP TABLE orders",
    "SELECT 1" + NUL,
    "SELECT 1 AS a -- note" + CR + "DELETE FROM orders WHERE id = 2",
]


@pytest.mark.parametrize("family", sorted(BACKSTOPPED))
@pytest.mark.parametrize("sql", CORE_REFUSED)
def test_the_core_refuses_where_the_text_rules_only_log(family, sql):
    with pytest.raises(ReadOnlyViolation):
        ensure_read_only(_client(family), sql)


@pytest.mark.parametrize("family", SQL_FAMILIES + NONPARSING_FAMILIES)
@pytest.mark.parametrize("sql", CORE_REFUSED)
def test_every_connection_refuses_writes_and_second_statements(family, sql):
    with pytest.raises(ReadOnlyViolation):
        ensure_read_only(_client(family), sql)


# ---------------------------------- log only where the database refuses writes

@pytest.mark.parametrize("family", sorted(BACKSTOPPED))
def test_a_text_rule_only_logs_where_the_database_refuses_writes(family, caplog):
    caplog.set_level(logging.WARNING, logger=TEXT_RULES_LOGGER)
    sql = _text_rule_only(family)
    assert ensure_read_only(_client(family), sql) == sql
    lines = _logged(caplog)
    assert lines, "the rule that would have refused is logged"
    for message in lines:
        assert f"family={family}" in message and "connection=conn-1" in message
        assert "orders" not in message, "the query text is never logged"


@pytest.mark.parametrize("family", sorted(BACKSTOPPED))
@pytest.mark.parametrize("sql", [
    "SELECT id /* see /* below */ FROM orders",
    "SELECT id" + CR + "FROM orders",
    "SELECT id FROM orders -- note" + chr(0x2028),
])
def test_ordinary_reads_a_text_rule_refused_run_where_the_database_refuses_writes(family, sql):
    assert ensure_read_only(_client(family), sql) == sql


def test_a_query_that_passes_every_rule_logs_nothing(caplog):
    caplog.set_level(logging.WARNING, logger=TEXT_RULES_LOGGER)
    ensure_read_only(_client("SqliteClient"), "SELECT id FROM orders")
    assert not _logged(caplog)


def test_unrestricted_file_connectors_open_sqlite_read_write_so_its_rules_refuse(monkeypatch):
    monkeypatch.setattr("app.data_sources.clients._duckdb_lockdown.unrestricted", lambda: True)
    with pytest.raises(ReadOnlyViolation):
        ensure_read_only(_client("SqliteClient"), _text_rule_only("SqliteClient"))


# -------------------------------------- refuse wherever the database does not

@pytest.mark.parametrize("family", UNBACKSTOPPED_SQL + NONPARSING_FAMILIES)
def test_every_text_rule_refuses_where_the_database_does_not_refuse_writes(family, caplog):
    caplog.set_level(logging.WARNING, logger=TEXT_RULES_LOGGER)
    with pytest.raises(ReadOnlyViolation):
        ensure_read_only(_client(family), _text_rule_only(family))
    assert not _logged(caplog)


@pytest.mark.parametrize("family,sql", HIDDEN_WRITES)
def test_a_write_a_text_rule_hides_from_the_core_is_refused(family, sql):
    with pytest.raises(ReadOnlyViolation):
        ensure_read_only(_client(family), sql)


@pytest.mark.parametrize("family", sorted(BACKSTOPPED))
def test_every_text_rule_refuses_while_the_table_selection_disables_a_table(family):
    client = _client(family, scope=PARTIAL)
    with pytest.raises((ReadOnlyViolation, TableScopeViolation)):
        checked = ensure_read_only(client, _text_rule_only(family))
        enforce_table_scope(client, checked)


@pytest.mark.parametrize("family", sorted(BACKSTOPPED))
def test_a_selection_that_disables_nothing_keeps_the_policy(family):
    client = _client(family, scope=FULL)
    checked = ensure_read_only(client, _text_rule_only(family))
    enforce_table_scope(client, checked)


@pytest.mark.parametrize("family", sorted(BACKSTOPPED))
def test_the_setting_puts_every_rule_back_on(family, monkeypatch):
    monkeypatch.setattr(settings.bow_config.features, "sql_text_rules_enforced", True)
    with pytest.raises(ReadOnlyViolation):
        ensure_read_only(_client(family), _text_rule_only(family))


def test_duckdb_in_the_api_process_keeps_every_rule_on():
    with pytest.raises(ReadOnlyViolation):
        ensure_read_only(_client("DuckDBClient"), _text_rule_only("DuckDBClient"))


def test_a_check_outside_a_clients_policy_keeps_every_rule_on():
    with pytest.raises(ReadOnlyViolation):
        check_sql(_text_rule_only("SqliteClient"), "sqlite")


def test_the_policy_does_not_outlive_the_check():
    ensure_read_only(_client("SqliteClient"), _text_rule_only("SqliteClient"))
    with pytest.raises(ReadOnlyViolation):
        check_sql(_text_rule_only("SqliteClient"), "sqlite")


# -------------------------------------------------------------- the switch

def test_only_registered_families_lose_their_text_rules():
    for family in SQL_FAMILIES + NONPARSING_FAMILIES:
        policy = text_rules.policy_for(_client(family))
        assert (policy is not None) == (family in BACKSTOPPED), family
