"""KMS Lighthouse on the secret key sign-in: one organization-wide key, every member signed in by their own BOW email.

The connection has no shared identity, so it is per-user by construction and
nobody stores a credential: each call logs in to KMS as the person who makes it
(the documented hash login, POST /freshdesk/login). Only the KMS Lighthouse API
is simulated (tools/kms_lighthouse mock, in process); a mock user is reached by
the email registered for them in ``mock.EMAILS``.
"""
import asyncio
import uuid

import pytest

from tests.e2e.test_kms_lighthouse import _BOB_FILES, _ROOT_FILES, _admin, _file_ids, _invite
from app.data_sources.clients import kms_lighthouse_client as kc
from tests.unit.test_kms_lighthouse_client import kms, kms_server  # noqa: F401

_HASH_LOGIN = "/kms/lh/api/freshdesk/login"


def _config(kms, **extra):
    return {"base_url": kms["base_url"], "allow_http": True, "auth_type": "secret_key", "root_folder_id": 10, **extra}


def _key(kms):
    return {"secret_key": kms["mock"].SECRET_KEY}


def _source(kms, test_client, create_data_source, token, org, headers, **config):
    """A public KMS data source on the secret key; returns (data source id, connection id)."""
    ds = create_data_source(name=f"KMS by email {uuid.uuid4().hex[:6]}", type="kms_lighthouse",
                            config=_config(kms, **config), credentials=_key(kms), user_token=token, org_id=org)
    assert test_client.put(f"/api/data_sources/{ds['id']}", json={"is_public": True}, headers=headers).status_code == 200
    connections = test_client.get(f"/api/data_sources/{ds['id']}/connections", headers=headers).json()
    return ds["id"], connections[0]["id"]


def _member_as(kms, test_client, create_user, login_user, whoami, org, admin_headers, kms_user):
    """Invite a member and register their BOW email as ``kms_user`` in KMS (None: KMS has no such user)."""
    token, headers, _ = _invite(test_client, create_user, login_user, org, admin_headers, kms_user or "nobody")
    email = whoami(token)["email"]
    if kms_user:
        kms["mock"].EMAILS[email] = kms_user
    return headers, email


def _status(test_client, ds_id, headers):
    source = test_client.get(f"/api/data_sources/{ds_id}", headers=headers)
    assert source.status_code == 200, source.text
    return source.json()["connections"][0]["user_status"]


def _hash_logins(kms):
    return [entry["email"] for entry in kms["mock"].STATE["hash_logins"]]


@pytest.mark.e2e
def test_the_connection_is_per_user_whatever_the_form_sent_and_never_echoes_the_key(
    kms, test_client, create_user, login_user, whoami, create_connection, get_connection,
):
    token, org, headers = _admin(create_user, login_user, whoami)
    # Sent as a shared connection: a secret key has no shared identity to run as.
    created = create_connection(name="KMS key", type="kms_lighthouse", config=_config(kms), credentials=_key(kms),
                                auth_policy="system_only", user_token=token, org_id=org)
    saved = get_connection(connection_id=created["id"], user_token=token, org_id=org)
    assert saved["auth_policy"] == "user_required"
    assert saved["allowed_user_auth_modes"] == ["member_email"]
    assert kms["mock"].SECRET_KEY not in str(saved)

    # Leaving the variant for a shared login drops the mode, so nobody is "signed in by email" with a shared token.
    token_value = next(t for t, user in kms["mock"].TOKENS.items() if user == "svc")
    r = test_client.put(f"/api/connections/{created['id']}", headers=headers, json={
        "config": {**_config(kms), "auth_type": "token"}, "credentials": {"api_token": token_value},
        "auth_policy": "system_only"})
    assert r.status_code == 200, r.text
    changed = get_connection(connection_id=created["id"], user_token=token, org_id=org)
    assert changed["auth_policy"] == "system_only"
    assert "member_email" not in (changed["allowed_user_auth_modes"] or [])


