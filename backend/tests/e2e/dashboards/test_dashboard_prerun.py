"""A scheduled per-reader dashboard is prepared for its readers (dashboard_prerun).

Where every reader signs in to the source (Power BI with each reader's
sign-in), no reader sees the owner's rows: each one's charts run as them.
The schedule therefore prepares each recent reader's own charts in the
background, with their own saved sign-in, so the dashboard opens with fresh
numbers -- instead of refreshing the owner's rows, which nobody else sees.

- Who: people who opened it within N days (dashboard_visits), who can still
  open it and have a working sign-in, at most the organization's cap.
- How: background run jobs; a reader who opens it while their chart waits
  joins that job, ahead of the background queue.
- Until when: the window's end cancels charts still waiting.
- The organization can turn it off: the schedule then refreshes as before.

The data source's client is replaced by a stand-in that says who is signed
in (no tenant in tests); the charts' own code runs for real.
"""
import asyncio
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import text

from tests.e2e.dashboards.dashboard_setup import as_, own, publish, share

PER_READER = "user_required/dash"
SHARED = "conv_three_dash/dash_sales"


def _rows(corpus_rows, sql, **params):
    with corpus_rows.engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params).mappings()]


def _published(corpus, corpus_rows, test_client, key=PER_READER):
    aid = own(corpus_rows, corpus, key)
    release = publish(aid)
    assert share(test_client, corpus, aid, "internal").status_code == 200
    assert test_client.put(f"/api/artifacts/{aid}/settings", headers=as_(corpus, "owner"),
                           json={"cron_schedule": "0 7 * * *"}).status_code == 200
    return aid, release


def _visit(corpus_rows, corpus, aid, person, days_ago=1):
    corpus_rows.insert("dashboard_visits", artifact_id=aid, user_id=corpus.cast.id(person),
                       last_visited_at=datetime.utcnow() - timedelta(days=days_ago), visits=3)


@pytest.fixture
def signed_in(monkeypatch):
    """Who has a working saved sign-in to the source; everyone else's
    client fails as a missing sign-in does. Records whose credentials ran."""
    from app.services.data_source_service import DataSourceService

    state = {"people": set(), "ran": []}

    async def construct(self, db, data_source, current_user=None, connection_errors=None, **kwargs):
        uid = str(current_user.id) if current_user is not None else None
        state["ran"].append(uid)
        if uid not in state["people"] and connection_errors is not None:
            connection_errors.append({"data_source_name": data_source.name, "data_source_id": str(data_source.id),
                                      "connection_name": "pbi", "error": Exception("Sign in to Power BI")})
        return {}

    monkeypatch.setattr(DataSourceService, "construct_clients", construct)
    return state


@pytest.fixture
def no_spawn(monkeypatch):
    monkeypatch.setattr("app.core.fire_and_forget.spawn", lambda coro: coro.close())


def _schedule(aid):
    from app.services import dashboard_refresh

    with patch("app.services.dashboard_refresh.claim_scheduled_run", return_value=True):
        asyncio.run(dashboard_refresh.scheduled_refresh(aid))


def _drain():
    from app.services import dashboard_run_jobs

    async def go():
        from app.dependencies import async_session_maker
        from app.services import dashboard_prerun

        ran = await dashboard_run_jobs.runner.drain()
        async with async_session_maker() as db:
            await dashboard_prerun.settle(db)
        return ran

    return asyncio.run(go())


def _settle():
    async def go():
        from app.dependencies import async_session_maker
        from app.services import dashboard_prerun

        async with async_session_maker() as db:
            return await dashboard_prerun.settle(db)

    return asyncio.run(go())


def _jobs(corpus_rows, aid):
    return _rows(corpus_rows, "SELECT * FROM dashboard_run_jobs WHERE artifact_id = :a", a=aid)


def _runs(corpus_rows, aid):
    return _rows(corpus_rows, "SELECT * FROM dashboard_refresh_runs WHERE artifact_id = :a ORDER BY started_at",
                 a=aid)


