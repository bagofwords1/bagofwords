"""Read a SQL catalog one schema at a time (PostgreSQL, SQL Server).

The SQL clients used to read their whole catalog with one statement (every
column of every table), and fall back to a second statement of the same size
when the first failed. The cost of both grew with the catalog, so on a large
database a limit on the source — `statement_timeout`, SQL Server's query
governor, a proxy that cuts long requests — stopped both, and the run failed
with nothing indexed. Each further attempt failed the same way.

Here the unit of work is one schema:

  * every statement is filtered to one schema, so its cost is that schema's;
  * schemas are read a few at a time (`BOW_SQL_DISCOVERY_WORKERS`, default 3:
    these are often live OLTP databases);
  * a schema that fails with something another try can fix is read again
    (`BOW_SQL_DISCOVERY_RETRIES`);
  * one that still fails is left out of this run and named with its reason:
    the client reports it through `unindexed_table_prefixes`, so the tables an
    earlier run indexed for it are kept and the rest of the catalog refreshes;
  * each finished schema is staged (`unit_sink`), so an interrupted run
    continues from there;
  * a stop cancels the statements still running on the source.

The run fails only when no schema could be read, with the source's own error
and, for the limits we recognize, what to do about it.

`BOW_SQL_DISCOVERY_MODE=catalog` restores the whole-catalog read for one
release, in case a source behaves worse per schema.

The Trino client has its own, older per-schema reader (trino_client.py);
`AdaptiveGate` below is shared with it.
"""
from __future__ import annotations

import contextlib
import contextvars
import logging
import os
import re
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from typing import Any

from app.data_sources.clients.progress import (
    IndexingCancelled,
    discovery_heartbeat,
    discovery_items,
)

logger = logging.getLogger(__name__)


def _env_int(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, value))


