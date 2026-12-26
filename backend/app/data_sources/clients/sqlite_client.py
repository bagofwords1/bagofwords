from __future__ import annotations
from app.data_sources.clients.progress import discovery_progress

import logging
import os
import hashlib
import sqlite3
import urllib.parse
from contextlib import contextmanager
from typing import Generator, List, Optional

import pandas as pd

from pydantic import ValidationError

from app.ai.prompt_formatters import Table, TableColumn, TableFormatter
from app.data_sources.clients.progress import IndexingCancelled
from app.data_sources.query_cancellation import track
from app.data_sources.clients.base import DataSourceClient
from app.data_sources.clients._protected_sql import ProtectedSql
from app.data_sources.fabric_company_rls import PolicyMappingError, require_policy_columns
from app.data_sources.clients.progress import ProgressCallback, make_reporter

logger = logging.getLogger(__name__)

# One table count for the connection test and `count_tables`, so the two can
# never disagree about what counts as a table.
_COUNT_TABLES_SQL = "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"


# PRAGMAs that take an argument and only report (the argument names an object).
_READ_PRAGMAS = frozenset({
    "table_info", "table_xinfo", "table_list", "index_list", "index_info", "index_xinfo",
    "foreign_key_list", "foreign_key_check", "integrity_check", "quick_check",
})


def _authorize_read(action, arg1, arg2, _db, _source):
    """Engine-side backstop for the read-only open: a read-only handle can
    still attach a second database read-write, and `PRAGMA name(value)` sets
    `name`."""
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_PRAGMA and arg2 is not None and (arg1 or "").lower() not in _READ_PRAGMAS:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


