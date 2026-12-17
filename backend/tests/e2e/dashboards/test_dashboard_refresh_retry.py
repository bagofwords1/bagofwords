"""A published dashboard's failed refresh: retried, retried on demand, and
visible (refretry01).

- A scheduled refresh that fails for a reason that may pass (the source
  could not be reached, timed out, was busy) is tried again after a wait
  that doubles, up to the dashboard's `refresh_retries`; the owner and the
  subscribers hear once -- of the try that worked, or when the last one
  failed too. A failure that waiting will not fix (a query the source
  refuses, a refused sign-in) is told at once, as before.
- Any refresh that succeeds ends a waiting retry; turning retries off or
  unscheduling drops it; a restart that lost its job gets it back.
- The owner's Refresh runs one at a time, and in the background on ask.
- How the published refreshes stand (the last success, the last failure, a
  refresh running, a retry waiting) is part of the publish status.
"""
import asyncio
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from tests.e2e.dashboards.dashboard_setup import as_, own, publish, share

STALE = {"rows": [{"חודש": "ישן", "הכנסות": 0}], "columns": [{"field": "חודש"}, {"field": "הכנסות"}]}


def _code(error: str) -> str:
    return f"def generate_df(ds_clients, excel_files):\n    raise RuntimeError({error!r})\n"


# What a driver says when the warehouse is down or slow: passes by waiting.
UNREACHABLE = _code("could not connect to server: Connection refused")
TIMED_OUT = _code("canceling statement due to statement timeout")
# What waiting does not fix.
SYNTAX = _code('syntax error at or near "SELEC"')
SIGN_IN = _code('password authentication failed for user "reporting"')


def _rows(corpus_rows, sql, **params):
    from sqlalchemy import text

    with corpus_rows.engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params).mappings()]


def _months(data) -> set:
    import json

    data = json.loads(data) if isinstance(data, str) else data
    return {r.get("חודש") for r in (data or {}).get("rows", [])}


def _copy(corpus_rows, release):
    (row,) = _rows(corpus_rows, "SELECT s.id AS step, s.code, s.data FROM queries q JOIN steps s "
                                "ON s.id = q.default_step_id WHERE q.artifact_release_id = :r", r=release)
    return row


def _artifact(corpus_rows, aid):
    (row,) = _rows(corpus_rows, "SELECT last_run_at, last_run_status, last_run_error, refresh_retries, "
                                "refresh_retry_delay_minutes, refresh_retry_attempt, refresh_retry_at "
                                "FROM artifacts WHERE id = :a", a=aid)
    return row


def _history(corpus_rows, aid):
    return _rows(corpus_rows, "SELECT trigger, status, attempt, error_source, error FROM dashboard_refresh_runs "
                              "WHERE artifact_id = :a ORDER BY started_at, id", a=aid)


def _scheduled_dashboard(corpus, corpus_rows, test_client, *, code=None, subscribers=None):
    aid = own(corpus_rows, corpus, "conv_three_dash/dash_sales")
    release = publish(aid)
    assert share(test_client, corpus, aid, "internal").status_code == 200
    copy = _copy(corpus_rows, release)
    corpus_rows.update("steps", copy["step"], data=STALE, **({"code": code} if code else {}))
    corpus_rows.update("artifacts", aid, cron_schedule="0 8 * * *",
                       notification_subscribers=subscribers or [{"type": "email", "address": "cfo@corpus.com"}])
    return aid, release, copy


def _fire(aid):
    """The schedule's fire, as APScheduler runs it (the multi-worker claim won)."""
    from app.services import dashboard_refresh

    with patch("app.services.dashboard_refresh.claim_scheduled_run", return_value=True):
        asyncio.run(dashboard_refresh.scheduled_refresh(aid))


def _retry(aid):
    """The waiting retry's job, as APScheduler runs it when due."""
    from app.services import dashboard_refresh_retry

    with patch("app.services.dashboard_refresh_retry.claim_scheduled_run", return_value=True):
        asyncio.run(dashboard_refresh_retry.retry_refresh(aid))


