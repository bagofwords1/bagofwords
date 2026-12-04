from app.data_sources.clients.progress import discovery_progress, discovery_items, IndexingCancelled
from app.data_sources.clients.base import DataSourceClient

import re
import math
import pandas as pd
from contextlib import contextmanager
from typing import Generator, List, Optional
from urllib.parse import quote

from app.ai.prompt_formatters import Table, TableColumn
from app.ai.prompt_formatters import TableFormatter


class SparkQueryGuardError(RuntimeError):
    """Raised when a query is rejected by the pre-flight EXPLAIN gate.

    The message is intentionally actionable so the agent/LLM can self-correct
    (e.g. add a partition filter or narrow the scanned range).
    """


# IEC byte units as printed by Spark's Utils.bytesToString (binary, 1024-based).
_SIZE_UNITS = {"B": 1, "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3,
               "TiB": 1024 ** 4, "PiB": 1024 ** 5, "EiB": 1024 ** 6}
_SIZE_RE = re.compile(r"sizeInBytes=([\d.]+(?:E[+-]?\d+)?)\s*(B|KiB|MiB|GiB|TiB|PiB|EiB)")

# Spark uses Long.MaxValue (~8.0 EiB) as the default size when a relation has no
# stats. Treat anything at/above 1 EiB as "unknown" so the size gate fails open
# instead of rejecting every unstatted scan.
_UNKNOWN_SIZE_FLOOR = _SIZE_UNITS["EiB"]


def _clean_str(value) -> Optional[str]:
    """Normalize a catalog field to a non-empty string or None.

    The Spark Connect catalog API returns ``nan`` (a float) rather than None for
    absent descriptions/comments, which would fail Pydantic's ``str | None``.
    """
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    s = str(value).strip()
    return s if s and s.lower() != "nan" else None


def _parse_partition_specs(rows: List, part_cols: List[str]) -> dict:
    """Group SHOW PARTITIONS specs into per-column value lists.

    Each row's value looks like "dt=2026-06-01" or "year=2026/month=06/day=01".
    """
    per_col = {name: [] for name in part_cols}
    for r in rows:
        spec = r[0] if (hasattr(r, "__getitem__") and not isinstance(r, str)) else r
        for part in str(spec).split("/"):
            if "=" in part:
                k, v = part.split("=", 1)
                if k in per_col:
                    per_col[k].append(v)
    return per_col


def _partition_hint(profile: dict) -> str:
    """Compact, prompt-friendly summary of a partition column's value profile."""
    parts = []
    if "min" in profile and "max" in profile:
        parts.append(f"range {profile['min']}..{profile['max']}")
    sample = profile.get("sample") or []
    if sample:
        parts.append("e.g. " + ", ".join(str(s) for s in sample[:3]))
    if profile.get("count") is not None:
        parts.append(f"{profile['count']} partitions")
    return ("partition values: " + "; ".join(parts)) if parts else ""


def _parse_size_to_bytes(value: str, unit: str) -> int:
    return int(float(value) * _SIZE_UNITS[unit])


def _max_scan_bytes_from_plan(plan: str) -> Optional[int]:
    """Largest *known* sizeInBytes in an EXPLAIN COST plan, in bytes.

    Returns None when no usable estimate exists (all sizes are the unknown
    Long.MaxValue default), so callers can fail open on the size gate.
    """
    known = [
        b for v, u in _SIZE_RE.findall(plan)
        if (b := _parse_size_to_bytes(v, u)) < _UNKNOWN_SIZE_FLOOR
    ]
    return max(known) if known else None


def _has_unfiltered_partition_scan(plan: str) -> bool:
    """True if the plan scans a partitioned table with no partition predicate.

    Structural (not statistical): Spark emits `PartitionFilters: []` on a file
    scan only when the relation is partitioned but nothing pruned it. A scan
    with pushed predicates shows them inside the brackets.
    """
    return bool(re.search(r"PartitionFilters:\s*\[\s*\]", plan))


