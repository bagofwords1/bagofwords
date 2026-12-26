"""Monitoring > Dashboards and "Who viewed it": what the organization's full
admins see of its dashboards -- and nobody else does.

The counts come from what each dashboard already records (its daily view
counters, its signed-in visits), so they must agree with the dashboard's own
Analytics and with who /d actually lets in.
"""
from datetime import datetime, timedelta

import pytest

from tests.e2e.dashboards.dashboard_setup import as_, own, publish, share

SALES, STOCK, DECK = (f"conv_three_dash/{k}" for k in ("dash_sales", "dash_stock", "deck"))
# bow_scoped holds manage_settings, which opens the rest of Monitoring but not this.
NOT_ADMINS = ("owner", "member", "direct_share", "bow_scoped", "other_org", "anonymous")


def _overview(client, corpus, person="admin", **params):
    return client.get("/api/console/dashboards", params=params, headers=as_(corpus, person))


def _page(client, corpus, **params):
    resp = _overview(client, corpus, **params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _rows(client, corpus, **params):
    return {i["id"]: i for i in _page(client, corpus, **params)["items"]}


def _view(client, corpus, aid, person):
    """One view, as the dashboard's page records it."""
    base, headers = f"/api/artifacts/{aid}/runtime", as_(corpus, person)
    token = client.get(f"{base}/view-token?surface=standalone", headers=headers)
    assert token.status_code == 200, token.text
    assert client.post(f"{base}/views", headers=headers, json=token.json()).status_code == 200


def _past_views(corpus_rows, aid, *, days_ago, views):
    when = datetime.utcnow() - timedelta(days=days_ago)
    corpus_rows.insert("artifact_view_days", artifact_id=aid, day=when.date().isoformat(), surface="standalone",
                       viewer_hash="", views=views, created_at=when, updated_at=when)


def _visit(corpus_rows, corpus, aid, person, *, visits, days_ago=1):
    corpus_rows.insert("dashboard_visits", artifact_id=aid, user_id=corpus.cast.id(person), visits=visits,
                       last_visited_at=datetime.utcnow() - timedelta(days=days_ago))


@pytest.mark.e2e
def test_only_full_admins_see_the_overview_and_the_viewers_names(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, SALES)
    publish(aid)
    assert share(test_client, corpus, aid, "internal").status_code == 200
    viewers = f"/api/artifacts/{aid}/runtime/viewers"
    assert _overview(test_client, corpus).status_code == 200
    assert test_client.get(viewers, headers=as_(corpus, "admin")).status_code == 200
    for person in NOT_ADMINS:
        assert _overview(test_client, corpus, person).status_code in (401, 403, 404), person
        assert test_client.get(viewers, headers=as_(corpus, person)).status_code in (401, 403, 404), person
    # The owner keeps the counts, without being offered the names.
    counts = f"/api/artifacts/{aid}/runtime/analytics"
    assert test_client.get(counts, headers=as_(corpus, "owner")).json()["canSeeViewers"] is False
    assert test_client.get(counts, headers=as_(corpus, "admin")).json()["canSeeViewers"] is True


@pytest.mark.e2e
def test_shared_with_says_who_can_open_each_dashboard(corpus, corpus_rows, test_client):
    before = _page(test_client, corpus)["totals"]
    ids = {}
    for key in (SALES, STOCK, DECK):
        ids[key] = own(corpus_rows, corpus, key)
    publish(ids[SALES])
    publish(ids[STOCK])
    totals = _page(test_client, corpus)["totals"]
    assert totals["published"] - before["published"] == 2
    assert totals["created"] == totals["published"] + totals["drafts"]
    rows = _rows(test_client, corpus)
    assert ids[DECK] not in rows  # a draft is counted, not listed
    assert rows[ids[SALES]]["shared_with"]["kind"] == "none"
    assert rows[ids[SALES]]["owner_email"] == corpus.cast.people["owner"].email

    assert share(test_client, corpus, ids[SALES], "shared", users=["direct_share", "member"]).status_code == 200
    assert share(test_client, corpus, ids[STOCK], "public").status_code == 200
    rows = _rows(test_client, corpus, reach="shared")
    assert rows[ids[SALES]]["shared_with"] == {"kind": "people", "name": None, "users": 2, "groups": 0}
    assert rows[ids[STOCK]]["shared_with"]["kind"] == "public"
    assert ids[SALES] not in _rows(test_client, corpus, reach="public")
    after = _page(test_client, corpus)["totals"]
    assert (after["shared"] - totals["shared"], after["public"] - totals["public"]) == (2, 1)

    # Not shared by name any more: a view grant left behind opens nothing.
    assert share(test_client, corpus, ids[SALES], "internal").status_code == 200
    assert _rows(test_client, corpus)[ids[SALES]]["shared_with"]["kind"] == "organization"
    assert share(test_client, corpus, ids[SALES], "none").status_code == 200
    opens = test_client.get(f"/api/d/{ids[SALES]}", headers=as_(corpus, "direct_share")).status_code == 200
    assert (_rows(test_client, corpus)[ids[SALES]]["shared_with"]["kind"] != "none") is opens


@pytest.mark.e2e
def test_public_links_turned_off_leave_no_dashboard_public(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, SALES)
    publish(aid)
    assert share(test_client, corpus, aid, "public").status_code == 200
    assert test_client.put("/api/organization/settings", headers=as_(corpus, "admin"),
                           json={"config": {"allow_public_sharing": {"value": False}}}).status_code == 200
    page = _page(test_client, corpus)
    assert page["totals"]["public"] == 0
    assert next(i for i in page["items"] if i["id"] == aid)["shared_with"]["kind"] == "organization"


@pytest.mark.e2e
def test_a_shared_folder_shares_the_dashboards_in_it(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, SALES)
    publish(aid)
    folder = corpus_rows.insert("dashboard_folders", organization_id=corpus.cast.org_id, name="Board pack",
                                owner_id=corpus.cast.id("owner"), inherits_access=True, org_access="none")
    corpus_rows.update("artifacts", aid, folder_id=folder)
    assert _rows(test_client, corpus)[aid]["shared_with"]["kind"] == "none"  # a folder of one's own
    corpus_rows.insert("dashboard_folder_shares", folder_id=folder, user_id=corpus.cast.id("member"), role="view")
    assert test_client.get(f"/api/d/{aid}", headers=as_(corpus, "member")).status_code == 200
    shared = _rows(test_client, corpus, reach="shared")[aid]["shared_with"]
    assert (shared["kind"], shared["name"]) == ("folder", "Board pack")


@pytest.mark.e2e
def test_views_follow_the_period_and_agree_with_the_dashboards_analytics(corpus, corpus_rows, test_client):
    sales, stock = own(corpus_rows, corpus, SALES), own(corpus_rows, corpus, STOCK)
    for aid in (sales, stock):
        publish(aid)
        assert share(test_client, corpus, aid, "public").status_code == 200
    for person in ("member", "direct_share", "anonymous"):
        _view(test_client, corpus, sales, person)
    _past_views(corpus_rows, sales, days_ago=40, views=5)
    _past_views(corpus_rows, stock, days_ago=40, views=20)
    today = datetime.utcnow().date()
    month = {"start_date": (today - timedelta(days=29)).isoformat(), "end_date": today.isoformat()}

    recent, ever = _page(test_client, corpus, **month), _page(test_client, corpus)
    by_id = {i["id"]: i for i in recent["items"]}
    analytics = test_client.get(f"/api/artifacts/{sales}/runtime/analytics?days=30", headers=as_(corpus, "owner")).json()
    assert by_id[sales]["views"] == analytics["views"] == 3
    # Not opened this month: still listed, and still known to have been opened.
    assert by_id[stock]["views"] == 0 and by_id[stock]["last_viewed_at"]
    assert recent["totals"]["views"] == sum(i["views"] for i in recent["items"])
    assert ever["totals"]["views"] - recent["totals"]["views"] == 25
    assert recent["items"][0]["id"] == sales and ever["items"][0]["id"] == stock  # most viewed first


@pytest.mark.e2e
def test_pages_and_search_cover_every_match_once(corpus, corpus_rows, test_client):
    for key in (SALES, STOCK, DECK):
        publish(own(corpus_rows, corpus, key))
    whole = _page(test_client, corpus, sort="title")
    paged = [i["id"] for offset in range(whole["total_items"])
             for i in _page(test_client, corpus, sort="title", limit=1, offset=offset)["items"]]
    assert paged == [i["id"] for i in whole["items"]] and len(set(paged)) == whole["total_items"]
    found = _page(test_client, corpus, search="מלאי")
    assert corpus.ids[STOCK] in {i["id"] for i in found["items"]}
    assert corpus.ids[SALES] not in {i["id"] for i in found["items"]}
    assert found["total_items"] == len(found["items"])
    assert _page(test_client, corpus, search="100%")["items"] == []  # typed text, not a pattern


@pytest.mark.e2e
def test_viewers_are_named_most_visits_first(corpus, corpus_rows, test_client):
    sales, stock = own(corpus_rows, corpus, SALES), own(corpus_rows, corpus, STOCK)
    publish(sales)
    publish(stock)
    _visit(corpus_rows, corpus, sales, "member", visits=2)
    _visit(corpus_rows, corpus, sales, "direct_share", visits=9, days_ago=3)
    _visit(corpus_rows, corpus, stock, "owner", visits=50)
    url = f"/api/artifacts/{sales}/runtime/viewers"
    body = test_client.get(url, headers=as_(corpus, "admin")).json()
    assert body["total_items"] == 2
    assert [(v["email"], v["visits"]) for v in body["items"]] == [
        (corpus.cast.people["direct_share"].email, 9), (corpus.cast.people["member"].email, 2)]
    second = test_client.get(f"{url}?limit=1&offset=1", headers=as_(corpus, "admin")).json()
    assert [v["visits"] for v in second["items"]] == [2] and second["total_items"] == 2


@pytest.mark.e2e
def test_the_agent_filter_narrows_the_totals_and_the_rows_alike(corpus, corpus_rows, test_client):
    sales = own(corpus_rows, corpus, SALES)
    release = publish(sales)
    with corpus_rows.engine.begin() as conn:  # which agent it uses is the test's to say
        conn.exec_driver_sql(f"DELETE FROM artifact_release_data_source_association WHERE artifact_release_id = '{release}'")
        used, other = list(corpus.cast.data_sources.values())[:2]
        conn.exec_driver_sql("INSERT INTO artifact_release_data_source_association (artifact_release_id, data_source_id) "
                             f"VALUES ('{release}', '{used}')")
    for agent, listed in ((used, True), (other, False)):
        page = _page(test_client, corpus, data_source_ids=agent)
        assert (sales in {i["id"] for i in page["items"]}) is listed
        assert page["totals"]["published"] == page["total_items"]


def _bow(corpus, corpus_rows, person="admin", **request):
    """bow.artifacts, asked as chat's generated code asks it."""
    import asyncio

    from app.dependencies import async_session_maker
    from app.models.organization import Organization
    from app.models.user import User
    from app.services.bow_source_service import BowSourceService

    async def go():
        async with async_session_maker() as db:
            return await BowSourceService().query(
                db, await db.get(Organization, corpus.cast.org_id), await db.get(User, corpus.cast.id(person)),
                {"dataset": "artifacts", **request})
    return asyncio.run(go())


@pytest.mark.e2e
def test_chat_reads_the_same_dashboards_as_the_tab(corpus, corpus_rows, test_client):
    sales, stock, deck = (own(corpus_rows, corpus, k) for k in (SALES, STOCK, DECK))
    publish(sales)
    publish(stock)
    assert share(test_client, corpus, stock, "public").status_code == 200
    _past_views(corpus_rows, sales, days_ago=2, views=5)
    _past_views(corpus_rows, sales, days_ago=29, views=3)
    _past_views(corpus_rows, sales, days_ago=30, views=100)  # the day before a 30-day window

    df = _bow(corpus, corpus_rows, columns=["artifact_id", "title", "reach", "views"])
    rows = {r["artifact_id"]: r for r in df.to_dict("records")}
    today = datetime.utcnow().date()
    tab = _rows(test_client, corpus, start_date=(today - timedelta(days=29)).isoformat(), end_date=today.isoformat())
    assert {i: (r["title"], r["reach"], r["views"]) for i, r in rows.items()} == {
        i: (r["title"], r["shared_with"]["kind"], r["views"]) for i, r in tab.items()}
    assert deck not in rows and "draft" in df.attrs["bow_notice"]
    assert rows[sales]["views"] == 8

    by_reach = _bow(corpus, corpus_rows, group_by=["reach"], sort=[{"field": "views"}],
                    metrics=[{"op": "count", "name": "n"}, {"op": "sum", "field": "views", "name": "views"}])
    counted = {r["reach"]: r["n"] for r in by_reach.to_dict("records")}
    assert counted == {kind: sum(r["reach"] == kind for r in rows.values()) for kind in counted}
    assert by_reach["views"].sum() == sum(r["views"] for r in rows.values())
    assert list(by_reach["views"]) == sorted(by_reach["views"], reverse=True)

    nothing = _bow(corpus, corpus_rows, query="no dashboard is called this")
    assert nothing.empty and "0 rows" in nothing.attrs["bow_notice"]
    total = _bow(corpus, corpus_rows, query="no dashboard is called this", metrics=[{"op": "count", "name": "n"}])
    assert total.to_dict("records") == [{"n": 0}]
    with pytest.raises(ValueError, match="Available"):
        _bow(corpus, corpus_rows, columns=["viewer_name"])


@pytest.mark.e2e
def test_chat_shows_dashboards_to_full_admins_only(corpus, corpus_rows, test_client):
    from tests.mocks.bow_mcp_client import BowMCPClient

    publish(own(corpus_rows, corpus, SALES))
    _bow(corpus, corpus_rows)
    # bow_scoped may read runs, so it is this table's own rule that refuses it.
    with pytest.raises(PermissionError, match="admins only"):
        _bow(corpus, corpus_rows, "bow_scoped")
    for person, allowed in (("admin", True), ("bow_scoped", False)):
        headers = as_(corpus, person)
        c = BowMCPClient(test_client, bearer=headers["Authorization"].removeprefix("Bearer "), org_id=corpus.cast.org_id)
        report = c.call("create_report", {"title": "Dashboards"})
        assert report.ok, report.summary()
        found = c.call("get_context", {"report_id": report.payload["report_id"], "patterns": ["bow\\."]})
        assert found.ok, found.summary()
        names = {t["name"] for s in found.payload["data_sources"] if s["id"] == "builtin:bow" for t in s["tables"]}
        assert "bow.runs" in names, person
        assert ("bow.artifacts" in names) is allowed, person


@pytest.mark.e2e
@pytest.mark.parametrize("person,allowed", [("admin", True), ("bow_scoped", False)])
def test_chat_saves_a_table_of_dashboards(
    corpus, corpus_rows, test_client, monkeypatch, create_llm_provider_and_models, person, allowed,
):
    from app.ai.llm import LLM
    from app.ai.llm.types import TextDeltaEvent
    from tests.mocks.bow_mcp_client import BowMCPClient

    sales = own(corpus_rows, corpus, SALES)
    publish(sales)
    # Only the model is scripted; the context, the code's run, the access
    # check and the saved table are the real ones.
    monkeypatch.setenv("OPENAI_API_KEY_TEST", "test-provider-key")
    token = as_(corpus, "admin")["Authorization"].removeprefix("Bearer ")
    create_llm_provider_and_models(user_token=token, org_id=corpus.cast.org_id)
    request = {"dataset": "artifacts", "columns": ["artifact_id", "title", "created_at", "reach", "views", "last_viewed_at"]}
    code = f'def generate_df(ds_clients, excel_files):\n    return ds_clients["bow"].execute_query({request!r})\n'

    async def scripted_llm(self, *args, **kwargs):
        yield TextDeltaEvent(text=code)
    monkeypatch.setattr(LLM, "inference_stream_v2", scripted_llm)

    c = BowMCPClient(test_client, bearer=as_(corpus, person)["Authorization"].removeprefix("Bearer "),
                     org_id=corpus.cast.org_id)
    report = c.call("create_report", {"title": "Dashboards"})
    assert report.ok, report.summary()
    result = c.call("create_data", {"report_id": report.payload["report_id"], "prompt": "Which dashboards are shared?",
                                    "tables": [{"data_source_id": "builtin:bow", "tables": ["bow.artifacts"]}]})
    assert result.ok is allowed, result.summary()
    if allowed:
        assert sales in {row["artifact_id"] for row in result.payload["data_preview"]["rows"]}