def _waits(corpus_rows, aid, attempt, minutes):
    """Retry `attempt` waits, about `minutes` from now."""
    row = _artifact(corpus_rows, aid)
    assert row["refresh_retry_attempt"] == attempt
    at = row["refresh_retry_at"]
    at = datetime.fromisoformat(at) if isinstance(at, str) else at
    wait = at - datetime.utcnow()
    assert timedelta(minutes=minutes) - timedelta(minutes=1) < wait <= timedelta(minutes=minutes), wait


@pytest.fixture
def spawned(monkeypatch):
    """Background work a refresh starts (the thumbnail, a background run): not run."""
    jobs = []

    def keep(coro):
        jobs.append(coro.__qualname__)
        coro.close()

    monkeypatch.setattr("app.core.fire_and_forget.spawn", keep)
    return jobs


@pytest.fixture
def sent(monkeypatch):
    from app.services import automation_alerts
    from app.services.inbox_service import inbox_service
    from app.services.notification_service import notification_service

    out = {"email": [], "inbox": [], "owner": [], "failure_email": []}

    async def email(**kwargs):
        out["email"].append(kwargs)

    async def failure_email(**kwargs):
        out["failure_email"].append(kwargs)

    async def inbox(db, **kwargs):
        out["inbox"].append(kwargs)

    async def owner(db, **kwargs):
        out["owner"].append(kwargs)

    monkeypatch.setattr(notification_service, "send_scheduled_report_results", email)
    monkeypatch.setattr(inbox_service, "notify_users", inbox)
    monkeypatch.setattr(automation_alerts, "notify_owner_of_failure", owner)
    monkeypatch.setattr(notification_service, "send_automation_failure", failure_email)
    return out


@pytest.fixture
def jobs():
    from app.core.scheduler import scheduler

    yield scheduler
    for job in scheduler.get_jobs():
        if job.id.startswith(("dashboard_", "dashretry_")):
            scheduler.remove_job(job.id)


def _retry_job(jobs, aid):
    from app.services.dashboard_refresh_retry import job_id

    return jobs.get_job(job_id(aid))


# ── retried when it may pass ─────────────────────────────────────────────

@pytest.mark.e2e
@pytest.mark.parametrize("code", [UNREACHABLE, TIMED_OUT])
def test_a_failure_that_may_pass_is_retried_with_a_doubling_wait_and_told_once_the_last_try_fails(
        corpus, corpus_rows, test_client, spawned, sent, jobs, code):
    aid, release, copy = _scheduled_dashboard(corpus, corpus_rows, test_client, code=code)
    corpus_rows.update("artifacts", aid, refresh_retries=2, refresh_retry_delay_minutes=7)

    _fire(aid)
    assert sent["owner"] == [] and sent["failure_email"] == []  # nobody hears while a try is left
    _waits(corpus_rows, aid, 1, 7)
    assert _retry_job(jobs, aid) is not None
    status = test_client.get(f"/api/artifacts/{aid}/publish", headers=as_(corpus, "owner")).json()["last_run"]
    assert status["status"] == "failed" and (status["retry_attempt"], status["retry_max"]) == (1, 2)
    assert status["retry_at"] and status["refreshing"] is False

    _retry(aid)
    assert sent["owner"] == []
    _waits(corpus_rows, aid, 2, 14)  # the wait doubled

    _retry(aid)  # the last try fails too: the chain ends, and now they hear
    row = _artifact(corpus_rows, aid)
    assert (row["refresh_retry_attempt"], row["refresh_retry_at"]) == (0, None)
    assert _retry_job(jobs, aid) is None
    assert len(sent["owner"]) == 1 and [m["recipient_email"] for m in sent["failure_email"]] == ["cfo@corpus.com"]
    assert sent["email"] == []
    runs = _history(corpus_rows, aid)
    assert [(r["trigger"], r["status"], r["attempt"]) for r in runs] == [
        ("schedule", "failed", None), ("retry", "failed", 1), ("retry", "failed", 2)]
    assert all(r["error"] for r in runs)
    # Readers kept the last good rows through every try.
    assert _months(_copy(corpus_rows, release)["data"]) == {"ישן"}
    assert row["last_run_status"] == "failed" and row["last_run_at"] is None


