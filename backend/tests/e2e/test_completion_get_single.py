"""GET /api/reports/{report_id}/completions/{completion_id} — read one completion.

An API client that starts a run with POST /completions?background=true gets
the placeholder ids back and polls this route until the run's ``status``
leaves ``in_progress``. The contract:

- the object is the same one GET /completions lists for that id (status,
  blocks, tool executions), so a poller and the transcript never disagree;
- it follows the row's status live (in_progress -> success / error);
- only completions the transcript shows can be read: hidden machine triggers,
  sub-agent children, another report's rows and unknown ids are 404
  ``completion.not_found``;
- access is the transcript's access (owner, org admin; not other members or
  other orgs);
- the literal ``/completions/search`` route is not shadowed by the new path.

No public API creates completions without an LLM run, so transcript rows are
written through the ORM, as tests/e2e/test_report_message_search.py does.
"""
import asyncio
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import update

from app.dependencies import async_session_maker
from app.models.completion import Completion
from app.models.completion_block import CompletionBlock
from app.settings.config import settings as bow_settings

BASE_TIME = datetime(2026, 3, 1, 9, 0, 0)


def _h(token, org_id):
    return {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}


def _owner(create_user, login_user, whoami):
    user = create_user()
    token = login_user(user["email"], user["password"])
    return token, whoami(token)["organizations"][0]["id"]


def _seed(report_id, rows):
    """rows: dicts with role, minute, optional text/status/trigger_source and
    blocks (list of (title, status) for a system row). Returns ids in order."""
    async def _run():
        ids = []
        async with async_session_maker() as db:
            for row in rows:
                cid = str(uuid.uuid4())
                role = row["role"]
                text = row.get("text", "")
                db.add(Completion(
                    id=cid, report_id=report_id, role=role,
                    prompt={"content": text if role != "system" else "", "mentions": []},
                    completion={"content": text if role != "user" else ""},
                    status=row.get("status", "success"), model="m", turn_index=0, feedback_score=0,
                    message_type="user_message" if role == "user" else "ai_completion",
                    trigger_source=row.get("trigger_source"),
                    created_at=BASE_TIME + timedelta(minutes=row["minute"]),
                ))
                await db.flush()
                for i, (title, status) in enumerate(row.get("blocks", [])):
                    db.add(CompletionBlock(
                        id=str(uuid.uuid4()), completion_id=cid, source_type="decision",
                        block_index=i, title=title, status=status, content=f"{title} body",
                    ))
                ids.append(cid)
            await db.commit()
        return ids
    return asyncio.run(_run())


def _set_status(completion_id, status):
    async def _run():
        async with async_session_maker() as db:
            await db.execute(update(Completion).where(Completion.id == completion_id).values(status=status))
            await db.commit()
    asyncio.run(_run())


def _get(client, token, org_id, report_id, completion_id):
    return client.get(f"/api/reports/{report_id}/completions/{completion_id}", headers=_h(token, org_id))


def _listed(client, token, org_id, report_id):
    resp = client.get(f"/api/reports/{report_id}/completions", params={"limit": 50}, headers=_h(token, org_id))
    assert resp.status_code == 200, resp.text
    return {c["id"]: c for c in resp.json()["completions"]}


@pytest.mark.e2e
def test_single_completion_equals_its_transcript_entry(
    test_client, create_user, login_user, whoami, create_report,
):
    token, org_id = _owner(create_user, login_user, whoami)
    report_id = create_report(title="single", user_token=token, org_id=org_id)["id"]
    blocks = [(f"step {i}", "completed") for i in range(6)]
    _seed(report_id, [
        {"role": "user", "minute": 0, "text": "first question"},
        {"role": "system", "minute": 1, "blocks": blocks},
        {"role": "user", "minute": 2, "text": "second question"},
        {"role": "system", "minute": 3, "blocks": blocks[:2], "status": "error", "text": "Agent failed"},
    ])

    listed = _listed(test_client, token, org_id, report_id)
    assert len(listed) == 4
    for cid, entry in listed.items():
        resp = _get(test_client, token, org_id, report_id, cid)
        assert resp.status_code == 200, resp.text
        assert resp.json() == entry


@pytest.mark.e2e
def test_single_completion_follows_the_run_status(
    test_client, create_user, login_user, whoami, create_report,
):
    token, org_id = _owner(create_user, login_user, whoami)
    report_id = create_report(title="poll", user_token=token, org_id=org_id)["id"]
    _, system_id = _seed(report_id, [
        {"role": "user", "minute": 0, "text": "long job"},
        {"role": "system", "minute": 1, "status": "in_progress",
         "blocks": [("planning", "completed"), ("query", "in_progress")]},
    ])

    running = _get(test_client, token, org_id, report_id, system_id).json()
    assert running["status"] == "in_progress"
    assert [b["status"] for b in running["completion_blocks"]] == ["completed", "in_progress"]

    for final in ("success", "error", "stopped"):
        _set_status(system_id, final)
        assert _get(test_client, token, org_id, report_id, system_id).json()["status"] == final


