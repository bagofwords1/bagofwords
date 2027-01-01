import asyncio
import contextvars
import hashlib
import inspect
import io
import os
import sys
import ast
import re
import threading
import time as _time
import pandas as pd
import numpy as np
import datetime
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
import contextlib
from dataclasses import dataclass
from typing import Dict, Any, Tuple, List, Optional, Callable, FrozenSet

from app.utils.jsonable import bytes_columns_as_text
from app.ai.http.safe_client import SafeHttpClient
from app.ai.data_visibility import allow_llm_see_data, cut_before_value, names_only_structure, redact_error_text
from app.ai.code_execution.sandbox.config import MODE_INPROCESS, SandboxLimits, sandbox_mode
from app.ai.code_execution.sandbox.search_results import exec_dataframe_code
from app.ai.code_execution.sandbox.namespace import (  # noqa: F401 - re-exported
    # READ_TEXT_* and _build_read_text stay importable from this module: tests
    # and callers reference them here, the sandbox child imports them from
    # sandbox.namespace.
    CLIENTS_GLOBAL,
    READ_TEXT_MAX_CHARS,
    READ_TEXT_REFUSES as _READ_TEXT_REFUSES,
    build_loadable_closures as _build_loadable_closures_impl,
    build_read_text as _build_read_text,
    invoke_generate_df as _invoke_generate_df_impl,
    BrowserHelper,
    LLMHelper,
    ListsHelper,
)
from app.ai.code_execution.sandbox.runner import SandboxJob, refuse_inprocess_if_not_allowed, run_job as _run_sandbox_job
from app.ai.code_execution.sandbox_helpers import (
    MeteredHttp,
    SandboxHelpers,
    missing_helper_error,
    sandbox_settings,
)

# stdout capture for sandboxed user code.
#
# The old approach (`redirect_stdout` + a global lock) serialized the ENTIRE
# exec+generate_df window across all concurrent executions, because
# redirect_stdout mutates the process-global sys.stdout. The lock's comment
# argued user code is "CPU-bound by the GIL, so wall-clock impact is
# negligible" — untrue for generate_df, which runs I/O-bound warehouse
# queries that release the GIL. The lock therefore serialized every data
# fetch in the process: across concurrent completions, and across the
# parallel multi-tool batches introduced for agent_v2.
#
# Replacement: install a process-wide stdout ROUTER once. Each code-exec
# worker thread binds its own capture buffer; writes from a thread with a
# bound buffer go there, everything else falls through to the original
# stdout. No global mutation per execution → no lock → executions overlap.
# (Prints from the per-query timeout threads spawned inside generate_df go
# to the fallback, not the capture — client internals don't print, and the
# old behavior for those threads was "whichever buffer happened to be
# globally active", which was strictly worse.)
# A client may attach a short note for the run output to the frame it returns:
# `df.attrs[QUERY_NOTICE_ATTR] = "..."` (e.g. Priority naming the request it
# actually sent when it rewrote the agent's query). The frame reaches the
# generated code's side intact — pickled into the sandbox, or as-is in
# process — and the note is printed there, so it lands in the same captured
# output as the code's own prints. Clients print nothing themselves: their
# calls run on a timeout thread (and, sandboxed, in another process) whose
# stdout is never captured.
# The query wrapper also copies the note onto the query's timing record as
# `notice`, so the tools can hand it to the planner as a field of its own
# (`data_notices`) instead of a line somewhere in the run log — a model reading
# "30 rows" skims past a log line saying the source stopped at 30.
QUERY_NOTICE_ATTR = "bow_notice"
QUERY_NOTICE_MAX_CHARS = 1000

# A client that sends the source something other than the query it was given
# (Priority answering a subform table through its parent's $expand) records the
# request it actually sent here. The query wrapper copies it onto the query's
# timing record as `sent_request`, which the Queries tab shows under the query
# the agent wrote. The agent's own query stays in `executed_queries` untouched;
# the identity-bind check reads that list, and an OData call through the
# requests it sent (CapturedQuery.identity_reads).
SENT_REQUEST_ATTR = "bow_sent_request"
SENT_REQUEST_MAX_CHARS = 1000


def _source_query_id(carrier) -> Optional[str]:
    """The warehouse's own id for a statement, if the client reported one.

    `carrier` is a result frame's `attrs` dict, or the exception a failed
    statement raised (see query_tag.SOURCE_QUERY_ID_ATTR).
    """
    if isinstance(carrier, dict):
        value = carrier.get(query_tag.SOURCE_QUERY_ID_ATTR)
    else:
        value = getattr(carrier, query_tag.SOURCE_QUERY_ID_ATTR, None)
    if isinstance(value, str) and value.strip():
        return value.strip()[:100]
    return None

# A client whose catalog knows human titles for its columns (Priority:
# ORDNAME -> "Order Number" / "מספר הזמנה") labels its result with
# {column: title}. The query wrappers of one execution collect these into one
# map; execute_code stamps it on the frame generate_df returned (the sandbox
# returns that frame without attrs), and format_df_for_widget uses it as each
# column's `headerName`. `field` stays the column name, so code, filters and
# dashboards are untouched. A name labelled differently by two queries is left
# unlabelled rather than guessed.
COLUMN_TITLES_ATTR = "bow_column_titles"
_TITLE_CONFLICT = object()


def merge_column_titles(into: Dict[str, Any], result) -> None:
    """Fold a query result's column titles into an execution's map."""
    attrs = getattr(result, "attrs", None)
    titles = attrs.get(COLUMN_TITLES_ATTR) if isinstance(attrs, dict) else None
    if not isinstance(titles, dict):
        return
    for col, title in titles.items():
        if not isinstance(title, str) or not title.strip():
            continue
        seen = into.get(col)
        if seen is None:
            into[col] = title
        elif seen is not _TITLE_CONFLICT and seen != title:
            into[col] = _TITLE_CONFLICT


def resolved_column_titles(titles: Dict[str, Any]) -> Dict[str, str]:
    return {c: t for c, t in titles.items() if t is not _TITLE_CONFLICT}


def query_notice(result) -> Optional[str]:
    """The client's note on a query result, if it attached one."""
    attrs = getattr(result, "attrs", None)
    note = attrs.get(QUERY_NOTICE_ATTR) if isinstance(attrs, dict) else None
    return note if isinstance(note, str) and note.strip() else None


def collect_query_notices(query_timings) -> List[str]:
    """The distinct client notes of one execution, in the order they arrived."""
    notices: List[str] = []
    for timing in query_timings or []:
        note = timing.get("notice") if isinstance(timing, dict) else None
        if isinstance(note, str) and note.strip() and note not in notices:
            notices.append(note)
    return notices


class _ThreadLocalStdoutRouter:
    """sys.stdout replacement routing writes to a per-thread buffer."""

    def __init__(self, fallback):
        self._fallback = fallback
        self._local = threading.local()

    def bind(self, buffer) -> None:
        self._local.buffer = buffer

    def unbind(self) -> None:
        self._local.buffer = None

    def is_bound(self) -> bool:
        return getattr(self._local, "buffer", None) is not None

    def _target(self):
        buf = getattr(self._local, "buffer", None)
        return buf if buf is not None else self._fallback

    def write(self, s):
        return self._target().write(s)

    def writelines(self, lines):
        return self._target().writelines(lines)

    def flush(self):
        try:
            return self._target().flush()
        except Exception:
            pass

    def isatty(self):
        try:
            return bool(self._target().isatty())
        except Exception:
            return False

    def __getattr__(self, name):
        return getattr(self._target(), name)


_STDOUT_ROUTER_INSTALL_LOCK = threading.Lock()


# Tail of the sandbox's stdout kept on a failed run and shown to the retry.
# Enough for a couple of frame previews; bounded so a print-in-a-loop cannot
# flood the codegen prompt.
FAILURE_STDOUT_TAIL_CHARS = 2000
# How much of a fixable query error (duckdb_guard.DuckdbQueryError) the
# planner gets; other query errors keep their first 200 characters.
FIXABLE_QUERY_ERROR_MAX_CHARS = 2000


def _attach_partial_stdout(exc: BaseException, buffer: "io.StringIO") -> None:
    """Best-effort: stash the tail of what the failed code printed on the
    exception as `captured_stdout`. Never raises — the original error is the
    thing the caller cares about."""
    try:
        text = buffer.getvalue()
    except ValueError:  # already closed
        return
    if not text:
        return
    with contextlib.suppress(Exception):
        exc.captured_stdout = text[-FAILURE_STDOUT_TAIL_CHARS:]


def _scrub_exception(exc: BaseException, redact) -> None:
    """Replace secret values in an exception's message and captured output,
    in place. Never raises."""
    with contextlib.suppress(Exception):
        exc.args = tuple(redact(a) if isinstance(a, str) else a for a in (exc.args or ()))
    for attr in ("captured_stdout", "stdout", "stderr", "message", "detail"):
        with contextlib.suppress(Exception):
            value = getattr(exc, attr, None)
            if isinstance(value, str):
                setattr(exc, attr, redact(value))
    with contextlib.suppress(Exception):
        if exc.__cause__ is not None:
            _scrub_exception(exc.__cause__, redact)


def _scrub_value(value, redact):
    """``value`` with secret values replaced in strings at any depth: a cell
    may hold a list or a dict (a parsed JSON response), keys included."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {(redact(k) if isinstance(k, str) else k): _scrub_value(v, redact) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return type(value)(_scrub_value(v, redact) for v in value)
    if isinstance(value, bytes):
        try:
            return redact(value.decode("utf-8")).encode("utf-8")
        except UnicodeDecodeError:
            return value
    return value


def _scrub_result(df, output_log, redact):
    """A run's frame and printed output with secret values replaced: in every
    text or structured cell, in the column names and in the index labels, with
    or without rows. This runs before the frame is profiled for the chart
    model or saved as a step, which is where a value would otherwise leak."""
    if isinstance(output_log, str):
        output_log = redact(output_log)
    if isinstance(df, pd.DataFrame):
        attrs = dict(df.attrs)
        df = df.copy()
        for position in range(df.shape[1]):
            column = df.iloc[:, position]
            if column.dtype == object or str(column.dtype) in ("string", "str", "category"):
                df.isetitem(position, column.map(lambda v: _scrub_value(v, redact)))
        df.columns = [_scrub_value(c, redact) for c in df.columns]
        if df.index.dtype == object or str(df.index.dtype) in ("string", "str"):
            df.index = [_scrub_value(i, redact) for i in df.index]
        df.attrs.update(_scrub_value(attrs, redact))
    return df, output_log


def format_execution_failure(exc: BaseException, message: str, allow_llm_see_data: bool = True) -> str:
    """The error text a retry sees for a failed execution: the message, then
    the tail of what the code printed before it raised (when there is any).
    Kept separate from the UI-facing message so the chat shows the error and
    the codegen prompt gets the evidence.

    When the organization hides data from the model, what the code printed
    is left out (it is usually data), and the error's own text stops where it
    names a value, unless its type only names structure (data_visibility)."""
    if not allow_llm_see_data:
        # Generated code runs in the sandbox, which re-raises its error as a
        # SandboxExecutionError carrying the original type name and message.
        type_name = getattr(exc, "exc_type", None) or type(exc).__name__
        raw = getattr(exc, "message", None) if getattr(exc, "exc_type", None) else str(exc)
        if names_only_structure(type_name, raw or ""):
            return message
        if raw and raw in message:
            return message.replace(raw, cut_before_value(raw))
        return cut_before_value(message)
    partial = getattr(exc, "captured_stdout", "") or ""
    if not partial:
        return message
    return f"{message}\n<stdout_before_failure>\n{partial.rstrip()}\n</stdout_before_failure>"


def _stdout_router() -> _ThreadLocalStdoutRouter:
    """Return the installed router, installing it idempotently.

    Re-checks sys.stdout each call: test harnesses (pytest capsys) and some
    servers swap sys.stdout at runtime; wrapping the current object keeps
    their capture working (writes fall through to it when no buffer bound).
    """
    with _STDOUT_ROUTER_INSTALL_LOCK:
        current = sys.stdout
        if isinstance(current, _ThreadLocalStdoutRouter):
            return current
        router = _ThreadLocalStdoutRouter(current)
        sys.stdout = router
        return router
from app.schemas.organization_settings_schema import OrganizationSettingsConfig, FeatureState
from app.data_sources import query_concurrency
from app.data_sources import query_executions
from app.data_sources import query_tag
from app.services.usage_policy_service import UsageLimitContext
from app.ai.code_execution.client_profiles import GuardProfile, family_name, guard_profile
from app.ai.code_execution.sql_guard import ReadOnlyViolation, ensure_read_only
from app.ai.code_execution.table_scope import TableScopeViolation, enforce_table_scope
from app.ai.code_execution.duckdb_guard import DuckdbQueryError
from app.ai.code_execution import query_cost
from app.ai.code_execution.query_cost import QueryCostError
from app.services.connection_rate_limit_service import connection_rate_limit_service
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from app.ai.context.builders.code_context_builder import CodeContextBuilder
from app.ai.schemas.codegen import CodeGenContext, CodeGenRequest
from app.ai.code_execution.loadables import extract_loadable_refs
from app.core.otel import get_tracer
from opentelemetry.trace import StatusCode
from app.errors.app_error import AppError
from app.errors.codes import ErrorCode
from app.errors.redact import describe_for_log

# Hard fallback when neither connection nor org settings define a value.
DEFAULT_QUERY_TIMEOUT_SECONDS = 60

# ToolRunner treats a quiet tool stream as stalled after 180 seconds.  Some
# healthy warehouse drivers block synchronously for almost that long without
# producing rows or logs, so generated-code work emits a non-timing progress
# pulse well below that boundary.  The same wrapper covers every caller of the
# shared executor (inspect_data, create_data, write_csv, and MCP variants).
_EXECUTION_HEARTBEAT_INTERVAL_S = 30.0


def _stop_requested(sigkill_event) -> bool:
    """True once the user pressed Stop on the run this work belongs to."""
    return bool(sigkill_event is not None and hasattr(sigkill_event, "is_set") and sigkill_event.is_set())


def _slot_wait_event(status: Dict[str, Any], attempt: int) -> Dict[str, Any]:
    """Progress event for a query waiting for a free slot on its connection."""
    return {"type": "progress", "payload": {
        "stage": "waiting_for_slot",
        "attempt": attempt,
        "connection_name": status.get("connection_name"),
        "running": status.get("running"),
        "queued_ahead": status.get("queued_ahead"),
        "limit": status.get("limit"),
        "timing": False,
    }}


async def _await_with_progress_heartbeat(awaitable, *, stage: str, attempt: int, sigkill_event=None,
                                         status_probe=None, progress_probe=None):
    """Stream stage-preserving heartbeats until ``awaitable`` completes.

    The private ``_result`` event is consumed inside StreamingCodeExecutor and
    never crosses the tool boundary.  Cancelling/closing the outer tool stream
    also cancels the in-flight codegen/query task so a timeout cannot orphan
    expensive warehouse work in this process.

    A Stop (``sigkill_event`` set) cancels the in-flight task the same way and
    ends the stream without a ``_result`` event; the caller checks the event.
    Cancelling ``execute_code_async`` is what kills the sandbox child and asks
    the database to cancel the running statement — Stop only sets a flag, so
    without this race a query ran to completion after the user stopped it.

    ``status_probe`` (optional) returns the query's current wait for a
    connection slot (a dict) or None. A change is streamed at once as a
    ``waiting_for_slot`` progress event — and the original stage again when
    the wait ends — so the user sees "waiting: 4/4 running" instead of a
    query that looks stuck.

    ``progress_probe`` (optional) returns the latest structured progress of
    the running code (e.g. ``llm.*``: ``{"stage": "llm", "done", "total"}``)
    or None; each new value is streamed as a progress event, which also keeps
    the tool alive under the runner's idle timeout.
    """
    task = asyncio.ensure_future(awaitable)
    stop_task = (
        asyncio.ensure_future(sigkill_event.wait())
        if isinstance(sigkill_event, asyncio.Event)
        else None
    )
    interval = max(0.001, float(_EXECUTION_HEARTBEAT_INTERVAL_S))
    poll = min(interval, 0.5) if (status_probe is not None or progress_probe is not None) else interval
    last_beat = _time.monotonic()
    last_status = None
    last_progress = None
    try:
        while True:
            waiters = {task} if stop_task is None else {task, stop_task}
            done, _ = await asyncio.wait(
                waiters, timeout=poll, return_when=asyncio.FIRST_COMPLETED
            )
            if task in done:
                yield {"type": "_result", "value": task.result()}
                return
            if stop_task is not None and stop_task in done:
                return
            if progress_probe is not None:
                try:
                    prog = progress_probe()
                except Exception:
                    prog = None
                if prog and prog is not last_progress:
                    last_progress = prog
                    finished = prog.get("done", 0) >= prog.get("total", 0)
                    yield {"type": "progress", "payload": {**prog, "attempt": attempt, "timing": False}}
                    if finished:
                        # The llm call is over; the rest of the code runs on:
                        # show the stage again rather than a finished count.
                        yield {"type": "progress", "payload": {"stage": stage, "attempt": attempt, "timing": False}}
                    last_beat = _time.monotonic()
                    continue
            if status_probe is not None:
                try:
                    status = status_probe()
                except Exception:
                    status = None
                if status != last_status:
                    last_status = dict(status) if isinstance(status, dict) else status
                    if status:
                        yield _slot_wait_event(status, attempt)
                    else:
                        yield {"type": "progress", "payload": {"stage": stage, "attempt": attempt, "timing": False}}
                    last_beat = _time.monotonic()
                    continue
            if _time.monotonic() - last_beat < interval:
                continue
            last_beat = _time.monotonic()
            if last_status:
                # Still waiting for a slot: the heartbeat repeats that, so the
                # stage shown does not flip back to "executing".
                event = _slot_wait_event(last_status, attempt)
                event["payload"]["heartbeat"] = True
                yield event
                continue
            yield {
                "type": "progress",
                "payload": {
                    "stage": stage,
                    "attempt": attempt,
                    "heartbeat": True,
                    "timing": False,
                },
            }
    finally:
        pending = [t for t in (task, stop_task) if t is not None and not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

_tracer = get_tracer(__name__)

import logging
from sqlalchemy.exc import OperationalError

logger = logging.getLogger(__name__)


def _is_sqlite_lock_error(exc: Exception) -> bool:
    """True for SQLite's single-writer lock timeout (dev/sandbox databases)."""
    if not isinstance(exc, OperationalError):
        return False
    message = str(exc).lower()
    return "database is locked" in message or "database table is locked" in message

# Dedicated thread pool for user code execution.
# Keeps code-exec threads isolated from the default asyncio executor so that
# stuck DB/network calls in generated code cannot starve other server operations.
# When all workers are occupied, new submissions queue; the idle-timeout in the
# tool runner will cancel queued futures (via Future.cancel()) before they start,
# preventing unbounded queue growth.
_CODE_EXEC_POOL = ThreadPoolExecutor(
    max_workers=min(8, (os.cpu_count() or 4) * 2),
    thread_name_prefix="bow_code_exec",
)


# =============================================================================
# Security Exceptions
# =============================================================================

class CodeSecurityError(Exception):
    """Base exception for code security violations."""
    pass


class UnsafePythonError(CodeSecurityError):
    """Raised when Python code contains dangerous constructs."""
    pass


class UnsafeSQLError(CodeSecurityError):
    """Raised when SQL query contains dangerous operations."""
    pass