@pytest.mark.e2e
def test_a_retry_that_succeeds_writes_the_rows_ends_the_chain_and_tells_the_subscribers(
        corpus, corpus_rows, test_client, spawned, sent, jobs):
    aid, release, copy = _scheduled_dashboard(corpus, corpus_rows, test_client, code=UNREACHABLE)
    working = _copy(corpus_rows, publish(own(corpus_rows, corpus, "conv_three_dash/dash_sales")))["code"]
    corpus_rows.update("artifacts", aid, published_release_id=release)  # the first release stays live

    _fire(aid)
    _waits(corpus_rows, aid, 1, 5)  # the default wait
    corpus_rows.update("steps", copy["step"], code=working)  # the warehouse is back
    _retry(aid)

    row = _artifact(corpus_rows, aid)
    assert row["last_run_status"] == "success" and row["last_run_at"] is not None
    assert (row["refresh_retry_attempt"], row["refresh_retry_at"]) == (0, None)
    assert _retry_job(jobs, aid) is None
    assert _months(_copy(corpus_rows, release)["data"]) == {"ינואר", "פברואר"}
    assert len(sent["email"]) == 1 and sent["owner"] == [] and sent["failure_email"] == []
    assert [(r["trigger"], r["status"], r["attempt"]) for r in _history(corpus_rows, aid)] == [
        ("schedule", "failed", None), ("retry", "success", 1)]


# ── told at once when waiting will not fix it ────────────────────────────

@pytest.mark.e2e
@pytest.mark.parametrize("code", [SYNTAX, SIGN_IN])
def test_a_failure_waiting_will_not_fix_is_told_at_once_and_not_retried(corpus, corpus_rows, test_client, spawned,
                                                                       sent, jobs, code):
    aid, release, _ = _scheduled_dashboard(corpus, corpus_rows, test_client, code=code)
    _fire(aid)
    row = _artifact(corpus_rows, aid)
    assert (row["refresh_retry_attempt"], row["refresh_retry_at"]) == (0, None)
    assert _retry_job(jobs, aid) is None
    assert len(sent["owner"]) == 1 and len(sent["failure_email"]) == 1


@pytest.mark.e2e
def test_with_retries_off_a_failure_is_told_at_once(corpus, corpus_rows, test_client, spawned, sent, jobs):
    aid, _, _ = _scheduled_dashboard(corpus, corpus_rows, test_client, code=UNREACHABLE)
    put = test_client.put(f"/api/artifacts/{aid}/settings", json={"refresh_retries": 0}, headers=as_(corpus, "owner"))
    assert put.status_code == 200 and put.json()["refresh_retries"] == 0
    _fire(aid)
    assert _artifact(corpus_rows, aid)["refresh_retry_attempt"] == 0
    assert len(sent["owner"]) == 1


# ── what ends a waiting retry ────────────────────────────────────────────

@pytest.mark.e2e
def test_the_owners_refresh_that_succeeds_ends_a_waiting_retry(corpus, corpus_rows, test_client, spawned, sent, jobs):
    aid, release, copy = _scheduled_dashboard(corpus, corpus_rows, test_client, code=UNREACHABLE)
    working = _rows(corpus_rows, "SELECT code FROM steps WHERE id = :s",
                    s=corpus.ids["conv_three_dash/q_sales/step"])[0]["code"]
    _fire(aid)
    assert _retry_job(jobs, aid) is not None

    # Still failing: the owner's Refresh fails too, and the retry still waits.
    failed = test_client.post(f"/api/artifacts/{aid}/refresh", headers=as_(corpus, "owner"))
    assert failed.status_code == 200 and failed.json()["status"] == "failed"
    assert _artifact(corpus_rows, aid)["refresh_retry_attempt"] == 1 and _retry_job(jobs, aid) is not None

    corpus_rows.update("steps", copy["step"], code=working)
    ok = test_client.post(f"/api/artifacts/{aid}/refresh", headers=as_(corpus, "owner"))
    assert ok.status_code == 200 and ok.json()["status"] == "success"
    row = _artifact(corpus_rows, aid)
    assert (row["refresh_retry_attempt"], row["refresh_retry_at"]) == (0, None)
    assert _retry_job(jobs, aid) is None
    assert _rows(corpus_rows, "SELECT cron_schedule FROM artifacts WHERE id = :a", a=aid)[0]["cron_schedule"] == \
        "0 8 * * *"  # the schedule stays