class SqliteClient(ProtectedSql, DataSourceClient):
    """Lightweight SQLite client primarily intended for dev/test workflows."""

    # SQLite: '' only (sqlglot sqlite).
    sql_literal_style = "standard"
    policy_dialect = "sqlite"

    # Rendered into codegen prompts (<connection_clients>) so generated queries
    # express time windows with the engine's own relative date functions instead
    # of literal dates that go stale when saved code is re-executed.
    relative_date_hint = "Relative dates (SQLite): date('now'), date('now', '-7 day'), date('now', 'start of month'); 'now' is UTC — add the 'localtime' modifier for server-local."

    @property
    def EXTRACTION_DIALECT(self):
        """"sqlite" only when there is a real file to open a second handle to.

        An in-memory database is private to the connection that created it, so
        a second handle opens a *different*, empty one — extraction would
        silently materialize nothing. Declaring no dialect is what keeps it out
        of the accelerable set, so the option is never offered rather than
        failing at refresh time.
        """
        return "sqlite" if self.sqlite_uri else ""

    def __init__(self, database: str = ":memory:"):
        self.database = database
        if database and database != ":memory:":
            # A generated demo dataset lives under uploads/; with object
            # storage another pod may hold it. No-op for any other path.
            from app.services import storage
            if storage.enabled() and storage.key_for(database):
                storage.ensure_local(database, fresh=False)

    @property
    def sqlite_uri(self) -> str:
        """SQLAlchemy URI for the same file this client opens with raw sqlite3.

        The client's own `connect()` yields a `sqlite3.Connection` because its
        catalog reads use PRAGMA and `row_factory`. Custom-query extraction
        needs a SQLAlchemy connection instead (server-side cursor, batched
        fetch), so it addresses the database through this URI. Both point at
        one file; SQLite's own locking is what keeps them honest.
        """
        if self.company_filtered or not self.database or self.database == ":memory:":
            # An in-memory database is private to the connection that made it,
            # so a second handle would open a *different*, empty database.
            return ""
        from app.data_sources.clients._duckdb_lockdown import unrestricted

        if unrestricted():
            return f"sqlite:///{self.database}"
        # Extraction and FK reflection only read: same read-only open as connect().
        return f"sqlite:///{self._read_only_file_uri()}&uri=true"

    @contextmanager
    def extraction_connect(self):
        """A SQLAlchemy Connection over the same file, for extraction.

        `connect()` yields a raw `sqlite3.Connection` because the catalog reads
        use PRAGMA and `row_factory`; extraction needs SQLAlchemy for its
        server-side cursor. Both address one file, and SQLite's own locking is
        what keeps them honest.
        """
        self.refuse_catalog_reader()
        from app.data_sources.engine_pool import get_engine

        if self.company_filtered:
            raise ValueError("Raw extraction is unavailable for a protected reader")
        if not self.sqlite_uri:
            raise RuntimeError(
                "An in-memory SQLite database cannot be materialized: a second "
                "handle opens a different, empty database."
            )
        self._check_file()
        with get_engine(self.sqlite_uri).connect() as conn, track(self, conn):
            yield conn

    def check_config_paths(self) -> None:
        """Path policy for the configured database file, at the path it is
        opened at (`_database_file`). Raises ValueError."""
        if self.database and self.database != ":memory:":
            from app.data_sources.clients._duckdb_lockdown import check_local_path

            # The owning organization, when whoever built the client knew it.
            check_local_path(self._database_file(), organization_id=getattr(self, "_bow_organization_id", None))

    def _database_file(self) -> str:
        """The configured file as it is opened: relative to the working
        directory, links followed, then `..` taken (what the path policy
        resolves it to)."""
        from app.data_sources.clients._duckdb_lockdown import opened_path

        return os.path.realpath(opened_path(self.database))

    def _read_only_file_uri(self) -> str:
        return "file:" + urllib.parse.quote(self._database_file()) + "?mode=ro"

    def _check_file(self) -> None:
        """Path policy, then a clear error for a file that is not there: a
        read-only open does not create one, and SQLite's own message
        ("unable to open database file") does not say why."""
        from app.data_sources.clients._duckdb_lockdown import unrestricted

        if unrestricted():
            return
        self.check_config_paths()
        if not os.path.isfile(self._database_file()):
            raise FileNotFoundError(f"database file not found: {self.database}")

    def _open(self) -> sqlite3.Connection:
        from app.data_sources.clients._duckdb_lockdown import unrestricted

        if unrestricted():
            return sqlite3.connect(self.database, check_same_thread=False)
        if not self.database or self.database == ":memory:":
            conn = sqlite3.connect(self.database, check_same_thread=False)
            conn.set_authorizer(_authorize_read)
            return conn
        self._check_file()
        # A data source is only ever read: open the file read-only, so no
        # statement can change it, whatever the SQL guard let through.
        conn = sqlite3.connect(self._read_only_file_uri(), uri=True, check_same_thread=False)
        conn.set_authorizer(_authorize_read)
        return conn

    @contextmanager
    def connect(self) -> Generator[sqlite3.Connection, None, None]:
        if self.company_filtered:
            raise ValueError("Raw connections are unavailable to protected readers")
        conn: sqlite3.Connection | None = None
        try:
            conn = self._open()
            conn.row_factory = sqlite3.Row
            # Registered so a timed-out, killed or stopped query can be
            # interrupted from another thread (query_cancellation).
            with track(self, conn):
                yield conn
        except IndexingCancelled:
            # A stop is control flow, not a driver error: wrapping it made a
            # stopped crawl look like a failed one.
            raise
        except Exception as exc:
            raise RuntimeError(f"{exc}") from exc
        finally:
            if conn is not None:
                conn.close()

    @contextmanager
    def _protected_session(self):
        """A new read-only transaction pins the schema and grant rows to the same snapshot."""
        from sqlalchemy import create_engine
        from sqlalchemy.pool import NullPool

        if not self.database or self.database == ":memory:":
            raise ValueError("A file-backed SQLite database is required")
        self.check_config_paths()

        def open_reader():
            raw = sqlite3.connect(self._read_only_file_uri(), uri=True)
            try:
                # A missing quoted column must fail, including after a CLS change.
                raw.setconfig(sqlite3.SQLITE_DBCONFIG_DQS_DML, False)
                raw.setconfig(sqlite3.SQLITE_DBCONFIG_TRUSTED_SCHEMA, False)
                raw.set_authorizer(_authorize_read)
                return raw
            except BaseException:
                raw.close()
                raise

        engine = create_engine("sqlite://", creator=open_reader, poolclass=NullPool)
        try:
            with engine.connect() as conn:
                conn.exec_driver_sql("BEGIN")
                yield conn
        finally:
            engine.dispose()

    @staticmethod
    def _policy_catalog(conn, policy, table_names=None, problems=None):
        """`table_names`: re-check only the tables one statement reads (every
        query). `problems`: record a problem per protected table and check the
        rest; a problem with the grant table always raises."""
        def fail(table, message, error=PolicyMappingError):
            if problems is None or table == policy.grants_table:
                raise error(message)
            problems.setdefault(table, message)

        rules = [r for r in policy.tables if table_names is None or r.table in table_names]
        tables = {r.table for r in rules}
        if policy.grants_table and (table_names is None or policy.grants_table in table_names):
            tables.add(policy.grants_table)
        if table_names is not None and (not table_names or table_names != tables):
            raise ValueError("Unmapped SQLite relation")
        physical = {name for schema, name, kind, *_ in conn.exec_driver_sql("PRAGMA main.table_list")
                    if schema == "main" and kind == "table" and not name.lower().startswith("sqlite_")}
        for name in sorted(tables - physical):
            fail(name, f"Choose an ordinary table in the main SQLite database for {name}.")
        schemas = {}
        for name in tables & physical:
            rows = conn.exec_driver_sql("SELECT name, type, hidden FROM pragma_table_xinfo(?, 'main')", (name,)).all()
            if any(hidden for _, _, hidden in rows):
                fail(name, "Generated and hidden SQLite columns are unsupported", ValueError)
                continue
            schemas[name] = {column: dtype.upper() for column, dtype, _ in rows}
        def key_affinity(dtype):
            if "INT" in dtype:
                return "integer"
            if any(kind in dtype for kind in ("CHAR", "CLOB", "TEXT")):
                return "text"
            raise ValueError("SQLite rule keys must have INTEGER or TEXT affinity")

        grants = schemas.get(policy.grants_table) if policy.grants_table else None
        if grants is not None:
            if any(r.uses_grant_table for r in rules):
                require_policy_columns(policy.grants_table, grants, [policy.employee_column, policy.source_column, policy.company_column])
            key_affinity(grants[policy.employee_column])
            key_affinity(grants[policy.company_column])
            if policy.source_column:
                key_affinity(grants[policy.source_column])
        for rule in rules:
            schema = schemas.get(rule.table)
            if schema is None:
                continue
            try:
                require_policy_columns(rule.table, schema, [rule.company_column, *(rule.columns or {})])
                if rule.company_column is None:
                    continue
                try:
                    key_type = key_affinity(schema[rule.company_column])
                except ValueError:
                    raise PolicyMappingError(f"The filter column on {rule.table} must hold integers or text.") from None
                # Compared only when this statement joins the grant table: a reader
                # exempt from row filters reads the table without it.
                if rule.uses_grant_table and grants is not None and key_type != key_affinity(grants[policy.company_column]):
                    raise PolicyMappingError(f"The filter column on {rule.table} must match the type of {policy.grants_table}.{policy.company_column}.")
            except PolicyMappingError as exc:
                fail(rule.table, str(exc))
        return schemas

    def _validated_policy_catalog(self, policy, problems=None):
        try:
            with self._protected_session() as conn:
                return self._policy_catalog(conn, policy, problems=problems)
        except PolicyMappingError:
            raise
        except Exception:
            raise ValueError("The SQLite policy catalog could not be verified") from None

    def validate_company_policy(self, policy, problems=None):
        self._validated_policy_catalog(policy, problems)

    @contextmanager
    def _read_session(self):
        if not self.company_filtered:
            raise ValueError("A bound SQLite reader is required")
        with self._protected_session() as conn:
            yield conn

    def _execute_protected(self, conn, statement, bindings):
        from sqlglot import exp, parse_one

        # The compiler qualifies every physical read with main, including the
        # grant probe. Revalidate only these tables on this transaction.
        tree = parse_one(statement, read="sqlite")
        tables = {table.name for table in tree.find_all(exp.Table) if table.db == "main"}
        self._policy_catalog(conn, self._company_reader[0], tables)
        return conn.exec_driver_sql(statement, bindings)

    def execute_query(self, sql: str) -> pd.DataFrame:
        self.refuse_catalog_reader()
        if self.company_filtered:
            return self.execute_company_query(sql, *self._company_reader)
        try:
            with self.connect() as conn:
                df = pd.read_sql_query(sql, conn)
            return df
        except Exception as exc:
            logger.info(f"Error executing SQL: {exc}")
            raise

    def get_tables(self, progress_callback: Optional[ProgressCallback] = None, unit_sink=None) -> List[Table]:
        """Every table with its columns. With a `unit_sink` (a tracked indexing
        run), each table is a unit: one an earlier attempt of this crawl already
        read is taken from the sink, and each one read is staged in it, so an
        interrupted crawl continues where it stopped."""
        reporter = make_reporter(progress_callback)
        try:
            with self.connect() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                )
                listed = cursor.fetchall()
                names = [row[0] for row in listed]
                # A table's DDL is its unit version: a unit staged by an earlier
                # attempt is reused only while the table is still defined the
                # same way (ALTER TABLE rewrites this text).
                ddl_version = {
                    row[0]: hashlib.sha1((row[1] or "").encode()).hexdigest() for row in listed
                }
                reporter.phase("tables", total=len(names))
                tables: List[Table] = []
                column_types: dict[str, dict[str, str]] = {}

                def types_of(name: str) -> dict[str, str]:
                    if name not in column_types:
                        cur = conn.execute("SELECT name, type FROM pragma_table_info(?)", (name,))
                        column_types[name] = {r["name"]: r["type"] or "unknown" for r in cur.fetchall()}
                    return column_types[name]

                def primary_key_of(name: str) -> list[str]:
                    cur = conn.execute(
                        "SELECT name FROM pragma_table_info(?) WHERE pk > 0 ORDER BY pk", (name,)
                    )
                    return [r["name"] for r in cur.fetchall()]

                for table_name in names:
                    reporter.item(table_name)
                    unit_key = f"table:{table_name}"
                    version = ddl_version.get(table_name)
                    staged = unit_sink.staged(unit_key, version) if unit_sink is not None else None
                    if staged is not None:
                        try:
                            tables.append(Table.model_validate(staged))
                            continue
                        except ValidationError:
                            # An unreadable staged unit is a cache miss, never
                            # a failed crawl: read the table again below.
                            unit_sink.invalidate(unit_key)
                    # The table-valued form takes the name as a bound
                    # parameter, so any name sqlite_master holds (spaces,
                    # hyphens, quotes, non-ASCII) is read as data, never SQL.
                    cursor.execute(
                        "SELECT name, type FROM pragma_table_info(?)", (table_name,)
                    )
                    columns = [
                        TableColumn(name=row["name"], dtype=row["type"] or "unknown")
                        for row in cursor.fetchall()
                    ]
                    table = Table(
                        name=table_name,
                        columns=columns,
                        pks=[],
                        fks=self._table_foreign_keys(conn, table_name, columns, types_of, primary_key_of),
                        metadata_json={"database": self.database},
                    )
                    tables.append(table)
                    if unit_sink is not None:
                        # Full dump: `exclude_none` dropped required-but-None
                        # fields (a column's dtype) and the unit then failed to
                        # validate on resume.
                        unit_sink.put(unit_key, table.model_dump(mode="json"), version)
                reporter.done()
                return tables
        except IndexingCancelled:
            raise
        except Exception as exc:
            self.mark_discovery_incomplete("sqlite catalog", exc)
            logger.info(f"Error retrieving tables: {exc}")
            return []

    def count_tables(self) -> int:
        """Table count from the catalog alone — what the connection test needs.
        Without it the test ran the full crawl inside the HTTP request (minutes
        on a 100k-table file); real indexing still runs get_schemas()."""
        with self.connect() as conn:
            return int(conn.execute(_COUNT_TABLES_SQL).fetchone()[0])

    @staticmethod
    def _table_foreign_keys(conn, table_name, columns, types_of, primary_key_of) -> list:
        """This table's foreign keys, read with the table itself.

        Read per table (`pragma_foreign_key_list`) inside the catalog loop, so
        they are part of the table's unit — a resumed crawl keeps them — and
        the crawl stays stoppable. The batched SQLAlchemy reflection used before
        re-scanned `sqlite_master` once per table (quadratic: hours on a
        100k-table file, with no progress and no way to stop it).

        Composite constraints become one edge per column pair, as in
        `fk_reflection.attach_foreign_keys`. A reference with no column names
        the target's primary key.
        """
        from app.ai.prompt_formatters import ForeignKey

        rows = conn.execute(
            'SELECT id, seq, "table" AS target, "from" AS src, "to" AS dst '
            "FROM pragma_foreign_key_list(?) ORDER BY id, seq",
            (table_name,),
        ).fetchall()
        if not rows:
            return []
        own = {c.name: c.dtype for c in columns}
        fks = []
        by_constraint: dict = {}
        for row in rows:
            by_constraint.setdefault(row["id"], []).append(row)
        for constraint in by_constraint.values():
            target = constraint[0]["target"]
            dsts = [r["dst"] for r in constraint]
            if any(d is None for d in dsts):
                dsts = primary_key_of(target)
            target_types = types_of(target)
            for r, dst in zip(constraint, dsts, strict=False):
                if not (r["src"] and dst):
                    continue
                fks.append(ForeignKey(
                    column=TableColumn(name=r["src"], dtype=own.get(r["src"])),
                    references_name=target,
                    references_column=TableColumn(name=dst, dtype=target_types.get(dst)),
                ))
        return fks

    @discovery_progress
    def get_schemas(self, progress_callback: Optional[ProgressCallback] = None, unit_sink=None):
        # `self.get_tables` is checked, not assumed: tests (and subclasses)
        # replace it with versions that predate `unit_sink`.
        from app.data_sources.clients.base import _accepts_kwarg
        if unit_sink is None or not _accepts_kwarg(self.get_tables, "unit_sink"):
            return self.get_tables(progress_callback=progress_callback)
        return self.get_tables(progress_callback=progress_callback, unit_sink=unit_sink)

    def get_schema(self, table_id: str):
        raise NotImplementedError("get_schema() is obsolete. Use get_tables() instead.")

    def prompt_schema(self):
        schemas = self.get_schemas()
        return TableFormatter(schemas).table_str

    def test_connection(self):
        import os as _os, time as _time

        t0 = _time.perf_counter()
        try:
            with self.connect() as conn:
                conn.execute("SELECT 1")
                sqlite_ver = conn.execute("SELECT sqlite_version()").fetchone()[0]
                table_count = conn.execute(
                    _COUNT_TABLES_SQL
                ).fetchone()[0]
            details = {
                "server_version": f"sqlite {sqlite_ver}",
                "database": self.database,
                "database_bytes": (_os.path.getsize(self.database) if self.database != ":memory:" and _os.path.exists(self.database) else None),
                "table_count": table_count,
            }
            return {
                "success": True,
                "message": f"Successfully connected to SQLite database {self.database}",
                "timings": {"connect_ms": round((_time.perf_counter() - t0) * 1000, 1)},
                "details": details,
            }
        except Exception as exc:
            return {
                "success": False,
                "message": str(exc),
                "timings": {"connect_ms": round((_time.perf_counter() - t0) * 1000, 1)},
                "details": {"database": self.database},
            }

    @property
    def description(self):
        system_prompt = """
        You can call the execute_query method to run SQL queries.

        The below are examples for how to use the execute_query method. Note that the actual SQL will vary based on the schema.
        Notice only the SQL syntax and instructions on how to use the execute_query method, not the actual SQL queries.

        ```python
        df = client.execute_query("SELECT * FROM users")
        ```
        or:
        ```python
        df = client.execute_query("SELECT * FROM users WHERE age > 30")
        ```
        """
        description = f"SQLite database at {self.database}\n\n"
        description += system_prompt
        return description

