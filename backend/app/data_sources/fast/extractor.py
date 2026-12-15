"""Bounded, streaming extraction of a custom table into an encrypted artifact.

A custom table is the one place in the product where a deliberately huge scan
can happen — an admin can write `SELECT * FROM orders` against a 2-billion-row
table. Three independent layers stop that taking the process down:

1. **Refuse before running.** `EXPLAIN` gives an estimated row count and row
   width without executing. Checked at save time and before every refresh.
2. **Never materialize.** Rows stream from a server-side cursor in batches and
   are appended straight into the DuckDB artifact. Peak memory is O(batch),
   independent of result size.
3. **Hard caps with graceful abort.** Row / byte / wall-clock ceilings. On
   breach the partial artifact is discarded and the previous one keeps serving.

This is a NEW extraction path, deliberately not a change to
`DataSourceClient.execute_query` — that returns a full DataFrame by contract and
every existing caller depends on it.
"""

import os
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Optional

from app.data_sources.fast import artifacts, sql_dialect
from app.data_sources.fast import limits as fast_limits

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # names used only in annotations
    from app.data_sources.fast.sources import ExtractionSource

logger = logging.getLogger(__name__)

# Defaults, conservative enough that a careless SELECT * is refused rather
# than absorbed. An organization overrides rows, bytes and scan bytes in its
# settings, inside the ranges in fast/limits.py; every caller that extracts
# passes the organization's values rather than relying on these.
DEFAULT_MAX_ROWS = fast_limits.DEFAULTS.max_rows           # 5,000,000
DEFAULT_MAX_BYTES = fast_limits.DEFAULTS.max_bytes         # 2 GiB estimated source bytes
# 30 min per refresh (each window of a chunked load). BOW_CUSTOM_TABLE_MAX_SECONDS
# overrides it, for deployments with slower sources and for tests.
try:
    DEFAULT_MAX_SECONDS = max(1, int(os.environ.get("BOW_CUSTOM_TABLE_MAX_SECONDS", "1800")))
except ValueError:
    DEFAULT_MAX_SECONDS = 1800
# Bytes the SOURCE may read per refresh, where it can tell us in advance
# (Snowflake, BigQuery). Deliberately much larger than the artifact ceiling: a
# rollup that scans 50 GB to produce 5,000 rows is the best possible custom
# query, not one to refuse. This exists to catch the refresh that quietly costs
# real money every hour.
DEFAULT_MAX_SCAN_BYTES = fast_limits.DEFAULTS.max_scan_bytes   # 100 GiB
BATCH_ROWS = 50_000

# The preview shown in the authoring modal is always bounded, no matter what the
# admin typed. Never run their raw SQL unbounded from a UI action.
PREVIEW_ROW_LIMIT = 100


class ExtractionRefused(Exception):
    """Raised before execution when the estimated result exceeds a budget."""


class ExtractionAborted(Exception):
    """Raised mid-flight when a hard cap is breached."""


class PublishCheckFailed(ExtractionAborted):
    """The new artifact was built but must not replace the one being served."""


@dataclass
class Estimate:
    """What a source can tell us about a query before it runs.

    Two different quantities live here and they must not be confused:

    * ``rows`` / ``width_bytes`` / ``total_bytes`` describe the RESULT — how
      big the artifact will be. Postgres and MySQL report this (planner row
      counts and widths), and it is what the row/byte caps guard.
    * ``scan_bytes`` describes the COST — how much data the source must read
      to answer. Snowflake reports it as ``bytesAssigned`` and BigQuery as
      ``total_bytes_processed``; it is what those warehouses bill for.

    They diverge hardest on exactly the queries most worth caching: an
    aggregate over a billion rows scans gigabytes and returns twelve rows.
    Treating scan bytes as result size would refuse that query, which would be
    precisely backwards — a cheap artifact standing in for an expensive scan
    is the whole point.
    """

    rows: Optional[int] = None
    width_bytes: Optional[int] = None
    total_bytes: Optional[int] = None
    # Bytes the SOURCE reads to answer, when it will tell us. Not the result
    # size; see above.
    scan_bytes: Optional[int] = None
    supported: bool = True
    note: str = ""
    # A ceiling the SOURCE itself imposes on what can be materialized at all,
    # where it has one. Distinct from the budget caps below, which are our
    # policy and are tunable: this one is physics. PostHog's query API returns
    # at most 50,000 rows per request and refuses OFFSET, so a result above
    # that is extractable only if it can be windowed — and when it cannot, the
    # admin should hear so while saving rather than on the first refresh.
    source_max_rows: Optional[int] = None
    source_max_rows_note: str = ""


