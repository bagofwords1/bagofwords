"""A per-reader dashboard is prepared for the people it was just shared with.

On a dashboard where every reader signs in to the source (Power BI with each
reader's sign-in), a reader's charts run as them. The scheduled pre-run
(test_dashboard_prerun.py) only knows people who opened it lately, so the
first open after a share still waited for every chart. Sharing with new
people (or groups), or approving an access request, now queues those
people's charts in the background right away, with their own saved sign-in.

- Only people the share newly reaches; never for an org-wide or public
  visibility (no list of people).
- Same rules as the scheduled pre-run: can open it, working sign-in, the
  organization's cap and setting; never on a dashboard whose readers see the
  shared rows.

The data source's client is replaced by a stand-in that says who is signed
in (test_dashboard_prerun.signed_in); the charts' own code runs for real.
"""
import asyncio

import pytest

from tests.e2e.dashboards.dashboard_setup import as_, own, publish, share
from tests.e2e.dashboards.test_dashboard_prerun import (  # noqa: F401  (fixture)
    PER_READER,
    SHARED,
    _drain,
    _jobs,
    _org_config,
    _rows,
    _runs,
    signed_in,
)


@pytest.fixture
def spawned(monkeypatch):
    """Background work started by a request, run when the test says so."""
    coros = []
    monkeypatch.setattr("app.core.fire_and_forget.spawn", lambda coro: coros.append(coro))
    yield coros
    for coro in coros:
        coro.close()


def _run_shares(spawned):
    """Run the share pre-runs the requests started; drop the rest."""
    mine = [c for c in spawned if c.__qualname__ == "prepare_shared"]
    for other in [c for c in spawned if c not in mine]:
        other.close()
    spawned.clear()
    for coro in mine:
        asyncio.run(coro)
    return len(mine)


def _dash(corpus, corpus_rows, key=PER_READER):
    aid = own(corpus_rows, corpus, key)
    publish(aid)
    return aid


def _ids(corpus, *people):
    return {corpus.cast.id(p) for p in people}


def _prepared(corpus_rows, aid):
    return {j["user_id"] for j in _jobs(corpus_rows, aid) if j["trigger"] == "prerun"}


# ── sharing with people ────────────────────────────────────────────────────

@pytest.mark.e2e
def test_sharing_prepares_the_newly_shared_readers_who_can_sign_in(corpus, corpus_rows, test_client, signed_in,
                                                                   spawned):
    aid = _dash(corpus, corpus_rows)
    signed_in["people"] |= _ids(corpus, "direct_share", "group_share")

    resp = share(test_client, corpus, aid, "shared", users=["direct_share", "no_creds"], groups=["analysts"])
    assert resp.status_code == 200, resp.text
    assert _run_shares(spawned) == 1, "sharing started no pre-run"

    jobs = _jobs(corpus_rows, aid)
    assert {j["user_id"] for j in jobs} == _ids(corpus, "direct_share", "group_share")
    assert {j["priority"] for j in jobs} == {"background"} and {j["trigger"] for j in jobs} == {"prerun"}
    (run,) = _runs(corpus_rows, aid)
    assert run["trigger"] == "share" and run["people_total"] == 2 and run["window_end_at"] is not None
    assert {j["prerun_id"] for j in jobs} == {run["id"]}

    assert _drain() == len(jobs)
    mine = _rows(corpus_rows, "SELECT status, executed_as FROM step_user_results WHERE user_id = :u",
                 u=corpus.cast.id("direct_share"))
    assert mine and {m["status"] for m in mine} == {"success"} and {m["executed_as"] for m in mine} == {"viewer"}
    (run,) = _runs(corpus_rows, aid)
    assert run["status"] == "success"

    audit = _rows(corpus_rows, "SELECT details FROM audit_logs WHERE action = 'dashboard.prerun' "
                               "AND resource_id = :a", a=aid)
    assert audit and '"no_sign_in"' in str(audit[-1]["details"]).replace("'", '"')


@pytest.mark.e2e
def test_only_people_the_share_newly_reaches_are_prepared(corpus, corpus_rows, test_client, signed_in, spawned):
    aid = _dash(corpus, corpus_rows)
    signed_in["people"] |= _ids(corpus, "direct_share", "has_results")
    assert share(test_client, corpus, aid, "shared", users=["direct_share"]).status_code == 200
    _run_shares(spawned)
    assert _prepared(corpus_rows, aid) == _ids(corpus, "direct_share")
    _drain()

    # The same list again: nobody new, nothing started.
    assert share(test_client, corpus, aid, "shared", users=["direct_share"]).status_code == 200
    _run_shares(spawned)
    assert len(_runs(corpus_rows, aid)) == 1

    # One more person: only them.
    assert share(test_client, corpus, aid, "shared", users=["direct_share", "has_results"]).status_code == 200
    _run_shares(spawned)
    runs = _runs(corpus_rows, aid)
    assert len(runs) == 2 and runs[-1]["people_total"] == 1
    assert {j["user_id"] for j in _jobs(corpus_rows, aid) if j["prerun_id"] == runs[-1]["id"]} == \
        _ids(corpus, "has_results")


