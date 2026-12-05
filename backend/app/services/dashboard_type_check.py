"""Did a column's type change break a published dashboard? Run it and look.

A removed table or column is known to break a dashboard that reads it
(dashboard_dependencies). A column that changed type may or may not: SUM over
a column that went from integer to text fails, a chart on a date that became
text quietly sorts "10/1" before "9/1", and most type changes (INTEGER to
BIGINT) change nothing. So the queries of each live release that read a
retyped column are run again in the background, with the credentials a
scheduled refresh would use, and nothing is written: readers keep seeing the
stored rows. The new result's *shape* is compared with the stored one --
never its values, which change with the data:

* the query failed;
* a column it returned is gone;
* a column's type changed (not a harmless widening: int to float with no new
  empty values, object and string);
* empty values appeared in a column that had none;
* a column the stored rows were sorted by is no longer sorted.

Only then do the owners and the agent's managers hear about it, the same way
as a removal. Best-effort and quiet: a check that cannot run says nothing.
"""
from __future__ import annotations

import copy
import logging

logger = logging.getLogger(__name__)

FAILED = "failed"
COLUMN_MISSING = "column_missing"
DTYPE_CHANGED = "dtype_changed"
NULLS_APPEARED = "nulls_appeared"
SORT_BROKEN = "sort_broken"

_NUMERIC = {"int8", "int16", "int32", "int64", "Int8", "Int16", "Int32", "Int64",
            "uint8", "uint16", "uint32", "uint64", "float16", "float32", "float64", "Float32", "Float64"}
_TEXT = {"object", "string", "str"}


def _columns(data: dict) -> list[str]:
    return [str(c.get("field")) for c in (data.get("columns") or []) if isinstance(c, dict) and c.get("field")]


def _info(data: dict, column: str) -> dict:
    info = (data.get("info") or {}).get("column_info") or {}
    return info.get(column) or {}


def _harmless(old: str, new: str, nulls_before: int, nulls_after: int) -> bool:
    if old in _NUMERIC and new in _NUMERIC:
        return nulls_after <= nulls_before  # int -> float only to hold new empty values otherwise
    return old in _TEXT and new in _TEXT


def _direction(values: list) -> str | None:
    """'asc' / 'desc' when the values (no empties) are sorted and not all
    equal, else None."""
    present = [v for v in values if v is not None]
    if len(present) < 3 or len(set(map(repr, present))) < 2:
        return None
    try:
        if all(a <= b for a, b in zip(present, present[1:])):
            return "asc"
        if all(a >= b for a, b in zip(present, present[1:])):
            return "desc"
    except TypeError:
        return None
    return None


def _as_old_type(values: list, old_type: str | None) -> list:
    """The new values read as the column's old type (a date that became text
    sorts as text: "10/1" before "9/1"), so an order is judged as the reader
    sees it. Values that do not parse stay as they are."""
    if not old_type or not values:
        return values
    try:
        import pandas as pd

        series = pd.Series(values, dtype="object")
        if old_type.startswith("datetime"):
            parsed = pd.to_datetime(series, errors="coerce")
        elif old_type in _NUMERIC:
            parsed = pd.to_numeric(series, errors="coerce")
        else:
            return values
        if parsed.isna().sum() > series.isna().sum():
            return values
        return [None if pd.isna(v) else v for v in parsed.tolist()]
    except Exception:
        return values


def sort_keys(texts, columns) -> set[str]:
    """The result columns a step orders by: named in an ``ORDER BY`` of the
    statements it ran, or in a ``sort_values(...)`` of its code. A column that
    is merely in order by chance (labels that happen to be alphabetical) is
    not one, so its order is never judged."""
    import re

    clauses: list[str] = []
    for text in texts or []:
        text = text if isinstance(text, str) else str(text)
        clauses += re.findall(r"order\s+by\s+(.*?)(?:\blimit\b|\boffset\b|\bfetch\b|\)|;|$)", text,
                              flags=re.IGNORECASE | re.DOTALL)
        clauses += re.findall(r"sort_values\((.*?)\)", text, flags=re.DOTALL)
    found = set()
    for col in columns or []:
        pattern = r"(?<![\w.])[\"'`\[]?" + re.escape(str(col)) + r"[\"'`\]]?(?![\w])"
        if any(re.search(pattern, c, flags=re.IGNORECASE) for c in clauses):
            found.add(col)
    return found


# Fewer new rows than this and an order cannot be judged (_direction needs 3).
MIN_ROWS_TO_JUDGE = 3


