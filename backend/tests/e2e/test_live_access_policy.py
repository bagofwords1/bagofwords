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



@pytest.mark.parametrize("access_connection", ["sqlite"], indirect=True)
def test_published_rules_leave_saved_reports_open(test_client, access_connection, actors, create_report, monkeypatch):
    """Publishing access rules applies them to new runs only: reports saved
    before or after stay open, for admins and members alike."""
    from app.services import custom_query_service

    monkeypatch.setattr(custom_query_service, "has_feature", lambda key: True)
    root, headers = access_connection
    admin = actors.admin
    before = create_report(title="Saved before publishing", user_token=admin.token, org_id=actors.org)
    engine = app_test_engine()
    with engine.begin() as db:
        db.execute(update(User).where(User.id == admin.user_id).values(is_verified=True))
    engine.dispose()
    policy = {"reader_source": "verified_email", "tables": [
        {"table": "sales", "company_column": "company", "row_attribute": "custom.regions"}]}
    assert test_client.put(root + "/draft", headers=headers, json=policy).status_code == 200
    revision = test_client.get(root, headers=headers).json()["revision"]
    published = test_client.put(root, headers=headers, params={"revision": revision}, json=policy)
    assert published.status_code == 200, published.text
    after = create_report(title="Saved after publishing", user_token=admin.token, org_id=actors.org)

    for report in (before, after):
        opened = test_client.get(f"/api/reports/{report['id']}", headers=headers)
        assert opened.status_code == 200, opened.text
        assert test_client.get(f"/api/reports/{report['id']}/completions", headers=headers).status_code == 200
    assert test_client.get("/api/reports", headers=headers).status_code == 200
    assert test_client.get("/api/reports", headers=actors.headers(actors.member)).status_code == 200


@pytest.mark.parametrize("access_connection", ["sqlite"], indirect=True)
def test_rules_can_allow_whole_tables_and_be_turned_off(test_client, access_connection, actors, monkeypatch):
    from app.services import custom_query_service

    monkeypatch.setattr(custom_query_service, "has_feature", lambda key: True)
    root, headers = access_connection
    engine = app_test_engine()
    with engine.begin() as db:
        db.execute(update(User).where(User.id.in_([actors.admin.user_id, actors.member.user_id])).values(is_verified=True))
    engine.dispose()
    # No row filter: every reader sees every row; the amount column stays limited.
    policy = dict(reader_source="verified_email",
                  tables=[dict(table="sales", columns={"company": None, "amount": [actors.admin.email]})])
    state = test_client.get(root, headers=headers).json()
    assert state["live"] is None
    # Publishing straight away, with no saved draft or preview first, must work.
    published = test_client.put(root, headers=headers, params={"revision": state["revision"]}, json=policy)
    assert published.status_code == 200, published.text
    state = test_client.get(root, headers=headers).json()
    assert state["live"] == state["policy"] and not state["unpublished"]
    assert test_client.get(root + "/coverage", headers=headers).json()["active"] is True
    for email, width in ((actors.member.email, 1), (actors.admin.email, 2)):
        sample = test_client.get(root + "/draft/preview", headers=headers, params={"table": "sales", "member_email": email})
        assert sample.status_code == 200, sample.text
        body = sample.json()
        assert body["access_status"] == "rows" and len(body["data"]) == 2 and body["visible_column_count"] == width

    # Only connection managers turn rules off, and only from the state they saw.
    member_headers = actors.headers(actors.member)
    assert test_client.delete(root, headers=member_headers, params={"revision": state["revision"]}).status_code in (403, 404)
    assert test_client.delete(root, headers=headers, params={"revision": "stale"}).status_code == 409
    # A lapsed license never traps the organization behind its own rules.
    monkeypatch.setattr(custom_query_service, "has_feature", lambda key: False)
    assert test_client.delete(root, headers=headers, params={"revision": state["revision"]}).status_code == 204
    monkeypatch.setattr(custom_query_service, "has_feature", lambda key: True)
    after = test_client.get(root, headers=headers).json()
    assert after["live"] is None and after["policy"] == state["policy"] and after["unpublished"]
    assert test_client.get(root + "/coverage", headers=headers).json()["active"] is False
    # Turning off twice is harmless.
    assert test_client.delete(root, headers=headers, params={"revision": after["revision"]}).status_code == 204


