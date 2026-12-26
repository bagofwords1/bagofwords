"""Per-agent rule for tables that appear on a connection after setup.

By default a table found by a refresh joins an agent switched off, and a
manager has to notice it and tick it. With this rule on, an agent takes new
tables of one connection by itself:

    {"new_tables": {"auto_activate": true,
                    "include": ["analytics.*"], "exclude": ["*_tmp"],
                    "turned_off": ["analytics.salaries"],
                    "last_found": {"at": "...", "activated": [...], "inactive": [...],
                                   "activated_count": 1, "inactive_count": 2}}}

kept in ``data_source_connection_settings`` (one row per agent + connection).

What it never does:

- touch a table the agent already knows. Only a table seen for the first time
  is activated; changing the patterns later changes nothing that exists.
- bring back a table a manager turned off, even when it is dropped and created
  again upstream. The drop deletes the agent's row, so the names of tables that
  were off at that moment are remembered in ``turned_off``.
- activate BOW custom tables, or tables found only through one person's own
  sign-in: the callers pass ``activate_new_tables`` only for a crawl made with
  the connection's own identity.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.data_source_connection_setting import DataSourceConnectionSetting

KEY = "new_tables"
MAX_PATTERNS = 50
MAX_PATTERN_LENGTH = 200
#: Names kept in ``last_found`` (the counts stay exact) and in ``turned_off``.
MAX_FOUND_NAMES = 200
MAX_TURNED_OFF = 5000


# ── patterns ───────────────────────────────────────────────────────────────

def clean_patterns(raw: Optional[Iterable[Any]]) -> List[str]:
    """Trimmed, non-empty, unique (ignoring case), in the order given."""
    out: List[str] = []
    seen: Set[str] = set()
    for item in raw or []:
        text = str(item or "").strip()
        if text and text.lower() not in seen:
            seen.add(text.lower())
            out.append(text)
    return out


class NameMatcher:
    """Whether a table name is one the rule takes. ``*`` stands for any run of
    characters and is the only special one; case is ignored. Exclude wins, and
    no include pattern means every table."""

    def __init__(self, include: Sequence[str] = (), exclude: Sequence[str] = ()):
        self._include = self._compile(include)
        self._exclude = self._compile(exclude)

    @staticmethod
    def _compile(patterns: Sequence[str]) -> List[List[str]]:
        # Split on runs of "*": what has to appear, in order. Matched by hand,
        # not by regex: a pattern with many stars must stay linear.
        return [re.split(r"\*+", p.lower()) for p in clean_patterns(patterns)]

    @staticmethod
    def _one(parts: List[str], name: str) -> bool:
        if len(parts) == 1:
            return name == parts[0]
        first, last = parts[0], parts[-1]
        if len(name) < len(first) + len(last) or not name.startswith(first) or not name.endswith(last):
            return False
        pos, end = len(first), len(name) - len(last)
        for part in parts[1:-1]:
            at = name.find(part, pos, end)
            if at < 0:
                return False
            pos = at + len(part)
        return True

    def matches(self, name: str) -> bool:
        low = (name or "").lower()
        if any(self._one(p, low) for p in self._exclude):
            return False
        return not self._include or any(self._one(p, low) for p in self._include)


# ── stored rule ────────────────────────────────────────────────────────────

def _names(raw: Any) -> List[str]:
    return [str(n) for n in raw if n] if isinstance(raw, list) else []


def rule_of(settings: Optional[dict]) -> Dict[str, Any]:
    """The rule in a settings row, with defaults filled in (off, no patterns)."""
    raw = (settings or {}).get(KEY)
    raw = raw if isinstance(raw, dict) else {}
    on = bool(raw.get("auto_activate"))
    found = raw.get("last_found")
    return {
        "auto_activate": on,
        "include": clean_patterns(raw.get("include")),
        "exclude": clean_patterns(raw.get("exclude")),
        # What the last refresh found is news only while the rule is on.
        "last_found": found if on and isinstance(found, dict) else None,
    }


def _row_query(data_source_id: str, connection_id: str):
    return select(DataSourceConnectionSetting).where(
        DataSourceConnectionSetting.data_source_id == str(data_source_id),
        DataSourceConnectionSetting.connection_id == str(connection_id),
    )


async def _locked_row(db: AsyncSession, data_source_id: str, connection_id: str):
    """The settings row, locked (Postgres) and re-read: a refresh and a manager
    both write parts of the same JSON value, and neither may undo the other."""
    return (await db.execute(
        _row_query(data_source_id, connection_id).with_for_update().execution_options(populate_existing=True)
    )).scalar_one_or_none()


async def get_rules(db: AsyncSession, data_source_id: str) -> Dict[str, Dict[str, Any]]:
    """``{connection_id: rule}`` for the agent's connections that have a row."""
    rows = (await db.execute(select(DataSourceConnectionSetting).where(
        DataSourceConnectionSetting.data_source_id == str(data_source_id)))).scalars().all()
    return {str(r.connection_id): rule_of(r.settings) for r in rows}


