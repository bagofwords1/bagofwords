"""The agent's artifact_settings tool: publish, share and schedule an artifact
of the current conversation, and hand back its link.

The contract: the tool can do what the user could do by hand in the Publish
and Share panels -- no more. Every change runs the real services (a real
publish run over the corpus's data source, the real sharing and settings
writes), so a reader's access to /d/{id} afterwards is the proof, not the
tool's own answer. On top of the UI it is scoped to the current conversation,
and its email subscription is self-only.
"""
import asyncio
import json
import uuid

import pytest
from sqlalchemy import text

from app.ai.tools.implementations.artifact_settings import ArtifactSettingsTool
from app.dependencies import async_session_maker
from app.models.organization import Organization
from app.models.report import Report
from app.models.user import User
from tests.e2e.dashboards.dashboard_setup import PUBLISHED, as_, own, publish, share

DASH = "conv_three_dash/dash_sales"
DECK = "conv_three_dash/deck"


@pytest.fixture(autouse=True)
def drawn(monkeypatch):
    """No browser for the thumbnail a publish draws afterwards."""
    from app.services.thumbnail_service import ThumbnailService
    from tests.fixtures.dashboard_corpus.kinds import TINY_PNG

    monkeypatch.setattr(ThumbnailService, "_build_thumbnail_html", lambda self, **kw: "{}")

    async def draw(self, artifact_id, html_content, mode="page"):
        (self.UPLOADS_DIR / f"{artifact_id}.png").write_bytes(TINY_PNG)
        return f"thumbnails/{artifact_id}.png"

    monkeypatch.setattr(ThumbnailService, "generate_thumbnail", draw)


def _rows(corpus_rows, sql, **params):
    with corpus_rows.engine.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params).mappings()]


def _run(corpus, person, report_key, tool_input):
    """Run the tool as the agent does: a real session, the real principal and
    conversation. Returns the final event's payload."""
    async def go():
        async with async_session_maker() as db:
            ctx = {
                "db": db,
                "user": await db.get(User, corpus.cast.id(person)),
                "report": await db.get(Report, corpus.ids[report_key]),
                "organization": await db.get(Organization, corpus.cast.org_id),
            }
            return [e async for e in ArtifactSettingsTool().run_stream(tool_input, ctx)]

    events = asyncio.run(go())
    assert events, "the tool produced no events"
    last = events[-1]
    assert last.type == "tool.end", (last.type, last.payload)  # refusals are answers, not crashes
    return last.payload["output"]


def _keep_release_files(corpus_rows, aid):
    for r in _rows(corpus_rows, "SELECT id FROM artifact_releases WHERE artifact_id = :a", a=aid):
        PUBLISHED.append(str(r["id"]))


def _subscribers(corpus_rows, aid):
    (row,) = _rows(corpus_rows, "SELECT notification_subscribers FROM artifacts WHERE id = :a", a=aid)
    value = row["notification_subscribers"]
    return (json.loads(value) if isinstance(value, str) else value) or []


@pytest.mark.e2e
def test_publish_share_and_schedule_make_a_link_that_works(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, DASH)
    assert test_client.get(f"/api/d/{aid}", headers=as_(corpus, "member")).status_code != 200

    out = _run(corpus, "owner", "conv_three_dash", {
        "artifact_id": aid, "publish": True, "visibility": "internal",
        "cron_schedule": "0 8 * * 1", "notify_me": True,
    })
    _keep_release_files(corpus_rows, aid)

    assert out["success"] is True, out
    assert out["published"] is True and out["publish_status"] == "ready"
    # The call waited for the publish: it says it is done, not "still running".
    assert any(c.startswith("published version") for c in out["changed"]), out["changed"]
    assert not any("still running" in n for n in out["notes"]), out["notes"]
    assert out["visibility"] == "internal"
    assert out["url"] and out["url"].endswith(f"/d/{aid}")
    assert out["cron_schedule"] == "0 8 * * 1" and out["notify_me"] is True
    # The proof is the reader's side: members open the link, strangers don't.
    assert test_client.get(f"/api/d/{aid}", headers=as_(corpus, "member")).status_code == 200
    assert test_client.get(f"/api/d/{aid}", headers=as_(corpus, "anonymous")).status_code in (401, 404)
    settings = test_client.get(f"/api/artifacts/{aid}/settings", headers=as_(corpus, "owner")).json()
    assert settings["cron_schedule"] == "0 8 * * 1"
    assert {"type": "user", "id": corpus.cast.id("owner")} in settings["notification_subscribers"]

    # Only artifact_id: a read that changes nothing and returns the same link.
    again = _run(corpus, "owner", "conv_three_dash", {"artifact_id": aid})
    assert again["success"] is True and again["changed"] == []
    assert again["url"] == out["url"] and again["visibility"] == "internal"


