"""A schema change names the published dashboards it breaks.

After a connection's schema refresh, the tables and columns the diff removed
are matched against what each live release recorded at Publish. The agent's
managers see the affected dashboards on their schema-change notification, as
each of them may see them (a Fix button only where they may edit, a count for
those they may not open); the dashboard's owner gets a notification of its
own. A change to something no dashboard reads names none.
"""
import asyncio

import pytest
from sqlalchemy import select

from tests.e2e.dashboards.dashboard_setup import as_
from tests.e2e.dashboards.test_dashboard_usage import _dashboard_reading, _publish, spawned  # noqa: F401


def _diff(*, removed_tables=(), removed_cols=None, added_cols=None, added_tables=(), new_inactive_tables=()):
    changed = [{"table": table, "removed_cols": list(cols), "type_changes": [],
                "added_cols": [{"name": c, "type": "INTEGER"} for c in (added_cols or {}).get(table, [])]}
               for table, cols in (removed_cols or {}).items()]
    return {"added_tables": list(added_tables), "removed_tables": list(removed_tables), "changed": changed,
            "new_inactive_tables": list(new_inactive_tables), "total": len(removed_tables) + len(changed),
            "counts": {"added": 0, "removed": len(removed_tables), "modified": len(changed)}, "truncated": False}


def _schema_change(corpus, dsid, diff):
    """What notify_schema_change does after a refresh: the managers' review
    notification, then the dashboards. Returns (affected, notifications)."""
    from app.dependencies import async_session_maker
    from app.models.notification import Notification
    from app.services.dashboard_dependencies import notify_affected_dashboards
    from app.services.review_producers import emit_schema_changed

    async def run():
        async with async_session_maker() as db:
            await emit_schema_changed(db, corpus.cast.org_id, dsid, summary="changed", diff=diff,
                                      agent_name="חנות מוזיקה", connection_name="sqlite-1")
            affected = await notify_affected_dashboards(db, corpus.cast.org_id, dsid, diff,
                                                        agent_name="חנות מוזיקה", connection_name="sqlite-1")
            rows = (await db.execute(select(Notification).where(
                Notification.organization_id == corpus.cast.org_id,
                Notification.type.in_(["schema_changed", "dashboard_schema_broken"]),
            ))).scalars().all()
            return affected, [(str(r.user_id), r.type, r.source, r.link, r.subject_json or {}) for r in rows]

    return asyncio.run(run())


def _dashboards_for(notes, user_id, type_):
    return [d for uid, t, _, _, subject in notes if uid == user_id and t == type_
            for d in subject.get("dashboards") or []]


@pytest.mark.e2e
def test_a_removed_column_names_the_dashboard_and_its_query(corpus, corpus_rows, test_client, spawned):
    aid, dsid, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}", "{b}"')
    _publish(test_client, corpus, spawned, aid)

    affected, notes = _schema_change(corpus, dsid, _diff(removed_cols={table["name"]: [cols[0]]},
                                                         added_cols={table["name"]: [cols[0] + "_v2"]}))

    (dash,) = affected
    assert dash["id"] == aid
    assert dash["problems"] == [{"query": dash["problems"][0]["query"], "table": table["name"].lower(),
                                 "column": cols[0], "kind": "column_removed",
                                 "columns": sorted([cols[0], cols[1]])}]
    assert dash["added"] == {table["name"].lower(): [cols[0] + "_v2"]}

    owner = corpus.cast.id("owner")
    # The owner hears about it once, with the Fix button: on the managers'
    # row if they are a manager, else on a notification of their own.
    owner_entries = (_dashboards_for(notes, owner, "schema_changed")
                     + _dashboards_for(notes, owner, "dashboard_schema_broken"))
    assert [(d["id"], d["can_fix"]) for d in owner_entries] == [(aid, True)]
    own_note = [n for n in notes if n[0] == owner and n[1] == "dashboard_schema_broken"]
    for _, _, source, link, subject in own_note:
        assert source == "dashboard" and link == f"/d/{aid}"
        assert subject["i18n"]["dashboard"]

    # An org admin who manages the agent sees it (they may read it) but is
    # no editor of it: no Fix button.
    admin = corpus.cast.id("admin")
    assert [(d["id"], d["can_fix"]) for d in _dashboards_for(notes, admin, "schema_changed")] == [(aid, False)]
    assert not _dashboards_for(notes, admin, "dashboard_schema_broken")


@pytest.mark.e2e
def test_a_removed_table_names_the_dashboard(corpus, corpus_rows, test_client, spawned):
    aid, dsid, table, _ = _dashboard_reading(corpus_rows, corpus, "COUNT(*) AS n")
    _publish(test_client, corpus, spawned, aid)

    affected, notes = _schema_change(corpus, dsid, _diff(removed_tables=[table["name"]],
                                                         added_tables=["sales_v2"],
                                                         new_inactive_tables=[table["name"] + "_renamed"]))

    assert [(d["id"], [p["kind"] for p in d["problems"]]) for d in affected] == [(aid, ["table_removed"])]
    # What the Fix request is built from: the tables the same change added
    # (a renamed table comes back inactive), the agent, when it was seen.
    (entry,) = [d for n in notes for d in n[4].get("dashboards") or [] if d["id"] == aid][:1]
    assert entry["added_tables"] == ["sales_v2", table["name"] + "_renamed"]
    assert entry["agent"] == "חנות מוזיקה" and entry["detected_at"]


