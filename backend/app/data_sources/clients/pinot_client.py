import logging
from app.data_sources.clients.progress import discovery_progress, discovery_items, IndexingCancelled
from app.data_sources.clients.base import DataSourceClient

import re
import pandas as pd
from typing import List, Generator, Optional, Dict, Any
from contextlib import contextmanager
from app.ai.prompt_formatters import Table, TableColumn, TableFormatter

from pinotdb import db as pinot_db

from app.core.egress import pinned_request

logger = logging.getLogger(__name__)


class _ExactTextCursor(pinot_db.Cursor):
    """pinotdb's cursor, sending the text it is given unchanged when no
    parameters come with it. pinotdb formats every statement with Python's
    `%` operator, parameters or not, so `%%` became `%` and `%(` raised:
    the text the read-only guard checked was not the text sent."""

    def finalize_query_payload(self, operation, parameters=None, queryOptions=None):
        if parameters:
            return super().finalize_query_payload(operation, parameters, queryOptions)
        # The payload as pinotdb builds it (options, type hints), for an empty
        # statement that formatting leaves empty, with the text put first.
        payload = super().finalize_query_payload("", None, queryOptions)
        payload["sql"] = operation + payload["sql"]
        return payload


class _ExactTextConnection(pinot_db.Connection):
    def cursor(self):
        cursor = super().cursor()
        cursor.__class__ = _ExactTextCursor
        return cursor


def pinot_connect(**kwargs) -> _ExactTextConnection:
    """pinotdb.connect, with cursors that send text unchanged."""
    return _ExactTextConnection(**kwargs)


class PinotClient(DataSourceClient):

    # Pinot SQL is parsed by Apache Calcite: '' only, no backslash escapes
    # (Calcite SQL grammar).
    sql_literal_style = "standard"

    def __init__(
        self,
        host: str,
        port: int,
        user: Optional[str] = None,
        password: Optional[str] = None,
        secure: bool = True,
        path: str = "/query/sql",
        controller: Optional[str] = None,  # e.g. "http://controller-host:9000"
        query_options: Optional[str] = None,
        database: Optional[str] = None,  # Pinot does not use database; for parity only
    ):
        self.host = host
        self.port = port
        self.user = user
        self.password = password
        self.secure = secure
        self.path = path
        self.controller = controller
        self.query_options = query_options
        self.database = database

        # Prepare kwargs for pinotdb.connect
        self._connect_kwargs: Dict[str, Any] = {
            "host": self.host,
            "port": self.port,
            "path": self.path,
            "scheme": ("https" if self.secure else "http"),
        }
        if self.user:
            self._connect_kwargs["username"] = self.user
        if self.password:
            self._connect_kwargs["password"] = self.password
        if self.controller:
            # Expected form: http://controller-host:9000
            self._connect_kwargs["controller"] = self.controller

    @contextmanager
    def connect(self) -> Generator[Any, None, None]:
        conn = None
        try:
            conn = pinot_connect(**self._connect_kwargs)
            yield conn
        finally:
            if conn is not None:
                try:
                    conn.close()
                except IndexingCancelled:
                    raise
                except Exception:
                    pass

    def execute_query(self, sql: str) -> pd.DataFrame:
        try:
            with self.connect() as conn:
                cursor = conn.cursor()
                if self.query_options:
                    cursor.execute(sql, queryOptions=self.query_options)
                else:
                    cursor.execute(sql)
                rows = cursor.fetchall()
                cols = [d[0] for d in (cursor.description or [])] if getattr(cursor, "description", None) else []
                cursor.close()
                return pd.DataFrame(rows, columns=cols or None)
        except Exception as e:
            logger.info(f"Error executing SQL: {e}")
            raise

    def get_tables(self) -> List[Table]:
        # Simple discovery: controller list + LIMIT 0 inference, else INFORMATION_SCHEMA + LIMIT 0
        tables: Dict[str, Table] = {}
        table_names: List[str] = []

        if self.controller:
            try:
                base = self.controller.rstrip("/")
                auth = (self.user, self.password) if self.user and self.password else None
                r = pinned_request("GET", f"{base}/tables", timeout=20, auth=auth)
                r.raise_for_status()
                payload = r.json()
                table_names = payload.get("tables", []) if isinstance(payload, dict) else list(payload or [])
            except IndexingCancelled:
                raise
            except Exception:
                table_names = []

        if not table_names:
            try:
                with self.connect() as conn:
                    cursor = conn.cursor()
                    list_sql = "SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES"
                    if self.query_options:
                        cursor.execute(list_sql, queryOptions=self.query_options)
                    else:
                        cursor.execute(list_sql)
                    table_names = [row[0] for row in cursor.fetchall()]
                    cursor.close()
            except IndexingCancelled:
                raise
            except Exception as discovery_error:
                self.mark_discovery_incomplete("pinot catalog", discovery_error)
                return []

        for t in discovery_items(table_names, 'tables', label=str):
            columns: List[TableColumn] = []
            # Pinot doesn't parameterize table names; only schema-discovered
            # identifiers (letters/digits/_/.) are eligible to be probed.
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", t):
                tables[t] = Table(name=t, columns=columns, pks=[], fks=[], metadata_json={})
                continue
            try:
                probe_sql = f'SELECT * FROM "{t}" LIMIT 0'
                with self.connect() as conn:
                    cursor = conn.cursor()
                    if self.query_options:
                        cursor.execute(probe_sql, queryOptions=self.query_options)
                    else:
                        cursor.execute(probe_sql)
                    inferred = [d[0] for d in (cursor.description or [])] if getattr(cursor, "description", None) else []
                    cursor.close()
                    for c in inferred:
                        columns.append(TableColumn(name=c, dtype="STRING"))
            except IndexingCancelled:
                raise
            except Exception as discovery_error:
                self.mark_discovery_incomplete("pinot catalog", discovery_error)
                pass
            tables[t] = Table(name=t, columns=columns, pks=[], fks=[], metadata_json={})
        return list(tables.values())

    def get_schema(self, table: str) -> Table:
        raise NotImplementedError("get_schema() is obsolete. Use get_tables() instead.")

    @discovery_progress
    def get_schemas(self, progress_callback=None):
        return self.get_tables()

    def prompt_schema(self):
        schemas = self.get_schemas()
        return TableFormatter(schemas).table_str

    def test_connection(self):
        try:
            self.execute_query("SELECT 1")
            return {"success": True, "message": "Successfully connected to Pinot"}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @property
    def description(self):
        scheme = "https" if self.secure else "http"
        parts = [f"Pinot broker at {scheme}://{self.host}:{self.port}{self.path}"]
        if self.controller:
            parts.append(f"controller={self.controller}")
        if self.query_options:
            parts.append(f"queryOptions={self.query_options}")
        # Hint to guide LLMs and users toward chart-friendly outputs when columns are JSON/MAP
        parts.append(
            "JSON/MAP tip: extract scalars in SQL for readable output, e.g., "
            "jsonExtractScalar(repo, '$.full_name') AS repo_full_name, "
            "mapValue(props, 'count'), or jsonFormat(col) to stringify; "
            "always alias to human-friendly names"
        )
        return " | ".join(parts)


