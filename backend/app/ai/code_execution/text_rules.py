"""Which of the per-engine text rules refuse a query, and which only log.

The read-only check has two layers:

- The core, always enforced: the query is text, holds no NUL, is one
  statement, is a read (parsed, or read word by word when it does not
  parse), names no denied function, and, for DuckDB, passes the engine's own
  parser. Postgres and Redshift text is read by their own lexer, whose text
  is what is sent; that is core too.
- The text rules (`sql_guard.check_engine_reading` and the extra rules for
  engines without a parser dialect): places where an engine may read the
  text differently from sqlglot (comments, quotes, spaces, digits). Each
  rule has a name below.

A text rule only logs (`sql_guard.text_rule_log_only`, with the rule, the
client family and the connection id; never the query text) when the
database itself refuses every write the query could make
(`database_refuses_writes`), and refuses in every other case:

- a misread text can hide a write the core does not see: on SQL Server
  `SELECT x = $1.into t3 FROM orders` reads to sqlglot as a name and a field,
  and to the server as a money constant and SELECT ... INTO, which creates
  the table (run on SQL Server 2019); on the engines without a parser
  dialect, a `//`, a nested comment or another line break hides a DELETE. So
  a rule may only log where the database is the backstop;
- the connection's table selection disables a table: table selection has
  no database behind it and reads the query as sqlglot does;
- the client family is checked in full (`FULLY_ENFORCED_FAMILIES`): DuckDB
  runs inside the API process, where a misread text reaches the server's
  own files;
- `features.sql_text_rules_enforced` is on;
- the check runs outside a client's policy (a client's own dispatch-time
  check, a caller with no client).

Adding an engine's database-level read-only (a read-only transaction or
session mode) and registering it in `_DATABASE_REFUSES_WRITES` is what moves
that engine's text rules to log-only.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# Rule names. A rule raised under another name is enforced (see `enforces`).
NON_ASCII_SPACE = "non_ascii_space"
INVISIBLE_SPACE = "invisible_space"
NAMES_OUTSIDE_ASCII = "names_outside_ascii"
OTHER_LINE_BREAK = "other_line_break"
BRACE_HASH_COMMENT = "brace_hash_comment"
COMMENT_INSIDE_COMMENT = "comment_inside_comment"
DOUBLE_SLASH_COMMENT = "double_slash_comment"
DOLLAR_QUOTE = "dollar_quote"
UNKNOWN_LEXER_BACKSLASH = "unknown_lexer_backslash"
UNKNOWN_LEXER_DIGIT_LED_NAMES = "unknown_lexer_digit_led_names"
ATHENA_BACKSLASH = "athena_backslash"
ORACLE_ALTERNATIVE_QUOTES = "oracle_alternative_quotes"
HIVE_BLOCK_COMMENT = "hive_block_comment"
BIGQUERY_BACKTICK_BACKSLASH = "bigquery_backtick_backslash"
CLICKHOUSE_CURLY_QUOTES = "clickhouse_curly_quotes"
CLICKHOUSE_QUOTED_NAME_BACKSLASH = "clickhouse_quoted_name_backslash"
CLICKHOUSE_NUMBER_AFTER_A_LONE_DOT = "clickhouse_number_after_a_lone_dot"
SPARK_COMMENT_BACKSLASH = "spark_comment_backslash"
MYSQL_COMMENTS = "mysql_comments"
MYSQL_ESCAPED_QUOTES = "mysql_escaped_quotes"
MYSQL_BRACKETS = "mysql_brackets"
MYSQL_DIGIT_LED_NAMES = "mysql_digit_led_names"
TSQL_GLUED_CONSTANTS = "tsql_glued_constants"
TSQL_CURRENCY_SIGNS = "tsql_currency_signs"

ALL_RULES = frozenset({
    NON_ASCII_SPACE, INVISIBLE_SPACE, NAMES_OUTSIDE_ASCII, OTHER_LINE_BREAK, BRACE_HASH_COMMENT,
    COMMENT_INSIDE_COMMENT, DOUBLE_SLASH_COMMENT, DOLLAR_QUOTE, UNKNOWN_LEXER_BACKSLASH,
    UNKNOWN_LEXER_DIGIT_LED_NAMES, ATHENA_BACKSLASH, ORACLE_ALTERNATIVE_QUOTES, HIVE_BLOCK_COMMENT,
    BIGQUERY_BACKTICK_BACKSLASH, CLICKHOUSE_CURLY_QUOTES, CLICKHOUSE_QUOTED_NAME_BACKSLASH,
    CLICKHOUSE_NUMBER_AFTER_A_LONE_DOT, SPARK_COMMENT_BACKSLASH, MYSQL_COMMENTS, MYSQL_ESCAPED_QUOTES,
    MYSQL_BRACKETS, MYSQL_DIGIT_LED_NAMES, TSQL_GLUED_CONSTANTS, TSQL_CURRENCY_SIGNS,
})

# Client families checked in full: DuckDB in the API process.
FULLY_ENFORCED_FAMILIES = frozenset({"DuckDBClient", "IcebergClient", "PostgresqlMultiClient"})


def _sqlite_refuses_writes(client) -> bool:
    """SQLite is opened read-only (`mode=ro`) behind an authorizer that
    refuses ATTACH and setting pragmas (sqlite_client.py `_open`), and its
    driver runs one statement per call; not while file connectors are
    unrestricted, which opens the file read-write with no authorizer."""
    from app.data_sources.clients._duckdb_lockdown import unrestricted

    return not unrestricted()


# Client family -> whether the database refuses every write these queries
# could make, for this client. Postgres and Redshift run in a read-only
# transaction but are read by their own lexer, which is core: no text rule
# applies to them.
_DATABASE_REFUSES_WRITES = {
    "SqliteClient": _sqlite_refuses_writes,
}


def database_refuses_writes(client, family: str) -> bool:
    check = _DATABASE_REFUSES_WRITES.get(family)
    if check is None:
        return False
    try:
        return bool(check(client))
    except Exception:
        return False


@dataclass(frozen=True)
class TextRulePolicy:
    family: str
    dialect: str | None
    connection_id: str | None

    def enforces(self, rule: str) -> bool:
        """A name that is not a text rule is always enforced."""
        return rule not in ALL_RULES


_POLICY: ContextVar[TextRulePolicy | None] = ContextVar("bow_text_rule_policy", default=None)


def _all_enforced() -> bool:
    try:
        from app.settings.config import settings

        return bool(settings.bow_config.features.sql_text_rules_enforced)
    except Exception:
        # No readable setting: every rule refuses.
        return True


def _selection_disables_a_table(client) -> bool:
    from app.ai.code_execution.table_scope import TABLE_SCOPE_ATTR, TableScope, _disables_a_table

    scope = getattr(client, TABLE_SCOPE_ATTR, None)
    return isinstance(scope, TableScope) and _disables_a_table(scope)


def policy_for(client) -> TextRulePolicy | None:
    """The policy for queries to `client`, or None when every rule refuses."""
    from app.ai.code_execution.client_profiles import guard_profile

    profile = guard_profile(client)
    if profile is None or profile.kind not in ("sql", "nonparsing_sql"):
        return None
    if profile.family in FULLY_ENFORCED_FAMILIES or profile.dialect == "duckdb":
        return None
    if _all_enforced() or _selection_disables_a_table(client):
        return None
    if not database_refuses_writes(client, profile.family):
        return None
    return TextRulePolicy(
        family=profile.family, dialect=profile.dialect,
        connection_id=getattr(client, "_bow_connection_id", None),
    )


@contextmanager
def text_rules_for(client) -> Iterator[None]:
    """Run the checks inside with `client`'s policy (nested: the innermost wins)."""
    token = _POLICY.set(policy_for(client))
    try:
        yield
    finally:
        _POLICY.reset(token)


def apply(rule: str, violation: BaseException) -> None:
    """Raise `violation` unless the current policy logs `rule` only."""
    policy = _POLICY.get()
    if policy is None or policy.enforces(rule):
        raise violation
    logger.warning(
        "sql_guard.text_rule_log_only rule=%s family=%s dialect=%s connection=%s",
        rule, policy.family, policy.dialect, policy.connection_id,
    )


def check(rule: str, fn, *args, **kwargs) -> None:
    """Run a rule function; what it raises goes through `apply`."""
    from app.ai.code_execution.sql_guard import ReadOnlyViolation

    try:
        fn(*args, **kwargs)
    except ReadOnlyViolation as e:
        apply(rule, e)
