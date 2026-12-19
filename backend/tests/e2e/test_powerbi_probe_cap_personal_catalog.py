"""Power BI personal catalog: item-shared models beyond the probe cap.

A user whose models are shared to them item-level (the RLS setup: no
workspace role) sees none of them in `GET /groups`, so every model in the
agent's catalog is probed with `executeQueries` to learn whether this user can
query it. A refresh someone waits on probes at most MAX_UNLISTED_PROBES; the
user's background Reindex probes all of them, paced under the rate limit.

Either way the run must not fail (it would fail on every retry, so the
catalog could never refresh again), must not revoke a model whose access it
did not check, and must still revoke one Power BI refused.

Driven through the API (`POST /connections/{id}/my-schema/refresh`), with
only api.powerbi.com faked at the HTTP session.
"""
import asyncio
import base64
import json
import threading
import time
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.data_sources.clients.powerbi_client import PowerBIClient
from app.dependencies import async_session_maker
from app.models.connection import Connection
from app.models.connection_table import ConnectionTable
from app.models.data_source import DataSource
from app.models.datasource_table import DataSourceTable
from app.models.domain_connection import domain_connection
from app.models.user_connection_credentials import UserConnectionCredentials
from app.models.user_data_source_overlay import UserDataSourceColumn, UserDataSourceTable

pytestmark = pytest.mark.e2e

WS = "7e8f9a0b-1c2d-4e3f-9a4b-5c6d7e8f9a0b"


def _jwt(exp):
    """A delegated access token as Entra issues it (a JWT carrying `exp`)."""
    body = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"e30.{body}.sig"


class _ItemSharedTenant:
    """api.powerbi.com for a user with no workspace role: every model is
    reachable only by the tenant-level probe, if at all."""

    def __init__(self, queryable, columns=("id",)):
        self.queryable = set(queryable)
        self.columns = list(columns)
        self.probed = set()
        self.throttled = set()
        # Grant only the first model probed (whichever it is), to keep a
        # run's result non-empty without depending on probe order.
        self.only_first_ok = False
        self._lock = threading.Lock()   # probes arrive from worker threads

    def mount(self, prefix, adapter):
        pass

    def _response(self, status, payload=None, headers=None):
        payload = payload or {}
        r = Mock(status_code=status, headers=headers or {}, text=json.dumps(payload),
                 content=json.dumps(payload).encode())
        r.json.return_value = payload
        return r

    def request(self, method, url, json=None, **kw):
        method = method.upper()
        if method == "GET" and url.rstrip("/").endswith("/groups"):
            return self._response(200, {"value": []})
        if method != "POST" or not url.endswith("/executeQueries"):
            return self._response(404, {"error": {"code": "PowerBIEntityNotFound"}})
        ds_id = url.split("/datasets/")[1].split("/")[0]
        query = ((json or {}).get("queries") or [{}])[0].get("query", "")
        if "ROW(" in query:
            with self._lock:
                first = not self.probed
                self.probed.add(ds_id)
            if ds_id in self.throttled:
                # Retry-After keeps the client's own retries instant.
                return self._response(429, {"error": {"code": "TooManyRequests"}}, {"Retry-After": "0.01"})
            ok = first if self.only_first_ok else ds_id in self.queryable
            if ok:
                return self._response(200, {"results": [{"tables": [{"rows": [{"[t]": 1}]}]}]})
            return self._response(404, {"error": {"code": "PowerBIEntityNotFound"}})
        if "COLUMNSTATISTICS" in query and ds_id in self.queryable:
            return self._response(200, {"results": [{"tables": [{"rows": [
                {"[Table Name]": "Sales", "[Column Name]": c} for c in self.columns]}]}]})
        return self._response(400, {"error": {"code": "BadRequest"}})

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def post(self, url, **kw):
        return self.request("POST", url, **kw)


def _model(i):
    name = f"model{i}/Sales"
    return name, {
        "columns": [{"name": "id", "dtype": "int64"}], "pks": [], "fks": [],
        "metadata_json": {"powerbi": {
            "datasetId": f"ds-{i}", "workspaceId": WS, "workspaceName": "finance",
            "datasetName": f"model{i}", "tableName": "Sales",
        }},
    }


