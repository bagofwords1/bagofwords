"""The tables and columns a published dashboard's queries read.

A Publish runs every copied step of the release (dashboard_publish.
run_release_copies). The statements each step executed are parsed against the
agents' catalog, the same way a conversation step's are (ColumnUsageService),
and written as ``TableUsageEvent`` rows on the release's own step: one row per
table, with the columns the step used in it. The statements themselves are
kept on the step (``Step.run_queries``). They go with the release
(``delete_release_rows``), and outlive the catalog row of a table dropped
upstream (its link is cleared, ``table_fqn`` stays), so a schema change can
still name the dashboards that read what it removed.

A Publish is not a person using a table: no ``TableStats``/``ColumnStats``
counter moves. Best-effort: a failure here never fails the Publish.
"""
from __future__ import annotations

import logging
from typing import Iterable, Sequence

from app.models.step import Step
from app.models.table_usage_event import TableUsageEvent

logger = logging.getLogger(__name__)

# What is kept of a step's statements: enough to read, never a payload.
_MAX_STATEMENTS = 20
_MAX_STATEMENT_CHARS = 20_000


def kept_statements(queries: Iterable) -> list[str]:
    """The distinct statements a step ran, as text, in the order it ran them."""
    texts = dict.fromkeys(str(q)[:_MAX_STATEMENT_CHARS] for q in queries or [] if str(q or "").strip())
    return list(texts)[:_MAX_STATEMENTS]


async def record_release_usage(db, step: Step, queries: Iterable, data_source_ids: Sequence[str], *,
                               organization_id: str, user_id: str | None = None) -> int:
    """Keep the statements ``step`` ran and add one ``TableUsageEvent`` per
    table it read (not committed: the caller's write commits both). Returns
    the number of rows added."""
    from app.services.column_usage_service import ColumnUsageService
    from app.utils.lineage import extract_tables_from_data_model

    ds_ids = [str(d) for d in dict.fromkeys(data_source_ids or []) if d]
    queries = list(queries or [])
    step.run_queries = kept_statements(queries)
    if not ds_ids or not queries:
        return 0
    try:
        async with db.begin_nested():
            lineage = {}
            try:
                entries = await extract_tables_from_data_model(db, step.data_model or {}, ds_ids)
                lineage = {e["datasource_table_id"]: e.get("columns") or [] for e in entries
                           if e.get("datasource_table_id")}
            except Exception as e:
                logger.debug("dashboard usage: lineage of step %s failed: %s", step.id, e)
            used = await ColumnUsageService().columns_for_step(db, ds_ids, queries, lineage, every_table=True)
            # One row per table name in a step (uq_usage_step_table).
            seen: set[str] = set()
            unique = []
            for usage in used.values():
                fqn = (usage.table_name or "").lower()
                if usage.data_source_id and fqn and fqn not in seen:
                    seen.add(fqn)
                    unique.append(usage)
            rows = [
                TableUsageEvent(
                    org_id=organization_id,
                    report_id=None,
                    data_source_id=usage.data_source_id,
                    step_id=str(step.id),
                    user_id=user_id,
                    table_fqn=usage.table_name.lower(),
                    datasource_table_id=usage.datasource_table_id,
                    source_type="sql",
                    columns=sorted(usage.columns),
                    success=True,
                )
                for usage in unique
            ]
            db.add_all(rows)
            await db.flush()
        return len(rows)
    except Exception as e:
        logger.warning("dashboard usage: step %s not recorded: %s", getattr(step, "id", None), e)
        return 0
