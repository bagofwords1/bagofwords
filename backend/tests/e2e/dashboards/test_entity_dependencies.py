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
from tests.e2e.dashboards.dashboard_setup import as_, own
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
    assert [q["ref"] for q in dash["queries"]] == ["Regional orders"]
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
def test_a_saved_query_loading_this_one_does_not_count(corpus, corpus_rows, test_client, spawned):
    """A saved query's run has no load_entity: one that names this one keeps
    the rows it was saved with, so a change here never reaches a dashboard
    that reads it. Only direct readers count."""
    inner = _saved_query(corpus, "Raw orders")
    _saved_query(corpus, "Regional orders",
                 code="def generate_df(ds_clients, excel_files):\n    return load_entity('Raw orders')\n")
    aid = _dashboard_loading(corpus_rows, corpus, "Regional orders")
    _publish(test_client, corpus, spawned, aid)

    assert _reading(corpus, inner) == []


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


@pytest.mark.e2e
def test_the_warning_names_dashboards_only_to_who_may_open_them(corpus, corpus_rows, test_client, spawned):
    """GET /entities/{id}/dashboards: the owner of the dashboard sees its
    name; someone who may not open it sees a count only."""
    eid = _saved_query(corpus, "Regional orders")
    aid = _dashboard_loading(corpus_rows, corpus, "Regional orders")
    _publish(test_client, corpus, spawned, aid)

    owner = test_client.get(f"/api/entities/{eid}/dashboards", headers=as_(corpus, "owner")).json()
    assert owner["total"] == 1 and owner["hidden"] == 0
    assert [(d["id"], d["can_edit"]) for d in owner["dashboards"]] == [(aid, True)]

    member = test_client.get(f"/api/entities/{eid}/dashboards", headers=as_(corpus, "member"))
    if member.status_code == 404:
        pytest.skip("the member cannot read this saved query in the corpus")
    body = member.json()
    assert body["total"] == 1 and body["dashboards"] == [] and body["hidden"] == 1


@pytest.mark.e2e
def test_the_warning_says_nothing_when_nothing_reads_it(corpus, test_client):
    eid = _saved_query(corpus, "Unused query")
    body = test_client.get(f"/api/entities/{eid}/dashboards", headers=as_(corpus, "owner")).json()
    assert body == {"dashboards": [], "hidden": 0, "total": 0}


@pytest.mark.e2e
def test_deleting_an_agent_warns_about_dashboards_reading_its_saved_queries(corpus, corpus_rows, test_client,
                                                                            spawned):
    """A saved query attached to this agent only is deleted with it: the
    dashboards that read it are listed before the delete."""
    from app.models.data_source import DataSource
    from app.models.entity import Entity

    eid = _saved_query(corpus, "Regional orders")
    dsid = corpus.cast.data_sources["chinook"]

    async def attach():
        async with async_session_maker() as db:
            from sqlalchemy.orm import selectinload
            from sqlalchemy import select
            entity = (await db.execute(select(Entity).options(selectinload(Entity.data_sources))
                                       .where(Entity.id == eid))).scalar_one()
            entity.data_sources = [await db.get(DataSource, dsid)]
            await db.commit()

    asyncio.run(attach())
    aid = _dashboard_loading(corpus_rows, corpus, "Regional orders")
    _publish(test_client, corpus, spawned, aid)

    body = test_client.get(f"/api/data_sources/{dsid}/entity-dashboards", headers=as_(corpus, "admin")).json()
    assert body["saved_queries"] >= 1
    assert aid in {d["id"] for d in body["dashboards"]} or body["hidden"] >= 1
    assert body["total"] >= 1


def _frame_code(columns):
    """A saved query's code that returns one row with ``columns``."""
    cols = ", ".join(f"{c!r}: [1]" for c in columns)
    return f"def generate_df(ds_clients, excel_files):\n    return pd.DataFrame({{{cols}}})\n"


