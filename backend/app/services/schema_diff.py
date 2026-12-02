"""Structured before/after diff of an agent's table catalog.

A schema-change notification used to carry only a list of up to eight changed
table names. This module computes what actually changed, so an admin can see
which tables were added or removed and, for a table that stayed, which columns
were added or removed and which changed type.

Pure functions only: the inputs are ``{table_name: columns}`` maps taken
before and after a sync. Lists are bounded so a large catalog can't bloat the
notification row; ``total`` keeps the real count and ``truncated`` says when a
list was cut.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional

MAX_TABLES = 50     # per list (added / removed / changed / new-inactive)
MAX_COLUMNS = 30    # per column list inside one changed table
RENAME_MIN_OVERLAP = 0.8  # share of column names a removed and an added table must have in common


def column_map(columns: Optional[Iterable[Any]]) -> Dict[str, str]:
    """``{column_name: type}`` from a catalog column list.

    Tolerates the shapes the catalog stores: dicts keyed ``dtype`` or ``type``,
    bare column names, and a missing list.
    """
    out: Dict[str, str] = {}
    for col in columns or []:
        if isinstance(col, dict):
            name = str(col.get("name", ""))
            out[name] = str(col.get("dtype", "") or col.get("type", "") or "")
        else:
            out[str(col)] = ""
    return out


def _table_change(table: str, before: Dict[str, str], after: Dict[str, str]) -> Optional[Dict[str, Any]]:
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    retyped = sorted(c for c in set(before) & set(after) if before[c] != after[c])
    if not (added or removed or retyped):
        return None
    out = {
        "table": table,
        "added_cols": [{"name": c, "type": after[c]} for c in added],
        "removed_cols": removed,
        "type_changes": [{"col": c, "from": before[c], "to": after[c]} for c in retyped],
    }
    renamed = _renamed_column(before, after, removed, added)
    if renamed:
        out["renamed_cols"] = [renamed]
    return out


def _renamed_column(before: Dict[str, str], after: Dict[str, str], removed: List[str],
                    added: List[str]) -> Optional[Dict[str, str]]:
    """One column gone and one column new of the same type: most likely a
    rename. Anything less clear-cut (two gone, types differ) is no hint."""
    if len(removed) == 1 and len(added) == 1 and before[removed[0]] == after[added[0]]:
        return {"from": removed[0], "to": added[0]}
    return None


def _overlap(a: Dict[str, str], b: Dict[str, str]) -> float:
    """Share of column names (case-insensitive) two tables have in common."""
    x, y = {c.lower() for c in a}, {c.lower() for c in b}
    return len(x & y) / len(x | y) if (x | y) else 0.0


def renamed_tables(removed: Mapping[str, Dict[str, str]], added: Mapping[str, Dict[str, str]]) -> List[Dict[str, str]]:
    """Removed tables that most likely came back under a new name: the one
    added table (active or not) sharing at least RENAME_MIN_OVERLAP of its
    column names, with no other added table as close. Each added table is
    used once. A hint for whoever fixes what read the old name, never acted on."""
    out: List[Dict[str, str]] = []
    taken: set = set()
    for old in sorted(removed):
        scores = sorted(((_overlap(removed[old], cols), new) for new, cols in added.items() if new not in taken),
                        reverse=True)
        if not scores or scores[0][0] < RENAME_MIN_OVERLAP:
            continue
        if len(scores) > 1 and scores[1][0] == scores[0][0]:
            continue  # two equally good candidates: no guess
        taken.add(scores[0][1])
        out.append({"from": old, "to": scores[0][1]})
    return out


def compute_schema_diff(
    pre: Mapping[str, Any],
    post: Mapping[str, Any],
    *,
    new_inactive_tables: Optional[Iterable[str]] = None,
    new_inactive_columns: Optional[Mapping[str, Any]] = None,
    capped: bool = True,
) -> Dict[str, Any]:
    """Diff two ``{table_name: columns}`` snapshots of the tables an agent uses.

    ``new_inactive_tables`` are tables that appeared in the connection but were
    not activated for the agent. They are listed for context only and are not
    counted in ``total``: the agent can't query them, so nothing it answers
    has changed.

    ``capped=False`` keeps every list whole: what is matched against the
    dashboards that read the agent's tables (a dashboard reading the 31st
    removed column must still be found). The notification stores the capped one.

    ``renamed_tables`` pairs a removed table with the new one (active, or
    inactive with its columns in ``new_inactive_columns``) that most likely
    replaces it; a changed table's ``renamed_cols`` does the same for a column.
    """
    pre_cols = {t: column_map(c) for t, c in pre.items()}
    post_cols = {t: column_map(c) for t, c in post.items()}

    added_tables = sorted(set(post_cols) - set(pre_cols))
    removed_tables = sorted(set(pre_cols) - set(post_cols))
    changed: List[Dict[str, Any]] = []
    for t in sorted(set(pre_cols) & set(post_cols)):
        ch = _table_change(t, pre_cols[t], post_cols[t])
        if ch is not None:
            changed.append(ch)
    inactive = sorted(set(new_inactive_tables or []))
    candidates = {t: post_cols[t] for t in added_tables}
    for t in inactive:
        if t in (new_inactive_columns or {}):
            candidates.setdefault(t, column_map(new_inactive_columns[t]))
    renamed = renamed_tables({t: pre_cols[t] for t in removed_tables}, candidates)

    total = len(added_tables) + len(removed_tables) + len(changed)
    truncated = False

    def cap(items: list, limit: int) -> list:
        nonlocal truncated
        if capped and len(items) > limit:
            truncated = True
            return items[:limit]
        return items

    for ch in changed:
        ch["added_cols"] = cap(ch["added_cols"], MAX_COLUMNS)
        ch["removed_cols"] = cap(ch["removed_cols"], MAX_COLUMNS)
        ch["type_changes"] = cap(ch["type_changes"], MAX_COLUMNS)

    return {
        "added_tables": cap(added_tables, MAX_TABLES),
        "removed_tables": cap(removed_tables, MAX_TABLES),
        "changed": cap(changed, MAX_TABLES),
        "new_inactive_tables": cap(inactive, MAX_TABLES),
        "renamed_tables": cap(renamed, MAX_TABLES),
        "total": total,
        # Real counts, before truncation, for the summary line.
        "counts": {
            "added": len(added_tables),
            "removed": len(removed_tables),
            "modified": len(changed),
        },
        "truncated": truncated,
    }


def summary_line(diff: Mapping[str, Any]) -> str:
    """English fallback body for the notification (the inbox localizes it from
    ``subject.i18n``; this is what non-UI readers and old clients see)."""
    c = diff.get("counts") or {}
    parts = []
    if c.get("added"):
        parts.append(f"{c['added']} table(s) added")
    if c.get("removed"):
        parts.append(f"{c['removed']} removed")
    if c.get("modified"):
        parts.append(f"{c['modified']} changed")
    names = list(diff.get("added_tables") or []) + list(diff.get("removed_tables") or []) \
        + [ch["table"] for ch in diff.get("changed") or []]
    head = ", ".join(parts) or "Table/column structure changed"
    if names:
        shown = names[:8]
        more = int(diff.get("total") or len(names)) - len(shown)
        head += ": " + ", ".join(shown) + (f" (+{more} more)" if more > 0 else "")
    return head
