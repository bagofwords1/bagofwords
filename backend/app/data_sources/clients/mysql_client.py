import logging
from app.data_sources.clients.progress import discovery_progress, discovery_items, discovery_phase, IndexingCancelled
from app.data_sources.clients.base import DataSourceClient
from app.data_sources.clients._tables_fallback import get_tables_with_fallback

import pandas as pd
import sqlalchemy

from app.data_sources.engine_pool import get_engine
from app.data_sources.query_cancellation import track
from sqlalchemy import text
from app.data_sources.clients._connect_timeout import (
    connect_error, lift_pymysql_read_timeout, pymysql_connect_args,
)
from app.data_sources.clients._exact_sql import read_sql_exact
from contextlib import contextmanager
from typing import List, Generator, Optional
from app.ai.prompt_formatters import Table, TableColumn
from app.ai.prompt_formatters import TableFormatter
from app.data_sources.routines import build_routine_tables, mysql_variants, with_routines
from app.data_sources.fk_reflection import attach_foreign_keys
from functools import cached_property
from app.data_sources.clients._sa_url import (
    MYSQL_DENIED_OPTIONS, MYSQL_PATH_OPTIONS, build_url, render, split_database_options,
)

logger = logging.getLogger(__name__)

# The driver must never answer a server's request for a local file, whatever
# the connection fields contain.
_CONNECT_ARGS = {"local_infile": False}


