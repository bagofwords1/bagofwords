import hashlib
import json
import logging
import os
import re
import threading
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from time import monotonic

import duckdb

from app.data_sources.clients._connect_timeout import CONNECT_TIMEOUT_SECONDS
from app.data_sources.clients.postgresql_multi_catalog import TENANT_COLUMN

DEFAULT_STATEMENT_TIMEOUT_MS = 300_000
DEFAULT_MEMORY_LIMIT = "2GB"
DEFAULT_THREADS = 4
DEFAULT_PG_CONNECTION_LIMIT = 4
DEFAULT_PG_IDLE_TIMEOUT_MS = 30_000
DEGRADED_ENGINE_TTL_SECONDS = 30
# However busy a healthy engine is, it is rebuilt at least this often, so
# drift nobody detected (a grant change, a new column) is picked up.
MAX_ENGINE_LIFETIME_SECONDS = 3600
# At most this many engines are cached per worker process (each holds up to
# DEFAULT_MEMORY_LIMIT and DEFAULT_THREADS); the least recently used is dropped
# first. Overridable with BOW_POSTGRES_MULTI_MAX_ENGINES.
MAX_CACHED_ENGINES_ENV = "BOW_POSTGRES_MULTI_MAX_ENGINES"
DEFAULT_MAX_CACHED_ENGINES = 4
EXTENSION_DIR_ENV = "BOW_DUCKDB_EXTENSION_DIR"

_SECRET_NAME = "bow_tenant_server"

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PgConn:
    host: str
    port: int
    user: str
    password: str = field(repr=False)
    sslmode: str