def _org_config(corpus_rows, corpus, **values):
    import json

    (org,) = _rows(corpus_rows, "SELECT id, config FROM organization_settings WHERE organization_id = :o",
                   o=corpus.cast.org_id)
    config = org["config"]
    config = json.loads(config) if isinstance(config, str) else (config or {})
    config.update({k: {"value": v} for k, v in values.items()})
    corpus_rows.update("organization_settings", org["id"], config=config)


# ── visits ───────────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_opening_a_dashboard_records_the_visit_at_most_once_per_ten_minutes(corpus, corpus_rows, test_client,
                                                                             monkeypatch):
    spawned = []
    monkeypatch.setattr("app.core.fire_and_forget.spawn", lambda coro: spawned.append(coro))
    aid, _ = _published(corpus, corpus_rows, test_client)
    for _ in range(2):
        assert test_client.get(f"/api/d/{aid}", headers=as_(corpus, "member")).status_code == 200
    visits = [c for c in spawned if c.__qualname__ == "record_visit"]
    for other in spawned:
        if other not in visits:
            other.close()
    for coro in visits:
        asyncio.run(coro)
    (row,) = _rows(corpus_rows, "SELECT user_id, visits FROM dashboard_visits WHERE artifact_id = :a", a=aid)
    assert row["user_id"] == corpus.cast.id("member") and row["visits"] == 1

    from app.services.dashboard_prerun import record_visit
    _age_visits(corpus_rows, aid, minutes=11)
    asyncio.run(record_visit(aid, corpus.cast.id("member")))
    (row,) = _rows(corpus_rows, "SELECT visits FROM dashboard_visits WHERE artifact_id = :a", a=aid)
    assert row["visits"] == 2


def _age_visits(corpus_rows, aid, *, minutes):
    with corpus_rows.engine.begin() as conn:
        conn.execute(text("UPDATE dashboard_visits SET last_visited_at = :t WHERE artifact_id = :a"),
                     {"t": datetime.utcnow() - timedelta(minutes=minutes), "a": aid})


# ── the schedule prepares the readers ────────────────────────────────────

@pytest.mark.e2e
def test_the_schedule_prepares_each_recent_readers_own_charts_instead_of_the_owners(
        corpus, corpus_rows, test_client, signed_in, no_spawn):
    aid, release = _published(corpus, corpus_rows, test_client)
    signed_in["people"] |= {corpus.cast.id("member"), corpus.cast.id("has_results"), corpus.cast.id("owner")}
    _visit(corpus_rows, corpus, aid, "member")                     # recent, signed in: prepared
    _visit(corpus_rows, corpus, aid, "no_creds")                   # recent, no sign-in: skipped
    _visit(corpus_rows, corpus, aid, "has_results", days_ago=30)   # too long ago: not asked
    _visit(corpus_rows, corpus, aid, "other_org")                  # cannot open it: skipped
    signed_in["ran"].clear()

    _schedule(aid)

    jobs = _jobs(corpus_rows, aid)
    assert jobs, "the schedule queued no reader's charts"
    assert {j["user_id"] for j in jobs} == {corpus.cast.id("member")}
    assert {j["priority"] for j in jobs} == {"background"} and {j["trigger"] for j in jobs} == {"prerun"}
    assert corpus.cast.id("owner") not in signed_in["ran"], "the owner's rows were refreshed for nobody"
    (run,) = [r for r in _runs(corpus_rows, aid) if r["people_total"] is not None]
    assert run["people_total"] == 1 and run["status"] == "running" and run["window_end_at"] is not None
    assert {j["prerun_id"] for j in jobs} == {run["id"]}

    assert _drain() == len(jobs)
    mine = _rows(corpus_rows, "SELECT status, executed_as FROM step_user_results WHERE user_id = :u",
                 u=corpus.cast.id("member"))
    assert mine and {m["status"] for m in mine} == {"success"} and {m["executed_as"] for m in mine} == {"viewer"}
    (run,) = [r for r in _runs(corpus_rows, aid) if r["people_total"] is not None]
    assert run["status"] == "success" and run["steps_succeeded"] == len(jobs)

    audit = _rows(corpus_rows, "SELECT details FROM audit_logs WHERE action = 'dashboard.prerun' "
                               "AND resource_id = :a", a=aid)
    assert audit


