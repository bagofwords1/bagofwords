from app.data_sources.clients.progress import discovery_progress, discovery_items, IndexingCancelled
from app.data_sources.clients.base import DataSourceClient

import pandas as pd
import sqlalchemy

from app.data_sources.engine_pool import get_engine
from app.data_sources.query_cancellation import track
from sqlalchemy import text
from app.data_sources.clients._exact_sql import read_sql_exact
from contextlib import contextmanager
from typing import List, Generator
from app.ai.prompt_formatters import Table, TableColumn
from app.ai.prompt_formatters import TableFormatter
from app.data_sources.routines import build_routine_tables, mysql_variants, with_routines
from app.data_sources.fk_reflection import attach_foreign_keys
from functools import cached_property
from app.data_sources.clients._sa_url import (
    MYSQL_DENIED_OPTIONS, MYSQL_PATH_OPTIONS, build_url, render, split_database_options,
)

# The driver must never answer a server's request for a local file, whatever
# the connection fields contain.
_CONNECT_ARGS = {"local_infile": False}


class MariadbClient(DataSourceClient):

    # A backslash escapes inside string literals here and '' is a quote too:
    # parameter values double both (app/ai/code_execution/query_params.py).
    sql_literal_style = "doubled"

    # Rendered into codegen prompts (<connection_clients>) so generated queries
    # express time windows with the engine's own relative date functions instead
    # of literal dates that go stale when saved code is re-executed.
    relative_date_hint = "Relative dates (MariaDB): CURDATE(), CURDATE() - INTERVAL 7 DAY, DATE_FORMAT(CURDATE(), '%Y-%m-01') for month start; the clock is the DB server's."

    def __init__(self, host, port, database, user, password, index_routines: bool = False):
        self.host = host
        # Opt-in routine indexing (see app.data_sources.routines).
        self.index_routines = bool(index_routines)
        self.port = port
        self.database = database
        self.user = user
        self.password = password

    @cached_property
    def _sa_url(self):
        # "db?charset=utf8mb4": driver options after the name keep working,
        # minus the ones that redirect the connection or touch local files.
        database, options = split_database_options(
            self.database, kind="MariaDB", host=self.host,
            denied=MYSQL_DENIED_OPTIONS, path_options=MYSQL_PATH_OPTIONS,
        )
        return build_url(
            "mysql+pymysql",
            username=self.user,
            password=(self.password or None) if self.user else None,
            host=self.host,
            port=self.port,
            database=database,
            query=options,
        )

    @cached_property
    def mariadb_uri(self):
        """Identity string (pool key, dialect detection); the engine is built
        from `_sa_url`."""
        return render(self._sa_url)

    @contextmanager
    def connect(self) -> Generator[sqlalchemy.engine.base.Connection, None, None]:
        """Yield a connection to a MariaDB database using pymysql."""
        conn = None
        try:
            engine = get_engine(self._sa_url, connect_args=dict(_CONNECT_ARGS))
            conn = engine.connect()
        except IndexingCancelled:
            raise
        except Exception as e:
            if conn is not None:
                conn.close()
            raise RuntimeError(f"Error while connecting to MariaDB: {e}")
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
            print(f"Error executing SQL: {e}")
            raise

    def get_tables(self) -> List[Table]:
        """Get all tables and their columns in the specified database."""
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
                            name=table_name, columns=[], pks=[], fks=[])
                    tables[table_name].columns.append(
                        TableColumn(name=column_name, dtype=data_type))
                self._attach_foreign_keys(conn, tables)
            return list(tables.values())
        except IndexingCancelled:
            raise
        except Exception as e:
            self.mark_discovery_incomplete("mariadb catalog", e)
            print(f"Error retrieving tables: {e}")
            return []

    def get_schema(self, table_id: str) -> Table:
        """Placeholder implementation for the abstract method."""
        raise NotImplementedError(
            "get_schema() is not implemented in MariadbClient. Use get_tables() instead.")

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
        return with_routines(tables, lambda: self.get_routines(t.name for t in tables), source="mariadb",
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
        """Test connection to MariaDB and return status information."""
        try:
            with self.connect() as conn:
                conn.execute(text("SELECT 1"))
                return {
                    "success": True,
                    "message": "Successfully connected to MariaDB using pymysql"
                }
        except Exception as e:
            return {
                "success": False,
                "message": str(e)
            }

    @property
    def description(self):
        description = f"MariaDB client (using pymysql) for database '{self.database}' at {self.host}:{self.port}"
        return description