@pytest.mark.e2e
@pytest.mark.parametrize("change", [{"refresh_retries": 0}, {"cron_schedule": ""}])
def test_turning_retries_off_or_unscheduling_drops_a_waiting_retry(corpus, corpus_rows, test_client, spawned, sent,
                                                                  jobs, change):
    aid, _, _ = _scheduled_dashboard(corpus, corpus_rows, test_client, code=UNREACHABLE)
    _fire(aid)
    assert _retry_job(jobs, aid) is not None
    assert test_client.put(f"/api/artifacts/{aid}/settings", json=change,
                           headers=as_(corpus, "owner")).status_code == 200
    row = _artifact(corpus_rows, aid)
    assert (row["refresh_retry_attempt"], row["refresh_retry_at"]) == (0, None)
    assert _retry_job(jobs, aid) is None
    status = test_client.get(f"/api/artifacts/{aid}/publish", headers=as_(corpus, "owner")).json()["last_run"]
    assert status["retry_at"] is None and status["retry_attempt"] is None


@pytest.mark.e2e
def test_the_next_scheduled_run_starts_a_chain_of_its_own(corpus, corpus_rows, test_client, spawned, sent, jobs):
    aid, _, _ = _scheduled_dashboard(corpus, corpus_rows, test_client, code=UNREACHABLE)
    _fire(aid)
    _retry(aid)
    assert _artifact(corpus_rows, aid)["refresh_retry_attempt"] == 2
    _fire(aid)  # the next day's run, still failing
    _waits(corpus_rows, aid, 1, 5)
    assert sent["owner"] == []


@pytest.mark.e2e
def test_a_waiting_retry_whose_job_a_restart_lost_comes_back(corpus, corpus_rows, test_client, spawned, sent, jobs):
    from app.services import dashboard_refresh, dashboard_refresh_retry

    aid, _, _ = _scheduled_dashboard(corpus, corpus_rows, test_client, code=UNREACHABLE)
    _fire(aid)
    asyncio.run(dashboard_refresh.register_all_jobs())  # startup: schedules only, and the retry stays
    assert _retry_job(jobs, aid) is not None
    jobs.remove_job(dashboard_refresh_retry.job_id(aid))
    asyncio.run(dashboard_refresh_retry.restore_missing_jobs())
    assert _retry_job(jobs, aid) is not None


@pytest.mark.e2e
def test_a_retry_of_a_dashboard_unscheduled_meanwhile_does_not_run(corpus, corpus_rows, test_client, spawned, sent,
                                                                   jobs):
    aid, _, _ = _scheduled_dashboard(corpus, corpus_rows, test_client, code=UNREACHABLE)
    _fire(aid)
    before = len(_history(corpus_rows, aid))
    corpus_rows.update("artifacts", aid, cron_schedule=None)  # changed outside the settings
    _retry(aid)
    assert len(_history(corpus_rows, aid)) == before
    assert _artifact(corpus_rows, aid)["refresh_retry_at"] is None


# ── the settings ─────────────────────────────────────────────────────────