@pytest.mark.e2e
def test_the_owner_who_opened_it_lately_still_gets_their_own_rows_refreshed(corpus, corpus_rows, test_client,
                                                                          signed_in, no_spawn):
    aid, _ = _published(corpus, corpus_rows, test_client)
    signed_in["people"] |= {corpus.cast.id("owner")}
    _visit(corpus_rows, corpus, aid, "owner")
    signed_in["ran"].clear()
    _schedule(aid)
    assert corpus.cast.id("owner") in signed_in["ran"]
    assert not _jobs(corpus_rows, aid)  # the owner's rows are the release's: refreshed, not pre-run
    assert [r["status"] for r in _runs(corpus_rows, aid)] == ["success"]


@pytest.mark.e2e
@pytest.mark.parametrize("change_after_queue", [False, True])
def test_reader_filters_survive_the_owner_refresh_before_the_queued_charts_run(
        corpus, corpus_rows, test_client, signed_in, no_spawn, change_after_queue):
    aid, release = _published(corpus, corpus_rows, test_client)
    (copy,) = _rows(corpus_rows, "SELECT id, default_step_id FROM queries WHERE artifact_release_id = :r", r=release)
    # The corpus's delegated chart has no parameters. Give its release copy a
    # filter that makes default and filtered results observably different.
    corpus_rows.update("queries", copy["id"], parameters=[{"name": "region", "type": "string", "default": "all"}])
    corpus_rows.update("steps", copy["default_step_id"], code='''
def generate_df(ds_clients, excel_files, params):
    import pandas as pd
    return pd.DataFrame([{"region": params["region"]}])
''')
    readers = {"member": "west", "has_results": "east"}
    for person in (*readers, "owner"):
        signed_in["people"].add(corpus.cast.id(person))
        _visit(corpus_rows, corpus, aid, person)
    path = f"/api/d/{aid}/queries/{copy['id']}"
    for person, region in readers.items():
        response = test_client.post(f"{path}/run", headers=as_(corpus, person), json={"params": {"region": region}})
        assert response.status_code == 200 and response.json()["status"] == "success", response.text
    # Expire the results without clearing the viewers' last filter choices.
    with corpus_rows.engine.begin() as conn:
        conn.execute(text("UPDATE step_user_results SET last_run_at = :old WHERE step_id = :step"),
                     {"old": datetime.utcnow() - timedelta(hours=2), "step": copy["default_step_id"]})

    _schedule(aid)  # The owner finishes; the manually drained reader jobs have yet to start.
    planned = {job["user_id"]: job["params_fingerprint"] for job in _jobs(corpus_rows, aid)}
    if change_after_queue:
        readers["member"] = "north"
        newest = test_client.post(f"{path}/run", headers=as_(corpus, "member"), json={"params": {"region": "north"}})
        assert newest.status_code == 200 and newest.json()["status"] == "success", newest.text
    assert _drain() == len(readers)

    for person, region in readers.items():
        response = test_client.get(f"{path}/step", headers=as_(corpus, person))
        assert response.status_code == 200, response.text
        assert response.json()["data"]["rows"] == [{"region": region}]
        assert response.json()["applied_params"] == {"region": region}
        exact = test_client.post(f"/api/d/{aid}/queries_with_steps", headers=as_(corpus, person),
                                 json={"fingerprints": {copy["id"]: planned[corpus.cast.id(person)]}})
        originally_queued = "west" if person == "member" else "east"
        assert exact.status_code == 200, exact.text
        assert exact.json()[0]["default_step"]["data"]["rows"] == [{"region": originally_queued}]
        opened = test_client.post(f"/api/d/{aid}/runs", headers=as_(corpus, person),
                                  json={"trigger": "open", "params": {"region": region}})
        assert opened.status_code == 200 and opened.json()["jobs"] == [], opened.text


