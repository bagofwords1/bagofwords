"""Live row and column policy for connectors that answer through an
in-process DuckDB session (DuckDB, QVD).

The SQL these connectors run is DuckDB SQL over relations the connector
registers itself: views over the configured parquet/csv URIs, views over the
QVD Parquet caches, or the base tables of a `.duckdb` file. A protected reader
never runs the agent's SQL as written. `protect_query` (dialect "duckdb")
rewrites each table reference into a filtered subquery over `main.<table>`,
and this mixin runs the rewritten statement on a session opened and locked by
the connector exactly as for an unprotected read.

Before every protected statement the session's own catalog is checked again,
on that session: each relation the statement reads must still be one the
connector serves, with the mapped columns and comparable key types. A file
that changed shape between activation and the read (a column dropped, a key
turned into a DOUBLE) withholds the read instead of filtering on a column that
no longer means what the rule says. Python replacement scans are off on a
locked session, and the check above refuses a relation the session does not
have before DuckDB could look one up anywhere else.
"""

from __future__ import annotations

from contextlib import contextmanager

from app.data_sources.clients._protected_sql import ProtectedSql
from app.data_sources.fabric_company_rls import PolicyMappingError, require_policy_columns

_INTEGER_TYPES = frozenset({
    "TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT",
    "UTINYINT", "USMALLINT", "UINTEGER", "UBIGINT", "UHUGEINT",
})


def _key_family(dtype: str) -> str | None:
    """The comparison family of a DuckDB column type: rows and grants match
    on the UTF-8 bytes of the key's text form, which only means the same
    thing on both sides when both columns are text, both integers, or both
    UUIDs."""
    base = str(dtype).upper().split(" COLLATE ", 1)[0].strip()
    if base in _INTEGER_TYPES:
        return "integer"
    if base == "VARCHAR" or base.startswith("VARCHAR("):
        return "text"
    if base == "UUID":
        return "uuid"
    return None


def _quoted(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


class _Result:
    """The slice of a SQLAlchemy result `ProtectedSql` reads, over a DuckDB
    connection that has just executed a statement."""

    def __init__(self, con):
        self.cursor = con

    def fetchall(self):
        return self.cursor.fetchall()

    def scalar_one(self):
        rows = self.cursor.fetchall()
        if len(rows) != 1 or len(rows[0]) != 1:
            raise ValueError("Expected one value")
        return rows[0][0]


class ProtectedDuckDB(ProtectedSql):
    policy_dialect = "duckdb"

    # ---- supplied by the connector -------------------------------------------------

    def _duckdb_policy_session(self):
        """A context manager yielding `(con, relations)`: a locked DuckDB
        connection as the connector opens it for a read, and the names of the
        relations in its `main` schema a policy may protect."""
        raise NotImplementedError

    # ---- shared ---------------------------------------------------------------------

    @contextmanager
    def _protected_session(self):
        # Entered by hand so an error raised by the caller (a refusal, a
        # mapping error) reaches it with its own type instead of the
        # connector's "error while connecting" wrapper.
        manager = self._duckdb_policy_session()
        con, relations = manager.__enter__()
        try:
            yield con, relations
        finally:
            manager.__exit__(None, None, None)

    @contextmanager
    def _read_session(self):
        if not self.company_filtered:
            raise ValueError("A bound DuckDB reader is required")
        with self._protected_session() as session:
            yield session

    def _execute_protected(self, session, statement, bindings):
        from sqlglot import exp, parse_one

        con, relations = session
        # The compiler names every protected read `main.<table>`, the grant
        # probe included. Revalidate exactly those relations on this session.
        tree = parse_one(statement, read="duckdb")
        tables = {table.name for table in tree.find_all(exp.Table) if table.db == "main"}
        self._policy_catalog(con, relations, self._company_reader[0], tables)
        con.execute(statement, bindings)
        return _Result(con)

    @staticmethod
    def _policy_catalog(con, relations, policy, table_names=None, problems=None):
        """{policy table name: {column: type}} for the policy's relations, read
        from `con`. `table_names` (from a compiled statement) narrows the check
        to exactly the policy relations that statement reads. `problems`: record
        a problem per protected table and check the rest; a problem with the
        grant table always raises."""
        def fail(table, message):
            if problems is None or table == policy.grants_table:
                raise PolicyMappingError(message)
            problems.setdefault(table, message)

        served = {name.lower(): name for name in relations}
        rules = [r for r in policy.tables
                 if table_names is None or r.table.lower() in {t.lower() for t in table_names}]
        names = {r.table for r in rules}
        if policy.grants_table and (table_names is None
                                    or policy.grants_table.lower() in {t.lower() for t in table_names}):
            names.add(policy.grants_table)
        if table_names is not None and (not table_names
                                        or {t.lower() for t in table_names} != {n.lower() for n in names}):
            raise ValueError("Unmapped DuckDB relation")
        schemas = {}
        for name in names:
            actual = served.get(name.lower())
            if actual is None:
                fail(name, f"Choose a table this connection serves for {name}.")
                continue
            rows = con.execute(f"DESCRIBE main.{_quoted(actual)}").fetchall()
            schemas[name] = {row[0]: str(row[1]) for row in rows}

        def family(table, column):
            kind = _key_family(schemas[table][column])
            if kind is None:
                raise PolicyMappingError(f"The filter column {column} on {table} must be text, an integer or a UUID.")
            return kind

        if policy.grants_table in schemas and any(r.uses_grant_table for r in rules):
            require_policy_columns(policy.grants_table, schemas[policy.grants_table],
                                   [policy.employee_column, policy.source_column, policy.company_column])
            family(policy.grants_table, policy.company_column)
        for rule in rules:
            if rule.table not in schemas:
                continue
            try:
                require_policy_columns(rule.table, schemas[rule.table], [rule.company_column, *(rule.columns or {})])
                if rule.company_column is None:
                    continue
                key = family(rule.table, rule.company_column)
                # Compared only when this statement joins the grant table: a reader
                # exempt from row filters reads the table without it.
                if (rule.uses_grant_table and policy.grants_table in schemas
                        and key != family(policy.grants_table, policy.company_column)):
                    raise PolicyMappingError(f"The filter column on {rule.table} must match the type of "
                                             f"{policy.grants_table}.{policy.company_column}.")
            except PolicyMappingError as exc:
                fail(rule.table, str(exc))
        if policy.grants_table in schemas:
            family(policy.grants_table, policy.employee_column)
            if policy.source_column:
                family(policy.grants_table, policy.source_column)
        return schemas

    def validate_company_policy(self, policy, problems=None):
        self._validated_policy_catalog(policy, problems)

    def _validated_policy_catalog(self, policy, problems=None):
        try:
            with self._protected_session() as (con, relations):
                return self._policy_catalog(con, relations, policy, problems=problems)
        except PolicyMappingError:
            raise
        except Exception:
            raise ValueError("The DuckDB policy catalog could not be verified") from None
