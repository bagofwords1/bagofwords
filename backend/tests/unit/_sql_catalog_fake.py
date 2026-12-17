"""A fake SQL catalog for discovery tests of the PostgreSQL and SQL Server
clients: the driver boundary only. The clients run their real discovery; this
answers the catalog statements they send, records each one, and raises the
errors a real server would (a statement timeout, a cost governor, a missing
grant) for the schemas a test names.
"""
from __future__ import annotations

from contextlib import contextmanager

import sqlalchemy.exc


class DriverError(Exception):
    """What psycopg2 / pyodbc raise; `pgcode` as psycopg2 sets it."""

    def __init__(self, *args, pgcode: str | None = None):
        super().__init__(*args)
        self.pgcode = pgcode


def pg_statement_timeout() -> Exception:
    return sqlalchemy.exc.OperationalError(
        "SELECT ...", {}, DriverError("canceling statement due to statement timeout", pgcode="57014")
    )


def pg_permission_denied() -> Exception:
    return sqlalchemy.exc.ProgrammingError(
        "SELECT ...", {}, DriverError("permission denied for table pg_description", pgcode="42501")
    )


def mssql_cost_limit() -> Exception:
    return sqlalchemy.exc.ProgrammingError("SELECT ...", {}, DriverError(
        "42000",
        "[42000] [Microsoft][ODBC Driver 18 for SQL Server][SQL Server]The query has been canceled "
        "because the estimated cost of this query (180) exceeds the configured threshold of 50. "
        "Contact the system administrator. (8649) (SQLExecDirectW)",
    ))


def mssql_query_timeout() -> Exception:
    return sqlalchemy.exc.OperationalError("SELECT ...", {}, DriverError(
        "HYT00", "[HYT00] [Microsoft][ODBC Driver 18 for SQL Server]Query timeout expired (0) (SQLExecDirectW)",
    ))


def mssql_permission_denied() -> Exception:
    return sqlalchemy.exc.ProgrammingError("SELECT ...", {}, DriverError(
        "42000",
        "[42000] [Microsoft][ODBC Driver 18 for SQL Server][SQL Server]The SELECT permission was "
        "denied on the object 'extended_properties'. (229) (SQLExecDirectW)",
    ))


class _Result:
    def __init__(self, rows=None, scalar=None):
        self._rows = rows or []
        self._scalar = scalar

    def fetchall(self):
        return list(self._rows)

    def scalar(self):
        return self._scalar


class FakeCatalog:
    """`schemas`: {schema: {table: [(column, type), ...]}}.

    `fail`: {schema: exception} raised by every column read of that schema.
    `comments_error`: raised by every column read that joins the comments.
    `whole_catalog_error`: raised by a column read that is not bound to one
    schema (the whole-catalog statement).
    """

    def __init__(self, schemas: dict[str, dict[str, list]], *, fail=None, comments_error=None,
                 whole_catalog_error=None, list_error=None, foreign_keys=None):
        self.schemas = schemas
        self.fail = dict(fail or {})
        self.comments_error = comments_error
        self.whole_catalog_error = whole_catalog_error
        self.list_error = list_error
        #: (schema, table, column, ref_schema, ref_table, ref_column), answered
        #: to SQL Server's batched foreign-key read.
        self.foreign_keys = list(foreign_keys or [])
        self.statements: list[tuple] = []

    # -- what the tests read back ------------------------------------------
    def column_reads(self) -> list[tuple]:
        """(sql, params) of every statement that read columns."""
        return [(s, p) for s, p in self.statements if "information_schema.columns" in s.casefold()]

    def table_names(self) -> set:
        return {f"{s}.{t}" for s, tables in self.schemas.items() for t in tables}

    # -- the driver ----------------------------------------------------------
    @contextmanager
    def connect(self, *args, **kwargs):
        yield _FakeConnection(self)


class _FakeConnection:
    def __init__(self, catalog: FakeCatalog):
        self._c = catalog
        self.foreign_keys = catalog.foreign_keys

    def execute(self, statement, params=None):
        sql = str(statement)
        params = dict(params or {})
        self._c.statements.append((sql, params))
        low = " ".join(sql.casefold().split())
        if "from pg_catalog.pg_namespace where" in low or "from sys.schemas" in low:
            if self._c.list_error is not None:
                raise self._c.list_error
            return _Result([(s,) for s in self._c.schemas])
        if "pg_settings" in low:
            return _Result(scalar="0")
        if low.startswith("set "):
            return _Result()
        if "count(*)" in low:
            return _Result(scalar=self._count(low, params))
        if "information_schema.columns" in low:
            return _Result(self._columns(low, params))
        if "sys.foreign_key_columns" in low:
            wanted = [v for k, v in params.items() if k.startswith("fk")]
            return _Result([fk for fk in self.foreign_keys if not wanted or fk[0] in wanted])
        # Materialized views, foreign keys: none in this catalog.
        return _Result([])

    def _count(self, low, params):
        if "relkind = 'm'" in low:
            return 0
        wanted = [v for k, v in params.items() if k.startswith("s")]
        return sum(len(t) for s, t in self._c.schemas.items() if not wanted or s in wanted)

    def _columns(self, low, params):
        schema = params.get("schema")
        if schema is None and self._c.whole_catalog_error is not None:
            raise self._c.whole_catalog_error
        enriched = "pg_description" in low or "extended_properties" in low
        if schema is not None and schema in self._c.fail:
            raise self._c.fail[schema]
        if enriched and self._c.comments_error is not None:
            raise self._c.comments_error
        if schema is not None:
            names = [schema]
        else:
            # The whole-catalog statement filters in SQL, as the server would.
            names = list(self._c.schemas)
            if "not in ('information_schema', 'pg_catalog')" in low:
                names = [s for s in names if s not in ("information_schema", "pg_catalog")]
            wanted = [v for k, v in params.items() if k.startswith("s") and k[1:].isdigit()]
            if wanted:
                names = [s for s in names if s in wanted]
        rows = []
        for s in names:
            for table, columns in (self._c.schemas.get(s) or {}).items():
                for column, dtype in columns:
                    row = (s, table, column, dtype)
                    rows.append(row + (f"{column} comment", f"{table} comment") if enriched else row)
        return rows

    def rollback(self):
        pass

    def close(self):
        pass

    def invalidate(self):
        pass


def catalog_of(schema_count: int, tables_per_schema: int, columns: int = 3, *, prefix: str = "s") -> dict[str, dict[str, list]]:
    return {
        f"{prefix}{i}": {
            f"t{j}": [(f"c{k}", "integer") for k in range(columns)] for j in range(tables_per_schema)
        }
        for i in range(schema_count)
    }
