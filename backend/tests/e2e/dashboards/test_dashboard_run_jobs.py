"""Per-tile chart runs: a reader's charts as durable jobs (dashboard_run_jobs).

`POST /api/d/{id}/runs` queues one job per chart the reader has no fresh
result for and returns at once; the page follows the jobs (snapshot, stream).
A second request for the same work joins the open job (single flight).
Results still land in the reader's own rows; a refresh by the owner marks
readers' results stale instead of deleting them, so readers keep seeing their
old values until their new run ends. Stop cancels the reader's open jobs, and
a cancelled job never writes a result. History lists the jobs with the
queries they ran: the dashboard's editors see everyone's, others their own.

Tests run the jobs inline (BOW_RUN_JOBS_INLINE): the same rows, guards and
history as the runner, without a background loop.
"""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

from tests.e2e.dashboards.dashboard_setup import as_, own, publish, share

STALE = {"rows": [{"חודש": "ישן", "הכנסות": 0}], "columns": [{"field": "חודש"}, {"field": "הכנסות"}]}


def _rows(corpus_rows, sql, **params):
    with corpus_rows.engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params).mappings()]


def _published(corpus, corpus_rows, test_client, key="conv_three_dash/dash_sales", visibility="internal"):
    aid = own(corpus_rows, corpus, key)
    release = publish(aid)
    assert share(test_client, corpus, aid, visibility).status_code == 200
    copies = _rows(corpus_rows, "SELECT q.id, q.title, s.id AS step FROM queries q JOIN steps s "
                                "ON s.id = q.default_step_id WHERE q.artifact_release_id = :r", r=release)
    return aid, release, copies


def _months(body) -> set:
    return {r.get("חודש") for r in (body.get("data") or {}).get("rows", [])}


@pytest.fixture
def inline(monkeypatch):
    monkeypatch.setenv("BOW_RUN_JOBS_INLINE", "1")


@pytest.fixture
def queued_only(monkeypatch):
    """Jobs stay queued: no runner, no inline run."""
    monkeypatch.delenv("BOW_RUN_JOBS_INLINE", raising=False)


@pytest.mark.e2e
def test_a_reader_queues_their_charts_and_gets_their_own_rows(corpus, corpus_rows, test_client, inline,
                                                              monkeypatch):
    from app.services import dashboard_run_jobs

    aid, release, (copy,) = _published(corpus, corpus_rows, test_client)
    corpus_rows.update("steps", copy["step"], data=STALE)  # tell the snapshot from a fresh run
    member = as_(corpus, "member")
    resp = test_client.post(f"/api/d/{aid}/runs", json={"tab_id": "tab-a", "trigger": "open"}, headers=member)
    assert resp.status_code == 200, resp.text
    (job,) = resp.json()["jobs"]
    assert job["step_id"] == copy["step"] and job["status"] == "succeeded" and job["executed_as"] == "viewer"
    assert job["user_id"] == corpus.cast.id("member")

    step_path = f"/api/d/{aid}/queries/{copy['id']}/step"
    assert _months(test_client.get(step_path, headers=member).json()) == {"ינואר", "פברואר"}
    assert _months(test_client.get(step_path, headers=as_(corpus, "owner")).json()) == {"ישן"}

    # Opening again: the chart has a fresh result of theirs, nothing to run.
    again = test_client.post(f"/api/d/{aid}/runs", json={"tab_id": "tab-b"}, headers=member).json()
    assert again["jobs"] == []
    # Refresh right after a run is the cooldown: nothing runs, the page is told when it may.
    cooled = test_client.post(f"/api/d/{aid}/runs", json={"tab_id": "tab-b", "trigger": "refresh"},
                              headers=member).json()
    assert cooled["jobs"] == [] and [s["reason"] for s in cooled["skipped"]] == ["cooldown"]
    assert cooled["skipped"][0]["retry_after"] > 0
    # Past the cooldown, Refresh runs it again.
    monkeypatch.setattr(dashboard_run_jobs, "DEFAULT_REFRESH_COOLDOWN_SECONDS", 0)
    refreshed = test_client.post(f"/api/d/{aid}/runs", json={"tab_id": "tab-b", "trigger": "refresh"},
                                 headers=member).json()
    assert [j["status"] for j in refreshed["jobs"]] == ["succeeded"]

    snap = test_client.get(f"/api/d/{aid}/runs?tab_id=tab-a", headers=member)
    assert snap.status_code == 200 and snap.json()["scope_id"] == release
    assert {j["status"] for j in snap.json()["jobs"]} == {"succeeded"}