@pytest.mark.e2e
def test_each_member_reads_as_the_kms_user_with_their_own_email_and_saves_nothing(
    kms, test_client, create_user, login_user, whoami, create_data_source,
):
    token, org, headers = _admin(create_user, login_user, whoami)
    ds_id, conn_id = _source(kms, test_client, create_data_source, token, org, headers)
    files = f"/api/data_sources/{ds_id}/connections/{conn_id}/files"
    bob_h, bob_email = _member_as(kms, test_client, create_user, login_user, whoami, org, headers, "bob")
    alice_h, alice_email = _member_as(kms, test_client, create_user, login_user, whoami, org, headers, "alice")

    # Nothing to connect: a member is usable from the start, as themselves.
    for member_h, email in ((bob_h, bob_email), (alice_h, alice_email)):
        status = _status(test_client, ds_id, member_h)
        assert status["has_user_credentials"] is True and status["effective_auth"] == "user", status
        assert status["auth_mode"] == "member_email" and status["account_identity"] == email, status

    assert _file_ids(test_client.get(files, headers=bob_h)) == _BOB_FILES
    assert _file_ids(test_client.get(files, headers=alice_h)) == _ROOT_FILES
    assert set(_hash_logins(kms)) == {bob_email, alice_email}
    # Every KMS call ran as the member who made it; no other identity was ever used.
    assert {user for user, _, _ in kms["mock"].REQUEST_LOG} == {"bob", "alice"}

    # The token is reused: more reads log nobody in again.
    logins = kms["mock"].STATE["login_count"]
    for _ in range(3):
        assert _file_ids(test_client.get(files, headers=bob_h)) == _BOB_FILES
    assert kms["mock"].STATE["login_count"] == logins

    # A member cannot store a credential of their own on such a connection.
    r = test_client.post(f"/api/connections/{conn_id}/my-credentials", headers=bob_h,
                         json={"auth_mode": "secret_key", "credentials": _key(kms)})
    assert r.status_code >= 400, r.text


@pytest.mark.e2e
def test_a_member_kms_does_not_know_reads_nothing_and_is_told_so(
    kms, test_client, create_user, login_user, whoami, create_data_source,
):
    token, org, headers = _admin(create_user, login_user, whoami)
    ds_id, conn_id = _source(kms, test_client, create_data_source, token, org, headers)
    files = f"/api/data_sources/{ds_id}/connections/{conn_id}/files"
    stranger_h, stranger_email = _member_as(kms, test_client, create_user, login_user, whoami, org, headers, None)

    check = test_client.post(f"/api/connections/{conn_id}/test-my-credentials", headers=stranger_h)
    assert check.status_code == 200, check.text
    assert check.json()["success"] is False, check.json()
    assert kms["mock"].SECRET_KEY not in check.text

    status = _status(test_client, ds_id, stranger_h)
    assert status["has_user_credentials"] is False and status["effective_auth"] == "none", status
    assert status["connection"] == "offline" and status["account_identity"] == stranger_email, status

    listing = test_client.get(files, headers=stranger_h)
    assert not (listing.status_code == 200 and listing.json().get("files")), listing.text
    # Only the stranger's own email was ever tried: no fallback to another account.
    assert set(_hash_logins(kms)) == {stranger_email}
    assert {user for user, _, _ in kms["mock"].REQUEST_LOG} == {None}

    # Once KMS knows the email, a new check connects them without an administrator.
    kms["mock"].EMAILS[stranger_email] = "bob"
    from app.data_sources.clients import kms_lighthouse_client as kc
    kc.clear_session_cache()    # the five-minute pause after a refused sign-in is process state
    check = test_client.post(f"/api/connections/{conn_id}/test-my-credentials", headers=stranger_h)
    assert check.json()["success"] is True, check.json()
    status = _status(test_client, ds_id, stranger_h)
    assert status["has_user_credentials"] is True and status["connection"] == "success", status
    assert _file_ids(test_client.get(files, headers=stranger_h)) == _BOB_FILES


@pytest.mark.e2e
def test_the_form_test_runs_as_the_admin_with_one_login_and_names_what_to_change(
    kms, test_client, create_user, login_user, whoami,
):
    token, org, headers = _admin(create_user, login_user, whoami)
    admin_email = whoami(token)["email"]
    kms["mock"].EMAILS[admin_email] = "alice"
    kms["mock"].STATE["token_placement"] = "url"      # this tenant takes the token in the URL

    def run(secret, **config):
        r = test_client.post("/api/connections/test-params", headers=headers, json={
            "name": "KMS", "type": "kms_lighthouse", "config": _config(kms, **config),
            "credentials": {"secret_key": secret}, "auth_policy": "user_required"})
        assert r.status_code == 200, r.text
        assert kms["mock"].SECRET_KEY not in r.text and secret not in r.text
        return r.json()

    wrong_key = run("not-the-key-" + uuid.uuid4().hex, token_placement="url")
    assert wrong_key["success"] is False, wrong_key
    # One login per test, as the admin who ran it.
    assert _hash_logins(kms) == [admin_email]

    # The right key, the token sent the wrong way: KMS signs the admin in, then refuses the token.
    header = run(kms["mock"].SECRET_KEY)
    assert header["success"] is False and "Send token as" in header["message"], header

    right = run(kms["mock"].SECRET_KEY, token_placement="url")
    assert right["success"] is True, right