class TenantEngine:
    def __init__(self, con: duckdb.DuckDBPyConnection, aliases: dict[str, str], failed_tenants: list[dict]):
        self._con = con
        self._aliases = aliases
        self._failed = {f["name"] for f in failed_tenants}
        self.failed_tenants = failed_tenants
        self.missing_views: list[str] = []
        self.left_out: list[dict] = []
        self._settled: dict[str, tuple[str, ...]] = {}
        self._reading: dict[str, tuple[str, ...]] = {}
        self._created: set[str] = set()
        self._expected: dict[str, dict[str, str]] = {}
        self._lock = threading.Lock()
        self.cache_key = None
        self.built_at = monotonic()

    @property
    def attached(self) -> bool:
        return bool(self._aliases)

    @property
    def attached_tenants(self) -> frozenset[str]:
        return frozenset(self._aliases)

    @property
    def degraded(self) -> bool:
        return bool(self.failed_tenants or self.missing_views or self.left_out)

    def cursor(self) -> duckdb.DuckDBPyConnection:
        return self._con.cursor()

    def close(self) -> None:
        self._con.close()

    def vanished_tables(self, view_names: list[str]) -> list[tuple[str, str]]:
        """(view, tenant) pairs whose table no longer exists in that tenant."""
        return [(view, tenant) for view, tenant, kind in self._probe_members(view_names) if kind == "gone"]

    def revoked_tables(self, view_names: list[str]) -> list[tuple[str, str]]:
        """(view, tenant) pairs whose table still exists in that tenant but
        that this login can no longer SELECT from."""
        return [(view, tenant) for view, tenant, kind in self._probe_members(view_names) if kind == "denied"]

    def _probe_members(self, view_names: list[str]) -> list[tuple[str, str, str]]:
        relations: dict[str, list[tuple[str, str]]] = {}
        for name in sorted(set(view_names)):
            for tenant in self._reading.get(name, ()):
                if tenant in self._aliases:
                    relations.setdefault(tenant, []).append((name, _qualified_pg_name(*_split_view_name(name))))
        found = []
        cur = self._con.cursor()
        try:
            for tenant, members in sorted(relations.items()):
                names = ", ".join(_pg_literal(qualified) for _, qualified in members)
                probe = (
                    "SELECT n, CASE WHEN to_regclass(n) IS NULL THEN 'gone' ELSE 'denied' END "
                    f"FROM unnest(ARRAY[{names}]::text[]) AS n "
                    "WHERE to_regclass(n) IS NULL OR NOT has_table_privilege(to_regclass(n), 'SELECT')"
                )
                try:
                    rows = cur.execute(
                        f"SELECT * FROM postgres_query({_sql_literal(self._aliases[tenant])}, {_sql_literal(probe)})"
                    ).fetchall()
                except duckdb.Error as exc:
                    logger.warning("Could not check tenant database %s for unreadable tables: %s",
                                   tenant, failure_category(exc))
                    continue
                kinds = {row[0]: row[1] for row in rows}
                found.extend((name, tenant, kinds[q]) for name, q in members if q in kinds)
        finally:
            cur.close()
        return found

    def leave_out_members(self, pairs: list[tuple[str, str]], reason: str) -> None:
        """Rebuild each named view without the given tenants, and record them
        as left out (which marks the engine degraded, so it is rebuilt soon
        and a restored grant is picked up)."""
        dropped: dict[str, set[str]] = {}
        for view, tenant in pairs:
            dropped.setdefault(view, set()).add(tenant)
        with self._lock:
            cur = self._con.cursor()
            try:
                for name, tenants in sorted(dropped.items()):
                    keep = tuple(t for t in self._reading.get(name, ()) if t not in tenants)
                    earlier = [e for e in self.left_out if e["view"] == name]
                    self._create_view(cur, name, keep)
                    self.left_out.extend(e for e in earlier if e not in self.left_out)
                    for tenant in sorted(tenants):
                        self._leave_out(name, tenant, reason)
            finally:
                cur.close()

    def ensure_views(self, views: dict[str, list[str]], types: dict[str, dict[str, str]] | None = None) -> None:
        """Create the views not yet created. `types` are the column types the
        index recorded per view, checked against what the tenants serve now."""
        wanted = {name: tuple(sorted(set(members))) for name, members in views.items()}
        if all(self._settled.get(name) == members for name, members in wanted.items()):
            return
        with self._lock:
            for name, columns in (types or {}).items():
                if columns:
                    self._expected[name] = dict(columns)
            cur = self._con.cursor()
            try:
                for name, members in sorted(wanted.items()):
                    if self._settled.get(name) != members:
                        self._create_view(cur, name, members)
                        self._settled[name] = members
            finally:
                cur.close()

    def _forget(self, name: str) -> None:
        self.missing_views = [v for v in self.missing_views if v != name]
        self.left_out = [e for e in self.left_out if e["view"] != name]

    def _leave_out(self, name: str, tenant: str, reason: str) -> None:
        logger.warning("Tenant database %s left out of view %s: %s", tenant, name, reason)
        self.left_out.append({"view": name, "tenant": tenant, "reason": reason})

    def _create_view(self, cur: duckdb.DuckDBPyConnection, name: str, members: tuple[str, ...]) -> None:
        """Create one unified view over the tenants indexing found the table in.

        The index is trusted first: the view is created over every attached
        member in one statement, with no per-tenant check. Probing each tenant
        beforehand cost a round trip per tenant for every view, on every
        engine build, to catch what is rare (a table dropped or a grant revoked
        since the last index). Only when creating the view fails is each
        tenant probed, to leave out the ones that can no longer serve it."""
        self._forget(name)
        self._reading.pop(name, None)
        schema, table = _split_view_name(name)
        attached = []
        for tenant in members:
            if tenant in self._failed:
                continue
            if tenant not in self._aliases:
                self._leave_out(name, tenant, "not attached")
                continue
            attached.append(tenant)
        if not attached:
            self._drop(cur, name)
            return
        try:
            self._write_view(cur, name, schema, table, attached)
        except duckdb.Error as exc:
            logger.info("View %s needs a per-tenant check: %s", name, failure_category(exc))
        else:
            self._leave_out_drifted(cur, name, schema, table, attached)
            return
        readable = []
        for tenant in attached:
            try:
                cur.execute(f"DESCRIBE {_table_ref(self._aliases[tenant], schema, table)}")
            except duckdb.Error as exc:
                self._leave_out(name, tenant, failure_category(exc))
            else:
                readable.append(tenant)
        if not readable:
            self._drop(cur, name)
            return
        try:
            self._write_view(cur, name, schema, table, readable)
        except duckdb.Error as exc:
            logger.warning("Could not create view %s: %s", name, failure_category(exc))
            self._drop(cur, name)
            return
        self._leave_out_drifted(cur, name, schema, table, readable)

    def _leave_out_drifted(self, cur, name: str, schema: str, table: str, tenants: list[str]) -> None:
        """Re-apply indexing's type rule at build time: a tenant whose column
        changed type since indexing (numeric to text, say) would turn the whole
        unified column into text, or fail the view. The view's own types are
        read first (one cheap round); only when a column's type family differs
        from the index is each tenant described, and the drifted ones left out."""
        expected = {col: coarse_type(t) for col, t in (self._expected.get(name) or {}).items()}
        expected = {col: fam for col, fam in expected.items() if fam}
        if not expected:
            return
        try:
            served = {row[0]: coarse_type(row[1]) for row in cur.execute(
                f"DESCRIBE memory.{_ident(schema)}.{_ident(table)}").fetchall()}
        except duckdb.Error as exc:
            logger.warning("Could not read the column types of view %s: %s", name, failure_category(exc))
            return
        drifted = [col for col, fam in expected.items() if not type_still_fits(fam, served.get(col))]
        if not drifted:
            return
        keep, changed = [], {}
        for tenant in tenants:
            try:
                rows = cur.execute(f"DESCRIBE {_table_ref(self._aliases[tenant], schema, table)}").fetchall()
            except duckdb.Error as exc:
                changed[tenant] = failure_category(exc)
                continue
            types = {row[0]: row[1] for row in rows}
            bad = [f"{col} is now {types[col]}" for col in drifted
                   if col in types and not type_still_fits(expected[col], coarse_type(types[col]))]
            if bad:
                changed[tenant] = "column type changed since indexing: " + ", ".join(bad)
            else:
                keep.append(tenant)
        if not changed:
            return
        for tenant, reason in sorted(changed.items()):
            self._leave_out(name, tenant, reason)
        if not keep:
            self._drop(cur, name)
            return
        try:
            self._write_view(cur, name, schema, table, keep)
        except duckdb.Error as exc:
            logger.warning("Could not create view %s: %s", name, failure_category(exc))
            self._drop(cur, name)

    def _write_view(self, cur, name: str, schema: str, table: str, tenants: list[str]) -> None:
        union = " UNION ALL BY NAME ".join(
            f"SELECT {_sql_literal(t)} AS {TENANT_COLUMN}, * FROM {_table_ref(self._aliases[t], schema, table)}"
            for t in tenants
        )
        cur.execute(f"CREATE SCHEMA IF NOT EXISTS memory.{_ident(schema)}")
        replace = "OR REPLACE " if name in self._created else ""
        cur.execute(f"CREATE {replace}VIEW memory.{_ident(schema)}.{_ident(table)} AS {union}")
        self._created.add(name)
        self._reading[name] = tuple(tenants)

    def _drop(self, cur: duckdb.DuckDBPyConnection, name: str) -> None:
        self.missing_views.append(name)
        if name in self._created:
            schema, table = _split_view_name(name)
            cur.execute(f"DROP VIEW IF EXISTS memory.{_ident(schema)}.{_ident(table)}")
            self._created.discard(name)


