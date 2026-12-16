"""Schema discovery reports real work without extra database queries."""
import asyncio

import pytest

from app.data_sources.clients.postgresql_client import PostgresqlClient
from app.data_sources.clients.progress import IndexingCancelled
from tests.unit import _sql_catalog_fake as fake


@pytest.fixture(params=["schema", "catalog"])
def discovery_mode(request, monkeypatch):
    """Both the per-schema read (default) and the whole-catalog read."""
    monkeypatch.setenv("BOW_SQL_DISCOVERY_MODE", request.param)
    monkeypatch.setenv("BOW_SQL_DISCOVERY_BACKOFF_S", "0")
    return request.param


@pytest.mark.parametrize("schemas,tables", [(1, 0), (1, 1), (3, 7)])
@pytest.mark.parametrize("no_comments", [False, True])
def test_discovery_reports_work_without_changing_catalog_or_queries(monkeypatch, discovery_mode, schemas, tables, no_comments):
    def run(progress_callback=None):
        catalog = fake.FakeCatalog(
            fake.catalog_of(schemas, tables),
            comments_error=fake.pg_permission_denied() if no_comments else None,
        )
        client = PostgresqlClient('localhost', 5432, 'demo', 'demo')
        monkeypatch.setattr(client, 'connect', catalog.connect)
        kwargs = {"progress_callback": progress_callback} if progress_callback else {}
        return asyncio.run(client.aget_schemas(**kwargs)), catalog

    plain, quiet = run()
    events = []
    reported, watched = run(lambda *event: events.append(event))

    assert [t.name for t in reported] == [t.name for t in plain]
    assert len(watched.statements) == len(quiet.statements)
    assert len(reported) == schemas * tables
    assert events, 'A caller must receive progress while metadata is discovered'
    # The run's last report says the discovery is done.
    assert events[-1][2] == events[-1][3]


def test_cancellation_does_not_restart_discovery(monkeypatch, discovery_mode):
    catalog = fake.FakeCatalog(fake.catalog_of(2, 2))
    client = PostgresqlClient('localhost', 5432, 'demo', 'demo')
    monkeypatch.setattr(client, 'connect', catalog.connect)

    def cancelled(phase, *_):
        if phase in ('reading_columns', 'listing_schemas'):
            raise IndexingCancelled()
    with pytest.raises(IndexingCancelled):
        asyncio.run(client.aget_schemas(progress_callback=cancelled))
    assert catalog.column_reads() == []