@pytest.mark.e2e
def test_an_admin_kms_does_not_know_can_still_save_and_a_member_then_proves_the_key(
    kms, test_client, create_user, login_user, whoami,
):
    """The person setting the connection up (say, DevOps) need not have a KMS user of their own."""
    token, org, headers = _admin(create_user, login_user, whoami)
    assert whoami(token)["email"] not in kms["mock"].EMAILS

    def form_test(base_url=None, path="/api/data_sources/test_connection"):
        config = _config(kms) if base_url is None else {**_config(kms), "base_url": base_url}
        r = test_client.post(path, headers=headers, json={
            "name": "KMS", "type": "kms_lighthouse", "config": config, "credentials": _key(kms),
            "auth_policy": "user_required", "is_public": True})
        assert r.status_code == 200, r.text
        assert kms["mock"].SECRET_KEY not in r.text
        return r.json()

    # KMS answered and refused this one email: not a pass, but the form may save.
    for path in ("/api/data_sources/test_connection", "/api/connections/test-params"):
        kc.clear_session_cache()
        refused = form_test(path=path)
        assert refused["success"] is False and refused["connectivity"] is True, refused
        assert refused["member_refused"] is True, refused
    # Nothing answering as KMS is still a failure the form does not save.
    for dead in ("http://127.0.0.1:9", kms["base_url"] + "/not-kms"):
        unreachable = form_test(dead)
        assert unreachable["success"] is False and not unreachable.get("connectivity"), unreachable
        assert "member_refused" not in unreachable

    saved = test_client.post("/api/connections", headers=headers, json={
        "name": f"KMS saved by devops {uuid.uuid4().hex[:6]}", "type": "kms_lighthouse", "config": _config(kms),
        "credentials": _key(kms), "auth_policy": "user_required"})
    assert saved.status_code == 200, saved.text
    conn_id = saved.json()["id"]
    assert saved.json()["allowed_user_auth_modes"] == ["member_email"]

    # The saved connection's own test tells the same admin the same thing.
    again = test_client.post(f"/api/connections/{conn_id}/test", headers=headers, json={}).json()
    assert again["success"] is False and again["connectivity"] is True and again["member_refused"] is True, again

    # A member KMS knows confirms the key with Check access.
    bob_h, bob_email = _member_as(kms, test_client, create_user, login_user, whoami, org, headers, "bob")

    # Or the admin names an email for one test: it signs in as that person, and nothing keeps the email.
    kc.clear_session_cache()
    kms["mock"].STATE["hash_logins"].clear()
    as_bob = test_client.post("/api/data_sources/test_connection", headers=headers, json={
        "name": "KMS", "type": "kms_lighthouse", "config": _config(kms), "credentials": _key(kms),
        "auth_policy": "user_required", "is_public": True, "test_as_email": f"  {bob_email} "}).json()
    assert as_bob["success"] is True and f"as {bob_email}." in as_bob["message"], as_bob
    saved_as_bob = test_client.post(f"/api/connections/{conn_id}/test", headers=headers,
                                    json={"test_as_email": bob_email}).json()
    assert saved_as_bob["success"] is True and saved_as_bob["member_refused"] is False, saved_as_bob
    assert _hash_logins(kms) == [bob_email, bob_email]
    stranger = test_client.post(f"/api/connections/{conn_id}/test", headers=headers,
                                json={"test_as_email": "stranger@example.com"}).json()
    assert stranger["success"] is False and stranger["member_refused"] is True, stranger
    bad = test_client.post(f"/api/connections/{conn_id}/test", headers=headers, json={"test_as_email": "not an email"})
    assert bad.status_code == 400 or bad.json()["success"] is False, bad.text
    assert _hash_logins(kms)[-1] == "stranger@example.com", "an invalid address is never sent to KMS"
    stored = test_client.get(f"/api/connections/{conn_id}", headers=headers)
    assert stored.status_code == 200 and bob_email not in stored.text and "test_as_email" not in stored.text
    # A member cannot borrow it: the test routes are an admin's.
    member_try = test_client.post(f"/api/connections/{conn_id}/test", headers=bob_h,
                                  json={"test_as_email": "alice@example.com"})
    assert member_try.status_code == 403, member_try.text
    ds = test_client.post("/api/data_sources", headers=headers, json={
        "name": f"KMS agent {uuid.uuid4().hex[:6]}", "connection_ids": [conn_id], "is_public": True})
    assert ds.status_code == 200, ds.text
    check = test_client.post(f"/api/connections/{conn_id}/test-my-credentials", headers=bob_h, json={})
    assert check.status_code == 200 and check.json()["success"] is True, check.text
    files = f"/api/data_sources/{ds.json()['id']}/connections/{conn_id}/files"
    assert _file_ids(test_client.get(files, headers=bob_h)) == _BOB_FILES