@pytest.mark.e2e
def test_completions_the_transcript_does_not_show_are_not_found(
    test_client, create_user, login_user, whoami, create_report,
):
    token, org_id = _owner(create_user, login_user, whoami)
    report_id = create_report(title="hidden", user_token=token, org_id=org_id)["id"]
    other_report = create_report(title="other", user_token=token, org_id=org_id)["id"]
    trigger_prompt, sub_agent_child, visible_reply = _seed(report_id, [
        {"role": "user", "minute": 0, "text": "[trigger]", "trigger_source": "scheduled"},
        {"role": "system", "minute": 1, "trigger_source": "sub_agent"},
        {"role": "system", "minute": 2, "trigger_source": "scheduled"},
    ])
    (elsewhere,) = _seed(other_report, [{"role": "user", "minute": 0, "text": "elsewhere"}])

    assert set(_listed(test_client, token, org_id, report_id)) == {visible_reply}
    assert _get(test_client, token, org_id, report_id, visible_reply).status_code == 200
    for cid in (trigger_prompt, sub_agent_child, elsewhere, str(uuid.uuid4())):
        resp = _get(test_client, token, org_id, report_id, cid)
        assert resp.status_code == 404, (cid, resp.text)
        assert resp.json()["error_code"] == "completion.not_found"


@pytest.mark.e2e
def test_search_route_is_not_shadowed_by_the_id_route(
    test_client, create_user, login_user, whoami, create_report,
):
    token, org_id = _owner(create_user, login_user, whoami)
    report_id = create_report(title="search", user_token=token, org_id=org_id)["id"]
    needle = f"walrus{uuid.uuid4().hex[:6]}"
    (cid,) = _seed(report_id, [{"role": "user", "minute": 0, "text": needle}])
    resp = test_client.get(
        f"/api/reports/{report_id}/completions/search", params={"q": needle}, headers=_h(token, org_id),
    )
    assert resp.status_code == 200, resp.text
    assert [h["completion_id"] for h in resp.json()] == [cid]


@pytest.fixture
def _allow_outsiders():
    flags = bow_settings.bow_config.features
    saved = (flags.allow_multiple_organizations, flags.allow_uninvited_signups)
    flags.allow_multiple_organizations = True
    flags.allow_uninvited_signups = True
    try:
        yield
    finally:
        flags.allow_multiple_organizations, flags.allow_uninvited_signups = saved


@pytest.mark.e2e
def test_single_completion_access_matches_transcript_access(
    _allow_outsiders, test_client, create_user, login_user, whoami, create_report, create_organization,
):
    admin_token, org_id = _owner(create_user, login_user, whoami)
    member_email = f"member_{uuid.uuid4().hex[:6]}@test.com"
    test_client.post(
        f"/api/organizations/{org_id}/members",
        json={"organization_id": org_id, "email": member_email, "role": "member"},
        headers=_h(admin_token, org_id),
    )
    create_user(email=member_email, password="test123")
    member_token = login_user(email=member_email, password="test123")
    outsider_email = f"outsider_{uuid.uuid4().hex[:6]}@test.com"
    create_user(email=outsider_email, password="test123")
    outsider_token = login_user(email=outsider_email, password="test123")
    outsider_org = create_organization(name=f"other-{uuid.uuid4().hex[:6]}", user_token=outsider_token)

    admins_report = create_report(title="admin's", user_token=admin_token, org_id=org_id)["id"]
    members_report = create_report(title="member's", user_token=member_token, org_id=org_id)["id"]
    (admins_cid,) = _seed(admins_report, [{"role": "user", "minute": 0, "text": "a"}])
    (members_cid,) = _seed(members_report, [{"role": "user", "minute": 0, "text": "m"}])
    cid_of = {admins_report: admins_cid, members_report: members_cid}

    cases = [
        (member_token, org_id, members_report, 200),   # owner
        (admin_token, org_id, members_report, 200),    # org admin may view
        (member_token, org_id, admins_report, 403),    # member, not owner
        (outsider_token, outsider_org, admins_report, 404),  # other org
        (outsider_token, org_id, admins_report, 403),  # not a member
    ]
    for token, org, rid, expected in cases:
        transcript = test_client.get(f"/api/reports/{rid}/completions", headers=_h(token, org))
        single = _get(test_client, token, org, rid, cid_of[rid])
        assert transcript.status_code == expected, (rid, transcript.text)
        assert single.status_code == expected, (rid, single.text)
        if expected == 200:
            assert single.json()["id"] == cid_of[rid]