@pytest.mark.e2e
def test_the_same_work_is_one_job(corpus, corpus_rows, test_client, queued_only):
    aid, _, (copy,) = _published(corpus, corpus_rows, test_client)
    member = as_(corpus, "member")
    first = test_client.post(f"/api/d/{aid}/runs", json={"tab_id": "t1"}, headers=member).json()["jobs"]
    second = test_client.post(f"/api/d/{aid}/runs", json={"tab_id": "t2"}, headers=member).json()["jobs"]
    assert len(first) == 1 and [j["id"] for j in second] == [first[0]["id"]]
    assert first[0]["status"] == "queued"
    open_jobs = _rows(corpus_rows, "SELECT id FROM dashboard_run_jobs WHERE step_id = :s AND status IN "
                                   "('queued', 'running')", s=copy["step"])
    assert len(open_jobs) == 1
    watchers = _rows(corpus_rows, "SELECT tab_id FROM dashboard_run_job_watchers WHERE job_id = :j",
                     j=first[0]["id"])
    assert {w["tab_id"] for w in watchers} == {"t1", "t2"}
    # Another reader's work is their own job.
    other = test_client.post(f"/api/d/{aid}/runs", json={"tab_id": "t3"}, headers=as_(corpus, "admin")).json()
    assert other["jobs"][0]["id"] != first[0]["id"]


@pytest.mark.e2e
def test_only_organization_members_can_submit_custom_filters_to_the_queue(
        corpus, corpus_rows, test_client, queued_only):
    aid, _, (copy,) = _published(corpus, corpus_rows, test_client, visibility="public")
    corpus_rows.update("queries", copy["id"], parameters=[{"name": "region", "type": "string", "default": "all"}])
    path = f"/api/d/{aid}/runs"
    body = {"trigger": "open", "params": {"region": "east"}}
    refused = test_client.post(path, json=body, headers=as_(corpus, "other_org"))
    assert refused.status_code == 403, refused.text
    assert refused.json()["error_code"] == "access.denied"
    assert _rows(corpus_rows, "SELECT id FROM dashboard_run_jobs WHERE artifact_id = :a", a=aid) == []
    accepted = test_client.post(path, json=body, headers=as_(corpus, "member"))
    assert accepted.status_code == 200 and len(accepted.json()["jobs"]) == 1, accepted.text
    default = test_client.post(path, json={"trigger": "open"}, headers=as_(corpus, "other_org"))
    assert default.status_code == 200 and len(default.json()["jobs"]) == 1, default.text


@pytest.mark.e2e
def test_open_uses_the_freshness_floor_of_a_legacy_default_step(corpus, corpus_rows, test_client, queued_only):
    aid, _, (copy,) = _published(corpus, corpus_rows, test_client)
    now = datetime.utcnow()
    # A legacy query can reference its default step without the reverse link.
    corpus_rows.update("steps", copy["step"], query_id=None, updated_at=now)
    corpus_rows.insert("step_user_results", step_id=copy["step"], user_id=corpus.cast.id("member"),
                       organization_id=corpus.cast.org_id, last_run_at=now - timedelta(minutes=5), data=STALE)
    opened = test_client.post(f"/api/d/{aid}/runs", json={}, headers=as_(corpus, "member"))
    assert opened.status_code == 200, opened.text
    assert [job["step_id"] for job in opened.json()["jobs"]] == [copy["step"]]


@pytest.mark.e2e
def test_stop_cancels_and_a_cancelled_job_writes_nothing(corpus, corpus_rows, test_client, queued_only):
    aid, _, (copy,) = _published(corpus, corpus_rows, test_client)
    member = as_(corpus, "member")
    (job,) = test_client.post(f"/api/d/{aid}/runs", json={"tab_id": "t1"}, headers=member).json()["jobs"]
    resp = test_client.post(f"/api/d/{aid}/runs/stop", headers=member)
    assert resp.status_code == 200, resp.text
    (row,) = _rows(corpus_rows, "SELECT status, cancel_reason, cancelled_by_user_id FROM dashboard_run_jobs "
                                "WHERE id = :j", j=job["id"])
    assert row == {"status": "cancelled", "cancel_reason": "viewer_stop",
                   "cancelled_by_user_id": corpus.cast.id("member")}
    assert not _rows(corpus_rows, "SELECT id FROM step_user_results WHERE step_id = :s", s=copy["step"])
    # A new request after Stop is new work.
    again = test_client.post(f"/api/d/{aid}/runs", json={"tab_id": "t1"}, headers=member).json()["jobs"]
    assert again[0]["id"] != job["id"] and again[0]["status"] == "queued"