class TableAccessError(CodeSecurityError):
    """Raised when SQL reads a table that is not activated for the agent, or
    when the tables it reads cannot be verified (see table_scope).

    Terminal for this code attempt: if generated code catches it and carries
    on, the attempt still fails as a security violation (see
    _raise_if_a_refusal_was_caught).
    The planner may explain the refusal and continue other permitted work.

    `refused_by` is "connection" when the connection's own table list
    refused it (a file connection), not the agent's table selection, and
    "unknown_table" when no table of the agent, enabled or not, has the name.
    """
    terminal_execution_error = True
    refused_by: Optional[str] = None


class QueryStillRunningError(Exception):
    """The same statement timed out earlier on this connection and its call
    to the source has not returned: it is still running there. Sending it
    again would put a second copy next to the first, so nothing is sent."""

    def __init__(self):
        super().__init__(
            "This exact query timed out earlier on this connection and is still running on "
            "the database, so it was not sent again: another copy would add to the load "
            "there. Do not rerun it. Write a cheaper query instead (a narrower filter, fewer "
            "joins, or several smaller queries), or tell the user to try again once the "
            "first one has finished."
        )


# Statements whose timed-out call is still running at the source, by
# (connection, statement digest) -> the abandoned thread. Per process: a retry
# inside one run always lands here, a refresh served by another worker does
# not (the connection's concurrency limit still bounds those).
_STILL_RUNNING_LOCK = threading.Lock()
_STILL_RUNNING: Dict[Tuple[str, str], threading.Thread] = {}


def _statement_digest(statement: str) -> str:
    # The exact text: whitespace inside a literal ('A  B' vs 'A B') makes a
    # different statement, so nothing is normalized.
    return hashlib.sha256(statement.encode("utf-8", "replace")).hexdigest()


def _note_still_running(connection: str, statement: Any, thread: threading.Thread) -> None:
    if not isinstance(statement, str):
        return
    with _STILL_RUNNING_LOCK:
        for key in [k for k, t in _STILL_RUNNING.items() if not t.is_alive()]:
            del _STILL_RUNNING[key]
        _STILL_RUNNING[(connection, _statement_digest(statement))] = thread


def _is_still_running(connection: str, statement: Any) -> bool:
    if not isinstance(statement, str):
        return False
    key = (connection, _statement_digest(statement))
    with _STILL_RUNNING_LOCK:
        thread = _STILL_RUNNING.get(key)
        if thread is None:
            return False
        if thread.is_alive():
            return True
        del _STILL_RUNNING[key]
        return False


class QueryTimeoutError(AppError):
    """Raised when a wrapped client.execute_query exceeds its wall-clock budget.

    Caught by the surrounding exception handler in generate_and_execute_stream_v2
    and surfaced to the planner via captured_timings -> observation.db_message.
    The underlying DB query may keep running on the server until the connection
    is closed; we just stop waiting for it.
    """

    def __init__(
        self,
        timeout_seconds: int,
        sql: Optional[str] = None,
        cancellation: Optional[str] = None,
    ) -> None:
        from app.data_sources.query_cancellation import cancellation_failed

        # A failed stop goes first: it is the fact that changes what to do
        # next, and recorded errors are truncated from the end.
        still_running = cancellation_failed(cancellation)
        message = ""
        if still_running:
            detail = cancellation.split(":", 1)[-1].strip() if cancellation else ""
            message = (
                f"BOW could not stop this query on the database ({detail}), so it "
                "may still be running there and holding locks. Do not rerun the "
                "same query: each retry adds another copy on the source. "
            )
        message += (
            f"Query exceeded {timeout_seconds}s timeout. "
            f"Run multiple smaller queries instead of one large scan — "
            f"each execute_query call gets its own {timeout_seconds}s budget. "
            "Limit rows with the source's own syntax (LIMIT, or TOP n on SQL Server "
            "and Teradata), narrower filters, or aggregation."
        )
        super().__init__(
            ErrorCode.QUERY_TIMEOUT,
            message,
            status_code=408,
            params={"timeout_seconds": int(timeout_seconds)},
        )
        self.timeout_seconds = int(timeout_seconds)
        self.sql = sql
        self.cancellation = cancellation
        self.source_still_running = still_running


class SwallowedQueryError(AppError):
    """Raised when a query failed but the generated code returned an empty frame.

    Generated code that wraps `execute_query` in `try/except` and falls back to
    an empty DataFrame turns a hard failure into a successful-looking 0-row
    answer: the step is marked `success`, the retry loop never fires, and the
    widget renders correct-looking headers over no data. Worse, the step is then
    recorded as a successful use of those tables (`emit_table_usage_*` reads
    `step.status`), so the broken code becomes a "similar successful snippet"
    fed back into later codegen for the same tables.

    The prompts ask the model not to do this, but a prompt cannot be relied on
    to hold. This makes the swallow structurally impossible: the wrapper already
    records every failed query in `captured_timings`, so an empty result plus a
    failed query is caught here and raised, feeding the real error back into the
    retry loop.

    Deliberate trade-off: code that legitimately recovers from a failed query
    and then legitimately returns zero rows is also caught. That is the correct
    bias — when a query has failed, an empty result cannot be distinguished from
    a broken one, and a retry costs less than silently reporting "no data".
    """

    def __init__(self, errors: List[str]) -> None:
        detail = "; ".join(errors[:3])
        message = (
            "A query failed but the code returned an empty DataFrame instead of "
            f"letting the error surface. Underlying error(s): {detail}. "
            "Do NOT wrap execute_query in try/except that falls back to an empty "
            "DataFrame — fix the failing call so the query actually runs."
        )
        super().__init__(
            ErrorCode.QUERY_FAILED_SILENTLY,
            message,
            status_code=422,
            params={"query_errors": list(errors[:3])},
        )
        self.errors = list(errors)
        # The reason of an access-rule refusal among them, if any (the
        # text after "Refused by access rules: "), safe to show the reader.
        self.access_refusal: Optional[str] = None


def _access_refusal_reason(exc: BaseException) -> Optional[str]:
    """The reason of an access rule's refusal (PolicyRefusal), else None."""
    from app.data_sources.fabric_company_rls import PolicyRefusal
    return exc.reason if isinstance(exc, PolicyRefusal) else None


def resolve_query_timeout(client, organization_settings) -> int:
    """Per-connection timeout resolution.

    Connection.config['query_timeout_seconds'] (stashed onto the client as
    `_bow_connection_query_timeout`) wins. Otherwise the org default; otherwise
    the hard fallback. A connection setting can only tighten the budget — values
    <= 0 are ignored at every layer.
    """
    conn_value = getattr(client, "_bow_connection_query_timeout", None)
    if isinstance(conn_value, (int, float)) and conn_value > 0:
        return int(conn_value)
    if organization_settings is not None:
        try:
            org_cfg = organization_settings.get_config("query_timeout_seconds")
            org_value = org_cfg.value if hasattr(org_cfg, "value") else org_cfg
            if isinstance(org_value, (int, float)) and org_value > 0:
                return int(org_value)
        except Exception:
            pass
    return DEFAULT_QUERY_TIMEOUT_SECONDS


# =============================================================================
# AST-based Python Code Validation
# =============================================================================

# Modules that should never be imported
# read_text / loadables / generate_df helpers live in sandbox.namespace so the
# sandbox child can import them without pulling in this module.

FORBIDDEN_MODULES = frozenset({
    'os', 'subprocess', 'sys', 'shutil', 'importlib', 'builtins',
    'code', 'pty', 'socket', 'requests', 'urllib', 'urllib3', 'http',
    'httpx', 'aiohttp', 'httplib2', 'curl_cffi', 'ftplib',
    'telnetlib', 'smtplib', 'poplib', 'imaplib', 'nntplib',
    'multiprocessing', 'threading', 'concurrent', 'asyncio',
    'ctypes', 'cffi', 'pickle', 'shelve', 'marshal',
    'tempfile', 'pathlib', 'glob', 'fnmatch',
    'signal', 'resource', 'sysconfig', 'platform',
    'webbrowser', 'antigravity', 'this',
    # joblib.dump/load serialize straight to a filesystem path (and unpickle on
    # load), which would sidestep the `open`/`pickle` bans. scikit-learn's own
    # internal joblib use is unaffected — the AST check only sees model code.
    'joblib',
})

# Built-in functions that should never be called
FORBIDDEN_BUILTINS = frozenset({
    'eval', 'exec', 'compile', 'open', 'input',
    '__import__', 'globals', 'locals', 'vars',
    'getattr', 'setattr', 'delattr', 'hasattr',
    'breakpoint', 'exit', 'quit',
    'memoryview', 'bytearray',
})

# Library entry points that read straight off the filesystem. `open` is already
# forbidden, but pandas/numpy/pyarrow implement their own IO and never call it,
# so a hardcoded path would otherwise sidestep every data-access boundary.
#
# These readers are ALSO the sanctioned way to read uploaded files
# (`pd.read_excel(excel_files[0].path)` — see coder._file_access_rules), so the
# call itself must stay legal. Only a **literal** path is rejected: a real
# uploaded file always arrives as `excel_files[i].path`, never as a string the
# model typed out.
_FILE_IO_NAMESPACES = frozenset({'pd', 'pandas', 'np', 'numpy', 'pa', 'pyarrow', 'duckdb'})
FORBIDDEN_FILE_READERS = frozenset({
    'read_parquet', 'read_csv', 'read_json', 'read_excel', 'read_table',
    'read_feather', 'read_orc', 'read_hdf', 'read_pickle', 'read_sas',
    'read_stata', 'read_spss', 'read_fwf', 'read_html', 'read_xml',
    'load', 'fromfile', 'loadtxt', 'genfromtxt', 'memmap',
    'connect', 'read_csv_auto', 'read_ndjson',
})

# Attribute access patterns that indicate sandbox escape attempts
FORBIDDEN_ATTRIBUTES = frozenset({
    '__class__', '__bases__', '__mro__', '__subclasses__',
    '__globals__', '__code__', '__closure__', '__func__',
    '__self__', '__dict__', '__builtins__', '__import__',
    '__loader__', '__spec__', '__path__', '__file__',
    '__cached__', '__annotations__',
})

# Private and dunder attributes are blocked wholesale below (an escape hides in
# the ones nobody thought to enumerate), but a few are pure, safe reads that
# generated code legitimately needs. `__name__` is one: FORBIDDEN_ATTRIBUTES
# lists `__class__` and deliberately omits it, and the coder prompt mandates
# `type(model).__name__` (never `model.__class__.__name__`) for branching on
# estimator kind. It evaluates to a plain string and exposes no object graph.
ALLOWED_PRIVATE_ATTRIBUTES = frozenset({'__name__'})


# Modules that exist only to train models. They are not a security risk, so
# they are NOT in FORBIDDEN_MODULES; they are gated by the organization's
# `enable_ml_training` setting instead (see ml_training_settings) and
# rejected at validation time when that is off, so a disabled workspace fails
# fast with a clear reason rather than mid-execution.
ML_TRAINING_MODULES = frozenset({'sklearn', 'scipy'})

# Default and floor for `ml_training_row_limit` — the row count the coder
# prompt tells generated code to sample down to before fitting.
ML_TRAINING_ROW_LIMIT_DEFAULT = 50_000
ML_TRAINING_ROW_LIMIT_MIN = 1_000


def ml_training_settings(organization_settings) -> Tuple[bool, int]:
    """Return ``(enabled, row_limit)`` for scikit-learn use in generated code.

    Both come from org settings (`enable_ml_training`, default on;
    `ml_training_row_limit`, default 50,000, floored at 1,000 so an edited
    value can't make every fit degenerate). ``None`` settings — unit tests,
    legacy callers — get the defaults.
    """
    enabled, row_limit = True, ML_TRAINING_ROW_LIMIT_DEFAULT
    if organization_settings is None:
        return enabled, row_limit
    try:
        cfg = organization_settings.get_config("enable_ml_training")
        if cfg is not None:
            enabled = bool(getattr(cfg, "value", True))
    except Exception:
        pass
    try:
        cfg = organization_settings.get_config("ml_training_row_limit")
        val = int(getattr(cfg, "value", row_limit) or row_limit)
        row_limit = max(ML_TRAINING_ROW_LIMIT_MIN, val)
    except Exception:
        pass
    return enabled, row_limit


class CodeSecurityVisitor(ast.NodeVisitor):
    """AST visitor that checks for dangerous code patterns."""

    def __init__(self, extra_forbidden_modules: FrozenSet[str] = frozenset(),
                 allow_procedure_calls: bool = False):
        self.errors: List[str] = []
        # With a connection that runs enabled procedures in the run, a string
        # may hold EXEC: the read-only guard decides on the final text, per
        # connection (procedure_calls). Every other pattern still applies.
        self._sql_in_string = (_FORBIDDEN_SQL_IN_STRING_REGEX_NO_EXEC if allow_procedure_calls
                               else _FORBIDDEN_SQL_IN_STRING_REGEX)
        # Org-gated modules (ML_TRAINING_MODULES when training is off) join
        # the static denylist for this validation only.
        self.forbidden_modules = FORBIDDEN_MODULES | frozenset(extra_forbidden_modules)
        self._gated = frozenset(extra_forbidden_modules)

    def _import_error(self, shown: str, module_name: str) -> str:
        if module_name in self._gated:
            return (f"Forbidden import: '{shown}' — machine-learning training "
                    "(scikit-learn/scipy) is disabled for this organization; "
                    "use pandas/numpy instead")
        return f"Forbidden import: '{shown}'"

    def visit_Import(self, node: ast.Import):
        for alias in node.names:
            module_name = alias.name.split('.')[0]
            if module_name in self.forbidden_modules:
                self.errors.append(self._import_error(alias.name, module_name))
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom):
        if node.module:
            module_name = node.module.split('.')[0]
            if module_name in self.forbidden_modules:
                self.errors.append(self._import_error(f"from {node.module}", module_name))
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call):
        # Check for forbidden built-in calls like eval(), exec(), open()
        if isinstance(node.func, ast.Name):
            if node.func.id in FORBIDDEN_BUILTINS:
                self.errors.append(f"Forbidden function call: '{node.func.id}()'")

        # Check for __import__('os') style calls
        if isinstance(node.func, ast.Name) and node.func.id == '__import__':
            self.errors.append("Forbidden function call: '__import__()'")

        # Reading a HARDCODED path through an injected library. `open` is
        # already banned, but pandas/numpy do their own IO and never touch it,
        # so `pd.read_parquet('/app/uploads/...')` would otherwise sidestep
        # every data-access boundary the app enforces. Accelerated artifacts
        # are encrypted (so this is depth, not the boundary itself), but the
        # attempt should fail loudly rather than quietly return something.
        #
        # Reading an UPLOADED file with the same functions stays legal, because
        # its path arrives as `excel_files[i].path` rather than a literal.
        if isinstance(node.func, ast.Attribute):
            base = node.func.value
            base_name = base.id if isinstance(base, ast.Name) else None
            if base_name in _FILE_IO_NAMESPACES and node.func.attr in FORBIDDEN_FILE_READERS:
                first_arg = node.args[0] if node.args else None
                is_literal_path = isinstance(first_arg, ast.Constant) and isinstance(
                    first_arg.value, str
                )
                is_fstring_path = isinstance(first_arg, ast.JoinedStr)
                if is_literal_path or is_fstring_path:
                    self.errors.append(
                        f"Forbidden file read: '{base_name}.{node.func.attr}()' with a "
                        f"hardcoded path — read uploaded files via "
                        f"excel_files[i].path and source data via ds_clients"
                    )

        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute):
        # Check for direct access to forbidden attributes like obj.__class__
        if node.attr in FORBIDDEN_ATTRIBUTES or (
            node.attr.startswith("_") and node.attr not in ALLOWED_PRIVATE_ATTRIBUTES
        ):
            self.errors.append(f"Forbidden attribute access: '{node.attr}'")
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant):
        # Check string literals for dangerous SQL operations. Uses the
        # structural regex so prose like "create a chart" or "update the
        # description" isn't flagged — we only match keywords that appear in
        # real SQL context (CREATE TABLE, DELETE FROM, UPDATE x SET, ...).
        if isinstance(node.value, str) and len(node.value) > 5:
            match = self._sql_in_string.search(node.value)
            if match:
                snippet = node.value[:50].replace('\n', ' ')
                self.errors.append(
                    f"Forbidden SQL operation '{match.group()}' in string: \"{snippet}...\""
                )
        self.generic_visit(node)

    def visit_JoinedStr(self, node: ast.JoinedStr):
        # Check f-string parts for dangerous SQL using the same structural
        # regex — prose inside f-strings shouldn't trip the validator either.
        for part in node.values:
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                match = self._sql_in_string.search(part.value)
                if match:
                    snippet = part.value[:50].replace('\n', ' ')
                    self.errors.append(
                        f"Forbidden SQL operation '{match.group()}' in f-string: \"{snippet}...\""
                    )
        self.generic_visit(node)


def validate_python_code(code: str, extra_forbidden_modules: FrozenSet[str] = frozenset(),
                         allow_procedure_calls: bool = False) -> None:
    """
    Validate Python code for security issues using AST analysis.

    ``extra_forbidden_modules`` adds org-gated modules (e.g. ML_TRAINING_MODULES
    when `enable_ml_training` is off) to the static denylist for this call.
    ``allow_procedure_calls``: a client in the run may run enabled stored
    procedures, so EXEC in a string is left to the read-only guard.

    Raises:
        UnsafePythonError: If the code contains dangerous constructs.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        # Let syntax errors pass through - they'll fail at exec() time
        # with a more descriptive error
        return

    visitor = CodeSecurityVisitor(extra_forbidden_modules=extra_forbidden_modules,
                                  allow_procedure_calls=allow_procedure_calls)
    visitor.visit(tree)

    if visitor.errors:
        raise UnsafePythonError(
            f"Code contains forbidden constructs: {'; '.join(visitor.errors)}"
        )


# =============================================================================
# SQL Query Validation
# =============================================================================

# SQL keywords that indicate write/modify operations
FORBIDDEN_SQL_PATTERNS = [
    r'\bINSERT\b',
    r'\bUPDATE\b',
    r'\bDELETE\b',
    r'\bDROP\b',
    r'\bTRUNCATE\b',
    r'\bALTER\b',
    r'\bCREATE\b',
    r'\bGRANT\b',
    r'\bREVOKE\b',
    r'\bEXEC\b',
    r'\bEXECUTE\b',
    r'\bMERGE\b',
    r'\bCALL\b',
    r'\bREPLACE\b',
    r'\bLOAD\b',
    r'\bINTO\s+OUTFILE\b',
    r'\bINTO\s+DUMPFILE\b',
]

# Pre-compile regex for performance
_FORBIDDEN_SQL_REGEX = re.compile(
    '|'.join(FORBIDDEN_SQL_PATTERNS),
    re.IGNORECASE
)

# Structural SQL-write patterns — used when scanning Python string literals so
# prose like "the user wants to create a chart" or "delete outdated rows from
# the description" doesn't trigger the bare-verb match above. Each pattern
# requires the keyword to sit next to a syntactic partner that real SQL always
# has (TABLE/VIEW/INTO/FROM/SET/...), which prose basically never does.
_EXEC_IN_STRING_PATTERN = r'\bEXEC(UTE)?\s+(\w+\.)*\w+'
_FORBIDDEN_SQL_IN_STRING_PATTERNS = [
    r'\bCREATE\s+(OR\s+REPLACE\s+)?(TEMP(ORARY)?\s+)?(TABLE|VIEW|INDEX|DATABASE|SCHEMA|FUNCTION|PROCEDURE|TRIGGER|SEQUENCE|ROLE|USER|MATERIALIZED)\b',
    r'\bDROP\s+(TABLE|VIEW|INDEX|DATABASE|SCHEMA|FUNCTION|PROCEDURE|TRIGGER|SEQUENCE|COLUMN|CONSTRAINT|ROLE|USER)\b',
    r'\bALTER\s+(TABLE|VIEW|INDEX|DATABASE|SCHEMA|COLUMN|SEQUENCE|ROLE|USER)\b',
    r'\bTRUNCATE\s+(TABLE\s+)?\w+',
    r'\bINSERT\s+INTO\b',
    r'\bUPDATE\s+[\w.`"\[\]]+(\s+AS\s+\w+|\s+\w+)?\s+SET\b',
    r'\bDELETE\s+FROM\b',
    r'\bMERGE\s+INTO\b',
    r'\bREPLACE\s+INTO\b',
    r'\bGRANT\s+[\w,\s*]+\s+ON\b',
    r'\bREVOKE\s+[\w,\s*]+\s+(ON|FROM)\b',
    _EXEC_IN_STRING_PATTERN,
    r'\bCALL\s+\w+\s*\(',
    r'\bLOAD\s+DATA\b',
    r'\bINTO\s+OUTFILE\b',
    r'\bINTO\s+DUMPFILE\b',
]
_FORBIDDEN_SQL_IN_STRING_REGEX = re.compile(
    '|'.join(_FORBIDDEN_SQL_IN_STRING_PATTERNS),
    re.IGNORECASE,
)
_FORBIDDEN_SQL_IN_STRING_REGEX_NO_EXEC = re.compile(
    '|'.join(p for p in _FORBIDDEN_SQL_IN_STRING_PATTERNS if p is not _EXEC_IN_STRING_PATTERN),
    re.IGNORECASE,
)


def _is_result_sets(result: Any) -> bool:
    """A procedure call's result: a list of DataFrames, one per result set."""
    return isinstance(result, list) and all(isinstance(r, pd.DataFrame) for r in result)


