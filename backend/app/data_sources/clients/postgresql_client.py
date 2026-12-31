from app.data_sources.clients.progress import discovery_progress, discovery_phase
from app.data_sources.clients.base import DataSourceClient, _accepts_kwarg
from app.data_sources.clients import schema_discovery
from app.data_sources.clients.progress import make_reporter, IndexingCancelled

import logging

import pandas as pd
import sqlalchemy

from app.data_sources.clients._connect_timeout import connect_error, postgres_connect_args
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


# One schema's columns with their comments. Table OIDs come from pg_class
# through the schema's namespace (not the pg_statio_all_tables view, which
# computes I/O statistics for every table in the database on every read).
_SCHEMA_COLUMNS_ENRICHED = text("""
    SELECT
        c.table_schema,
        c.table_name,
        c.column_name,
        c.data_type,
        col_desc.description AS column_comment,
        tbl_desc.description AS table_comment
    FROM information_schema.columns c
    LEFT JOIN pg_catalog.pg_namespace pn
        ON pn.nspname = c.table_schema
    LEFT JOIN pg_catalog.pg_class pc
        ON pc.relnamespace = pn.oid AND pc.relname = c.table_name
    LEFT JOIN pg_catalog.pg_description col_desc
        ON col_desc.objoid = pc.oid
        AND col_desc.classoid = 'pg_catalog.pg_class'::regclass
        AND col_desc.objsubid = c.ordinal_position
    LEFT JOIN pg_catalog.pg_description tbl_desc
        ON tbl_desc.objoid = pc.oid
        AND tbl_desc.classoid = 'pg_catalog.pg_class'::regclass
        AND tbl_desc.objsubid = 0
    WHERE c.table_catalog = :database AND c.table_schema = :schema
    ORDER BY c.table_name, c.ordinal_position
""")