def _notices(corpus_rows, corpus, aid, who="owner"):
    import json

    from tests.e2e.dashboards.test_dashboard_usage import _rows

    out = []
    for r in _rows(corpus_rows, "SELECT subject_json FROM notifications WHERE type = 'dashboard_entity_changed' "
                                "AND user_id = :u AND group_key = :g AND deleted_at IS NULL",
                   u=corpus.cast.id(who), g=f"dashboard_entity:{aid}"):
        subject = r["subject_json"]
        out.append(json.loads(subject) if isinstance(subject, str) else subject)
    return out


def _kinds(notices):
    return [(p["kind"], p.get("reason")) for n in notices for d in n["dashboards"] for p in d["problems"]]


def _on_chinook(corpus, eid):
    """Ties the saved query to the chinook agent only: with no agent its run
    builds every agent's clients, and the corpus has one that needs each
    user's own credentials."""
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from app.models.data_source import DataSource
    from app.models.entity import Entity

    async def attach():
        async with async_session_maker() as db:
            entity = (await db.execute(select(Entity).options(selectinload(Entity.data_sources))
                                       .where(Entity.id == eid))).scalar_one()
            entity.data_sources = [await db.get(DataSource, corpus.cast.data_sources["chinook"])]
            await db.commit()

    asyncio.run(attach())


def _read_by_dashboard(corpus, corpus_rows, test_client, spawned, columns=("region", "n")):
    eid = _saved_query(corpus, "Regional orders", code=_frame_code(columns))
    _on_chinook(corpus, eid)
    admin = as_(corpus, "admin")
    first = test_client.post(f"/api/entities/{eid}/run", headers=admin, json={})
    assert first.status_code == 200, first.text
    aid = _dashboard_loading(corpus_rows, corpus, "Regional orders")
    _publish(test_client, corpus, spawned, aid)
    return eid, aid, admin


@pytest.mark.e2e
def test_unpublishing_tells_the_dashboards_owner(corpus, corpus_rows, test_client, spawned):
    eid, aid, admin = _read_by_dashboard(corpus, corpus_rows, test_client, spawned)

    resp = test_client.put(f"/api/entities/{eid}", headers=admin, json={"status": "draft"})
    assert resp.status_code == 200, resp.text

    (notice,) = _notices(corpus_rows, corpus, aid)
    (dash,) = notice["dashboards"]
    assert dash["id"] == aid and dash["status"] == "will_fail" and dash["can_fix"] is True
    assert _kinds([notice]) == [("entity_unavailable", "unpublished")]
    # Its code: the agent cannot read a saved query that is not published.
    (problem,) = dash["problems"]
    assert "generate_df" in problem["sql"] and problem["columns"] == ["region", "n"]
    assert notice["i18n"]["title_variant"] == "entity_unavailable"


@pytest.mark.e2e
def test_deleting_tells_the_owner_and_keeps_the_definition(corpus, corpus_rows, test_client, spawned):
    eid, aid, admin = _read_by_dashboard(corpus, corpus_rows, test_client, spawned)

    assert test_client.delete(f"/api/entities/{eid}", headers=admin).status_code == 200

    (notice,) = _notices(corpus_rows, corpus, aid)
    (problem,) = notice["dashboards"][0]["problems"]
    assert problem["kind"] == "entity_deleted"
    assert "generate_df" in problem["sql"] and problem["columns"] == ["region", "n"]


@pytest.mark.e2e
def test_an_edit_that_changes_the_result_tells_the_owner(corpus, corpus_rows, test_client, spawned):
    eid, aid, admin = _read_by_dashboard(corpus, corpus_rows, test_client, spawned)

    assert test_client.put(f"/api/entities/{eid}", headers=admin,
                           json={"code": _frame_code(["region"])}).status_code == 200
    assert _notices(corpus_rows, corpus, aid) == []  # nothing until the new code has run
    assert test_client.post(f"/api/entities/{eid}/run", headers=admin, json={}).status_code == 200

    (notice,) = _notices(corpus_rows, corpus, aid)
    (problem,) = notice["dashboards"][0]["problems"]
    assert problem["kind"] == "entity_changed" and notice["dashboards"][0]["status"] == "changed"
    assert [(i["kind"], i.get("column")) for i in problem["issues"]] == [("column_missing", "n")]