def test_reader_view_preview_count_email_case_and_sharing(test_client, actors, create_report, tmp_path, monkeypatch):
    """An agent over a SQLite connection with live rules:
    - email-in-row rules match whatever case the address is stored in;
    - the preview reports how many rows the reader can reach;
    - members' catalog shows only tables with a rule and the columns they may see;
    - a conversation over that agent can't be shared (its answers were computed for its author)."""
    import sqlite3
    from app.services import custom_query_service

    monkeypatch.setattr(custom_query_service, "has_feature", lambda key: True)
    file = tmp_path / "warehouse.db"
    with sqlite3.connect(file) as wh:
        wh.executescript("CREATE TABLE sales(owner TEXT, amount INTEGER, secret TEXT);"
                         "CREATE TABLE payroll(owner TEXT, salary INTEGER);")
        member_cased = actors.member.email.upper()          # stored as an HR export would
        wh.executemany("INSERT INTO sales VALUES (?,?,?)",
                       [(member_cased, 10, "x"), (member_cased, 20, "y"), (actors.admin.email, 5, "z"), ("x@y.z", 1, "w")])
    engine = app_test_engine()
    with engine.begin() as db:
        db.execute(update(User).where(User.id.in_([actors.admin.user_id, actors.member.user_id])).values(is_verified=True))
    engine.dispose()
    admin_h, member_h = actors.headers(actors.admin), actors.headers(actors.member)
    ds = test_client.post("/api/data_sources", headers=admin_h, json={
        "name": "Rules agent", "type": "sqlite", "config": {"database": str(file)}, "credentials": {},
        "auth_policy": "system_only", "is_public": True, "generate_summary": False,
        "generate_conversation_starters": False, "generate_ai_rules": False})
    assert ds.status_code == 200, ds.text
    ds_id = ds.json()["id"]
    conn_id = test_client.get(f"/api/data_sources/{ds_id}", headers=admin_h).json()["connections"][0]["id"]
    root = f"/api/connections/{conn_id}/company-policy"
    policy = {"reader_source": "verified_email", "tables": [{
        "table": "sales", "company_column": "owner", "row_attribute": "user.email",
        "columns": {"owner": None, "amount": None}}]}
    revision = test_client.get(root, headers=admin_h).json()["revision"]
    published = test_client.put(root, headers=admin_h, params={"revision": revision}, json=policy)
    assert published.status_code == 200, published.text

    preview = test_client.post(root + "/preview", headers=admin_h, json=policy,
                               params={"table": "sales", "member_email": actors.member.email})
    assert preview.status_code == 200, preview.text
    assert preview.json()["access_status"] == "rows" and preview.json()["row_count"] == 2

    schema = test_client.get(f"/api/data_sources/{ds_id}/schema", headers=member_h)
    if schema.status_code == 200 and schema.json():           # indexing may still be running
        tables = {t["name"]: [c["name"] for c in t["columns"]] for t in schema.json()}
        assert "payroll" not in tables
        assert set(tables.get("sales", [])) <= {"owner", "amount"}
        assert all("database" not in (t.get("metadata_json") or {}) for t in schema.json())

    report = create_report(title="Protected answers", user_token=actors.admin.token, org_id=actors.org,
                           data_sources=[ds_id])
    shared = test_client.put(f"/api/reports/{report['id']}/visibility/conversation", headers=admin_h,
                             json={"visibility": "internal"})
    assert shared.status_code == 409 and "access rules" in shared.json()["detail"]
    assert test_client.post(f"/api/reports/{report['id']}/conversation-share", headers=admin_h).status_code == 409
    # With the rules off, the same conversation can be shared again.
    revision = test_client.get(root, headers=admin_h).json()["revision"]
    assert test_client.delete(root, headers=admin_h, params={"revision": revision}).status_code == 204
    assert test_client.put(f"/api/reports/{report['id']}/visibility/conversation", headers=admin_h,
                           json={"visibility": "internal"}).status_code == 200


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


