from app.data_sources.clients.progress import discovery_progress, discovery_items, discovery_phase, IndexingCancelled
from app.data_sources.clients.base import DataSourceClient

import pandas as pd
import clickhouse_connect
from typing import List, Generator
from app.ai.prompt_formatters import Table, TableColumn
from app.ai.prompt_formatters import TableFormatter
from contextlib import contextmanager


def _clickhouse_extraction_source(client):
    """Materialize through clickhouse-connect, not SQLAlchemy.

    EXPLAIN ESTIMATE for the pre-flight check, Arrow streaming into the
    artifact, and KILL QUERY on early stop. See fast/clickhouse_source.py.
    """
    from app.data_sources.fast.clickhouse_source import ClickHouseSource

    return ClickHouseSource(client)


class ClickhouseClient(DataSourceClient):

    # A backslash escapes inside string literals here and '' is a quote too:
    # parameter values double both (app/ai/code_execution/query_params.py).
    sql_literal_style = "doubled"

    # Rendered into codegen prompts (<connection_clients>) so generated queries
    # express time windows with the engine's own relative date functions instead
    # of literal dates that go stale when saved code is re-executed.
    relative_date_hint = "Relative dates (ClickHouse): today(), today() - 7, toStartOfMonth(today()); the clock is the server timezone."

    def __init__(self, host, port, user, password, database, secure=True):
        self.host = host
        self.port = port
        self.user = user
        self.password = password
        # Accept comma-separated databases; use the first as the default
        self.database = database
        self._databases = []
        if isinstance(self.database, str) and self.database.strip():
            parts = [d.strip() for d in self.database.split(",") if d.strip()]
            seen = set()
            for d in parts:
                if d not in seen:
                    seen.add(d)
                    self._databases.append(d)
        # Primary database for the connection/session
        self._primary_database = self._databases[0] if self._databases else self.database
        self.secure = secure

        client_kwargs = {
            "host": self.host,
            "port": self.port,
            "username": self.user,
            "password": self.password,
            "secure": self.secure,
            "verify": not self.secure,
        }
        # Only include database if provided; otherwise let server default apply
        if self._primary_database:
            client_kwargs["database"] = self._primary_database
        self._client_kwargs = client_kwargs
        self._client = None

    @property
    def client(self):
        """The clickhouse-connect client, built on first use.

        `get_client` is not free: it runs three round-trips (version, settings,
        a probe) the moment it is called. Agents build a client for every
        connection on every turn, including turns answered entirely from a
        custom table's local copy — and on ClickHouse Cloud any query, however
        small, wakes an idle service and bills compute. Deferring it means a
        turn that never queries the source never touches it.
        """
        if self._client is None:
            self._client = clickhouse_connect.get_client(**self._client_kwargs)
        return self._client

    # Resolved lazily by fast/sources.source_for.
    EXTRACTION_SOURCE = staticmethod(_clickhouse_extraction_source)

    @contextmanager
    def connect(self) -> Generator[clickhouse_connect.driver.Client, None, None]:
        """Yield a connection to ClickHouse."""
        try:
            yield self.client
        finally:
            # No specific close method for clickhouse_connect, but ensuring resource cleanup if needed
            pass

    def execute_query(self, sql: str) -> pd.DataFrame:
        """Run SQL statement and return the result as a DataFrame."""
        try:
            with self.connect() as conn:
                result = conn.query(sql)
                df = pd.DataFrame(result.result_set, columns=result.column_names)
                return df
        except Exception as e:
            print(f"Error executing SQL: {e}")
            raise

    def get_tables(self) -> List[Table]:
        """Get tables with graceful fallback if enriched query fails."""
        try:
            return self._get_tables_enriched()
        except IndexingCancelled:
            raise
        except Exception:
            return self._get_tables_basic()

    def _get_tables_enriched(self) -> List[Table]:
        """Get tables with column/table comments. May fail on some ClickHouse versions."""
        discovery_phase('reading_columns')
        with self.connect() as conn:
            if self._databases:
                quoted = ", ".join([f"'{d.replace("'", "''")}'" for d in self._databases])
                where_sql = f"WHERE c.database IN ({quoted})"
            elif self._primary_database:
                where_sql = f"WHERE c.database = '{self._primary_database.replace("'", "''")}'"
            else:
                where_sql = ""

            sql = f"""
                SELECT
                    c.database,
                    c.table AS table_name,
                    c.name AS column_name,
                    c.type AS data_type,
                    c.comment AS column_comment,
                    t.comment AS table_comment
                FROM system.columns c
                LEFT JOIN system.tables t
                    ON c.database = t.database AND c.table = t.name
                {where_sql}
                ORDER BY c.database, c.table, c.position
            """

            result = conn.query(sql).result_rows

            tables = {}
            for row in discovery_items(result, 'columns', label=lambda row: '.'.join(str(v) for v in row[:3])):
                database_name, table_name, column_name, data_type, col_comment, tbl_comment = row
                fqn = f"{database_name}.{table_name}"

                if fqn not in tables:
                    tables[fqn] = Table(
                        name=fqn,
                        description=tbl_comment if tbl_comment else None,
                        columns=[],
                        pks=None,
                        fks=None,
                        metadata_json={"database": database_name}
                    )
                tables[fqn].columns.append(TableColumn(
                    name=column_name,
                    dtype=data_type,
                    description=col_comment if col_comment else None
                ))

            return list(tables.values())

    def _get_tables_basic(self) -> List[Table]:
        """Get tables without comments (original query - always works)."""
        discovery_phase('metadata_fallback')
        try:
            with self.connect() as conn:
                if self._databases:
                    quoted = ", ".join([f"'{d.replace("'", "''")}'" for d in self._databases])
                    where_sql = f"WHERE database IN ({quoted})"
                elif self._primary_database:
                    where_sql = f"WHERE database = '{self._primary_database.replace("'", "''")}'"
                else:
                    where_sql = ""

                sql = f"""
                    SELECT
                        database,
                        table AS table_name,
                        name AS column_name,
                        type AS data_type
                    FROM system.columns
                    {where_sql}
                    ORDER BY database, table_name, position
                """

                result = conn.query(sql).result_rows

                tables = {}
                for row in discovery_items(result, 'columns', label=lambda row: '.'.join(str(v) for v in row[:3])):
                    database_name, table_name, column_name, data_type = row
                    fqn = f"{database_name}.{table_name}"

                    if fqn not in tables:
                        tables[fqn] = Table(
                            name=fqn, columns=[], pks=None, fks=None)
                    tables[fqn].columns.append(
                        TableColumn(name=column_name, dtype=data_type))

                return list(tables.values())
        except IndexingCancelled:
            raise
        except Exception as e:
            self.mark_discovery_incomplete("SQL catalog", e)
            print(f"Error retrieving tables: {e}")
            return []

    def get_schema(self, table: str) -> Table:
        """This method is now obsolete. Please use get_tables() instead."""
        raise NotImplementedError(
            "get_schema() is obsolete. Use get_tables() instead.")

    @discovery_progress
    def get_schemas(self, progress_callback=None):
        """Get schemas for all tables in the specified database."""
        return self.get_tables()

    def prompt_schema(self):
        schemas = self.get_schemas()
        return TableFormatter(schemas).table_str

    def test_connection(self):
        """Test connection to ClickHouse and return status information."""
        try:
            with self.connect() as conn:
                conn.query("SELECT 1")
                return {
                    "success": True,
                    "message": "Successfully connected to ClickHouse"
                }
        except Exception as e:
            return {
                "success": False,
                "message": str(e)
            }

    @property
    def description(self):
        if self._databases:
            databases = ", ".join(self._databases)
            description = f"ClickHouse database(s) '{databases}' at {self.host}"
        elif self._primary_database:
            description = f"ClickHouse database '{self._primary_database}' at {self.host}"
        else:
            description = f"ClickHouse (all accessible databases) at {self.host}"
        return description