class MysqlClient(DataSourceClient):

    # A backslash escapes inside string literals here and '' is a quote too:
    # parameter values double both (app/ai/code_execution/query_params.py).
    sql_literal_style = "doubled"

    # Rendered into codegen prompts (<connection_clients>) so generated queries
    # express time windows with the engine's own relative date functions instead
    # of literal dates that go stale when saved code is re-executed.
    relative_date_hint = "Relative dates (MySQL): CURDATE(), CURDATE() - INTERVAL 7 DAY, DATE_FORMAT(CURDATE(), '%Y-%m-01') for month start; the clock is the DB server's."

    def __init__(self, host, port, database, user: Optional[str] = None, password: Optional[str] = None,
                 index_routines: bool = False):
        self.host = host
        # Opt-in routine indexing (see app.data_sources.routines).
        self.index_routines = bool(index_routines)
        self.port = port
        self.database = database
        if password not in (None, "") and user in (None, ""):
            raise ValueError("A user must be provided when supplying a password.")
        self.user = user
        self.password = password

    @cached_property
    def _sa_url(self):
        # "db?charset=utf8mb4": driver options after the name keep working,
        # minus the ones that redirect the connection or touch local files.
        database, options = split_database_options(
            self.database, kind="MySQL", host=self.host,
            denied=MYSQL_DENIED_OPTIONS, path_options=MYSQL_PATH_OPTIONS,
        )
        return build_url(
            "mysql+pymysql",
            username=self.user,
            password=self.password if self.user not in (None, "") else None,
            host=self.host,
            port=self.port,
            database=database,
            query=options,
        )

    @cached_property
    def mysql_uri(self):
        """Identity string (pool key, dialect detection); the engine is built
        from `_sa_url`."""
        return render(self._sa_url)

    @contextmanager
    def connect(self) -> Generator[sqlalchemy.engine.base.Connection, None, None]:
        """Yield a connection to a MySQL db."""
        conn = None
        try:
            engine = get_engine(
                self._sa_url, connect_args={**_CONNECT_ARGS, **pymysql_connect_args(self._sa_url)},
                on_connect=lift_pymysql_read_timeout(self._sa_url))
            conn = engine.connect()
        except IndexingCancelled:
            raise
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
            conn.close()
        # NB: no engine.dispose() — the engine is pooled and shared
        # (engine_pool). conn.close() above returns the connection.

    def execute_query(self, sql: str) -> pd.DataFrame:
        """Execute SQL statement and return the result as a DataFrame."""
        try:
            with self.connect() as conn:
                df = read_sql_exact(sql, conn)
            return df
        except Exception as e:
            logger.info(f"Error executing SQL: {e}")
            raise

    # Enriched catalog query first, the basic listing if it fails.
    get_tables = get_tables_with_fallback

    def _get_tables_enriched(self) -> List[Table]:
        """Get tables with column/table comments. May fail on some MySQL versions."""
        discovery_phase('reading_columns')
        with self.connect() as conn:
            sql = """
                SELECT
                    c.table_name,
                    c.column_name,
                    c.data_type,
                    c.column_comment,
                    t.table_comment
                FROM information_schema.columns c
                LEFT JOIN information_schema.tables t
                    ON c.table_schema = t.table_schema AND c.table_name = t.table_name
                WHERE c.table_schema = :database
                ORDER BY c.table_name, c.ordinal_position
            """
            result = conn.execute(text(sql), {'database': self.database}).fetchall()

            tables = {}
            for row in discovery_items(result, 'columns', label=lambda row: '.'.join(str(v) for v in row[:3])):
                table_name, column_name, data_type, col_comment, tbl_comment = row

                if table_name not in tables:
                    tables[table_name] = Table(
                        name=table_name,
                        description=tbl_comment if tbl_comment else None,
                        columns=[],
                        pks=None,
                        fks=None
                    )
                tables[table_name].columns.append(TableColumn(
                    name=column_name,
                    dtype=data_type,
                    description=col_comment if col_comment else None
                ))
            self._attach_foreign_keys(conn, tables)
            return list(tables.values())

    def _get_tables_basic(self) -> List[Table]:
        """Get tables without comments (original query - always works)."""
        discovery_phase('metadata_fallback')
        try:
            with self.connect() as conn:
                sql = """
                    SELECT table_name, column_name, data_type
                    FROM information_schema.columns
                    WHERE table_schema = :database
                    ORDER BY table_name, ordinal_position
                """
                result = conn.execute(
                    text(sql), {'database': self.database}).fetchall()

                tables = {}
                for row in discovery_items(result, 'columns', label=lambda row: '.'.join(str(v) for v in row[:3])):
                    table_name, column_name, data_type = row

                    if table_name not in tables:
                        tables[table_name] = Table(
                            name=table_name, columns=[], pks=None, fks=None)
                    tables[table_name].columns.append(
                        TableColumn(name=column_name, dtype=data_type))
                self._attach_foreign_keys(conn, tables)
            return list(tables.values())
        except IndexingCancelled:
            raise
        except Exception as e:
            self.mark_discovery_incomplete("SQL catalog", e)
            logger.info(f"Error retrieving tables: {e}")
            return []

    def get_schema(self, table_id: str) -> Table:
        """This method is now obsolete. Please use get_tables() instead."""
        raise NotImplementedError(
            "get_schema() is obsolete. Use get_tables() instead.")

    def _attach_foreign_keys(self, conn, tables) -> None:
        """Populate `fks` on the tables just collected.

        This client addresses a single database and names tables bare, so both
        the reference string and the dict key drop the schema. Passing the
        default tuple key here would match nothing and silently yield no edges.
        """
        attach_foreign_keys(
            conn,
            tables,
            None,
            lambda schema, table: table,
            key_fn=lambda schema, table: table,
        )

    @discovery_progress
    def get_schemas(self, progress_callback=None):
        """Tables and views, then stored procedures and functions (see
        app.data_sources.routines)."""
        tables = self.get_tables()
        return with_routines(tables, lambda: self.get_routines(t.name for t in tables), source="mysql",
                             client=self, enabled=self.index_routines)

    def get_routines(self, table_names=()) -> List[Table]:
        """Stored procedures and functions as schema entries. Tables are named
        bare (one database per connection), so routines are too."""
        with self.connect() as conn:
            variants = mysql_variants(conn, self.database)
        return build_routine_tables(variants, table_names, lambda schema, name: name)

    def prompt_schema(self):
        schemas = self.get_schemas()
        return TableFormatter(schemas).table_str

    def test_connection(self):
        """Test connection to MySQL and return status information."""
        try:
            with self.connect() as conn:
                conn.execute(text("SELECT 1"))
                return {
                    "success": True,
                    "message": "Successfully connected to MySQL"
                }
        except Exception as e:
            return {
                "success": False,
                "message": str(e)
            }

    @property
    def description(self):
        description = f"MySQL client for database '{
            self.database}' at {self.host}:{self.port}"
        return description