@pytest.mark.e2e
def test_an_edit_that_keeps_the_result_says_nothing(corpus, corpus_rows, test_client, spawned):
    eid, aid, admin = _read_by_dashboard(corpus, corpus_rows, test_client, spawned)

    new_code = _frame_code(["region", "n"]).replace("[1]", "[2]")
    assert test_client.put(f"/api/entities/{eid}", headers=admin, json={"code": new_code}).status_code == 200
    assert test_client.post(f"/api/entities/{eid}/run", headers=admin, json={}).status_code == 200

    assert _notices(corpus_rows, corpus, aid) == []


@pytest.mark.e2e
def test_a_rerun_of_an_unchanged_query_says_nothing(corpus, corpus_rows, test_client, spawned):
    eid, aid, admin = _read_by_dashboard(corpus, corpus_rows, test_client, spawned)

    assert test_client.post(f"/api/entities/{eid}/run", headers=admin, json={}).status_code == 200
    assert _notices(corpus_rows, corpus, aid) == []


@pytest.mark.e2e
def test_an_edit_that_breaks_the_query_tells_the_owner(corpus, corpus_rows, test_client, spawned):
    eid, aid, admin = _read_by_dashboard(corpus, corpus_rows, test_client, spawned)

    broken = "def generate_df(ds_clients, excel_files):\n    raise ValueError('no such column: n')\n"
    assert test_client.put(f"/api/entities/{eid}", headers=admin, json={"code": broken}).status_code == 200
    assert test_client.post(f"/api/entities/{eid}/run", headers=admin, json={}).status_code != 200

    (notice,) = _notices(corpus_rows, corpus, aid)
    (problem,) = notice["dashboards"][0]["problems"]
    assert problem["kind"] == "entity_fails" and "no such column" in problem["failure"]
    # Not live: the failed run keeps the stored result, the dashboard keeps
    # showing it and only stops updating.
    assert problem["reason"] == "stale" and notice["dashboards"][0]["status"] == "changed"
    assert "no such column" in problem["sql"]  # its code as it is now, for the agent to diagnose
    assert notice["i18n"]["title_variant"] == "entity_stale"


@pytest.mark.e2e
def test_a_live_saved_query_that_breaks_will_fail_its_dashboards(corpus, corpus_rows, test_client, spawned):
    """A live saved query runs on every read: broken, it fails the dashboard."""
    eid, aid, admin = _read_by_dashboard(corpus, corpus_rows, test_client, spawned)
    assert test_client.put(f"/api/entities/{eid}", headers=admin,
                           json={"auto_refresh_enabled": True}).status_code == 200

    broken = "def generate_df(ds_clients, excel_files):\n    raise ValueError('no such column: n')\n"
    assert test_client.put(f"/api/entities/{eid}", headers=admin, json={"code": broken}).status_code == 200
    test_client.post(f"/api/entities/{eid}/run", headers=admin, json={})

    (notice,) = _notices(corpus_rows, corpus, aid)
    (problem,) = notice["dashboards"][0]["problems"]
    assert (problem["kind"], problem["reason"]) == ("entity_fails", "live")
    assert notice["dashboards"][0]["status"] == "will_fail"


@pytest.mark.e2e
def test_who_made_the_change_is_not_told(corpus, corpus_rows, test_client, spawned):
    """The dashboard's own owner unpublishing it was warned before: no notice."""
    eid, aid, _ = _read_by_dashboard(corpus, corpus_rows, test_client, spawned)

    resp = test_client.put(f"/api/entities/{eid}", headers=as_(corpus, "owner"), json={"status": "draft"})
    if resp.status_code != 200:
        pytest.skip("the owner may not unpublish this saved query in the corpus")
    assert _notices(corpus_rows, corpus, aid) == []


