"""A column a published dashboard reads changed type: run it, compare, tell.

The dashboard's queries that read the retyped column run again in the
background with a refresh's credentials, writing nothing; only a result whose
shape changed (failed, a column gone or retyped, empty values, order lost)
notifies the owners and managers. The database change itself is stood in for
by the release step's code (CAST to text, or an error): the same result a
query would return once the column changed type upstream.
"""
import asyncio

import pytest

from tests.e2e.dashboards.test_dashboard_dependencies import _diff
from tests.e2e.dashboards.test_dashboard_usage import (  # noqa: F401
    _dashboard_reading,
    _publish,
    _release_events,
    _rows,
    spawned,
)


def _retyped(table, column):
    diff = _diff()
    diff["changed"] = [{"table": table, "added_cols": [], "removed_cols": [],
                        "type_changes": [{"col": column, "from": "INTEGER", "to": "TEXT"}]}]
    return diff


def _run_check(corpus, dsid, diff, spawned):
    """notify_affected_dashboards, then the background check it starts."""
    from app.dependencies import async_session_maker
    from app.services.dashboard_dependencies import notify_affected_dashboards

    async def notify():
        async with async_session_maker() as db:
            return await notify_affected_dashboards(db, corpus.cast.org_id, dsid, diff, agent_name="חנות מוזיקה")

    removed = asyncio.run(notify())
    checked = []
    while spawned:
        checked.extend(asyncio.run(spawned.pop(0)) or [])
    return removed, checked


def _owner_entries(corpus_rows, corpus, aid):
    import json

    rows = _rows(corpus_rows, "SELECT subject_json FROM notifications WHERE type = 'dashboard_schema_broken' "
                              "AND user_id = :u AND group_key = :g", u=corpus.cast.id("owner"),
                 g=f"dashboard_schema:{aid}")
    return [json.loads(r["subject_json"]) if isinstance(r["subject_json"], str) else r["subject_json"]
            for r in rows]


def _published_step(corpus_rows, release):
    (event,) = _release_events(corpus_rows, release)
    return event["step_id"]


@pytest.mark.e2e
def test_a_type_change_that_changes_the_result_is_reported_and_nothing_is_written(
        corpus, corpus_rows, test_client, spawned):
    aid, dsid, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}", "{b}"')
    release = _publish(test_client, corpus, spawned, aid)
    step = _published_step(corpus_rows, release)
    cast = (f"def generate_df(ds_clients, excel_files):\n    return ds_clients['חנות מוזיקה'].execute_query("
            f"'SELECT CAST(\"{cols[0]}\" AS TEXT) AS \"{cols[0]}\", \"{cols[1]}\" FROM {table['name']}')\n")
    corpus_rows.update("steps", step, code=cast)
    before = _rows(corpus_rows, "SELECT data, status FROM steps WHERE id = :s", s=step)
    run_before = _rows(corpus_rows, "SELECT last_run_at, last_run_status FROM artifacts WHERE id = :a", a=aid)

    removed, checked = _run_check(corpus, dsid, _retyped(table["name"], cols[0]), spawned)

    assert removed == []  # nothing was removed: no "will fail" up front
    (dash,) = checked
    assert dash["id"] == aid and dash["status"] == "changed"
    (problem,) = dash["problems"]
    assert problem["kind"] == "result_changed"
    assert {(i["kind"], i.get("column")) for i in problem["issues"]} == {("dtype_changed", cols[0])}
    assert problem["retyped"][0]["column"] == cols[0]
    # Readers keep the stored rows; the dashboard records no run.
    assert _rows(corpus_rows, "SELECT data, status FROM steps WHERE id = :s", s=step) == before
    assert _rows(corpus_rows, "SELECT last_run_at, last_run_status FROM artifacts WHERE id = :a", a=aid) == run_before

    # No schema_changed rows here (no manager was notified), so the owner
    # hears about it on a notification of their own, worded as a change.
    (subject,) = _owner_entries(corpus_rows, corpus, aid)
    assert [(e["id"], e["status"], e["can_fix"]) for e in subject["dashboards"]] == [(aid, "changed", True)]
    assert subject["i18n"]["title_variant"] == "changed"


@pytest.mark.e2e
def test_a_type_change_that_changes_nothing_says_nothing(corpus, corpus_rows, test_client, spawned):
    aid, dsid, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}", "{b}"')
    _publish(test_client, corpus, spawned, aid)

    removed, checked = _run_check(corpus, dsid, _retyped(table["name"], cols[0]), spawned)

    assert removed == [] and checked == []
    assert _owner_entries(corpus_rows, corpus, aid) == []


@pytest.mark.e2e
def test_a_query_that_now_fails_will_fail(corpus, corpus_rows, test_client, spawned):
    aid, dsid, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}"')
    release = _publish(test_client, corpus, spawned, aid)
    corpus_rows.update("steps", _published_step(corpus_rows, release),
                       code="def generate_df(ds_clients, excel_files):\n    ds_clients['חנות מוזיקה']\n"
                            "    raise ValueError('no such function: SUM(text)')\n")

    _, checked = _run_check(corpus, dsid, _retyped(table["name"], cols[0]), spawned)

    (dash,) = checked
    assert dash["status"] == "will_fail"
    assert [i["kind"] for p in dash["problems"] for i in p["issues"]] == ["failed"]


@pytest.mark.e2e
def test_a_run_that_fails_before_any_checked_query_says_nothing(corpus, corpus_rows, test_client, spawned):
    """A connection that cannot be reached (or a refresh identity whose
    credentials expired) is not the type change's doing: no "will fail"."""
    from app.services.dashboard_publish import RunFailure

    aid, dsid, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}"')
    _publish(test_client, corpus, spawned, aid)

    async def unreachable(*args, **kwargs):
        return RunFailure("some connection", "connection refused")

    import app.services.dashboard_publish as publish
    original = publish.run_release_copies
    publish.run_release_copies = unreachable
    try:
        _, checked = _run_check(corpus, dsid, _retyped(table["name"], cols[0]), spawned)
    finally:
        publish.run_release_copies = original

    assert checked == []


@pytest.mark.e2e
def test_a_query_that_does_not_read_the_retyped_column_is_not_run(corpus, corpus_rows, test_client, spawned):
    aid, dsid, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}"')
    _publish(test_client, corpus, spawned, aid)

    removed, checked = _run_check(corpus, dsid, _retyped(table["name"], cols[1]), spawned)

    assert removed == [] and checked == []