@pytest.mark.e2e
def test_unfiltered_charts_keep_the_shared_snapshot_when_reading_job_results(
        corpus, corpus_rows, test_client, signed_in, no_spawn):
    aid, _ = _published(corpus, corpus_rows, test_client, key=SHARED)
    headers = as_(corpus, "member")
    path = f"/api/d/{aid}/queries_with_steps"
    ordinary = test_client.get(path, headers=headers)
    assert ordinary.status_code == 200, ordinary.text
    served = [query for query in ordinary.json() if query["default_step"]["data"].get("rows")]
    assert served
    exact = test_client.post(path, headers=headers, json={"fingerprints": {query["id"]: "" for query in served}})
    assert exact.status_code == 200, exact.text
    assert exact.json() == ordinary.json()


@pytest.mark.e2e
def test_exact_results_name_the_rows_returned_with_server_normalized_filters(
        corpus, corpus_rows, test_client, signed_in, no_spawn):
    aid, release = _published(corpus, corpus_rows, test_client, key=SHARED)
    signed_in["people"].update(corpus.cast.id(person) for person in ("owner", "member"))
    (copy,) = _rows(corpus_rows, "SELECT id, default_step_id FROM queries WHERE artifact_release_id = :r", r=release)
    corpus_rows.update("queries", copy["id"], parameters=[{"name": "threshold", "type": "number", "default": 2}])
    corpus_rows.update("steps", copy["default_step_id"], applied_params={"threshold": 2}, code="""
def generate_df(ds_clients, excel_files, params):
    import pandas as pd
    return pd.DataFrame([{"threshold": params["threshold"]}])
""")
    viewer = as_(corpus, "member")
    step_path = f"/api/d/{aid}/queries/{copy['id']}"
    result = test_client.post(f"{step_path}/run", headers=viewer, json={"params": {"threshold": "5"}})
    assert result.status_code == 200 and result.json()["status"] == "success", result.text
    fingerprint = result.json()["params_fingerprint"]
    assert result.json()["applied_params"] == {"threshold": 5}
    before = test_client.get(f"{step_path}/step", headers=viewer).json()
    assert before["viewer_result"]["params_fingerprint"] == fingerprint
    assert before["viewer_result"]["selected"] is True

    refresh = test_client.post(f"/api/artifacts/{aid}/refresh", headers=as_(corpus, "owner"))
    assert refresh.status_code == 200 and refresh.json()["status"] == "success", refresh.text
    shared = test_client.get(f"{step_path}/step", headers=viewer).json()
    assert shared["data"]["rows"] == [{"threshold": 2}]
    assert "params_fingerprint" not in shared["viewer_result"]

    opened = test_client.post(f"/api/d/{aid}/runs", headers=viewer, json={})
    assert opened.status_code == 200, opened.text
    assert [job["params_fingerprint"] for job in opened.json()["jobs"]] == [fingerprint]
    assert _drain() == 1
    exact = test_client.post(f"/api/d/{aid}/queries_with_steps", headers=viewer,
                             json={"fingerprints": {copy["id"]: fingerprint}})
    assert exact.status_code == 200, exact.text
    step = exact.json()[0]["default_step"]
    assert step["viewer_result"]["params_fingerprint"] == fingerprint
    assert step["data"]["rows"] == [{"threshold": 5}]


@pytest.mark.e2e
@pytest.mark.parametrize("published_account", [None, "published"])
def test_a_wait_for_input_keeps_published_inputs_and_does_not_repeat(
        corpus, corpus_rows, test_client, signed_in, no_spawn, published_account):
    aid, release = _published(corpus, corpus_rows, test_client)
    signed_in["people"].add(corpus.cast.id("member"))
    (copy,) = _rows(corpus_rows, "SELECT id, default_step_id FROM queries WHERE artifact_release_id = :r", r=release)
    # A draft is not needed to exercise the queue's handling of a copied required input.
    parameters = [{"name": "region", "type": "string"}, {"name": "account", "type": "string", "required": True}]
    corpus_rows.update("queries", copy["id"], parameters=parameters)
    corpus_rows.update("steps", copy["default_step_id"], applied_params={"region": "west", "account": published_account},
                       code="""
def generate_df(ds_clients, excel_files, params):
    import pandas as pd
    return pd.DataFrame([params])
""")
    headers = as_(corpus, "member")
    path = f"/api/d/{aid}"
    wait = test_client.post(f"{path}/runs", headers=headers, json={
        "trigger": "open", "params": {"account": None},
    })
    assert wait.status_code == 200 and len(wait.json()["jobs"]) == 1, wait.text
    assert _drain() == 1
    step_path = f"{path}/queries/{copy['id']}/step"
    assert test_client.get(step_path, headers=headers).json()["viewer_result"]["needs_input"] == ["account"]

    if published_account is None:
        repeated = test_client.post(f"{path}/runs", headers=headers, json={
            "trigger": "open", "params": {"account": None},
        })
        assert repeated.status_code == 200 and repeated.json()["jobs"] == [], repeated.text
    opened = test_client.post(f"{path}/runs", headers=headers, json={"trigger": "open"})
    assert opened.status_code == 200, opened.text
    if published_account is None:
        assert opened.json()["jobs"] == [], opened.text
    else:
        assert len(opened.json()["jobs"]) == 1, opened.text
        assert _drain() == 1
        assert test_client.get(step_path, headers=headers).json()["data"]["rows"] == [
            {"region": "west", "account": published_account},
        ]