def _dashboard_with_code(corpus_rows, corpus, body):
    """The corpus dashboard whose one query runs ``body`` (after naming the
    chinook agent, so Publish checks only its connection)."""
    code = ("def generate_df(ds_clients, excel_files):\n"
            "    ds_clients['חנות מוזיקה']\n" + "".join(f"    {line}\n" for line in body))
    corpus_rows.update("steps", corpus.ids[STEP], code=code)
    return own(corpus_rows, corpus, "multi_source/dash")


def _two_column_query(corpus, test_client):
    eid = _saved_query(corpus, "Regional orders", code=_frame_code(["region", "orders_count"]))
    _on_chinook(corpus, eid)
    admin = as_(corpus, "admin")
    assert test_client.post(f"/api/entities/{eid}/run", headers=admin, json={}).status_code == 200
    return eid, admin


def _drop_orders_count(test_client, eid, admin):
    assert test_client.put(f"/api/entities/{eid}", headers=admin,
                           json={"code": _frame_code(["region"])}).status_code == 200
    assert test_client.post(f"/api/entities/{eid}/run", headers=admin, json={}).status_code == 200


@pytest.mark.e2e
def test_a_dropped_column_the_dashboard_does_not_use_says_nothing(corpus, corpus_rows, test_client, spawned):
    """The dashboard shows only `region`: losing `orders_count` changes nothing
    a reader sees."""
    eid, admin = _two_column_query(corpus, test_client)
    aid = _dashboard_with_code(corpus_rows, corpus, ["df = load_entity('Regional orders')",
                                                     "return df[['region']]"])
    _publish(test_client, corpus, spawned, aid)

    _drop_orders_count(test_client, eid, admin)

    assert _notices(corpus_rows, corpus, aid) == []


@pytest.mark.e2e
def test_a_dropped_column_the_dashboard_shows_tells_the_owner(corpus, corpus_rows, test_client, spawned):
    eid, admin = _two_column_query(corpus, test_client)
    aid = _dashboard_with_code(corpus_rows, corpus, ["return load_entity('Regional orders')"])
    _publish(test_client, corpus, spawned, aid)

    _drop_orders_count(test_client, eid, admin)

    (notice,) = _notices(corpus_rows, corpus, aid)
    assert _kinds([notice]) == [("entity_changed", None)]
    # What the dashboard's query shows today: the Fix request names what the
    # next refresh loses, which the agent cannot see once the query changed.
    (problem,) = notice["dashboards"][0]["problems"]
    assert problem["shown"] == ["region", "orders_count"]


@pytest.mark.e2e
def test_a_dropped_column_the_dashboard_filters_by_tells_the_owner(corpus, corpus_rows, test_client, spawned):
    """Not shown, but the code filters by it: the query breaks."""
    eid, admin = _two_column_query(corpus, test_client)
    aid = _dashboard_with_code(corpus_rows, corpus, ["df = load_entity('Regional orders')",
                                                     "return df[df['orders_count'] > 0][['region']]"])
    _publish(test_client, corpus, spawned, aid)

    _drop_orders_count(test_client, eid, admin)

    (notice,) = _notices(corpus_rows, corpus, aid)
    assert _kinds([notice]) == [("entity_changed", None)]


def test_a_column_is_named_only_as_a_whole_word():
    from app.services.entity_dependencies import _names_column

    assert _names_column("return df['orders_count']", "orders_count")
    assert _names_column('SELECT Orders_Count FROM t', "orders_count")
    assert _names_column("df.orders_count.sum()", "orders_count")
    assert not _names_column("return df[['region']]", "n")
    assert not _names_column("df['orders_count_eu']", "orders_count")