@pytest.mark.e2e
def test_a_likely_rename_is_named_beside_what_broke(corpus, corpus_rows, test_client, spawned):
    aid, dsid, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}", "{b}"')
    _publish(test_client, corpus, spawned, aid)
    diff = _diff(removed_cols={table["name"]: [cols[0]]}, added_cols={table["name"]: [cols[0] + "_v2"]})
    diff["changed"][0]["renamed_cols"] = [{"from": cols[0], "to": cols[0] + "_v2"}]

    (dash,), _ = _schema_change(corpus, dsid, diff)

    assert [p["renamed_to"] for p in dash["problems"]] == [cols[0] + "_v2"]

    other = _diff(removed_tables=[table["name"]], added_tables=["sales_v2"])
    other["renamed_tables"] = [{"from": table["name"], "to": "sales_v2"}]
    (dash,), _ = _schema_change(corpus, dsid, other)
    assert [(p["kind"], p["renamed_to"]) for p in dash["problems"]] == [("table_removed", "sales_v2")]
    assert "renamed_to_inactive" not in dash["problems"][0]

    # Back under a new name but turned off for the agent: said so.
    off = _diff(removed_tables=[table["name"]], new_inactive_tables=["sales_v2"])
    off["renamed_tables"] = [{"from": table["name"], "to": "sales_v2"}]
    (dash,), _ = _schema_change(corpus, dsid, off)
    assert dash["problems"][0]["renamed_to_inactive"] is True


@pytest.mark.e2e
def test_a_change_no_dashboard_reads_names_none(corpus, corpus_rows, test_client, spawned):
    aid, dsid, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}"')
    _publish(test_client, corpus, spawned, aid)

    affected, notes = _schema_change(corpus, dsid, _diff(removed_cols={table["name"]: [cols[1]]},
                                                         removed_tables=["not_read_by_any_dashboard"]))

    assert affected == []
    assert not [n for n in notes if n[1] == "dashboard_schema_broken"]
    assert not [n for n in notes if n[4].get("dashboards")]


@pytest.mark.e2e
def test_only_the_live_release_counts(corpus, corpus_rows, test_client, spawned):
    """An unpublished dashboard is no longer read by anyone: nothing to fix."""
    aid, dsid, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}"')
    _publish(test_client, corpus, spawned, aid)
    corpus_rows.update("artifacts", aid, published_release_id=None)

    affected, _ = _schema_change(corpus, dsid, _diff(removed_cols={table["name"]: [cols[0]]}))

    assert affected == []


@pytest.mark.e2e
def test_a_reader_who_may_not_open_the_dashboard_gets_a_count(corpus, corpus_rows, test_client, spawned):
    """A dashboard's name can be confidential: who may not open it is told
    only how many such dashboards there are."""
    from app.dependencies import async_session_maker
    from app.models.artifact import Artifact
    from app.models.user import User
    from app.services.dashboard_dependencies import affected_dashboards, visible_to

    aid, dsid, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}"')
    _publish(test_client, corpus, spawned, aid)
    corpus_rows.update("artifacts", aid, visibility="none")
    diff = _diff(removed_cols={table["name"]: [cols[0]]})

    async def run():
        async with async_session_maker() as db:
            dashboards = await affected_dashboards(db, corpus.cast.org_id, dsid, diff)
            artifacts = {aid: await db.get(Artifact, aid)}
            member = await db.get(User, corpus.cast.id("member"))
            owner = await db.get(User, corpus.cast.id("owner"))
            return (await visible_to(db, dashboards, artifacts, member),
                    await visible_to(db, dashboards, artifacts, owner))

    (member_shown, member_hidden), (owner_shown, owner_hidden) = asyncio.run(run())
    assert member_shown == [] and list(member_hidden) == [aid]  # counted by id
    assert [(d["id"], d["can_fix"]) for d in owner_shown] == [(aid, True)] and owner_hidden == {}


@pytest.mark.e2e
def test_the_inbox_serves_the_dashboards_to_the_reader(corpus, corpus_rows, test_client, spawned):
    aid, dsid, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}"')
    _publish(test_client, corpus, spawned, aid)
    _schema_change(corpus, dsid, _diff(removed_cols={table["name"]: [cols[0]]}))

    items = test_client.get("/api/notifications", headers=as_(corpus, "owner")).json()
    items = items.get("items", items) if isinstance(items, dict) else items
    listed = [d for n in items for d in (n.get("subject") or {}).get("dashboards") or []]
    assert [(d["id"], d["can_fix"]) for d in listed] == [(aid, True)]


def _owner_rows(corpus_rows, corpus, aid):
    from tests.e2e.dashboards.test_dashboard_usage import _rows

    return _rows(corpus_rows, "SELECT id, dismissed_at FROM notifications WHERE type = 'dashboard_schema_broken' "
                              "AND user_id = :u AND group_key = :g ORDER BY created_at",
                 u=corpus.cast.id("owner"), g=f"dashboard_schema:{aid}")


