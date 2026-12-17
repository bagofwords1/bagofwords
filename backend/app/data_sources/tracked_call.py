"""Run a source call outside the code executor as a tracked, stoppable query.

Table previews and custom table previews query the source directly, not
through ``QueryCapturingClientWrapper`` (they apply their own read-only check
and row bound). This gives such a call what the wrapper gives every agent
query:

* it is **recorded** on the connection's query history (``query_executions``)
  and holds one of the connection's concurrent-query slots while it runs, so
  previews count against ``max_concurrent_queries`` like any other query;
* a connection manager's **kill** from the Queries view reaches it;
* the **user's Stop** reaches it: ``stop_event`` (the run's, from
  ``query_run_service.current_stop_event``) is watched while the call runs.

Either way the statement is cancelled at the source (``query_cancellation``,
for the drivers that support it) and the history row ends ``cancelled``.

Call it from a worker thread (the caller's ``asyncio.to_thread``): the source
call runs on a thread of its own so this one can watch it.
"""
from __future__ import annotations

import contextvars
import logging
import threading
from collections.abc import Callable
from typing import Any, TypeVar

from app.data_sources import query_executions

logger = logging.getLogger(__name__)

T = TypeVar("T")

# How often the watching thread looks for a kill or a stop.
WATCH_SECONDS = 0.25
# Longest a cancelled call keeps its slot while the source honours the cancel.
CANCEL_HOLD_SECONDS = 60.0


def run_tracked_call(
    client: Any,
    call: Callable[[], T],
    *,
    query_text: str | None,
    source: str,
    connection_id: str | None = None,
    connection_name: str | None = None,
    user_id: str | None = None,
    organization_id: str | None = None,
    max_concurrent_queries: int | None = None,
    stop_event: threading.Event | None = None,
    rows_of: Callable[[T], int | None] | None = None,
) -> T:
    """Run ``call()`` (which queries ``client``'s source) as one tracked query.

    Raises ``QueryRunStoppedError`` when ``stop_event`` is set (before the
    query started or while it ran), ``QueryKilledError`` when a connection
    manager killed it, ``ConnectionBusyError`` when no slot opened in time;
    otherwise returns or raises whatever ``call()`` did.
    """
    from app.data_sources import query_cancellation
    from app.data_sources.query_concurrency import DEFAULT_MAX_CONCURRENT_QUERIES

    def stopped() -> bool:
        return stop_event is not None and stop_event.is_set()

    if stopped():
        raise query_executions.QueryRunStoppedError()
    connection_id = connection_id or getattr(client, "_bow_connection_id", None)
    handle = None
    if connection_id:
        # Raises ConnectionBusyError / QueryKilledError / QueryRunStoppedError
        # with the row already closed.
        handle = query_executions.begin(
            connection_id=str(connection_id),
            limit=max_concurrent_queries or DEFAULT_MAX_CONCURRENT_QUERIES,
            wait_seconds=query_executions.slot_wait_seconds(None, source, True),
            query_text=query_text,
            meta={
                "organization_id": organization_id or getattr(client, "_bow_organization_id", None),
                "user_id": user_id,
                "data_source_id": getattr(client, "_bow_data_source_id", None),
                "source": source,
                "client_type": type(client).__name__,
                "killable": True,
            },
            connection_name=connection_name or getattr(client, "_bow_connection_name", None),
            should_abort=stopped,
        )

    holder: dict[str, Any] = {}
    # The source call sees what the caller's thread sees (asyncio.to_thread
    # copied the request's context to it), and this query's handle, so a
    # protected read records its policy on this row instead of opening a
    # second one (policy_history.record_protected_execution).
    context = contextvars.copy_context()

    def runner():
        from app.data_sources.policy_history import track_policy

        try:
            with track_policy(handle):
                holder["value"] = call()
        except BaseException as exc:  # handed to the watching thread
            holder["exc"] = exc

    thread = threading.Thread(target=context.run, args=(runner,), name="bow_tracked_call", daemon=True)
    thread.start()
    while thread.is_alive():
        killed = handle is not None and handle.killed
        if killed or stopped():
            outcome = query_cancellation.cancel_thread(client, thread.ident)
            logger.info("%s on connection %s %s; source cancellation: %s", source, connection_id,
                        "killed by a connection admin" if killed else "stopped by its user", outcome)
            if handle is not None:
                handle.source_thread = thread
                query_executions.finish_after(
                    handle, thread, "cancelled", max_hold_seconds=CANCEL_HOLD_SECONDS,
                    error="Cancelled by a connection admin" if killed else "The run was stopped",
                    cancel_outcome=outcome,
                )
            if killed:
                raise query_executions.QueryKilledError(cancellation=outcome)
            raise query_executions.QueryRunStoppedError()
        thread.join(WATCH_SECONDS)

    if "exc" in holder:
        if handle is not None:
            query_executions.finish(handle, "error", error=str(holder["exc"]))
        raise holder["exc"]
    value = holder.get("value")
    if handle is not None:
        rows = None
        if rows_of is not None:
            try:
                rows = rows_of(value)
            except Exception:
                rows = None
        query_executions.finish(handle, "success", rows=rows)
    return value


async def concurrency_limit(db, connection: Any, client: Any) -> int:
    """The connection's concurrent-query limit (the connection's own
    ``max_concurrent_queries``, then the organization's, then the default),
    the same one its agent queries are held to."""
    import json

    from app.data_sources.query_concurrency import effective_limit

    try:
        config = json.loads(connection.config) if isinstance(connection.config, str) else (connection.config or {})
        own = config.get("max_concurrent_queries") if isinstance(config, dict) else None
        if isinstance(own, (int, float)) and own > 0:
            return int(own)
    except Exception:
        pass
    organization_id = getattr(connection, "organization_id", None)
    settings = None
    if organization_id:
        try:
            from app.models.organization import Organization

            organization = await db.get(Organization, str(organization_id))
            settings = await organization.get_settings(db) if organization is not None else None
        except Exception:
            logger.debug("Could not read organization settings for the query limit", exc_info=True)
    return effective_limit(client, settings)