_LIVE_ACCESS = os.path.join(os.path.dirname(__file__), "..", "config", "live_access")
_QVD_BIN = os.path.join(os.path.dirname(__file__), "..", "..", "..", "tools", "qvd2parquet", "target", "release", "qvd2parquet")


@pytest.mark.parametrize("kind", ["duckdb", "qvd"])
def test_duckdb_and_qvd_rules_filter_each_reader(test_client, actors, create_user, login_user, whoami,
                                                 create_connection, monkeypatch, tmp_path, kind):
    """Grant-table rows, a per-resource source column and a column rule on a
    DuckDB (CSV views) and a QVD connection, previewed for three members and
    then published. The fixtures are tests/config/live_access."""
    import asyncio
    import shutil
    from app.services import custom_query_service
    from app.settings.config import settings

    monkeypatch.setattr(custom_query_service, "has_feature", lambda key: True)
    monkeypatch.setattr(settings.bow_config.features, "fabric_company_rls_activation", True)
    if kind == "qvd":
        if not os.path.isfile(_QVD_BIN):
            pytest.skip("qvd2parquet binary not built")
        import app.data_sources.clients.qvd_client as qvd_client
        from pathlib import Path
        monkeypatch.setattr(qvd_client, "_QVD2PARQUET_BIN", _QVD_BIN)
        monkeypatch.setattr(qvd_client, "_CACHE_DIR", Path(tmp_path) / "qvd_cache")
        pattern = os.path.abspath(os.path.join(_LIVE_ACCESS, "*.qvd"))
        asyncio.run(qvd_client.QVDClient(pattern).awarm_all())
        config = {"file_paths": pattern}
    else:
        for name in ("sales", "grants", "targets", "payroll"):
            shutil.copy(os.path.join(_LIVE_ACCESS, f"{name}.csv"), tmp_path / f"{name}.csv")
        config = {"uris": "\n".join(str(tmp_path / f"{n}.csv") for n in ("sales", "grants", "targets", "payroll"))}

    admin, org = actors.admin, actors.org
    emails = ("alice@example.com", "bob@example.com", "carol@example.com")
    ids = [admin.user_id]
    for email in emails:
        added = test_client.post(f"/api/organizations/{org}/members", headers=actors.headers(admin),
                                 json={"email": email, "organization_id": org, "role": "member"})
        assert added.status_code == 200, added.text
        create_user(name=email.split("@")[0], email=email, password="LocalFixture123!")
        ids.append(whoami(login_user(email, "LocalFixture123!"))["id"])
    engine = app_test_engine()
    with engine.begin() as db:
        db.execute(update(User).where(User.id.in_(ids)).values(is_verified=True))
    engine.dispose()

    conn = create_connection(name=f"Live {kind}", type=kind, config=config, user_token=admin.token, org_id=org)
    root, headers = f"/api/connections/{conn['id']}/company-policy", actors.headers(admin)
    policy = dict(
        reader_source="verified_email", grants_table="grants", employee_column="employee",
        company_column="company", source_column="resource",
        tables=[dict(table="sales", company_column="company", source="sales",
                     columns={"order_id": None, "company": None, "amount": None, "margin": ["alice@example.com"]}),
                dict(table="targets", company_column="company", source="targets")])
    schema_qualified = dict(policy, tables=[dict(policy["tables"][0], table="main.sales")])
    assert test_client.put(root + "/draft", headers=headers, json=schema_qualified).status_code == 422
    assert test_client.put(root + "/draft", headers=headers, json=policy).status_code == 200

    def preview(table, email, checked_column=None):
        params = {"table": table, "member_email": email, **({"checked_column": checked_column} if checked_column else {})}
        response = test_client.get(root + "/draft/preview", headers=headers, params=params)
        assert response.status_code == 200, response.text
        return response.json()

    alice = preview("sales", "alice@example.com", "margin")
    assert alice["checked_visible"] is True and alice["row_count"] == 2
    assert sorted(row[alice["columns"].index("company")] for row in alice["data"]) == ["ACME", "ACME"]
    bob = preview("sales", "bob@example.com", "margin")
    assert bob["checked_visible"] is False and "margin" not in bob["columns"] and bob["row_count"] == 2
    assert {row[bob["columns"].index("company")] for row in bob["data"]} == {"GLOBEX"}
    assert preview("targets", "bob@example.com")["data"] == [["INITECH", "EMEA", 3000]]
    assert preview("targets", "alice@example.com")["access_status"] == "denied"
    assert preview("sales", "carol@example.com")["access_status"] == "denied"

    broken = dict(policy, tables=[dict(policy["tables"][0], company_column="missing"), policy["tables"][1]])
    revision = test_client.get(root, headers=headers).json()["revision"]
    rejected = test_client.put(root, headers=headers, params={"revision": revision}, json=broken)
    assert rejected.status_code == 400 and "missing" in rejected.json()["detail"]
    assert test_client.get(root + "/coverage", headers=headers).json()["active"] is False
    assert test_client.post(root + "/activate", headers=headers, json=policy).status_code == 204
    assert test_client.get(root + "/coverage", headers=headers).json()["active"] is True
    # The destination of a protected connection is fixed while its rules are live.
    moved = test_client.put(f"/api/connections/{conn['id']}", headers=headers,
                            json={"config": {**config, **({"file_paths": "/tmp/*.qvd"} if kind == "qvd" else {"uris": "/tmp/x.csv"})}})
    assert moved.status_code == 409, moved.text


