"""Connection-test schema validation prefers a catalog count over introspection.

For tabular sources the pre-save test only uses len(get_schemas()). On Oracle
10g that call reads every column, comment and foreign key — minutes of
dictionary scans whose output the test discards. A client that exposes
count_tables() is counted from its catalog instead; clients without it keep
the full path, so no other connector changes behaviour.
"""
from __future__ import annotations

import pytest

from app.services.connection_service import (
    ConnectionService,
    _acount_tables_for_validation,
)


class CountingClient:
    """Tabular client with a cheap catalog count; introspection is the bug."""

    def __init__(self, count):
        self._count = count

    def count_tables(self):
        return self._count

    async def aget_schemas(self):
        raise AssertionError("connection test must not run full schema introspection")

    def get_tables(self):
        raise AssertionError("connection test must not run full schema introspection")


class IntrospectingClient:
    """Ordinary tabular client: no count_tables(), validated via get_schemas()."""

    def __init__(self, tables):
        self._tables = tables

    async def aget_schemas(self):
        return list(self._tables)


@pytest.mark.asyncio
async def test_connection_service_zero_count_still_fails_like_empty_catalog():
    """The 'no tables found' check applies to the counted path as well."""
    status = await ConnectionService()._avalidate_schema_access(CountingClient(0))
    assert status["success"] is False
    assert status["table_count"] == 0


class BrokenCountClient(IntrospectingClient):
    """count_tables() exists but the catalog query is rejected by the server."""

    def count_tables(self):
        raise RuntimeError("ORA-00942: table or view does not exist")


@pytest.mark.asyncio
async def test_count_helper_returns_none_when_count_query_fails():
    assert await _acount_tables_for_validation(BrokenCountClient(["a", "b"])) is None