# The same without comments, for a login that cannot read pg_description.
_SCHEMA_COLUMNS_BASIC = text("""
    SELECT table_schema, table_name, column_name, data_type
    FROM information_schema.columns
    WHERE table_catalog = :database AND table_schema = :schema
    ORDER BY table_name, ordinal_position
""")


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
                lambda url: get_engine(url, connect_args={
                    "sslmode": self.sslmode, **postgres_connect_args(url)}).connect(),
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
            raise RuntimeError(connect_error(e, self.host, self.port))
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
            logger.info(f"Error executing SQL: {e}")
            raise

    # Unread schemas are reported as table-name prefixes: tables are named
    # `schema.table`, so a schema's tables start with `schema.`.
    unindexed_table_prefix_separator = "."

    def get_tables(self, progress_callback=None, unit_sink=None, event_sink=None) -> list[Table]:
        """Tables, views and materialized views with their columns and comments.

        Read one schema per statement (see clients/schema_discovery.py), so no
        statement grows with the whole catalog. `BOW_SQL_DISCOVERY_MODE=catalog`
        restores the single whole-catalog read.
        """
        self._unread_schemas: list[str] = []
        self._unreadable: list[dict] = []
        if not schema_discovery.per_schema_enabled():
            return self._get_tables_catalog(progress_callback)
        return self._get_tables_per_schema(unit_sink=unit_sink, event_sink=event_sink)

    # -- per schema ---------------------------------------------------------

    def _get_tables_per_schema(self, unit_sink=None, event_sink=None) -> list[Table]:
        discovery_phase('listing_schemas')
        try:
            schemas = self._discovery_schemas()
            result = schema_discovery.read_schemas(
                schemas, self._read_schema,
                client=self, engine="postgresql", unit_sink=unit_sink, event_sink=event_sink,
                secrets=[self.password] if self.password else [],
                statements_per_schema=4,
            )
        except schema_discovery.DiscoveryFailed as exc:
            # Nothing could be read: the typed "discovery incomplete" error,
            # with the reason, and the previous catalog is kept.
            logger.warning("postgresql discovery: %s", exc)
            self.mark_discovery_incomplete("postgresql catalog", str(exc))
            return []
        for schema, failure in result.failures.items():
            self._unread_schemas.append(schema)
            self._unreadable.append(failure.entry())
        return schema_discovery.tables_from_payloads(result.payloads.values())

    def _discovery_schemas(self) -> list[str]:
        """The schemas to read: the configured ones, or every schema in the
        database. System schemas only when the connection opts in; toast and
        temporary schemas never (they hold no tables an agent can query)."""
        system = {s.casefold() for s in self.SYSTEM_SCHEMAS}
        if self._schemas:
            return [
                s for s in self._schemas
                if self.include_system_schemas or s.casefold() not in system
            ]
        try:
            with self.connect() as conn:
                rows = conn.execute(text(
                    "SELECT nspname FROM pg_catalog.pg_namespace "
                    "WHERE nspname NOT LIKE 'pg\\_toast%' AND nspname NOT LIKE 'pg\\_temp\\_%' "
                    "ORDER BY nspname"
                )).fetchall()
        except IndexingCancelled:
            raise
        except Exception as exc:
            secrets = [self.password] if self.password else []
            raise schema_discovery.DiscoveryFailed(
                f"could not list the schemas: {schema_discovery.describe(exc, secrets)}"
            ) from exc
        return [
            str(r[0]) for r in rows
            if r and r[0] and (self.include_system_schemas or str(r[0]).casefold() not in system)
        ]

    def _read_schema(self, schema: str) -> dict:
        """One schema as a JSON-serializable payload (what `unit_sink` stages).

        Comments come from pg_description joined through pg_class; if this
        login cannot read them, the schema is read without comments; after a
        permission error, or after a few other failures, so are the ones after
        it. A time or cost limit is NOT such a failure:
        the plain read would hit it too, so it is raised for the schema to be
        retried or skipped.
        """
        with self.connect() as conn:
            self._apply_statement_limit(conn)
            tables: dict = {}
            with_comments = getattr(self, "_comments_available", True)
            rows = None
            if with_comments:
                try:
                    rows = conn.execute(_SCHEMA_COLUMNS_ENRICHED, {"database": self.database, "schema": schema}).fetchall()
                except IndexingCancelled:
                    raise
                except Exception as exc:
                    kind = schema_discovery.classify(exc)
                    if kind not in ("permission", "other"):
                        raise
                    with_comments = False
                    if schema_discovery.comments_unavailable_for_run(self, kind):
                        logger.warning("postgresql discovery: comments unreadable for this login, reading every "
                                       "further schema without them: %s", type(exc).__name__)
                    else:
                        logger.warning("postgresql discovery: comments unreadable for one schema, reading it "
                                       "without them: %s", type(exc).__name__)
                    conn.rollback()
                    self._apply_statement_limit(conn)
            if rows is None:
                rows = conn.execute(_SCHEMA_COLUMNS_BASIC, {"database": self.database, "schema": schema}).fetchall()
            for row in rows:
                table_schema, table_name, column_name, data_type = row[:4]
                col_comment, tbl_comment = (row[4], row[5]) if with_comments and len(row) >= 6 else (None, None)
                key = (table_schema, table_name)
                if key not in tables:
                    tables[key] = Table(
                        name=f"{table_schema}.{table_name}",
                        description=tbl_comment,
                        columns=[], pks=[], fks=[],
                        metadata_json={"schema": table_schema},
                    )
                tables[key].columns.append(TableColumn(name=column_name, dtype=data_type, description=col_comment))
            self._append_materialized_views(conn, tables, with_comments=with_comments, schemas=[schema])
            self._attach_foreign_keys(conn, tables, schemas=[schema])
        return {
            "schema": schema,
            "comments": "ok" if with_comments else "unavailable",
            "tables": [t.model_dump(mode="json") for t in tables.values()],
        }

    def _apply_statement_limit(self, conn) -> None:
        """BOW's own limit for the catalog statements of this transaction —
        never above one the server already sets for this login."""
        limit_ms = int(schema_discovery.statement_limit_seconds() * 1000)
        if limit_ms <= 0:
            return
        current = conn.execute(text(
            "SELECT setting FROM pg_catalog.pg_settings WHERE name = 'statement_timeout'"
        )).scalar()
        try:
            current_ms = int(current)
        except (TypeError, ValueError):
            current_ms = 0
        if current_ms <= 0 or current_ms > limit_ms:
            conn.execute(text(f"SET LOCAL statement_timeout = {limit_ms}"))

    def unindexed_table_prefixes(self) -> list[str]:
        """Schemas the last discovery could not read: the refresh keeps the
        tables an earlier run indexed for them."""
        return sorted(getattr(self, "_unread_schemas", None) or [])

    def index_stats(self) -> dict:
        unreadable = list(getattr(self, "_unreadable", None) or [])
        if not unreadable:
            return {}
        return {"unreadable_datasets": unreadable, "unreadable_dataset_count": len(unreadable)}

    def count_tables(self) -> int:
        """Tables, views and materialized views, counted from the catalog —
        what the connection test needs, without reading every column of
        every table (see connection_service._acount_tables_for_validation)."""
        params = {"database": self.database}
        tbl_where = ["table_catalog = :database", *self._system_schema_filter("table_schema")]
        mv_where = ["c.relkind = 'm'", *self._system_schema_filter("n.nspname")]
        if self._schemas:
            keys = []
            for idx, sch in enumerate(self._schemas):
                params[f"s{idx}"] = sch
                keys.append(f":s{idx}")
            tbl_where.append(f"table_schema IN ({', '.join(keys)})")
            mv_where.append(f"n.nspname IN ({', '.join(keys)})")
        with self.connect() as conn:
            tables = conn.execute(text(
                f"SELECT count(*) FROM information_schema.tables WHERE {' AND '.join(tbl_where)}"
            ), params).scalar()
            matviews = conn.execute(text(
                "SELECT count(*) FROM pg_catalog.pg_class c "
                "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                f"WHERE {' AND '.join(mv_where)}"
            ), params).scalar()
        return int(tables or 0) + int(matviews or 0)

    # -- whole catalog (BOW_SQL_DISCOVERY_MODE=catalog) -----------------------

    def _get_tables_catalog(self, progress_callback=None) -> list[Table]:
        """The whole catalog in one statement, with a plain fallback when the
        comments cannot be read."""
        try:
            return self._get_tables_enriched(progress_callback) if progress_callback else self._get_tables_enriched()
        except IndexingCancelled:
            raise
        except Exception as exc:
            if schema_discovery.is_limit_error(exc):
                # The plain read covers the same catalog and would hit the
                # same limit: report it now instead of after a second wait.
                logger.warning("postgresql discovery: catalog read stopped by a limit", exc_info=True)
                self.mark_discovery_incomplete(
                    "postgresql catalog",
                    schema_discovery.describe(exc, [self.password] if self.password else []),
                )
                return []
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

    def _append_materialized_views(self, conn, tables: dict, with_comments: bool, schemas=None) -> None:
        """Append materialized view columns (and optional comments) to `tables`.

        Materialized views (pg_class.relkind = 'm') are a Postgres-specific
        object and are not present in information_schema, so the standard table
        queries miss them. This reads them directly from pg_catalog.
        `schemas` narrows the read (one schema per call in per-schema discovery).
        """
        params = {}
        where_clauses = [
            "c.relkind = 'm'",
            *self._system_schema_filter("n.nspname"),
        ]
        schemas = list(schemas) if schemas else self._schemas
        if schemas:
            in_keys = []
            for idx, sch in enumerate(schemas):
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
            logger.warning("postgresql discovery: plain catalog read failed", exc_info=True)
            self.mark_discovery_incomplete(
                "postgresql catalog",
                schema_discovery.describe(e, [self.password] if self.password else []),
            )
            return []

    def _attach_foreign_keys(self, conn, tables, schemas=None) -> None:
        """Populate `fks` on the tables just collected.

        `name_fn` mirrors the `f"{table_schema}.{table_name}"` this client uses
        for `Table.name` — the two must agree or downstream resolution, which is
        an exact string match, drops every edge without complaining.
        """
        attach_foreign_keys(
            conn,
            tables,
            list(schemas) if schemas else (self._schemas or None),
            lambda schema, table: f"{schema}.{table}",
        )

    def get_schema(self, table_id: str) -> Table:
        """This method is now obsolete. Please use get_tables() instead."""
        raise NotImplementedError(
            "get_schema() is obsolete. Use get_tables() instead.")

    @discovery_progress
    def get_schemas(self, progress_callback=None, unit_sink=None, event_sink=None):
        """Tables, views and materialized views, then stored procedures and
        functions (see app.data_sources.routines)."""
        # Forwarded only when accepted: shims and test doubles that replace
        # get_tables may predate them.
        extra = {k: v for k, v in (("unit_sink", unit_sink), ("event_sink", event_sink))
                 if v is not None and _accepts_kwarg(self.get_tables, k)}
        tables = (self.get_tables(progress_callback, **extra) if progress_callback
                  else self.get_tables(**extra))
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
