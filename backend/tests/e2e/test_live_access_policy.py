"""Connection policy management is enterprise-only and separate from agent table selection."""

import json
import os
from types import SimpleNamespace
from sqlalchemy import create_engine, update
from uuid import uuid4
from app.models.connection import Connection
from app.models.user import User

import pytest


def app_test_engine():
    return create_engine(
        os.environ["TEST_DATABASE_URL"]
        .replace("sqlite+aiosqlite:", "sqlite:")
        .replace("postgresql+asyncpg:", "postgresql:")
    )


@pytest.fixture
def actors(test_client, create_user, login_user, whoami):
    def signup(email):
        password = "LocalFixture123!"
        create_user(name=email.split("@")[0], email=email, password=password)
        token = login_user(email, password)
        me = whoami(token)
        return SimpleNamespace(email=email, token=token, user_id=me["id"], info=me)

    admin = signup("policy.admin@example.com")
    org = admin.info["organizations"][0]["id"]

    def headers(actor):
        return {"Authorization": "Bearer " + actor.token, "X-Organization-Id": org}

    resp = test_client.post(
        f"/api/organizations/{org}/members",
        headers=headers(admin),
        json={"email": "policy.member@example.com", "organization_id": org, "role": "member"},
    )
    assert resp.status_code == 200, resp.text
    member = signup("policy.member@example.com")
    member.membership_id = resp.json()["id"]
    return SimpleNamespace(admin=admin, member=member, org=org, headers=headers)


@pytest.fixture
def access_connection(actors, create_connection, request, tmp_path, monkeypatch):
    kind = getattr(request, "param", "postgresql")
    key = "BOW_ACCESS_" + kind.upper()
    admin = actors.admin
    if kind == "sqlite":
        import sqlite3
        file = tmp_path / "preview.db"
        with sqlite3.connect(file) as db:
            db.executescript("CREATE TABLE sales(company TEXT, amount INTEGER); INSERT INTO sales VALUES ('101',10),('202',90)")
        monkeypatch.setenv(key, json.dumps({"database": str(file)}))
        monkeypatch.setenv(key + "_TABLE", "sales")
    if not os.getenv(key):
        if hasattr(request, "param"):
            pytest.skip(f"Dedicated {kind} source required")
        # Editing catalog metadata needs a connection record, not a running warehouse.
        connection_id = str(uuid4())
        engine = app_test_engine()
        with engine.begin() as db:
            db.execute(Connection.__table__.insert().values(
                id=connection_id, name="Access policy sandbox", type="postgresql",
                config={}, organization_id=actors.org, auth_policy="system_only"))
        engine.dispose()
        return f"/api/connections/{connection_id}/company-policy", actors.headers(admin)
    cfg = json.loads(os.environ[key])
    params = dict(cfg)
    creds = {k: params.pop(k) for k in ("user", "password") if k in params}
    conn = create_connection(
        name="Access policy sandbox",
        type=("MSSQL" if kind == "mssql" else kind),
        config=params,
        credentials=creds,
        user_token=admin.token,
        org_id=actors.org,
    )
    return "/api/connections/" + conn["id"] + "/company-policy", actors.headers(admin)


def test_draft_and_coverage_require_enterprise_and_management(test_client, access_connection, actors, monkeypatch):
    root, headers = access_connection
    from app.services import custom_query_service

    monkeypatch.setattr(custom_query_service, "has_feature", lambda key: False)
    assert test_client.get(root + "/draft", headers=headers).status_code == 402
    assert test_client.get(root + "/coverage", headers=headers).status_code == 402
    assert test_client.get(root + "/columns", params={"table": "public.sales"}, headers=headers).status_code == 402
    monkeypatch.setattr(custom_query_service, "has_feature", lambda key: True)
    assert test_client.get(root + "/columns", params={"table": "public.sales"},
                           headers=actors.headers(actors.member)).status_code in (403, 404)
    assert test_client.get(root + "/columns", params={"table": "unknown.table"}, headers=headers).json() == []
    draft = dict(
        reader_source="verified_email",
        tables=[
            dict(
                table="public.sales",
                company_column="company",
                row_attribute="custom.regions",
                columns={"company": None},
            )
        ],
    )
    assert test_client.put(root + "/draft", headers=headers, json=draft).status_code == 200
    assert test_client.get(root + "/coverage", headers=headers).json()["active"] is False
    assert test_client.put(root + "/draft", headers=actors.headers(actors.member), json=draft).status_code in (403, 404)