async def set_rule(
    db: AsyncSession, data_source_id: str, connection_id: str, *,
    auto_activate: bool, include: Iterable[str] = (), exclude: Iterable[str] = (), commit: bool = True,
) -> Dict[str, Any]:
    """Save what a manager chose. Keeps the row's other settings, and the names
    of the tables turned off earlier."""
    chosen = {"auto_activate": bool(auto_activate), "include": clean_patterns(include),
              "exclude": clean_patterns(exclude)}

    def apply(row) -> None:
        settings = dict(row.settings or {})
        settings[KEY] = {**(settings.get(KEY) or {}), **chosen}
        row.settings = settings

    row = await _locked_row(db, data_source_id, connection_id)
    if row is None:
        row = DataSourceConnectionSetting(
            data_source_id=str(data_source_id), connection_id=str(connection_id), settings={KEY: chosen})
        try:
            async with db.begin_nested():
                db.add(row)
        except IntegrityError:
            # Two managers saved for the first time at once: update theirs.
            row = await _locked_row(db, data_source_id, connection_id)
            apply(row)
    else:
        apply(row)
    if commit:
        await db.commit()
    else:
        await db.flush()
    return rule_of(row.settings)


# ── refresh ────────────────────────────────────────────────────────────────

async def tables_off_by_agent(db: AsyncSession, connection_id: str) -> Dict[str, Set[str]]:
    """``{agent_id: names of its inactive tables}`` on this connection, for the
    agents that have a rule. Read before discovery, which deletes the rows of
    dropped tables."""
    from app.models.connection_table import ConnectionTable
    from app.models.datasource_table import DataSourceTable

    rows = (await db.execute(select(DataSourceConnectionSetting).where(
        DataSourceConnectionSetting.connection_id == str(connection_id)))).scalars().all()
    agents = [str(r.data_source_id) for r in rows if (r.settings or {}).get(KEY)]
    out: Dict[str, Set[str]] = {}
    for agent_id in agents:
        names = (await db.execute(
            select(DataSourceTable.name)
            .join(ConnectionTable, ConnectionTable.id == DataSourceTable.connection_table_id)
            .where(ConnectionTable.connection_id == str(connection_id),
                   DataSourceTable.datasource_id == agent_id,
                   DataSourceTable.is_active.is_(False))
        )).scalars().all()
        out[agent_id] = set(names)
    return out


class RefreshRule:
    """One agent's rule while one refresh of a connection is synced to it."""

    def __init__(self, row, *, may_activate: bool):
        self._row = row
        stored = ((row.settings if row is not None else None) or {}).get(KEY) or {}
        rule = rule_of(row.settings if row is not None else None)
        self._turned_off = _names(stored.get("turned_off"))
        self._off = set(self._turned_off)
        self._on = rule["auto_activate"] and may_activate
        self._matcher = NameMatcher(rule["include"], rule["exclude"])
        self.activated: List[str] = []
        self.inactive: List[str] = []

    @classmethod
    async def load(cls, db: AsyncSession, data_source_id: str, connection_id: str, *,
                   may_activate: bool) -> "RefreshRule":
        return cls(await _locked_row(db, data_source_id, connection_id), may_activate=may_activate)

    def take(self, name: str) -> bool:
        """A table the agent sees for the first time: activate it?"""
        if not self._on:
            return False
        active = name not in self._off and self._matcher.matches(name)
        (self.activated if active else self.inactive).append(name)
        return active

    def finish(self, *, off_before: Iterable[str], names_now: Iterable[str]) -> None:
        """Write back what the next refresh and the Tables page need."""
        if self._row is None or not (self._row.settings or {}).get(KEY):
            return
        now = set(names_now)
        # A table that exists again carries its own on/off state.
        kept = [n for n in self._turned_off if n not in now]
        gone = sorted(set(off_before) - now - set(kept))
        turned_off = (kept + gone)[-MAX_TURNED_OFF:]
        rule = dict(self._row.settings[KEY])
        if turned_off or "turned_off" in rule:
            rule["turned_off"] = turned_off
        if self.activated or self.inactive:
            rule["last_found"] = {
                "at": datetime.now(timezone.utc).isoformat(),
                "activated": sorted(self.activated)[:MAX_FOUND_NAMES],
                "inactive": sorted(self.inactive)[:MAX_FOUND_NAMES],
                "activated_count": len(self.activated),
                "inactive_count": len(self.inactive),
            }
        if rule != self._row.settings[KEY]:
            self._row.settings = {**self._row.settings, KEY: rule}


# ── which connections, and what a pattern would match ──────────────────────

def supports(connection) -> bool:
    """Connections whose catalog is a shared list of tables. Files and tools
    have their own pickers, and a per-user catalog has no shared list."""
    from app.schemas.data_source_registry import connection_catalog_ownership, get_entry
    try:
        return (get_entry(connection.type).data_shape in ("tables", "objects")
                and connection_catalog_ownership(connection) == "shared")
    except Exception:
        return False


async def catalog_rows(db: AsyncSession, data_source, connection_id: str, current_user) -> list:
    """``(id, name, is_active)`` of the agent's tables on the connection that
    this manager may see, without BOW custom tables."""
    from app.models.connection_table import ConnectionTable
    from app.models.datasource_table import DataSourceTable
    from app.services.data_source_service import DataSourceService

    scope = await DataSourceService()._resolve_catalog_scope(db, data_source, current_user)
    source_tables = select(ConnectionTable.id).where(
        ConnectionTable.connection_id == str(connection_id),
        ConnectionTable.deleted_at.is_(None), ConnectionTable.kind != "bow")
    return list((await db.execute(scope(
        select(DataSourceTable.id, DataSourceTable.name, DataSourceTable.is_active).where(
            DataSourceTable.datasource_id == str(data_source.id),
            DataSourceTable.connection_table_id.in_(source_tables),
        )))).all())