def _env_float(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default
    return value if value >= 0 else default


def workers() -> int:
    """Schemas read at once."""
    return _env_int("BOW_SQL_DISCOVERY_WORKERS", 3, 1, 16)


def retries() -> int:
    """How many more times a schema is read after a failure another try can fix."""
    return _env_int("BOW_SQL_DISCOVERY_RETRIES", 1, 0, 5)


def statement_limit_seconds() -> float:
    """BOW's own limit for one catalog statement; 0 for none.

    Kept under the indexing run's idle limit (15 minutes), so a schema that
    cannot be read fails as that schema instead of stalling the run. It never
    raises a limit the source already sets lower (see the clients).
    """
    return _env_float("BOW_SQL_DISCOVERY_QUERY_LIMIT_S", 600.0)


def per_schema_enabled() -> bool:
    return (os.environ.get("BOW_SQL_DISCOVERY_MODE") or "schema").strip().lower() != "catalog"


def backoff_seconds() -> float:
    """Wait before the first retry of a schema; tripled for each further one."""
    return _env_float("BOW_SQL_DISCOVERY_BACKOFF_S", 1.0)


#: With nothing read yet, this many schemas refused for sign-in or network
#: reasons end the run: the connection is the problem, not the schemas.
_ABORT_AFTER_FAILURES = 3
_WAIT_TICK_SECONDS = 2.0
#: Notes one discovery may add to the run's log (retries). Skips and the
#: summary are always written.
_NOTE_LIMIT = 40


# ---------------------------------------------------------------------------
# What a failure means
# ---------------------------------------------------------------------------

#: kind -> (retry policy, plain-language hint or None)
#:   retry: "full" (every allowed attempt), "once", or "no".
_KINDS = {
    "time_limit": ("once", (
        "stopped at the database's time limit for a query; narrow Schema or raise "
        "the limit for this login"
    )),
    "cost_limit": ("no", (
        "refused by the server's query cost limit; narrow Schema or raise the "
        "limit for this login"
    )),
    "lock": ("full", "waited too long for a lock held by schema changes on the database"),
    "connection": ("full", None),
    "permission": ("no", None),
    "other": ("full", None),
}


#: What psycopg2 says when the server cannot be reached or drops the session.
#: It sets no `pgcode` for these, and the client re-raises a failed connect
#: as a bare RuntimeError, so the message is all there is.
_CONNECTION_PHRASES = (
    "connection refused",
    "could not connect to server",
    "connection to server at",
    "server closed the connection unexpectedly",
    "terminating connection",
    "connection timed out",
    "timeout expired",
    "could not translate host name",
    "no route to host",
    "network is unreachable",
    "connection reset by peer",
    "ssl connection has been closed unexpectedly",
    "connection already closed",
    "the database system is starting up",
    "the database system is shutting down",
    "too many connections",
    "remaining connection slots are reserved",
)


def _chain(exc: BaseException) -> list[BaseException]:
    """`exc`, the driver error SQLAlchemy wraps in `orig`, and what it was
    raised from (a client that re-raises a connect error as RuntimeError)."""
    out: list[BaseException] = []
    todo: list = [exc]
    while todo and len(out) < 8:
        e = todo.pop(0)
        if e is None or any(e is seen for seen in out):
            continue
        out.append(e)
        todo.extend([getattr(e, "orig", None), e.__cause__, e.__context__])
    return out


def classify(exc: BaseException) -> str:
    """The kind of a failed catalog read: time_limit / cost_limit / lock /
    connection / permission / other.

    Read from the driver's error code where it has one (psycopg2 `pgcode`),
    otherwise from the codes and phrases the driver puts in its message.
    Never from the statement text, which can contain anything.
    """
    chain = _chain(exc)
    pgcode = next((getattr(e, "pgcode", None) for e in chain if getattr(e, "pgcode", None)), None)
    if pgcode:
        if pgcode == "57014":          # query_canceled: statement_timeout / cancel
            return "time_limit"
        if pgcode in ("55P03", "40P01"):  # lock_not_available, deadlock_detected
            return "lock"
        if pgcode == "42501":          # insufficient_privilege
            return "permission"
        if pgcode.startswith("08") or pgcode.startswith("57P") or pgcode == "53300":
            return "connection"        # 53300: too_many_connections
        return "other"
    text_ = " ".join(_driver_message(e) for e in chain)
    if "(8649)" in text_ or "query governor" in text_:
        return "cost_limit"
    # pyodbc reports a login timeout with HYT00, the code of a query timeout:
    # the server was not reached, so it is a connection failure.
    if "login timeout expired" in text_:
        return "connection"
    if "hyt00" in text_ or "query timeout expired" in text_:
        return "time_limit"
    if "(1222)" in text_ or "(1205)" in text_ or "lock request time out" in text_:
        return "lock"
    if "(229)" in text_ or "(230)" in text_ or "permission was denied" in text_:
        return "permission"
    if "08s01" in text_ or "08001" in text_ or "communication link failure" in text_:
        return "connection"
    if "canceling statement due to statement timeout" in text_:
        return "time_limit"
    if any(phrase in text_ for phrase in _CONNECTION_PHRASES):
        return "connection"
    return "other"


def _driver_message(exc: BaseException) -> str:
    orig = getattr(exc, "orig", None)
    parts = [str(orig) if orig is not None else ""]
    args = getattr(orig if orig is not None else exc, "args", ()) or ()
    parts.extend(str(a) for a in args[:2])
    if orig is None:
        parts.append(str(exc).split("[SQL:", 1)[0])
    return " ".join(parts).casefold()


def is_limit_error(exc: BaseException) -> bool:
    """A failure a smaller statement can avoid and the same statement cannot."""
    return classify(exc) in ("time_limit", "cost_limit", "lock")


def limit_hint(exc: BaseException) -> str | None:
    return _KINDS[classify(exc)][1]


_ODBC_NOISE = re.compile(r"\[(?:[0-9A-Z]{5}|Microsoft|SQL Server|ODBC[^\]]*)\]\s*|\s*\(SQLExec\w*\)")


def describe(exc: BaseException, secrets: Sequence[str] = ()) -> str:
    """One line for the run's log and the run's error: the driver's own
    message first (credentials masked, SQL text and ODBC prefixes dropped),
    then what it means when we recognize it."""
    from app.errors.redact import user_facing_error

    raw = user_facing_error(exc, list(secrets), max_len=400)
    raw = _ODBC_NOISE.sub("", raw.split("[SQL:", 1)[0]).strip()
    hint = limit_hint(exc)
    return f"{raw} ({hint})" if hint else raw


#: Failures of the comment join, other than a missing grant, after which the
#: rest of the run reads without comments instead of trying it per schema.
_COMMENT_FAILURES_BEFORE_OFF = 3
_comments_lock = threading.Lock()


def comments_unavailable_for_run(client: Any, kind: str) -> bool:
    """Record that reading comments failed for one schema with `kind`; True
    when the client should read every further schema without them.

    A missing grant will not change during the run. Anything else may have
    been one schema's problem (a transient error), so only that schema loses
    its comments, until it has happened a few times.
    """
    with _comments_lock:
        failures = getattr(client, "_comment_failures", 0) + 1
        client._comment_failures = failures
        if kind == "permission" or failures >= _COMMENT_FAILURES_BEFORE_OFF:
            client._comments_available = False
        return not getattr(client, "_comments_available", True)


# ---------------------------------------------------------------------------
# Concurrency that backs off
# ---------------------------------------------------------------------------

class AdaptiveGate:
    """At most `limit` readers at once; `shrink()` halves it (never below 1).

    Readers that fail because the source refused or dropped the connection
    are a sign it is overloaded (a coordinator out of memory, a server out of
    sessions). Asking it the same thing from as many threads again makes it
    worse, so the next reads go fewer at a time.
    """

    def __init__(self, limit: int):
        self._limit = max(1, int(limit))
        self._active = 0
        self._cond = threading.Condition()

    @property
    def limit(self) -> int:
        with self._cond:
            return self._limit

    def shrink(self) -> bool:
        """Halve the limit. True when it changed."""
        with self._cond:
            if self._limit <= 1:
                return False
            self._limit = max(1, self._limit // 2)
            return True

    def acquire(self, stop: threading.Event | None = None) -> None:
        with self._cond:
            while self._active >= self._limit:
                if stop is not None and stop.is_set():
                    raise IndexingCancelled()
                self._cond.wait(timeout=0.5)
            self._active += 1

    def release(self) -> None:
        with self._cond:
            self._active = max(0, self._active - 1)
            self._cond.notify_all()


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------

@dataclass
class SchemaFailure:
    schema: str
    reason: str
    kind: str
    attempts: int

    def entry(self) -> dict:
        return {"name": self.schema, "reason": self.reason, "attempts": self.attempts}


@dataclass
class SchemaReadResult:
    #: schema -> payload, in the order the schemas were given (read or staged).
    payloads: dict[str, dict] = field(default_factory=dict)
    failures: dict[str, SchemaFailure] = field(default_factory=dict)
    retries: int = 0
    staged: int = 0


class DiscoveryFailed(RuntimeError):
    """No part of the catalog could be read. The clients record it with
    `mark_discovery_incomplete`, so the run fails with the typed
    "catalog discovery incomplete" error and the previous catalog is kept."""


class _UnitFailed(Exception):
    def __init__(self, failure: SchemaFailure):
        super().__init__(f"{failure.schema}: {failure.reason}")
        self.failure = failure


class _Run:
    def __init__(self, client, event_sink, statements_per_schema: int):
        self.client = client
        self.stop_event = threading.Event()
        self._event_sink = event_sink
        self._lock = threading.Lock()
        self._in_flight: dict[int, float] = {}  # thread ident -> started
        self._notes = 0
        self._suppressed = False
        self.retries = 0
        limit = statement_limit_seconds()
        # A read in flight longer than this is stuck where no limit reaches it;
        # past it, the run's own idle watchdog must be allowed to see silence.
        # Per attempt: `begin()` restarts the clock on each one.
        self._budget = (limit * statements_per_schema + 60.0) if limit > 0 else None

    def check(self) -> None:
        if self.stop_event.is_set():
            raise IndexingCancelled()

    def sleep(self, seconds: float) -> None:
        if seconds > 0 and self.stop_event.wait(seconds):
            raise IndexingCancelled()

    def begin(self) -> None:
        with self._lock:
            self._in_flight[threading.get_ident()] = time.monotonic()

    def end(self) -> None:
        with self._lock:
            self._in_flight.pop(threading.get_ident(), None)

    def within_budget(self) -> bool:
        if self._budget is None:
            return False
        now = time.monotonic()
        with self._lock:
            return all(now - started < self._budget for started in self._in_flight.values())

    def stop(self) -> None:
        """Readers stop at their next step; statements still running are
        cancelled on the source (the clients register their connections with
        `query_cancellation.track`)."""
        self.stop_event.set()
        from app.data_sources.query_cancellation import cancel_thread

        with self._lock:
            threads = list(self._in_flight)
        for ident in threads:
            with contextlib.suppress(Exception):
                cancel_thread(self.client, ident)

    def retried(self) -> None:
        with self._lock:
            self.retries += 1

    def note(self, level: str, message: str, always: bool = False) -> None:
        if self._event_sink is None:
            return
        with self._lock:
            if not always:
                if self._notes >= _NOTE_LIMIT:
                    if self._suppressed:
                        return
                    self._suppressed = True
                    level, message = "info", "Further retry messages are left out of this log (see the server log)."
                self._notes += 1
        try:
            self._event_sink(level, message)
        except Exception:
            # The log must never fail the read.
            logger.debug("schema discovery: could not write a run note", exc_info=True)


def read_schemas(
    schemas: Sequence[str],
    read: Callable[[str], dict],
    *,
    client: Any,
    engine: str,
    unit_sink=None,
    event_sink=None,
    secrets: Sequence[str] = (),
    statements_per_schema: int = 3,
) -> SchemaReadResult:
    """Read `schemas` with `read(schema) -> payload` (a JSON-serializable dict).

    Runs in the thread that called `get_schemas`: progress is reported from
    here (the reporter is per thread), the reads run on a small pool.
    Raises `DiscoveryFailed` when no schema could be read.
    """
    result = SchemaReadResult()
    run = _Run(client, event_sink, statements_per_schema)
    units = list(dict.fromkeys(schemas))
    if not units:
        return result

    staged: dict[str, dict] = {}
    if unit_sink is not None:
        for schema in units:
            key = unit_key(schema)
            payload = unit_sink.staged(key)
            if isinstance(payload, dict) and isinstance(payload.get("tables"), list) and (
                _staged_tables_valid(payload)
            ):
                staged[schema] = payload
            elif payload is not None and hasattr(unit_sink, "invalidate"):
                # An unreadable staged unit is a cache miss, never a failure.
                unit_sink.invalidate(key)
    result.staged = len(staged)
    todo = [s for s in units if s not in staged]
    pool_size = max(1, min(workers(), len(todo) or 1))
    gate = AdaptiveGate(pool_size)
    run.note("info", (
        f"Reading {len(units):,} schema(s), {pool_size} at a time"
        + (f"; {len(staged):,} already read by the interrupted attempt" if staged else "")
    ), always=True)

    payloads: dict[str, dict] = dict(staged)
    failures: dict[str, SchemaFailure] = {}

    def read_one(schema: str) -> dict:
        return _attempts(run, gate, schema, lambda: read(schema), engine, secrets)

    pool = ThreadPoolExecutor(max_workers=pool_size, thread_name_prefix=f"{engine}-discovery")
    try:
        futures = {pool.submit(_in_caller_context(read_one), schema): schema for schema in todo}

        def finished():
            yield from staged
            pending = set(futures)
            while pending:
                done, pending = wait(pending, timeout=_WAIT_TICK_SECONDS, return_when=FIRST_COMPLETED)
                if not done:
                    # Let a stop request through, and keep the run's idle clock
                    # alive only while every read is inside its time budget.
                    if run.within_budget():
                        discovery_heartbeat()
                    continue
                for future in done:
                    schema = futures[future]
                    try:
                        payloads[schema] = future.result()
                    except _UnitFailed as failed:
                        failures[schema] = failed.failure
                        _give_up_if_unreachable(failures, payloads)
                    else:
                        if unit_sink is not None:
                            unit_sink.put(unit_key(schema), payloads[schema])
                            unit_sink.flush()
                    yield schema

        for _ in discovery_items(finished(), "schemas", label=str, total=len(units)):
            pass
    except BaseException:
        run.stop()
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown(wait=True)

    if failures and not payloads:
        first = failures[sorted(failures)[0]]
        raise DiscoveryFailed(
            f"none of {len(units):,} schema(s) could be read; {first.schema}: {first.reason}"
        )

    for schema in units:
        if schema in payloads:
            result.payloads[schema] = payloads[schema]
    result.failures = {s: failures[s] for s in sorted(failures)}
    result.retries = run.retries

    for failure in result.failures.values():
        run.note("warning", (
            f"Skipped schema {failure.schema} after {failure.attempts} attempt(s): {failure.reason}. "
            "Tables indexed for it earlier are kept."
        ), always=True)
    tables = sum(len(p.get("tables") or []) for p in result.payloads.values())
    no_comments = sum(1 for p in result.payloads.values() if p.get("comments") == "unavailable")
    run.note("info", (
        f"Read {len(result.payloads):,} of {len(units):,} schema(s): {tables:,} table(s)"
        + (f"; {len(result.failures):,} skipped" if result.failures else "")
        + (f"; {no_comments:,} read without table and column comments "
           "(they could not be read; see the server log)" if no_comments else "")
        + (f"; {run.retries:,} retried read(s)" if run.retries else "")
    ), always=True)
    return result


def _in_caller_context(fn):
    """`fn` to run on a reader thread in a copy of the caller's context.

    A new thread starts with an empty context, so settings the caller made
    with context variables would not reach the reads: an `engine_pool
    .ephemeral()` connection test, for one, would quietly use the shared pool.
    Progress is the exception: it is reported from the caller's thread only
    (the reporter is not thread-safe), so the copy carries no reporter.
    """
    from app.data_sources.clients.progress import _discovery_reporter

    ctx = contextvars.copy_context()

    def run(*args):
        # One copy per task: a Context cannot be entered by two threads.
        def body():
            _discovery_reporter.set(None)
            return fn(*args)
        return ctx.copy().run(body)
    return run


def unit_key(schema: str) -> str:
    return f"schema:{schema}"


def _attempts(run: _Run, gate: AdaptiveGate, schema: str, read, engine: str, secrets) -> dict:
    attempt = 0
    while True:
        attempt += 1
        run.check()
        gate.acquire(run.stop_event)
        run.begin()
        try:
            return read()
        except IndexingCancelled:
            raise
        except Exception as exc:
            run.check()
            kind = classify(exc)
            policy = _KINDS[kind][0]
            allowed = {"no": 1, "once": min(2, 1 + retries())}.get(policy, 1 + retries())
            reason = describe(exc, secrets)
            logger.warning(
                "%s discovery: reading schema %s failed (attempt %d of %d, %s): %s",
                engine, schema, attempt, allowed, kind, reason, exc_info=True,
            )
            if kind == "connection" and gate.shrink():
                run.note("warning", (
                    f"The {engine} server refused or dropped a connection; reading "
                    f"{gate.limit} schema(s) at a time from now on"
                ), always=True)
            if attempt >= allowed:
                raise _UnitFailed(SchemaFailure(schema, reason, kind, attempt)) from exc
            run.retried()
            run.note("warning", f"Retrying schema {schema} (attempt {attempt + 1} of {allowed}): {reason}")
        finally:
            run.end()
            gate.release()
        run.sleep(backoff_seconds() * (3 ** (attempt - 1)))


def _give_up_if_unreachable(failures: dict[str, SchemaFailure], payloads: dict) -> None:
    """Stop instead of skipping schema after schema when the server itself
    cannot be reached or refuses this login: one problem with the connection,
    not many unreadable schemas."""
    if payloads:
        return
    blocking = [f for f in failures.values() if f.kind in ("connection", "permission")]
    if len(blocking) >= _ABORT_AFTER_FAILURES:
        first = blocking[0]
        raise DiscoveryFailed(
            f"{first.reason} ({len(blocking)} schema(s) failed the same way, none could be read)"
        )


def _staged_tables_valid(payload: dict) -> bool:
    """A staged unit that no longer validates (written by an older version, or
    damaged) is a cache miss, never a failed crawl."""
    try:
        tables_from_payloads([payload])
        return True
    except Exception:
        return False


def tables_from_payloads(payloads: Iterable[dict]) -> list:
    """The tables of every payload, with foreign keys that point into another
    schema completed: while one schema is read, the tables of the others are
    not at hand, so the referenced column's type is filled in here."""
    from app.ai.prompt_formatters import Table

    out = []
    for payload in payloads:
        for entry in payload.get("tables") or []:
            out.append(Table.model_validate(entry))
    _complete_foreign_key_types(out)
    return out


def _complete_foreign_key_types(tables: list) -> None:
    types = {t.name: {c.name: c.dtype for c in (t.columns or [])} for t in tables}
    for table in tables:
        for fk in table.fks or []:
            ref = getattr(fk, "references_column", None)
            if ref is not None and ref.dtype is None:
                dtype = types.get(fk.references_name, {}).get(ref.name)
                if dtype is not None:
                    ref.dtype = dtype