@pytest.mark.parametrize("access_connection", ["postgresql", "mssql", "oracledb", "sqlite"], indirect=True)
def test_live_preview_and_activation(test_client, access_connection, actors, monkeypatch, request):
    from app.services import custom_query_service
    from app.settings.config import settings

    monkeypatch.setattr(custom_query_service, "has_feature", lambda key: True)
    monkeypatch.setattr(settings.bow_config.features, "fabric_company_rls_activation", True)
    root, headers = access_connection
    admin = actors.admin
    # The external IdP's verification is outside this fixture. Mark the synthetic signed-in accounts verified.
    member = actors.member
    engine = app_test_engine()
    with engine.begin() as conn:
        conn.execute(update(User).where(User.id.in_([admin.user_id, member.user_id])).values(is_verified=True))
    engine.dispose()
    url = f"/api/organizations/{actors.org}/members/{member.membership_id}"
    res = test_client.put(url, headers=headers, json={"custom_attributes": {"regions": ["101", "202"]}})
    assert res.status_code == 200, res.text
    kind = request.node.callspec.params["access_connection"]
    table = os.environ[f"BOW_ACCESS_{kind.upper()}_TABLE"]
    col = str.upper if kind == "oracledb" else str.lower
    data = dict(
        reader_source="verified_email",
        tables=[
            dict(
                table=table,
                company_column=col("company"),
                row_attribute="custom.regions",
                columns={col("company"): None, col("amount"): [admin.email]},
            )
        ],
    )
    assert test_client.put(root + "/draft", headers=headers, json=data).status_code == 200

    def preview(email, checked_column=None):
        response = test_client.get(
            root + "/draft/preview", headers=headers, params={"table": table, "member_email": email, **({"checked_column": checked_column} if checked_column else {})}
        )
        assert response.status_code == 200, response.text
        return response.json()

    sample = preview(member.email)
    assert sample["columns"] == [col("company")] and sorted(sample["data"]) == [["101"], ["202"]]
    assert sample["visible_column_count"] == 1
    for restricted in (col("amount"), "unknown_column"):
        checked = preview(member.email, restricted)
        assert checked["checked_visible"] is False and restricted not in checked["columns"]
    checked = preview(admin.email, col("amount"))
    assert checked["access_status"] == "denied" and checked["data"] == []
    assert checked["checked_visible"] is True and checked["visible_column_count"] == 2
    response = test_client.post(root + "/activate", headers=headers, json=data)
    assert response.status_code == 204, response.text
    assert test_client.get(root + "/coverage", headers=headers).json()["active"] is True
    assert test_client.put(url, headers=headers, json={"custom_attributes": {"regions": ["absent"]}}).status_code == 200
    unmatched = preview(member.email)
    assert unmatched["data"] == [] and unmatched["access_status"] == "empty"
    assert test_client.put(url, headers=headers, json={"custom_attributes": {}}).status_code == 200
    assert preview(member.email)["access_status"] == "denied"
    history = test_client.get(root.replace("/company-policy", "/queries"), headers=headers)
    assert history.status_code == 200, history.text
    entries = history.json()["items"]
    assert entries and all(e["policy_version"] for e in entries)
    assert any(e["protected_statement"] and member.email not in e["protected_statement"] for e in entries)
    # Enforcement survives expiry; license checks still guard management and history.
    monkeypatch.setattr(custom_query_service, "has_feature", lambda key: False)
    assert test_client.get(root + "/coverage", headers=headers).status_code == 402