@pytest.mark.e2e
def test_a_member_can_sign_out_and_in_again_and_nothing_is_read_for_them_in_between(
    kms, test_client, create_user, login_user, whoami, create_data_source, wait_for_connection_indexing,
):
    token, org, headers = _admin(create_user, login_user, whoami)
    ds_id, conn_id = _source(kms, test_client, create_data_source, token, org, headers, index_mode="metadata")
    files = f"/api/data_sources/{ds_id}/connections/{conn_id}/files"
    mine = f"/api/connections/{conn_id}/my-credentials"
    check = f"/api/connections/{conn_id}/test-my-credentials"
    bob_h, bob_email = _member_as(kms, test_client, create_user, login_user, whoami, org, headers, "bob")
    alice_h, _ = _member_as(kms, test_client, create_user, login_user, whoami, org, headers, "alice")
    bob_token = bob_h["Authorization"].split()[-1]

    _own_list(test_client, wait_for_connection_indexing, conn_id, bob_token, org)
    assert asyncio.run(_own_rows(conn_id, whoami(bob_token)["id"])) == 2
    assert _status(test_client, ds_id, bob_h)["connection"] == "success"

    out = test_client.delete(mine, headers=bob_h)
    assert out.status_code == 200, out.text
    status = _status(test_client, ds_id, bob_h)
    assert status["has_user_credentials"] is False and status["effective_auth"] == "none", status
    assert status["connection"] == "not_connected" and status["account_identity"] == bob_email, status

    # Signed out: KMS is not called for Bob at all, by a read or by a build in advance.
    logins, calls = _hash_logins(kms).count(bob_email), len(kms["mock"].REQUEST_LOG)
    refused = test_client.get(files, headers=bob_h)
    # The standard "sign in needed" answer: no files, and the UI offers Sign in.
    assert refused.status_code == 200 and refused.json()["connect_required"] is True, refused.text[:600]
    assert refused.json()["files"] == []
    asyncio.run(_build_all(conn_id))
    assert _hash_logins(kms).count(bob_email) == logins
    assert [u for u, _, _ in kms["mock"].REQUEST_LOG[calls:] if u == "bob"] == []
    # Their own file list went with the sign-out, and nobody else is affected.
    assert asyncio.run(_own_rows(conn_id, whoami(bob_token)["id"])) == 0
    assert _file_ids(test_client.get(files, headers=alice_h)) == _ROOT_FILES
    assert _status(test_client, ds_id, bob_h)["connection"] == "not_connected", "a background run does not sign them in"

    # Sign in again: one press, no form, a fresh login.
    back = test_client.post(check, headers=bob_h, json={})
    assert back.status_code == 200 and back.json()["success"] is True, back.text
    assert _hash_logins(kms).count(bob_email) == logins + 1, "the old token was dropped at sign-out"
    assert _status(test_client, ds_id, bob_h)["connection"] == "success"
    assert _file_ids(test_client.get(files, headers=bob_h)) == _BOB_FILES

    # A member KMS does not know can sign out and in too; signing in tells them why it fails.
    nobody_h, _ = _member_as(kms, test_client, create_user, login_user, whoami, org, headers, None)
    assert test_client.delete(mine, headers=nobody_h).status_code == 200
    assert _status(test_client, ds_id, nobody_h)["connection"] == "not_connected"
    again = test_client.post(check, headers=nobody_h, json={}).json()
    assert again["success"] is False and "did not accept the sign-in" in again["message"], again
    assert _status(test_client, ds_id, nobody_h)["connection"] == "offline"


