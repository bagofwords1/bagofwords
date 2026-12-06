"""Which published dashboards read a saved query.

Found at change time from the live releases' step code: each `load_entity`
ref is resolved as a run resolves it (id, slug, title, a former name, a
partial match), and a saved query that loads this one counts as reading it.
Only the live release counts: a draft or an unpublished dashboard reads
nothing.
"""
import asyncio
import uuid

import pytest

from app.dependencies import async_session_maker
from tests.e2e.dashboards.dashboard_setup import own
from tests.e2e.dashboards.test_dashboard_usage import _publish, spawned  # noqa: F401

STEP = "multi_source/q_sales/step"


def _grid(rows, fields):
    return {"rows": rows, "columns": [{"field": f, "headerName": f} for f in fields],
            "info": {"total_rows": len(rows), "total_columns": len(fields)}}


def _saved_query(corpus, title, code="SELECT 1", status="published"):
    from app.models.entity import Entity

    async def add():
        async with async_session_maker() as db:
            entity = Entity(organization_id=corpus.cast.org_id, owner_id=corpus.cast.id("owner"), type="model",
                            title=title, slug=f"{title.lower().replace(' ', '-')}-{uuid.uuid4().hex[:6]}",
                            code=code, status=status, data=_grid([{"region": "north", "n": 1}], ["region", "n"]))
            db.add(entity)
            await db.commit()
            return str(entity.id)

    return asyncio.run(add())


def _dashboard_loading(corpus_rows, corpus, ref):
    # Names the chinook agent, so Publish checks only that source's
    # connection (the corpus has a broken one it does not use).
    code = ("def generate_df(ds_clients, excel_files):\n"
            "    ds_clients['חנות מוזיקה']\n"
            f"    return load_entity({ref!r})\n")
    corpus_rows.update("steps", corpus.ids[STEP], code=code)
    return own(corpus_rows, corpus, "multi_source/dash")


def _reading(corpus, entity_id):
    from app.services.entity_dependencies import dashboards_reading

    async def go():
        async with async_session_maker() as db:
            return await dashboards_reading(db, corpus.cast.org_id, entity_id)

    return asyncio.run(go())


@pytest.mark.e2e
def test_a_dashboard_loading_a_saved_query_by_title_reads_it(corpus, corpus_rows, test_client, spawned):
    eid = _saved_query(corpus, "Regional orders")
    aid = _dashboard_loading(corpus_rows, corpus, "Regional orders")
    _publish(test_client, corpus, spawned, aid)

    (dash,) = _reading(corpus, eid)
    assert dash["id"] == aid and dash["link"] == f"/d/{aid}"
    assert [(q["ref"], q["via"]) for q in dash["queries"]] == [("Regional orders", None)]
    assert dash["owner_id"] and dash["published_by"]


@pytest.mark.e2e
def test_a_ref_by_a_former_name_counts(corpus, corpus_rows, test_client, spawned):
    from app.models.entity import Entity

    eid = _saved_query(corpus, "Regional orders")
    aid = _dashboard_loading(corpus_rows, corpus, "Regional orders")
    _publish(test_client, corpus, spawned, aid)

    async def rename():
        async with async_session_maker() as db:
            entity = await db.get(Entity, eid)
            entity.title = "Orders per region"
            await db.commit()

    asyncio.run(rename())
    assert [d["id"] for d in _reading(corpus, eid)] == [aid]


@pytest.mark.e2e
def test_a_saved_query_loading_this_one_counts(corpus, corpus_rows, test_client, spawned):
    inner = _saved_query(corpus, "Raw orders")
    outer = _saved_query(corpus, "Regional orders",
                         code="def generate_df(ds_clients, excel_files):\n    return load_entity('Raw orders')\n")
    aid = _dashboard_loading(corpus_rows, corpus, "Regional orders")
    _publish(test_client, corpus, spawned, aid)

    (dash,) = _reading(corpus, inner)
    assert [(q["ref"], q["via"]) for q in dash["queries"]] == [("Regional orders", outer)]


@pytest.mark.e2e
def test_a_dashboard_reading_another_saved_query_does_not_count(corpus, corpus_rows, test_client, spawned):
    eid = _saved_query(corpus, "Regional orders")
    _saved_query(corpus, "Monthly churn")
    aid = _dashboard_loading(corpus_rows, corpus, "Monthly churn")
    _publish(test_client, corpus, spawned, aid)

    assert _reading(corpus, eid) == []


@pytest.mark.e2e
def test_only_the_live_release_counts(corpus, corpus_rows, test_client, spawned):
    """The conversation's draft reads it too, but readers only see the live
    release: an unpublished dashboard reads nothing."""
    eid = _saved_query(corpus, "Regional orders")
    aid = _dashboard_loading(corpus_rows, corpus, "Regional orders")
    assert _reading(corpus, eid) == []  # not published yet

    _publish(test_client, corpus, spawned, aid)
    corpus_rows.update("artifacts", aid, published_release_id=None)
    assert _reading(corpus, eid) == []