def _result_rows(result: Any) -> Optional[int]:
    """Rows a query returned: for result sets, the rows of all of them."""
    if _is_result_sets(result):
        return sum(len(r) for r in result)
    return len(result) if hasattr(result, '__len__') else None


def _result_sets_notice(result: Any) -> Optional[str]:
    """For a procedure call that returned several result sets: what came
    back, so the planner does not present one of them as the whole output
    (it reaches the observation as a data notice)."""
    if not _is_result_sets(result) or len(result) < 2:
        return None
    sets = "; ".join(
        f"[{i}] {len(r)} rows: {', '.join(map(str, list(r.columns)[:8]))}{', ...' if len(r.columns) > 8 else ''}"
        for i, r in enumerate(result)
    )
    return (
        f"The procedure call returned {len(result)} result sets: {sets}. A step shows one table; "
        "if the user asked for the procedure's output, show every result set (one step per result "
        "set, each sending the same call and returning results[i]; the procedure does not run again)."
    )


def estimate_result_size_bytes(result: Any) -> int:
    """Best-effort size of the result payload exposed to generated code."""
    if result is None:
        return 0
    if _is_result_sets(result) and result:
        return sum(estimate_result_size_bytes(r) for r in result)
    if isinstance(result, bytes):
        return len(result)
    if isinstance(result, str):
        return len(result.encode("utf-8"))
    if isinstance(result, pd.DataFrame):
        try:
            return len(result.to_json(orient="records", date_format="iso").encode("utf-8"))
        except Exception:
            return int(result.memory_usage(deep=True).sum())
    try:
        return len(json.dumps(result, ensure_ascii=False, default=str).encode("utf-8"))
    except Exception:
        return sys.getsizeof(result)


def validate_sql_query(query: str) -> None:
    """
    Validate SQL query to ensure it's read-only.

    Raises:
        UnsafeSQLError: If the query contains write/modify operations.
    """
    if not isinstance(query, str):
        return

    match = _FORBIDDEN_SQL_REGEX.search(query)
    if match:
        raise UnsafeSQLError(
            f"SQL query contains forbidden operation: '{match.group()}'. "
            "Only SELECT queries are allowed."
        )


# =============================================================================
# Known DB-error remediation hints
# =============================================================================

# Some database errors are cryptic enough that the raw message alone doesn't
# tell the coder how to fix them, so it keeps regenerating the same broken
# query across retries. Each entry maps a case-insensitive signature found in
# the error text to an actionable hint appended to the retry feedback. Keep
# this list SHORT and high-signal — only errors where the fix is unambiguous.
_DB_ERROR_HINTS: List[Tuple[str, str]] = [
    (
        "ORA-12704",
        # Oracle character set mismatch: an expression combines national-charset
        # text (NVARCHAR2/NCHAR/NCLOB) with database-charset text (VARCHAR2/CHAR/
        # CLOB/a plain literal), usually across a UNION/UNION ALL, CASE/DECODE/
        # COALESCE/NVL, concatenation, or comparison.
        "Hint: ORA-12704 means the query combines text of two different Oracle "
        "character sets — a national-charset column (NVARCHAR2/NCHAR/NCLOB) mixed "
        "with a database-charset value (VARCHAR2/CHAR/CLOB or a plain 'literal'). "
        "This usually happens across a UNION/UNION ALL, CASE/DECODE/COALESCE/NVL, "
        "string concatenation (||), or comparison. Fix it by normalizing every "
        "text branch to ONE character set: wrap each NVARCHAR2/NCHAR column (and "
        "any mismatched literal) in TO_CHAR(...) so all branches share the "
        "database charset — e.g. SELECT TO_CHAR(a) ... UNION ALL SELECT TO_CHAR(b) ... "
        "Apply the conversion to EVERY branch of the offending expression, then retry."
    ),
    (
        # Trino / Starburst: the catalog or schema was not resolved. Almost
        # always a name the agent shortened or qualified with the wrong
        # catalog; the listing shows the exact form to use.
        "CATALOG_NOT_FOUND",
        "Hint: Trino could not find that catalog. Use the table names exactly as "
        "listed in the schema: schema.table for the session catalog, "
        "catalog.schema.table for any other indexed catalog."
    ),
    (
        "SCHEMA_NOT_FOUND",
        "Hint: Trino could not find that schema. Qualify the table as schema.table "
        "(or catalog.schema.table for another catalog) exactly as listed in the schema."
    ),
    (
        "TABLE_NOT_FOUND",
        "Hint: Trino could not find that table. Use the qualified name exactly as "
        "listed in the schema (schema.table, or catalog.schema.table for another "
        "catalog); identifiers are case-insensitive but the catalog and schema must match."
    ),
    (
        # Starburst built-in access control: the login's active role lacks a
        # grant. The agent cannot fix that, so say so instead of letting it
        # re-roll the query.
        "PERMISSION_DENIED",
        "Hint: the Trino / Starburst role this connection uses has no grant on that "
        "table. Choose another table from the listing; a missing grant or role must "
        "be fixed on the connection by an admin, not by rewriting the query."
    ),
]


def augment_db_error_hint(error_text: str) -> str:
    """Append a remediation hint when the error matches a known signature.

    Returns the error text unchanged when nothing matches. Reactive companion
    to the proactive guidance in each client's `description`: the hint rides
    the actual failure into the retry feedback, right next to the failing
    code, regardless of how the query was generated.
    """
    if not isinstance(error_text, str) or not error_text:
        return error_text
    haystack = error_text.upper()
    hints = [hint for signature, hint in _DB_ERROR_HINTS if signature.upper() in haystack]
    if not hints:
        return error_text
    return error_text + "\n" + "\n".join(hints)


# =============================================================================
# Query Capturing Wrapper (captures queries passed to execute_query)
# =============================================================================

# Sentinel for "no positional query was passed". Distinct from None so a client
# that legitimately receives None as its first argument is not misread.
_NO_QUERY = object()


def _describe_keyword_call(kwargs: dict) -> str:
    """A capture string for a keyword-only execute_query call.

    Clients whose query surface is not a statement string (Qlik's
    app/dimensions/measures hypercubes) still need something meaningful in
    captured_queries, the timing rows, and rate-limit/quota messages — this is
    what the UI shows as "the query" for that step.
    """
    try:
        body = json.dumps(kwargs, default=str, ensure_ascii=False)
    except Exception:
        body = repr(kwargs)
    return f"execute_query({body})"


@dataclass
class ResolvedCall:
    """A guarded client call reduced to one statement plus allowed keywords."""

    statement: Any
    kwargs: dict
    params: Optional[dict]
    profile: Optional[GuardProfile]


def _as_refusal(exc: Exception) -> Exception:
    """A violation raised inside a client, as the wrapper's own refusal type."""
    if isinstance(exc, TableScopeViolation):
        refusal = TableAccessError(str(exc))
        refusal.refused_by = getattr(exc, "refused_by", None)
    else:
        refusal = UnsafeSQLError(str(exc))
    if getattr(exc, "stored_content", False):
        refusal.stored_content = True
    return refusal


def _refuse_call(reason: str) -> UnsafeSQLError:
    """A refusal of the call's shape or options; the statement itself was not
    judged, so the message names only what is wrong with the call."""
    refusal = UnsafeSQLError(reason)
    refusal.call_shape = True
    return refusal


def _loggable_name(name) -> str:
    """A name generated code chose (an exception type, a keyword, a param),
    for a log line: kept only when it is a short identifier."""
    return name if isinstance(name, str) and name.isidentifier() and len(name) <= 100 else "<non-identifier>"


def _the_agent_wrote_what_was_refused(exc: BaseException) -> bool:
    """Whether a refusal judged text the agent wrote. A call's shape was not
    judged, and a search an admin stored (Splunk) is not the agent's text, so
    code that catches either of those and carries on is not stopped."""
    return not (getattr(exc, "call_shape", False) or getattr(exc, "stored_content", False))


def _check_bigquery_options(client, kwargs: dict) -> None:
    """Caller-supplied BigQuery cost options may only tighten the connection's.

    None is each option's own default in `BigqueryClient.execute_query`: the
    connection's setting applies, as when the keyword is left out. (0 is not
    that: to the client it means no cap.)"""
    value = kwargs.get("maximum_bytes_billed")
    if value is not None:
        cap = getattr(client, "maximum_bytes_billed", None)
        has_cap = type(cap) is int and cap > 0
        if type(value) is not int or value <= 0 or (has_cap and value > cap):
            raise _refuse_call(
                "maximum_bytes_billed must be a positive whole number"
                + (f" no larger than the connection's limit ({cap})." if has_cap else ".")
            )
    cache = kwargs.get("use_query_cache")
    if cache is not None and type(cache) is not bool:
        raise _refuse_call("use_query_cache must be True or False.")


def resolve_guarded_call(client, query, args: tuple, kwargs: dict) -> ResolvedCall:
    """Reduce any call shape on a guarded client to one statement.

    The statement is the client's own first `execute_query` parameter, passed
    positionally or by its name — never both, never with extra positionals.
    Every other keyword must be one the client's profile allows. The statement
    must be text (or a dict for clients that take envelopes). Anything else is
    refused with UnsafeSQLError, so nothing is sent.
    """
    profile = guard_profile(client)
    kwargs = dict(kwargs)
    params = None
    if profile is not None and profile.kind != "cypher":
        params = kwargs.pop("params", None)
    if profile is None:
        return ResolvedCall(statement=query, kwargs=kwargs, params=params, profile=None)

    name = None
    signature = _execute_query_signature(client)
    first = next(iter(signature.parameters.values()), None) if signature is not None else None
    if first is not None and first.kind in (
        inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD,
    ):
        name = first.name

    if query is _NO_QUERY:
        if name is None or name not in kwargs:
            raise _refuse_call("execute_query needs the query text as its first argument.")
        statement = kwargs.pop(name)
    else:
        if args or (name is not None and name in kwargs):
            raise _refuse_call("Pass exactly one query to execute_query.")
        statement = query

    unknown = sorted(k for k in kwargs if k not in profile.extra_kwargs)
    if unknown:
        raise _refuse_call(f"execute_query does not accept {', '.join(unknown)} for this data source.")
    if not (type(statement) is str or (profile.accepts_dict and type(statement) is dict)):
        raise _refuse_call(f"execute_query takes the query as text, not {type(statement).__name__}.")
    # Only BigQuery's profile allows these keywords, so only its calls get here with them.
    _check_bigquery_options(client, kwargs)
    return ResolvedCall(statement=statement, kwargs=kwargs, params=params, profile=profile)


def _execute_query_signature(client) -> Optional[inspect.Signature]:
    """The signature of `client.execute_query`, or None when it cannot be read."""
    try:
        return inspect.signature(client.execute_query)
    except (AttributeError, TypeError, ValueError):
        return None


def _native_params_capture(statement, params) -> str:
    """A statement with the params its client binds itself (Cypher's $name),
    captured as JSON text. Params JSON cannot write (an integer too long to
    write, keys of mixed types, a circular reference, nesting too deep, a
    value whose own text fails) are refused with the parameter error."""
    from app.ai.code_execution.query_params import _INT_TOO_LONG, ParamError

    try:
        return json.dumps({"query": statement, "params": params}, sort_keys=True, default=str, ensure_ascii=False)
    except Exception as e:
        if isinstance(e, ValueError) and "integer string conversion" in str(e):
            # Past Python's integer-to-text digit limit.
            raise ParamError(_INT_TOO_LONG) from None
        raise ParamError("params cannot be written as JSON") from None


def _params_not_rendered():
    """The refusal of params nothing renders: a keyword-only call, a statement
    that is not text, or params that are not a name -> value dict."""
    from app.ai.code_execution.query_params import ParamError

    return ParamError(
        "query parameters are rendered only into a query string passed as the first argument, "
        "with params as a dict of name -> value; pass the query as text")


def _passes_a_statement(client, query, args: tuple, kwargs: dict) -> bool:
    """Whether a call hands `client.execute_query` a statement: a value other
    than None, of any type, bound to a parameter that can be passed by
    position (however the caller passed it). A call the signature cannot
    bind, or a signature that cannot be read, counts as one. Only values that
    all go to keyword-only parameters or `**kwargs` do not."""
    signature = _execute_query_signature(client)
    if signature is None:
        return True
    try:
        bound = signature.bind(*(args if query is _NO_QUERY else (query, *args)), **kwargs)
    except TypeError:
        return True
    for name, value in bound.arguments.items():
        kind = signature.parameters[name].kind
        if kind == inspect.Parameter.VAR_POSITIONAL and value:
            return True
        if kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD) and value is not None:
            return True
    return False


def _sends_odata(client) -> bool:
    """Whether `client` builds an OData request (its declared renderer)."""
    from app.ai.code_execution.query_params import renderer_for

    renderer = renderer_for(client)
    return renderer is not None and renderer.name == "odata"


# The query options that bear on which rows an OData server returns. Only
# $filter and $apply restrict the top-level rows: a filter inside $expand
# restricts the expanded rows only, so $expand never binds. $apply binds only
# where the server applies it (see _odata_row_root).
_ODATA_ROW_OPTIONS = frozenset({"$filter", "$expand", "$apply"})
# A path segment that is a name and one key predicate: Orders('x'),
# Entity(KEY='x'). Group 1 is the predicate.
_ODATA_KEY_SEGMENT_RE = re.compile(r"[A-Za-z_][\w.]*(\([^()]*\))")


# Dotless i and dotted capital I, which casefold does not turn into 'i' but
# a server comparing names case-insensitively may.
_ODATA_TURKIC_I = str.maketrans({chr(0x131): "i", chr(0x130): "i"})


def _odata_option_name(name: str) -> str:
    """An option name as a server may read it: percent-decoded, trimmed,
    case folded (a dotless or dotted I read as 'i'), its '$' optional."""
    from urllib.parse import unquote_plus

    name = unquote_plus(name).strip().translate(_ODATA_TURKIC_I).casefold()
    return name if name.startswith("$") else "$" + name


def _odata_dot_segment(path: str) -> bool:
    """Whether the percent-decoded `path` has a '.' or '..' segment, split on
    '/' and '\\': a path the server may read differently from the client."""
    from urllib.parse import unquote

    return any(segment in (".", "..") for segment in re.split(r"[/\\]", unquote(path)))


def _odata_path_url(url: str) -> str:
    """The path and query of `url`, as requests' PreparedRequest.path_url."""
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    return (parts.path or "/") + ("?" + parts.query if parts.query else "")


def _odata_row_root(client) -> Tuple[Optional[str], bool, bool]:
    """The decoded URL path `client`'s data requests are made under (its
    configured service root), whether a key predicate in the path below it
    restricts rows, and whether $apply does. SAP Datasphere's parenthesised
    path segment holds the model's input parameters, not a row filter; it is
    the one client whose server applies $apply (Configuration Manager
    documents none, and Priority's client refuses it). None for a client
    this does not know: every request it sends reads as blank."""
    from urllib.parse import unquote, urlsplit

    from app.data_sources.clients.mecm_client import MecmClient
    from app.data_sources.clients.priority_erp_client import PriorityErpClient
    from app.data_sources.clients.sap_business_one_client import SapBusinessOneClient
    from app.data_sources.clients.sap_datasphere_client import SapDatasphereClient

    if isinstance(client, PriorityErpClient):
        return unquote(urlsplit(client.service_root).path).rstrip("/"), True, False
    if isinstance(client, SapBusinessOneClient):
        # $apply is not counted: a cross-join's own filter step is the only
        # $apply text this server documents, and its reach is not established.
        return unquote(urlsplit(client.service_root).path).rstrip("/"), True, False
    if isinstance(client, MecmClient):
        return unquote(urlsplit(client.base_url).path).rstrip("/"), True, False
    if isinstance(client, SapDatasphereClient):
        return unquote(client.consumption_path).rstrip("/"), False, True
    return None, False, False


def _odata_request_texts(path_url: str, root: Optional[str], keys: bool,
                         apply_binds: bool = False) -> Optional[List[str]]:
    """What the identity check reads of one OData request as it was sent
    (`path_url`: path and query, no fragment): only text that restricts the
    top-level rows. That is each key predicate in the decoded path below
    `root` (when `keys`; see _odata_row_root), then each $filter and (when
    `apply_binds`) $apply, split on '&' and '=' before percent-decoding, as
    the server reads them; never the root, entity set or model names, nor
    $expand. None for a request outside `root`; a path with a dot segment
    reads as blank. With `keys`, a key is read only from a path segment
    (split on '/' and '\\') that is a name and one predicate; any other
    segment holding a parenthesis makes the request read as blank.
    Only an option whose percent-decoded name is exactly '$filter' or
    '$apply' binds. A name a server may read as a row option in another
    spelling (_odata_option_name), or a row option given more than once,
    leaves no row option counted (the server may apply or ignore either).
    '+' in a value may read as a space or as itself, so when the two differ
    both texts are returned and each must bind. '%' and '#' are written back
    as %25 and %23: the captured text is OData text, which the check reads as
    the server percent-decodes it."""
    from collections import Counter
    from urllib.parse import unquote, unquote_plus

    from app.ai.code_execution.query_params import odata_written_back

    path, _, query = path_url.partition("?")
    if _odata_dot_segment(path):
        return [""]
    path = unquote(path)
    if root is None or not (path == root or path.startswith(root + "/")):
        return None
    key_text = ""
    for segment in re.split(r"[/\\]", path[len(root):]) if keys else ():
        if "(" not in segment and ")" not in segment:
            continue
        key = _ODATA_KEY_SEGMENT_RE.fullmatch(segment)
        if key is None:
            return [""]
        key_text += "/" + key.group(1)
    binding = {"$filter", "$apply"} if apply_binds else {"$filter"}
    pairs = [pair.partition("=") for pair in query.split("&")] if query else []
    rows = [(unquote(name), _odata_option_name(name), value) for name, _, value in pairs]
    rows = [(raw, loose, value) for raw, loose, value in rows if loose in _ODATA_ROW_OPTIONS]
    loose_counts = Counter(loose for _, loose, _ in rows)
    exact = all(raw == loose for raw, loose, _ in rows) and all(n == 1 for n in loose_counts.values())
    kept = [(raw, value) for raw, _, value in rows if raw in binding] if exact else []

    def text(decode) -> str:
        options = "&".join(name + "=" + odata_written_back(decode(value)) for name, value in kept)
        return odata_written_back(key_text) + ("?" + options if options else "")

    texts = [text(unquote)]
    if text(unquote_plus) != texts[0]:
        texts.append(text(unquote_plus))
    return texts


