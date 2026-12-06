"""A conversation's dashboard as per-chart jobs: POST /api/reports/{id}/runs.

The owner's Refresh queues one job per chart and rewrites the shared rows;
the owner opening the page queues nothing. A reader's open queues only the
charts they have no fresh result of their own for, and their results land
in their own rows; a reader's Refresh runs every chart again.

Tests run the jobs inline (BOW_RUN_JOBS_INLINE): the same rows and guards as
the runner, without a background loop.
"""
import pytest

from tests.e2e.rbac.test_viewer_run_shared_artifacts import FRESH_MONTHS, _headers, _public_step, _shared_report


@pytest.fixture
def inline(monkeypatch):
    monkeypatch.setenv("BOW_RUN_JOBS_INLINE", "1")


def _runs(test_client, report_id, person, org_id, **body):
    return test_client.post(f"/api/reports/{report_id}/runs", json={"tab_id": "tab", **body},
                            headers=_headers(person["token"], org_id))


@pytest.mark.e2e
def test_the_owner_refreshes_every_chart_and_opening_queues_nothing(
    test_client, create_report, bootstrap_admin, invite_user_to_org, inline,
):
    admin, owner, _, report, seeded = _shared_report(
        test_client, create_report, bootstrap_admin, invite_user_to_org, n_queries=2)

    opened = _runs(test_client, report["id"], owner, admin["org_id"], trigger="open")
    assert opened.status_code == 200, opened.text
    assert opened.json()["jobs"] == [] and opened.json()["owner"] is True

    refreshed = _runs(test_client, report["id"], owner, admin["org_id"], trigger="refresh")
    assert refreshed.status_code == 200, refreshed.text
    jobs = refreshed.json()["jobs"]
    assert {j["step_id"] for j in jobs} == set(seeded["step_ids"])
    assert {j["status"] for j in jobs} == {"succeeded"}
    for qid in seeded["query_ids"]:
        step = _public_step(test_client, report["id"], qid, token=owner["token"])
        assert {r["month"] for r in step["data"]["rows"]} == FRESH_MONTHS


@pytest.mark.e2e
def test_a_reader_runs_only_what_is_not_fresh_and_refresh_runs_it_all(
    test_client, create_report, bootstrap_admin, invite_user_to_org, inline,
):
    admin, owner, viewer, report, seeded = _shared_report(
        test_client, create_report, bootstrap_admin, invite_user_to_org, n_queries=2)

    first = _runs(test_client, report["id"], viewer, admin["org_id"], trigger="open")
    assert first.status_code == 200, first.text
    assert first.json()["owner"] is False
    assert {j["step_id"] for j in first.json()["jobs"]} == set(seeded["step_ids"])
    assert {j["status"] for j in first.json()["jobs"]} == {"succeeded"}
    for qid in seeded["query_ids"]:
        # The reader sees their own run; the shared rows are untouched.
        mine = _public_step(test_client, report["id"], qid, token=viewer["token"])
        assert {r["month"] for r in mine["data"]["rows"]} == FRESH_MONTHS
        shared = _public_step(test_client, report["id"], qid, token=owner["token"])
        assert {r["month"] for r in shared["data"]["rows"]} == {"stale"}

    # Opening again: every chart has a fresh result of theirs.
    again = _runs(test_client, report["id"], viewer, admin["org_id"], trigger="open")
    assert again.status_code == 200, again.text
    assert again.json()["jobs"] == []

    # The owner's refresh marks the reader's rows stale: opening runs them again.
    assert _runs(test_client, report["id"], owner, admin["org_id"], trigger="refresh").status_code == 200
    after = _runs(test_client, report["id"], viewer, admin["org_id"], trigger="open")
    assert after.status_code == 200, after.text
    assert {j["step_id"] for j in after.json()["jobs"]} == set(seeded["step_ids"])