def _manager_dashboards(corpus_rows, corpus, user):
    import json

    from tests.e2e.dashboards.test_dashboard_usage import _rows

    (row,) = _rows(corpus_rows, "SELECT subject_json FROM notifications WHERE type = 'schema_changed' "
                                "AND user_id = :u AND dismissed_at IS NULL", u=corpus.cast.id(user))
    subject = row["subject_json"]
    return json.loads(subject) if isinstance(subject, str) else subject


@pytest.mark.e2e
def test_a_dismissed_notice_does_not_silence_a_later_change(corpus, corpus_rows, test_client, spawned):
    """Dismissing one change's notice is about that change: the next change
    that breaks the same dashboard is a new notice."""
    import datetime

    aid, dsid, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}", "{b}"')
    _publish(test_client, corpus, spawned, aid)
    _schema_change(corpus, dsid, _diff(removed_cols={table["name"]: [cols[0]]}))
    rows = _owner_rows(corpus_rows, corpus, aid)
    if not rows:
        pytest.skip("the owner manages the agent in this corpus: no notice of their own")
    corpus_rows.update("notifications", rows[-1]["id"], dismissed_at=datetime.datetime.utcnow())

    _schema_change(corpus, dsid, _diff(removed_cols={table["name"]: [cols[1]]}))

    after = _owner_rows(corpus_rows, corpus, aid)
    assert len(after) == 2 and after[-1]["dismissed_at"] is None


@pytest.mark.e2e
def test_a_later_change_keeps_a_still_broken_dashboard_on_the_managers_row(corpus, corpus_rows, test_client,
                                                                           spawned):
    """emit_schema_changed rebuilds the managers' rows on every change; a
    dashboard an earlier change broke, not published again since, stays
    listed, even when the new change breaks nothing."""
    from app.dependencies import async_session_maker
    from app.services.dashboard_dependencies import manager_dashboards, notify_affected_dashboards
    from app.services.review_producers import emit_schema_changed

    aid, dsid, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}"')
    _publish(test_client, corpus, spawned, aid)
    _schema_change(corpus, dsid, _diff(removed_cols={table["name"]: [cols[0]]}))
    assert [d["id"] for d in _manager_dashboards(corpus_rows, corpus, "admin")["dashboards"]] == [aid]

    additive = _diff()
    additive["changed"] = [{"table": table["name"], "removed_cols": [], "type_changes": [],
                            "added_cols": [{"name": "new_col", "type": "TEXT"}]}]

    async def later():
        async with async_session_maker() as db:
            carried = await manager_dashboards(db, corpus.cast.org_id, dsid)
            await emit_schema_changed(db, corpus.cast.org_id, dsid, summary="added", diff=additive,
                                      agent_name="חנות מוזיקה", connection_name="sqlite-1")
            await notify_affected_dashboards(db, corpus.cast.org_id, dsid, additive,
                                             agent_name="חנות מוזיקה", carried=carried)

    asyncio.run(later())

    assert [d["id"] for d in _manager_dashboards(corpus_rows, corpus, "admin")["dashboards"]] == [aid]


@pytest.mark.e2e
def test_unlinking_tables_keeps_only_the_dashboards_usage_rows(corpus, corpus_rows, test_client, spawned):
    """A conversation's usage history goes with the table, as before; the
    published dashboard's rows outlive it, so it is still found by name."""
    from app.dependencies import async_session_maker
    from app.services.data_source_service import DataSourceService
    from tests.e2e.dashboards.test_dashboard_usage import _rows

    aid, dsid, table, cols = _dashboard_reading(corpus_rows, corpus, '"{a}"')
    _publish(test_client, corpus, spawned, aid)
    (step,) = _rows(corpus_rows, "SELECT step_id FROM table_usage_events WHERE report_id IS NULL "
                                 "AND datasource_table_id = :t", t=table["id"])
    (report,) = _rows(corpus_rows, "SELECT id FROM reports LIMIT 1")

    async def drop():
        from app.models.organization import Organization
        from app.models.table_usage_event import TableUsageEvent
        from app.models.user import User

        async with async_session_maker() as db:
            # A conversation step that read the same table.
            db.add(TableUsageEvent(org_id=corpus.cast.org_id, report_id=report["id"], data_source_id=dsid,
                                   step_id=step["step_id"], user_id=corpus.cast.id("owner"),
                                   table_fqn="chat_" + table["name"].lower(), datasource_table_id=table["id"],
                                   source_type="sql", columns=[cols[0]], success=True))
            await db.commit()
            await DataSourceService().delete_data_source_tables(
                db, dsid, await db.get(Organization, corpus.cast.org_id),
                await db.get(User, corpus.cast.id("admin")))
            await db.commit()

    asyncio.run(drop())

    left = _rows(corpus_rows, "SELECT report_id, datasource_table_id FROM table_usage_events "
                              "WHERE step_id = :s", s=step["step_id"])
    assert left == [{"report_id": None, "datasource_table_id": None}]
