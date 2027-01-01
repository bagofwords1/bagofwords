"""Real connection API/DB flow and agent tools for the SOLIDWORKS PDM connector.

Only PDM is simulated (tools/solidworks_pdm, a real HTTP server); the app is not patched:

    POST /api/connections | /api/data_sources (type solidworks_pdm)
      -> test / test-params / my-credentials (a member's login checked with PDM first)
      -> table indexing, live file browsing per member
"""
import json

import pytest

from tests.e2e.test_teamcenter import _admin, _file_ids, _member, _save
from tests.unit.test_solidworks_pdm_client import pdm_server, vault  # noqa: F401

pytestmark = pytest.mark.e2e


def _cfg(vault, **extra):
    return {"base_url": vault["base_url"], "vault": "Engineering", "allow_http": True, **extra}


def _creds(vault, user):
    return {"username": user, "password": vault["mock"].USERS[user]["password"]}


def _source(vault, test_client, create_data_source, token, org, headers, auth_policy="user_required"):
    ds = create_data_source(name="PDM vault", type="solidworks_pdm", config=_cfg(vault), auth_policy=auth_policy,
                            user_token=token, org_id=org, credentials=_creds(vault, "admin"))
    assert test_client.put(f"/api/data_sources/{ds['id']}", json={"is_public": True}, headers=headers).status_code == 200
    return ds["id"], test_client.get(f"/api/data_sources/{ds['id']}/connections", headers=headers).json()[0]["id"]


def test_connect_test_and_index_without_leaking_the_password(
    vault, test_client, create_user, login_user, whoami, create_data_source, get_connection,
    test_connection_connectivity, wait_for_connection_indexing, get_connection_tables,
):
    token, org, headers = _admin(create_user, login_user, whoami)
    _, conn_id = _source(vault, test_client, create_data_source, token, org, headers, auth_policy="system_only")
    stored = json.dumps(get_connection(connection_id=conn_id, user_token=token, org_id=org))
    assert vault["mock"].USERS["admin"]["password"] not in stored
    assert test_connection_connectivity(connection_id=conn_id, user_token=token, org_id=org)["success"] is True
    run = wait_for_connection_indexing(connection_id=conn_id, user_token=token, org_id=org)
    assert run is None or run["status"] == "completed", run
    listed = get_connection_tables(connection_id=conn_id, user_token=token, org_id=org)
    schema = listed.get("tables", listed) if isinstance(listed, dict) else listed
    assert {t["name"] for t in schema} >= {"files", "card_variables", "bom", "where_used", "history"}

    r = test_client.post("/api/connections/test-params", headers=headers, json={
        "name": "Bad", "type": "solidworks_pdm", "config": _cfg(vault),
        "credentials": {"username": "admin", "password": "wrong-pdm-3f"}})
    assert r.status_code == 200 and r.json()["success"] is False and "wrong-pdm-3f" not in r.text


def test_members_use_their_own_vault_user(
    vault, test_client, create_user, login_user, whoami, create_data_source,
):
    token, org, headers = _admin(create_user, login_user, whoami)
    ds_id, conn_id = _source(vault, test_client, create_data_source, token, org, headers)
    member = _member(test_client, create_user, login_user, org, headers, "jdoe")
    files = f"/api/data_sources/{ds_id}/connections/{conn_id}/files"

    refused = _save(test_client, conn_id, member, {"username": "jdoe", "password": "wrong-pdm-7c"})
    assert refused.status_code == 422, refused.text
    assert refused.json()["error_code"] == "connection.solidworks_pdm_login_rejected" and "wrong-pdm-7c" not in refused.text
    assert test_client.get(files, headers=member).json().get("connect_required") is True, "nothing was stored"

    saved = _save(test_client, conn_id, member, _creds(vault, "jdoe"))
    assert saved.status_code == 200 and saved.json()["identity"] == "jdoe", saved.text
    vault["mock"].REQUEST_LOG.clear()
    _file_ids(test_client.get(files, headers=member))
    assert {u for u, _, _ in vault["mock"].REQUEST_LOG if u} == {"jdoe"}
