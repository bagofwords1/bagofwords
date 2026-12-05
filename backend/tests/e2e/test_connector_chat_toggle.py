"""Per-user on/off switch for a personal connector in the chat composer.

Contract:
  * ``GET /data_sources/active`` reports ``chat_enabled`` for connectors
    (default True) and ``None`` for agents — the toggle does not apply to them.
  * ``PUT /data_sources/{id}/chat-preference`` remembers the choice per user +
    workspace; the active list reflects it on the next read, and it survives
    across requests (persistence). The toggle is rejected on an agent.
  * At run time the choice is enforced: a connector switched OFF is dropped from
    the run's working set (``resolve_run_agents``), so it contributes no client,
    context or tool definitions. An agent is never dropped, and one user's
    choice never affects another's.

The connector is seeded as a sqlite data source whose ``kind`` is then forced to
"connector" (and one connection to ``user_required``) directly in the DB: the
API path that produces a real personal connector needs a live MCP server, which
this behavioral test does not. Everything else runs through the real routes,
services and DB. Async DB access uses ``asyncio.run`` like the other e2e tests
(e.g. test_mcp_dynamic_params).

Run:
    cd backend
    TESTING=true uv run pytest tests/e2e/test_connector_chat_toggle.py -v
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import tempfile
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

pytestmark = pytest.mark.e2e


def _bootstrap(create_user, login_user, whoami):
    user = create_user()
    token = login_user(user["email"], user["password"])
    me = whoami(token)
    org_id = me["organizations"][0]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": str(org_id)}
    return {"token": token, "org_id": org_id, "user_id": me["id"], "headers": headers}


def _sqlite_ds(create_data_source, token, org_id, *, name):
    fd, path = tempfile.mkstemp(suffix=".sqlite")
    os.close(fd)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE t (id INTEGER)")
    conn.commit()
    conn.close()
    return create_data_source(name=name, type="sqlite", config={"database": path},
                              credentials={}, user_token=token, org_id=org_id)


def _make_connector(data_source_id: str):
    """Force a data source to look like a personal connector in the DB."""
    async def _go():
        from app.dependencies import async_session_maker
        from app.models.data_source import DataSource
        async with async_session_maker() as s:
            ds = (await s.execute(
                select(DataSource).options(selectinload(DataSource.connections))
                .where(DataSource.id == str(data_source_id))
            )).scalars().first()
            ds.kind = "connector"
            for c in ds.connections:
                c.auth_policy = "user_required"
            await s.commit()
    asyncio.run(_go())


def _make_shared_connector(data_source_id: str):
    """A connector that is NOT personal: kind=connector but every connection is
    system_only (an org-wide/shared key, e.g. a shared MCP)."""
    async def _go():
        from app.dependencies import async_session_maker
        from app.models.data_source import DataSource
        async with async_session_maker() as s:
            ds = (await s.execute(
                select(DataSource).options(selectinload(DataSource.connections))
                .where(DataSource.id == str(data_source_id))
            )).scalars().first()
            ds.kind = "connector"
            for c in ds.connections:
                c.auth_policy = "system_only"
            await s.commit()
    asyncio.run(_go())


def _set_pref(user_id, org_id, data_source_id, enabled):
    async def _go():
        from app.dependencies import async_session_maker
        from app.services.connector_preference_service import set_connector_enabled
        async with async_session_maker() as s:
            await set_connector_enabled(s, str(user_id), str(org_id), str(data_source_id), enabled)
            await s.commit()
    asyncio.run(_go())


def _working_set(org_id, user_id, report_id):
    async def _go():
        from app.dependencies import async_session_maker
        from app.models.organization import Organization
        from app.models.user import User
        from app.models.report import Report
        from app.ai.tools.implementations.agent_focus_common import resolve_run_agents
        async with async_session_maker() as s:
            org = await s.get(Organization, str(org_id))
            user = await s.get(User, str(user_id))
            rep = (await s.execute(
                select(Report).options(selectinload(Report.data_sources))
                .where(Report.id == str(report_id))
            )).scalars().first()
            agents = await resolve_run_agents(s, org, user, rep)
            return {str(d.id) for d in agents}
    return asyncio.run(_go())


def _active(client, headers):
    r = client.get("/api/data_sources/active?include_unconnected=true", headers=headers)
    assert r.status_code == 200, r.text
    return {d["id"]: d for d in r.json()}


def test_chat_toggle_round_trips_through_the_active_list(
    test_client, create_user, login_user, whoami, create_data_source
):
    a = _bootstrap(create_user, login_user, whoami)
    connector = _sqlite_ds(create_data_source, a["token"], a["org_id"], name=f"GitHub {uuid.uuid4().hex[:5]}")
    agent = _sqlite_ds(create_data_source, a["token"], a["org_id"], name=f"Warehouse {uuid.uuid4().hex[:5]}")
    _make_connector(connector["id"])

    # Default is ON for a connector; agents carry no toggle state.
    rows = _active(test_client, a["headers"])
    assert rows[connector["id"]]["chat_enabled"] is True
    assert rows[agent["id"]]["chat_enabled"] is None

    # Turn it off; the active list reflects it on the next read.
    r = test_client.put(f"/api/data_sources/{connector['id']}/chat-preference",
                        headers=a["headers"], json={"enabled": False})
    assert r.status_code == 200, r.text
    assert r.json()["enabled"] is False
    assert _active(test_client, a["headers"])[connector["id"]]["chat_enabled"] is False

    # Turn it back on.
    r = test_client.put(f"/api/data_sources/{connector['id']}/chat-preference",
                        headers=a["headers"], json={"enabled": True})
    assert r.status_code == 200, r.text
    assert _active(test_client, a["headers"])[connector["id"]]["chat_enabled"] is True

    # The toggle only applies to connectors.
    r = test_client.put(f"/api/data_sources/{agent['id']}/chat-preference",
                        headers=a["headers"], json={"enabled": False})
    assert r.status_code == 400, r.text


def test_disabled_connector_is_dropped_from_the_run_working_set(
    test_client, create_user, login_user, whoami, create_data_source, create_report
):
    a = _bootstrap(create_user, login_user, whoami)
    connector = _sqlite_ds(create_data_source, a["token"], a["org_id"], name=f"GitHub {uuid.uuid4().hex[:5]}")
    agent = _sqlite_ds(create_data_source, a["token"], a["org_id"], name=f"Warehouse {uuid.uuid4().hex[:5]}")
    _make_connector(connector["id"])
    # An unattached report is Auto: its working set is the user's accessible
    # agents, connector included.
    report = create_report(title="auto", user_token=a["token"], org_id=a["org_id"], data_sources=[])

    before = _working_set(a["org_id"], a["user_id"], report["id"])
    assert connector["id"] in before
    assert agent["id"] in before

    _set_pref(a["user_id"], a["org_id"], connector["id"], False)
    after = _working_set(a["org_id"], a["user_id"], report["id"])
    assert connector["id"] not in after, "a disabled connector must not reach the run"
    assert agent["id"] in after, "an agent must never be dropped by the connector toggle"

    _set_pref(a["user_id"], a["org_id"], connector["id"], True)
    assert connector["id"] in _working_set(a["org_id"], a["user_id"], report["id"])


def test_one_users_choice_does_not_affect_another(
    test_client, create_user, login_user, whoami, create_data_source, create_report
):
    a = _bootstrap(create_user, login_user, whoami)
    connector = _sqlite_ds(create_data_source, a["token"], a["org_id"], name=f"GitHub {uuid.uuid4().hex[:5]}")
    _make_connector(connector["id"])
    test_client.put(f"/api/data_sources/{connector['id']}", headers=a["headers"], json={"is_public": True})

    # A second user in the same org (invite, then register the same email).
    b_email = f"peer_{uuid.uuid4().hex[:6]}@test.com"
    r = test_client.post(f"/api/organizations/{a['org_id']}/members", headers=a["headers"],
                        json={"organization_id": a["org_id"], "email": b_email, "role": "member"})
    assert r.status_code in (200, 201), r.text
    create_user(email=b_email, password="test123")
    b_token = login_user(b_email, "test123")
    b_id = whoami(b_token)["id"]

    report = create_report(title="auto", user_token=a["token"], org_id=a["org_id"], data_sources=[])

    # A disables the connector for themselves only.
    _set_pref(a["user_id"], a["org_id"], connector["id"], False)

    assert connector["id"] not in _working_set(a["org_id"], a["user_id"], report["id"])
    assert connector["id"] in _working_set(a["org_id"], b_id, report["id"]), \
        "B never turned it off, so B still gets it"


def test_explicitly_pinned_connector_survives_toggle_off(
    test_client, create_user, login_user, whoami, create_data_source, create_report
):
    """The toggle governs AUTO-JOIN. A connector the user explicitly pinned in a
    report is an explicit in-scope choice and must stay even when the composer
    default is OFF — an explicit selection wins over the global default."""
    a = _bootstrap(create_user, login_user, whoami)
    connector = _sqlite_ds(create_data_source, a["token"], a["org_id"], name=f"GitHub {uuid.uuid4().hex[:5]}")
    agent = _sqlite_ds(create_data_source, a["token"], a["org_id"], name=f"Warehouse {uuid.uuid4().hex[:5]}")
    _make_connector(connector["id"])
    _set_pref(a["user_id"], a["org_id"], connector["id"], False)  # off for chat

    # Auto-join case: pin only the agent → the disabled connector is dropped.
    auto = create_report(title="auto", user_token=a["token"], org_id=a["org_id"], data_sources=[agent["id"]])
    assert connector["id"] not in _working_set(a["org_id"], a["user_id"], auto["id"])

    # Explicit case: pin the connector itself → it is kept despite the OFF toggle.
    pinned = create_report(title="pinned", user_token=a["token"], org_id=a["org_id"],
                           data_sources=[agent["id"], connector["id"]])
    assert connector["id"] in _working_set(a["org_id"], a["user_id"], pinned["id"]), \
        "an explicitly pinned connector must not be dropped by the composer toggle"


def test_shared_connector_has_no_toggle_state_and_rejects_the_pref(
    test_client, create_user, login_user, whoami, create_data_source
):
    """A shared (non-personal) connector is never dropped by the run-time filter,
    so it must not expose a toggle: the active list reports chat_enabled=None and
    the PUT is rejected — no dead preference that contradicts behavior."""
    a = _bootstrap(create_user, login_user, whoami)
    shared = _sqlite_ds(create_data_source, a["token"], a["org_id"], name=f"Shared MCP {uuid.uuid4().hex[:5]}")
    _make_shared_connector(shared["id"])

    rows = _active(test_client, a["headers"])
    assert rows[shared["id"]]["chat_enabled"] is None, "a shared connector carries no toggle state"

    r = test_client.put(f"/api/data_sources/{shared['id']}/chat-preference",
                        headers=a["headers"], json={"enabled": False})
    assert r.status_code == 400, r.text


def test_personal_connectors_join_a_folder_scoped_run(
    test_client, create_user, login_user, whoami, create_data_source
):
    """A report scoped to an agent folder runs against that folder's agents AND
    the person's own connectors (mail, Teams, personal Drive, per-user MCP) —
    the same rule as a pinned selection. Without them a folder-scoped chat lost
    every tool those connectors back. The folder still narrows everything else:
    an agent or a shared connector outside it stays out, and a personal
    connector switched off for chat stays out too."""
    a = _bootstrap(create_user, login_user, whoami)
    suffix = uuid.uuid4().hex[:5]
    inside = _sqlite_ds(create_data_source, a["token"], a["org_id"], name=f"Sales {suffix}")
    outside = _sqlite_ds(create_data_source, a["token"], a["org_id"], name=f"Finance {suffix}")
    mail = _sqlite_ds(create_data_source, a["token"], a["org_id"], name=f"Mail {suffix}")
    drive = _sqlite_ds(create_data_source, a["token"], a["org_id"], name=f"Drive {suffix}")
    shared = _sqlite_ds(create_data_source, a["token"], a["org_id"], name=f"Shared MCP {suffix}")
    _make_connector(mail["id"])
    _make_connector(drive["id"])
    _make_shared_connector(shared["id"])

    folder = test_client.post("/api/folders", headers=a["headers"], json={"name": f"Team {suffix}"})
    assert folder.is_success, folder.text
    folder_id = folder.json()["id"]
    moved = test_client.put(f"/api/folders/items/agent/{inside['id']}/placement",
                            headers=a["headers"], json={"parent_id": folder_id})
    assert moved.is_success, moved.text
    created = test_client.post("/api/reports", headers=a["headers"], json={"agent_folder_id": folder_id})
    assert created.is_success, created.text
    report_id = created.json()["id"]

    run = _working_set(a["org_id"], a["user_id"], report_id)
    assert inside["id"] in run
    assert {mail["id"], drive["id"]} <= run, "the person's own connectors must join a folder-scoped run"
    assert outside["id"] not in run, "an agent outside the folder must stay out"
    assert shared["id"] not in run, "a shared connector follows the folder choice like any agent"

    _set_pref(a["user_id"], a["org_id"], mail["id"], False)
    run = _working_set(a["org_id"], a["user_id"], report_id)
    assert mail["id"] not in run, "a connector switched off for chat must not reach the run"
    assert drive["id"] in run and inside["id"] in run

    # A member the folder is shared with gets the same rule on their own report:
    # the folder's agents plus the connectors they can use, nothing else.
    for ds in (inside, mail):
        r = test_client.put(f"/api/data_sources/{ds['id']}", headers=a["headers"], json={"is_public": True})
        assert r.is_success, r.text
    b_email = f"member_{uuid.uuid4().hex[:6]}@test.com"
    r = test_client.post(f"/api/organizations/{a['org_id']}/members", headers=a["headers"],
                         json={"organization_id": a["org_id"], "email": b_email, "role": "member"})
    assert r.status_code in (200, 201), r.text
    create_user(email=b_email, password="test123")
    b_token = login_user(b_email, "test123")
    b_id = whoami(b_token)["id"]
    b_headers = {"Authorization": f"Bearer {b_token}", "X-Organization-Id": str(a["org_id"])}
    r = test_client.put(f"/api/folders/{folder_id}/share", headers=a["headers"],
                        json={"principal_type": "user", "principal_id": b_id, "role": "Viewer"})
    assert r.is_success, r.text
    created = test_client.post("/api/reports", headers=b_headers, json={"agent_folder_id": folder_id})
    assert created.is_success, created.text
    run = _working_set(a["org_id"], b_id, created.json()["id"])
    assert {inside["id"], mail["id"]} <= run, "the member's folder run must include the connector they can use"
    assert outside["id"] not in run and shared["id"] not in run
    assert drive["id"] not in run, "a private connector the member cannot use must not reach their run"