@dataclass
class ExtractResult:
    """What one finished artifact holds and how it got there."""

    artifact_path: str = ""
    artifact_key: str = ""
    artifact_bytes: int = 0
    row_count: int = 0
    columns: list = field(default_factory=list)
    # What the run moved: rows the source returned, and what that did to the
    # table (an increment can insert, update and delete in one run).
    rows_read: int = 0
    rows_inserted: int = 0
    rows_updated: int = 0
    rows_deleted: int = 0
    # Incremental tables: the highest cursor value now held, and how many rows
    # have none.
    max_cursor: Any = None
    null_cursor_rows: int = 0
    collapsed_duplicates: int = 0
    schema_fingerprint: str = ""
    notes: list = field(default_factory=list)
    elapsed_ms: int = 0
    # The text the source was sent: `sql` as the read-only guard returned it.
    checked_sql: str = ""


def checked_source(client, sql: str) -> tuple[Optional["ExtractionSource"], str]:
    """(the extraction source for `client` or None if it cannot be
    materialized, the text to send it).

    Every path that runs a custom-table definition (estimate, preview, refresh)
    resolves its source here, so this is where the definition is held to a
    single read-only statement. The text to send is what the guard returned
    (on Postgres its canonical form, which differs from `sql`): only that text
    was checked, so callers send it and never `sql` itself. A connector the
    query checks neither check nor exempt (`client_profiles.classify`) is
    refused: `ensure_read_only` returns its text unchecked. (Objects that
    are not connectors are left as they are, as in the code wrapper.)
    """
    from app.ai.code_execution.client_profiles import classify
    from app.ai.code_execution.sql_guard import ReadOnlyViolation, ensure_read_only
    from app.data_sources.clients.discovery import DiscoveryClient
    from app.data_sources.fast.sources import source_for

    if isinstance(client, DiscoveryClient) and classify(client) == "unknown":
        raise ReadOnlyViolation(
            "This connection's queries are not checked by the query checks, so custom tables cannot run on it."
        )
    checked = ensure_read_only(client, sql)
    return source_for(client), checked


def estimate(client, sql: str) -> Estimate:
    """What `sql` will cost / return, WITHOUT executing it.

    Delegated to the source, because no two answer the same question: Postgres
    and MySQL report result size from the planner, Snowflake and BigQuery report
    scan cost (BigQuery exactly, for free, via a dry run), and SQLite reports
    nothing at all.

    A failure here is not fatal — it downgrades to `supported=False` and the
    caller falls back to the hard caps. But it downgrades *silently*, so the
    note records what was tried and why it gave up.
    """
    src, checked = checked_source(client, sql)
    if src is None:
        return Estimate(supported=False, note="this connection cannot be materialized")
    try:
        return src.estimate(checked)
    except Exception as e:      # a source must not break the save path
        return Estimate(supported=False, note=f"estimate failed: {e}")


def check_budget(
    est: Estimate,
    max_rows: int = DEFAULT_MAX_ROWS,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_scan_bytes: int = DEFAULT_MAX_SCAN_BYTES,
) -> None:
    """Raise ExtractionRefused when an estimate blows a budget.

    Three separate ceilings, because they fail in different ways: too many
    rows or too many result bytes means the artifact will not fit, while too
    many scanned bytes means the refresh is expensive to run — on a
    consumption-priced warehouse, expensive in money, every time it repeats.
    """
    if not est.supported:
        return
    if est.rows and est.source_max_rows and est.rows > est.source_max_rows:
        # Not a budget — the source cannot hand over this result at all. Its
        # own message is used, because only the source knows the way around it.
        raise ExtractionRefused(
            est.source_max_rows_note
            or f"This source returns at most {est.source_max_rows:,} rows per query, "
               f"and this one returns {est.rows:,}."
        )
    if est.scan_bytes and est.scan_bytes > max_scan_bytes:
        raise ExtractionRefused(
            f"This query would scan {est.scan_bytes / (1024**3):.1f} GB at the source "
            f"on every refresh, over the {max_scan_bytes / (1024**3):.1f} GB limit. "
            f"Narrow it with a WHERE clause, select fewer columns, or refresh less often."
        )
    if est.rows and est.rows > max_rows:
        raise ExtractionRefused(
            f"Estimated {est.rows:,} rows exceeds the {max_rows:,}-row limit for a "
            f"custom table. Narrow the query with a WHERE clause or fewer columns."
        )
    if est.total_bytes and est.total_bytes > max_bytes:
        raise ExtractionRefused(
            f"Estimated {est.total_bytes / (1024**3):.1f} GB exceeds the "
            f"{max_bytes / (1024**3):.1f} GB limit for a custom table. "
            f"Narrow the query with a WHERE clause or fewer columns."
        )


