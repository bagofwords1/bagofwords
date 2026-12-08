"""Row-filter exceptions on connection access rules, end to end, at org scale.

A workspace of 40 members reads a warehouse through published access rules:
`orders` is filtered by the reader's own email (the "global" per-user rule),
`invoices` by a grant table, and `margin` is hidden from everyone. A few
members are exempt from row filters — one directly, some through a group,
some through a role (assigned directly and inherited through a group).

What is promised, per member, through the real preview-as-member path (it
binds the member's identity and runs the same protected executor an agent
does):

- exempt members reach every row of both tables; everyone else reaches
  exactly their own rows, and a member without grants reaches none;
- exceptions are rows only: the hidden column stays hidden for everyone;
- membership changes apply on the next read (leave the group → filtered,
  join it → exempt), with no republish;
- an exception naming a principal that no longer exists can't be published,
  and only connection managers can publish exceptions at all;
- the query history marks reads that skipped row filters.

Runs on SQLite always. On PostgreSQL and SQL Server when a disposable,
writable warehouse is configured, as the other live access tests do:
BOW_ACCESS_POSTGRESQL / BOW_ACCESS_MSSQL hold the connection config (JSON,
with user and password) and BOW_ACCESS_MUTABLE_FIXTURE=1 allows this test to
create and drop its own tables there.
"""

import json
import os
import sqlite3
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, update

from app.models.user import User

MEMBERS = 40
ORPHAN_ORDERS = 5           # owned by someone who isn't a member
COMPANIES = 5
INVOICES_PER_COMPANY = 5
PASSWORD = "LocalFixture123!"


def _app_engine():
    return create_engine(os.environ["TEST_DATABASE_URL"]
                         .replace("sqlite+aiosqlite:", "sqlite:")
                         .replace("postgresql+asyncpg:", "postgresql:"))


def _orders_for(i):
    return i % 3 + 1


def _email(i):
    return f"member{i:02d}@example.com"


# ---------------------------------------------------------------------------
# Warehouse
# ---------------------------------------------------------------------------

def _rows():
    orders, n = [], 0
    for i in range(MEMBERS):
        for _ in range(_orders_for(i)):
            n += 1
            orders.append((n, _email(i), "EMEA" if n % 2 else "AMER", 10 * n, n))
    for _ in range(ORPHAN_ORDERS):
        n += 1
        orders.append((n, "former.employee@example.com", "APAC", 10 * n, n))
    invoices = [(c * INVOICES_PER_COMPANY + k + 1, f"C{c}", 100 + k)
                for c in range(COMPANIES) for k in range(INVOICES_PER_COMPANY)]
    # Every member but the last holds one company; the last holds none.
    grants = [(_email(i), f"C{i % COMPANIES}") for i in range(MEMBERS - 1)]
    return orders, invoices, grants


def _seed(execute, names, text_type, prefix):
    orders, invoices, grants = _rows()
    execute(f"CREATE TABLE {prefix}{names.orders} (order_id INTEGER, owner_email {text_type}, "
            f"region {text_type}, amount INTEGER, margin INTEGER)")
    execute(f"CREATE TABLE {prefix}{names.invoices} (invoice_id INTEGER, company {text_type}, total INTEGER)")
    execute(f"CREATE TABLE {prefix}{names.grants} (employee {text_type}, company {text_type})")
    for table, rows in ((names.orders, orders), (names.invoices, invoices), (names.grants, grants)):
        for row in rows:
            values = ", ".join(str(v) if isinstance(v, int) else "'" + v + "'" for v in row)
            execute(f"INSERT INTO {prefix}{table} VALUES ({values})")
    return len(orders), len(invoices)


@pytest.fixture(params=["sqlite", "postgresql", "mssql"])
def warehouse(request, tmp_path):
    kind = request.param
    suffix = uuid4().hex[:8]
    names = SimpleNamespace(orders=f"bx_orders_{suffix}", invoices=f"bx_invoices_{suffix}",
                            grants=f"bx_grants_{suffix}")
    if kind == "sqlite":
        path = tmp_path / "warehouse.db"
        with sqlite3.connect(path) as db:
            totals = _seed(db.execute, names, "TEXT", "")
        yield SimpleNamespace(kind="sqlite", type="sqlite", config={"database": str(path)}, credentials={},
                              qualify=lambda t: t, names=names, totals=totals)
        return

    key = "BOW_ACCESS_" + kind.upper()
    if not os.getenv(key) or os.getenv("BOW_ACCESS_MUTABLE_FIXTURE") != "1":
        pytest.skip(f"Requires a disposable, writable {kind} warehouse ({key}, BOW_ACCESS_MUTABLE_FIXTURE=1)")
    from app.schemas.data_source_registry import resolve_client_class

    cfg = json.loads(os.environ[key])
    connector = "MSSQL" if kind == "mssql" else kind
    schema = cfg.get("schema") or ("dbo" if kind == "mssql" else "public")
    client = resolve_client_class(connector)(**cfg)
    with client.connect() as conn:
        totals = _seed(conn.exec_driver_sql, names, "VARCHAR(200)", schema + ".")
        conn.commit()
    params = dict(cfg)
    credentials = {k: params.pop(k) for k in ("user", "password") if k in params}
    try:
        yield SimpleNamespace(kind=kind, type=connector, config=params, credentials=credentials,
                              qualify=lambda t: f"{schema}.{t}", names=names, totals=totals)
    finally:
        with client.connect() as conn:
            for table in vars(names).values():
                conn.exec_driver_sql(f"DROP TABLE {schema}.{table}")
            conn.commit()


