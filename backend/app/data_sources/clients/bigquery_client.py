from app.data_sources.clients.progress import discovery_progress, discovery_items, discovery_phase, IndexingCancelled
from app.data_sources.clients.base import DataSourceClient

import json
import os
import threading
import pandas as pd
from google.cloud import bigquery
from google.oauth2 import service_account
from app.core.egress import check_google_token_uri
from app.data_sources.google_default_credentials import (
    GoogleDefaultCredentialsError,
    explain_refresh_error,
    normalize_target_service_account,
    require_default_credentials_allowed,
    resolve_default_credentials,
)
from typing import List, Generator, Optional
from app.ai.prompt_formatters import Table, TableColumn
from app.ai.prompt_formatters import TableFormatter
from contextlib import contextmanager


def _bigquery_extraction_source(client):
    """Materialize through BigQuery's own API, not SQLAlchemy.

    A dry run gives exact scan bytes for free, `to_arrow_iterable` yields the
    Arrow batches the extractor wants anyway, and `job.cancel()` stops a job
    that is still billing. See fast/bigquery_source.py.
    """
    from app.data_sources.fast.bigquery_source import BigQuerySource

    return BigQuerySource(client)


class BigqueryClient(DataSourceClient):

    # Inside a string literal '' is not a quote here and a backslash escapes:
    # parameter values double the backslash and write a quote as \'
    # (app/ai/code_execution/query_params.py).
    sql_literal_style = "backslash"

    # Rendered into codegen prompts (<connection_clients>) so generated queries
    # express time windows with the engine's own relative date functions instead
    # of literal dates that go stale when saved code is re-executed.
    relative_date_hint = "Relative dates (BigQuery): CURRENT_DATE() is UTC by default — pass a timezone (e.g. CURRENT_DATE('Asia/Jerusalem')) when day boundaries matter; DATE_SUB(CURRENT_DATE(), INTERVAL 7 DAY), DATE_TRUNC(CURRENT_DATE(), MONTH)."

    def __init__(self, project_id, credentials_json=None, dataset=None, maximum_bytes_billed: Optional[int] = None, use_query_cache: bool = False, access_token: str = None, use_application_default_credentials: bool = False, target_service_account: Optional[str] = None):
        self.project_id = project_id
        self.credentials_json = credentials_json
        self.dataset = dataset
        self._delegated_access_token = access_token
        # Keyless mode: authenticate as the deployment's own Google identity
        # (see app/data_sources/google_default_credentials.py). Only an explicit
        # True selects it — a missing key never falls back to that identity.
        self.use_application_default_credentials = use_application_default_credentials is True
        self.target_service_account = None
        # Accept comma-separated datasets; normalize and dedupe while preserving order
        self._datasets = []
        if isinstance(self.dataset, str) and self.dataset.strip():
            parts = [s.strip() for s in self.dataset.split(",") if s.strip()]
            seen = set()
            for p in parts:
                if p not in seen:
                    seen.add(p)
                    self._datasets.append(p)
        # Primary dataset for legacy expectations
        self._primary_dataset = (self._datasets[0] if self._datasets else (self.dataset if isinstance(self.dataset, str) and self.dataset.strip() else None))
        self.maximum_bytes_billed = maximum_bytes_billed
        self.use_query_cache = use_query_cache

        # Support delegated OAuth access token, the deployment's default
        # credentials, service account JSON, or file path
        self.credentials = None
        self._client = None
        self._client_lock = threading.Lock()
        if self._delegated_access_token:
            # A user's own sign-in always wins: per-user auth must never widen
            # into the connection's shared identity.
            from google.oauth2.credentials import Credentials as OAuthCredentials
            self.credentials = OAuthCredentials(token=self._delegated_access_token)
        elif self.use_application_default_credentials:
            # Checked here so a disabled deployment or a malformed target is
            # reported as soon as the client is built. The lookup itself can
            # reach the metadata server or a token endpoint, so it waits for
            # first use, which runs in a worker thread (see ``client``).
            require_default_credentials_allowed()
            self.target_service_account = normalize_target_service_account(target_service_account)
            return
        elif isinstance(self.credentials_json, str):
            # Try to parse as JSON content first (preferred & more secure)
            try:
                info = json.loads(self.credentials_json)
                if not isinstance(info, dict):
                    raise ValueError("Parsed credentials JSON is not an object")
            except (json.JSONDecodeError, ValueError):
                info = None
            if info is not None:
                # token_uri is where google-auth POSTs the signed assertion.
                check_google_token_uri(info)
                self.credentials = service_account.Credentials.from_service_account_info(info)
            else:
                # Fall back to treating the string as a file path on the server
                if not os.path.isfile(self.credentials_json):
                    raise ValueError(
                        "Provided BigQuery credentials are neither valid JSON content nor a readable server file path."
                    )
                with open(self.credentials_json) as fh:
                    info = json.load(fh)
                check_google_token_uri(info)
                self.credentials = service_account.Credentials.from_service_account_info(info)
        elif self.credentials_json is None:
            raise ValueError("Either access_token or credentials_json must be provided")
        else:
            raise TypeError("credentials_json must be a JSON string or a server file path string")

        self._client = bigquery.Client(project=self.project_id, credentials=self.credentials)

    @property
    def client(self) -> bigquery.Client:
        """The underlying ``google.cloud.bigquery.Client``.

        Built in ``__init__`` for key and OAuth auth. In keyless mode it is
        built on first use instead, because resolving the deployment identity
        does network I/O that must not run on the event loop.
        """
        if self._client is None:
            with self._client_lock:
                if self._client is None:
                    self.credentials = resolve_default_credentials(
                        target_service_account=self.target_service_account,
                    )
                    self._client = bigquery.Client(project=self.project_id, credentials=self.credentials)
        return self._client

    @client.setter
    def client(self, value) -> None:
        self._client = value

    # Resolved lazily by fast/sources.source_for.
    EXTRACTION_SOURCE = staticmethod(_bigquery_extraction_source)

    @contextmanager
    def connect(self) -> Generator[bigquery.Client, None, None]:
        """Yield a connection to BigQuery."""
        try:
            yield self.client
        finally:
            # No explicit close method for BigQuery client, but ensuring resource cleanup if needed
            pass

    def execute_query(self, sql: str, maximum_bytes_billed: Optional[int] = None, use_query_cache: Optional[bool] = None) -> pd.DataFrame:
        """Run SQL statement and return the result as a DataFrame.

        Args:
            sql: SQL to execute.
            maximum_bytes_billed: Optional per-call cap. If 0 or None, no cap. Defaults to client-level setting.
            use_query_cache: Optional per-call cache flag. Defaults to client-level setting.
        """
        try:
            with self.connect() as conn:
                # Determine effective settings
                cap = self.maximum_bytes_billed if maximum_bytes_billed is None else maximum_bytes_billed
                cache_flag = self.use_query_cache if use_query_cache is None else use_query_cache

                job_config = bigquery.QueryJobConfig(use_query_cache=bool(cache_flag))
                # Only set maximum_bytes_billed if a positive integer cap is provided
                if isinstance(cap, int) and cap > 0:
                    job_config.maximum_bytes_billed = int(cap)

                query_job = conn.query(sql, job_config=job_config)
                result = query_job.result()
                df = result.to_dataframe()
            return df
        except Exception as e:
            print(f"Error executing SQL: {e}")
            raise e

    def get_tables(self) -> List[Table]:
        """Get tables with graceful fallback if enriched query fails."""
        try:
            return self._get_tables_enriched()
        except IndexingCancelled:
            raise
        except Exception:
            return self._get_tables_basic()

    def _get_tables_enriched(self) -> List[Table]:
        """Get tables with column/table descriptions. May fail on some BigQuery configurations."""
        discovery_phase('reading_columns')
        with self.connect() as conn:
            if self._datasets:
                datasets = self._datasets
            else:
                datasets = [d.dataset_id for d in conn.list_datasets()]

            tables = {}
            for ds in discovery_items(datasets, 'datasets', label=str):
                # Query with column descriptions and table descriptions
                sql = f"""
                    SELECT
                        c.table_name,
                        c.column_name,
                        c.data_type,
                        c.description AS column_description,
                        t.option_value AS table_description
                    FROM `{self.project_id}.{ds}.INFORMATION_SCHEMA.COLUMNS` c
                    LEFT JOIN `{self.project_id}.{ds}.INFORMATION_SCHEMA.TABLE_OPTIONS` t
                        ON c.table_name = t.table_name AND t.option_name = 'description'
                    ORDER BY c.table_name, c.ordinal_position
                """
                query_job = conn.query(sql)
                results = query_job.result().to_dataframe()

                for _, row in discovery_items(results.iterrows(), 'columns', total=len(results), label=lambda pair: ds + '.' + str(pair[1]['table_name']) + '.' + str(pair[1]['column_name'])):
                    table_name = row["table_name"]
                    column_name = row["column_name"]
                    data_type = row["data_type"]
                    col_desc = row.get("column_description")
                    tbl_desc = row.get("table_description")

                    key = (ds, table_name)
                    fqn = f"{ds}.{table_name}"
                    if key not in tables:
                        tables[key] = Table(
                            name=fqn,
                            description=tbl_desc,
                            columns=[],
                            pks=None,
                            fks=None,
                            metadata_json={"dataset": ds}
                        )
                    tables[key].columns.append(TableColumn(
                        name=column_name,
                        dtype=data_type,
                        description=col_desc
                    ))

            return list(tables.values())

    def _get_tables_basic(self) -> List[Table]:
        """Get tables without descriptions (original query - always works)."""
        discovery_phase('metadata_fallback')
        try:
            with self.connect() as conn:
                if self._datasets:
                    datasets = self._datasets
                else:
                    datasets = [d.dataset_id for d in conn.list_datasets()]

                tables = {}
                for ds in discovery_items(datasets, 'datasets', label=str):
                    sql = f"""
                        SELECT table_name, column_name, data_type
                        FROM `{self.project_id}.{ds}.INFORMATION_SCHEMA.COLUMNS`
                        ORDER BY table_name, ordinal_position
                    """
                    query_job = conn.query(sql)
                    results = query_job.result().to_dataframe()

                    for _, row in discovery_items(results.iterrows(), 'columns', total=len(results), label=lambda pair: ds + '.' + str(pair[1]['table_name']) + '.' + str(pair[1]['column_name'])):
                        table_name = row["table_name"]
                        column_name = row["column_name"]
                        data_type = row["data_type"]

                        key = (ds, table_name)
                        fqn = f"{ds}.{table_name}"
                        if key not in tables:
                            tables[key] = Table(
                                name=fqn, columns=[], pks=None, fks=None, metadata_json={"dataset": ds}
                            )
                        tables[key].columns.append(TableColumn(name=column_name, dtype=data_type))

                return list(tables.values())
        except IndexingCancelled:
            raise
        except Exception as e:
            self.mark_discovery_incomplete("bigquery catalog", e)
            print(f"Error retrieving tables: {e}")
            return []

    def get_schema(self, table_id: str) -> Table:
        """This method is now obsolete. Please use get_tables() instead."""
        raise NotImplementedError(
            "get_schema() is obsolete. Use get_tables() instead.")

    @discovery_progress
    def get_schemas(self, progress_callback=None):
        """Get schemas for all tables in the specified dataset."""
        return self.get_tables()

    def prompt_schema(self):
        schemas = self.get_schemas()
        return TableFormatter(schemas).table_str

    def test_connection(self):
        """Test connection to BigQuery and return status information."""
        try:
            with self.connect() as conn:
                datasets = list(conn.list_datasets())
                if datasets:
                    return {
                        "success": True,
                        "message": "Successfully connected to BigQuery"
                    }
                else:
                    return {
                        "success": True,
                        "message": "Successfully connected to BigQuery, but no datasets found"
                    }
        except Exception as e:
            # Keyless auth fails in ways a pasted key cannot (no identity on the
            # server, no permission to impersonate); say which and how to fix it.
            message = str(e)
            if self.use_application_default_credentials and not isinstance(e, GoogleDefaultCredentialsError):
                message = explain_refresh_error(e, self.target_service_account) or message
            return {
                "success": False,
                "message": message
            }

    @property
    def description(self):

        system_prompt = """
        You can call the execute_query method to run BigQuery compatible SQL queries.

        The below are examples for how to use the execute_query method. Note that the actual SQL will vary based on the schema.
        Notice only the SQL syntax and instructions on how to use the execute_query method, not the actual SQL queries.

        ```python
        df = client.execute_query("SELECT * FROM users")
        ```
        or:
        ```python
        df = client.execute_query("SELECT * FROM users WHERE age > 30")
        ```

        BigQuery specific syntax notes:
        - Don’t use reserved keywords as aliases (e.g., AT, ON, IN, ALL, GROUP, ORDER, JOIN, WHERE, SELECT).
        - No trailing commas in SELECT or CTEs.
        - Every JOIN must have an ON/USING clause.
        - All non-aggregated columns must be in GROUP BY.
        - Use QUALIFY for filtering window functions.
        - Always use partitions when available in context/metadata resources.
        """


        description = f"BigQuery project {self.project_id}; datasets: {self._datasets}\n\n"
        description += system_prompt
        return description
        if self._datasets:
            listed = ", ".join(self._datasets)
            return f"BigQuery project {self.project_id}; datasets: {listed}"
        return f"BigQuery project {self.project_id}; datasets: all"