@pytest.mark.e2e
def test_retry_settings_default_change_and_are_validated(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, "conv_three_dash/dash_sales")
    path = f"/api/artifacts/{aid}/settings"
    got = test_client.get(path, headers=as_(corpus, "owner")).json()
    assert (got["refresh_retries"], got["refresh_retry_delay_minutes"]) == (3, 5)
    put = test_client.put(path, json={"refresh_retries": 5, "refresh_retry_delay_minutes": 30},
                          headers=as_(corpus, "owner"))
    assert put.status_code == 200
    assert (put.json()["refresh_retries"], put.json()["refresh_retry_delay_minutes"]) == (5, 30)
    for bad in ({"refresh_retries": 6}, {"refresh_retries": -1}, {"refresh_retry_delay_minutes": 0},
                {"refresh_retry_delay_minutes": 1441}):
        assert test_client.put(path, json=bad, headers=as_(corpus, "owner")).status_code == 422, bad
    assert test_client.put(path, json={"refresh_retries": 1}, headers=as_(corpus, "member")).status_code == 403
    row = _artifact(corpus_rows, aid)
    assert (row["refresh_retries"], row["refresh_retry_delay_minutes"]) == (5, 30)


# ── the owner's Refresh ──────────────────────────────────────────────────

@pytest.mark.e2e
def test_the_owners_refresh_runs_one_at_a_time_and_in_the_background_on_ask(corpus, corpus_rows, test_client,
                                                                             spawned):
    aid = own(corpus_rows, corpus, "conv_three_dash/dash_sales")
    publish(aid)
    path = f"/api/artifacts/{aid}/refresh"

    started = test_client.post(f"{path}?background=true", headers=as_(corpus, "owner"))
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["status"] == "started" and body["run_id"]
    assert "_owner_refresh_in_background" in spawned
    (run,) = _rows(corpus_rows, "SELECT trigger, status, release_id, triggered_by_user_id "
                                "FROM dashboard_refresh_runs WHERE id = :r", r=body["run_id"])
    assert (run["trigger"], run["status"]) == ("manual", "running") and run["release_id"]
    assert run["triggered_by_user_id"] == corpus.cast.id("owner")
    status = test_client.get(f"/api/artifacts/{aid}/publish", headers=as_(corpus, "owner")).json()["last_run"]
    assert status["refreshing"] is True

    # While it runs, another Refresh -- background or not -- is refused.
    for url in (path, f"{path}?background=true"):
        busy = test_client.post(url, headers=as_(corpus, "owner"))
        assert busy.status_code == 409 and busy.json()["error_code"] == "dashboard.refresh_in_progress"

    # A run the server lost (still "running" long after) holds nothing back.
    corpus_rows.update("dashboard_refresh_runs", body["run_id"], started_at=datetime.utcnow() - timedelta(hours=2))
    again = test_client.post(path, headers=as_(corpus, "owner"))
    assert again.status_code == 200 and again.json()["status"] == "success"
    assert "failure" not in again.json()
    # One that ended holds nothing back either: a Refresh right after works.
    assert test_client.post(path, headers=as_(corpus, "owner")).json()["status"] == "success"


@pytest.mark.e2e
def test_only_those_who_publish_refresh_in_the_background(corpus, corpus_rows, test_client, spawned):
    aid = own(corpus_rows, corpus, "conv_three_dash/dash_sales")
    publish(aid)
    for person, code in (("anonymous", 401), ("member", 403), ("admin", 403)):
        resp = test_client.post(f"/api/artifacts/{aid}/refresh?background=true", headers=as_(corpus, person))
        assert resp.status_code == code, person
    assert spawned == []


# ── a source the connection sweep took down ──────────────────────────────

def _take_sources_down(corpus_rows, release) -> list:
    """What the connection sweep does after a shared connection's probes
    failed in a row: the connection and its agent inactive."""
    sources = _rows(corpus_rows, "SELECT ds.id, ds.name FROM artifact_release_data_source_association a "
                                 "JOIN data_sources ds ON ds.id = a.data_source_id WHERE a.artifact_release_id = :r",
                    r=release)
    assert sources
    for ds in sources:
        corpus_rows.update("data_sources", ds["id"], is_active=False)
        for c in _rows(corpus_rows, "SELECT connection_id FROM domain_connection WHERE data_source_id = :d",
                       d=ds["id"]):
            corpus_rows.update("connections", c["connection_id"], is_active=False, auth_policy="system_only")
    return sources


