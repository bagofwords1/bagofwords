"""A published dashboard records the tables its queries read (dependencies).

Publish runs every copied step; the statements a step executes are parsed
against the agent's catalog and written as ``table_usage_events`` rows on the
release's own step (no conversation). Those rows are what a schema change
looks up to find the dashboards that read a dropped table or column, so they
must outlive the catalog row (only the link is cleared) and must not count as
a person using the table.
"""
import asyncio
import json

import pytest
from sqlalchemy import select, text

from tests.e2e.dashboards.dashboard_setup import PUBLISHED, as_, own


@pytest.fixture
def spawned(monkeypatch):
    """Background runs the publish route starts, run when the test says. No
    thumbnail is drawn (no browser in tests)."""
    from app.services.thumbnail_service import ThumbnailService

    async def no_thumbnail(self, *args, **kwargs):
        return None

    monkeypatch.setattr(ThumbnailService, "generate_thumbnail", no_thumbnail)
    jobs = []
    monkeypatch.setattr("app.core.fire_and_forget.spawn", jobs.append)
    return jobs


def _rows(corpus_rows, sql, **params):
    with corpus_rows.engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params).mappings()]


def _columns(value):
    return json.loads(value) if isinstance(value, str) else (value or [])


def _catalog_table(corpus_rows, corpus):
    """A chinook table of the agent's catalog with at least two columns."""
    dsid = corpus.cast.data_sources["chinook"]
    for row in _rows(corpus_rows, "SELECT id, name, columns FROM datasource_tables "
                                  "WHERE datasource_id = :ds ORDER BY name", ds=dsid):
        cols = [c["name"] for c in _columns(row["columns"]) if isinstance(c, dict) and c.get("name")]
        if len(cols) >= 2:
            # Only the agent's selected tables can be queried.
            corpus_rows.update("datasource_tables", row["id"], is_active=True)
            return dsid, row, cols
    pytest.skip("the chinook catalog has no table with two columns")


def _publish(test_client, corpus, spawned, aid):
    resp = test_client.post(f"/api/artifacts/{aid}/publish", headers=as_(corpus, "owner"))
    assert resp.status_code == 202, resp.text
    release = resp.json()["latest"]["id"]
    PUBLISHED.append(release)
    while spawned:
        asyncio.run(spawned.pop(0))
    status = test_client.get(f"/api/artifacts/{aid}/publish", headers=as_(corpus, "owner")).json()
    assert status["latest"]["status"] == "ready", status["latest"].get("error")
    return release


def _release_events(corpus_rows, release):
    return _rows(corpus_rows, """
        SELECT e.* FROM table_usage_events e
        JOIN steps s ON s.id = e.step_id
        JOIN queries q ON q.id = s.query_id
        WHERE q.artifact_release_id = :r""", r=release)


def _dashboard_reading(corpus_rows, corpus, columns_sql: str):
    """The one-query corpus dashboard, its step reading chinook with `columns_sql`."""
    dsid, table, cols = _catalog_table(corpus_rows, corpus)
    sql = f'SELECT {columns_sql.format(a=cols[0], b=cols[1])} FROM {table["name"]}'
    code = ("def generate_df(ds_clients, excel_files):\n"
            f"    return ds_clients['חנות מוזיקה'].execute_query({sql!r})\n")
    corpus_rows.update("steps", corpus.ids["multi_source/q_sales/step"], code=code)
    return own(corpus_rows, corpus, "multi_source/dash"), dsid, table, cols


@pytest.mark.e2e
def test_publish_records_the_tables_and_columns_each_query_read(corpus, corpus_rows, test_client, spawned):
    aid, dsid, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}", "{b}"')
    stats_before = _rows(corpus_rows, "SELECT COUNT(*) AS n, COALESCE(SUM(usage_count), 0) AS used "
                                      "FROM table_stats")[0]

    release = _publish(test_client, corpus, spawned, aid)

    (event,) = _release_events(corpus_rows, release)
    assert event["report_id"] is None  # the dashboard's own step, not a conversation's
    assert event["data_source_id"] == dsid
    assert event["datasource_table_id"] == table["id"]
    assert event["table_fqn"] == table["name"].lower()
    assert set(_columns(event["columns"])) == {cols[0], cols[1]}
    # Publishing is not a person using the table: no counter moves.
    assert _rows(corpus_rows, "SELECT COUNT(*) AS n, COALESCE(SUM(usage_count), 0) AS used "
                              "FROM table_stats")[0] == stats_before


