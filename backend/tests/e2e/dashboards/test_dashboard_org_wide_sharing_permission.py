"""Org permission `share_to_organization` on dashboards (org_sharing_policy).

The contract:
- every role holds it by default, so nothing changes until an admin acts;
- taken off a role, the people holding only that role cannot move a
  dashboard to the whole organization ('internal') or a public link, through
  the dashboard's Share window, its conversation's old calls, or the agent;
  a refused share does not publish either;
- they still publish, share with chosen people and groups, and narrow a
  dashboard that is already org-wide (re-saving it unchanged too);
- per role, not per organization: a second role that carries it lets its
  holders share org-wide again.
"""
import asyncio

import pytest
from sqlalchemy import text

from tests.e2e.dashboards.dashboard_setup import as_, own, publish, share

DASH = "conv_three_dash/dash_sales"
REFUSED = "sharing.org_wide_not_allowed"
PERMISSION = "share_to_organization"


def _roles(test_client, corpus):
    resp = test_client.get(f"/api/organizations/{corpus.cast.org_id}/roles", headers=as_(corpus, "admin"))
    assert resp.status_code == 200, resp.text
    return resp.json()


def _withhold_from_members(test_client, corpus):
    """The admin takes the permission off the organization's member role."""
    role = next(r for r in _roles(test_client, corpus) if r["name"] == "member")
    assert PERMISSION in role["permissions"]  # on by default
    resp = test_client.put(f"/api/organizations/{corpus.cast.org_id}/roles/{role['id']}",
                           json={"permissions": [p for p in role["permissions"] if p != PERMISSION]},
                           headers=as_(corpus, "admin"))
    assert resp.status_code == 200, resp.text


def _grant_through_second_role(test_client, corpus, person):
    org = corpus.cast.org_id
    resp = test_client.post(f"/api/organizations/{org}/roles", headers=as_(corpus, "admin"),
                            json={"name": "Org-wide sharers", "permissions": [PERMISSION]})
    assert resp.status_code == 200, resp.text
    resp = test_client.post(f"/api/organizations/{org}/role-assignments", headers=as_(corpus, "admin"),
                            json={"role_id": resp.json()["id"], "principal_type": "user",
                                  "principal_id": corpus.cast.id(person)})
    assert resp.status_code == 200, resp.text


def _visibility(test_client, corpus, aid):
    return test_client.get(f"/api/artifacts/{aid}/sharing", headers=as_(corpus, "owner")).json()["visibility"]


def _row(corpus_rows, sql, **params):
    with corpus_rows.engine.connect() as conn:
        return dict(conn.execute(text(sql), params).mappings().one())