class SparkConnectClient(DataSourceClient):
    """Client for Spark Connect servers.

    Spark Connect lets us run queries against a remote Spark cluster using a
    thin, pure-Python gRPC client — no local JVM. BOW only sends the SQL string
    and receives the result; all scanning/joining/aggregation happens on the
    remote cluster. This is the resource-friendly alternative to running an
    in-process engine (e.g. DuckDB) on the BOW server itself.
    """

    # Inside a string literal '' is not a quote here and a backslash escapes
    # (assumes the default spark.sql.parser.escapedStringLiterals=false):
    # parameter values double the backslash and write a quote as \'
    # (app/ai/code_execution/query_params.py).
    sql_literal_style = "backslash"

    def __init__(
        self,
        host: str,
        port: int = 15002,
        token: Optional[str] = None,
        use_ssl: bool = False,
        catalog: Optional[str] = None,
        database: Optional[str] = None,
        require_partition_filter: bool = False,
        max_scan_bytes: Optional[int] = None,
        profile_partitions: bool = False,
        partition_profile_limit: int = 1000,
    ):
        self.host = host
        self.port = int(port) if port is not None else 15002
        self.token = token
        # config values may arrive as strings from JSON; coerce truthy strings
        self.use_ssl = use_ssl if isinstance(use_ssl, bool) else str(use_ssl).lower() in ("true", "1", "yes")
        self.catalog = catalog or None
        # Pre-flight EXPLAIN gate knobs
        self.require_partition_filter = (
            require_partition_filter if isinstance(require_partition_filter, bool)
            else str(require_partition_filter).lower() in ("true", "1", "yes")
        )
        self.max_scan_bytes = int(max_scan_bytes) if max_scan_bytes else None
        self.profile_partitions = (
            profile_partitions if isinstance(profile_partitions, bool)
            else str(profile_partitions).lower() in ("true", "1", "yes")
        )
        self.partition_profile_limit = int(partition_profile_limit or 1000)

        # Parse comma-separated databases (schemas) if provided
        self._databases: List[str] = []
        if isinstance(database, str) and database.strip():
            seen = set()
            for p in (s.strip() for s in database.split(",")):
                if p and p not in seen:
                    seen.add(p)
                    self._databases.append(p)

    @property
    def remote_url(self) -> str:
        """Build the sc:// connection string.

        Auth and transport options are appended as `;key=value` params after the
        path separator, per the Spark Connect connection-string spec.
        """
        from app.data_sources.clients._sa_url import clean_host, clean_port

        # `;` separates connection-string params, so it cannot be in the host.
        host = clean_host(self.host)
        if not host or ";" in host:
            raise ValueError("The host name contains characters that are not allowed.")
        url = f"sc://{host}:{clean_port(self.port)}/"
        params = []
        if self.use_ssl:
            params.append("use_ssl=true")
        if self.token:
            # token is opaque; quote to keep the connection string well-formed
            params.append(f"token={quote(str(self.token), safe='')}")
        if params:
            url += ";" + ";".join(params)
        return url

    @contextmanager
    def connect(self) -> Generator:
        """Yield a Spark Connect session, stopped when the block exits."""
        from pyspark.sql import SparkSession

        spark = None
        # Only connection setup is wrapped here; exceptions raised by the `with`
        # body (e.g. the pre-flight guard) must propagate untouched.
        try:
            builder = SparkSession.builder.remote(self.remote_url)
            # `create()` forces a fresh session (avoids reusing a cached global
            # session that may point at a different remote); fall back to
            # getOrCreate() on older clients that don't expose create().
            if hasattr(builder, "create"):
                spark = builder.create()
            else:
                spark = builder.getOrCreate()
            if self.catalog:
                try:
                    spark.catalog.setCurrentCatalog(self.catalog)
                except IndexingCancelled:
                    raise
                except Exception:
                    # Not all catalog providers support setCurrentCatalog; schema
                    # discovery still scopes by catalog where it can.
                    pass
        except IndexingCancelled:
            raise
        except Exception as e:
            raise RuntimeError(f"Error connecting to Spark Connect: {e}")
        try:
            yield spark
        finally:
            if spark is not None:
                try:
                    spark.stop()
                except IndexingCancelled:
                    raise
                except Exception:
                    pass

    def execute_query(self, sql: str) -> pd.DataFrame:
        """Execute SQL on the remote cluster and return the result as a DataFrame.

        Runs the pre-flight EXPLAIN gate (if enabled) in the *same* session so
        the planner's partition/file listing is cached and not paid twice.
        """
        try:
            with self.connect() as spark:
                self._run_guard(spark, sql)
                return spark.sql(sql).toPandas()
        except SparkQueryGuardError:
            raise
        except Exception as e:
            raise RuntimeError(f"Error executing SQL on Spark Connect: {e}")

    @property
    def _guard_enabled(self) -> bool:
        return bool(self.require_partition_filter or self.max_scan_bytes)

    def explain_cost(self, sql: str, spark=None, cost: bool = True) -> str:
        """Return the EXPLAIN plan text for a query (planning only, no scan).

        Uses a SQL `EXPLAIN` statement rather than DataFrame.explain() so the plan
        is returned as a string over Spark Connect (explain() prints to stdout).
        `cost=True` adds size statistics (needed only for a byte-size gate); the
        partition-filter check needs just the physical plan, so it uses plain
        `EXPLAIN`, which skips the stats work and is cheaper.
        """
        stmt = "EXPLAIN COST" if cost else "EXPLAIN"
        def _do(s):
            rows = s.sql(f"{stmt} {sql}").collect()
            return rows[0][0] if rows else ""
        if spark is not None:
            return _do(spark)
        with self.connect() as s:
            return _do(s)

    def _run_guard(self, spark, sql: str) -> None:
        """Reject the query before execution if it violates the configured gates.

        Fails open if EXPLAIN itself errors (e.g. non-explainable statement): we
        only block on a *positive* violation, never on an inability to estimate.
        """
        if not self._guard_enabled:
            return
        try:
            # COST stats only needed for the byte-size gate; partition-filter
            # check works off the plain (cheaper) physical plan.
            plan = self.explain_cost(sql, spark=spark, cost=bool(self.max_scan_bytes))
        except Exception:
            return  # can't explain -> don't block

        if self.require_partition_filter and _has_unfiltered_partition_scan(plan):
            raise SparkQueryGuardError(
                "Query rejected: it scans a partitioned table without filtering on a "
                "partition column, which would read all partitions. Add a predicate on "
                "the table's partition column(s) and retry."
            )

        if self.max_scan_bytes:
            est = _max_scan_bytes_from_plan(plan)
            if est is not None and est > self.max_scan_bytes:
                raise SparkQueryGuardError(
                    f"Query rejected: estimated scan size {est:,} bytes exceeds the "
                    f"configured limit of {self.max_scan_bytes:,} bytes. Narrow the query "
                    "(filter partitions, select fewer columns, or add a WHERE clause) and retry."
                )

    def _target_databases(self, spark) -> List[str]:
        """Resolve which databases to introspect."""
        if self._databases:
            return self._databases
        try:
            return [db.name for db in spark.catalog.listDatabases()]
        except IndexingCancelled:
            raise
        except Exception as discovery_error:
            # Fall back to the current database only
            self.mark_discovery_incomplete("spark_connect catalog", discovery_error)
            try:
                return [spark.catalog.currentDatabase()]
            except IndexingCancelled:
                raise
            except Exception:
                return []

    def get_tables(self) -> List[Table]:
        """Discover tables/columns via the Spark catalog API.

        Uses catalog.listTables/listColumns rather than information_schema since
        the latter is not available on all catalog providers (e.g. Hive).
        """
        tables: List[Table] = []
        with self.connect() as spark:
            for db in discovery_items(self._target_databases(spark), 'databases', label=str):
                try:
                    catalog_tables = spark.catalog.listTables(db)
                except IndexingCancelled:
                    raise
                except Exception as discovery_error:
                    self.mark_discovery_incomplete("spark_connect catalog", discovery_error)
                    continue
                for t in discovery_items(catalog_tables, 'tables', label=lambda table: table.name):
                    cols: List[TableColumn] = []
                    part_cols: List[str] = []
                    try:
                        for c in spark.catalog.listColumns(t.name, db):
                            meta = None
                            if getattr(c, "isPartition", False):
                                # Free metadata: which column is a partition key and
                                # its order in the partition spec.
                                meta = {"is_partition": True,
                                        "partition_index": len(part_cols)}
                                part_cols.append(c.name)
                            cols.append(TableColumn(
                                name=c.name,
                                dtype=_clean_str(getattr(c, "dataType", None)) or "unknown",
                                description=_clean_str(getattr(c, "description", None)),
                                metadata=meta,
                            ))
                    except IndexingCancelled:
                        raise
                    except Exception as discovery_error:
                        # Skip columns we can't introspect; keep the table listed
                        self.mark_discovery_incomplete("spark_connect catalog", discovery_error)
                        pass
                    fqn = f"{db}.{t.name}" if db else t.name
                    if self.profile_partitions and part_cols:
                        self._attach_partition_profiles(spark, fqn, part_cols, cols)
                    tables.append(Table(
                        name=fqn,
                        description=_clean_str(getattr(t, "description", None)),
                        columns=cols,
                        pks=[],
                        fks=[],
                        metadata_json={"schema": db, "catalog": self.catalog} if db else {},
                    ))
        return tables

    def _attach_partition_profiles(self, spark, fqn: str, part_cols: List[str],
                                   cols: List[TableColumn]) -> None:
        """Enrich partition columns with a bounded value summary from the metastore.

        Sourced from `SHOW PARTITIONS` (metastore metadata — no data scan). We
        read at most `partition_profile_limit` (+1) specs: if the table has more,
        it stays flagged as partitioned but is not value-profiled (avoids heavy
        enumeration on high-cardinality tables). min/max are only reported when
        the full set was read, since SHOW PARTITIONS order is not guaranteed.
        Fails soft — profiling must never break schema discovery.
        """
        limit = self.partition_profile_limit
        try:
            rows = spark.sql(f"SHOW PARTITIONS {fqn}").limit(limit + 1).collect()
        except IndexingCancelled:
            raise
        except Exception:
            return  # not partitioned in metastore, or no permission — skip
        truncated = len(rows) > limit
        per_col = _parse_partition_specs(rows[:limit], part_cols)

        profiles = {}
        for name, vals in per_col.items():
            if not vals:
                continue
            distinct = sorted(set(vals))
            prof = {
                "count": (f">={limit}" if truncated else len(distinct)),
                "sample": distinct[:5],
            }
            if not truncated:
                prof["min"], prof["max"] = distinct[0], distinct[-1]
            profiles[name] = prof

        for col in cols:
            if not (isinstance(col.metadata, dict) and col.metadata.get("is_partition")):
                continue
            prof = profiles.get(col.name)
            if not prof:
                continue
            col.metadata["partition_values"] = prof
            hint = _partition_hint(prof)
            if hint:
                col.description = f"{col.description} | {hint}" if col.description else hint

    def get_schema(self, table_name: str) -> Table:
        """Deprecated — use get_tables() / get_schemas() instead."""
        raise NotImplementedError("get_schema() is deprecated. Use get_tables() instead.")

    @discovery_progress
    def get_schemas(self, progress_callback=None) -> List[Table]:
        return self.get_tables()

    def prompt_schema(self) -> str:
        return TableFormatter(self.get_schemas()).table_str

    def test_connection(self) -> dict:
        try:
            with self.connect() as spark:
                spark.sql("SELECT 1").collect()
            return {"success": True, "message": "Successfully connected to Spark Connect"}
        except Exception as e:
            return {"success": False, "message": str(e)}

    @property
    def description(self) -> str:
        catalog_info = self.catalog or "default catalog"
        db_info = ", ".join(self._databases) if self._databases else "all databases"
        return f"""Spark Connect cluster
Host: {self.host}:{self.port}
Catalog: {catalog_info}
Databases: {db_info}

You can execute SQL queries using the execute_query method. Queries run on the
remote Spark cluster (Spark SQL syntax):
```python
df = client.execute_query("SELECT * FROM database.table_name LIMIT 10")
```
or:
```python
df = client.execute_query("SELECT product, SUM(amount) AS total FROM sales GROUP BY product")
```

Tables are addressed as `database.table` (or `catalog.database.table`).
"""
