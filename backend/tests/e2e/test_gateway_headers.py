"""Gateway headers through the real connection API and database.

Only the remote side is simulated: the KMS Lighthouse mock (an in-process HTTP
server) also plays the API gateway in front of KMS. With
``STATE["required_headers"]`` set it answers 403 to any request that lacks
them, and KMS never sees that request.
"""
import asyncio
import json

import pytest

from tests.e2e.test_kms_lighthouse import (
    _BOB_FILES, _ROOT_FILES, _admin, _cfg, _file_ids, _member, _svc_userpass, _user_required_source,
)
from tests.unit.test_kms_lighthouse_client import kms, kms_server  # noqa: F401

pytestmark = pytest.mark.e2e

KEY = "gw-key-5b27e1"
ROUTE = "tenant-blue-88"
HEADERS = {"X-Api-Key": KEY, "X-Route": ROUTE}


def _gateway(kms, headers=HEADERS):
    kms["mock"].STATE["required_headers"] = dict(headers)


def _stored_config(connection_id):
    """The connection's config exactly as the database holds it. There is no API
    that returns the stored form (that is the point), so it is read directly."""
    async def read():
        from sqlalchemy import select

        from app.dependencies import async_session_maker
        from app.models.connection import Connection

        async with async_session_maker() as db:
            return (await db.execute(select(Connection.config).where(Connection.id == connection_id))).scalar_one()

    raw = asyncio.run(read())
    return raw if isinstance(raw, str) else json.dumps(raw)


def _test(test_client, conn_id, headers, **overrides):
    r = test_client.post(f"/api/connections/{conn_id}/test", json=overrides or None, headers=headers)
    assert r.status_code == 200, r.text
    return r


def test_a_connection_behind_a_gateway_works_and_never_gives_the_values_back(
    kms, test_client, create_user, login_user, whoami, create_connection, get_connection,
):
    token, org, headers = _admin(create_user, login_user, whoami)
    _gateway(kms)

    # Without the headers the gateway turns the test away, so the save is refused.
    refused = test_client.post("/api/connections", json={
        "name": "KMS no headers", "type": "kms_lighthouse", "config": _cfg(kms), "credentials": _svc_userpass(kms),
    }, headers=headers)
    assert refused.status_code == 400, refused.text
    assert kms["mock"].REQUEST_LOG == [], "nothing reached KMS"

    conn = create_connection(name="KMS behind gateway", type="kms_lighthouse",
                             config=_cfg(kms, gateway_headers=HEADERS), credentials=_svc_userpass(kms),
                             user_token=token, org_id=org)
    assert KEY not in json.dumps(conn) and ROUTE not in json.dumps(conn)

    details = get_connection(connection_id=conn["id"], user_token=token, org_id=org)
    assert details["config"]["gateway_headers"] == {"X-Api-Key": "", "X-Route": ""}
    assert KEY not in json.dumps(details) and ROUTE not in json.dumps(details)

    stored = _stored_config(conn["id"])
    assert set(json.loads(stored)["gateway_headers"]) == set(HEADERS)
    assert KEY not in stored and ROUTE not in stored, "the values are not readable in the database"

    assert _test(test_client, conn["id"], headers).json()["success"] is True
    assert kms["mock"].STATE["gateway_refused"] == 1, "only the save without headers was turned away"


def test_editing_keeps_a_value_left_blank_replaces_one_typed_and_removes_one_deleted(
    kms, test_client, create_user, login_user, whoami, create_connection, get_connection,
):
    token, org, headers = _admin(create_user, login_user, whoami)
    _gateway(kms)
    conn = create_connection(name="KMS edit", type="kms_lighthouse", config=_cfg(kms, gateway_headers=HEADERS),
                             credentials=_svc_userpass(kms), user_token=token, org_id=org)
    url = f"/api/connections/{conn['id']}"

    # What the edit form sends when the admin changes another setting: names, blank values.
    form = get_connection(connection_id=conn["id"], user_token=token, org_id=org)["config"]
    kept = test_client.put(url, json={"config": {**form, "max_results": 50}}, headers=headers)
    assert kept.status_code == 200, kept.text
    assert _test(test_client, conn["id"], headers).json()["success"] is True

    # The gateway key is rotated: the saved connection fails until the new value is typed.
    rotated = "gw-key-rotated-90aa"
    _gateway(kms, {**HEADERS, "X-Api-Key": rotated})
    assert _test(test_client, conn["id"], headers).json()["success"] is False
    # Test first, with the unsaved value and the other header left blank; then save.
    edit = {**form, "gateway_headers": {"X-Api-Key": rotated, "X-Route": ""}}
    trial = _test(test_client, conn["id"], headers, config=edit)
    assert trial.json()["success"] is True, trial.text
    saved = test_client.put(url, json={"config": edit}, headers=headers)
    assert saved.status_code == 200, saved.text
    assert rotated not in saved.text and rotated not in _stored_config(conn["id"])
    assert _test(test_client, conn["id"], headers).json()["success"] is True

    # Deleting a row removes the header: the gateway turns the connection away again.
    only_key = {**form, "gateway_headers": {"X-Api-Key": ""}}
    failing = _test(test_client, conn["id"], headers, config=only_key)
    assert failing.json()["success"] is False
    for secret in (rotated, ROUTE, KEY):
        assert secret not in failing.text
    removed = test_client.put(url, json={"config": {**form, "gateway_headers": {}}}, headers=headers)
    # The save re-tests the connection, and without its headers the gateway refuses it.
    assert removed.status_code == 400, removed.text
    after = get_connection(connection_id=conn["id"], user_token=token, org_id=org)["config"]
    assert set(after["gateway_headers"]) == set(HEADERS), "a refused save changes nothing"