# ---------------------------------------------------------------------------
# Workspace: an admin, 40 members, groups and roles
# ---------------------------------------------------------------------------

@pytest.fixture
def workspace(test_client, create_user, login_user, whoami):
    create_user(name="admin", email="rules.admin@example.com", password=PASSWORD)
    token = login_user("rules.admin@example.com", PASSWORD)
    me = whoami(token)
    org = me["organizations"][0]["id"]
    headers = {"Authorization": "Bearer " + token, "X-Organization-Id": org}
    base = f"/api/organizations/{org}"
    for i in range(MEMBERS):
        invited = test_client.post(base + "/members", headers=headers,
                                   json={"email": _email(i), "organization_id": org, "role": "member"})
        assert invited.status_code == 200, invited.text
        create_user(name=f"Member {i:02d}", email=_email(i), password=PASSWORD)
    listed = test_client.get(base + "/members", headers=headers)
    assert listed.status_code == 200, listed.text
    ids = {row["user"]["email"]: row["user"]["id"] for row in listed.json() if row.get("user")}
    users = [ids[_email(i)] for i in range(MEMBERS)]
    # Verifying an address is the identity provider's job, outside this test.
    engine = _app_engine()
    with engine.begin() as db:
        db.execute(update(User).where(User.id.in_(users + [me["id"]])).values(is_verified=True))
    engine.dispose()

    def group(name, members):
        made = test_client.post(base + "/groups", headers=headers, json={"name": name})
        assert made.status_code == 200, made.text
        for i in members:
            added = test_client.post(f"{base}/groups/{made.json()['id']}/members", headers=headers,
                                     json={"user_id": users[i]})
            assert added.status_code in (200, 201), added.text
        return made.json()["id"]

    def assign(role_id, principal_type, principal_id):
        made = test_client.post(base + "/role-assignments", headers=headers,
                                json={"role_id": role_id, "principal_type": principal_type, "principal_id": principal_id})
        assert made.status_code == 200, made.text

    return SimpleNamespace(org=org, headers=headers, base=base, users=users, group=group, assign=assign,
                           token_for=lambda i: login_user(_email(i), PASSWORD))


