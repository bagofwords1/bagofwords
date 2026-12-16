from sqlalchemy import Column, DateTime, String

from app.models.base import BaseSchema


class QueryRun(BaseSchema):
    """A run someone is watching from an editor or a preview, while it runs.

    A query editor run or save, a widget's re-run, a table preview, a custom
    table's preview: each is one HTTP request that may wait minutes on the
    source. The browser names the run (``id``, sent as ``X-Query-Run-Id``) so
    the person who started it can stop it (``POST /api/query-runs/{id}/stop``).

    The stop may reach any worker. The row is how it crosses: the stop sets
    ``stop_requested_at`` and the worker that owns the run (``worker_id``)
    polls its own rows. A run id is used once: the row is kept, with
    ``ended_at``, after the run ends, so the same id sent again (a client's
    automatic retry of the stopped request) is refused instead of starting a
    run nobody can stop. A leader job deletes ended rows after an hour and any
    a dead worker left behind (``app/services/query_run_service.py``).
    """

    __tablename__ = "query_runs"

    organization_id = Column(String(36), nullable=False, index=True)
    user_id = Column(String(36), nullable=False)
    # Which entry point: query_preview, query_run, table_preview, ...
    kind = Column(String(32), nullable=True)
    worker_id = Column(String(128), nullable=True)
    stop_requested_at = Column(DateTime, nullable=True)
    ended_at = Column(DateTime, nullable=True)