@pytest.mark.parametrize("access_connection", ["sqlite"], indirect=True)
def test_default_rule_protects_every_matching_table_through_the_grant_table(
        test_client, access_connection, actors, monkeypatch):
    """One default rule filters every table that has the filter column through
    the grant table, shows the rest in full, reports the tables it can't protect
    before publishing, and covers a table indexed after publishing."""
    import sqlite3

    from app.services import custom_query_service

    monkeypatch.setattr(custom_query_service, "has_feature", lambda key: True)
    root, headers = access_connection
    conn_root = root.removesuffix("/company-policy")
    admin, member = actors.admin, actors.member
    warehouse = json.loads(os.environ["BOW_ACCESS_SQLITE"])["database"]
    with sqlite3.connect(warehouse) as db:
        db.executescript(
            "CREATE TABLE grants(employee TEXT, company TEXT);"
            "CREATE TABLE costs(company TEXT, amount INTEGER); INSERT INTO costs VALUES ('101',1),('202',2);"
            "CREATE TABLE payroll(company INTEGER, salary INTEGER); INSERT INTO payroll VALUES (101, 5000);"
            "CREATE TABLE countries(code TEXT); INSERT INTO countries VALUES ('IL'),('US');")
        db.executemany("INSERT INTO grants VALUES (?,?)", [(admin.email, "101"), (member.email, "202")])
    _wait_for_indexing(test_client, conn_root, headers)
    assert test_client.post(conn_root + "/reindex", headers=headers).status_code == 200
    assert _wait_for_indexing(test_client, conn_root, headers)["status"] == "completed"
    engine = app_test_engine()
    with engine.begin() as db:
        db.execute(update(User).where(User.id.in_([admin.user_id, member.user_id])).values(is_verified=True))
    engine.dispose()
    table_ids = {t["name"]: t["id"] for t in test_client.get(conn_root + "/tables", headers=headers).json()}
    assert {"sales", "costs", "payroll", "countries", "grants"} <= set(table_ids)

    policy = {"reader_source": "verified_email", "grants_table": "grants", "employee_column": "employee",
              "company_column": "company", "tables": [],
              "default_rule": {"filter_columns": ["company"], "without_column": "all_rows"}}

    # Coverage of the unpublished draft: where each table's access would come from.
    coverage = test_client.post(root + "/coverage", headers=headers, json={"policy": policy}).json()
    status = {row["table"]: row["status"] for row in coverage["tables"]}
    assert status == {"costs": "default", "countries": "all_rows", "grants": "lookup",
                      "payroll": "default", "sales": "default"}
    assert coverage["counts"]["default"] == 3 and coverage["counts"]["all_rows"] == 1
    assert coverage["active"] is False
    only_default = test_client.post(root + "/coverage", headers=headers, params={"status": "default"},
                                    json={"policy": policy}).json()
    assert [row["table"] for row in only_default["tables"]] == ["costs", "payroll", "sales"]

    # payroll's INTEGER key can't match the grant table's TEXT key: reported, per table.
    checked = test_client.post(root + "/check", headers=headers, json=policy)
    assert checked.status_code == 200, checked.text
    assert [p["table"] for p in checked.json()["problems"]] == ["payroll"]
    revision = test_client.get(root, headers=headers).json()["revision"]
    refused = test_client.put(root, headers=headers, params={"revision": revision}, json=policy)
    assert refused.status_code == 400
    assert [p["table"] for p in refused.json()["problems"]] == ["payroll"]
    assert "payroll" in refused.json()["detail"]
    assert test_client.get(root, headers=headers).json()["live"] is None

    policy["default_rule"]["hidden"] = ["payroll"]
    assert test_client.post(root + "/check", headers=headers, json=policy).json()["problems"] == []
    published = test_client.put(root, headers=headers, params={"revision": revision}, json=policy)
    assert published.status_code == 200, published.text

    # Live: the signed-in admin's own reads go through the published policy.
    def rows(table):
        response = test_client.get(f"{conn_root}/tables/{table_ids[table]}/preview", headers=headers)
        assert response.status_code == 200, response.text
        return sorted(tuple(row) for row in response.json()["rows"])
    assert rows("sales") == [("101", 10)]
    assert rows("costs") == [("101", 1)]
    assert rows("countries") == [("IL",), ("US",)]
    for hidden in ("payroll", "grants"):
        assert test_client.get(f"{conn_root}/tables/{table_ids[hidden]}/preview", headers=headers).status_code == 404
    listed = {t["name"] for t in test_client.get(conn_root + "/tables", headers=headers).json()}
    assert {"sales", "costs", "countries"} <= listed and not {"payroll", "grants"} & listed

    # Previewing as the member shows the member's rows.
    preview = test_client.post(root + "/preview", headers=headers, json=policy,
                               params={"table": "sales", "member_email": member.email})
    assert preview.status_code == 200, preview.text
    assert preview.json()["data"] == [["202", 90]]

    # A table indexed after publishing is protected by the default rule at once.
    with sqlite3.connect(warehouse) as db:
        db.executescript("CREATE TABLE refunds(company TEXT, amount INTEGER);"
                         "INSERT INTO refunds VALUES ('101',3),('202',4);")
    assert test_client.post(conn_root + "/reindex", headers=headers).status_code == 200
    assert _wait_for_indexing(test_client, conn_root, headers)["status"] == "completed"
    table_ids = {t["name"]: t["id"] for t in test_client.get(conn_root + "/tables", headers=headers).json()}
    assert rows("refunds") == [("101", 3)]
    live = test_client.post(root + "/coverage", headers=headers, json={"policy": policy}).json()
    assert {row["table"]: row["status"] for row in live["tables"]}["refunds"] == "default"
    assert live["counts"]["protected"] == 4 and live["counts"]["excluded"] == 1