@pytest.mark.e2e
def test_a_version_id_resolves_to_its_artifact(corpus, corpus_rows, test_client):
    """The agent mostly holds a version id (create_artifact's artifact_id)."""
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    out = _run(corpus, "owner", "conv_three_dash", {"artifact_id": corpus.ids[f"{DASH}/v1"]})
    assert out["success"] is True and out["artifact_id"] == aid and out["published"] is True


@pytest.mark.e2e
def test_sharing_before_any_publish_says_to_publish(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, DASH)
    out = _run(corpus, "owner", "conv_three_dash", {"artifact_id": aid, "visibility": "internal"})
    assert out["success"] is False and "publish" in out["error"].lower()
    assert out["published"] is False and out["url"] is None
    assert test_client.get(f"/api/artifacts/{aid}/sharing", headers=as_(corpus, "owner")).json()["visibility"] == "none"


@pytest.mark.e2e
@pytest.mark.parametrize("person", ["member", "admin"])
def test_someone_without_the_capability_changes_nothing(corpus, corpus_rows, test_client, person):
    """Not the owner and not an editor: the same refusal the routes give,
    whatever the org role -- and nothing applied."""
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    assert share(test_client, corpus, aid, "internal").status_code == 200
    out = _run(corpus, person, "conv_three_dash", {
        "artifact_id": aid, "visibility": "public", "cron_schedule": "0 9 * * *", "notify_me": True})
    assert out["success"] is False and out["error"]
    sharing = test_client.get(f"/api/artifacts/{aid}/sharing", headers=as_(corpus, "owner")).json()
    assert sharing["visibility"] == "internal"
    settings = test_client.get(f"/api/artifacts/{aid}/settings", headers=as_(corpus, "owner")).json()
    assert settings["cron_schedule"] is None
    assert test_client.get(f"/api/d/{aid}", headers=as_(corpus, "anonymous")).status_code in (401, 404)


@pytest.mark.e2e
def test_public_follows_the_organization_switch(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    resp = test_client.put("/api/organization/settings", headers=as_(corpus, "admin"),
                           json={"config": {"allow_public_sharing": {"value": False}}})
    assert resp.status_code == 200, resp.text
    refused = _run(corpus, "owner", "conv_three_dash", {"artifact_id": aid, "visibility": "public"})
    assert refused["success"] is False and refused["visibility"] != "public"
    assert test_client.get(f"/api/d/{aid}", headers=as_(corpus, "anonymous")).status_code in (401, 404)

    resp = test_client.put("/api/organization/settings", headers=as_(corpus, "admin"),
                           json={"config": {"allow_public_sharing": {"value": True}}})
    assert resp.status_code == 200, resp.text
    out = _run(corpus, "owner", "conv_three_dash", {"artifact_id": aid, "visibility": "public"})
    assert out["success"] is True and out["visibility"] == "public"
    assert test_client.get(f"/api/d/{aid}", headers=as_(corpus, "anonymous")).status_code == 200


@pytest.mark.e2e
def test_only_artifacts_of_this_conversation(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    for foreign in (aid, str(uuid.uuid4())):
        out = _run(corpus, "owner", "conv_one_dash", {"artifact_id": foreign, "visibility": "public"})
        assert out["success"] is False and out["artifact_id"] is None
    assert test_client.get(f"/api/artifacts/{aid}/sharing", headers=as_(corpus, "owner")).json()["visibility"] != "public"


@pytest.mark.e2e
def test_notify_me_touches_only_my_own_subscription(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, DASH)
    publish(aid)
    other = {"type": "email", "address": "ops@corpus.com"}
    resp = test_client.put(f"/api/artifacts/{aid}/settings", headers=as_(corpus, "owner"),
                           json={"cron_schedule": "0 7 * * *", "notification_subscribers": [other]})
    assert resp.status_code == 200, resp.text
    me = {"type": "user", "id": corpus.cast.id("owner")}

    on = _run(corpus, "owner", "conv_three_dash", {"artifact_id": aid, "notify_me": True})
    assert on["success"] is True and on["notify_me"] is True
    subs = _subscribers(corpus_rows, aid)
    assert me in subs and any(s.get("address") == other["address"] for s in subs)

    off = _run(corpus, "owner", "conv_three_dash", {"artifact_id": aid, "notify_me": False})
    assert off["success"] is True and off["notify_me"] is False
    subs = _subscribers(corpus_rows, aid)
    assert me not in subs and any(s.get("address") == other["address"] for s in subs)


@pytest.mark.e2e
def test_a_deck_cannot_be_scheduled(corpus, corpus_rows, test_client):
    aid = own(corpus_rows, corpus, DECK)
    out = _run(corpus, "owner", "conv_three_dash", {"artifact_id": aid, "cron_schedule": "0 8 * * 1"})
    assert out["success"] is False and out["error"]
    assert out["cron_schedule"] is None