async def _build_all(conn_id):
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from app.dependencies import async_session_maker
    from app.models.connection import Connection
    from app.services.member_file_lists import build_member_file_lists

    async with async_session_maker() as db:
        connection = (await db.execute(
            select(Connection).options(selectinload(Connection.data_sources)).where(Connection.id == conn_id)
        )).scalar_one()
        return await build_member_file_lists(db, connection)


async def _own_rows(conn_id, user_id):
    from sqlalchemy import func, select

    from app.dependencies import async_session_maker
    from app.models.user_data_source_overlay import UserDataSourceTable

    async with async_session_maker() as db:
        return (await db.execute(select(func.count()).select_from(UserDataSourceTable).where(
            UserDataSourceTable.connection_id == conn_id, UserDataSourceTable.user_id == user_id))).scalar()


# --- each member's own file list (index_mode="metadata") ---

def _own_list(test_client, wait_for_connection_indexing, conn_id, token, org):
    """Run an access check as the member (it starts their file list) and wait for the build."""
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": org}
    check = test_client.post(f"/api/connections/{conn_id}/test-my-credentials", headers=headers)
    assert check.status_code == 200 and check.json()["success"] is True, check.text
    run = wait_for_connection_indexing(connection_id=conn_id, user_token=token, org_id=org)
    assert run is not None and run["status"] == "completed", run
    return run


async def _list_as(email, ds_id, conn_id, report_id, args=None):
    """list_files as the planner runs it for the member with ``email``."""
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from app.ai.tools.implementations.list_files import ListFilesTool
    from app.dependencies import async_session_maker
    from app.models.data_source import DataSource
    from app.models.organization import Organization
    from app.models.report import Report
    from app.models.user import User

    async with async_session_maker() as db:
        report = (await db.execute(
            select(Report).where(Report.id == report_id)
            .options(selectinload(Report.data_sources).selectinload(DataSource.connections))
        )).scalar_one()
        org = await db.get(Organization, report.organization_id)
        user = (await db.execute(select(User).where(User.email == email))).scalar_one()
        ctx = {"db": db, "organization": org, "user": user, "report": report}
        last = None
        async for event in ListFilesTool().run_stream({"connection_id": conn_id, **(args or {})}, ctx):
            last = event
        return last.payload["output"]


@pytest.mark.e2e
def test_each_member_gets_a_file_list_of_their_own_and_the_list_tool_serves_it(
    kms, test_client, create_user, login_user, whoami, create_data_source, create_report, wait_for_connection_indexing,
):
    token, org, headers = _admin(create_user, login_user, whoami)
    ds_id, conn_id = _source(kms, test_client, create_data_source, token, org, headers, index_mode="metadata")
    members = {}
    for kms_user in ("bob", "alice"):
        member_token, member_h, _ = _invite(test_client, create_user, login_user, org, headers, kms_user)
        email = whoami(member_token)["email"]
        kms["mock"].EMAILS[email] = kms_user
        run = _own_list(test_client, wait_for_connection_indexing, conn_id, member_token, org)
        members[kms_user] = (member_token, email, run)

    # Each list holds what THAT person sees in KMS, built by a run of their own.
    assert members["bob"][2]["stats"]["table_count"] == len(_BOB_FILES), members["bob"][2]
    assert members["alice"][2]["stats"]["table_count"] == len(_ROOT_FILES), members["alice"][2]

    for kms_user, expected in (("bob", _BOB_FILES), ("alice", _ROOT_FILES)):
        member_token, email, _ = members[kms_user]
        report = create_report(title=f"KMS {kms_user}", user_token=member_token, org_id=org, data_sources=[ds_id])
        kms["mock"].REQUEST_LOG.clear()
        listed = asyncio.run(_list_as(email, ds_id, conn_id, report["id"]))
        assert {f["id"] for f in listed["files"]} == expected, listed
        # Served from the member's own list: no KMS call at all, and never another person's entries.
        assert kms["mock"].REQUEST_LOG == [], kms["mock"].REQUEST_LOG
        assert listed.get("source") == "catalog", listed

        # Asked for live, the same person's KMS answers, with the same files.
        live = asyncio.run(_list_as(email, ds_id, conn_id, report["id"], {"source": "live"}))
        assert {f["id"] for f in live["files"]} == expected, live
        assert {user for user, _, _ in kms["mock"].REQUEST_LOG} == {kms_user}


