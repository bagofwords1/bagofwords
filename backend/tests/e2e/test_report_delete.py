"""Deleting a report closes its conversation, whichever way it is deleted.

The invariants, for a single delete, a bulk delete and a project delete:

- the conversation stops being shared, its webhooks refuse deliveries and its
  scheduled jobs are gone; a dashboard published from it stays live;
- a deleted report takes no more writes, and says so with one error code;
- reports archived before this held (still shared in the database, a job still
  registered) are closed too.
"""
import asyncio

import pytest

from tests.fixtures.http import auth_headers as _h


@pytest.fixture
def owner(create_user, login_user, whoami):
    user = create_user()
    token = login_user(user["email"], user["password"])
    return {"token": token, "org_id": whoami(token)["organizations"][0]["id"]}


def _headers(o):
    return _h(o["token"], o["org_id"])


def _call(test_client, o, method, path, **kw):
    return test_client.request(method, f"/api{path}", headers=_headers(o), **kw)


def _ok(resp):
    assert resp.status_code in (200, 201, 204), resp.text
    return resp.json() if resp.content else None


def _in_db(work):
    from app.dependencies import async_session_maker

    async def _run():
        async with async_session_maker() as db:
            result = await work(db)
            await db.commit()
            return result
    return asyncio.run(_run())


def _job_ids():
    from app.core.scheduler import scheduler
    return {job.id for job in scheduler.get_jobs()}


def _shared_report(test_client, o, create_report, set_visibility, create_scheduled_prompt, **kw):
    """A report with everything that could outlive it: conversation link,
    webhook, scheduled task, and a published dashboard."""
    report_id = create_report(title="Closing down", user_token=o["token"], org_id=o["org_id"],
                              data_sources=[], **kw)["id"]
    link = _ok(_call(test_client, o, "POST", f"/reports/{report_id}/conversation-share"))["token"]
    set_visibility(report_id, "artifact", "public", user_token=o["token"], org_id=o["org_id"])
    hook = _ok(_call(test_client, o, "POST", f"/reports/{report_id}/webhooks",
                     json={"name": "hook", "auth_mode": "url_token"}))["token"]
    task = create_scheduled_prompt(report_id, user_token=o["token"], org_id=o["org_id"])["id"]
    return {"id": report_id, "link": link, "hook": hook, "job": f"scheduled_prompt_{task}"}


@pytest.mark.e2e
@pytest.mark.parametrize("way", ["single", "bulk", "project"])
def test_delete_closes_the_conversation_and_keeps_the_dashboard(
    test_client, owner, create_report, set_visibility, create_scheduled_prompt, create_project, way,
):
    project_id = create_project(name="Holder", user_token=owner["token"], org_id=owner["org_id"])["id"]
    r = _shared_report(test_client, owner, create_report, set_visibility, create_scheduled_prompt,
                       project_id=project_id)
    assert test_client.get(f"/api/c/{r['link']}").status_code == 200
    assert r["job"] in _job_ids()

    _ok({
        "single": lambda: _call(test_client, owner, "DELETE", f"/reports/{r['id']}"),
        "bulk": lambda: _call(test_client, owner, "POST", "/reports/bulk/archive", json=[r["id"]]),
        "project": lambda: _call(test_client, owner, "DELETE", f"/projects/{project_id}"),
    }[way]())

    # Closed for everyone, its owner included.
    assert test_client.get(f"/api/c/{r['link']}").status_code == 404
    assert _call(test_client, owner, "GET", f"/c/{r['link']}").status_code == 404
    assert test_client.post(f"/webhooks/{r['hook']}", json={"type": "x"}).status_code == 404
    assert r["job"] not in _job_ids()
    # The dashboard has its own life.
    assert test_client.get(f"/api/r/{r['id']}").status_code == 200


@pytest.mark.e2e
def test_deleted_report_refuses_every_write(test_client, owner, create_report):
    report_id = create_report(title="Gone", user_token=owner["token"], org_id=owner["org_id"], data_sources=[])["id"]
    _ok(_call(test_client, owner, "DELETE", f"/reports/{report_id}"))

    prompt = {"prompt": {"content": "hello", "mentions": []}}
    writes = [
        ("POST", "/publish", None),
        ("POST", "/schedule", {"cron_expression": "0 8 * * *"}),
        ("POST", "/scheduled-prompts", {"prompt": {"content": "x"}, "cron_schedule": "0 8 * * *"}),
        ("POST", "/webhooks", {"name": "hook"}),
        ("POST", "/completions", prompt),
        ("POST", "/conversation-share", None),
        ("PUT", "/visibility/conversation", {"visibility": "internal"}),
        ("PUT", "/visibility/artifact", {"visibility": "public"}),
        ("PUT", "", {"title": "Back again"}),
        ("POST", "/star", None),
    ]
    for method, path, body in writes:
        resp = _call(test_client, owner, method, f"/reports/{report_id}{path}", json=body)
        assert resp.status_code == 409, f"{method} {path or '/'}: {resp.status_code} {resp.text}"
        assert resp.json()["error_code"] == "report.deleted"

    after = _ok(_call(test_client, owner, "GET", f"/reports/{report_id}"))
    assert (after["status"], after["title"], after["cron_schedule"]) == ("archived", "Gone", None)
    # Deleting it again is not an error.
    _ok(_call(test_client, owner, "DELETE", f"/reports/{report_id}"))