@pytest.fixture
def no_spawn(monkeypatch):
    monkeypatch.setattr("app.core.fire_and_forget.spawn", lambda coro: coro.close())


@pytest.mark.e2e
def test_a_refresh_keeps_readers_old_values_where_the_shared_rows_are_not_theirs(
        corpus, corpus_rows, test_client, monkeypatch, no_spawn):
    """A connection each reader signs in to (Power BI with per-user sign-in):
    the shared rows are never shown to readers, so before this change the
    owner's refresh left them an empty chart until their own run ended. Now
    their result is kept, marked stale, and served flagged stale; it is no
    longer fresh, so their next open runs it again."""
    from app.services.data_source_service import DataSourceService

    async def no_clients(self, db, data_source, current_user=None, **kwargs):
        return {}

    monkeypatch.setattr(DataSourceService, "construct_clients", no_clients)
    aid = own(corpus_rows, corpus, "user_required/dash")
    release = publish(aid)
    assert share(test_client, corpus, aid, "internal").status_code == 200
    (copy,) = _rows(corpus_rows, "SELECT q.id, s.id AS step FROM queries q JOIN steps s ON s.id = q.default_step_id "
                                 "WHERE q.artifact_release_id = :r", r=release)
    member = corpus.cast.id("member")
    corpus_rows.insert("step_user_results", step_id=copy["step"], user_id=member,
                       organization_id=corpus.cast.org_id, status="success", data=STALE, executed_as="viewer",
                       params_fingerprint="", last_run_at=datetime.utcnow() - timedelta(minutes=1))
    step_path = f"/api/d/{aid}/queries/{copy['id']}/step"
    before = test_client.get(step_path, headers=as_(corpus, "member")).json()
    assert _months(before) == {"ישן"} and not before["viewer_result"].get("stale")

    assert test_client.post(f"/api/artifacts/{aid}/refresh", headers=as_(corpus, "owner")).json()["status"] == \
        "success"
    after = test_client.get(step_path, headers=as_(corpus, "member")).json()
    assert _months(after) == {"ישן"} and after["viewer_result"]["stale"] is True

    opened = test_client.post(f"/api/d/{aid}/runs", json={}, headers=as_(corpus, "member"))
    assert opened.status_code == 200, opened.text
    assert [job["step_id"] for job in opened.json()["jobs"]] == [copy["step"]]


@pytest.mark.e2e
def test_a_refresh_serves_the_new_shared_rows_where_readers_may_see_them(corpus, corpus_rows, test_client, inline,
                                                                        no_spawn):
    aid, release, (copy,) = _published(corpus, corpus_rows, test_client)
    member = as_(corpus, "member")
    assert test_client.post(f"/api/d/{aid}/runs", json={"tab_id": "t"}, headers=member).status_code == 200
    (mine,) = _rows(corpus_rows, "SELECT id FROM step_user_results WHERE step_id = :s", s=copy["step"])
    corpus_rows.update("step_user_results", mine["id"], data=STALE)
    assert test_client.post(f"/api/artifacts/{aid}/refresh", headers=as_(corpus, "owner")).json()["status"] == \
        "success"
    body = test_client.get(f"/api/d/{aid}/queries/{copy['id']}/step", headers=member).json()
    assert _months(body) == {"ינואר", "פברואר"}  # the refreshed shared rows, not the reader's old ones
    rerun = test_client.post(f"/api/d/{aid}/runs", json={"tab_id": "t"}, headers=member).json()["jobs"]
    assert [j["status"] for j in rerun] == ["succeeded"]


@pytest.mark.e2e
def test_who_may_queue(corpus, corpus_rows, test_client, queued_only):
    aid, _, _ = _published(corpus, corpus_rows, test_client, visibility="shared")
    assert share(test_client, corpus, aid, "shared", users=["direct_share"]).status_code == 200
    path = f"/api/d/{aid}/runs"
    assert test_client.post(path, json={}, headers=as_(corpus, "anonymous")).status_code == 401
    assert test_client.post(path, json={}, headers=as_(corpus, "member")).status_code == 403
    assert test_client.post(path, json={}, headers=as_(corpus, "direct_share")).status_code == 200
    assert test_client.post(path, json={}, headers=as_(corpus, "owner")).status_code == 400
    assert test_client.post(path, json={"trigger": "nope"}, headers=as_(corpus, "direct_share")).status_code == 400
    assert test_client.get(path, headers=as_(corpus, "member")).status_code == 403
    assert test_client.post(f"{path}/stop", headers=as_(corpus, "member")).status_code == 403