@pytest.mark.e2e
def test_two_saved_queries_deleted_are_both_on_the_notice(corpus, corpus_rows, test_client, spawned):
    """One notice per dashboard, but each saved query it reads is its own
    problem: the second delete must not wipe the first (an agent delete
    removes all of its saved queries at once)."""
    admin = as_(corpus, "admin")
    ids = []
    for title in ("Regional orders", "Country totals"):
        eid = _saved_query(corpus, title, code=_frame_code(["region", "n"]))
        _on_chinook(corpus, eid)
        assert test_client.post(f"/api/entities/{eid}/run", headers=admin, json={}).status_code == 200
        ids.append(eid)
    aid = _dashboard_with_code(corpus_rows, corpus, ["a = load_entity('Regional orders')",
                                                     "b = load_entity('Country totals')",
                                                     "return a"])
    _publish(test_client, corpus, spawned, aid)

    for eid in ids:
        assert test_client.delete(f"/api/entities/{eid}", headers=admin).status_code == 200

    (notice,) = _notices(corpus_rows, corpus, aid)
    (dash,) = notice["dashboards"]
    assert sorted(p["entity"] for p in dash["problems"]) == ["Country totals", "Regional orders"]
    assert dash["status"] == "will_fail"


def test_a_newer_report_replaces_only_its_own_saved_query():
    from app.services.entity_dependencies import _keep_other_queries

    old = [{"id": "d", "status": "will_fail", "problems": [
        {"kind": "entity_deleted", "entity_id": "a", "entity": "A"},
        {"kind": "entity_fails", "reason": "stale", "entity_id": "b", "entity": "B"}]}]
    new = {"id": "d", "status": "changed", "problems": [
        {"kind": "entity_fails", "reason": "stale", "entity_id": "b", "entity": "B2"}]}

    merged = _keep_other_queries(new, old, "b")

    assert [p["entity"] for p in merged["problems"]] == ["A", "B2"]
    assert merged["status"] == "will_fail"  # the deleted one still breaks it
    assert _keep_other_queries(new, None, "b") is new


BROKEN = "def generate_df(ds_clients, excel_files):\n    raise ValueError('no such column: n')\n"


@pytest.mark.e2e
def test_a_failed_run_of_unsaved_code_says_nothing(corpus, corpus_rows, test_client, spawned):
    """Code sent with a run is saved only when the run succeeds: a failure
    leaves the saved query as it was, and its dashboards with it."""
    eid, aid, admin = _read_by_dashboard(corpus, corpus_rows, test_client, spawned)

    assert test_client.post(f"/api/entities/{eid}/run", headers=admin, json={"code": BROKEN}).status_code != 200

    assert _notices(corpus_rows, corpus, aid) == []


@pytest.mark.e2e
def test_a_result_stored_before_fingerprints_still_reports_the_edit(corpus, corpus_rows, test_client, spawned):
    """Saved queries run before this change have no fingerprint on their
    result: their first edit is still reported."""
    from app.models.entity import Entity

    eid, aid, admin = _read_by_dashboard(corpus, corpus_rows, test_client, spawned)

    async def strip():
        async with async_session_maker() as db:
            entity = await db.get(Entity, eid)
            data = dict(entity.data)
            data["info"] = {k: v for k, v in (data.get("info") or {}).items() if k != "definition_fingerprint"}
            entity.data = data
            await db.commit()

    asyncio.run(strip())
    assert test_client.put(f"/api/entities/{eid}", headers=admin,
                           json={"code": _frame_code(["region"])}).status_code == 200
    assert test_client.post(f"/api/entities/{eid}/run", headers=admin, json={}).status_code == 200

    assert _kinds(_notices(corpus_rows, corpus, aid)) == [("entity_changed", None)]