@pytest.mark.parametrize("access_connection", ["sqlite"], indirect=True)
def test_publish_bulk_rules_atomically(test_client, access_connection, actors, monkeypatch):
    import sqlite3
    from app.services import custom_query_service

    monkeypatch.setattr(custom_query_service, "has_feature", lambda key: True)
    root, headers = access_connection
    with sqlite3.connect(json.loads(os.environ["BOW_ACCESS_SQLITE"])["database"]) as warehouse:
        warehouse.executescript("CREATE TABLE costs(company TEXT, amount INTEGER); INSERT INTO costs VALUES ('101',4);"
                                "CREATE TABLE grants(employee TEXT, company TEXT, resource TEXT);")
        warehouse.executemany("INSERT INTO grants VALUES (?,?,?)", [
            (actors.admin.email, "101", "sales"), (actors.member.email, "202", "sales"),
            (actors.member.email, "101", "costs")])
    engine = app_test_engine()
    with engine.begin() as db:
        db.execute(update(User).where(User.id.in_([actors.admin.user_id, actors.member.user_id])).values(is_verified=True))
    engine.dispose()
    policy = dict(reader_source="verified_email", grants_table="grants", employee_column="employee",
                  company_column="company", source_column="resource", tables=[
                      dict(table=t, company_column="company", source=t) for t in ("sales", "costs")])
    assert test_client.put(root + "/draft", headers=headers, json=policy).status_code == 200
    state = test_client.get(root, headers=headers).json()
    assert state["unpublished"]
    query = {"revision": state["revision"]}
    sample = test_client.post(root + "/preview", headers=headers, json=policy,
                              params={"table": "sales", "member_email": actors.member.email})
    assert sample.status_code == 200 and sample.json()["data"] == [["202", 90]]
    assert not test_client.get(root + "/coverage", headers=headers).json()["active"]
    assert test_client.put(root, headers=actors.headers(actors.member), params=query, json=policy).status_code == 403
    saved = test_client.put(root, headers=headers, params=query, json=policy)
    assert saved.status_code == 200, saved.text
    assert not test_client.get(root, headers=headers).json()["unpublished"]
    assert test_client.put(root, headers=headers, params=query, json=policy).status_code == 409
    invalid = dict(policy, tables=[policy["tables"][0], dict(policy["tables"][1], company_column="missing")])
    rejected = test_client.put(root, headers=headers, params={"revision": saved.json()["revision"]}, json=invalid)
    assert rejected.status_code == 400 and "costs" in rejected.json()["detail"] and "missing" in rejected.json()["detail"]
    assert test_client.get(root, headers=headers).json()["policy"] == saved.json()["policy"]
    for email, table, expected in ((actors.admin.email, "sales", [["101", 10]]),
                                   (actors.member.email, "sales", [["202", 90]]),
                                   (actors.admin.email, "costs", []), (actors.member.email, "costs", [["101", 4]])):
        result = test_client.get(root + "/draft/preview", headers=headers, params={"table": table, "member_email": email})
        assert result.status_code == 200 and result.json()["data"] == expected


def _wait_for_indexing(test_client, conn_root, headers, timeout_s=15.0):
    import time
    deadline, last = time.perf_counter() + timeout_s, None
    while time.perf_counter() < deadline:
        response = test_client.get(conn_root + "/indexing", headers=headers)
        if response.status_code == 200:
            last = response.json()
            if last["status"] in ("completed", "failed", "cancelled"):
                return last
        time.sleep(0.1)
    pytest.fail(f"Indexing did not finish: {last!r}")


@pytest.mark.parametrize("access_connection", ["sqlite"], indirect=True)
def test_protected_connection_tests_and_refreshes_with_saved_credentials(test_client, access_connection, actors, monkeypatch):
    """Live rules leave the organization's own checks working: Test connection,
    the no-viewer status probe and the shared schema refresh read the saved
    connection, while overrides stay refused."""
    from app.services import custom_query_service

    monkeypatch.setattr(custom_query_service, "has_feature", lambda key: True)
    root, headers = access_connection
    conn_root = root.removesuffix("/company-policy")
    _wait_for_indexing(test_client, conn_root, headers)
    engine = app_test_engine()
    with engine.begin() as db:
        db.execute(update(User).where(User.id == actors.admin.user_id).values(is_verified=True))
    engine.dispose()
    policy = {"reader_source": "verified_email", "tables": [
        {"table": "sales", "company_column": "company", "row_attribute": "custom.regions", "columns": {"company": None}}]}
    assert test_client.put(root + "/draft", headers=headers, json=policy).status_code == 200
    revision = test_client.get(root, headers=headers).json()["revision"]
    published = test_client.put(root, headers=headers, params={"revision": revision}, json=policy)
    assert published.status_code == 200, published.text
    assert test_client.get(root + "/coverage", headers=headers).json()["active"] is True

    # Test connection on the saved settings. A shared connection is probed with
    # no viewer, exactly as the background status sweep probes it: repeated
    # probes must keep it active instead of counting failures.
    for _ in range(4):
        tested = test_client.post(conn_root + "/test", headers=headers, json={})
        assert tested.status_code == 200, tested.text
        assert tested.json()["success"] is True, tested.json()
    connection = test_client.get(conn_root, headers=headers).json()
    assert connection["is_active"] is True

    # Unsaved edits are refused with an explanation, never tested.
    for overrides in ({"config": {"database": "/tmp/elsewhere.db"}}, {"credentials": {"password": "x"}}):
        refused = test_client.post(conn_root + "/test", headers=headers, json=overrides)
        assert refused.status_code == 400, refused.text
        assert refused.json()["error_code"] == "connection.protected_test_saved_settings"

    # The shared schema refresh runs with no viewer and completes on the saved credentials.
    started = test_client.post(conn_root + "/reindex", headers=headers)
    assert started.status_code == 200, started.text
    finished = _wait_for_indexing(test_client, conn_root, headers)
    assert finished["status"] == "completed", finished
    assert finished["id"] == started.json()["indexing"]["id"]