def _odata_next_page(url: str, first: str) -> bool:
    """Whether the request to `url` only continues the call's first request
    to `first`: the same endpoint (_same_endpoint: scheme, host, port and
    decoded path), and one option, a `$skiptoken`. A URL that does not
    parse is not a continuation."""
    from urllib.parse import urlsplit

    try:
        query = urlsplit(url).query
    except ValueError:
        return False
    return _same_endpoint(url, first) and "&" not in query and query.startswith("$skiptoken=")


def _same_endpoint(a: str, b: str) -> bool:
    """Whether two URLs name the same endpoint: scheme and host compared
    case-insensitively, the effective port, and the decoded path (an empty
    path is '/'). The query is not compared."""
    from urllib.parse import unquote, urlsplit

    def endpoint(url: str):
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        return (scheme, parts.hostname or "", parts.port or {"http": 80, "https": 443}.get(scheme),
                unquote(parts.path) or "/")

    try:
        return endpoint(a) == endpoint(b)
    except ValueError:  # a port that is not a number
        return False


class QueryCapturingClientWrapper:
    """Wrapper around a database client that captures all queries passed to execute_query.

    Works with any client that has an execute_query method (SQL, MongoDB, etc.).
    Optionally accumulates per-query wall-clock timing into captured_timings.
    Enforces a per-query wall-clock timeout: if the underlying call doesn't return
    in `query_timeout_seconds`, raises QueryTimeoutError. The orphan thread is left
    daemon so it doesn't block process exit; the DB-side query may continue until
    the connection is closed.
    """

    def __init__(
        self,
        original_client,
        captured_queries: List[str],
        captured_timings: List[dict],
        usage_context: Optional[UsageLimitContext] = None,
        client_key: Optional[str] = None,
        query_timeout_seconds: int = DEFAULT_QUERY_TIMEOUT_SECONDS,
        max_concurrent_queries: Optional[int] = None,
        captured_column_titles: Optional[Dict[str, Any]] = None,
        hide_values_in_errors: bool = False,
        query_tag_defaults: Optional[Dict[str, Any]] = None,
        query_attribution: Optional[Dict[str, Any]] = None,
        hold_heavy_queries: bool = False,
        judge_query_cost: bool = False,
    ):
        self._original = original_client
        # Set while the coder can still rewrite (the code loop's first pass):
        # a statement whose shape is heavy on the source (query_cost) is then
        # held back with the reason. Off for saved code that is re-run.
        self._hold_heavy_queries = bool(hold_heavy_queries)
        # The org's "Query cost check" switch. Off: no statement is judged,
        # held back or refused as still running.
        self._judge_query_cost = bool(judge_query_cost)
        # With "Allow LLM to see data" off, a recorded query error stops where
        # it names a value: the planner, history and compaction all read it.
        self._hide_values_in_errors = hide_values_in_errors
        self._captured_queries = captured_queries
        self._captured_timings = captured_timings
        self._captured_column_titles = captured_column_titles
        self._usage_context = usage_context
        self._client_key = client_key
        self._query_timeout_seconds = (
            int(query_timeout_seconds)
            if isinstance(query_timeout_seconds, (int, float)) and query_timeout_seconds > 0
            else DEFAULT_QUERY_TIMEOUT_SECONDS
        )
        # Set by _call_with_timeout when it asks the source to cancel; surfaced
        # on the timing entry so a timeout shows whether the query is still
        # running on the database or was actually stopped.
        self._last_cancel_outcome: Optional[str] = None
        self._active_query_thread: Optional[threading.Thread] = None
        self._active_query_lock = threading.Lock()
        # Set by cancel_active_query when the abort lands before the query
        # thread is running; the query path honours it once it is.
        self._abort_pending = False
        self._max_concurrent_queries = (
            int(max_concurrent_queries)
            if isinstance(max_concurrent_queries, (int, float)) and max_concurrent_queries > 0
            else query_concurrency.DEFAULT_MAX_CONCURRENT_QUERIES
        )
        # Who is behind this run's queries, for the source's query tag
        # (app/data_sources/query_tag.py). Snapshotted now, on the thread that
        # still has the run's context: the query itself runs on a timeout
        # thread (and, sandboxed, from an RPC thread) that inherits none.
        with query_tag.query_tag_defaults(**(query_tag_defaults or {})):
            self._query_tag = query_tag.current_query_tag()
        # The tool call / attempt numbers (and the live progress sink) for the
        # connection's query history, snapshotted for the same reason.
        self._attribution = {**query_executions.current_attribution(), **(query_attribution or {})}
        # Set when the run stops this query (Stop, tool timeout): its history
        # row then ends "cancelled" rather than "error".
        self._run_aborted = False

    def execute_query(self, query=_NO_QUERY, *args, **kwargs):
        """Intercept execute_query calls to capture the query string and wall-clock duration.

        `query` is optional because not every client's query surface is a
        statement string: the Qlik connectors take keyword arguments only
        (app=..., dimensions=..., measures=...), and their system prompts teach
        the agent that calling convention. Requiring a positional here made
        every such call die in the wrapper — before the client was reached —
        with "missing 1 required positional argument". For keyword-only calls
        the bookkeeping (capture, timings, rate limit, quotas) uses a
        synthesized description of the call instead.

        Parameterized queries: `execute_query(sql, params={...})` renders the
        `:name` placeholders into safe typed literals HERE — the one audited
        place values meet SQL — and the underlying client receives finished
        plain SQL through its unchanged interface. The captured query is the
        rendered text, so identity verification sees what actually ran.

        Clients the read-only guard knows (`client_profiles`, by type) are
        first reduced to one statement, whatever shape the call took
        (`resolve_guarded_call`); that statement is rendered, checked, captured
        and sent positionally. Shapes that cannot be reduced are refused.
        A connector the guard neither checks nor exempts
        (`client_profiles.classify`) is refused any statement, whatever its
        type and however it is passed (`_passes_a_statement`).
        """
        refusal: Optional[Exception] = None
        guarded = guard_profile(self._original) is not None
        if guarded:
            query, args, kwargs, capture, refusal = self._prepare_guarded(query, args, kwargs)
        else:
            query, capture, refusal, render_refused = self._prepare_unguarded(query, kwargs)
            # A refusal while rendering stands as it is (the params error).
            if not render_refused and self._takes_no_free_text() and _passes_a_statement(
                    self._original, query, args, kwargs):
                refusal = UnsafeSQLError("This connection does not accept free-text queries")
        # The OData clients build their request from several arguments; what
        # the identity check reads of their calls is each request as sent
        # (identity_reads: none until one is sent).
        odata = not guarded and _sends_odata(self._original)
        reads = () if odata else None
        sent: List[str] = []
        refused: List[BaseException] = []
        idx = len(self._captured_timings)
        _q_start = _time.monotonic()
        with _tracer.start_as_current_span("datasource.execute_query") as span:
            span.set_attribute("datasource.type", type(self._original).__name__)
            span.set_attribute("datasource.query_timeout_seconds", self._query_timeout_seconds)
            try:
                if refusal is not None:
                    # Captured and timed like any call, so a refusal the code
                    # catches is still seen; nothing is sent.
                    self._capture(capture)
                    raise refusal
                # Checked on the final text, after params rendered and after
                # whatever string building the sandbox code did. What the guard
                # returns is what is captured, what table scope checks and what
                # the client receives; a refused statement is captured as the
                # code wrote it, so the UI shows what was attempted.
                try:
                    checked = ensure_read_only(self._original, query)
                except ReadOnlyViolation as e:
                    self._capture(capture, reads)
                    raise UnsafeSQLError(str(e)) from e
                except DuckdbQueryError:
                    # Text the agent fixes and retries; recorded like a
                    # refusal, so the attempt is seen.
                    self._capture(capture, reads)
                    raise
                if guarded:
                    capture = self._guarded_capture(checked, kwargs)
                captured = self._capture(capture, reads)
                # The agent's table selection holds at query time, not only in
                # the schema it is shown.
                try:
                    enforce_table_scope(self._original, checked)
                except TableScopeViolation as e:
                    raise _as_refusal(e) from e
                # Nothing below has been charged or sent yet.
                cost_findings = []
                if self._judge_query_cost:
                    if _is_still_running(self._source_key(), checked):
                        raise QueryStillRunningError()
                    cost_findings = query_cost.lint_client(self._original, checked)
                    if self._hold_heavy_queries and query_cost.blocking(cost_findings):
                        # The coder reads this text; with data hidden it
                        # quotes no value the statement carries.
                        raise QueryCostError(cost_findings, show_values=not self._hide_values_in_errors)
                self._enforce_rate_limit(capture)
                usage_event = self._consume_query_quota(capture)
                # Hold a per-connection concurrency slot for the duration of
                # the query. A burst queues here instead of arriving at the
                # source all at once; the wait budget is the same wall clock
                # the query itself would have been given, because a slot that
                # never opens in that time is a failure either way.
                span.set_attribute("datasource.max_concurrent_queries", self._max_concurrent_queries)
                # Record the query and take an app-wide slot on its connection
                # (query_executions). Waits its turn when the connection is at
                # its limit; raises ConnectionBusyError / QueryKilledError.
                try:
                    handle = self._begin_tracking(capture, idx)
                except BaseException:
                    # No slot was claimed (the connection stayed busy, the
                    # run was stopped or the query cancelled while it
                    # waited): nothing was sent, so the query is not charged.
                    self._refund_query_quota(usage_event)
                    raise
                # The handle holds the connection's slot until it is finished:
                # every exit below finishes it exactly once.
                tracking_open = True
                try:
                    returned = False
                    try:
                        # The checked text is what is sent.
                        result = self._call_with_timeout(
                            checked, args, kwargs, self._odata_send_observer(sent, refused) if odata else None,
                            handle=handle)
                        returned = True
                    except BaseException as exc:
                        tracking_open = False
                        self._finish_tracking(handle, exc)
                        # Refused by the client's own check before the query
                        # ran (Splunk SPL stored in a dashboard or saved search
                        # is only known there), or by the OData send check
                        # with nothing sent: the query is not charged. The
                        # rate-limit request stays counted, as for any call
                        # that reached the client.
                        if isinstance(exc, (UnsafeSQLError, TableAccessError)) or (refused and not sent):
                            self._refund_query_quota(usage_event)
                        raise
                    finally:
                        # Every path that returns rows must set identity_reads:
                        # the identity check passes a call left at (), which is
                        # right only because such a call always raised before
                        # sending anything and returned no rows.
                        if odata and (returned or sent):
                            captured.identity_reads = self._sent_reads(sent)
                    rows = _result_rows(result)
                except BaseException as exc:
                    if tracking_open:
                        tracking_open = False
                        self._finish_tracking(handle, exc)
                    raise
                _q_ms = (_time.monotonic() - _q_start) * 1000.0
                tracking_open = False
                self._finish_tracking(handle, None, rows=rows)
                result_bytes = estimate_result_size_bytes(result)
                self._consume_data_bytes_quota(capture, result_bytes, rows)
                if rows is not None:
                    span.set_attribute("datasource.result_rows", rows)
                span.set_attribute("datasource.result_bytes", result_bytes)
                timing = {
                    "index": idx,
                    "query_ms": round(_q_ms, 1),
                    "rows": rows,
                    "result_bytes": result_bytes,
                    "sql": capture[:500] if isinstance(capture, str) else None,
                    # Which connection answered, so the result's viewer can
                    # offer to cache this query on that connection.
                    "client_key": self._client_key or getattr(self._original, "_bow_client_key", None),
                    "connection_id": self._connection_id(),
                    "data_source_id": (
                        str(getattr(self._original, "_bow_data_source_id", None))
                        if getattr(self._original, "_bow_data_source_id", None) else None
                    ),
                }
                _attrs = getattr(result, "attrs", None)
                sent_request = _attrs.get(SENT_REQUEST_ATTR) if isinstance(_attrs, dict) else None
                if isinstance(sent_request, str) and sent_request.strip():
                    timing["sent_request"] = sent_request[:SENT_REQUEST_MAX_CHARS]
                note = query_notice(result) or _result_sets_notice(result)
                if note:
                    timing["notice"] = note.strip()[:QUERY_NOTICE_MAX_CHARS]
                source_qid = _source_query_id(_attrs)
                if source_qid:
                    timing["source_query_id"] = source_qid
                if cost_findings:
                    # The query ran; its shape is on record for whoever
                    # reads the step's timings.
                    timing["cost_findings"] = [
                        {"code": f.code, "severity": f.severity} for f in cost_findings
                    ]
                self._captured_timings.append(timing)
                if self._captured_column_titles is not None:
                    merge_column_titles(self._captured_column_titles, result)
                # In process, this thread is the code-exec worker and its
                # stdout is the run output. Sandboxed, it is a parent-side
                # handler with nothing bound, and the child prints the note.
                if note and isinstance(sys.stdout, _ThreadLocalStdoutRouter) and sys.stdout.is_bound():
                    print(note)
                return result
            except QueryTimeoutError as e:
                _q_ms = (_time.monotonic() - _q_start) * 1000.0
                self._captured_timings.append({
                    "index": idx,
                    "query_ms": round(_q_ms, 1),
                    "rows": None,
                    "sql": capture[:500] if isinstance(capture, str) else None,
                    "error": self._recorded_error(e),
                    "error_type": "timeout",
                    "timeout_seconds": self._query_timeout_seconds,
                    "cancellation": self._last_cancel_outcome,
                    # Untruncated, so a failed stop on the source reaches the
                    # planner and the user whole (create_data/inspect_data
                    # prefer error_message over the clipped error).
                    "error_message": str(e),
                    "source_still_running": bool(getattr(e, "source_still_running", False)),
                })
                if self._last_cancel_outcome:
                    span.set_attribute("datasource.cancellation", self._last_cancel_outcome)
                span.set_status(StatusCode.ERROR, str(e))
                span.record_exception(e)
                raise
            except Exception as e:
                _q_ms = (_time.monotonic() - _q_start) * 1000.0
                self._captured_timings.append({
                    "index": idx,
                    "query_ms": round(_q_ms, 1),
                    "rows": None,
                    "sql": capture[:500] if isinstance(capture, str) else None,
                    "error": self._recorded_error(e),
                    "terminal": bool(getattr(e, "terminal_execution_error", False)),
                    **({"source_query_id": _source_query_id(e)} if _source_query_id(e) else {}),
                    **({"error_type": "table_access_denied", "error_message": str(e)}
                       if isinstance(e, TableAccessError) else {}),
                    **({"refused_by": e.refused_by}
                       if isinstance(e, TableAccessError) and e.refused_by else {}),
                    # The whole text, as the code loop reports a refusal
                    # that escapes.
                    **({"error_message": str(e)} if isinstance(e, UnsafeSQLError) else {}),
                    # An access rule's refusal names only the reader's own
                    # SQL or their missing access: a run that ends without
                    # rows reports it to the reader (SwallowedQueryError).
                    **({"access_refusal": _access_refusal_reason(e)} if _access_refusal_reason(e) else {}),
                    # A policy refusal of what the agent wrote ends the
                    # attempt even when the code catches it; the code loop
                    # reads this tag.
                    **({"refusal": "table_access" if isinstance(e, TableAccessError) else "unsafe_sql"}
                       if isinstance(e, (TableAccessError, UnsafeSQLError))
                       and _the_agent_wrote_what_was_refused(e) else {}),
                    # A file connection's fixable error (DESCRIBE, a CTE
                    # name) lists its tables: the planner gets all of it.
                    **({"error_message": self._recorded_error(e, limit=FIXABLE_QUERY_ERROR_MAX_CHARS)}
                       if isinstance(e, DuckdbQueryError) else {}),
                    **({"error_type": "connection_busy", "error_message": str(e)}
                       if isinstance(e, query_executions.ConnectionBusyError) else {}),
                    **({"error_type": "query_cost", "error_message": str(e),
                        "cost_findings": [{"code": f.code, "severity": f.severity} for f in e.findings]}
                       if isinstance(e, QueryCostError) else {}),
                    **({"error_type": "still_running", "error_message": str(e)}
                       if isinstance(e, QueryStillRunningError) else {}),
                    **({"error_type": "cancelled_by_admin", "error_message": str(e),
                        "cancellation": getattr(e, "cancellation", None)}
                       if isinstance(e, query_executions.QueryKilledError) else {}),
                })
                span.set_status(StatusCode.ERROR, str(e))
                span.record_exception(e)
                raise

    def _prepare_guarded(self, query, args, kwargs):
        """Resolve, render and describe a call to a guarded client.

        Returns (statement, args, kwargs, capture, refusal). On a refusal the
        capture is what the code attempted, so the UI shows it; nothing is sent.
        """
        try:
            resolved = resolve_guarded_call(self._original, query, args, kwargs)
        except UnsafeSQLError as refusal:
            if isinstance(query, str):
                attempted = query
            elif query is _NO_QUERY:
                attempted = _describe_keyword_call(kwargs)
            else:
                attempted = _describe_keyword_call({"query": query, **kwargs})
            return query, (), {}, attempted, refusal
        statement = resolved.statement
        if resolved.params and not (isinstance(resolved.params, dict) and isinstance(statement, str)):
            # Params that are not a name -> value dict, or a statement that
            # is not text, render nothing: the statement would run with its
            # placeholders as written. Refused, captured and timed like any
            # refusal; logged by structure only.
            self._log_params_not_rendered(statement, resolved.params)
            return (statement, (), {}, self._guarded_capture(statement, resolved.kwargs),
                    _params_not_rendered())
        from app.ai.code_execution.query_params import ParamError

        try:
            if resolved.params:
                statement = self._rendered(statement, resolved.params)
            capture = self._guarded_capture(statement, resolved.kwargs)
        except ParamError as refusal:
            # Refused while rendering: captured as written, timed and logged
            # by structure only, like any refusal; nothing is sent.
            self._log_params_refused(resolved.params or resolved.kwargs.get("params"), refusal)
            return statement, (), {}, statement if isinstance(statement, str) else "", refusal
        return statement, (), resolved.kwargs, capture, None

    @staticmethod
    def _guarded_capture(statement, kwargs: dict) -> str:
        """The captured text for a statement sent to a guarded client."""
        if isinstance(statement, dict):
            # Every dict envelope is captured as JSON text so the identity
            # check (which reads only text) sees it.
            try:
                return json.dumps(statement, sort_keys=True, default=str)
            except (TypeError, ValueError, RecursionError):
                # Keys JSON cannot sort or hold, or nesting too deep to
                # encode; the guard refuses the envelope, and the capture
                # shows what was attempted when it can be shown at all.
                try:
                    return repr(statement)
                except RecursionError:
                    return "<dict envelope that cannot be shown as text>"
        if kwargs.get("params"):
            # Native params (Cypher's $name): captured with the query, so the
            # identity check still sees the values.
            return _native_params_capture(statement, kwargs["params"])
        return statement

    def _capture(self, capture, identity_reads=None):
        # Tagged with the client family so the identity-bind check can parse
        # it in the right grammar (SQL dialect / SPL); still a str. A dict
        # statement is recorded as its JSON text, as for the structured
        # clients. Any other statement that is not text is recorded blank
        # (so is a dict JSON cannot hold): the client may still read a
        # request from it, and the identity check refuses a blank capture.
        # Returns the capture, so an OData call can set what the identity
        # check reads of it once its requests are sent.
        from app.ai.code_execution.identity_bind import CapturedQuery
        text = capture if isinstance(capture, str) else ""
        if isinstance(capture, dict):
            try:
                text = json.dumps(capture, sort_keys=True, default=str, ensure_ascii=False)
            except (TypeError, ValueError, RecursionError):
                text = ""
        captured = CapturedQuery(text, family_name(self._original), identity_reads=identity_reads,
                                 **self._capture_grammar())
        self._captured_queries.append(captured)
        return captured

    def _capture_grammar(self) -> dict:
        """What the identity check reads of the client's class besides its
        family: its declared string-literal style and whether its query is a
        JSON envelope carrying SQL. Read off the class (inherited by a
        subclass), never off the instance."""
        cls = type(self._original)
        return {"literal_style": getattr(cls, "sql_literal_style", None),
                "sql_in_json_envelope": bool(getattr(cls, "sql_in_json_envelope", False))}

    def _sent_reads(self, sent: List[str]) -> tuple:
        """What the identity check reads of an OData call: each request it
        sent (see _odata_request_texts), or one blank capture when it sent
        none. A request sent again as it was (an NTLM handshake leg) is read
        once. A next page that only continues the call's first request is
        read through that request (_odata_next_page). A request outside the
        configured root reads blank and is marked so
        (CapturedQuery.outside_root)."""
        from app.ai.code_execution.identity_bind import CapturedQuery
        root, keys, apply_binds = _odata_row_root(self._original)
        urls = [url for i, url in enumerate(sent) if not i or url != sent[i - 1]]
        captures = []
        for i, url in enumerate(urls):
            if i and _odata_next_page(url, urls[0]):
                continue
            texts = _odata_request_texts(_odata_path_url(url), root, keys, apply_binds)
            if texts is None:
                captures.append(CapturedQuery("", family_name(self._original), outside_root=True,
                                              **self._capture_grammar()))
            else:
                captures.extend(CapturedQuery(text, family_name(self._original), **self._capture_grammar())
                                for text in texts)
        return tuple(captures or [CapturedQuery("", family_name(self._original), **self._capture_grammar())])

    def _odata_send_observer(self, sent: List[str], refused: List[BaseException]):
        """Record the URL of every request the OData client sends, as it
        reaches the wire. A request whose URL holds a fragment mark (the
        client drops what follows it) or an encoded NUL, or whose decoded path
        has a '.' or '..' segment (a path the server may read differently), is
        not sent: the server could apply less than the code wrote;
        the refusal is added to `refused`. The connection's own OAuth token
        grant reads no rows and is not recorded."""
        from app.ai.code_execution.query_params import _ODATA_TEXT_END, ParamError

        token_url = getattr(self._original, "token_url", None)
        # A client that signs in over its own requests (a session login, an
        # identity-provider lookup) names them; like the token grant, they
        # read no rows.
        is_auth_request = getattr(type(self._original), "is_auth_request", None)

        def refuse(message: str) -> None:
            refused.append(ParamError(message))
            raise refused[-1]

        def observe(request) -> None:
            if (request.method == "POST" and isinstance(token_url, str)
                    and _same_endpoint(request.url or "", token_url)):
                return
            if is_auth_request is not None and is_auth_request(
                    self._original, request.method, request.url or ""):
                return
            if _ODATA_TEXT_END.search(request.url or ""):
                refuse(
                    "OData options cannot hold '#' or '%00'; remove it "
                    "(write a literal '#' in a value as %23, or pass it as a parameter)"
                )
            if _odata_dot_segment(request.path_url.partition("?")[0]):
                refuse(
                    "OData request paths cannot hold a '.' or '..' segment, written plain or "
                    "percent-encoded; name the entity path directly"
                )
            sent.append(request.url)

        return observe

    def _prepare_unguarded(self, query, kwargs):
        """Today's behaviour for clients the guard does not know: keyword-only
        calls forwarded, params rendered only into a positional str.

        Pops `params` from `kwargs`. Returns (query to send, capture, the
        refusal of params that cannot be rendered, or None, whether that
        refusal came while rendering them).
        """
        from app.ai.code_execution.query_params import ParamError

        native_params = None
        refusal = None
        render_refused = False
        if "params" in kwargs:
            if getattr(self._original, "native_query_params", False):
                # The client binds them itself (Cypher's $name); its own syntax
                # would not survive SQL rendering. Captured with the query, so
                # the identity check still sees the values.
                native_params = kwargs["params"]
            else:
                param_values = kwargs.pop("params")
                if isinstance(query, str) and isinstance(param_values, dict) and param_values:
                    try:
                        query = self._rendered(query, param_values)
                    except ParamError as e:
                        # Refused while rendering: captured as written, timed
                        # and logged by structure only; nothing is sent.
                        refusal, render_refused = e, True
                        self._log_params_refused(param_values, e)
                elif param_values:
                    # A keyword-only call, a statement that is not text, or
                    # params that are not a dict: nothing renders them, so the
                    # call would run with its placeholders as written. Refused
                    # (a connector nobody declared is refused for its
                    # statement first); logged by structure only.
                    refusal = _params_not_rendered()
                    self._log_params_not_rendered(query, param_values)
        if query is _NO_QUERY:
            capture = _describe_keyword_call(kwargs)
        elif native_params:
            try:
                capture = _native_params_capture(query, native_params)
            except ParamError as e:
                refusal, render_refused = e, True
                self._log_params_refused(native_params, e)
                capture = query
        else:
            capture = query
        if isinstance(capture, dict) and (
            getattr(self._original, "_bow_source_id", None)
            or getattr(self._original, "capture_structured_queries", False)
        ):
            capture = json.dumps(capture, sort_keys=True, default=str)
        return query, capture, refusal, render_refused

    def _log_params_not_rendered(self, query, param_values) -> None:
        """Log params nothing renders, by structure only: the statement's
        type and the param names (or the params' type), never a value."""
        logger.warning(
            "code_execution.params_not_rendered client=%s statement=%s params=%s",
            family_name(self._original),
            "keywords" if query is _NO_QUERY else _loggable_name(type(query).__name__),
            ",".join(sorted(_loggable_name(k) for k in param_values))
            if isinstance(param_values, dict) else _loggable_name(type(param_values).__name__),
        )

    def _log_params_refused(self, param_values, refusal: BaseException) -> None:
        """Log params refused while rendering, by structure only: the
        refusal's type and the param names (or the params' type), never a
        value or the refusal's text."""
        logger.warning(
            "code_execution.params_refused client=%s error=%s params=%s",
            family_name(self._original),
            type(refusal).__name__,
            ",".join(sorted(_loggable_name(k) for k in param_values))
            if isinstance(param_values, dict) else _loggable_name(type(param_values).__name__),
        )

    def _takes_no_free_text(self) -> bool:
        """A connector the guard neither checks nor exempts (`classify`).
        A call to it is refused when a parameter of its `execute_query` that
        can be passed by position receives a value other than None, of any
        type, by position or by name, or when the call does not fit that
        signature (`_passes_a_statement`). A value passed by keyword to a
        keyword-only parameter or into `**kwargs` is forwarded unchecked, so
        a connector whose statement parameter is keyword-only needs its own
        decision. Objects that are not connectors keep today's behaviour."""
        from app.ai.code_execution.client_profiles import classify
        from app.data_sources.clients.discovery import DiscoveryClient

        return isinstance(self._original, DiscoveryClient) and classify(self._original) == "unknown"

    def _rendered(self, statement, params: dict):
        """`statement` with `params` rendered in the client's own string
        literals. A statement that is not text (an envelope) takes no params:
        ParamError. A connector with no declared renderer takes them only in
        a JSON query document, as bare numbers (`render_json_number_params`);
        anything else there is a ParamError. An object that is not a
        connector keeps the ANSI rendering it always had."""
        from app.ai.code_execution.query_params import (
            ParamError,
            is_json_document,
            render_json_number_params,
            render_sql_with_params,
            renderer_for,
        )
        from app.data_sources.clients.discovery import DiscoveryClient

        if not isinstance(statement, str):
            raise ParamError("Parameters are not supported for this connection")
        renderer = renderer_for(self._original)
        if renderer is None and isinstance(self._original, DiscoveryClient):
            if is_json_document(statement):
                return render_json_number_params(statement, params, client_type_name=family_name(self._original))
            raise ParamError("Parameters are not supported for this connection")
        return render_sql_with_params(statement, params, renderer=renderer)

    def _begin_tracking(self, capture, seq: int):
        """Record this query and wait for a slot (None when no connection id).

        Paths without a connection id (indexing, connection tests, clients
        built outside the data-source service) are neither recorded nor
        limited — they are not the burst source, and gating them would let a
        slow agent query block a health check.
        """
        connection_id = self._connection_id()
        if not connection_id:
            return None
        tag = self._query_tag or {}
        attribution = self._attribution or {}
        meta = {
            "organization_id": tag.get("org_id"),
            "user_id": tag.get("user_id"),
            "report_id": tag.get("report_id"),
            "completion_id": tag.get("completion_id"),
            "agent_execution_id": tag.get("agent_execution_id"),
            "step_id": tag.get("step_id"),
            "query_id": tag.get("query_id"),
            "entity_id": tag.get("entity_id"),
            "data_source_id": tag.get("data_source_id") or getattr(self._original, "_bow_data_source_id", None),
            "source": tag.get("source"),
            "client_type": type(self._original).__name__,
            "tool_execution_id": attribution.get("tool_execution_id"),
            "run_job_id": attribution.get("run_job_id"),
            "tool_attempt": attribution.get("tool_attempt"),
            "code_attempt": attribution.get("code_attempt"),
            "seq": seq,
            # A client that enforces its own deadline runs on this thread with
            # no join loop to interrupt, so a manager's kill could not reach it.
            "killable": not getattr(self._original, "_manages_query_deadline", False),
        }
        sink = attribution.get("progress_sink")
        return query_executions.begin(
            connection_id=connection_id,
            limit=self._max_concurrent_queries,
            wait_seconds=query_executions.slot_wait_seconds(
                self._query_timeout_seconds, tag.get("source"), attribution.get("interactive"),
            ),
            query_text=capture,
            meta=meta,
            connection_name=getattr(self._original, "_bow_connection_name", None),
            progress=sink if callable(sink) else None,
            # A user Stop (or tool timeout) while the query waits for a slot:
            # give up the place in line instead of starting the statement.
            should_abort=lambda: self._run_aborted,
        )

    def _finish_tracking(self, handle, exc: Optional[BaseException], rows: Optional[int] = None) -> None:
        """Close the history row with how the query ended. Never raises."""
        if handle is None:
            return
        # A killed or timed-out call may still be running at the source: keep
        # its slot until its thread exits (bounded), so the limit stays true.
        source_thread = handle.source_thread
        hold = max(60.0, float(self._query_timeout_seconds or 0))
        if exc is None:
            query_executions.finish(handle, "success", rows=rows)
        elif isinstance(exc, query_executions.QueryRunStoppedError):
            # Stopped before the source saw it (begin() may already have
            # closed the row; finish() is idempotent).
            handle.started_monotonic = None
            query_executions.finish(handle, "cancelled", error="The run was stopped", cancel_outcome="not_started")
        elif isinstance(exc, query_executions.QueryKilledError):
            query_executions.finish_after(handle, source_thread, "cancelled", max_hold_seconds=hold,
                                          error="Cancelled by a connection admin", cancel_outcome=exc.cancellation)
        elif isinstance(exc, QueryTimeoutError):
            query_executions.finish_after(handle, source_thread, "timeout", max_hold_seconds=hold,
                                          error=str(exc), cancel_outcome=self._last_cancel_outcome)
        elif self._run_aborted:
            query_executions.finish(handle, "cancelled", error="The run was stopped",
                                    cancel_outcome=self._last_cancel_outcome)
        else:
            query_executions.finish(handle, "error", error=str(exc))

    def _recorded_error(self, e: BaseException, limit: int = 200) -> str:
        text = str(e)
        if self._hide_values_in_errors:
            text = redact_error_text(text, type(e).__name__)
        return text[:limit]

    def _call_with_timeout(self, query, args, kwargs, send_observer=None, handle=None):
        """Run original.execute_query in a daemon thread; abandon it on timeout.

        With `send_observer`, every request the client sends through a pinned
        session during the call is first passed to it (egress.observing_sends).

        Threading is intentional rather than asyncio.wait_for: we're already
        inside a sync code-exec worker (user code is run via exec()), so we
        cannot await. ThreadPoolExecutor would risk pool exhaustion when many
        long queries pile up, hence a fresh per-call daemon thread.

        Abandoning the thread frees BOW but not the source: the statement keeps
        running there until it completes on its own. So before raising we ask
        the database to cancel it (`query_cancellation`), naming the thread we
        are about to orphan — the client may have other queries in flight and
        those must survive.
        """
        if self._run_aborted:
            # Stopped between the slot claim and the handoff: the statement
            # must not reach the source at all.
            raise query_executions.QueryRunStoppedError()
        from app.data_sources.policy_history import track_policy
        from app.core.egress import observing_sends

        observed = observing_sends(send_observer) if send_observer is not None else contextlib.nullcontext()
        if getattr(self._original, "_manages_query_deadline", False):
            with query_tag.applied_query_tag(self._query_tag), observed, track_policy(handle):
                try:
                    if query is _NO_QUERY:
                        # Keyword-only call, as in the threaded branch below.
                        return self._original.execute_query(*args, **kwargs)
                    return self._original.execute_query(query, *args, **kwargs)
                except (ReadOnlyViolation, TableScopeViolation) as exc:
                    raise _as_refusal(exc) from exc
        holder: Dict[str, Any] = {}

        def runner():
            try:
                # A fresh thread starts with an empty context: re-apply the
                # run's query tag so the client can stamp it on the session,
                # and the send observer, which lives in the context too.
                with query_tag.applied_query_tag(self._query_tag), observed, track_policy(handle):
                    if query is _NO_QUERY:
                        # Keyword-only client call — there was no positional to
                        # forward (args is necessarily empty in this case).
                        holder["value"] = self._original.execute_query(**kwargs)
                    else:
                        holder["value"] = self._original.execute_query(query, *args, **kwargs)
            except BaseException as exc:
                holder["exc"] = exc

        t = threading.Thread(
            target=runner,
            name="bow_query_timeout_guard",
            daemon=True,
        )
        # Register before start: cancel_active_query runs on the sandbox
        # runner's abort thread and must never see a running query it cannot
        # find. An abort that arrives before the thread is running sets
        # _abort_pending instead, and is honoured right after start.
        with self._active_query_lock:
            self._active_query_thread = t
        t.start()
        with self._active_query_lock:
            abort_pending, self._abort_pending = self._abort_pending, False
        if abort_pending:
            self._last_cancel_outcome = self._cancel_orphan(t, aborted=True)
        try:
            if handle is None:
                t.join(self._query_timeout_seconds)
            else:
                # Short joins so a manager's kill (handle.kill_event) stops the
                # wait within a fraction of a second; join returns at once when
                # the query finishes, so a normal query pays nothing.
                deadline = _time.monotonic() + self._query_timeout_seconds
                while t.is_alive() and not handle.killed:
                    remaining = deadline - _time.monotonic()
                    if remaining <= 0:
                        break
                    t.join(min(0.25, remaining))
        finally:
            with self._active_query_lock:
                self._active_query_thread = None
        if t.is_alive() and handle is not None and handle.killed:
            self._last_cancel_outcome = self._cancel_orphan(t, aborted=True)
            # The caller returns now; the slot is held until this thread exits.
            handle.source_thread = t
            raise query_executions.QueryKilledError(cancellation=self._last_cancel_outcome)
        if t.is_alive():
            self._last_cancel_outcome = self._cancel_orphan(t)
            if handle is not None:
                handle.source_thread = t
            # Until this thread exits the statement is still running at the
            # source (the cancel failed, is not supported, or has not landed).
            if self._judge_query_cost:
                _note_still_running(self._source_key(), query, t)
            raise QueryTimeoutError(
                self._query_timeout_seconds,
                sql=query if isinstance(query, str) else None,
                cancellation=self._last_cancel_outcome,
            )
        if "exc" in holder:
            exc = holder["exc"]
            if isinstance(exc, (ReadOnlyViolation, TableScopeViolation)):
                # A check at the client's own dispatch point (Splunk's search,
                # a file client's engine) refused it: same refusal as ours.
                raise _as_refusal(exc) from exc
            raise exc
        return holder.get("value")

    def cancel_active_query(self) -> None:
        """Request source-side cancellation when the sandbox job stops early.

        Called from the sandbox runner's abort thread. If the query thread is
        not running yet (or no query is in flight), the abort is remembered
        and the query path cancels itself as soon as its thread starts, so
        the two sides can never miss each other.
        """
        self._run_aborted = True
        # A query still waiting for a slot re-checks _run_aborted at once.
        query_executions.wake_waiters()
        with self._active_query_lock:
            thread = self._active_query_thread
            if thread is None or thread.ident is None:
                self._abort_pending = True
                return
        if thread.is_alive():
            self._last_cancel_outcome = self._cancel_orphan(thread, aborted=True)

    def _cancel_orphan(self, thread: threading.Thread, *, aborted: bool = False) -> str:
        """Best-effort source-side cancellation of an abandoned query.

        Never raises: the timeout is the outcome the caller cares about, and a
        failed cancel must not mask it. The returned description is recorded on
        the timing entry so "we stopped waiting" and "the source stopped" stay
        distinguishable in the trace.
        """
        try:
            from app.data_sources import query_cancellation

            ident = thread.ident
            if ident is None:
                return "not_running"
            outcome = query_cancellation.cancel_thread(self._original, ident)
            if aborted:
                # The sandbox job stopped early (user Stop, tool timeout).
                logger.info("Query aborted by its run; source cancellation: %s", outcome)
            else:
                logger.info(
                    "Query timed out after %ss; source cancellation: %s",
                    self._query_timeout_seconds, outcome,
                )
            return outcome
        except Exception as e:  # pragma: no cover - defensive
            logger.warning("Could not request query cancellation: %s", e)
            return f"failed: {type(e).__name__}"

    def _enforce_rate_limit(self, query: str) -> None:
        """Hard-block this query if the connection is over its per-window rate
        limit (enterprise `connection_rate_limit`).

        Runs only when a usage context is present — i.e. the agent data-query
        path. Indexing / connection-test paths carry no usage context, so they
        are exempt automatically. RateLimitExceeded is not an OperationalError,
        so it propagates (the block) even on SQLite.
        """
        context = self._usage_context
        if context is None or context.session_maker is None:
            return
        connection_id = self._connection_id()
        if not connection_id:
            return
        try:
            context.run_blocking(
                connection_rate_limit_service.check_and_consume_with_context(
                    context,
                    connection_id=str(connection_id),
                    metadata=self._usage_metadata(query),
                )
            )
        except OperationalError as e:
            # SQLite-only best-effort, same policy as the usage recorder: a
            # locked bookkeeping write shouldn't crash the query. Enforcement
            # (RateLimitExceeded) is not an OperationalError and still propagates.
            if not _is_sqlite_lock_error(e):
                raise
            logger.debug("Skipping rate-limit check; SQLite is locked")

    def _consume_query_quota(self, query: str) -> Optional[dict]:
        """Enforce, then buffer — never write to the DB from the sandbox thread.

        The old shape ran the counter+event WRITE synchronously here; on SQLite
        it queued behind the agent's writer lock, waited out busy_timeout (30s)
        and got skipped — +30s per query with the metering lost anyway (see
        docs/feedback-loops/agent-latency-deep-dive.md). Enforcement is now a
        cached READ (`check_data_query`, WAL-safe, in-memory after first load);
        the usage event is buffered on the context and persisted by the same
        end-of-run flush() the token/cost buffers use. Returns that buffered
        event (None when nothing was buffered), so a refusal can take it back.
        """
        context = self._usage_context
        if context is None or context.session_maker is None:
            return None
        connection_id = self._connection_id()
        if not connection_id:
            return None
        metadata = self._usage_metadata(query)
        try:
            # Raises UsageLimitExceeded when over quota — propagates, same as before.
            context.run_blocking(context.check_data_query(str(connection_id)))
        except OperationalError as e:
            # SQLite-only: the rare cache-refresh READ can still lose to a
            # locked DB in exotic states. Enforcement is best-effort there;
            # UsageLimitExceeded is not an OperationalError and still propagates.
            if not _is_sqlite_lock_error(e):
                raise
            logger.debug("Skipping data-query quota check; SQLite is locked")
        return context.add_data_query(str(connection_id), metadata)

    def _refund_query_quota(self, usage_event) -> None:
        """Take back the data-query usage event of a query that never ran."""
        if usage_event is not None and self._usage_context is not None:
            self._usage_context.discard_data_event(usage_event)

    def _consume_data_bytes_quota(self, query: str, result_bytes: int, rows: Optional[int]) -> None:
        context = self._usage_context
        if context is None or context.session_maker is None or result_bytes <= 0:
            return
        connection_id = self._connection_id()
        if not connection_id:
            return
        metadata = {
            **self._usage_metadata(query),
            "rows": rows,
            "result_bytes": result_bytes,
        }
        try:
            context.run_blocking(context.check_data_bytes(str(connection_id), result_bytes))
        except OperationalError as e:
            if not _is_sqlite_lock_error(e):
                raise
            logger.debug("Skipping data-bytes quota check; SQLite is locked")
        context.add_data_bytes(str(connection_id), result_bytes, metadata)

    def _connection_id(self) -> Optional[str]:
        connection_id = getattr(self._original, "_bow_connection_id", None)
        return str(connection_id) if connection_id else None

    def _source_key(self) -> str:
        """The connection a statement runs on; the client object when the
        client was built without a connection (tests, ad hoc clients)."""
        return self._connection_id() or f"client:{id(self._original)}"

    def _usage_metadata(self, query: str) -> dict:
        return {
            "client_key": self._client_key or getattr(self._original, "_bow_client_key", None),
            "connection_name": getattr(self._original, "_bow_connection_name", None),
            "data_source_id": getattr(self._original, "_bow_data_source_id", None),
            "data_source_name": getattr(self._original, "_bow_data_source_name", None),
            "sql": query[:500] if isinstance(query, str) else None,
        }

    def query(self, query=_NO_QUERY, *args, **kwargs):
        """Alias for execute_query.

        Model-generated code often calls `.query(...)` instead of
        `.execute_query(...)`. Route it through our own `execute_query` so the
        call is still captured, timed, and metered — delegating via __getattr__
        would hit the raw client and bypass all of that instrumentation.
        Passing the _NO_QUERY sentinel through positionally is deliberate:
        execute_query recognizes it as "keyword-only call".
        """
        return self.execute_query(query, *args, **kwargs)

    def __getattr__(self, name):
        """Delegate all other attributes to the original client."""
        return getattr(self._original, name)