@pytest.mark.e2e
def test_running_a_broken_query_again_tells_no_one_again(corpus, corpus_rows, test_client, spawned):
    from tests.e2e.dashboards.test_dashboard_usage import _rows

    eid, aid, admin = _read_by_dashboard(corpus, corpus_rows, test_client, spawned)
    assert test_client.put(f"/api/entities/{eid}", headers=admin, json={"code": BROKEN}).status_code == 200
    test_client.post(f"/api/entities/{eid}/run", headers=admin, json={})
    from sqlalchemy import text
    with corpus_rows.engine.begin() as conn:
        conn.execute(text("UPDATE notifications SET dismissed_at = CURRENT_TIMESTAMP WHERE group_key = :g"),
                     {"g": f"dashboard_entity:{aid}"})

    test_client.post(f"/api/entities/{eid}/run", headers=admin, json={})

    rows = _rows(corpus_rows, "SELECT dismissed_at FROM notifications WHERE group_key = :g AND user_id = :u",
                 g=f"dashboard_entity:{aid}", u=corpus.cast.id("owner"))
    assert len(rows) == 1 and rows[0]["dismissed_at"] is not None


@pytest.mark.e2e
def test_a_run_that_unpublishes_tells_the_owner(corpus, corpus_rows, test_client, spawned):
    eid, aid, admin = _read_by_dashboard(corpus, corpus_rows, test_client, spawned)

    assert test_client.post(f"/api/entities/{eid}/run", headers=admin, json={"status": "draft"}).status_code == 200

    assert _kinds(_notices(corpus_rows, corpus, aid)) == [("entity_unavailable", "unpublished")]


@pytest.mark.e2e
def test_the_notice_is_worded_after_its_worst_saved_query(corpus, corpus_rows, test_client, spawned):
    """One saved query deleted (the dashboard will fail), then another one
    broken (on its own it would only stop updating): the notice still says
    the dashboard will fail, and names both."""
    admin = as_(corpus, "admin")
    ids = []
    for title in ("Regional orders", "Country totals"):
        eid = _saved_query(corpus, title, code=_frame_code(["region", "n"]))
        _on_chinook(corpus, eid)
        assert test_client.post(f"/api/entities/{eid}/run", headers=admin, json={}).status_code == 200
        ids.append(eid)
    aid = _dashboard_with_code(corpus_rows, corpus, ["a = load_entity('Regional orders')",
                                                     "b = load_entity('Country totals')",
                                                     "return a"])
    _publish(test_client, corpus, spawned, aid)

    assert test_client.delete(f"/api/entities/{ids[0]}", headers=admin).status_code == 200
    assert test_client.put(f"/api/entities/{ids[1]}", headers=admin, json={"code": BROKEN}).status_code == 200
    test_client.post(f"/api/entities/{ids[1]}/run", headers=admin, json={})

    (notice,) = _notices(corpus_rows, corpus, aid)
    assert notice["dashboards"][0]["status"] == "will_fail"
    # Several saved queries: worded as several, and as failing.
    assert notice["i18n"]["title_variant"] == "entity_several_fail"
    assert set(notice["i18n"]["entity"].split(", ")) == {"Regional orders", "Country totals"}


def test_a_fixed_saved_query_leaves_the_notice():
    from app.services.entity_dependencies import _keep_other_queries

    old = [{"id": "d", "problems": [{"kind": "entity_fails", "reason": "stale", "entity_id": "a", "entity": "A"}]}]
    new = {"id": "d", "status": "will_fail", "problems": [{"kind": "entity_deleted", "entity_id": "b", "entity": "B"}]}

    assert [p["entity"] for p in _keep_other_queries(new, old, "b", still_open=set())["problems"]] == ["B"]
    assert [p["entity"] for p in _keep_other_queries(new, old, "b", still_open={"a"})["problems"]] == ["A", "B"]