@pytest.mark.e2e
def test_members_share_org_wide_by_default(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    assert share(test_client, corpus, aid, "internal").status_code == 200
    assert test_client.get(f"/api/d/{aid}", headers=as_(corpus, "member")).status_code == 200


@pytest.mark.e2e
def test_without_it_a_dashboard_goes_to_chosen_people_only(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    _withhold_from_members(test_client, corpus)

    for visibility in ("internal", "public"):
        resp = share(test_client, corpus, aid, visibility)
        assert resp.status_code == 403, (visibility, resp.text)
        assert resp.json()["error_code"] == REFUSED
        assert _visibility(test_client, corpus, aid) == "none"
    assert test_client.get(f"/api/d/{aid}", headers=as_(corpus, "member")).status_code != 200

    # Chosen people: still open, and they can read it.
    assert share(test_client, corpus, aid, "shared", users=["member"]).status_code == 200
    assert test_client.get(f"/api/d/{aid}", headers=as_(corpus, "member")).status_code == 200


@pytest.mark.e2e
def test_an_org_wide_dashboard_can_still_be_saved_or_narrowed(corpus, corpus_rows, test_client):
    """Taking the permission away does not pull back what was shared before."""
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    assert share(test_client, corpus, aid, "internal").status_code == 200
    _withhold_from_members(test_client, corpus)

    resp = test_client.put(f"/api/artifacts/{aid}/sharing", headers=as_(corpus, "owner"),
                           json={"visibility": "internal", "editor_user_ids": [corpus.cast.id("member")]})
    assert resp.status_code == 200, resp.text
    assert share(test_client, corpus, aid, "none").status_code == 200
    assert share(test_client, corpus, aid, "internal").status_code == 403  # and it can't go back


@pytest.mark.e2e
def test_a_second_role_that_carries_it_lets_its_holder_share_org_wide(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    _withhold_from_members(test_client, corpus)
    assert share(test_client, corpus, aid, "internal").status_code == 403

    _grant_through_second_role(test_client, corpus, "owner")
    assert share(test_client, corpus, aid, "internal").status_code == 200
    assert test_client.get(f"/api/d/{aid}", headers=as_(corpus, "member")).status_code == 200


@pytest.mark.e2e
def test_the_conversations_old_calls_are_refused_too(migrated_corpus, corpus_rows, test_client, monkeypatch):
    from app.core import fire_and_forget

    spawned = []
    monkeypatch.setattr(fire_and_forget, "spawn", lambda coro: spawned.append(coro) or coro.close())
    c = migrated_corpus
    _withhold_from_members(test_client, c)
    dash_sql = "SELECT id, visibility, published_release_id FROM artifacts WHERE report_id = :r AND deleted_at IS NULL"

    rid = c.reports["vis_none"]
    for call in (
        lambda: test_client.post(f"/api/reports/{rid}/publish", headers=as_(c, "owner")),
        lambda: test_client.put(f"/api/reports/{rid}", headers=as_(c, "owner"), json={"status": "published"}),
        lambda: test_client.put(f"/api/reports/{rid}/visibility/artifact", headers=as_(c, "owner"),
                                json={"visibility": "internal"}),
    ):
        resp = call()
        assert resp.status_code == 403, resp.text
        assert resp.json()["error_code"] == REFUSED
        assert _row(corpus_rows, dash_sql, r=rid)["visibility"] == "none"

    # Unpublished: refused before the publish would start.
    rid = c.reports["cron_job_private"]
    before = _row(corpus_rows, dash_sql, r=rid)
    assert before["published_release_id"] is None
    resp = test_client.put(f"/api/reports/{rid}/visibility/artifact", headers=as_(c, "owner"),
                           json={"visibility": "internal"})
    assert resp.status_code == 403, resp.text
    after = _row(corpus_rows, dash_sql, r=rid)
    assert after["visibility"] == "none" and after["published_release_id"] is None
    assert not spawned


@pytest.mark.e2e
def test_the_agent_is_refused_before_it_publishes(corpus, corpus_rows, test_client):
    from app.ai.tools.implementations.artifact_settings import ArtifactSettingsTool
    from app.dependencies import async_session_maker
    from app.models.organization import Organization
    from app.models.report import Report
    from app.models.user import User

    aid = own(corpus_rows, corpus, DASH)
    _withhold_from_members(test_client, corpus)

    async def go():
        async with async_session_maker() as db:
            ctx = {
                "db": db,
                "user": await db.get(User, corpus.cast.id("owner")),
                "report": await db.get(Report, corpus.ids["conv_three_dash"]),
                "organization": await db.get(Organization, corpus.cast.org_id),
            }
            return [e async for e in ArtifactSettingsTool().run_stream(
                {"artifact_id": aid, "publish": True, "visibility": "internal"}, ctx)]

    events = asyncio.run(go())
    out = events[-1].payload["output"]
    assert out["success"] is False and "organization" in out["error"], out
    assert _row(corpus_rows, "SELECT visibility, published_release_id FROM artifacts WHERE id = :a", a=aid) == {
        "visibility": "none", "published_release_id": None}


# ── Folders and projects open to the organization ───────────────────────

def _folder(test_client, corpus, person, name, parent=None):
    resp = test_client.post("/api/dashboard-folders", headers=as_(corpus, person),
                            json={"name": name, "parent_id": parent})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def _admin_org_folder_owner_may_edit(test_client, corpus):
    """A folder the admin opened to everyone, where the owner may add things."""
    fid = _folder(test_client, corpus, "admin", "לכולם")
    assert test_client.put(f"/api/dashboard-folders/{fid}/org-access", headers=as_(corpus, "admin"),
                           json={"org_access": "view"}).status_code == 200
    resp = test_client.put(f"/api/dashboard-folders/{fid}/shares", headers=as_(corpus, "admin"),
                           json={"shares": [{"user_id": corpus.cast.id("owner"), "role": "edit"}]})
    assert resp.status_code == 200, resp.text
    return fid


@pytest.mark.e2e
def test_a_folder_is_not_opened_to_the_organization_without_it(corpus, corpus_rows, test_client):
    _withhold_from_members(test_client, corpus)
    fid = _folder(test_client, corpus, "owner", "שלי")
    resp = test_client.put(f"/api/dashboard-folders/{fid}/org-access", headers=as_(corpus, "owner"),
                           json={"org_access": "view"})
    assert resp.status_code == 403, resp.text
    assert resp.json()["error_code"] == REFUSED


@pytest.mark.e2e
def test_nothing_goes_into_a_folder_open_to_the_organization_without_it(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    open_fid = _admin_org_folder_owner_may_edit(test_client, corpus)
    mine = _folder(test_client, corpus, "owner", "שלי")
    _withhold_from_members(test_client, corpus)

    # A dashboard moved in.
    resp = test_client.put(f"/api/artifacts/{aid}/folder", headers=as_(corpus, "owner"), json={"folder_id": open_fid})
    assert resp.status_code == 403, resp.text
    assert resp.json()["error_code"] == REFUSED
    assert test_client.get(f"/api/d/{aid}", headers=as_(corpus, "member")).status_code != 200
    # Its own folder moved under it (it would inherit the general access).
    resp = test_client.put(f"/api/dashboard-folders/{mine}/parent", headers=as_(corpus, "owner"),
                           json={"parent_id": open_fid})
    assert resp.status_code == 403, resp.text
    assert resp.json()["error_code"] == REFUSED
    # Into its own folder: fine.
    assert test_client.put(f"/api/artifacts/{aid}/folder", headers=as_(corpus, "owner"),
                           json={"folder_id": mine}).status_code == 200


@pytest.mark.e2e
def test_a_dashboard_already_org_wide_may_still_be_filed_there(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    assert share(test_client, corpus, aid, "internal").status_code == 200
    open_fid = _admin_org_folder_owner_may_edit(test_client, corpus)
    _withhold_from_members(test_client, corpus)
    resp = test_client.put(f"/api/artifacts/{aid}/folder", headers=as_(corpus, "owner"), json={"folder_id": open_fid})
    assert resp.status_code == 200, resp.text


@pytest.mark.e2e
def test_a_project_is_not_opened_to_the_organization_without_it(corpus, corpus_rows, test_client):
    _withhold_from_members(test_client, corpus)
    resp = test_client.post("/api/projects", headers=as_(corpus, "owner"), json={"name": "שלי"})
    assert resp.status_code == 200, resp.text
    pid = resp.json()["id"]
    resp = test_client.put(f"/api/projects/{pid}", headers=as_(corpus, "owner"), json={"access": "org"})
    assert resp.status_code == 403, resp.text
    assert resp.json()["error_code"] == REFUSED


@pytest.mark.e2e
def test_a_conversation_does_not_move_into_a_project_open_to_the_organization_without_it(
        corpus, corpus_rows, test_client):
    own(corpus_rows, corpus, DASH)
    resp = test_client.post("/api/projects", headers=as_(corpus, "admin"), json={"name": "לכולם"})
    assert resp.status_code == 200, resp.text
    pid = resp.json()["id"]
    assert test_client.put(f"/api/projects/{pid}", headers=as_(corpus, "admin"),
                           json={"access": "org"}).status_code == 200
    _withhold_from_members(test_client, corpus)
    rid = corpus.ids["conv_three_dash"]

    for call in (
        lambda: test_client.post("/api/reports/bulk/move", headers=as_(corpus, "owner"),
                                 json={"report_ids": [rid], "project_id": pid}),
        lambda: test_client.put(f"/api/reports/{rid}", headers=as_(corpus, "owner"), json={"project_id": pid}),
    ):
        resp = call()
        assert resp.status_code == 403, resp.text
        assert resp.json()["error_code"] == REFUSED
    assert _row(corpus_rows, "SELECT project_id FROM reports WHERE id = :r", r=rid)["project_id"] is None
