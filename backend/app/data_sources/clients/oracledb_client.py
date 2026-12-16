from app.data_sources.clients.progress import discovery_progress, discovery_items, discovery_phase, IndexingCancelled
from app.data_sources.clients.base import DataSourceClient

import logging
import os
import re
import ssl

import oracledb
import pandas as pd
import sqlalchemy

from app.data_sources.engine_pool import get_engine
from app.data_sources.query_cancellation import track
from sqlalchemy import text
from app.data_sources.clients._exact_sql import read_sql_exact
from contextlib import contextmanager
from typing import Generator, List, Optional
from app.ai.prompt_formatters import Table, TableColumn
from app.ai.prompt_formatters import TableFormatter
from app.data_sources.fk_reflection import attach_foreign_keys
from app.data_sources.routines import build_routine_tables, oracle_variants, with_routines
from functools import cached_property
from app.data_sources.clients._sa_url import (
    build_url, clean_port, connect_with_legacy_decoding, effective_url, render,
)


logger = logging.getLogger(__name__)


# A service name may carry CONNECT_DATA options the form has no field for,
# written the way they continue the descriptor: orcl)(SERVER=DEDICATED or
# orcl)(INSTANCE_NAME=orcl1. Only these session-routing options are accepted.
_SERVICE_NAME_WITH_OPTIONS = re.compile(
    r"[\w.$#-]+(\)\((SERVER|INSTANCE_NAME|UR|POOL_CONNECTION_CLASS|POOL_PURITY)=[\w.$#-]+)+", re.I
)


def _descriptor_value(value, label: str) -> str:
    """A value that is safe inside an Oracle connect descriptor.

    The driver assembles ``(DESCRIPTION=(ADDRESS=...)(CONNECT_DATA=...))`` from
    the host and service name, so neither may carry descriptor syntax.
    """
    value = "" if value is None else str(value).strip()
    if label == "service name" and _SERVICE_NAME_WITH_OPTIONS.fullmatch(value):
        return value
    if any(c in value for c in "()=\"\'") or any(ord(c) < 32 for c in value):
        raise ValueError(f"The {label} contains characters that are not allowed.")
    return value


def init_thick_mode_if_available() -> bool:
    """Load Oracle Client libraries (thick mode) when they are installed.

    Called once at application startup, before any Oracle connection exists —
    the mode is process-wide and cannot change after the first connection.
    Thin mode (the pure-Python default) cannot talk to Oracle servers older
    than 12.1, to accounts with only a 10G password verifier (DPY-3015), or
    through Native Network Encryption (DPY-4011 "connection reset by peer").
    Thick mode supports all of those plus everything thin mode does, so it is
    preferred whenever the Instant Client libraries are present (bundled in
    the Docker image). Hosts without the libraries keep thin mode unchanged.

    Returns True when thick mode was enabled, False when staying thin.

    Set ORACLE_THICK_MODE=0 to stay in thin mode even when the libraries are
    installed — needed e.g. for TCPS with "Verify SSL" disabled, which only
    thin mode supports (thick mode's TLS trust comes from an Oracle wallet).
    """
    if os.getenv("ORACLE_THICK_MODE", "").strip().lower() in ("0", "false", "off", "thin", "no"):
        return False
    try:
        oracledb.init_oracle_client()
        return True
    except Exception:
        return False


from app.data_sources.clients._protected_sql import ProtectedSql