@pytest.mark.e2e
def test_published_dashboard_of_a_deleted_report_can_still_be_taken_down(
    test_client, owner, create_report, set_visibility,
):
    report_id = create_report(title="Board", user_token=owner["token"], org_id=owner["org_id"], data_sources=[])["id"]
    set_visibility(report_id, "artifact", "public", user_token=owner["token"], org_id=owner["org_id"])
    _ok(_call(test_client, owner, "DELETE", f"/reports/{report_id}"))

    set_visibility(report_id, "artifact", "none", user_token=owner["token"], org_id=owner["org_id"])
    assert test_client.get(f"/api/r/{report_id}").status_code in (403, 404)
    assert _ok(_call(test_client, owner, "GET", f"/reports/{report_id}"))["status"] == "archived"


@pytest.mark.e2e
def test_report_archived_while_shared_is_closed(
    test_client, owner, create_report, set_visibility, create_scheduled_prompt,
):
    """Older versions archived a report and left its share, webhook and job."""
    from sqlalchemy import update
    from app.models.report import Report
    from app.services.scheduled_prompt_service import scheduled_prompt_service

    r = _shared_report(test_client, owner, create_report, set_visibility, create_scheduled_prompt)

    # Direct write: the API no longer produces this state.
    _in_db(lambda db: db.execute(update(Report).where(Report.id == r["id"]).values(status="archived")))

    assert test_client.get(f"/api/c/{r['link']}").status_code == 404
    assert test_client.post(f"/webhooks/{r['hook']}", json={"type": "x"}).status_code == 404

    # Its job fires once more, starts nothing and goes away.
    before = _ok(_call(test_client, owner, "GET", f"/reports/{r['id']}/completions"))
    asyncio.run(scheduled_prompt_service.scheduled_run_prompt(r["job"].removeprefix("scheduled_prompt_")))
    after = _ok(_call(test_client, owner, "GET", f"/reports/{r['id']}/completions"))
    assert [c["id"] for c in after["completions"]] == [c["id"] for c in before["completions"]]
    assert r["job"] not in _job_ids()


@pytest.mark.e2e
def test_startup_makes_scheduled_jobs_match_their_rows(
    test_client, owner, create_report, create_scheduled_prompt,
):
    """A job whose task is gone is dropped; a task whose job is missing gets it back."""
    from datetime import datetime
    from sqlalchemy import update
    from app.core.scheduler import drop_job
    from app.models.scheduled_prompt import ScheduledPrompt
    from app.services.scheduled_prompt_service import scheduled_prompt_service

    report_id = create_report(title="Tasks", user_token=owner["token"], org_id=owner["org_id"], data_sources=[])["id"]
    gone, lost = (create_scheduled_prompt(report_id, user_token=owner["token"], org_id=owner["org_id"])["id"]
                  for _ in range(2))
    # Direct writes: a row and its job drift apart only when one write fails.
    _in_db(lambda db: db.execute(
        update(ScheduledPrompt).where(ScheduledPrompt.id == gone).values(deleted_at=datetime.utcnow())))
    drop_job(f"scheduled_prompt_{lost}")

    asyncio.run(scheduled_prompt_service.register_all_jobs())

    assert f"scheduled_prompt_{gone}" not in _job_ids()
    assert f"scheduled_prompt_{lost}" in _job_ids()


@pytest.mark.e2e
def test_startup_survives_a_job_store_that_cannot_be_read(
    test_client, owner, create_report, create_scheduled_prompt, monkeypatch,
):
    from sqlalchemy.exc import OperationalError
    from app.core.scheduler import drop_job, scheduler
    from app.services.scheduled_prompt_service import scheduled_prompt_service

    report_id = create_report(title="Tasks", user_token=owner["token"], org_id=owner["org_id"], data_sources=[])["id"]
    job = "scheduled_prompt_" + create_scheduled_prompt(
        report_id, user_token=owner["token"], org_id=owner["org_id"])["id"]
    drop_job(job)

    def unreadable(*_a, **_k):
        raise OperationalError("SELECT", {}, Exception("connection lost"))

    with monkeypatch.context() as m:
        m.setattr(scheduler, "get_jobs", unreadable)
        asyncio.run(scheduled_prompt_service.register_all_jobs())
    assert job in _job_ids()