@pytest.mark.e2e
def test_a_table_read_without_a_named_column_is_still_a_dependency(corpus, corpus_rows, test_client, spawned):
    aid, _, table, _ = _dashboard_reading(corpus_rows, corpus, "COUNT(*) AS n")

    release = _publish(test_client, corpus, spawned, aid)

    (event,) = _release_events(corpus_rows, release)
    assert event["table_fqn"] == table["name"].lower()
    assert _columns(event["columns"]) == []


@pytest.mark.e2e
def test_the_rows_outlive_a_table_dropped_upstream(corpus, corpus_rows, test_client, spawned):
    """A schema refresh deletes a table gone from the database (the ORM
    delete of its connection table, as refresh_schema does): the dashboard's
    rows stay, by name, with the link cleared."""
    from app.dependencies import async_session_maker
    from app.models.connection_table import ConnectionTable

    aid, _, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}"')
    release = _publish(test_client, corpus, spawned, aid)
    (ct_id,) = [r["connection_table_id"] for r in _rows(
        corpus_rows, "SELECT connection_table_id FROM datasource_tables WHERE id = :t", t=table["id"])]

    async def drop():
        async with async_session_maker() as db:
            await db.delete(await db.get(ConnectionTable, ct_id))
            await db.commit()

    asyncio.run(drop())

    assert not _rows(corpus_rows, "SELECT id FROM datasource_tables WHERE id = :t", t=table["id"])
    (event,) = _release_events(corpus_rows, release)
    assert event["datasource_table_id"] is None
    assert event["table_fqn"] == table["name"].lower()
    assert _columns(event["columns"]) == [cols[0]]


@pytest.mark.e2e
def test_the_rows_outlive_the_connection_leaving_the_agent(corpus, corpus_rows, test_client, spawned):
    from app.dependencies import async_session_maker
    from app.models.organization import Organization
    from app.models.user import User
    from app.services.data_source_service import DataSourceService

    aid, dsid, table, _ = _dashboard_reading(corpus_rows, corpus, '"{a}"')
    release = _publish(test_client, corpus, spawned, aid)
    (conn_id,) = [r["connection_id"] for r in _rows(
        corpus_rows, "SELECT connection_id FROM domain_connection WHERE data_source_id = :ds", ds=dsid)]

    async def detach():
        async with async_session_maker() as db:
            org = await db.get(Organization, corpus.cast.org_id)
            admin = await db.get(User, corpus.cast.id("admin"))
            await DataSourceService().remove_connection_from_domain(db, dsid, conn_id, org, admin)

    asyncio.run(detach())

    (event,) = _release_events(corpus_rows, release)
    assert event["datasource_table_id"] is None
    assert event["table_fqn"] == table["name"].lower()


@pytest.mark.e2e
def test_a_dashboard_step_is_never_offered_as_a_code_snippet(corpus, corpus_rows, test_client, spawned):
    """Its code is a copy of the conversation's: the agent's snippet search
    must not return it (nor fill its candidate slots with copies)."""
    from app.ai.context.builders.code_context_builder import CodeContextBuilder
    from app.dependencies import async_session_maker
    from app.models.organization import Organization
    from app.models.step import Step
    from app.models.user import User

    aid, dsid, table, _ = _dashboard_reading(corpus_rows, corpus, '"{a}"')
    release = _publish(test_client, corpus, spawned, aid)
    release_steps = {e["step_id"] for e in _release_events(corpus_rows, release)}
    assert release_steps

    async def snippets():
        async with async_session_maker() as db:
            org = await db.get(Organization, corpus.cast.org_id)
            admin = await db.get(User, corpus.cast.id("admin"))
            builder = CodeContextBuilder(db, org, admin)
            found = await builder.get_top_successful_snippets_for_tables(
                [{"data_source_id": dsid, "tables": [table["name"]]}], top_k=50)
            assert (await db.execute(select(Step.status).where(Step.id.in_(release_steps)))).scalars().all() \
                == ["success"] * len(release_steps)
            return found

    found = asyncio.run(snippets())
    assert not {str(s.get("step_id") or s.get("id")) for s in found} & release_steps