@pytest.mark.e2e
def test_nobody_opened_it_lately_the_schedule_says_so_and_runs_nothing(corpus, corpus_rows, test_client,
                                                                      signed_in, no_spawn):
    aid, _ = _published(corpus, corpus_rows, test_client)
    signed_in["ran"].clear()
    _schedule(aid)
    assert signed_in["ran"] == [] and not _jobs(corpus_rows, aid)
    (run,) = _runs(corpus_rows, aid)
    assert run["status"] == "skipped" and run["skip_reason"] == "no_recent_readers"


@pytest.mark.e2e
def test_a_reader_who_opens_while_their_chart_waits_joins_it_ahead_of_the_queue(
        corpus, corpus_rows, test_client, signed_in, no_spawn, monkeypatch):
    monkeypatch.delenv("BOW_RUN_JOBS_INLINE", raising=False)
    aid, _ = _published(corpus, corpus_rows, test_client)
    signed_in["people"] |= {corpus.cast.id("member")}
    _visit(corpus_rows, corpus, aid, "member")
    _schedule(aid)
    before = {j["id"] for j in _jobs(corpus_rows, aid)}
    assert before

    opened = test_client.post(f"/api/d/{aid}/runs", headers=as_(corpus, "member"),
                              json={"tab_id": "tab-1", "trigger": "open"})
    assert opened.status_code == 200, opened.text
    assert {j["id"] for j in opened.json()["jobs"]} == before  # the same work: joined, not run twice
    assert {j["priority"] for j in _jobs(corpus_rows, aid)} == {"interactive"}


@pytest.mark.e2e
def test_charts_still_waiting_when_the_window_ends_are_cancelled(corpus, corpus_rows, test_client, signed_in,
                                                                 no_spawn):
    aid, _ = _published(corpus, corpus_rows, test_client)
    signed_in["people"] |= {corpus.cast.id("member")}
    _visit(corpus_rows, corpus, aid, "member")
    _schedule(aid)
    (run,) = [r for r in _runs(corpus_rows, aid) if r["people_total"] is not None]
    corpus_rows.update("dashboard_refresh_runs", run["id"], window_end_at=datetime.utcnow() - timedelta(minutes=1))

    counts = _settle()

    assert counts["window_ended"] == len(_jobs(corpus_rows, aid)) > 0
    assert {(j["status"], j["cancel_reason"]) for j in _jobs(corpus_rows, aid)} == {("cancelled", "window_ended")}
    (run,) = [r for r in _runs(corpus_rows, aid) if r["people_total"] is not None]
    assert run["status"] == "failed" and run["skip_reason"] == "window_ended"


@pytest.mark.e2e
def test_turned_off_for_the_organization_the_schedule_refreshes_the_owners_rows_as_before(
        corpus, corpus_rows, test_client, signed_in, no_spawn):
    aid, _ = _published(corpus, corpus_rows, test_client)
    signed_in["people"] |= {corpus.cast.id("member"), corpus.cast.id("owner")}
    _visit(corpus_rows, corpus, aid, "member")
    _org_config(corpus_rows, corpus, dashboard_prerun_with_user_signins=False)
    signed_in["ran"].clear()
    _schedule(aid)
    assert not _jobs(corpus_rows, aid)
    assert corpus.cast.id("owner") in signed_in["ran"]


