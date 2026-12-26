"""Resolve the data steps create_broadcast is pointed at.

The model passes ``recipients_step_id`` (and detail / shared step ids) as
UUIDs copied from earlier tool results. Models get these wrong: a customer
trace had gpt-5.4 send three made-up UUIDs in a row while the real step id
sat in the create_data result, and the bare "Step X not found" gave it
nothing to recover with.

So the tool no longer depends on the copy being exact:

- ``recipients_step_id`` may be omitted: the newest table in this
  conversation that has ``key_column`` is used.
- A reference may be the step id, the query id or the visualization id of a
  table in this conversation, or a unique prefix of one of them (the 8-char
  ids the model sees in citations).
- Anything still unresolved fails with the list of tables it could have
  meant, so the next call can pick one.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Tuple

MIN_PREFIX = 6
MAX_LISTED = 8


@dataclass
class ReportTable:
    """One table of the conversation: a query and its current step."""
    step_id: str
    title: str
    query_id: Optional[str] = None
    visualization_ids: List[str] = field(default_factory=list)
    other_step_ids: List[str] = field(default_factory=list)  # earlier versions of the same query
    columns: List[str] = field(default_factory=list)
    row_count: Optional[int] = None
    created_at: Optional[datetime] = None

    def ids(self) -> Iterable[str]:
        yield self.step_id
        yield from self.other_step_ids
        if self.query_id:
            yield self.query_id
        yield from self.visualization_ids


class StepRefError(ValueError):
    pass


def _norm(ref: str) -> str:
    return (ref or "").strip().strip("{}").strip().lower()


def resolve_ref(ref: str, tables: List[ReportTable]) -> Optional[str]:
    """The step id ``ref`` points at, or None."""
    r = _norm(ref)
    if not r:
        return None
    for t in tables:
        for sid in (t.step_id, *t.other_step_ids):
            if r == sid.lower():
                return sid
    for t in tables:
        if r in (i.lower() for i in t.ids()):
            return t.step_id
    if len(r) >= MIN_PREFIX:
        hits = {t.step_id for t in tables for i in t.ids() if i.lower().startswith(r)}
        if len(hits) == 1:
            return hits.pop()
    return None


def _has_column(t: ReportTable, column: Optional[str]) -> bool:
    if not column:
        return True
    low = column.strip().lower()
    return any(c.lower() == low for c in t.columns)


def newest_with_column(tables: List[ReportTable], column: Optional[str]) -> Optional[ReportTable]:
    ordered = sorted(tables, key=lambda t: t.created_at or datetime.min, reverse=True)
    return next((t for t in ordered if _has_column(t, column)), None)


def describe_tables(tables: List[ReportTable], key_column: Optional[str] = None) -> str:
    if not tables:
        return "There are no data tables in this conversation yet: run create_data first."
    ordered = sorted(tables, key=lambda t: t.created_at or datetime.min, reverse=True)
    lines = []
    for t in ordered[:MAX_LISTED]:
        cols = ", ".join(t.columns[:8]) + (f" (+{len(t.columns) - 8} more)" if len(t.columns) > 8 else "")
        rows = f"{t.row_count} rows; " if t.row_count is not None else ""
        mark = "" if _has_column(t, key_column) else f" [no '{key_column}' column]"
        lines.append(f"- step_id {t.step_id}: \"{t.title}\" — {rows}columns: {cols}{mark}")
    return "Tables in this conversation (newest first):\n" + "\n".join(lines)


def resolve_all(
    tables: List[ReportTable],
    *,
    recipients_step_id: Optional[str],
    key_column: Optional[str],
    personal: bool,
    detail_step_ids: List[str],
    shared_step_ids: List[str],
) -> Tuple[Optional[str], List[str], List[str], List[str]]:
    """(recipients step, detail steps, shared steps, notes).

    ``personal``: the call is a personal broadcast (no audience given), so a
    missing ``recipients_step_id`` means "the newest table with key_column".
    ``notes`` say what was substituted, for the tool's summary.
    Raises StepRefError with the table list when a reference can't be resolved.
    """
    notes: List[str] = []
    bad: List[str] = []

    def one(ref: str, what: str) -> Optional[str]:
        sid = resolve_ref(ref, tables)
        if sid is None:
            bad.append(f"{what} '{ref}'")
        elif sid != ref:
            notes.append(f"{what} '{ref}' resolved to step {sid}")
        return sid

    recipients = None
    if recipients_step_id:
        recipients = one(recipients_step_id, "recipients_step_id")
    elif personal and key_column:
        t = newest_with_column(tables, key_column)
        if t is None:
            raise StepRefError(
                f"No table in this conversation has a '{key_column}' column. "
                + describe_tables(tables, key_column))
        recipients = t.step_id
        notes.append(f"recipients: newest table with '{key_column}', \"{t.title}\" (step {t.step_id})")

    details = [one(s, "details.step_id") for s in detail_step_ids]
    shared = [one(s, "shared_step_ids") for s in shared_step_ids]
    if bad:
        raise StepRefError(
            "Not a table in this conversation: " + ", ".join(bad) + ". "
            + describe_tables(tables, key_column)
            + "\nCall again with one of these step_ids, or omit recipients_step_id to use the newest "
              "table that has key_column.")
    return recipients, [d for d in details if d], [s for s in shared if s], notes


async def load_report_tables(db, report_id: str) -> List[ReportTable]:
    """The conversation's tables: each query with its current step."""
    from sqlalchemy import select
    from sqlalchemy.orm import lazyload
    from app.models.query import Query
    from app.models.step import Step
    from app.models.visualization import Visualization
    from app.services import broadcast_engine as eng

    queries = (await db.execute(
        select(Query.id, Query.title, Query.default_step_id).where(Query.report_id == str(report_id))
    )).all()
    if not queries:
        return []
    qids = [str(q.id) for q in queries]
    steps = (await db.execute(
        select(Step).options(lazyload("*")).where(Step.query_id.in_(qids)).order_by(Step.created_at.desc())
    )).scalars().all()
    vizs = (await db.execute(
        select(Visualization.id, Visualization.query_id).where(Visualization.query_id.in_(qids))
    )).all()

    by_query: Dict[str, List] = {}
    for s in steps:
        by_query.setdefault(str(s.query_id), []).append(s)
    viz_by_query: Dict[str, List[str]] = {}
    for v in vizs:
        viz_by_query.setdefault(str(v.query_id), []).append(str(v.id))

    tables: List[ReportTable] = []
    for q in queries:
        qsteps = by_query.get(str(q.id)) or []
        current = next((s for s in qsteps if str(s.id) == str(q.default_step_id or "")), None) or (qsteps[0] if qsteps else None)
        if current is None:
            continue
        cols, rows = eng.rows_of(current.data)
        tables.append(ReportTable(
            step_id=str(current.id),
            title=current.title or q.title or "data",
            query_id=str(q.id),
            visualization_ids=viz_by_query.get(str(q.id), []),
            other_step_ids=[str(s.id) for s in qsteps if s is not current],
            columns=[c for c in cols if c],
            row_count=len(rows) if rows or cols else None,
            created_at=current.created_at,
        ))
    return tables