_FAILURE_CATEGORIES = (
    ("too many clients", "server has no free connection slots"),
    ("too many connections", "server has no free connection slots"),
    ("remaining connection slots", "server has no free connection slots"),
    ("password authentication failed", "authentication failed"),
    ("permission denied", "permission denied"),
    ("does not exist", "does not exist"),
    ("already exists", "name collides with another view"),
    ("statement timeout", "timed out"),
    ("timeout expired", "timed out"),
    ("timed out", "timed out"),
    ("could not translate host name", "connection failed"),
    ("connection refused", "connection failed"),
    ("could not connect", "connection failed"),
    ("unable to connect", "connection failed"),
)


def failure_category(error: BaseException | str, default: str | None = None) -> str:
    text = str(error).lower()
    for needle, category in _FAILURE_CATEGORIES:
        if needle in text:
            return category
    if default is not None:
        return default
    return type(error).__name__ if isinstance(error, BaseException) else "unknown error"


_CONNECTION_DETAILS = (
    (re.compile(r'(?i)(unable to connect to postgres) at "[^"]*"'), r"\1"),
    (re.compile(r'(?i)(connection to server) (?:at "[^"]*"(?: \([^)]*\))?, port \d+|on socket "[^"]*")'), r"\1"),
    (re.compile(r'(?i)(could not translate host name) "[^"]*"'), r"\1"),
    (re.compile(r'(?i)(no pg_hba\.conf entry) for host "[^"]*", user "[^"]*", database "[^"]*"'), r"\1"),
    (re.compile(r'(?i)(server certificate) for "[^"]*"(?: \(and \d+ other names?\))? (does not match host name) "[^"]*"'),
     r"\1 \2"),
    (re.compile(r'(?i)(for user) "[^"]*"'), r"\1"),
)


