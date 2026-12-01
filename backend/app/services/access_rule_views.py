"""The reader's view of a catalog under connection access rules.

While a connection's access rules are live, a reader may only query tables
that have a rule, and only the columns that rule shows them. The catalog they
(and the agent working for them) see must match: a table without a rule, such
as the grant table, and a hidden column such as `salary` should not appear at
all. Showing their names invites queries that are then refused, and names a
sensitive column to people the rule hides it from.

This used to hang off `Organization.withhold_unverified_company_content`, which
nothing sets since stored content stopped being withheld (#1980). It is keyed on
the connection's own published rules instead.
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from sqlalchemy import select

logger = logging.getLogger(__name__)

_DROP = object()


def _column_name(column: Any) -> Optional[str]:
    if isinstance(column, dict):
        return column.get("name")
    return getattr(column, "name", None)


class ReaderView:
    """Filters catalog entries of connections with live access rules.

    `keep(connection_id, table_name, columns)` returns `None` to drop the table,
    or the columns the reader may see (the input list, narrowed). Tables of
    connections without live rules pass through untouched.
    """

    def __init__(self, policies: dict, readers: dict, sqlite_ids: set):
        self._policies = policies      # connection id -> ConnectionCompanyPolicy (default rule resolved)
        self._readers = readers        # connection id -> (employee, identity) | None
        self._sqlite = sqlite_ids
        self._rules = {}               # connection id -> {table key: rule}, built on first use

    @property
    def active(self) -> bool:
        return bool(self._policies)

    def is_protected(self, connection_id) -> bool:
        return str(connection_id) in self._policies

    def keep(self, connection_id, table_name: str, columns):
        cid = str(connection_id) if connection_id is not None else None
        if cid not in self._policies:
            return columns
        reader = self._readers.get(cid)
        if reader is None:
            return None
        fold = cid in self._sqlite
        rules = self._rules.get(cid)
        if rules is None:
            # A default rule can resolve to thousands of tables: index them once.
            rules = {(r.table.casefold() if fold else r.table): r for r in self._policies[cid].tables}
            self._rules[cid] = rules
        rule = rules.get(str(table_name).casefold() if fold else table_name)
        if rule is None:
            return None
        visible = rule.visible_columns(*reader)
        if visible is None:
            return columns
        allowed = {v.casefold() for v in visible}
        narrowed = [c for c in (columns or []) if (_column_name(c) or "").casefold() in allowed]
        return narrowed if narrowed else None


async def reader_view(db, organization_id, user, *, connection_ids=None) -> ReaderView:
    """Build the view for `user`. With no user (system contexts) every table of a
    protected connection is dropped: there is no reader to evaluate rules for."""
    from app.models.connection import Connection
    from app.services.fabric_company_policy import effective_policy, policy_identity

    stmt = select(Connection.id, Connection.type, Connection.active_company_policy).where(
        Connection.organization_id == str(organization_id),
        Connection.active_company_policy.is_not(None),
        Connection.deleted_at.is_(None),
    )
    if connection_ids:
        stmt = stmt.where(Connection.id.in_([str(c) for c in connection_ids]))
    policies, readers, sqlite_ids = {}, {}, set()
    for cid, ctype, data in (await db.execute(stmt)).all():
        try:
            policy = (await effective_policy(db, cid, ctype, data)).policy
        except Exception:
            logger.warning("access_rule_views.invalid_policy", extra={"connection_id": str(cid)})
            policy = None
        policies[str(cid)] = policy
        if str(ctype).lower() == "sqlite":
            sqlite_ids.add(str(cid))
        reader = None
        if policy is not None and user is not None:
            try:
                reader = await policy_identity(db, organization_id, user, policy)
            except ValueError:
                reader = None
        readers[str(cid)] = reader
    # A policy that no longer validates protects nothing it can describe: drop its tables.
    return ReaderView({k: v for k, v in policies.items() if v is not None} | {k: _EMPTY for k, v in policies.items() if v is None},
                      readers, sqlite_ids)


class _EmptyPolicy:
    tables = ()


_EMPTY = _EmptyPolicy()


async def can_manage_catalog(db, organization_id, user) -> bool:
    """Connection managers configure agents and rules, so they see the full catalog."""
    if user is None:
        return False
    from app.core.permission_resolver import resolve_permissions
    resolved = await resolve_permissions(db, str(user.id), str(organization_id))
    return bool(resolved and (resolved.has_org_permission("manage_connections")
                              or resolved.has_org_permission("full_admin_access")))