async def _answers(self, db, data_source_id, organization, current_user, persist=True):
    """The probe when the source answers: what test_data_source_connection
    persists then (the real one reads connection-tool columns the corpus's
    pinned schema predates; the live loop runs the real probe)."""
    from sqlalchemy import update

    from app.models.connection import Connection
    from app.models.data_source import DataSource
    from app.models.domain_connection import domain_connection

    conn_ids = (await db.execute(
        domain_connection.select().with_only_columns(domain_connection.c.connection_id)
        .where(domain_connection.c.data_source_id == data_source_id))).scalars().all()
    await db.execute(update(Connection).where(Connection.id.in_(conn_ids)).values(is_active=True))
    await db.execute(update(DataSource).where(DataSource.id == data_source_id).values(is_active=True))
    await db.commit()
    return {"success": True, "message": "Connected"}


def _sources_active(corpus_rows, sources) -> bool:
    ids = [ds["id"] for ds in sources]
    agents = [r["is_active"] for i in ids
              for r in _rows(corpus_rows, "SELECT is_active FROM data_sources WHERE id = :d", d=i)]
    conns = [r["is_active"] for i in ids for r in _rows(
        corpus_rows, "SELECT c.is_active FROM connections c JOIN domain_connection dc ON dc.connection_id = c.id "
                     "WHERE dc.data_source_id = :d", d=i)]
    return all(agents) and all(conns)


@pytest.mark.e2e
def test_a_source_the_sweep_took_down_is_probed_by_the_refresh_and_retried(corpus, corpus_rows, test_client,
                                                                          spawned):
    """Before: the refresh ran its code with no client for the source (the
    sweep's flag drops it), failed with an error that says nothing
    ("StopIteration") in a query, and was not retried; and once the source
    was back it kept failing until the next sweep. Now the refresh probes
    the source itself: still down, a connection failure with the probe's
    reason -- retried; back, active again and the refresh runs."""
    aid, release, copy = _scheduled_dashboard(corpus, corpus_rows, test_client)
    sources = _take_sources_down(corpus_rows, release)

    async def still_down(self, db, data_source_id, organization, current_user, persist=True):
        return {"success": False, "message": "could not connect to server: Connection refused"}

    with patch("app.services.data_source_service.DataSourceService.test_data_source_connection", still_down):
        _fire(aid)
    (run,) = _history(corpus_rows, aid)
    assert run["status"] == "failed" and run["error_source"] == sources[0]["name"], run
    assert "could not connect" in run["error"], run
    _waits(corpus_rows, aid, 1, 5)
    assert _months(_copy(corpus_rows, release)["data"]) == {"ישן"}  # the old rows stay

    with patch("app.services.data_source_service.DataSourceService.test_data_source_connection", _answers):
        _retry(aid)  # the source answers now
    runs = _history(corpus_rows, aid)
    assert [(r["trigger"], r["status"], r["attempt"]) for r in runs] == [
        ("schedule", "failed", None), ("retry", "success", 1)], runs
    assert _sources_active(corpus_rows, sources)
    assert _months(_copy(corpus_rows, release)["data"]) != {"ישן"}
    assert _artifact(corpus_rows, aid)["refresh_retry_at"] is None


@pytest.mark.e2e
def test_the_owners_refresh_brings_a_source_the_sweep_took_down_back_at_once(corpus, corpus_rows, test_client,
                                                                             spawned):
    aid, release, copy = _scheduled_dashboard(corpus, corpus_rows, test_client)
    sources = _take_sources_down(corpus_rows, release)
    with patch("app.services.data_source_service.DataSourceService.test_data_source_connection", _answers):
        resp = test_client.post(f"/api/artifacts/{aid}/refresh", headers=as_(corpus, "owner"))
    assert resp.status_code == 200 and resp.json()["status"] == "success", resp.text
    assert _sources_active(corpus_rows, sources)
    assert _months(_copy(corpus_rows, release)["data"]) != {"ישן"}