def test_a_saved_query_result_follows_the_readers_row_grant(test_client, actors, tmp_path, monkeypatch):
    """Row rules are decided when the query runs. A reader's stored result used
    to be served again after their grant was removed (the rows stayed
    readable), and after it came back (still none), until a forced refresh."""
    import sqlite3
    from app.services import custom_query_service

    monkeypatch.setattr(custom_query_service, "has_feature", lambda key: True)
    file = tmp_path / "warehouse.db"
    member = actors.member.email

    def grants(companies):
        with sqlite3.connect(file) as wh:
            wh.execute("DELETE FROM grants WHERE employee = ?", (member,))
            wh.executemany("INSERT INTO grants VALUES (?,?)", [(member, c) for c in companies])

    with sqlite3.connect(file) as wh:
        wh.executescript("CREATE TABLE sales(company TEXT, amount INTEGER);"
                         "CREATE TABLE grants(employee TEXT, company TEXT);"
                         "INSERT INTO sales VALUES ('101',10),('101',20),('101',30),('202',90);")
        wh.execute("INSERT INTO grants VALUES (?, '101'), (?, '202')", (actors.admin.email, actors.admin.email))
    grants(["101"])
    engine = app_test_engine()
    with engine.begin() as db:
        db.execute(update(User).where(User.id.in_([actors.admin.user_id, actors.member.user_id])).values(is_verified=True))
    engine.dispose()
    admin_h, member_h = actors.headers(actors.admin), actors.headers(actors.member)
    ds = test_client.post("/api/data_sources", headers=admin_h, json={
        "name": "Rules agent", "type": "sqlite", "config": {"database": str(file)}, "credentials": {},
        "auth_policy": "system_only", "is_public": True, "generate_summary": False,
        "generate_conversation_starters": False, "generate_ai_rules": False})
    assert ds.status_code == 200, ds.text
    ds_id = ds.json()["id"]
    conn_id = test_client.get(f"/api/data_sources/{ds_id}", headers=admin_h).json()["connections"][0]["id"]
    root = f"/api/connections/{conn_id}/company-policy"
    policy = {"reader_source": "verified_email", "grants_table": "grants", "employee_column": "employee",
              "company_column": "company", "tables": [{"table": "sales", "company_column": "company"}]}
    revision = test_client.get(root, headers=admin_h).json()["revision"]
    published = test_client.put(root, headers=admin_h, params={"revision": revision}, json=policy)
    assert published.status_code == 200, published.text

    test_client.get(f"/api/data_sources/{ds_id}/refresh_schema", headers=admin_h)
    enabled = test_client.post(f"/api/data_sources/{ds_id}/bulk_update_tables", headers=admin_h, json={"action": "activate"})
    assert enabled.status_code == 200, enabled.text

    code = ("def generate_df(ds_clients, excel_files, params):\n"
            "    return ds_clients[sorted(ds_clients)[0]].execute_query("
            "'SELECT company, amount FROM sales WHERE amount >= ' + str(int(params.get('min_amount') or 0)))\n")
    made = test_client.post("/api/entities", headers=admin_h, json={
        "type": "model", "title": "Sales by company", "code": code, "data": {}, "status": "published",
        "parameters": [{"name": "min_amount", "type": "number", "source": "input", "default": 0}],
        "data_source_ids": [ds_id]})
    assert made.status_code == 200, made.text

    def rows():
        r = test_client.post(f"/api/entities/{made.json()['id']}/run", headers=member_h, json={"params": {"min_amount": 5}})
        assert r.status_code == 200, r.text
        return len(r.json()["data"]["rows"])

    with_grant = rows()
    assert with_grant > 0 and rows() == with_grant
    grants([])
    assert rows() == 0, "an ordinary re-run after the grant is removed"
    grants(["101"])
    assert rows() == with_grant, "and after it is given back"
