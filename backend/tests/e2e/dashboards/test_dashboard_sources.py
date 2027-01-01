"""What each published dashboard reads, on Monitoring > Dashboards: its tables,
columns and files, the statements behind them, and the dashboards that share a
source. Recorded by a real Publish; what was not recorded says so.
"""
import uuid
from datetime import datetime

import pytest

from tests.e2e.dashboards.dashboard_setup import as_, own, publish
from tests.e2e.dashboards.test_dashboard_monitoring import NOT_ADMINS, _page, _rows
from tests.e2e.dashboards.test_dashboard_usage import (  # noqa: F401 -- fixture
    _dashboard_reading,
    _publish,
    _release_events,
    spawned,
)

SALES, DECK = "conv_three_dash/dash_sales", "conv_three_dash/deck"
STEP = "multi_source/q_sales/step"
FILE_CODE = ("def generate_df(ds_clients, excel_files):\n    import pandas as pd\n"
             "    return pd.read_csv(excel_files[0].path)\n")


def _lineage(client, corpus, aid, person="admin", **params):
    resp = client.get(f"/api/console/dashboards/{aid}/sources", params=params, headers=as_(corpus, person))
    if person != "admin":
        return resp
    assert resp.status_code == 200, resp.text
    return resp.json()


def _options(client, corpus, **params):
    resp = client.get("/api/console/dashboards/sources", params=params, headers=as_(corpus, "admin"))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _file(corpus_rows, corpus, name="targets.csv"):
    return corpus_rows.insert("files", filename=name, path=f"uploads/files/{uuid.uuid4()}.csv", content_type="text/csv",
                              user_id=corpus.cast.id("owner"), organization_id=corpus.cast.org_id, source_kind="upload")


def _release_steps(corpus_rows, release):
    from sqlalchemy import text
    with corpus_rows.engine.connect() as conn:
        return [str(r[0]) for r in conn.execute(text(
            "SELECT s.id FROM steps s JOIN queries q ON q.default_step_id = s.id WHERE q.artifact_release_id = :r"),
            {"r": release})]


@pytest.mark.e2e
def test_a_publish_shows_the_table_the_columns_and_the_sql(corpus, corpus_rows, test_client, spawned):  # noqa: F811
    aid, dsid, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}", "{b}"')
    release = _publish(test_client, corpus, spawned, aid)

    row = _rows(test_client, corpus)[aid]
    assert row["sources"] == {"status": "recorded", "tables": 1, "files": 0}
    assert dsid in {a["id"] for a in row["agents"]}

    found = _lineage(test_client, corpus, aid)
    assert found["status"] == "recorded" and found["published_by"] and found["published_at"]
    (query,) = found["queries"]
    (source,) = query["sources"]
    assert (source["kind"], source["name"], source["certain"], source["available"]) == ("table", table["name"], True, True)
    assert set(source["columns"]) == {cols[0], cols[1]}
    assert source["connection_name"] and source["connection_type"]
    assert query["reason"] is None and query["agents"] == ["חנות מוזיקה"]
    (statement,) = query["statements"]
    assert f'FROM {table["name"]}' in statement
    assert len(_release_events(corpus_rows, release)) == 1


@pytest.mark.e2e
def test_a_source_leads_to_every_dashboard_reading_it(corpus, corpus_rows, test_client, spawned):  # noqa: F811
    aid, dsid, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}"')
    _publish(test_client, corpus, spawned, aid)
    other, silent = own(corpus_rows, corpus, SALES), own(corpus_rows, corpus, DECK)
    step, *_ = _release_steps(corpus_rows, publish(other))
    publish(silent)
    link = _lineage(test_client, corpus, aid)["queries"][0]["sources"][0]
    assert link["dashboards"] == 1

    # A second dashboard on the same table, spelled in another case.
    corpus_rows.insert("table_usage_events", org_id=corpus.cast.org_id, data_source_id=dsid, step_id=step,
                       table_fqn=table["name"].upper(), datasource_table_id=table["id"], columns=[cols[1]],
                       source_type="sql", success=True)
    assert _lineage(test_client, corpus, aid)["queries"][0]["sources"][0]["dashboards"] == 2
    page = _page(test_client, corpus, source=link["key"])
    assert {i["id"] for i in page["items"]} == {aid, other} and page["total_items"] == 2
    (option,) = [o for o in _options(test_client, corpus)["items"] if o["key"] == link["key"]]
    assert option["dashboards"] == 2 and option["name"] == table["name"]
    assert [o["key"] for o in _options(test_client, corpus, search=table["name"].lower())["items"]][:1] == [link["key"]]
    assert _options(test_client, corpus, search="no such table")["items"] == []
    for unknown in ("table:nowhere:nothing", "file:nothing", "nonsense", "table:x"):
        assert _page(test_client, corpus, source=unknown)["items"] == [], unknown