def wrap_clients_for_capture(
    ds_clients: Dict,
    captured_queries: List[str],
    captured_timings: List[dict],
    usage_context: Optional[UsageLimitContext] = None,
    organization_settings: Optional[OrganizationSettingsConfig] = None,
    captured_column_titles: Optional[Dict[str, Any]] = None,
    query_attribution: Optional[Dict[str, Any]] = None,
    hold_heavy_queries: bool = False,
) -> Dict:
    """Wrap all database clients to capture queries and per-query timing.

    The per-query timeout is resolved per-client so that a single tool
    invocation hitting multiple connections gets the right value for each
    underlying database.
    """
    from app.data_sources.clients._unavailable_client import UnavailableConnectionClient

    # The run's metering context names what kind of run this is ("agent",
    # "query_run", "dashboard_filter_run", ...). It only fills gaps in the
    # query tag: an entry point that set a more specific source keeps it.
    tag_defaults = None
    if usage_context is not None:
        tag_defaults = {
            "source": getattr(usage_context, "source", None),
            "org_id": getattr(usage_context, "organization_id", None),
            "user_id": getattr(usage_context, "user_id", None),
            "ref_id": getattr(usage_context, "source_ref_id", None),
        }

    wrapped = {}
    for key, client in (ds_clients or {}).items():
        # A connection that could not be built never reaches its source, so it
        # must not be metered (quota, rate limit) as if it had been queried.
        if isinstance(client, UnavailableConnectionClient):
            wrapped[key] = client
        elif client is not None and hasattr(client, 'execute_query'):
            timeout = resolve_query_timeout(client, organization_settings)
            # Clients that can bound the query at the source (an engine-side
            # timeout) adopt the same budget the wrapper enforces from outside,
            # so the source stops the work instead of running on after BOW
            # gave up waiting.
            apply_timeout = getattr(client, "apply_query_timeout", None)
            if callable(apply_timeout):
                try:
                    apply_timeout(timeout)
                except Exception:
                    logger.debug("apply_query_timeout failed", exc_info=True)
            wrapped[key] = QueryCapturingClientWrapper(
                client,
                captured_queries,
                captured_timings,
                usage_context=usage_context,
                client_key=str(key),
                query_timeout_seconds=timeout,
                max_concurrent_queries=query_concurrency.effective_limit(client, organization_settings),
                captured_column_titles=captured_column_titles,
                hide_values_in_errors=not allow_llm_see_data(organization_settings),
                query_tag_defaults=tag_defaults,
                query_attribution=query_attribution,
                hold_heavy_queries=hold_heavy_queries,
                judge_query_cost=query_cost.enabled(organization_settings),
            )
        else:
            wrapped[key] = client
    return wrapped