@pytest.mark.e2e
def test_the_nightly_sweep_builds_every_members_list_only_where_it_was_asked_for(
    kms, test_client, create_user, login_user, whoami, create_data_source, wait_for_connection_indexing,
):
    from app.services.member_file_lists import build_due_member_file_lists

    token, org, headers = _admin(create_user, login_user, whoami)
    kms["mock"].EMAILS[whoami(token)["email"]] = "alice"
    nightly_ds, nightly = _source(kms, test_client, create_data_source, token, org, headers,
                                  index_mode="metadata", catalog_build="nightly")
    lazy_ds, lazy = _source(kms, test_client, create_data_source, token, org, headers, index_mode="metadata")
    bob_token, bob_h, _ = _invite(test_client, create_user, login_user, org, headers, "bob")
    kms["mock"].EMAILS[whoami(bob_token)["email"]] = "bob"

    # Outside the organization's night nothing is started, whatever the setting.
    assert asyncio.run(build_due_member_file_lists(night_hours=range(0))) == 0
    # At night: one build per member, on the connection set to build in advance, and nobody was asked to do a thing.
    assert asyncio.run(build_due_member_file_lists(night_hours=range(24))) == 2
    for member_token, expected in ((bob_token, _BOB_FILES), (token, _ROOT_FILES)):
        run = wait_for_connection_indexing(connection_id=nightly, user_token=member_token, org_id=org)
        assert run["status"] == "completed" and run["stats"]["table_count"] == len(expected), run
    assert test_client.get(f"/api/connections/{lazy}/indexing?scope=user", headers=bob_h).status_code == 404

    # The member shows as connected without having opened anything.
    status = test_client.get(f"/api/data_sources/{nightly_ds}", headers=bob_h).json()["connections"][0]["user_status"]
    assert status["connection"] == "success" and status["has_user_credentials"] is True, status
    # A second tick the same night starts nothing: every list is fresh.
    assert asyncio.run(build_due_member_file_lists(night_hours=range(24))) == 0


@pytest.mark.e2e
def test_an_unverified_email_names_nobody_and_the_token_setting_can_change_without_the_key(
    kms, test_client, create_user, login_user, whoami, create_data_source,
):
    token, org, headers = _admin(create_user, login_user, whoami)
    ds_id, conn_id = _source(kms, test_client, create_data_source, token, org, headers)
    files = f"/api/data_sources/{ds_id}/connections/{conn_id}/files"
    bob_h, bob_email = _member_as(kms, test_client, create_user, login_user, whoami, org, headers, "bob")
    assert _file_ids(test_client.get(files, headers=bob_h)) == _BOB_FILES

    # The tenant turns out to take the token in the URL: an admin changes that, and the saved key stays.
    kms["mock"].STATE["token_placement"] = "url"
    listing = test_client.get(files, headers=bob_h)
    assert not (listing.status_code == 200 and listing.json().get("files")), listing.text
    r = test_client.put(f"/api/connections/{conn_id}", headers=headers,
                        json={"config": _config(kms, token_placement="url")})
    assert r.status_code == 200, r.text
    assert _file_ids(test_client.get(files, headers=bob_h)) == _BOB_FILES
    assert kms["mock"].STATE["hash_logins"][-1]["email"] == bob_email

    # An email nobody verified cannot name a KMS user. The API has no way to
    # un-verify a user, so the flag is cleared in the database.
    async def unverify():
        from sqlalchemy import update

        from app.dependencies import async_session_maker
        from app.models.user import User
        async with async_session_maker() as db:
            await db.execute(update(User).where(User.email == bob_email).values(is_verified=False))
            await db.commit()
    asyncio.run(unverify())
    logins = kms["mock"].STATE["login_count"]
    kms["mock"].expire_sessions()
    listing = test_client.get(files, headers=bob_h)
    assert not (listing.status_code == 200 and listing.json().get("files")), listing.text
    status = _status(test_client, ds_id, bob_h)
    assert status["has_user_credentials"] is False and status["effective_auth"] == "none", status
    assert kms["mock"].STATE["login_count"] == logins, "no login is sent for an email that is not verified"