@pytest.mark.e2e
@pytest.mark.parametrize("named", [True, False])
def test_files_are_listed_and_only_named_ones_are_certain(corpus, corpus_rows, test_client, named):
    aid = own(corpus_rows, corpus, "multi_source/dash")
    release = publish(aid)
    (step,) = _release_steps(corpus_rows, release)
    first, second = _file(corpus_rows, corpus), _file(corpus_rows, corpus, "notes.csv")
    corpus_rows.update("steps", step, code=FILE_CODE, source_files={"ids": [first, second], "only": named})

    # Nothing but files is read: known without a run.
    assert _rows(test_client, corpus)[aid]["sources"] == {"status": "recorded", "tables": 0, "files": 2}
    sources = _lineage(test_client, corpus, aid)["queries"][0]["sources"]
    assert [(s["name"], s["origin"], s["certain"]) for s in sources] == [
        ("targets.csv", "upload", named), ("notes.csv", "upload", named)]
    assert [i["id"] for i in _page(test_client, corpus, source=f"file:{first}")["items"]] == [aid]

    # A deleted file is still said to be read; it is no longer offered as a filter.
    corpus_rows.update("files", first, deleted_at=datetime(2026, 4, 2))
    gone = _lineage(test_client, corpus, aid)["queries"][0]["sources"][0]
    assert (gone["name"], gone["available"]) == ("", False)
    assert f"file:{first}" not in {o["key"] for o in _options(test_client, corpus)["items"]}


@pytest.mark.e2e
def test_what_was_not_recorded_says_why(corpus, corpus_rows, test_client):
    deck, older = own(corpus_rows, corpus, DECK), own(corpus_rows, corpus, "multi_source/dash")
    deck_release = publish(deck)
    release = publish(older)  # the copies as they are, without a run: as before this was recorded
    (step,) = _release_steps(corpus_rows, release)
    for reader in (step, *_release_steps(corpus_rows, deck_release)):
        corpus_rows.update("steps", reader, code="def generate_df(ds_clients, excel_files):\n"
                                                 "    return ds_clients['x'].execute_query('SELECT 1')\n")

    def reasons(aid):
        found = _lineage(test_client, corpus, aid)
        assert found["status"] == _rows(test_client, corpus)[aid]["sources"]["status"]
        return found["status"], {q["reason"] for q in found["queries"]}

    assert reasons(deck) == ("not_recorded", {"slides"})
    assert reasons(older) == ("not_recorded", {"older"})
    # The rows it kept when its query failed at Publish.
    corpus_rows.update("artifact_releases", release, step_failures=[
        {"step": _title(corpus_rows, step), "reason": "x", "keepable": True, "kept": True}])
    assert reasons(older) == ("not_recorded", {"failed"})
    # Code that is gone says nothing about what it read.
    corpus_rows.update("artifact_releases", release, step_failures=None)
    corpus_rows.update("steps", step, code="")
    assert reasons(older) == ("not_recorded", {"older"})
    corpus_rows.update("artifact_releases", release, viewer_layout={"charts": [], "markdown": ""})
    assert reasons(older) == ("not_recorded", {"per_viewer"})


def _title(corpus_rows, step):
    from sqlalchemy import text
    with corpus_rows.engine.connect() as conn:
        return conn.execute(text("SELECT title FROM steps WHERE id = :s"), {"s": step}).scalar()


@pytest.mark.e2e
def test_a_saved_query_is_named_and_its_tables_are_not_claimed(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, "multi_source/dash")
    (step,) = _release_steps(corpus_rows, publish(aid))
    corpus_rows.update("steps", step, code='def generate_df(ds_clients, excel_files):\n    return load_entity("Net revenue")\n')
    (query,) = _lineage(test_client, corpus, aid)["queries"]
    assert (query["reason"], query["saved_queries"], query["sources"]) == ("saved_query", ["Net revenue"], [])
    assert _rows(test_client, corpus)[aid]["sources"]["status"] == "not_recorded"


@pytest.mark.e2e
def test_only_full_admins_see_what_a_dashboard_reads(corpus, corpus_rows, test_client):
    aid, draft = own(corpus_rows, corpus, SALES), own(corpus_rows, corpus, DECK)
    publish(aid)
    _lineage(test_client, corpus, aid)
    for person in NOT_ADMINS:
        assert _lineage(test_client, corpus, aid, person).status_code in (401, 403, 404), person
        listed = test_client.get("/api/console/dashboards/sources", headers=as_(corpus, person))
        assert listed.status_code in (401, 403, 404), person
    for missing in (draft, str(uuid.uuid4())):  # nothing published; nothing at all
        resp = test_client.get(f"/api/console/dashboards/{missing}/sources", headers=as_(corpus, "admin"))
        assert resp.status_code == 404


@pytest.mark.e2e
def test_analytics_counts_signed_in_views_apart(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, SALES)
    publish(aid)
    now = datetime.utcnow()
    for viewer, views in (("a", 5), ("b", 1), ("", 4)):
        corpus_rows.insert("artifact_view_days", artifact_id=aid, day=now.date().isoformat(), surface="standalone",
                           viewer_hash=viewer, views=views, created_at=now, updated_at=now)
    body = test_client.get(f"/api/artifacts/{aid}/runtime/analytics?days=30", headers=as_(corpus, "admin")).json()
    assert (body["views"], body["signedInViews"], body["authenticatedViewers"]) == (10, 6, 2)