async def _seed(org_id, user_id, models, token):
    # The agent catalog the service principal indexed earlier, and the user's
    # Power BI sign-in. A real crawl and a real OAuth flow need a tenant; no
    # public endpoint writes an arbitrary indexed catalog or a sign-in.
    async with async_session_maker() as db:
        c = Connection(name=str(uuid4()), type="powerbi", config={},
                       organization_id=org_id, auth_policy="user_required")
        c.encrypt_credentials({"tenant_id": "t", "client_id": "c", "client_secret": "s"})
        db.add(c)
        await db.flush()
        ds = DataSource(name=str(uuid4()), organization_id=org_id, is_active=True, is_public=True)
        db.add(ds)
        await db.flush()
        await db.execute(domain_connection.insert().values(data_source_id=ds.id, connection_id=c.id))
        for i in range(models):
            name, t = _model(i)
            fields = {k: t[k] for k in ("columns", "pks", "fks", "metadata_json")}
            ct = ConnectionTable(connection_id=c.id, name=name, no_rows=0, **fields)
            db.add(ct)
            await db.flush()
            db.add(DataSourceTable(datasource_id=ds.id, connection_table_id=ct.id, name=name,
                                   is_active=True, no_rows=0, **fields))
        cred = UserConnectionCredentials(connection_id=c.id, user_id=user_id, organization_id=org_id,
                                         auth_mode="oauth", is_active=True, is_primary=True)
        cred.encrypt_credentials({"access_token": token})
        db.add(cred)
        await db.commit()
        return c.id


async def _accessible(cid, user_id):
    async with async_session_maker() as db:
        rows = (await db.execute(select(UserDataSourceTable.table_name).where(
            UserDataSourceTable.connection_id == cid,
            UserDataSourceTable.user_id == user_id,
            UserDataSourceTable.is_accessible.is_(True),
        ))).scalars().all()
        return set(rows)


async def _accessible_columns(cid, user_id):
    async with async_session_maker() as db:
        rows = (await db.execute(
            select(UserDataSourceTable.table_name, UserDataSourceColumn.column_name)
            .join(UserDataSourceColumn,
                  UserDataSourceColumn.user_data_source_table_id == UserDataSourceTable.id)
            .where(UserDataSourceTable.connection_id == cid,
                   UserDataSourceTable.user_id == user_id,
                   UserDataSourceTable.is_accessible.is_(True),
                   UserDataSourceColumn.is_accessible.is_(True))
        )).all()
        out: dict = {}
        for table, column in rows:
            out.setdefault(table, set()).add(column)
        return out


@pytest.fixture
def item_shared_user(monkeypatch, create_user, login_user, whoami):
    """A signed-in user, an agent over `models` item-shared Power BI models,
    and the fake tenant answering for them."""

    def make(models, token=None, columns=("id",)):
        account = create_user()
        api_token = login_user(account["email"], account["password"])
        profile = whoami(api_token)
        org_id = profile["organizations"][0]["id"]
        cid = asyncio.run(_seed(org_id, profile["id"], models, token or "opaque-delegated-token"))
        tenant = _ItemSharedTenant({f"ds-{i}" for i in range(models)}, columns)
        monkeypatch.setattr("app.data_sources.clients.powerbi_client.requests.Session", lambda: tenant)
        headers = {"Authorization": f"Bearer {api_token}", "X-Organization-Id": org_id}
        return cid, profile["id"], tenant, headers

    return make


def _refresh(test_client, cid, headers):
    response = test_client.post(f"/api/connections/{cid}/my-schema/refresh", headers=headers)
    assert response.status_code == 200, response.text
    return response


@pytest.mark.parametrize("cap,models", [(2, 7), (1, 3), (4, 5)])
def test_probe_cap_neither_fails_nor_revokes_the_personal_catalog(
    monkeypatch, test_client, item_shared_user, cap, models,
):
    cid, user_id, tenant, headers = item_shared_user(models)
    everything = {_model(i)[0] for i in range(models)}

    # A first refresh that probes every model: the user can query all of them.
    monkeypatch.setattr(PowerBIClient, "MAX_UNLISTED_PROBES", models)
    _refresh(test_client, cid, headers)
    assert asyncio.run(_accessible(cid, user_id)) == everything

    # The catalog has outgrown the cap: this refresh can probe only `cap`.
    monkeypatch.setattr(PowerBIClient, "MAX_UNLISTED_PROBES", cap)
    tenant.probed = set()
    _refresh(test_client, cid, headers)

    assert len(tenant.probed) == cap
    assert asyncio.run(_accessible(cid, user_id)) == everything