def test_forty_members_with_user_group_and_role_exceptions(test_client, warehouse, workspace, create_connection,
                                                            monkeypatch):
    from app.settings.config import settings
    monkeypatch.setattr(settings.bow_config.features, "fabric_company_rls_activation", True)
    ws, wh = workspace, warehouse
    users = ws.users

    auditors = ws.group("Auditors", [1, 2, 3])
    controllers = ws.group("Controllers", [5, 6])
    role = test_client.post(ws.base + "/roles", headers=ws.headers, json={"name": "Finance reviewers", "permissions": []})
    assert role.status_code == 200, role.text
    finance = role.json()["id"]
    ws.assign(finance, "user", users[4])            # the role, held directly
    ws.assign(finance, "group", controllers)        # and inherited through a group
    exempt = {0, 1, 2, 3, 4, 5, 6}

    connection = create_connection(name="Warehouse", type=wh.type, config=wh.config, credentials=wh.credentials,
                                   user_token=ws.headers["Authorization"][7:], org_id=ws.org)
    root = f"/api/connections/{connection['id']}/company-policy"
    orders, invoices, grants = (wh.qualify(t) for t in (wh.names.orders, wh.names.invoices, wh.names.grants))
    policy = {
        "reader_source": "verified_email",
        "grants_table": grants, "employee_column": "employee", "company_column": "company",
        "tables": [
            {"table": orders, "company_column": "owner_email", "row_attribute": "user.email",
             "columns": {"order_id": None, "owner_email": None, "region": None, "amount": None, "margin": []}},
            {"table": invoices, "company_column": "company"},
        ],
        "row_exemptions": [
            {"principal_type": "user", "principal_id": users[0]},
            {"principal_type": "group", "principal_id": auditors},
            {"principal_type": "role", "principal_id": finance},
        ],
    }

    # Only connection managers publish exceptions.
    revision = test_client.get(root, headers=ws.headers).json()["revision"]
    member_headers = {"Authorization": "Bearer " + ws.token_for(20), "X-Organization-Id": ws.org}
    assert test_client.put(root, headers=member_headers, params={"revision": revision}, json=policy).status_code in (403, 404)
    published = test_client.put(root, headers=ws.headers, params={"revision": revision}, json=policy)
    assert published.status_code == 200, published.text
    live = test_client.get(root, headers=ws.headers).json()["live"]
    assert len(live["row_exemptions"]) == 3

    all_orders, all_invoices = wh.totals

    def read(i, table):
        response = test_client.get(root + "/draft/preview", headers=ws.headers,
                                   params={"table": table, "member_email": _email(i)})
        assert response.status_code == 200, (i, table, response.text)
        return response.json()

    def check(i, is_exempt):
        o, v = read(i, orders), read(i, invoices)
        # Rows: everything when exempt, otherwise exactly the member's own.
        want_orders = all_orders if is_exempt else _orders_for(i)
        want_invoices = all_invoices if is_exempt else (INVOICES_PER_COMPANY if i < MEMBERS - 1 else 0)
        assert o["row_count"] == want_orders, (i, o)
        assert v["row_count"] == want_invoices, (i, v)
        assert (o["row_exemption"] is not None) is is_exempt, (i, o["row_exemption"])
        if not is_exempt:
            assert {row[o["columns"].index("owner_email")] for row in o["data"]} == {_email(i)}
        if not is_exempt and i == MEMBERS - 1:
            assert v["access_status"] == "denied"
        # Columns: margin is hidden from everyone, exempt or not.
        assert "margin" not in o["columns"] and o["visible_column_count"] == 4, (i, o["columns"])

    for i in range(MEMBERS):
        check(i, i in exempt)

    # The exception that matched is reported, so an admin can see why.
    assert read(0, orders)["row_exemption"] == {"principal_type": "user", "principal_id": users[0]}
    assert read(2, orders)["row_exemption"] == {"principal_type": "group", "principal_id": auditors}
    assert read(5, orders)["row_exemption"] == {"principal_type": "role", "principal_id": finance}

    # Group membership is read at query time: no republish needed either way.
    left = test_client.delete(f"{ws.base}/groups/{auditors}/members/{users[3]}", headers=ws.headers)
    assert left.status_code == 204, left.text
    joined = test_client.post(f"{ws.base}/groups/{auditors}/members", headers=ws.headers, json={"user_id": users[10]})
    assert joined.status_code in (200, 201), joined.text
    check(3, False)
    check(10, True)

    # An exception for a principal that no longer exists can't be published,
    # and the live rules stay as they were.
    ghost = ws.group("Temporary contractors", [11])
    assert test_client.delete(f"{ws.base}/groups/{ghost}", headers=ws.headers).status_code == 204
    stale = dict(policy, row_exemptions=policy["row_exemptions"] + [{"principal_type": "group", "principal_id": ghost}])
    revision = test_client.get(root, headers=ws.headers).json()["revision"]
    rejected = test_client.put(root, headers=ws.headers, params={"revision": revision}, json=stale)
    assert rejected.status_code == 400 and "exception" in rejected.json()["detail"].lower(), rejected.text
    assert test_client.get(root, headers=ws.headers).json()["live"] == live

    # Built-in roles are principals like any other: exempting "admin" exempts the
    # workspace admins and nobody else.
    roles = test_client.get(ws.base + "/roles", headers=ws.headers).json()
    admin_role = next(r["id"] for r in roles if r["name"] == "admin")
    admins = dict(policy, row_exemptions=[{"principal_type": "role", "principal_id": admin_role}])
    assert test_client.put(root, headers=ws.headers, params={"revision": revision}, json=admins).status_code == 200
    admin_read = test_client.get(root + "/draft/preview", headers=ws.headers, params={"table": orders}).json()
    assert admin_read["row_count"] == all_orders and admin_read["row_exemption"]["principal_id"] == admin_role
    for i in (0, 2, 5, 10, 25):
        check(i, False)

    # Removing every exception filters everyone again.
    revision = test_client.get(root, headers=ws.headers).json()["revision"]
    none = dict(policy, row_exemptions=[])
    assert test_client.put(root, headers=ws.headers, params={"revision": revision}, json=none).status_code == 200
    admin_read = test_client.get(root + "/draft/preview", headers=ws.headers, params={"table": orders}).json()
    assert admin_read["row_exemption"] is None and admin_read["access_status"] in ("empty", "denied")
    for i in (0, 2, 5, 10):
        check(i, False)

    # The query history says which reads skipped row filters, and why.
    history = test_client.get(f"/api/connections/{connection['id']}/queries", headers=ws.headers,
                              params={"limit": 500})
    assert history.status_code == 200, history.text
    statements = [e["protected_statement"] or "" for e in history.json()["items"]]
    marked = [s for s in statements if "row filters skipped" in s]
    assert marked, "exempt reads were not marked"
    assert all(any(pid in s for pid in (users[0], auditors, finance, admin_role)) for s in marked)
    assert any(s and "row filters skipped" not in s for s in statements)