def compare_shape(old: dict | None, new: dict | None, sort_by: set[str] | None = None) -> list[dict]:
    """What changed in a result's shape, oldest stored rows vs a new run.
    An empty list when nothing did (or there is nothing to compare).

    ``sort_by`` are the columns the step orders by (``sort_keys``): only
    those can lose their order. A new result with no rows says nothing about
    types or empty values (a frame with no rows has no real dtypes), and one
    with fewer than ``MIN_ROWS_TO_JUDGE`` says nothing about order: only a
    missing column is reported then."""
    if not isinstance(old, dict) or not isinstance(new, dict):
        return []
    if (old.get("info") or {}).get("needs_input") or (new.get("info") or {}).get("needs_input"):
        return []
    issues: list[dict] = []
    old_cols, new_cols = _columns(old), _columns(new)
    for col in old_cols:
        if col not in new_cols:
            issues.append({"kind": COLUMN_MISSING, "column": col})
    common = [c for c in old_cols if c in new_cols]
    old_rows, new_rows = old.get("rows") or [], new.get("rows") or []
    if not new_rows:
        return issues
    for col in common:
        before, after = _info(old, col), _info(new, col)
        nulls_before = int(before.get("null_count") or 0)
        nulls_after = int(after.get("null_count") or 0)
        old_type, new_type = before.get("dtype"), after.get("dtype")
        if old_type and new_type and old_type != new_type and not _harmless(old_type, new_type, nulls_before,
                                                                            nulls_after):
            issues.append({"kind": DTYPE_CHANGED, "column": col, "from": old_type, "to": new_type})
        if before and after and nulls_before == 0 and nulls_after > 0:
            issues.append({"kind": NULLS_APPEARED, "column": col})
    # The first column the step orders by whose stored rows were in order is
    # the sort key (others only follow it): one report, not one per column.
    keys = {str(k).lower() for k in (sort_by or set())}
    for col in common:
        if str(col).lower() not in keys:
            continue
        was = _direction([r.get(col) for r in old_rows if isinstance(r, dict)])
        if not was:
            continue
        now = _as_old_type([r.get(col) for r in new_rows if isinstance(r, dict)], _info(old, col).get("dtype"))
        if len([v for v in now if v is not None]) >= MIN_ROWS_TO_JUDGE and _direction(now) != was:
            issues.append({"kind": SORT_BROKEN, "column": col})
        break
    return issues


async def check_release(db, artifact, step_ids: set[str]) -> dict[str, list[dict]] | None:
    """Run ``step_ids`` of ``artifact``'s live release without writing, and
    return {step id: issues} for the steps whose shape changed. None when the
    dashboard cannot be checked (no live release, nobody to run it as, slides,
    a company data policy)."""
    from sqlalchemy import select

    from app.models.organization import Organization
    from app.models.step import Step
    from app.services.dashboard_access import published_release
    from app.services.dashboard_publish import RunFailure, run_release_copies
    from app.services.dashboard_refresh import refresh_identity
    from app.services.viewer_data_policy import org_has_company_policy

    if getattr(artifact, "mode", None) == "slides" or artifact.deleted_at is not None:
        return None
    release = await published_release(db, artifact)
    if release is None or await org_has_company_policy(db, artifact.organization_id):
        return None
    run_user = await refresh_identity(db, artifact)
    organization = await db.get(Organization, str(artifact.organization_id))
    if run_user is None or organization is None:
        return None

    steps = (await db.execute(select(Step).where(Step.id.in_(list(step_ids))))).scalars().all()
    stored = {str(s.id): copy.deepcopy(s.data) for s in steps}
    labels = {str(s.id): s.title or str(s.id) for s in steps}  # as run_release_copies names a step
    codes = {str(s.id): s.code or "" for s in steps}
    fresh: dict[str, dict] = {}
    ran: dict[str, list] = {}

    async def keep(step, data, params) -> None:
        fresh[str(step.id)] = data

    async def statements(step, queries, data_source_ids) -> None:
        ran[str(step.id)] = list(queries or [])

    try:
        outcome = await run_release_copies(db, release, run_user, organization, after_step=keep,
                                           only_steps=set(stored), record_usage=statements)
    finally:
        await db.rollback()  # nothing of the run is kept
    issues: dict[str, list[dict]] = {}
    for sid, data in fresh.items():
        keys = sort_keys([*ran.get(sid, []), codes.get(sid, "")], _columns(stored.get(sid) or {}))
        found = compare_shape(stored.get(sid), data, sort_by=keys)
        if found:
            issues[sid] = found
    if isinstance(outcome, RunFailure):
        # Only a checked step that itself failed is reported: a run that
        # failed before any step (a connection down, expired credentials) is
        # not the type change's doing, and says nothing.
        failed = next((sid for sid in stored if sid not in fresh and labels.get(sid) == outcome.source), None)
        if failed:
            issues[failed] = [{"kind": FAILED, "reason": outcome.reason}]
    return issues


async def check_type_changes(organization_id: str, data_source_id: str, candidates: list[dict], *,
                             agent_name: str | None = None, connection_name: str | None = None,
                             connection_id: str | None = None) -> list[dict]:
    """The background job: check each candidate dashboard (from
    ``dashboard_dependencies.type_change_candidates``), then tell the owners
    and managers about those whose result changed. Its own session: the
    caller's (a schema sync) is gone by now. Returns the dashboards notified."""
    from app.dependencies import async_session_maker
    from app.models.artifact import Artifact
    from app.services.dashboard_dependencies import RESULT_CHANGED, STATUS_CHANGED, STATUS_WILL_FAIL, deliver

    changed: list[dict] = []
    try:
        async with async_session_maker() as db:
            for candidate in candidates:
                artifact = await db.get(Artifact, candidate["id"])
                if artifact is None:
                    continue
                try:
                    issues = await check_release(db, artifact, set(candidate["step_ids"]))
                except Exception:
                    logger.warning("dashboard type check: %s not checked", candidate["id"], exc_info=True)
                    continue
                if not issues:
                    continue
                failed = any(i["kind"] == FAILED for found in issues.values() for i in found)
                dash = {k: v for k, v in candidate.items() if k not in ("step_ids", "queries", "retyped")}
                dash["status"] = STATUS_WILL_FAIL if failed else STATUS_CHANGED
                dash["problems"] = [
                    {"query": candidate["queries"].get(sid), "kind": RESULT_CHANGED, "issues": found,
                     "retyped": candidate["retyped"]}
                    for sid, found in issues.items()
                ]
                changed.append(dash)
            if changed:
                await deliver(db, organization_id, data_source_id, changed, agent_name=agent_name,
                              connection_name=connection_name, connection_id=connection_id)
    except Exception:
        logger.warning("dashboard type check failed", exc_info=True)
    return changed
