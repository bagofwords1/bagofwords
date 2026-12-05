from app.data_sources.clients.progress import discovery_progress, discovery_phase
from app.data_sources.clients.base import DataSourceClient
from app.data_sources.clients.progress import make_reporter, IndexingCancelled

import logging

import pandas as pd
import sqlalchemy

from app.data_sources.clients._exact_sql import read_sql_exact
from app.data_sources.clients._pg_session import prepare_pg_session, verify_pg_session_after
from app.data_sources.engine_pool import get_engine
from app.data_sources.fk_reflection import attach_foreign_keys
from app.data_sources.query_cancellation import track
from sqlalchemy import text
from contextlib import contextmanager
from typing import List, Generator
from app.ai.prompt_formatters import Table, TableColumn
from app.ai.prompt_formatters import TableFormatter
from functools import cached_property
from app.data_sources.routines import build_routine_tables, postgres_variants, with_routines
from app.data_sources.clients._sa_url import (
    POSTGRES_DENIED_OPTIONS, POSTGRES_PATH_OPTIONS, build_url, connect_with_legacy_decoding,
    effective_url, render, split_database_options,
)

logger = logging.getLogger(__name__)


from app.data_sources.clients._protected_sql import ProtectedSql


class PostgresqlClient(ProtectedSql, DataSourceClient):
    policy_dialect = "postgres"

    # Postgres with standard_conforming_strings on (the default since 9.1): ''
    # only (sqlglot postgres).
    sql_literal_style = "standard"

    # Rendered into codegen prompts (<connection_clients>) so generated queries
    # express time windows with the engine's own relative date functions instead
    # of literal dates that go stale when saved code is re-executed.
    relative_date_hint = "Relative dates (PostgreSQL): CURRENT_DATE, CURRENT_DATE - INTERVAL '7 days', date_trunc('month', CURRENT_DATE); the clock is the DB server's."

    # Schemas the crawl skips unless `include_system_schemas` is set. These hold
    # Postgres's own catalog (pg_catalog) and the SQL-standard views over it
    # (information_schema); BOW's schema context normally stands in for them.
    SYSTEM_SCHEMAS = ("information_schema", "pg_catalog")

    def __init__(self, host, port, database, user, password="", schema=None, sslmode="prefer",
                 index_routines: bool = False, include_system_schemas: bool = False):
        self.host = host
        # Opt-in routine indexing (see app.data_sources.routines).
        self.index_routines = bool(index_routines)
        # Opt-in crawl of pg_catalog / information_schema tables and views, for
        # agents that monitor the database itself (pg_stat_activity, pg_locks,
        # pg_stat_user_tables, ...). Off, those schemas never appear in the
        # catalog, so there is nothing for an admin to activate later.
        self.include_system_schemas = bool(include_system_schemas)
        self.port = port
        self.database = database
        self.user = user
        self.password = password
        self.sslmode = sslmode
        # Optional schema or comma-separated list of schemas
        self.schema = schema
        self._schemas = []
        if isinstance(self.schema, str) and self.schema.strip():
            parts = [s.strip() for s in self.schema.split(",") if s.strip()]
            # Dedupe while preserving order
            seen = set()
            for p in parts:
                low = p  # keep case as provided; Postgres lowercases unquoted names
                if low not in seen:
                    seen.add(low)
                    self._schemas.append(low)

    def _system_schema_filter(self, column: str) -> List[str]:
        """WHERE clauses that hide system schemas, or none when they are opted in."""
        if self.include_system_schemas:
            return []
        quoted = ", ".join(f"'{name}'" for name in self.SYSTEM_SCHEMAS)
        return [f"{column} NOT IN ({quoted})"]

    @cached_property
    def _sa_url(self):
        # "mydb?options=-csearch_path%3Dx": libpq options after the name keep
        # working, minus the ones that redirect the connection or read files.
        database, options = split_database_options(
            self.database, kind="PostgreSQL", host=self.host,
            denied=POSTGRES_DENIED_OPTIONS, path_options=POSTGRES_PATH_OPTIONS,
        )
        return build_url(
            "postgresql",
            username=self.user,
            password=self.password,
            host=self.host,
            port=self.port,
            database=database,
            query=options,
        )

    @property
    def pg_uri(self):
        """Identity string (pool key, dialect detection) of the URL the
        engine is built from."""
        return render(effective_url(self._sa_url))

    @contextmanager
    def _policy_session(self, *, read_only: bool = False) -> Generator[sqlalchemy.engine.base.Connection, None, None]:
        """Yield a connection to a Postgres db.

        `read_only=True` is for reads of agent and custom-table SQL: the
        server refuses any write that the single checked statement makes in
        the connection's transaction (the guard's single-statement check is
        what keeps a text from holding more than one), and the transaction
        always ends in a rollback, never a commit, so what a read could
        still change inside it (a large object, say) does not last. Only the
        transaction is read-only; the pooled session keeps no read-only
        default: on checkin the connection returns to the session default
        (engine_pool), so the next user's plain transaction starts the way
        the server's own default says, on a read replica too.
        """
        conn = None
        try:
            conn = connect_with_legacy_decoding(
                self._sa_url,
                lambda url: get_engine(url, connect_args={"sslmode": self.sslmode}).connect(),
            )
            if read_only:
                # Before the first statement: it applies from the BEGIN.
                conn.execution_options(postgresql_readonly=True)
            # Set search_path if schemas are provided
            if self._schemas:
                search_path = ", ".join(self._schemas)
                try:
                    conn.execute(text(f"SET search_path TO {search_path}"))
                except Exception as e:
                    # The type only: the error text holds the schema names.
                    logger.warning("postgresql.schema_setting_failed setting=schema error=%s", type(e).__name__)
                    try:
                        conn.rollback()
                    except Exception as rollback_error:
                        # The connection is closed below either way; the
                        # schema error stays the one raised.
                        logger.warning("postgresql.schema_setting_rollback_failed error=%s",
                                       type(rollback_error).__name__)
                    raise RuntimeError(
                        "The connection's schema setting could not be applied on the server "
                        f"(SET search_path failed: {type(e).__name__}). Check the schema names in the "
                        "connection settings; write a name that needs quoting in double quotes."
                    ) from e
        except Exception as e:
            if conn is not None:
                conn.close()
            raise RuntimeError(f"{e}")
        # The yield is deliberately OUTSIDE the try/except above. With it
        # inside, this contextmanager caught whatever the *caller* raised in
        # its `with client.connect()` body and re-raised it as a bare
        # RuntimeError, erasing the type: an extraction abort came back
        # indistinguishable from a connection failure. The except clause is
        # meant to wrap connect-time errors, and now only does.
        try:
            with track(self, conn):
                yield conn
        finally:
            if read_only:
                try:
                    conn.rollback()
                except Exception:
                    # A session that cannot roll back is not reused; the
                    # server ends its open transaction without committing.
                    logger.warning("postgresql.read_only_rollback_failed; the connection is dropped", exc_info=True)
                    conn.invalidate()
            conn.close()
        # NB: no engine.dispose() — the engine is pooled and shared
        # (engine_pool). conn.close() above returns the connection.

    def execute_query(self, sql: str) -> pd.DataFrame:
        """Execute SQL statement and return the result as a DataFrame.

        `sql` is sent exactly as given (the read-only guard returned it), in
        a read-only transaction on a session that reads literals as the
        guard did."""
        self.refuse_catalog_reader()
        if self.company_filtered:
            return self.execute_company_query(sql, *self._company_reader)
        try:
            with self.connect(read_only=True) as conn:
                prepare_pg_session(conn, sql)
                df = read_sql_exact(sql, conn)
                verify_pg_session_after(conn)
            return df
        except Exception as e:
            print(f"Error executing SQL: {e}")
            raise

    def get_tables(self, progress_callback=None) -> List[Table]:
        """Get tables with graceful fallback if enriched query fails."""
        try:
            return self._get_tables_enriched(progress_callback) if progress_callback else self._get_tables_enriched()
        except IndexingCancelled:
            raise
        except Exception:
            make_reporter(progress_callback).phase("metadata_fallback")
            return self._get_tables_basic(progress_callback) if progress_callback else self._get_tables_basic()

    def _get_tables_enriched(self, progress_callback=None) -> List[Table]:
        """Get tables with column/table comments via pg_description. May fail on some configurations."""
        discovery_phase('reading_columns')
        reporter = make_reporter(progress_callback)
        reporter.phase("reading_columns")
        with self.connect() as conn:
            params = {"database": self.database}
            where_clauses = [
                "c.table_catalog = :database",
                *self._system_schema_filter("c.table_schema"),
            ]
            if self._schemas:
                in_keys = []
                for idx, sch in enumerate(self._schemas):
                    key = f"s{idx}"
                    params[key] = sch
                    in_keys.append(f":{key}")
                where_clauses.append(f"c.table_schema IN ({', '.join(in_keys)})")

            where_sql = " WHERE " + " AND ".join(where_clauses)
            sql = text(f"""
                SELECT
                    c.table_schema,
                    c.table_name,
                    c.column_name,
                    c.data_type,
                    col_desc.description AS column_comment,
                    tbl_desc.description AS table_comment
                FROM information_schema.columns c
                LEFT JOIN pg_catalog.pg_statio_all_tables st
                    ON c.table_schema = st.schemaname AND c.table_name = st.relname
                LEFT JOIN pg_catalog.pg_description col_desc
                    ON col_desc.objoid = st.relid AND col_desc.objsubid = c.ordinal_position
                LEFT JOIN pg_catalog.pg_description tbl_desc
                    ON tbl_desc.objoid = st.relid AND tbl_desc.objsubid = 0
                {where_sql}
                ORDER BY c.table_schema, c.table_name, c.ordinal_position
            """)
            result = conn.execute(sql, params).fetchall()

            tables = {}
            reporter.phase("processing_columns", total=len(result))
            for row in result:
                table_schema, table_name, column_name, data_type, col_comment, tbl_comment = row
                key = (table_schema, table_name)
                fqn = f"{table_schema}.{table_name}"
                reporter.tick(f"{fqn}.{column_name}")
                if key not in tables:
                    tables[key] = Table(
                        name=fqn,
                        description=tbl_comment,
                        columns=[],
                        pks=[],
                        fks=[],
                        metadata_json={"schema": table_schema}
                    )
                tables[key].columns.append(TableColumn(
                    name=column_name,
                    dtype=data_type,
                    description=col_comment
                ))

            # Materialized views are not exposed via information_schema, so fetch
            # them separately from pg_catalog and merge into the result.
            reporter.phase("materialized_views")
            self._append_materialized_views(conn, tables, with_comments=True)
            reporter.phase("relationships", total=len(tables))
            self._attach_foreign_keys(conn, tables)
            reporter.done()
            return list(tables.values())

    def _append_materialized_views(self, conn, tables: dict, with_comments: bool) -> None:
        """Append materialized view columns (and optional comments) to `tables`.

        Materialized views (pg_class.relkind = 'm') are a Postgres-specific
        object and are not present in information_schema, so the standard table
        queries miss them. This reads them directly from pg_catalog.
        """
        params = {}
        where_clauses = [
            "c.relkind = 'm'",
            *self._system_schema_filter("n.nspname"),
        ]
        if self._schemas:
            in_keys = []
            for idx, sch in enumerate(self._schemas):
                key = f"mv_s{idx}"
                params[key] = sch
                in_keys.append(f":{key}")
            where_clauses.append(f"n.nspname IN ({', '.join(in_keys)})")
        where_sql = " WHERE " + " AND ".join(where_clauses)

        if with_comments:
            select_extra = (
                ",\n                col_desc.description AS column_comment,"
                "\n                tbl_desc.description AS table_comment"
            )
            join_extra = """
            LEFT JOIN pg_catalog.pg_description col_desc
                ON col_desc.objoid = c.oid AND col_desc.objsubid = a.attnum
            LEFT JOIN pg_catalog.pg_description tbl_desc
                ON tbl_desc.objoid = c.oid AND tbl_desc.objsubid = 0"""
        else:
            select_extra = ""
            join_extra = ""

        sql = text(f"""
            SELECT
                n.nspname AS table_schema,
                c.relname AS table_name,
                a.attname AS column_name,
                format_type(a.atttypid, a.atttypmod) AS data_type{select_extra}
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n
                ON n.oid = c.relnamespace
            JOIN pg_catalog.pg_attribute a
                ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped{join_extra}
            {where_sql}
            ORDER BY n.nspname, c.relname, a.attnum
        """)
        result = conn.execute(sql, params).fetchall()

        for row in result:
            if with_comments:
                table_schema, table_name, column_name, data_type, col_comment, tbl_comment = row
            else:
                table_schema, table_name, column_name, data_type = row
                col_comment = tbl_comment = None
            key = (table_schema, table_name)
            fqn = f"{table_schema}.{table_name}"
            if key not in tables:
                tables[key] = Table(
                    name=fqn,
                    description=tbl_comment,
                    columns=[],
                    pks=[],
                    fks=[],
                    metadata_json={"schema": table_schema, "is_materialized_view": True}
                )
            tables[key].columns.append(TableColumn(
                name=column_name,
                dtype=data_type,
                description=col_comment
            ))

    def _get_tables_basic(self, progress_callback=None) -> List[Table]:
        """Get tables without comments (original query - always works)."""
        discovery_phase('metadata_fallback')
        reporter = make_reporter(progress_callback)
        reporter.phase("reading_columns")
        try:
            with self.connect() as conn:
                params = {"database": self.database}
                where_clauses = [
                    "table_catalog = :database",
                    *self._system_schema_filter("table_schema"),
                ]
                if self._schemas:
                    in_keys = []
                    for idx, sch in enumerate(self._schemas):
                        key = f"s{idx}"
                        params[key] = sch
                        in_keys.append(f":{key}")
                    where_clauses.append(f"table_schema IN ({', '.join(in_keys)})")

                where_sql = " WHERE " + " AND ".join(where_clauses)
                sql = text(f"""
                    SELECT table_schema, table_name, column_name, data_type
                    FROM information_schema.columns
                    {where_sql}
                    ORDER BY table_schema, table_name, ordinal_position
                """)
                result = conn.execute(sql, params).fetchall()

                tables = {}
                reporter.phase("processing_columns", total=len(result))
                for row in result:
                    table_schema, table_name, column_name, data_type = row
                    key = (table_schema, table_name)
                    fqn = f"{table_schema}.{table_name}"
                    reporter.tick(f"{fqn}.{column_name}")
                    if key not in tables:
                        tables[key] = Table(
                            name=fqn, columns=[], pks=[], fks=[], metadata_json={"schema": table_schema}
                        )
                    tables[key].columns.append(TableColumn(name=column_name, dtype=data_type))

                # Materialized views are absent from information_schema; merge them in.
                reporter.phase("materialized_views")
                self._append_materialized_views(conn, tables, with_comments=False)
                reporter.phase("relationships", total=len(tables))
                self._attach_foreign_keys(conn, tables)
                reporter.done()
                return list(tables.values())
        except IndexingCancelled:
            raise
        except Exception as e:
            self.mark_discovery_incomplete("postgresql catalog", e)
            print(f"Error retrieving tables: {e}")
            return []

    def _attach_foreign_keys(self, conn, tables) -> None:
        """Populate `fks` on the tables just collected.

        `name_fn` mirrors the `f"{table_schema}.{table_name}"` this client uses
        for `Table.name` — the two must agree or downstream resolution, which is
        an exact string match, drops every edge without complaining.
        """
        attach_foreign_keys(
            conn,
            tables,
            self._schemas or None,
            lambda schema, table: f"{schema}.{table}",
        )

    def get_schema(self, table_id: str) -> Table:
        """This method is now obsolete. Please use get_tables() instead."""
        raise NotImplementedError(
            "get_schema() is obsolete. Use get_tables() instead.")

    @discovery_progress
    def get_schemas(self, progress_callback=None):
        """Tables, views and materialized views, then stored procedures and
        functions (see app.data_sources.routines)."""
        tables = self.get_tables(progress_callback) if progress_callback else self.get_tables()
        return with_routines(tables, lambda: self.get_routines(t.name for t in tables), source="postgresql",
                             client=self, enabled=self.index_routines)

    def get_routines(self, table_names=()) -> List[Table]:
        """Stored procedures and functions as schema entries, named like tables."""
        with self.connect() as conn:
            variants = postgres_variants(conn, self._schemas or None)
        return build_routine_tables(variants, table_names, lambda schema, name: f"{schema}.{name}")

    def prompt_schema(self):
        schemas = self.get_schemas()
        return TableFormatter(schemas).table_str

    def test_connection(self):
        """Test connection to PostgreSQL and return status information."""
        try:
            with self.connect() as conn:
                conn.execute(text("SELECT 1"))
                return {
                    "success": True,
                    "message": "Successfully connected to PostgreSQL"
                }
        except Exception as e:
            return {
                "success": False,
                "message": str(e)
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
        description = f"Postgresql database at {self.host}:{self.port}/{self.database}\n\n"
        description += system_prompt

        return description