class OracledbClient(ProtectedSql, DataSourceClient):
    policy_dialect = "oracle"

    # Oracle: '' only (sqlglot oracle).
    sql_literal_style = "standard"

    # Rendered into codegen prompts (<connection_clients>) so generated queries
    # express time windows with the engine's own relative date functions instead
    # of literal dates that go stale when saved code is re-executed.
    relative_date_hint = "Relative dates (Oracle): TRUNC(SYSDATE), TRUNC(SYSDATE) - 7, TRUNC(SYSDATE, 'MM') for month start; SYSDATE is the DB server's clock."

    def __init__(self, host, port, service_name, user, password, schema: Optional[str] = None,
                 use_tcps: bool = False, verify_ssl: bool = True, index_routines: bool = False):
        self.host = host
        self.port = port
        self.service_name = service_name
        self.user = user
        self.password = password
        self.use_tcps = use_tcps
        self.verify_ssl = verify_ssl
        # Opt-in routine indexing (see app.data_sources.routines).
        self.index_routines = bool(index_routines)
        # Optional schema or comma-separated list of schemas
        self.schema = schema
        self._schemas = []
        if isinstance(self.schema, str) and self.schema.strip():
            parts = [s.strip() for s in self.schema.split(",") if s.strip()]
            seen = set()
            for p in parts:
                up = p.upper()
                if up not in seen:
                    seen.add(up)
                    self._schemas.append(up)

    @cached_property
    def _sa_url(self):
        return build_url(
            "oracle+oracledb",
            username=self.user,
            password=self.password,
            host=_descriptor_value(self.host, "host"),
            port=self.port,
            query={"service_name": _descriptor_value(self.service_name, "service name")},
        )

    @property
    def oracle_uri(self):
        """Identity string (pool key, dialect detection) of the URL the
        engine is built from."""
        return render(effective_url(self._sa_url))

    def _connect_args(self) -> dict:
        """Extra DBAPI connect arguments for TCPS (TLS) connections.

        The SQLAlchemy dialect builds a plain-TCP connect descriptor from the
        URI, so for TCPS we override the dsn with an explicit descriptor —
        connect_args take precedence over dialect-generated parameters.
        Skipping certificate verification is only possible in thin mode
        (ssl_context is a thin-only parameter; thick mode trusts wallets).
        """
        if not self.use_tcps:
            return {}
        args = {
            "dsn": (
                f"(DESCRIPTION=(ADDRESS=(PROTOCOL=TCPS)(HOST={_descriptor_value(self.host, 'host')})"
                f"(PORT={clean_port(self.port)}))"
                f"(CONNECT_DATA=(SERVICE_NAME={_descriptor_value(self.service_name, 'service name')})))"
            )
        }
        if not self.verify_ssl:
            args["ssl_server_dn_match"] = False
            if oracledb.is_thin_mode():
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                args["ssl_context"] = ctx
        return args

    @contextmanager
    def _policy_session(self) -> Generator[sqlalchemy.engine.base.Connection, None, None]:
        """Yield a connection to an Oracle database."""
        conn = None
        try:
            conn = connect_with_legacy_decoding(
                self._sa_url,
                lambda url: get_engine(url, connect_args=self._connect_args()).connect(),
            )
            # Set current schema if provided (Oracle has no search_path; use first schema)
            if self._schemas:
                current_schema = self._schemas[0]
                try:
                    conn.execute(text(f'ALTER SESSION SET CURRENT_SCHEMA = {current_schema}'))
                except IndexingCancelled:
                    raise
                except Exception:
                    pass
        except IndexingCancelled:
            raise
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
            conn.close()
        # NB: no engine.dispose() — the engine is pooled and shared
        # (engine_pool). conn.close() above returns the connection.

    def execute_query(self, sql: str) -> pd.DataFrame:
        """Execute SQL statement and return the result as a DataFrame."""
        self.refuse_catalog_reader()
        if self.company_filtered:
            return self.execute_company_query(sql, *self._company_reader)
        try:
            with self.connect() as conn:
                df = read_sql_exact(sql, conn)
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

    def _owner_filter(self, column: str = "owner") -> tuple[str, dict]:
        """WHERE fragment + bind params restricting a dictionary view to the
        configured schemas, or to the login user's own schema when none is set."""
        params: dict = {}
        if self._schemas:
            keys = []
            for idx, sch in enumerate(self._schemas):
                key = f"o{idx}"
                params[key] = sch
                keys.append(f":{key}")
            return f"{column} IN ({', '.join(keys)})", params
        params["owner"] = self.user.upper()
        return f"{column} = :owner", params

    def count_tables(self) -> int:
        """Cheap table + view count for the connection test.

        The test only needs len(get_schemas()), and on pre-12c servers the
        column introspection behind get_schemas() can take minutes. ALL_TABLES
        and ALL_VIEWS are one row per object and answer in about a second even
        on a large dictionary; together they cover the same objects whose
        columns ALL_TAB_COLUMNS reports, so the count matches what indexing
        will find.
        """
        where_sql, params = self._owner_filter()
        with self.connect() as conn:
            sql = text(
                f"SELECT (SELECT COUNT(*) FROM all_tables WHERE {where_sql})"
                f" + (SELECT COUNT(*) FROM all_views WHERE {where_sql}) FROM dual"
            )
            return int(conn.execute(sql, params).scalar() or 0)

    def _get_tables_enriched(self) -> List[Table]:
        """Get tables with column/table comments. May fail on some Oracle configurations.

        Columns and the comment views (tables, columns, materialized views) are read in separate
        owner-filtered statements and merged here instead of one three-way
        LEFT JOIN. The ALL_* dictionary views each carry a per-row privilege
        check, and on Oracle 10g/11g the optimizer cannot push the owner filter
        through the join: a single join over 137k columns ran for more than
        two minutes on a 10.2 warehouse where the same three views, scanned
        one at a time, each answer in a second or two. Comment keys are unique
        per column / per table, so a dict lookup yields exactly the rows the
        LEFT JOIN did.
        """
        discovery_phase('reading_columns')
        with self.connect() as conn:
            where_sql, params = self._owner_filter()

            col_comments: dict[tuple, str] = {}
            for owner, table_name, column_name, comment in conn.execute(text(f"""
                SELECT owner, table_name, column_name, comments
                FROM all_col_comments
                WHERE {where_sql} AND comments IS NOT NULL
            """), params).fetchall():
                col_comments[(owner, table_name, column_name)] = comment

            tbl_comments: dict[tuple, str] = {}
            for owner, table_name, comment in conn.execute(text(f"""
                SELECT owner, table_name, comments
                FROM all_tab_comments
                WHERE {where_sql} AND comments IS NOT NULL
            """), params).fetchall():
                tbl_comments[(owner, table_name)] = comment

            # A materialized view's own comment (COMMENT ON MATERIALIZED VIEW)
            # lives in ALL_MVIEW_COMMENTS, not ALL_TAB_COMMENTS. Its columns
            # reach ALL_TAB_COLUMNS through the container table, which shares
            # the view's owner and name, so the same key finds it. Best-effort:
            # a failure here must not drop to _get_tables_basic and cost every
            # table its comments.
            try:
                for owner, mview_name, comment in conn.execute(text(f"""
                    SELECT owner, mview_name, comments
                    FROM all_mview_comments
                    WHERE {where_sql} AND comments IS NOT NULL
                """), params).fetchall():
                    tbl_comments[(owner, mview_name)] = comment
            except IndexingCancelled:
                raise
            except Exception as e:
                logger.warning("oracledb: materialized view comments not read: %s", e)

            result = conn.execute(text(f"""
                SELECT owner, table_name, column_name, data_type
                FROM all_tab_columns
                WHERE {where_sql}
                ORDER BY owner, table_name, column_id
            """), params).fetchall()

            tables = {}
            for row in discovery_items(result, 'columns', label=lambda row: '.'.join(str(v) for v in row[:3])):
                owner, table_name, column_name, data_type = row
                key = (owner, table_name)
                fqn = f"{owner}.{table_name}"
                if key not in tables:
                    tbl_comment = tbl_comments.get(key)
                    tables[key] = Table(
                        name=fqn,
                        description=tbl_comment if tbl_comment else None,
                        columns=[],
                        pks=[],
                        fks=[],
                        metadata_json={"schema": owner}
                    )
                col_comment = col_comments.get((owner, table_name, column_name))
                tables[key].columns.append(TableColumn(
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
                params = {}
                where_clauses = []
                if self._schemas:
                    in_keys = []
                    for idx, sch in enumerate(self._schemas):
                        key = f"o{idx}"
                        params[key] = sch
                        in_keys.append(f":{key}")
                    where_clauses.append(f"owner IN ({', '.join(in_keys)})")
                else:
                    params["owner"] = self.user.upper()
                    where_clauses.append("owner = :owner")

                where_sql = " WHERE " + " AND ".join(where_clauses)
                sql = text(f"""
                    SELECT owner, table_name, column_name, data_type
                    FROM all_tab_columns
                    {where_sql}
                    ORDER BY owner, table_name, column_id
                """)
                result = conn.execute(sql, params).fetchall()

                tables = {}
                for row in discovery_items(result, 'columns', label=lambda row: '.'.join(str(v) for v in row[:3])):
                    owner, table_name, column_name, data_type = row
                    key = (owner, table_name)
                    fqn = f"{owner}.{table_name}"
                    if key not in tables:
                        tables[key] = Table(
                            name=fqn, columns=[], pks=[], fks=[], metadata_json={"schema": owner}
                        )
                    tables[key].columns.append(TableColumn(name=column_name, dtype=data_type))
                self._attach_foreign_keys(conn, tables)
            return list(tables.values())
        except IndexingCancelled:
            raise
        except Exception as e:
            self.mark_discovery_incomplete("oracledb catalog", e)
            print(f"Error retrieving tables: {e}")
            return []

    def get_schema(self, table_id: str) -> Table:
        """This method is now obsolete. Please use get_tables() instead."""
        raise NotImplementedError(
            "get_schema() is obsolete. Use get_tables() instead.")

    def _attach_foreign_keys(self, conn, tables) -> None:
        """Populate `fks` on the tables just collected.

        `name_fn` mirrors the `f"{owner}.{table_name}"` this client uses for
        `Table.name` — the two must agree or downstream resolution, which is an
        exact string match, drops every edge without complaining.
        """
        attach_foreign_keys(
            conn,
            tables,
            self._schemas or None,
            lambda schema, table: f"{schema}.{table}",
        )

    @discovery_progress
    def get_schemas(self, progress_callback=None):
        """Tables and views, then stored procedures, functions and packages
        (see app.data_sources.routines)."""
        tables = self.get_tables()
        return with_routines(tables, lambda: self.get_routines(t.name for t in tables), source="oracledb",
                             client=self, enabled=self.index_routines)

    def get_routines(self, table_names=()) -> List[Table]:
        """Procedures, functions and packages as schema entries, named like
        tables (OWNER.NAME) and scoped to the same owners."""
        where_sql, params = self._owner_filter()
        with self.connect() as conn:
            variants = oracle_variants(conn, where_sql, params, login_user=(self.user or "").upper())
        return build_routine_tables(variants, table_names, lambda schema, name: f"{schema}.{name}")

    def prompt_schema(self):
        schemas = self.get_schemas()
        return TableFormatter(schemas).table_str

    def test_connection(self):
        """Test connection to Oracle and return status information."""
        try:
            with self.connect() as conn:
                conn.execute(text("SELECT 1 FROM DUAL"))
                return {
                    "success": True,
                    "message": "Successfully connected to Oracle"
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
        df = client.execute_query("SELECT * FROM USERS")
        ```
        or:
        ```python
        df = client.execute_query("SELECT * FROM HR.EMPLOYEES WHERE SALARY > 100000")
        ```

        Character set mismatch (ORA-12704):
        Oracle raises "ORA-12704: character set mismatch" when a single expression
        combines text values of different character sets — a national-charset column
        (NVARCHAR2 / NCHAR / NCLOB) mixed with a database-charset value (VARCHAR2 /
        CHAR / CLOB / a plain 'literal'). Watch the column types in the schema: a
        column typed NVARCHAR2 or NCHAR is national charset.
        This happens most often in:
          - UNION / UNION ALL where one branch's text column is NVARCHAR2 and the
            matching column in another branch is VARCHAR2 (or a plain string literal).
          - CASE / DECODE / COALESCE / NVL whose branches mix NVARCHAR2 and VARCHAR2.
          - String concatenation (||) or comparison across the two charsets.
        To avoid it, normalize every text branch to ONE charset. The simplest, most
        reliable fix is to wrap each text column and literal in TO_CHAR(...) so all
        branches share the database charset:
          - TO_CHAR(nvarchar2_col)  -- national -> database charset
          - Use TO_CHAR('literal') or just a plain 'literal' consistently.
        Example (fixes a UNION across a VARCHAR2 and an NVARCHAR2 column):
          SELECT TO_CHAR(status) AS status FROM DWH.WF_PROC_INSTS
          UNION ALL
          SELECT TO_CHAR(state)  AS status FROM DWH.WF_MANUAL_WORKITEMS
        Alternatively bring everything to the national charset with TO_NCHAR(...),
        but pick one direction and apply it to every branch — do not leave a raw
        NVARCHAR2 column next to a VARCHAR2 one.
        """
        description = f"Oracle database service '{self.service_name}' at {self.host}:{self.port}\n\n"
        description += system_prompt
        return description