@pytest.mark.e2e
def test_overwriting_from_a_chat_result_tells_the_owner(corpus, corpus_rows, test_client, spawned):
    """Save Query -> "Update existing" replaces the code and the result, as
    an edit and a run do: a dashboard that loses a column it shows is told."""
    eid, aid, admin = _read_by_dashboard(corpus, corpus_rows, test_client, spawned)
    other_step = corpus.ids["conv_one_dash/q_customers/step"]

    resp = test_client.put(f"/api/entities/{eid}/from_step/{other_step}", json={}, headers=admin)
    assert resp.status_code == 200, resp.text

    (notice,) = _notices(corpus_rows, corpus, aid)
    (problem,) = notice["dashboards"][0]["problems"]
    assert problem["kind"] == "entity_changed"
    assert {i.get("column") for i in problem["issues"] if i["kind"] == "column_missing"} >= {"region", "n"}


@pytest.mark.e2e
def test_a_break_after_a_fix_is_told_again(corpus, corpus_rows, test_client, spawned):
    """Fixed, then broken again the same way: a new break, told again (the
    repeat of a run that fails is not)."""
    from tests.e2e.dashboards.test_dashboard_usage import _rows

    eid, aid, admin = _read_by_dashboard(corpus, corpus_rows, test_client, spawned)
    good = _frame_code(["region", "n"])

    def break_and_run():
        assert test_client.put(f"/api/entities/{eid}", headers=admin, json={"code": BROKEN}).status_code == 200
        test_client.post(f"/api/entities/{eid}/run", headers=admin, json={})

    break_and_run()
    from sqlalchemy import text
    with corpus_rows.engine.begin() as conn:
        conn.execute(text("UPDATE notifications SET dismissed_at = CURRENT_TIMESTAMP WHERE group_key = :g"),
                     {"g": f"dashboard_entity:{aid}"})
    assert test_client.put(f"/api/entities/{eid}", headers=admin, json={"code": good}).status_code == 200
    assert test_client.post(f"/api/entities/{eid}/run", headers=admin, json={}).status_code == 200
    break_and_run()

    rows = _rows(corpus_rows, "SELECT dismissed_at FROM notifications WHERE group_key = :g AND user_id = :u",
                 g=f"dashboard_entity:{aid}", u=corpus.cast.id("owner"))
    assert len(rows) == 2 and sum(r["dismissed_at"] is None for r in rows) == 1


@pytest.mark.e2e
@pytest.mark.parametrize("own_first", [True, False])
def test_a_namesake_on_another_agent_is_not_what_the_dashboard_reads(
        own_first, corpus, corpus_rows, test_client, spawned):
    """The dashboard's own agent has a "Regional orders" and so has another
    agent, older: only the first counts as read, as in the dashboard's run,
    whichever row is stored first."""
    from datetime import datetime

    from sqlalchemy import select

    from app.models.artifact import Artifact
    from app.models.data_source import DataSource
    from app.models.entity import Entity
    from app.services.dashboard_data import release_data_source_ids

    pair = [_saved_query(corpus, "Regional orders"), _saved_query(corpus, "Regional orders")]
    own_id, other_id = pair if own_first else reversed(pair)
    aid = _dashboard_loading(corpus_rows, corpus, "Regional orders")
    _publish(test_client, corpus, spawned, aid)

    async def attach():
        async with async_session_maker() as db:
            release_id = (await db.get(Artifact, aid)).published_release_id
            mine = await db.get(DataSource, (await release_data_source_ids(db, release_id))[0])
            other = DataSource(name=f"Other {uuid.uuid4().hex[:6]}", organization_id=corpus.cast.org_id)
            rows = {str(e.id): e for e in (await db.execute(
                select(Entity).where(Entity.id.in_([own_id, other_id])))).scalars().all()}
            rows[own_id].data_sources, rows[other_id].data_sources = [mine], [other]
            rows[other_id].created_at = datetime(2020, 1, 1)
            await db.commit()

    asyncio.run(attach())
    assert [d["id"] for d in _reading(corpus, own_id)] == [aid]
    assert _reading(corpus, other_id) == []