def _printed_from_the_data(stdout: str, queries: List[str], timings: List[dict], excel_files) -> bool:
    """Whether an attempt that returned no frame still printed an inspection
    of real data: the code printed something of its own (not just the
    sandbox's "generate_df returned dict" note) after reading a file or
    running a query that did not fail. A stub that never touched the source
    stays a soft failure and is regenerated."""
    printed = any(
        line.strip() and not line.startswith("[sandbox]")
        for line in (stdout or "").splitlines()
    )
    if not printed:
        return False
    if excel_files:
        return True
    return bool(queries) and any(
        isinstance(t, dict) and not t.get("error") for t in (timings or [])
    )


def _held_back_for_cost(timings: List[dict]) -> Optional[str]:
    """The rewrite request of the first query this attempt had held back for
    its cost (query_cost), whether its error escaped the code or was caught."""
    for timing in timings or []:
        if isinstance(timing, dict) and timing.get("error_type") == "query_cost":
            return str(timing.get("error_message") or timing.get("error") or "")
    return None


def _has_terminal_timing(timings: List[dict]) -> bool:
    """A query in this attempt ended with an error no retry may repeat (an
    admin's cancellation, a refusal), whether or not the code caught it."""
    return any(isinstance(t, dict) and t.get("terminal") for t in timings or [])


def code_retries_setting(organization_settings, default: int = 2) -> int:
    """Org-configured codegen attempt count (`limit_code_retries`), clamped 1-10
    so an edited setting can't disable codegen or retry unboundedly."""
    try:
        cfg = organization_settings.get_config("limit_code_retries") if organization_settings else None
        val = int(getattr(cfg, "value", default) or default)
    except (TypeError, ValueError):
        val = default
    return max(1, min(10, val))