@pytest.mark.parametrize("cap,models", [(2, 6), (3, 4)])
def test_probe_cap_still_revokes_the_models_it_did_check(
    monkeypatch, test_client, item_shared_user, cap, models,
):
    """Keeping unchecked models must not keep refused ones: a model Power BI
    refused for this user on this run is revoked even when the cap bites."""
    cid, user_id, tenant, headers = item_shared_user(models)
    monkeypatch.setattr(PowerBIClient, "MAX_UNLISTED_PROBES", models)
    _refresh(test_client, cid, headers)

    # The user has since lost access to every model probed but the first
    # (the run keeps one, so it is not an unconfirmed empty catalog, which is
    # rejected on its own, cap or not).
    tenant.only_first_ok = True
    tenant.probed = set()
    first = {}
    answer = tenant.request

    def remember_first(method, url, json=None, **kw):
        if "ROW(" in str(json) and not first:
            first["ds"] = url.split("/datasets/")[1].split("/")[0]
        return answer(method, url, json=json, **kw)

    tenant.request = remember_first
    monkeypatch.setattr(PowerBIClient, "MAX_UNLISTED_PROBES", cap)
    monkeypatch.setattr(PowerBIClient, "PROBE_WORKERS", 1)   # makes "first" exact
    _refresh(test_client, cid, headers)

    assert len(tenant.probed) == cap
    unchecked = {_model(i)[0] for i in range(models) if f"ds-{i}" not in tenant.probed}
    granted = {_model(int(first["ds"].split("-")[1]))[0]}
    assert asyncio.run(_accessible(cid, user_id)) == unchecked | granted


def test_throttled_probe_keeps_the_model_instead_of_failing_the_run(test_client, item_shared_user):
    """A probe Power BI throttled (429 after retries) says nothing about
    access: the model keeps its row and the rest of the catalog refreshes."""
    cid, user_id, tenant, headers = item_shared_user(3)
    _refresh(test_client, cid, headers)

    tenant.queryable = {"ds-0"}          # ds-2 genuinely lost
    tenant.throttled = {"ds-1"}          # ds-1 unknown this run
    _refresh(test_client, cid, headers)

    assert asyncio.run(_accessible(cid, user_id)) == {"model0/Sales", "model1/Sales"}


def test_fully_throttled_refresh_keeps_the_catalog_instead_of_failing(test_client, item_shared_user):
    """Power BI throttles every probe this run: nothing is settled, so the
    snapshot is empty but every model is accounted for as unprobed. That is
    not an unconfirmed empty catalog: the refresh succeeds and keeps them all."""
    cid, user_id, tenant, headers = item_shared_user(4)
    _refresh(test_client, cid, headers)
    everything = asyncio.run(_accessible(cid, user_id))
    assert len(everything) == 4

    tenant.throttled = {f"ds-{i}" for i in range(4)}
    _refresh(test_client, cid, headers)

    assert asyncio.run(_accessible(cid, user_id)) == everything


def test_throttled_and_refused_with_nothing_granted_revokes_only_the_refused(
    test_client, item_shared_user,
):
    """No model granted this run, one refused, the rest throttled: the
    refused one is revoked and the throttled ones are kept."""
    cid, user_id, tenant, headers = item_shared_user(3)
    _refresh(test_client, cid, headers)

    tenant.queryable = set()              # ds-0 refused
    tenant.throttled = {"ds-1", "ds-2"}   # unknown this run
    _refresh(test_client, cid, headers)

    assert asyncio.run(_accessible(cid, user_id)) == {"model1/Sales", "model2/Sales"}


class _FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.mark.parametrize("models", [45, 70])
def test_background_reindex_indexes_every_shared_model_and_new_columns(
    monkeypatch, test_client, item_shared_user, models,
):
    """The reported case: more item-shared models than the old cap of 60.
    The user's Reindex (a background run) completes, every model reaches the
    user's catalog, and a column added in Power BI shows up."""
    cid, user_id, tenant, headers = item_shared_user(
        models, token=_jwt(time.time() + 3600), columns=("id", "discount"))
    clock = _FakeClock()   # pacing waits on this, not on the wall clock
    monkeypatch.setattr(PowerBIClient, "_probe_clock", staticmethod(clock.monotonic))
    monkeypatch.setattr(PowerBIClient, "_probe_sleep", staticmethod(clock.sleep))
    committed = threading.Event()

    def on_commit(session):
        committed.set()

    event.listen(Session, "after_commit", on_commit)
    try:
        response = test_client.post(f"/api/connections/{cid}/my-schema/refresh?background=true",
                                    headers=headers)
        assert response.status_code == 200, response.text
        # Wait for real DB commits, not arbitrary sleeps, and observe the
        # same public job status the client polls.
        deadline = time.monotonic() + 60
        while True:
            committed.clear()
            job = test_client.get(f"/api/connections/{cid}/indexing?scope=user", headers=headers).json()
            if job["status"] in {"completed", "failed", "cancelled"}:
                break
            assert time.monotonic() < deadline, job
            committed.wait(timeout=1)
    finally:
        event.remove(Session, "after_commit", on_commit)

    assert job["status"] == "completed", job
    assert len(tenant.probed) == models
    assert clock.now > 0   # beyond the burst, the probes were paced
    columns = asyncio.run(_accessible_columns(cid, user_id))
    assert set(columns) == {_model(i)[0] for i in range(models)}
    assert all(cols == {"id", "discount"} for cols in columns.values())