@pytest.mark.e2e
def test_history_lists_jobs_with_their_queries(corpus, corpus_rows, test_client, inline):
    aid, _, (copy,) = _published(corpus, corpus_rows, test_client)
    for who in ("member", "admin"):
        assert test_client.post(f"/api/d/{aid}/runs", json={"tab_id": who}, headers=as_(corpus, who)).status_code == 200
    owner_view = test_client.get(f"/api/d/{aid}/runs/history", headers=as_(corpus, "owner"))
    assert owner_view.status_code == 200, owner_view.text
    body = owner_view.json()
    assert body["everyone"] is True
    assert {i["user_id"] for i in body["items"]} == {corpus.cast.id("member"), corpus.cast.id("admin")}
    item = body["items"][0]
    assert item["status"] == "succeeded" and item["step_id"] == copy["step"]
    assert item["duration_ms"] is not None and isinstance(item["queries"], list)

    mine = test_client.get(f"/api/d/{aid}/runs/history", headers=as_(corpus, "member")).json()
    assert mine["everyone"] is False
    assert {i["user_id"] for i in mine["items"]} == {corpus.cast.id("member")}


@pytest.mark.e2e
def test_too_many_open_jobs_is_429(corpus, corpus_rows, test_client, queued_only, monkeypatch):
    from app.services import dashboard_run_jobs

    monkeypatch.setattr(dashboard_run_jobs, "DEFAULT_MAX_OPEN_JOBS_PER_USER", 0)
    aid, _, _ = _published(corpus, corpus_rows, test_client)
    resp = test_client.post(f"/api/d/{aid}/runs", json={"tab_id": "t"}, headers=as_(corpus, "member"))
    assert resp.status_code == 429, resp.text
    assert resp.headers.get("Retry-After")


# ── "refresh when opened" on a dashboard each reader runs as themselves ──

def _reader_result(corpus_rows, corpus, step, minutes_ago, who="member"):
    now = datetime.utcnow()
    corpus_rows.update("steps", step, updated_at=now - timedelta(hours=1))
    corpus_rows.insert("step_user_results", step_id=step, user_id=corpus.cast.id(who),
                       organization_id=corpus.cast.org_id, status="success",
                       last_run_at=now - timedelta(minutes=minutes_ago), data=STALE)


@pytest.mark.e2e
@pytest.mark.parametrize("minutes_ago, refresh_on_view, runs", [
    (10, True, True),    # older than the interval: opening refreshes it
    (2, True, False),    # within the interval: still fresh
    (10, False, False),  # "refresh when opened" off: their result stays until they Run
])
def test_opening_a_per_reader_dashboard_refreshes_results_older_than_the_interval(
        corpus, corpus_rows, test_client, queued_only, minutes_ago, refresh_on_view, runs):
    aid, _, copies = _published(corpus, corpus_rows, test_client, key="user_required/dash")
    corpus_rows.update("artifacts", aid, refresh_on_view=refresh_on_view)
    for copy in copies:
        _reader_result(corpus_rows, corpus, copy["step"], minutes_ago)
    opened = test_client.post(f"/api/d/{aid}/runs", json={"trigger": "open"}, headers=as_(corpus, "member"))
    assert opened.status_code == 200, opened.text
    queued = {job["step_id"] for job in opened.json()["jobs"]}
    assert queued == ({c["step"] for c in copies} if runs else set())
    # The owner's refresh never runs for them: their own open is the refresh.
    skipped = test_client.post(f"/api/d/{aid}/refresh", headers=as_(corpus, "member")).json()
    assert skipped["skipped"] is True and skipped["reason"] == "viewer"


@pytest.mark.e2e
def test_opening_a_shared_dashboard_does_not_rerun_a_readers_own_result(corpus, corpus_rows, test_client,
                                                                        queued_only):
    """Over a shared connection the owner's refresh is the refresh: an open
    never re-runs a reader's own copy just because it is old."""
    aid, _, copies = _published(corpus, corpus_rows, test_client)
    for copy in copies:
        _reader_result(corpus_rows, corpus, copy["step"], 10)
    opened = test_client.post(f"/api/d/{aid}/runs", json={"trigger": "open"}, headers=as_(corpus, "member"))
    assert opened.status_code == 200 and opened.json()["jobs"] == [], opened.text