class StreamingCodeExecutor:
    """
    Pure, tool-first streaming executor with retries. No project_manager/DB side-effects.
    """
    def __init__(
        self,
        organization_settings: OrganizationSettingsConfig = None,
        logger=None,
        context_hub=None,
        usage_context: Optional[UsageLimitContext] = None,
        sandbox_helpers: Optional[SandboxHelpers] = None,
    ):
        self.organization_settings = organization_settings
        self.logger = logger
        self.context_hub = context_hub
        self.usage_context = usage_context
        # `browser` / `lists`: from build_sandbox_helpers, for the agent's run
        # and every re-run alike (a re-run's `lists` saves nothing).
        self.sandbox_helpers = sandbox_helpers
        # Wall-clock budget for this run's sandbox when it must outlive the
        # default (a backgroundable create_data run). None keeps the env value.
        self.sandbox_timeout_s: Optional[int] = None

    def execute_code(self, *, code: str, ds_clients: Dict, excel_files: List,
                     captured_timings: Optional[List[dict]] = None,
                     captured_queries: Optional[List[str]] = None,
                     loadables: Optional[Dict] = None,
                     params: Optional[Dict] = None,
                     cancel_event: Optional[threading.Event] = None,
                     query_attribution: Optional[Dict[str, Any]] = None,
                     hold_heavy_queries: bool = False) -> Tuple[pd.DataFrame, str, List[str]]:
        """Execute Python code and return the resulting DataFrame, captured stdout log, and executed queries.

        captured_timings: if provided, per-query wall-clock timings are appended to this list.

        hold_heavy_queries: refuse (QueryCostError) a statement whose shape is
        heavy on the source instead of sending it. Only the code loop sets
        it, while the coder can still rewrite; a re-run of saved code never does.

        Security:
            - Validates Python code via AST analysis before execution
            - Checks all string literals for dangerous SQL operations (INSERT, DELETE, DROP, etc.)

        Returns:
            Tuple of (DataFrame, stdout_log, executed_queries) where executed_queries
            contains all query strings passed to client.execute_query() during execution.

        Raises:
            UnsafePythonError: If code contains forbidden imports, calls, or attributes
            UnsafeSQLError: If code contains SQL strings with write/modify operations
        """
        with _tracer.start_as_current_span("code_execution.execute_code") as span:
            span.set_attribute("code_execution.code_chars", len(code or ""))
            span.set_attribute("code_execution.clients", len(ds_clients or {}))
            span.set_attribute("code_execution.excel_files", len(excel_files or []))

            # Security: Validate Python code and SQL strings before execution.
            # sklearn/scipy are org-gated: when training is off they are
            # rejected here, with a reason, instead of failing mid-run.
            _ml_enabled, _ = ml_training_settings(self.organization_settings)
            from app.ai.code_execution.procedure_calls import allows_procedure_calls
            validate_python_code(
                code,
                extra_forbidden_modules=frozenset() if _ml_enabled else ML_TRAINING_MODULES,
                allow_procedure_calls=any(allows_procedure_calls(c) for c in (ds_clients or {}).values()),
            )
            # Param values must never travel through string formatting — the
            # rendering wrapper is the only place values meet SQL.
            from app.ai.code_execution.query_params import check_params_not_formatted
            _params_fmt_error = check_params_not_formatted(code)
            if _params_fmt_error:
                raise UnsafePythonError(_params_fmt_error)
            protected_clients = {name: client for name, client in ds_clients.items()
                                 if getattr(client, "company_filtered", False) is True}
            company_filtered = bool(protected_clients)
            from app.ai.code_execution.loadables import ViewerLoadables
            if company_filtered:
                # Every client of the run stays reachable, protected or not.
                # Withholding the unprotected ones left an agent that holds
                # both kinds unable to read its unprotected connections: the
                # schema still showed them, and the code failed with a bare
                # KeyError on their key. Accepted risk: code may carry values
                # read from a protected client into the text of a query to an
                # unprotected one. Helpers, HTTP and earlier steps stay
                # withheld below.
                #
                # Files stay too. They are the run's own inputs, which the
                # agent's read_file already shows the model, and the
                # workspace-wide hold on them was lifted (holdoff01). Emptying
                # the list here broke every protected run that used a file: the
                # prompt still named excel_files[0], so the code failed with a
                # bare IndexError and the agent retried as if the engine broke.
                loadables = ({"steps": {}, "entities": loadables.protected_entities}
                             if isinstance(loadables, ViewerLoadables) else None)
            elif isinstance(loadables, ViewerLoadables):
                loadables = dict(loadables)  # Do not import server models in the sandbox child.
            helpers = None if company_filtered else self.sandbox_helpers
            _missing = missing_helper_error(code, helpers, self.organization_settings)
            if _missing is not None:
                raise _missing

            output_log = ""
            executed_queries: List[str] = captured_queries if captured_queries is not None else []
            _timings: List[dict] = captured_timings if captured_timings is not None else []
            # This execution's own query records start here (the list may
            # already hold an earlier attempt's).
            _timings_start = len(_timings)

            # Wrap clients to capture all queries passed to execute_query
            _column_titles: Dict[str, Any] = {}
            wrapped_clients = wrap_clients_for_capture(
                ds_clients,
                executed_queries,
                _timings,
                self.usage_context,
                organization_settings=self.organization_settings,
                captured_column_titles=_column_titles,
                query_attribution=query_attribution,
                hold_heavy_queries=hold_heavy_queries,
            )
            # Keys the clients had before their agent or connection was
            # renamed: saved code that spells an old name still reaches them
            # by direct lookup, while iteration sees each client once.
            from app.ai.code_execution.sandbox.namespace import ClientsDict
            from app.services.client_keys import former_key_map
            wrapped_clients = ClientsDict(wrapped_clients, former_key_map(ds_clients))

            # Inject a sync HTTP client when the org allows web fetch in code.
            # The client owns concurrency internally so model code never
            # imports asyncio/threading/socket (all of which are AST-forbidden).
            http_client = None if company_filtered else self._build_http_client()
            load_step_enabled = not company_filtered and self._load_step_enabled()

            if self.logger:
                self.logger.debug(f"Executing code:\n{code}")
            if helpers is not None:
                _attempt_timeout = None
                if sandbox_mode() != MODE_INPROCESS:
                    try:
                        from app.ai.code_execution.sandbox.config import SandboxLimits
                        _attempt_timeout = SandboxLimits.from_env().timeout_seconds
                    except Exception:
                        _attempt_timeout = None
                helpers.begin_attempt(_attempt_timeout)
                if getattr(helpers, "llm", None) is not None and helpers.llm.usage_context is None:
                    # Spend caps apply to the code's LLM calls like to the agent's.
                    helpers.llm.usage_context = self.usage_context
            # The code may hold the person's secrets (helpers.secrets); what it
            # returns, prints or raises is scrubbed of their values here,
            # before the retry loop, the coder or the step row sees it.
            _secret_redact = getattr(helpers, "secret_redact", None) if helpers is not None else None
            if _secret_redact is not None and isinstance(http_client, MeteredHttp):
                http_client.redact = _secret_redact
            try:
                try:
                    if sandbox_mode() == MODE_INPROCESS:
                        if company_filtered:
                            raise ValueError("Company-filtered queries require sandbox isolation")
                        # In-process mode is for local development only.
                        refuse_inprocess_if_not_allowed()
                        df, output_log = self._execute_inprocess(
                            code, wrapped_clients, excel_files, http_client,
                            loadables=loadables, params=params, load_step_enabled=load_step_enabled,
                            span=span,
                        )
                    else:
                        df, output_log = self._execute_sandboxed(
                            code, wrapped_clients, excel_files, http_client,
                            loadables=loadables, params=params, load_step_enabled=load_step_enabled,
                            cancel_event=cancel_event, span=span, company_filtered=company_filtered,
                        )
                except BaseException as _exc:
                    if _secret_redact is not None:
                        _scrub_exception(_exc, _secret_redact)
                    raise
                if _secret_redact is not None:
                    df, output_log = _scrub_result(df, output_log, _secret_redact)
            finally:
                if helpers is not None:
                    if isinstance(http_client, MeteredHttp):
                        helpers.urls_fetched += http_client.used
                    helpers.end_attempt()
            span.set_attribute("code_execution.query_count", len(executed_queries))
            span.set_attribute("code_execution.stdout_chars", len(output_log or ""))
            # An empty result on top of a failed query means the code swallowed
            # the error. Raise so the retry loop sees it instead of shipping a
            # 0-row "success". Checked after stdout is unbound so the model's own
            # printed error still reaches the execution log.
            self._raise_if_query_errors_were_swallowed(df, _timings, span=span)
            if isinstance(df, pd.DataFrame):
                # The built-in BOW client is shared by every step of a run and
                # its access only accumulates, so it marks this frame only when
                # it answered a query in this execution: a step that read other
                # sources must not inherit an earlier step's BOW reads.
                from app.data_sources.clients.bow_client import BowClient
                answered = {str(t.get("client_key")) for t in _timings[_timings_start:]
                            if t.get("client_key") and not t.get("error")}
                bow_access = next((getattr(c, "_bow_access", None) for key, c in ds_clients.items()
                                   if getattr(c, "_bow_access", None)
                                   and (str(key) in answered or not isinstance(c, BowClient))), None)
                if not bow_access:
                    bow_access = next((frame.attrs.get("bow_source") for group in (loadables or {}).values() if isinstance(group, dict)
                                       for frame in group.values() if isinstance(frame, pd.DataFrame) and frame.attrs.get("bow_source")), None)
                if bow_access:
                    df.attrs["bow_source"] = bow_access
                # Always overwrite: in process the frame may still carry one
                # client's own labels, which a conflict must not let through.
                titles = resolved_column_titles(_column_titles)
                if titles:
                    df.attrs[COLUMN_TITLES_ATTR] = titles
                else:
                    df.attrs.pop(COLUMN_TITLES_ATTR, None)
            return df, output_log, executed_queries

    def _execute_sandboxed(self, code: str, wrapped_clients: Dict, excel_files: List,
                           http_client: Optional[SafeHttpClient], *, loadables, params,
                           load_step_enabled: bool, cancel_event=None, span=None, company_filtered=False):
        """Run the code in a fresh sandboxed interpreter (see sandbox/).

        The wrapped clients never leave this process: the child sees a proxy
        whose `execute_query` comes back here over a pipe, so capture, the
        per-query timeout, rate limits, quotas and SQL validation all run on
        the trusted side exactly as they did in-process.
        """
        helpers = None if company_filtered else self.sandbox_helpers
        lists_sink = getattr(helpers, "lists", None)
        browser = getattr(helpers, "browser", None)
        llm_helper = getattr(helpers, "llm", None)

        def _execute_query(client_key: str, args: list, kwargs: dict):
            client = wrapped_clients.get(client_key)
            if client is None:
                raise KeyError(
                    f"ds_clients[{client_key!r}] does not exist. "
                    f"Available client keys: {list(wrapped_clients.keys())}"
                )
            if not hasattr(client, "execute_query"):
                raise AttributeError(
                    f"ds_clients[{client_key!r}] is a tool provider, not a queryable "
                    "data source; it has no execute_query()."
                )
            return client.execute_query(*args, **kwargs)

        job = SandboxJob(
            mode="data",
            code=code,
            files=list(excel_files or []),
            loadables=loadables,
            params=params,
            client_keys=[str(k) for k in (wrapped_clients or {}).keys()],
            search_summaries=any(getattr(c, "search_summary_results", False) is True for c in wrapped_clients.values()),
            client_aliases=dict(getattr(wrapped_clients, "former", None) or {}),
            http_enabled=http_client is not None,
            load_step_enabled=load_step_enabled,
            lists_enabled=lists_sink is not None,
            browser_enabled=browser is not None,
            llm_enabled=llm_helper is not None,
            secrets=dict(getattr(helpers, "secrets", None) or {}),
        )

        def _cancel_queries():
            for client in wrapped_clients.values():
                if isinstance(client, QueryCapturingClientWrapper):
                    client.cancel_active_query()

        result = _run_sandbox_job(
            job,
            execute_query=_execute_query,
            http_get=http_client.get if http_client is not None else None,
            http_batch_get=http_client.batch_get if http_client is not None else None,
            lists_submit=lists_sink.submit if lists_sink is not None else None,
            lists_available=lists_sink.names if lists_sink is not None else None,
            browser_call=browser.call if browser is not None else None,
            llm_call=llm_helper.call if llm_helper is not None else None,
            limits=SandboxLimits.for_org(self.organization_settings).with_timeout(self.sandbox_timeout_s),
            cancel_event=cancel_event,
            on_abort=_cancel_queries,
            log=self.logger or logger,
        )
        if span is not None:
            span.set_attribute("code_execution.sandbox", "subprocess")
            span.set_attribute("code_execution.sandbox_spawn_ms", result.spawn_ms)
            span.set_attribute("code_execution.sandbox_total_ms", result.total_ms)
            ll = (result.applied or {}).get("landlock") or {}
            span.set_attribute("code_execution.sandbox_landlock", bool(ll.get("applied")))
        return result.df, result.stdout

    def _execute_inprocess(self, code: str, wrapped_clients: Dict, excel_files: List,
                           http_client: Optional[SafeHttpClient], *, loadables, params,
                           load_step_enabled: bool, span=None):
        """Pre-sandbox behavior: exec() inside this worker. Debug only
        (BOW_CODE_SANDBOX=inprocess); generated code shares the API
        process, its memory, and its environment."""
        if span is not None:
            span.set_attribute("code_execution.sandbox", "inprocess")
        load_step, load_entity = self._build_loadable_closures(
            loadables, enable_load_step=load_step_enabled
        )
        local_namespace = {
            'pd': pd,
            'np': np,
            CLIENTS_GLOBAL: wrapped_clients,
            'excel_files': excel_files,
            'load_step': load_step,
            'load_entity': load_entity,
            'read_text': _build_read_text(excel_files),
        }
        if http_client is not None:
            local_namespace['http'] = http_client
        helpers = self.sandbox_helpers
        _sink = getattr(helpers, "lists", None)
        _drv = getattr(helpers, "browser", None)
        local_lists = ListsHelper(_sink.submit, _sink.names) if _sink is not None else None
        local_browser = BrowserHelper(_drv.call) if _drv is not None else None
        _llm = getattr(helpers, "llm", None)
        local_llm = LLMHelper(_llm.call) if _llm is not None else None

        wait_started = _time.monotonic()
        router = _stdout_router()
        capture_started_at = _time.monotonic()
        stdout_capture = io.StringIO()
        router.bind(stdout_capture)
        try:
            with _tracer.start_as_current_span("code_execution.stdout_lock") as lock_span:
                lock_span.set_attribute("code_execution.lock_wait_ms", round((capture_started_at - wait_started) * 1000.0, 3))
                lock_span.set_attribute("code_execution.code_chars", len(code or ""))
                exec_dataframe_code(code, local_namespace, search_summaries=any(
                    getattr(c, "search_summary_results", False) is True for c in wrapped_clients.values()
                ))
                generate_df = local_namespace.get('generate_df')
                if not generate_df:
                    raise Exception("No generate_df function found in code")
                df = self._invoke_generate_df(
                    generate_df, wrapped_clients, excel_files, http_client,
                    load_step=load_step, load_entity=load_entity,
                    params=params, lists=local_lists, browser=local_browser, llm=local_llm,
                    secrets=dict(getattr(helpers, "secrets", None) or {}),
                )
                output_log = stdout_capture.getvalue()
                lock_span.set_attribute("code_execution.lock_held_ms", round((_time.monotonic() - capture_started_at) * 1000.0, 3))
        except BaseException as exc:
            _attach_partial_stdout(exc, stdout_capture)
            raise
        finally:
            router.unbind()
            stdout_capture.close()
        return df, output_log

    @staticmethod
    def _raise_if_a_refusal_was_caught(timings: List[dict], cause: Optional[BaseException] = None) -> None:
        """Raise the first policy refusal this attempt recorded, when the code
        caught it and then returned or raised something else. The code loop
        then stops and audits it as it does a refusal that escaped."""
        for timing in timings or []:
            kind = timing.get("refusal") if isinstance(timing, dict) else None
            if not kind:
                continue
            text = str(timing.get("error_message") or timing.get("error") or "")
            if kind == "table_access":
                refusal: CodeSecurityError = TableAccessError(text)
                refusal.refused_by = timing.get("refused_by")
            else:
                refusal = UnsafeSQLError(text)
            if cause is not None:
                # The error the code raised is not reported; its type is kept
                # here (without its message, which may quote data).
                logger.info(
                    "code_execution.caught_refusal_replaces_error %s%s",
                    describe_for_log(cause),
                    f" sandbox_type={_loggable_name(cause.exc_type)}"
                    if isinstance(getattr(cause, "exc_type", None), str) else "",
                )
            raise refusal from cause

    @staticmethod
    def _raise_if_query_errors_were_swallowed(df, timings: List[dict], span=None) -> None:
        """Turn a silently-empty result into a real failure.

        Only fires when BOTH hold: the returned frame is empty, and at least one
        `execute_query` call recorded an error. Either alone is legitimate — a
        query can correctly return no rows, and code can recover from a failed
        query and go on to return real data.
        """
        access_refusal = next((t["access_refusal"] for t in (timings or [])
                               if isinstance(t, dict) and t.get("access_refusal")), None)
        terminal_errors = [str(t["error"]) for t in (timings or []) if t.get("error") and t.get("terminal")]
        if terminal_errors:
            error = SwallowedQueryError(terminal_errors)
            error.access_refusal = access_refusal
            error.terminal_execution_error = True
            raise error
        if df is None or not isinstance(df, pd.DataFrame) or not df.empty:
            return
        errors = [
            str(t.get("error"))
            for t in (timings or [])
            if isinstance(t, dict) and t.get("error")
        ]
        if not errors:
            return
        if span is not None:
            span.set_attribute("code_execution.swallowed_query_errors", len(errors))
        error = SwallowedQueryError(errors)
        error.access_refusal = access_refusal
        raise error

    def _build_http_client(self) -> Optional["MeteredHttp"]:
        """Return the code's `http` client when `enable_sandbox_web_fetch` is
        on, else None. A conversation that switched off web_fetch
        (report.tools) gets none. Each attempt gets a fresh URL budget."""
        settings = self.organization_settings
        if settings is None:
            return None
        from app.schemas.report_api_settings import report_disabled_tools
        if "web_fetch" in report_disabled_tools(getattr(self.context_hub, "report", None)):
            return None
        sb = sandbox_settings(settings)
        if not sb.web_fetch:
            return None
        texts = getattr(self.sandbox_helpers, "page_texts", None)
        return MeteredHttp(SafeHttpClient(), max_urls=sb.max_urls, page_texts=texts)

    def _load_step_enabled(self) -> bool:
        """Whether `load_step` is enabled for this org (default off)."""
        settings = self.organization_settings
        if settings is None:
            return False
        try:
            cfg = settings.get_config("enable_load_step")
        except Exception:
            return False
        return bool(getattr(cfg, "value", False))

    @staticmethod
    def _build_loadable_closures(loadables: Optional[Dict], *, enable_load_step: bool = True):
        """See sandbox.namespace.build_loadable_closures."""
        return _build_loadable_closures_impl(loadables, enable_load_step=enable_load_step)

    @staticmethod
    def _invoke_generate_df(
        fn: Callable, wrapped_clients: Dict, excel_files: List,
        http_client: Optional[SafeHttpClient],
        load_step: Optional[Callable] = None, load_entity: Optional[Callable] = None,
        params: Optional[Dict] = None,
        lists: Any = None, browser: Any = None, llm: Any = None,
        secrets: Optional[Dict[str, str]] = None,
    ):
        """See sandbox.namespace.invoke_generate_df."""
        return _invoke_generate_df_impl(
            fn, wrapped_clients, excel_files, http_client,
            load_step=load_step, load_entity=load_entity, params=params,
            lists=lists, browser=browser, llm=llm, secrets=secrets,
        )

    def _llm_progress_probe(self):
        """The latest progress of this run's `llm` calls (None: no llm)."""
        llm = getattr(self.sandbox_helpers, "llm", None) if self.sandbox_helpers is not None else None
        if llm is None:
            return None
        llm.last_progress = None
        return lambda: llm.last_progress

    async def execute_code_async(self, *, code: str, ds_clients: Dict, excel_files: List,
                                 captured_timings: Optional[List[dict]] = None,
                                 captured_queries: Optional[List[str]] = None,
                                 loadables: Optional[Dict] = None,
                                 params: Optional[Dict] = None,
                                 query_attribution: Optional[Dict[str, Any]] = None,
                                 hold_heavy_queries: bool = False) -> Tuple[pd.DataFrame, str, List[str]]:
        """Run execute_code in a thread so it doesn't block the event loop.

        ``query_attribution`` names the code attempt (and the live progress
        sink) on the connection's query history; passed explicitly because
        this runs inside an async generator, where a context variable set and
        reset across yields would land in different contexts.
        """
        loop = asyncio.get_running_loop()
        if self.usage_context is not None:
            self.usage_context.loop = loop
        with _tracer.start_as_current_span("code_execution.execute_code_async") as span:
            span.set_attribute("code_execution.pool_max_workers", _CODE_EXEC_POOL._max_workers)
            span.set_attribute("code_execution.code_chars", len(code or ""))
            started = _time.monotonic()
            worker_context = contextvars.copy_context()
            # Set when the awaiting task is cancelled (tool timeout, user
            # stop): the sandbox runner polls it and kills the child, so a
            # cancelled tool no longer leaves generated code running.
            cancel_event = threading.Event()

            def _run_execute_code():
                return worker_context.run(
                    self.execute_code,
                    code=code,
                    ds_clients=ds_clients,
                    excel_files=excel_files,
                    captured_timings=captured_timings,
                    captured_queries=captured_queries,
                    loadables=loadables,
                    params=params,
                    cancel_event=cancel_event,
                    **({"query_attribution": query_attribution} if query_attribution else {}),
                    **({"hold_heavy_queries": True} if hold_heavy_queries else {}),
                )

            try:
                result = await loop.run_in_executor(_CODE_EXEC_POOL, _run_execute_code)
            except asyncio.CancelledError:
                # Kill the sandbox child, then let sources abandon any query
                # that was still in flight on their side.
                cancel_event.set()
                for client in ds_clients.values():
                    cancel = getattr(client, "_cancel_pending", None)
                    if cancel:
                        await cancel()
                raise
            span.set_attribute("code_execution.total_ms", round((_time.monotonic() - started) * 1000.0, 3))
            return result

    def _retry_feedback(self, exc: BaseException, message: str) -> str:
        """What the coder's next attempt sees about a failed run, under this
        organization's "Allow LLM to see data" setting."""
        return format_execution_failure(exc, message, allow_llm_see_data(self.organization_settings))

    def get_df_info(self, df: pd.DataFrame) -> Dict:
        """Extract comprehensive information from a DataFrame."""
        def convert_to_native(obj):
            if isinstance(obj, (np.int64, np.int32, np.int16, np.int8)):
                return int(obj)
            if isinstance(obj, (np.float64, np.float32, np.float16)):
                return float(obj)
            if isinstance(obj, np.bool_):
                return bool(obj)
            if isinstance(obj, (np.datetime64, datetime.datetime, datetime.date)):
                return pd.Timestamp(obj).isoformat()
            if isinstance(obj, pd.Timestamp):
                return obj.isoformat()
            if isinstance(obj, datetime.time):
                return obj.isoformat()
            if isinstance(obj, (datetime.timedelta, pd.Timedelta)):
                return str(obj)
            if isinstance(obj, np.ndarray):
                return obj.tolist()
            if isinstance(obj, uuid.UUID):
                return str(obj)
            # Fallback for any other non-JSON-serializable types
            try:
                json.dumps(obj)
                return obj
            except (TypeError, ValueError):
                return str(obj)
        def make_hashable(value: Any) -> Any:
            """
            Convert potentially unhashable values (dict, list, set, ndarray, Timestamp)
            into a hashable representation so nunique/value_counts won't crash.
            """
            try:
                # Fast path: already hashable
                hash(value)
                return value
            except Exception:
                pass
            # Normalize common container types
            if isinstance(value, (pd.Timestamp, datetime.date)):
                return pd.Timestamp(value).isoformat()
            if isinstance(value, np.ndarray):
                return tuple(value.tolist())
            if isinstance(value, (list, tuple)):
                try:
                    return tuple(make_hashable(v) for v in value)
                except Exception:
                    return tuple(str(v) for v in value)
            if isinstance(value, set):
                try:
                    return tuple(sorted(make_hashable(v) for v in value))
                except Exception:
                    return tuple(sorted(str(v) for v in value))
            if isinstance(value, dict):
                try:
                    # Stable, readable representation
                    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
                except Exception:
                    # Fallback to tuple of items
                    try:
                        return tuple(sorted((str(k), str(v)) for k, v in value.items()))
                    except Exception:
                        return str(value)
            # Final fallback
            try:
                return str(value)
            except Exception:
                return None

        info_dict = {
            "total_rows": int(len(df)),
            "total_columns": int(len(df.columns)),
            "column_info": {},
            "memory_usage": int(df.memory_usage(deep=True).sum()),
            "dtypes_count": {str(k): int(v) for k, v in df.dtypes.value_counts().items()},
        }
        # describe(include='all') may fail on unhashable objects (e.g., dict cells). Guard it.
        try:
            desc_dict = df.describe(include='all').to_dict()
        except Exception:
            desc_dict = {}
        for column in df.columns:
            column_info = {
                "dtype": str(df[column].dtype),
                "non_null_count": int(df[column].count()),
                "memory_usage": int(df[column].memory_usage(deep=True)),
                "null_count": int(df[column].isna().sum()),
                # nunique may fail for unhashable objects; fall back to a hashable projection
                "unique_count": 0,
            }
            try:
                column_info["unique_count"] = int(df[column].nunique(dropna=True))
            except Exception:
                try:
                    projected = df[column].map(make_hashable)
                    column_info["unique_count"] = int(projected.nunique(dropna=True))
                except Exception:
                    column_info["unique_count"] = 0
            if column in desc_dict:
                try:
                    stats = {stat: convert_to_native(value) for stat, value in desc_dict[column].items() if pd.notna(value)}
                    column_info.update(stats)
                except Exception:
                    # Best-effort; skip stats if conversion fails
                    pass
            info_dict["column_info"][column] = column_info
        return info_dict

    async def format_df_for_widget_async(self, df: pd.DataFrame, max_rows: Optional[int] = None) -> Dict:
        """format_df_for_widget on the code-execution pool.

        It runs pandas over the FULL result (describe(), deep memory usage,
        nunique) — ~200ms for a 200k-row frame — and awaited inline it held
        the event loop for that long, stalling parallel sibling tools and
        every token stream. Same function, same output; only the thread moves.
        """
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_CODE_EXEC_POOL, lambda: self.format_df_for_widget(df, max_rows))

    def format_df_for_widget(self, df: pd.DataFrame, max_rows: Optional[int] = None) -> Dict:
        """Format a DataFrame into a widget-compatible structure.

        Uses pandas' native JSON serialization which handles datetime, time,
        timedelta, numpy types, NaN/NaT, and other edge cases robustly.

        Args:
            df: The DataFrame to format
            max_rows: Maximum rows to include. If None, uses organization setting
                      'limit_row_count' or defaults to 1000.
        """
        # Determine row limit: None means no limit (disabled)
        row_limit_disabled = False
        if max_rows is None:
            if self.organization_settings is not None:
                try:
                    limit_config = self.organization_settings.get_config("limit_row_count")
                    # "Set to 0 for no limit": a non-positive value means no cap,
                    # regardless of the persisted state flag (the state may be
                    # stored as ENABLED because the schema-level validator that
                    # maps <=0 to DISABLED does not run when a FeatureConfig is
                    # rebuilt through the settings-update path).
                    value = int(limit_config.value)
                    if limit_config.state == FeatureState.DISABLED or value <= 0:
                        row_limit_disabled = True
                    else:
                        max_rows = value
                except (AttributeError, TypeError, ValueError):
                    max_rows = 1000
            else:
                max_rows = 1000
        bow_source = df.attrs.get("bow_source")
        if bow_source:
            from app.schemas.bow_source_schema import MAX_ROWS
            if len(df) > MAX_ROWS:
                raise ValueError("BOW output exceeds 10,000 rows; narrow or aggregate before saving")
            row_limit_disabled = True  # materialize the complete bounded result
        df = bytes_columns_as_text(df)
        titles = df.attrs.get(COLUMN_TITLES_ATTR) if isinstance(df.attrs, dict) else None
        titles = titles if isinstance(titles, dict) else {}
        columns, used = [], set()
        for col in df.columns:
            header = str(titles.get(col) or col)
            if header in used:
                # Two columns must never read the same; the name tells them apart.
                header = f"{header} ({col})"
            used.add(header)
            columns.append({"headerName": header, "field": str(col)})
        if df.empty:
            rows = []
            df_info = {
                "total_rows": 0,
                "total_columns": int(len(df.columns)),
                "column_info": {str(col): {
                    "dtype": str(df[col].dtype),
                    "non_null_count": 0,
                    "memory_usage": 0,
                    "null_count": 0,
                    "unique_count": 0,
                } for col in df.columns},
                "memory_usage": int(df.memory_usage(deep=True).sum()),
                "dtypes_count": {str(k): int(v) for k, v in df.dtypes.value_counts().items()},
            }
        else:
            # Use pandas' native JSON serialization for robust type handling:
            # - date_format='iso' handles datetime, date, time, Timestamp
            # - default_handler=str catches anything else (UUID, Decimal, etc.)
            df_to_serialize = df if row_limit_disabled else df.head(max_rows)
            rows = json.loads(
                df_to_serialize.to_json(orient='records', date_format='iso', default_handler=str)
            )
            df_info = self.get_df_info(df)
        if bow_source:
            df_info["source"] = {"id": "builtin:bow", "name": "BOW", "complete": True}
        return {
            "rows": rows,
            "columns": columns,
            "loadingColumn": False,
            "info": df_info,
        }

    async def generate_and_execute_stream(
        self,
        *,
        data_model: Dict,
        prompt: str,
        schemas: str,
        ds_clients: Dict,
        excel_files: List,
        code_context_builder: 'CodeContextBuilder',
        code_generator_fn: Callable,
        max_retries: int = 2,
        sigkill_event=None,
    ):
        """
        Async generator that yields dict events:
          { "type": "progress"|"stdout", "payload": {...} }
        At the end, returns (df, code, code_and_error_messages, execution_log)
        """
        retries = 0
        code_and_error_messages: List[Tuple[str, str]] = []
        final_code = ""
        exec_df = pd.DataFrame()
        execution_log = ""
        executed_successfully = False
        while retries < max_retries:
            # Cooperative cancellation check at loop start
            if sigkill_event and hasattr(sigkill_event, 'is_set') and sigkill_event.is_set():
                break

            yield {"type": "progress", "payload": {"stage": "code_generation", "attempt": retries}}
            try:
                # Cancellation before expensive LLM call
                if sigkill_event and hasattr(sigkill_event, 'is_set') and sigkill_event.is_set():
                    break
                _t_codegen = _time.monotonic()
                final_code = await code_generator_fn(
                    data_model=data_model,
                    prompt=prompt,
                    schemas=schemas,
                    ds_clients=ds_clients,
                    excel_files=excel_files,
                    code_and_error_messages=code_and_error_messages,
                    memories="",
                    previous_messages="",
                    retries=retries,
                    prev_data_model_code_pair=None,
                    sigkill_event=sigkill_event,
                    code_context_builder=code_context_builder,
                )
                codegen_ms = round((_time.monotonic() - _t_codegen) * 1000.0, 1)
                yield {"type": "progress", "payload": {"stage": "code_generated", "attempt": retries, "code": final_code, "timing": False}}
            except Exception as e:
                msg = f"Code generation error: {str(e)}"
                code_and_error_messages.append((final_code, msg))
                yield {"type": "stdout", "payload": msg}
                retries += 1
                if getattr(e, "terminal_execution_error", False):
                    break
                if retries < max_retries:
                    yield {"type": "progress", "payload": {"stage": "retry", "attempt": retries, "timing": False}}
                continue

            # Executing code
            yield {"type": "progress", "payload": {"stage": "data_query_execution", "attempt": retries}}
            try:
                # Cancellation before executing user code
                if sigkill_event and hasattr(sigkill_event, 'is_set') and sigkill_event.is_set():
                    break
                _t_exec = _time.monotonic()
                query_timings: List[dict] = []
                exec_df, execution_log, executed_queries = await self.execute_code_async(
                    code=final_code, ds_clients=ds_clients, excel_files=excel_files, captured_timings=query_timings
                )
                execution_ms = round((_time.monotonic() - _t_exec) * 1000.0, 1)
                yield {
                    "type": "progress",
                    "payload": {
                        "stage": "post_execution",
                        "attempt": retries,
                        "execution_ms": execution_ms,
                    },
                }
                executed_successfully = True
                break
            except Exception as e:
                msg = augment_db_error_hint(f"Execution error: {str(e)}")
                code_and_error_messages.append((final_code, self._retry_feedback(e, msg)))
                yield {"type": "stdout", "payload": msg}
                retries += 1
                if getattr(e, "terminal_execution_error", False):
                    break
                if retries < max_retries:
                    yield {"type": "progress", "payload": {"stage": "retry", "attempt": retries, "timing": False}}
                continue

        # If cancelled, emit a final done with empty results to let caller stop cleanly
        if sigkill_event and hasattr(sigkill_event, 'is_set') and sigkill_event.is_set():
            yield {
                "type": "done",
                "payload": {
                    "df": pd.DataFrame(),
                    "code": final_code,
                    "errors": code_and_error_messages,
                    "execution_log": execution_log,
                    "executed_queries": [],
                    "query_timings": [],
                    "codegen_ms": None,
                    "execution_ms": None,
                },
            }
            return
        else:
            # If we never executed successfully (e.g., validation failed up to max retries),
            # signal failure by returning df=None so callers can treat as error.
            if not executed_successfully and code_and_error_messages:
                yield {
                    "type": "done",
                    "payload": {
                        "df": None,
                        "code": final_code,
                        "errors": code_and_error_messages,
                        "execution_log": execution_log,
                        "executed_queries": [],
                        "query_timings": [],
                        "codegen_ms": None,
                        "execution_ms": None,
                    },
                }
            else:
                # Emit a final done event carrying the results instead of returning values
                yield {
                    "type": "done",
                    "payload": {
                        "df": exec_df,
                        "code": final_code,
                        "errors": [],
                        "attempt_errors": code_and_error_messages,
                        "execution_log": execution_log,
                        "executed_queries": executed_queries,
                        "query_timings": query_timings,
                        "codegen_ms": codegen_ms,
                        "execution_ms": execution_ms,
                    },
                }

    async def generate_and_execute_stream_v2(
        self,
        *,
        request: CodeGenRequest,
        ds_clients: Dict,
        excel_files: List,
        code_context_builder: Optional['CodeContextBuilder'] = None,
        code_generator_fn: Callable = None,
        sigkill_event=None,
        loadable_resolver_fn: Optional[Callable] = None,
        params: Optional[Dict] = None,
        param_specs: Optional[List] = None,
        printed_output_is_result: bool = False,
    ):
        """
        V2: Typed context-based generator. Yields the same event shapes as v1.

        `params`: resolved parameter values injected into generate_df when the
        generated code declares a `params` argument.

        `printed_output_is_result`: for inspection, whose prompt makes print()
        the deliverable and allows `return None`. An attempt that queried the
        source (or had files to read) and printed something is then a success
        even though it returned no frame, instead of being discarded and
        regenerated.
        """
        retries = 0
        # Respect explicit values (including 0→1). `or 2` was swallowing
        # retries=0 and silently running two attempts. Unset falls back to the
        # org's `limit_code_retries` setting.
        _req_retries = getattr(request, "retries", None)
        if _req_retries is not None:
            max_retries = max(1, int(_req_retries))
        else:
            max_retries = code_retries_setting(self.organization_settings)
        code_and_error_messages: List[Tuple[str, str]] = []
        final_code = ""
        exec_df = pd.DataFrame()
        execution_log = ""
        executed_successfully = False
        ctx: CodeGenContext = request.context
        # Derive prompt/schemas for legacy generator signature
        derived_prompt = ctx.user_prompt
        derived_interpreted_prompt = ctx.interpreted_prompt
        derived_schemas = ctx.schemas_excerpt

        # Hoisted so the wrapper's capture survives an exception inside
        # execute_code_async — the failure branch can surface the failing SQL.
        query_timings: List[dict] = []
        executed_queries: List[str] = []
        # One rewrite per run for a query whose shape is heavy on the source
        # (query_cost): the first such query is held back and the coder is
        # told why, outside the retry budget. After that queries run as
        # written, so the check can cost one generation and never the answer.
        # Only with the org's "Query cost check" setting on.
        hold_heavy_queries = query_cost.enabled(self.organization_settings)

        while retries < max_retries:
            if sigkill_event and hasattr(sigkill_event, 'is_set') and sigkill_event.is_set():
                break
            yield {"type": "progress", "payload": {"stage": "code_generation", "attempt": retries}}
            try:
                if sigkill_event and hasattr(sigkill_event, 'is_set') and sigkill_event.is_set():
                    break
                # Call code generator with typed context and legacy params populated from context
                _t_codegen = _time.monotonic()
                async for _codegen_event in _await_with_progress_heartbeat(
                    code_generator_fn(
                        data_model={},
                        prompt=derived_prompt,
                        interpreted_prompt=derived_interpreted_prompt,
                        schemas=derived_schemas,
                        ds_clients=ds_clients,
                        excel_files=excel_files,
                        code_and_error_messages=code_and_error_messages,
                        memories="",
                        previous_messages="",
                        retries=retries,
                        prev_data_model_code_pair=None,
                        sigkill_event=sigkill_event,
                        code_context_builder=None,
                        context=ctx,
                    ),
                    stage="code_generation",
                    attempt=retries,
                    sigkill_event=sigkill_event,
                ):
                    if _codegen_event["type"] == "_result":
                        final_code = _codegen_event["value"]
                    else:
                        yield _codegen_event
                if _stop_requested(sigkill_event):
                    break
                codegen_ms = round((_time.monotonic() - _t_codegen) * 1000.0, 1)
                yield {"type": "progress", "payload": {"stage": "code_generated", "attempt": retries, "code": final_code, "timing": False}}
            except Exception as e:
                msg = f"Code generation error: {str(e)}"
                code_and_error_messages.append((final_code, msg))
                yield {"type": "stdout", "payload": msg}
                retries += 1
                if getattr(e, "terminal_execution_error", False):
                    break
                if retries < max_retries:
                    yield {"type": "progress", "payload": {"stage": "retry", "attempt": retries, "timing": False}}
                continue

            # Pre-resolve load_step()/load_entity() references before exec. A
            # resolution miss is folded into the error feedback so the coder
            # regenerates (same path as a bad column), rather than failing the
            # sandbox call.
            loadables = None
            saved_queries: list = []
            if loadable_resolver_fn is not None and final_code:
                try:
                    step_refs, entity_refs = extract_loadable_refs(final_code)
                    if step_refs or entity_refs:
                        from app.ai.code_execution.loadables import extract_entity_calls
                        plain_entity_refs, entity_calls = extract_entity_calls(final_code)
                        # Only code that passes values needs the third
                        # argument, so a two-argument resolver keeps working.
                        resolved = await (
                            loadable_resolver_fn(step_refs, plain_entity_refs, entity_calls=entity_calls)
                            if entity_calls else loadable_resolver_fn(step_refs, plain_entity_refs)
                        )
                        from app.ai.code_execution.loadables import ViewerLoadables
                        loadables = ViewerLoadables(resolved)
                        # The saved queries this attempt reads, for the result card.
                        saved_queries = list(resolved.get("saved_queries") or [])
                        resolve_errors = resolved.get("errors") or []
                        if resolve_errors:
                            msg = "Loadable resolution failed: " + " | ".join(resolve_errors)
                            code_and_error_messages.append((final_code, msg))
                            yield {"type": "stdout", "payload": msg}
                            retries += 1
                            if retries < max_retries:
                                yield {"type": "progress", "payload": {"stage": "retry", "attempt": retries, "timing": False}}
                            continue
                except Exception as e:
                    msg = f"Loadable resolution error: {str(e)}"
                    yield {"type": "stdout", "payload": msg}
                    if getattr(e, "terminal_execution_error", False):
                        # The caller's state is gone (its transaction): neither
                        # running this code nor regenerating it can recover.
                        code_and_error_messages.append((final_code, msg))
                        break

            yield {"type": "progress", "payload": {"stage": "data_query_execution", "attempt": retries}}
            try:
                if sigkill_event and hasattr(sigkill_event, 'is_set') and sigkill_event.is_set():
                    break
                from app.ai.code_execution.query_params import check_date_range_code, ParamError
                date_errors = check_date_range_code(final_code, param_specs or [])
                if date_errors:
                    raise ParamError("; ".join(date_errors))
                _t_exec = _time.monotonic()
                # Fresh per-attempt capture — on success we keep these; on
                # exception the wrapper's partial writes still reach the outer
                # scope so the failure branch can surface the failing SQL / DB error.
                query_timings.clear()
                executed_queries.clear()
                # Neither may carry over from an earlier attempt: the stdout
                # reported for this run is the attempt that produced it.
                exec_df = None
                execution_log = ""
                # A query waiting for a connection slot reports it here; the
                # heartbeat streams it as a "waiting_for_slot" stage.
                _slot_wait: Dict[str, Any] = {"value": None}

                def _slot_sink(value, _holder=_slot_wait):
                    _holder["value"] = value

                try:
                    async for _execution_event in _await_with_progress_heartbeat(
                        self.execute_code_async(
                            code=final_code,
                            ds_clients=ds_clients,
                            excel_files=excel_files,
                            captured_timings=query_timings,
                            captured_queries=executed_queries,
                            loadables=loadables,
                            params=params,
                            query_attribution={"code_attempt": retries + 1, "progress_sink": _slot_sink},
                            hold_heavy_queries=hold_heavy_queries,
                        ),
                        stage="data_query_execution",
                        attempt=retries,
                        sigkill_event=sigkill_event,
                        status_probe=lambda _holder=_slot_wait: _holder["value"],
                        progress_probe=self._llm_progress_probe(),
                    ):
                        if _execution_event["type"] == "_result":
                            exec_df, execution_log, _ = _execution_event["value"]
                        else:
                            yield _execution_event
                except CodeSecurityError as escaped:
                    if not _the_agent_wrote_what_was_refused(escaped):
                        # A call's shape (or an admin's stored search) is not
                        # what the agent wrote; a refusal of what it wrote,
                        # caught earlier, is the one the audit names.
                        self._raise_if_a_refusal_was_caught(query_timings, cause=escaped)
                    raise
                except Exception as exec_error:
                    self._raise_if_a_refusal_was_caught(query_timings, cause=exec_error)
                    raise
                # Before honouring a Stop: a refusal the run caught before it
                # was stopped is still reported.
                self._raise_if_a_refusal_was_caught(query_timings)
                if _stop_requested(sigkill_event):
                    break
                # The code caught the held-back query and returned something
                # else: that result is missing the query's rows. A terminal
                # entry (an admin cancelled a later query) wins: no rewrite.
                held = None if _has_terminal_timing(query_timings) else _held_back_for_cost(query_timings)
                if held:
                    raise QueryCostError.from_message(held)
                execution_ms = round((_time.monotonic() - _t_exec) * 1000.0, 1)
                yield {
                    "type": "progress",
                    "payload": {
                        "stage": "post_execution",
                        "attempt": retries,
                        "execution_ms": execution_ms,
                    },
                }
                # Treat None/empty-columns DataFrame as a soft failure so the
                # LLM gets a chance to fix defensive stub code that never
                # actually calls execute_query — but only when there's an SQL
                # client or file to query against. URL-fetch-only runs (no
                # ds_clients, no excel_files) legitimately may have nothing
                # to return; the printed output is the deliverable.
                _has_queryable_source = bool(ds_clients) or bool(excel_files)
                _no_frame = exec_df is None or not hasattr(exec_df, 'columns') or len(exec_df.columns) == 0
                if _no_frame and printed_output_is_result and _printed_from_the_data(
                    execution_log, executed_queries, query_timings, excel_files,
                ):
                    _no_frame = False
                if _has_queryable_source and _no_frame:
                    msg = (
                        "Code executed but returned None or an empty DataFrame (0 columns). "
                        "You MUST call ds_clients[\"<client_key>\"].execute_query(...) using the "
                        "EXACT client_key from <connection_clients> and return the resulting DataFrame. "
                        "Do NOT return an empty pd.DataFrame() as a defensive fallback and do NOT "
                        "wrap the query in 'if client is None' branches — the client_key is guaranteed to exist."
                    )
                    code_and_error_messages.append((final_code, msg))
                    yield {"type": "stdout", "payload": msg}
                    retries += 1
                    if retries < max_retries:
                        yield {"type": "progress", "payload": {"stage": "retry", "attempt": retries, "timing": False}}
                    continue
                if exec_df is None or not hasattr(exec_df, "columns"):
                    exec_df = pd.DataFrame()
                executed_successfully = True
                break
            except CodeSecurityError as e:
                # Tag security violations distinctly so callers can audit them
                if isinstance(e, UnsafePythonError):
                    violation_type = "unsafe_python"
                elif isinstance(e, TableAccessError):
                    violation_type = "table_access"
                else:
                    violation_type = "unsafe_sql"
                msg = f"Security violation ({violation_type}): {str(e)}"
                code_and_error_messages.append((final_code, msg))
                yield {"type": "security_violation", "payload": {"violation_type": violation_type, "message": str(e), "code_snippet": final_code[:500]}}
                yield {"type": "stdout", "payload": msg}
                if violation_type == "unsafe_python":
                    # AST validation runs BEFORE exec() — nothing has executed,
                    # so this is a correctable style problem (e.g. the coder
                    # used getattr()). Feed the violation back and regenerate.
                    retries += 1
                    if retries < max_retries:
                        yield {"type": "progress", "payload": {"stage": "retry", "attempt": retries, "timing": False}}
                    continue
                # unsafe_sql fires mid-execution (a write query reached a real
                # client wrapper), so the attempt is not safely repeatable.
                break
            except Exception as e:
                # A terminal error or timing entry (an admin cancelled a query,
                # even one the code ran after catching the cost refusal) ends
                # the run before any rewrite: nothing is generated or sent again.
                terminal = bool(getattr(e, "terminal_execution_error", False)) or _has_terminal_timing(query_timings)
                held = None if terminal else _held_back_for_cost(query_timings)
                if held and hold_heavy_queries:
                    # Nothing reached the source. The reason goes to the next
                    # attempt, which runs as written; not a failed retry.
                    hold_heavy_queries = False
                    code_and_error_messages.append((final_code, held))
                    yield {"type": "stdout", "payload": held}
                    yield {"type": "progress", "payload": {"stage": "retry", "attempt": retries, "timing": False}}
                    continue
                msg = augment_db_error_hint(f"Execution error: {str(e)}")
                code_and_error_messages.append((final_code, self._retry_feedback(e, msg)))
                yield {"type": "stdout", "payload": msg}
                retries += 1
                if terminal:
                    break
                if retries < max_retries:
                    yield {"type": "progress", "payload": {"stage": "retry", "attempt": retries, "timing": False}}
                continue

        if _stop_requested(sigkill_event):
            # `stopped` lets the tool report a user stop instead of an empty
            # success (no widget/step for a query the user aborted).
            yield {
                "type": "done",
                "payload": {
                    "df": pd.DataFrame(),
                    "code": final_code,
                    "errors": code_and_error_messages,
                    "execution_log": execution_log,
                    "executed_queries": [],
                    "query_timings": [],
                    "codegen_ms": None,
                    "execution_ms": None,
                    "stopped": True,
                },
            }
            return
        else:
            if not executed_successfully and code_and_error_messages:
                yield {
                    "type": "done",
                    "payload": {
                        "df": None,
                        "code": final_code,
                        "errors": code_and_error_messages,
                        "execution_log": execution_log,
                        "executed_queries": executed_queries,
                        "query_timings": query_timings,
                        "codegen_ms": None,
                        "execution_ms": None,
                    },
                }
            else:
                yield {
                    "type": "done",
                    "payload": {
                        "df": exec_df,
                        "code": final_code,
                        "errors": [],
                        "attempt_errors": code_and_error_messages,
                        "saved_queries": saved_queries,
                        "execution_log": execution_log,
                        "executed_queries": executed_queries,
                        "query_timings": query_timings,
                        "codegen_ms": codegen_ms,
                        "execution_ms": execution_ms,
                    },
                }

    async def execute_and_update_step(self,
                              data_model: Dict,
                              code_generator_fn: Callable,
                              db_clients: Dict = None,
                              excel_files: List = None,
                              step=None,  # Optional override for current step
                              **generator_kwargs) -> bool:
        """
        Execute code generation/execution process and update the step with results

        Args:
            data_model: The data model to generate code for
            code_generator_fn: Function that generates code
            db_clients: Database clients
            excel_files: Excel files
            step: Override for the step object (uses self.step if None)
            **generator_kwargs: Additional arguments to pass to code_generator_fn

        Returns:
            Boolean indicating if execution was successful
        """
        # Use provided step or fall back to instance step
        current_step = step or self.step
        if not current_step:
            if self.logger:
                self.logger.error("No step provided for execute_and_update_step")
            return False

        df, final_code, code_and_error_messages = await self.generate_and_execute_with_retries(
            data_model=data_model,
            code_generator_fn=code_generator_fn,
            db_clients=db_clients,
            excel_files=excel_files,
            step=current_step,
            max_retries=code_retries_setting(self.organization_settings),
            **generator_kwargs
        )
        
        # Check if the DataFrame has columns, which indicates success even if empty
        if len(df.columns) > 0:
            # Format the data for widget display
            widget_data = await self.format_df_for_widget_async(df)
            
            # Update step with data
            try:
                await self.project_manager.update_step_with_data(
                    self.db, current_step, widget_data,
                    organization_id=getattr(self.usage_context, "organization_id", None),
                )
            except Exception as e:
                if self.logger:
                    self.logger.error(f"Error updating step with data: {str(e)}")
                return False
            return True
        else:
            # Handle error case if all retries failed and we have no columns
            try:
                if self.report and self.head_completion and self.widget:
                    await self.project_manager.create_message(
                        report=self.report,
                        db=self.db,
                        message="I faced some issues while generating data. The result had no columns. Can you try explaining again?",
                        status="success",
                        completion=self.head_completion,
                        widget=self.widget,
                        role="ai_agent"
                    )
            except Exception as e:
                if self.logger:
                    self.logger.error(f"Error creating error message: {str(e)}")
            return False
