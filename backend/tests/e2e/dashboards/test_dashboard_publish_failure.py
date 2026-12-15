"""Publishing does not fail on what it can do without, and when it does fail
on something unexpected it says where and why.

- A thumbnail is only a card's picture: a disk, volume or object storage that
  refuses its copy leaves the release without one; the publish goes on.
- A personal OAuth connection whose refresh the provider refuses does not
  crash the publish.
- Anything else unexpected answers dashboard.publish_failed with the step it
  stopped at and the kind of error -- never the error's message, which can
  carry paths, hosts or values -- and leaves nothing half published. The
  publisher of a self-hosted install often cannot read the server log.
"""
import errno
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from tests.e2e.dashboards.dashboard_setup import PUBLISHED, as_, own

PAGE = "thumbnail/dash"  # a dashboard whose version has a thumbnail on disk
SECRET = "bucket-7f3a.internal"  # what a raw error message might quote


def _storage_refused(*args, **kwargs):
    from app.services.storage import StorageError

    raise StorageError(f"upload to {SECRET} refused: AccessDenied")


def _disk_full(*args, **kwargs):
    raise OSError(errno.ENOSPC, f"No space left on device: '/data/{SECRET}/x.png'")


def _no_chmod(*args, **kwargs):
    raise PermissionError(errno.EPERM, "Operation not permitted")


def _post(test_client, corpus, aid):
    resp = test_client.post(f"/api/artifacts/{aid}/publish", headers=as_(corpus, "owner"))
    if resp.status_code == 202:
        PUBLISHED.append(resp.json()["latest"]["id"])  # its files are removed after the test
    return resp


def _releases(corpus_rows, aid) -> list:
    with corpus_rows.engine.connect() as conn:
        return [dict(r) for r in conn.execute(
            text("SELECT id, status, thumbnail_path FROM artifact_releases WHERE artifact_id = :a"),
            {"a": aid}).mappings()]


@pytest.mark.e2e
@pytest.mark.parametrize("target, fail, keeps_thumbnail", [
    ("app.services.storage.persist", _storage_refused, False),
    ("shutil.copyfile", _disk_full, False),
    # A volume that takes writes but refuses chmod/utime (some network shares):
    # the thumbnail's content still copies.
    ("os.chmod", _no_chmod, True),
    ("os.utime", _no_chmod, True),
], ids=["storage-refused", "disk-full", "no-chmod", "no-utime"])
def test_a_thumbnail_that_cannot_be_copied_does_not_stop_the_publish(
        corpus, corpus_rows, test_client, monkeypatch, target, fail, keeps_thumbnail):
    monkeypatch.setattr("app.core.fire_and_forget.spawn", lambda job: job.close())  # no background run
    aid = own(corpus_rows, corpus, PAGE)

    with monkeypatch.context() as broken:
        broken.setattr(target, fail)
        resp = _post(test_client, corpus, aid)

    assert resp.status_code == 202, resp.text
    (release,) = _releases(corpus_rows, aid)
    assert release["status"] == "publishing"
    assert bool(release["thumbnail_path"]) is keeps_thumbnail


@pytest.mark.e2e
def test_a_failed_publish_names_the_step_and_the_kind_of_error_and_publishes_nothing(
        corpus, corpus_rows, test_client, monkeypatch):
    monkeypatch.setattr("app.core.fire_and_forget.spawn", lambda job: job.close())  # no background run
    aid = own(corpus_rows, corpus, PAGE)

    def bug(*args, **kwargs):
        raise KeyError(f"/data/{SECRET}/content")

    # A defect of our own, not a boundary: what this behavior is for is the
    # error nobody planned for, so it is planted in a copy step.
    with monkeypatch.context() as broken:
        broken.setattr("app.services.dashboard_copy.remap_ids", bug)
        resp = _post(test_client, corpus, aid)

    assert resp.status_code == 500, resp.text
    body = resp.json()
    assert body["error_code"] == "dashboard.publish_failed"
    assert body["params"]["stage"] == "copy_content"
    assert body["params"]["reason"] == "KeyError"
    assert SECRET not in resp.text  # the kind of error, never its message

    # Nothing half published: no release row is left, and nothing went live.
    assert _releases(corpus_rows, aid) == []
    with corpus_rows.engine.connect() as conn:
        live = conn.execute(text("SELECT published_release_id FROM artifacts WHERE id = :a"), {"a": aid}).scalar()
    assert live is None

    # Once the cause is gone, the same dashboard publishes.
    again = _post(test_client, corpus, aid)
    assert again.status_code == 202, again.text
    assert [r["status"] for r in _releases(corpus_rows, aid)] == ["publishing"]


def _sign_in(corpus_rows, aid, *, expires_in: timedelta) -> None:
    """The owner's own OAuth sign-in on the dashboard's personal (user_required)
    connection, its access token expiring `expires_in` from now. Written
    directly: a sign-in needs the provider's authorization-code redirect."""
    from app.models.user_connection_credentials import UserConnectionCredentials

    with corpus_rows.engine.connect() as conn:
        owner = conn.execute(text("SELECT r.user_id FROM reports r JOIN artifacts a ON a.report_id = r.id "
                                  "WHERE a.id = :a"), {"a": aid}).scalar()
        cid, org = conn.execute(text(
            "SELECT id, organization_id FROM connections WHERE auth_policy = 'user_required'")).one()
    row = UserConnectionCredentials()
    row.encrypt_credentials({"access_token": f"at-{uuid.uuid4().hex}", "refresh_token": f"rt-{uuid.uuid4().hex}",
                             "expires_at": (datetime.now(UTC) + expires_in).isoformat()})
    corpus_rows.insert("user_connection_credentials", connection_id=cid, user_id=owner, organization_id=org,
                       auth_mode="oauth", encrypted_credentials=row.encrypted_credentials,
                       is_active=True, is_primary=True)


@pytest.mark.e2e
@pytest.mark.parametrize("expired_since", [timedelta(minutes=1), timedelta(days=3)], ids=["just-expired", "long-expired"])
def test_a_token_the_provider_will_not_refresh_does_not_break_publishing(
        corpus, corpus_rows, test_client, monkeypatch, expired_since):
    """A personal connection whose access token has expired and whose provider
    refuses the refresh (revoked, expired refresh token, outage) must not
    crash the publish: before the fix the failed refresh rolled back the
    publish's own session and its next read raised MissingGreenlet (500)."""
    monkeypatch.setattr("app.core.fire_and_forget.spawn", lambda job: job.close())

    async def provider_refuses(params, refresh_token):  # the identity provider, a boundary
        raise ValueError("invalid_grant")

    monkeypatch.setattr("app.services.connection_oauth_service.refresh_access_token", provider_refuses)
    aid = own(corpus_rows, corpus, "user_required/dash")
    _sign_in(corpus_rows, aid, expires_in=-expired_since)

    resp = _post(test_client, corpus, aid)

    assert resp.status_code != 500, resp.text
    assert resp.status_code == 202, resp.text  # building a client runs no query: the run reports what fails


@pytest.mark.e2e
def test_a_refusal_keeps_its_own_error(corpus, corpus_rows, test_client, monkeypatch):
    """Expected refusals (here: one already publishing) are not turned into
    publish_failed: they keep their own code and status."""
    monkeypatch.setattr("app.core.fire_and_forget.spawn", lambda job: job.close())
    aid = own(corpus_rows, corpus, PAGE)

    assert _post(test_client, corpus, aid).status_code == 202
    second = _post(test_client, corpus, aid)
    assert second.status_code == 409, second.text
    assert second.json()["error_code"] == "dashboard.publish_in_progress"