def redact_connection_details(text: str, secrets: Iterable[str]) -> str:
    for pattern, replacement in _CONNECTION_DETAILS:
        text = pattern.sub(replacement, text)
    for secret in secrets:
        if secret:
            text = re.sub(rf"(?<![\w.-]){re.escape(str(secret))}(?![\w.-])", "<redacted>", text)
    return text


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _ident(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _pg_literal(value: str) -> str:
    return "E'" + value.replace("\\", "\\\\").replace("'", "''") + "'"


def _qualified_pg_name(schema: str, table: str) -> str:
    return _ident(schema) + "." + _ident(table)


def _libpq_value(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _split_view_name(name: str) -> tuple[str, str]:
    schema, table = name.split(".", 1)
    return schema, table


_INTEGER_TYPES = re.compile(
    r"^(tinyint|smallint|integer|int|int2|int4|int8|bigint|hugeint|utinyint|usmallint|uinteger|ubigint|uhugeint)$"
)
_FLOAT_TYPES = re.compile(r"^(real|float|float4|float8|double|double precision)$")
_DECIMAL_TYPES = re.compile(r"^(numeric|decimal)(\s*\(\s*(\d+)\s*(,\s*\d+\s*)?\))?$")
_MAX_EXACT_DIGITS = 38  # DuckDB's DECIMAL; wider Postgres numerics are served as DOUBLE
_TEXT_TYPES = re.compile(r"^(text|varchar|character varying|character|char|bpchar|string)\b")
# Exact numbers merge with each other without loss; an approximate one in
# the same union turns every tenant's value into a double.
_EXACT_NUMBERS = frozenset({"integer", "decimal"})


def coarse_type(dtype: str | None) -> str | None:
    """A type's family, comparable between a Postgres type name (as the index
    records it) and a DuckDB one (as a view serves it). None when the type is
    not one this check understands; such columns are not checked.

    Numbers stay split into exact (integer, decimal) and approximate (float),
    as DuckDB serves them: one tenant serving DOUBLE where the index has
    BIGINT or numeric(12,2) would make every other tenant's values in that
    column approximate. Postgres bare numeric, and numeric wider than 38
    digits, are served as DOUBLE, so they are "float"; indexing records the
    precision (format_type with the type modifier) to tell them apart."""
    t = " ".join((dtype or "").lower().split())
    if not t or "[" in t:
        return None  # arrays and other nested types are left to the index's own rule
    if _INTEGER_TYPES.match(t):
        return "integer"
    if _FLOAT_TYPES.match(t):
        return "float"
    match = _DECIMAL_TYPES.match(t)
    if match:
        precision = match.group(3)
        return "decimal" if precision and int(precision) <= _MAX_EXACT_DIGITS else "float"
    if _TEXT_TYPES.match(t) or t in ("json", "jsonb"):
        return "text"
    if t.startswith("timestamp"):
        return "timestamptz" if ("with time zone" in t and "without" not in t) or t == "timestamptz" else "timestamp"
    if t in ("date", "boolean", "bool", "uuid", "bytea", "blob", "interval"):
        return {"bool": "boolean", "bytea": "blob"}.get(t, t)
    if t.startswith("time"):
        return "time"
    return None


def type_still_fits(expected: str, served: str | None) -> bool:
    """Whether a column the index recorded as family `expected` can be served
    as `served` without changing other tenants' values. An approximate column
    stays approximate whatever number a tenant now serves; an exact one must
    stay exact."""
    if served is None or served == expected:
        return True
    if expected == "float":
        return served in ("integer", "decimal", "float")
    return expected in _EXACT_NUMBERS and served in _EXACT_NUMBERS


class ExtensionUnavailable(duckdb.IOException):
    """DuckDB's postgres extension could not be loaded. Its message names the
    fix and holds no connection details, so it reaches the user as is."""


def _load_postgres_extension(con: duckdb.DuckDBPyConnection) -> None:
    """Load DuckDB's postgres extension: from BOW_DUCKDB_EXTENSION_DIR when set
    (the Docker image ships it there), else whatever is already installed for
    this user, and only then try to download it. A failure names the fix
    instead of surfacing a raw download error (air-gapped installs)."""
    extension_dir = os.environ.get(EXTENSION_DIR_ENV)
    try:
        if extension_dir:
            con.execute(f"SET extension_directory = {_sql_literal(extension_dir)}")
            con.execute("SET autoinstall_known_extensions = false")
            con.execute("LOAD postgres")
            return
        try:
            con.execute("LOAD postgres")
        except duckdb.Error:
            con.execute("INSTALL postgres")
            con.execute("LOAD postgres")
    except duckdb.Error as exc:
        logger.warning("Could not load the DuckDB postgres extension: %s", exc)
        raise ExtensionUnavailable(
            "The DuckDB postgres extension is not available on this server, so tenant databases cannot be "
            f"queried. Install it, or point {EXTENSION_DIR_ENV} at a directory that has it."
        ) from None


def _create_secret(con: duckdb.DuckDBPyConnection, conn: PgConn) -> None:
    try:
        con.execute(
            f"CREATE SECRET {_SECRET_NAME} (TYPE postgres, HOST {_sql_literal(conn.host)}, "
            f"PORT {int(conn.port)}, USER {_sql_literal(conn.user)}, PASSWORD {_sql_literal(conn.password)})"
        )
    except duckdb.Error:
        raise duckdb.InvalidInputException("Could not register the Postgres credentials with DuckDB") from None


def _attach_string(database: str, conn: PgConn, statement_timeout_ms: int) -> str:
    parts = [f"dbname={_libpq_value(database)}"]
    if conn.sslmode:
        parts.append(f"sslmode={_libpq_value(conn.sslmode)}")
    parts.append(f"connect_timeout={CONNECT_TIMEOUT_SECONDS}")
    parts.append(f"options={_libpq_value(f'-c statement_timeout={int(statement_timeout_ms)}')}")
    return " ".join(parts)


def _table_ref(alias: str, schema: str, table: str) -> str:
    return f"{alias}.{_ident(schema)}.{_ident(table)}"


def build_engine(
    conn: PgConn,
    views: dict[str, list[str]],
    *,
    statement_timeout_ms: int,
    memory_limit: str,
    threads: int,
    pg_connection_limit: int,
    pg_idle_timeout_ms: int,
    tenants: list[str] | None = None,
    types: dict[str, dict[str, str]] | None = None,
) -> TenantEngine:
    # Replacement scans are a per-cursor setting that cursors take from the
    # connection's config, not from a later SET on the parent: off here, a
    # one-part name in agent SQL can never resolve to a Python object.
    con = duckdb.connect(config={"python_enable_replacements": False})
    try:
        _load_postgres_extension(con)
        con.execute(f"SET memory_limit = {_sql_literal(memory_limit)}")
        con.execute(f"SET threads = {int(threads)}")
        con.execute(f"SET pg_pool_max_connections = {int(pg_connection_limit)}")
        con.execute("SET pg_pool_acquire_mode = 'wait'")
        con.execute(f"SET pg_pool_idle_timeout_millis = {int(pg_idle_timeout_ms)}")
        con.execute("SET pg_pool_enable_reaper_thread = true")
        _create_secret(con, conn)

        failures: dict[str, str] = {}
        aliases: dict[str, str] = {}
        for number, tenant in enumerate(_engine_tenants(views, tenants), start=1):
            alias = f"__t{number:04d}"
            attach = _sql_literal(_attach_string(tenant, conn, statement_timeout_ms))
            try:
                con.execute(f"ATTACH {attach} AS {alias} (TYPE postgres, READ_ONLY, SECRET {_SECRET_NAME})")
            except duckdb.Error as exc:
                failures[tenant] = failure_category(exc)
                logger.warning("Could not attach tenant database %s: %s", tenant, failures[tenant])
                logger.debug(
                    "Attach of tenant database %s failed: %s",
                    tenant, redact_connection_details(str(exc), (conn.password, conn.host, conn.user)),
                )
            else:
                aliases[tenant] = alias

        # The same seal as _duckdb_lockdown.lock_connection, minus file paths
        # (this engine reads no files): replacement scans off (see connect),
        # secrets stay redacted, no external access, settings frozen.
        con.execute("SET allow_unredacted_secrets = false")
        con.execute("SET enable_external_access = false")
        con.execute("SET lock_configuration = true")
        engine = TenantEngine(
            con, aliases, [{"name": name, "reason": reason} for name, reason in sorted(failures.items())]
        )
        engine.ensure_views(views, types)
    except BaseException:
        con.close()
        raise
    return engine


def build_default_engine(conn: PgConn, views: dict[str, list[str]], *, tenants: list[str] | None = None,
                         types: dict[str, dict[str, str]] | None = None) -> TenantEngine:
    return build_engine(
        conn,
        views,
        statement_timeout_ms=DEFAULT_STATEMENT_TIMEOUT_MS,
        memory_limit=DEFAULT_MEMORY_LIMIT,
        threads=DEFAULT_THREADS,
        pg_connection_limit=DEFAULT_PG_CONNECTION_LIMIT,
        pg_idle_timeout_ms=DEFAULT_PG_IDLE_TIMEOUT_MS,
        tenants=_engine_tenants(views, tenants),
        types=types,
    )


def _engine_tenants(views: dict[str, list[str]], tenants: list[str] | None) -> list[str]:
    return sorted(set(tenants or ()) | {tenant for members in views.values() for tenant in members})


_CacheKey = tuple[str, str]

_cache: dict[_CacheKey, tuple[TenantEngine, float]] = {}
_cache_lock = threading.Lock()
_build_locks: dict[_CacheKey, threading.Lock] = {}
_building: dict[_CacheKey, object] = {}
_forced_rebuilds: dict[_CacheKey, float] = {}
_finished_builds: dict[_CacheKey, int] = {}
_last_builds: dict[_CacheKey, TenantEngine] = {}
_waiting: dict[_CacheKey, int] = {}
# Tokens of builds that were running when their connection was invalidated:
# they finish (holding their lock, so nothing builds beside them) but are
# neither cached nor handed to the callers waiting behind them.
_stale_builds: set[object] = set()


def _cache_key(conn: PgConn, tenants: list[str], connection_id: str) -> _CacheKey:
    payload = {"conn": asdict(conn), "tenants": tenants}
    return connection_id or "", hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _drop_expired(now: float) -> None:
    for key in [k for k, (_, expires_at) in _cache.items() if expires_at <= now]:
        del _cache[key]
    _prune_idle(now)


def _prune_idle(now: float) -> None:
    """Forget the bookkeeping of keys nobody is using: no cached engine, no
    build running and no caller waiting. Keys hash the credentials and the
    tenant list, so without this a password rotation or a tenant-set change
    left entries behind for the life of the worker."""
    busy = set(_cache) | set(_building) | set(_waiting)
    for key in [k for k in _build_locks if k not in busy]:
        del _build_locks[key]
        _finished_builds.pop(key, None)
    for key in [k for k in _finished_builds if k not in busy and k not in _build_locks]:
        del _finished_builds[key]
    for key in [k for k, at in _forced_rebuilds.items() if k not in busy and now - at >= DEGRADED_ENGINE_TTL_SECONDS]:
        del _forced_rebuilds[key]


def max_cached_engines() -> int:
    try:
        return max(1, int(os.environ.get(MAX_CACHED_ENGINES_ENV, DEFAULT_MAX_CACHED_ENGINES)))
    except ValueError:
        return DEFAULT_MAX_CACHED_ENGINES


def _make_room(keep: _CacheKey) -> None:
    """Drop the least recently used engines until one more fits. Dropped, not
    closed: queries still running on their cursors keep them alive."""
    limit = max_cached_engines()
    others = sorted((expires, k) for k, (_, expires) in _cache.items() if k != keep)
    while others and len(others) + 1 > limit:
        _, key = others.pop(0)
        logger.warning("Dropping a cached tenant engine to stay within %d engines per process", limit)
        del _cache[key]


def _expiry(engine: TenantEngine, now: float, ttl_seconds: int) -> float:
    ttl = min(ttl_seconds, DEGRADED_ENGINE_TTL_SECONDS) if engine.degraded else ttl_seconds
    return min(now + ttl, engine.built_at + MAX_ENGINE_LIFETIME_SECONDS)


def expire_soon(engine: TenantEngine) -> None:
    """Shorten a cached engine's life to the degraded TTL (after it left a
    tenant out of a view mid-query)."""
    key = getattr(engine, "cache_key", None)
    if key is None:
        return
    with _cache_lock:
        cached = _cache.get(key)
        if cached is not None and cached[0] is engine:
            _cache[key] = (engine, min(cached[1], monotonic() + DEGRADED_ENGINE_TTL_SECONDS))


def peek_engine(conn: PgConn, *, tenants: list[str], connection_id: str = "") -> TenantEngine | None:
    key = _cache_key(conn, _engine_tenants({}, tenants), connection_id)
    with _cache_lock:
        _drop_expired(monotonic())
        cached = _cache.get(key)
    return cached[0] if cached else None


def get_engine(
    conn: PgConn,
    views: dict[str, list[str]],
    ttl_seconds: int = 600,
    *,
    tenants: list[str] | None = None,
    connection_id: str = "",
    types: dict[str, dict[str, str]] | None = None,
) -> TenantEngine:
    all_tenants = _engine_tenants(views, tenants)
    key = _cache_key(conn, all_tenants, connection_id)
    with _cache_lock:
        build_lock = _build_locks.setdefault(key, threading.Lock())
        seen_builds = _finished_builds.get(key, 0)
        _waiting[key] = _waiting.get(key, 0) + 1
    try:
        with build_lock:
            engine, reused = _cached_or_built(conn, views, ttl_seconds, all_tenants, key, seen_builds, types)
        if reused:
            # Outside the build lock: creating a view this engine has not
            # made yet makes a round to every tenant, and queries that need
            # no new view should not wait for it. The engine's own lock
            # serializes view creation.
            _use_cached(engine, key, views, ttl_seconds, types)
        return engine
    finally:
        with _cache_lock:
            _waiting[key] = _waiting.get(key, 1) - 1
            if _waiting[key] <= 0:
                _waiting.pop(key, None)
                _last_builds.pop(key, None)


def _use_cached(engine: TenantEngine, key, views, ttl_seconds: int, types) -> None:
    was_degraded = engine.degraded
    engine.ensure_views(views, types)
    with _cache_lock:
        if key in _cache and _cache[key][0] is engine:
            if engine.degraded and not was_degraded:
                _cache[key] = (engine, min(_cache[key][1], _expiry(engine, monotonic(), ttl_seconds)))
            elif not engine.degraded:
                # Kept while in use: a healthy engine expires `ttl_seconds`
                # after its last query, not after it was built, so a busy
                # connection does not pay for a rebuild every ten minutes.
                # `_expiry` still caps it at MAX_ENGINE_LIFETIME_SECONDS
                # after the build.
                _cache[key] = (engine, max(_cache[key][1], _expiry(engine, monotonic(), ttl_seconds)))


def _cached_or_built(conn, views, ttl_seconds, all_tenants, key, seen_builds, types=None) -> tuple[TenantEngine, bool]:
    """The cached engine (and True), or a newly built one (and False)."""
    token = object()
    with _cache_lock:
        _drop_expired(monotonic())
        cached = _cache.get(key)
        if not cached and _finished_builds.get(key, 0) != seen_builds and key in _last_builds:
            cached = (_last_builds[key], 0.0)
        if not cached:
            _building[key] = token
    if cached:
        return cached[0], True
    try:
        engine = build_default_engine(conn, views, tenants=all_tenants, types=types)
    except BaseException:
        with _cache_lock:
            _stale_builds.discard(token)
            if _building.get(key) is token:
                del _building[key]
        raise
    with _cache_lock:
        if token in _stale_builds:
            _stale_builds.discard(token)
            if _building.get(key) is token:
                del _building[key]
            return engine, False
        if _building.get(key) is token:
            del _building[key]
            _finished_builds[key] = _finished_builds.get(key, 0) + 1
            if engine.attached:
                engine.cache_key = key
                _make_room(key)
                _cache[key] = (engine, _expiry(engine, monotonic(), ttl_seconds))
            elif _waiting.get(key, 0) > 1:
                _last_builds[key] = engine
    return engine, False


def forced_rebuild_allowed(last: float | None, now: float) -> bool:
    return last is None or now - last >= DEGRADED_ENGINE_TTL_SECONDS


def evict_engine(engine: TenantEngine) -> bool:
    key = getattr(engine, "cache_key", None)
    if key is None:
        return False
    now = monotonic()
    with _cache_lock:
        cached = _cache.get(key)
        if key in _building or cached is None or cached[0] is not engine:
            return True
        if not forced_rebuild_allowed(_forced_rebuilds.get(key), now):
            return False
        _forced_rebuilds[key] = now
        del _cache[key]
    return True


def invalidate_engines(connection_id: str | None = None) -> None:
    """Drop the cached engines (of one connection, or all), so the next query
    builds a fresh one. Engines are dropped, not closed: queries still running
    on their cursors keep them alive.

    Build locks are left alone: a re-index while a query thread is building
    would otherwise hand the next caller a fresh lock and start a second build
    in parallel, attaching every tenant again. The running build finishes
    under its lock but is marked stale, so it is not cached and the next
    caller builds afresh once it is done."""
    with _cache_lock:
        for registry in (_cache, _forced_rebuilds, _last_builds):
            for key in [k for k in registry if connection_id is None or k[0] == connection_id]:
                del registry[key]
        for key, token in _building.items():
            if connection_id is None or key[0] == connection_id:
                _stale_builds.add(token)
        _prune_idle(monotonic())