@pytest.mark.e2e
def test_nobody_with_a_sign_in_starts_nothing(corpus, corpus_rows, test_client, signed_in, spawned):
    aid = _dash(corpus, corpus_rows)
    assert share(test_client, corpus, aid, "shared", users=["no_creds"]).status_code == 200
    _run_shares(spawned)
    assert _jobs(corpus_rows, aid) == []
    assert _runs(corpus_rows, aid) == [], "a share with nobody to prepare left a row in the refresh history"


@pytest.mark.e2e
def test_the_organizations_cap_holds(corpus, corpus_rows, test_client, signed_in, spawned):
    aid = _dash(corpus, corpus_rows)
    _org_config(corpus_rows, corpus, dashboard_prerun_max_people=1)
    signed_in["people"] |= _ids(corpus, "direct_share", "has_results")
    assert share(test_client, corpus, aid, "shared", users=["direct_share", "has_results"]).status_code == 200
    _run_shares(spawned)
    assert len(_prepared(corpus_rows, aid)) == 1


# ── when nothing is prepared ───────────────────────────────────────────────

@pytest.mark.e2e
def test_an_org_wide_share_prepares_nobody(corpus, corpus_rows, test_client, signed_in, spawned):
    aid = _dash(corpus, corpus_rows)
    signed_in["people"] |= _ids(corpus, "member", "direct_share")
    assert share(test_client, corpus, aid, "internal").status_code == 200
    _run_shares(spawned)
    assert _jobs(corpus_rows, aid) == []


@pytest.mark.e2e
def test_a_dashboard_whose_readers_see_the_shared_rows_is_not_prepared(corpus, corpus_rows, test_client, signed_in,
                                                                       spawned):
    aid = _dash(corpus, corpus_rows, SHARED)
    signed_in["people"] |= _ids(corpus, "direct_share")
    assert share(test_client, corpus, aid, "shared", users=["direct_share"]).status_code == 200
    _run_shares(spawned)
    assert _jobs(corpus_rows, aid) == []


@pytest.mark.e2e
def test_the_organization_can_turn_it_off(corpus, corpus_rows, test_client, signed_in, spawned):
    aid = _dash(corpus, corpus_rows)
    _org_config(corpus_rows, corpus, dashboard_prerun_with_user_signins=False)
    signed_in["people"] |= _ids(corpus, "direct_share")
    assert share(test_client, corpus, aid, "shared", users=["direct_share"]).status_code == 200
    _run_shares(spawned)
    assert _jobs(corpus_rows, aid) == []


# ── an approved access request ─────────────────────────────────────────────

@pytest.mark.e2e
def test_approving_an_access_request_prepares_the_requester(corpus, corpus_rows, test_client, signed_in, spawned):
    aid = _dash(corpus, corpus_rows)
    assert share(test_client, corpus, aid, "shared", users=["no_creds"]).status_code == 200
    _run_shares(spawned)
    signed_in["people"] |= _ids(corpus, "member")

    resp = test_client.post(f"/api/artifacts/{aid}/access_requests", json={}, headers=as_(corpus, "member"))
    assert resp.status_code == 200, resp.text
    (req,) = test_client.get(f"/api/artifacts/{aid}/access_requests",
                             headers=as_(corpus, "owner")).json()["requests"]
    assert test_client.post(f"/api/access_requests/{req['id']}/approve",
                            headers=as_(corpus, "owner")).status_code == 200
    assert _run_shares(spawned) == 1
    assert _prepared(corpus_rows, aid) == _ids(corpus, "member")


@pytest.mark.e2e
def test_subscribers_are_not_told_when_a_share_pre_run_ends(corpus, corpus_rows, test_client, signed_in, spawned,
                                                            monkeypatch):
    told = []

    async def tell(db, artifact_id):
        told.append(artifact_id)

    monkeypatch.setattr("app.services.dashboard_refresh.tell_prerun_subscribers", tell)
    aid = _dash(corpus, corpus_rows)
    signed_in["people"] |= _ids(corpus, "direct_share")
    assert share(test_client, corpus, aid, "shared", users=["direct_share"]).status_code == 200
    _run_shares(spawned)
    assert _drain() > 0
    (run,) = _runs(corpus_rows, aid)
    assert run["status"] == "success"
    assert told == [], "a share is not a scheduled run: nobody subscribed to it"