def preview(client, sql: str, limit: int = PREVIEW_ROW_LIMIT) -> tuple[list, list]:
    """Run `sql` and return at most `limit` rows. Returns (columns, rows).

    **The admin's SQL is executed exactly as written.** The obvious
    implementation — wrap it in `SELECT * FROM (…) LIMIT n` — is wrong in ways
    that are invisible until someone trusts the preview:

      * MySQL and MariaDB are free to discard a derived table's `ORDER BY`.
        A preview of `… ORDER BY amount DESC` showed the three *cheapest*
        orders, not the three most expensive. Verified against MariaDB 10.11.
      * SQL Server rejects `ORDER BY` inside a derived table outright.
      * A query selecting two columns of the same name (`a.id, b.id`) is legal
        on its own and a duplicate-column error once wrapped.

    So the bound is applied to the *fetch* instead, which no dialect can
    reinterpret, and the source stops the query once it has enough.
    """
    src, checked = checked_source(client, sql)
    if src is None:
        # No extraction source: the client's execute_query returns a whole
        # DataFrame by contract, so the only bound available is in the SQL.
        # Weaker and subject to the caveats above, but these client types are
        # not accelerable today (see ACCELERABLE_TYPES).
        bounded, _ = sql_dialect.bounded_sql(checked, limit, "")
        df = client.execute_query(bounded)
        cols = [{"name": c, "dtype": str(df[c].dtype)} for c in df.columns]
        return cols, df.head(limit).astype(object).where(df.notna(), None).values.tolist()
    return src.preview(checked, limit)


def extract_to_artifact(
    client,
    sql: str,
    relation_name: str,
    connection_id: str,
    *,
    max_rows: int = DEFAULT_MAX_ROWS,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_seconds: int = DEFAULT_MAX_SECONDS,
    should_abort: Callable[[], bool] | None = None,
    run_id: str | None = None,
    config=None,
    previous_rows: int | None = None,
    on_rows: Callable[[int], None] | None = None,
) -> ExtractResult:
    """Stream `sql` into a fresh encrypted DuckDB artifact — a full load.

    Writes to a `.tmp` sibling and atomically renames on success, so a crashed
    or aborted refresh can never leave a half-written artifact in place. The
    caller keeps serving the previous artifact until the swap lands.

    ``should_abort`` is polled between batches; when it returns True the
    extraction stops at the next batch boundary with ``ExtractionAborted``
    (closing the source generator, which cancels the still-running job on
    sources that bill for it). A caller whose request was cancelled uses this
    to stop the source within one batch instead of waiting out the full scan.
    """
    from app.data_sources.fast import incremental, loader

    started = time.monotonic()
    src, checked = checked_source(client, sql)
    if src is None:
        src = _FallbackSource(client, max_rows)
    run_id = run_id or loader.new_run_id()
    config = config or incremental.RefreshConfig()
    part_path, key = loader.new_part(connection_id)
    limits = loader.Limits(max_rows=max_rows, max_bytes=max_bytes,
                           deadline=started + max_seconds, should_abort=should_abort,
                           max_seconds=max_seconds, on_rows=on_rows)
    try:
        read = loader.load_window(src, checked, part_path, key, relation_name, run_id, limits,
                                  batch_rows=BATCH_ROWS)
        outcome = loader.finalize(part_path, key, relation_name, config,
                                  previous_rows=previous_rows, run_id=run_id)
    except BaseException:
        loader.discard_part(part_path)
        raise
    outcome.rows_read = read
    outcome.rows_inserted = outcome.row_count
    outcome.elapsed_ms = int((time.monotonic() - started) * 1000)
    outcome.checked_sql = checked
    return outcome


class _FallbackSource:
    """A client we cannot stream: one bounded `execute_query`.

    Bounded by an injected row limit so it still cannot pull an unbounded
    result into memory. Unreachable for the dialects in ACCELERABLE_TYPES, all
    of which stream.
    """

    def __init__(self, client, max_rows: int):
        self.client = client
        self.max_rows = max_rows

    def stream_batches(self, sql: str, batch_rows: int):
        import pyarrow as pa

        bounded, _ = sql_dialect.bounded_sql(sql, self.max_rows, "")
        df = self.client.execute_query(bounded)
        yield pa.Table.from_pandas(df, preserve_index=False)