def test_members_of_a_per_user_connection_pass_the_gateway_with_their_own_login(
    kms, test_client, create_user, login_user, whoami, create_data_source,
):
    """The headers belong to the connection, not to whoever signs in."""
    token, org, headers = _admin(create_user, login_user, whoami)
    _gateway(kms)
    ds = create_data_source(name="KMS per-user behind gateway", type="kms_lighthouse",
                            config=_cfg(kms, root_folder_id=10, gateway_headers=HEADERS),
                            credentials=_svc_userpass(kms), auth_policy="user_required", user_token=token, org_id=org)
    assert test_client.put(f"/api/data_sources/{ds['id']}", json={"is_public": True}, headers=headers).status_code == 200
    conn_id = test_client.get(f"/api/data_sources/{ds['id']}/connections", headers=headers).json()[0]["id"]
    stored = _stored_config(conn_id)
    assert KEY not in stored and ROUTE not in stored

    bob_h = _member(test_client, create_user, login_user, org, headers, "bob")
    login = {"auth_mode": "userpass", "credentials": {"username": "bob", "password": kms["mock"].USERS["bob"]["password"]}}
    saved = test_client.post(f"/api/connections/{conn_id}/my-credentials", json=login, headers=bob_h)
    assert saved.status_code == 200, saved.text
    files = f"/api/data_sources/{ds['id']}/connections/{conn_id}/files"
    assert _file_ids(test_client.get(files, headers=bob_h)) == _BOB_FILES
    assert _file_ids(test_client.get(files, headers=headers)) == _ROOT_FILES
    assert kms["mock"].STATE["gateway_refused"] == 0

    # A member who can use the connection but not manage it sees neither names nor values.
    seen = test_client.get(f"/api/connections/{conn_id}", headers=bob_h)
    assert KEY not in seen.text and ROUTE not in seen.text
    if seen.status_code == 200:
        assert not (seen.json().get("config") or {}).get("gateway_headers")


@pytest.mark.parametrize("bad, reason", [
    ({"Authorization": "Bearer other"}, "sign-in"),
    ({"X Api Key": "v"}, "name"),
    ({"X-Api-Key": ""}, "blank with nothing saved"),
    ({"X-Api-Key": "enc:v1:gAAAAABplanted"}, "a stored form sent from outside"),
])
def test_an_unusable_header_is_refused_before_anything_is_stored_or_sent(
    kms, test_client, create_user, login_user, whoami, bad, reason,
):
    token, org, headers = _admin(create_user, login_user, whoami)
    payload = {"name": f"KMS bad header ({reason})", "type": "kms_lighthouse",
               "config": _cfg(kms, gateway_headers=bad), "credentials": _svc_userpass(kms)}

    created = test_client.post("/api/connections", json=payload, headers=headers)
    assert created.status_code == 400, created.text
    assert created.json()["error_code"] == "connection.config_invalid", created.json()

    probe = test_client.post("/api/connections/test-params", json=payload, headers=headers)
    assert probe.status_code == 200 and probe.json()["success"] is False, probe.text
    assert kms["mock"].REQUEST_LOG == [] and kms["mock"].STATE["gateway_refused"] == 0, "no request was sent"
    listed = test_client.get("/api/connections", headers=headers).json()
    assert all(c["name"] != payload["name"] for c in listed)


def test_a_test_before_saving_uses_the_typed_values(kms, test_client, create_user, login_user, whoami):
    token, org, headers = _admin(create_user, login_user, whoami)
    _gateway(kms)
    payload = {"name": "KMS probe", "type": "kms_lighthouse", "credentials": _svc_userpass(kms)}

    wrong = "gw-key-wrong-3c1d"
    missed = test_client.post("/api/connections/test-params", headers=headers, json={
        **payload, "config": _cfg(kms, gateway_headers={**HEADERS, "X-Api-Key": wrong})})
    assert missed.status_code == 200 and missed.json()["success"] is False, missed.text
    assert wrong not in missed.text and ROUTE not in missed.text

    passed = test_client.post("/api/connections/test-params", headers=headers, json={
        **payload, "config": _cfg(kms, gateway_headers=HEADERS)})
    assert passed.status_code == 200 and passed.json()["success"] is True, passed.text