@pytest.mark.e2e
def test_a_shared_dashboard_is_refreshed_as_the_owner_not_prepared_per_reader(corpus, corpus_rows, test_client,
                                                                             no_spawn):
    aid, _ = _published(corpus, corpus_rows, test_client, SHARED)
    _visit(corpus_rows, corpus, aid, "member")
    _schedule(aid)
    assert not _jobs(corpus_rows, aid)
    assert [r["status"] for r in _runs(corpus_rows, aid)] == ["success"]


@pytest.mark.e2e
def test_at_most_the_organizations_number_of_readers_are_prepared(corpus, corpus_rows, test_client, signed_in,
                                                                   no_spawn):
    aid, _ = _published(corpus, corpus_rows, test_client)
    people = ["member", "has_results", "no_creds"]
    signed_in["people"] |= {corpus.cast.id(p) for p in people}
    for n, person in enumerate(people):
        _visit(corpus_rows, corpus, aid, person, days_ago=n + 1)  # member is the most recent
    _org_config(corpus_rows, corpus, dashboard_prerun_max_people=2)
    _schedule(aid)
    assert {j["user_id"] for j in _jobs(corpus_rows, aid)} == {corpus.cast.id("member"),
                                                               corpus.cast.id("has_results")}


# ── the settings dialog ──────────────────────────────────────────────────

@pytest.mark.e2e
def test_the_estimate_counts_recent_readers_and_their_charts(corpus, corpus_rows, test_client):
    aid, _ = _published(corpus, corpus_rows, test_client)
    _visit(corpus_rows, corpus, aid, "member")
    _visit(corpus_rows, corpus, aid, "has_results", days_ago=20)
    path = f"/api/artifacts/{aid}/prerun-estimate"
    est = test_client.get(path, headers=as_(corpus, "owner")).json()
    assert est["per_reader"] is True and est["people"] == 1 and est["charts_each"] >= 1
    assert test_client.get(path + "?visited_within_days=30", headers=as_(corpus, "owner")).json()["people"] == 2
    assert test_client.get(path, headers=as_(corpus, "member")).status_code in (403, 404)

    shared, _ = _published(corpus, corpus_rows, test_client, SHARED)
    assert test_client.get(f"/api/artifacts/{shared}/prerun-estimate",
                           headers=as_(corpus, "owner")).json()["per_reader"] is False


# ── a chart that fails ───────────────────────────────────────────────────

BROKEN = "def generate_df(ds_clients, excel_files):\n    raise ValueError('השאילתה נשברה')\n"


@pytest.mark.e2e
def test_a_chart_that_fails_is_tried_once_more_and_then_counted_as_failed(corpus, corpus_rows, test_client,
                                                                           signed_in, no_spawn):
    """Nobody waits on a pre-run, so a failure (on Power BI: a dropped
    connection, "Connection reset by peer") gets a second try before the
    run is counted -- and a chart whose query failed is not counted as
    refreshed even though its job ended without an exception."""
    aid, release = _published(corpus, corpus_rows, test_client)
    (copy,) = _rows(corpus_rows, "SELECT s.id AS step FROM queries q JOIN steps s ON s.id = q.default_step_id "
                                 "WHERE q.artifact_release_id = :r", r=release)
    corpus_rows.update("steps", copy["step"], code=BROKEN)
    signed_in["people"] |= {corpus.cast.id("member")}
    _visit(corpus_rows, corpus, aid, "member")
    _schedule(aid)

    _drain()  # runs, fails; the settle queues it once more
    tries = _jobs(corpus_rows, aid)
    assert len(tries) == 2 and {j["result_status"] for j in tries if j["status"] != "queued"} == {"error"}
    _drain()  # fails again: counted, not tried a third time
    assert len(_jobs(corpus_rows, aid)) == 2
    (run,) = [r for r in _runs(corpus_rows, aid) if r["people_total"] is not None]
    assert run["status"] == "failed" and run["steps_total"] == 1 and run["steps_succeeded"] == 0
