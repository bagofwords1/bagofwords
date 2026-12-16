"""Sandbox for row-filter exceptions on connection access rules, driven
through the real API and UI against real PostgreSQL and SQL Server warehouses.

    cd backend
    BOW_ENCRYPTION_KEY=<fernet key> uv run python ../tools/agent/access_row_exemptions_live.py serve   # backend :8000
    uv run python ../tools/agent/access_row_exemptions_live.py seed                                    # org, 40 members, warehouses
    uv run python ../tools/agent/access_row_exemptions_live.py verify                                  # every member, both warehouses

`serve` runs the backend on its own SQLite file with an enterprise license
faked in-process (`rls` gates authoring access rules, `custom_roles` groups
and roles). Start the frontend separately (`cd frontend && yarn dev`).

`seed` creates an admin and 40 members through the real API (seed_org.py),
marks them verified (the identity provider's verification is outside the
sandbox), creates groups and roles, fills two warehouses and connects them:

* `orders(order_id, owner_email, region, amount, margin)`: 1-3 orders per
  member plus 5 owned by a former employee. The published rule shows a
  reader the orders whose `owner_email` is their own email; `margin` is
  hidden from everyone.
* `invoices(invoice_id, company, total)` filtered through
  `grants(employee, company)`: every member but the last holds one company.
* Exceptions: Avery Chen directly, the "Auditors" group (3 members), and the
  "Finance reviewers" role (held by one member directly and by the
  "Controllers" group). "EMEA leadership" is marked as synced from the
  identity provider, to show the warning when it is picked.

Warehouses come from BOW_ACCESS_POSTGRESQL / BOW_ACCESS_MSSQL (connection
config JSON with user and password); a missing one is skipped. Tables are
dropped and recreated on every seed. Data is synthetic; nothing here is real.
"""
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = Path(os.environ.get("BOW_BACKEND_DIR") or ROOT / "backend").resolve()
DB = Path(os.environ.get("BOW_SANDBOX_DB") or BACKEND / "db" / "access_row_exemptions_live.db").resolve()
PORT = int(os.environ.get("BOW_SANDBOX_PORT", "8000"))
BASE = f"http://127.0.0.1:{PORT}"
ADMIN, PASSWORD = "admin@acme.example", "Password123!"
STATE = DB.with_suffix(".json")

NAMES = [
    "Avery Chen", "Blake Okafor", "Casey Novak", "Dana Levi", "Emery Santos", "Finley Park", "Gray Moreau",
    "Harper Iyer", "Indigo Walsh", "Jordan Kim", "Kai Adeyemi", "Logan Rossi", "Morgan Haddad", "Noa Petrov",
    "Oakley Ruiz", "Parker Singh", "Quinn Larsen", "Reese Tanaka", "Sage Dubois", "Taylor Mensah",
    "Uri Cohen", "Val Romero", "Wren Fischer", "Xen Alvarez", "Yael Brooks", "Zion Murphy", "Ari Nakamura",
    "Bay Costa", "Cruz Lindqvist", "Drew Osei", "Eden Kowalski", "Fox Duarte", "Gil Ahmed", "Hollis Grant",
    "Ira Volkov", "Jules Bianchi", "Kit Oyelaran", "Lane Moreno", "Max Holm", "Nico Sato",
]
COMPANIES = ["ACME", "GLOBEX", "INITECH", "UMBRELLA", "HOOLI"]


def email(name):
    return name.lower().replace(" ", ".") + "@acme.example"


def serve():
    os.chdir(BACKEND)
    sys.path.insert(0, str(BACKEND))
    os.environ.setdefault("BOW_DATABASE_URL", f"sqlite:///{DB}")
    os.environ.setdefault("TEST_DATABASE_URL", f"sqlite:///{DB}")  # used when TESTING=true
    os.environ.setdefault("TESTING", "true")
    if not os.environ.get("BOW_ENCRYPTION_KEY"):
        sys.exit("Set BOW_ENCRYPTION_KEY to a fixed Fernet key: sign-ins and stored secrets depend on it.")
    from app.ee import license as lic

    lic._get_license_key = lambda: "sandbox"
    lic._validate_license_key = lambda key: lic.LicenseInfo(
        licensed=True, tier="enterprise", org_name="row-exceptions-sandbox",
        features=["rls", "custom_roles", "audit_logs"],
    )
    lic.clear_license_cache()

    from alembic.config import Config

    from alembic import command
    command.upgrade(Config(str(BACKEND / "alembic.ini")), "head")

    import uvicorn

    from main import app
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")


def _rows():
    orders, n = [], 0
    for i, name in enumerate(NAMES):
        for _ in range(i % 3 + 1):
            n += 1
            orders.append((n, email(name), ["EMEA", "AMER", "APAC"][n % 3], 120 * n, 15 * n))
    for _ in range(5):
        n += 1
        orders.append((n, "former.employee@acme.example", "EMEA", 120 * n, 15 * n))
    invoices = [(c * 5 + k + 1, company, 1000 + 250 * k) for c, company in enumerate(COMPANIES) for k in range(5)]
    grants = [(email(name), COMPANIES[i % len(COMPANIES)]) for i, name in enumerate(NAMES[:-1])]
    return orders, invoices, grants


def _fill(kind, cfg):
    sys.path.insert(0, str(BACKEND))
    from app.schemas.data_source_registry import resolve_client_class

    schema = "dbo" if kind == "MSSQL" else "public"
    client = resolve_client_class(kind)(**cfg)
    orders, invoices, grants = _rows()
    text = "VARCHAR(200)"
    with client.connect() as conn:
        for table in ("orders", "invoices", "grants"):
            conn.exec_driver_sql(f"DROP TABLE IF EXISTS {schema}.{table}")
        conn.exec_driver_sql(f"CREATE TABLE {schema}.orders (order_id INTEGER, owner_email {text}, region {text}, "
                             "amount INTEGER, margin INTEGER)")
        conn.exec_driver_sql(f"CREATE TABLE {schema}.invoices (invoice_id INTEGER, company {text}, total INTEGER)")
        conn.exec_driver_sql(f"CREATE TABLE {schema}.grants (employee {text}, company {text})")
        for table, rows in (("orders", orders), ("invoices", invoices), ("grants", grants)):
            for row in rows:
                values = ", ".join(str(v) if isinstance(v, int) else f"'{v}'" for v in row)
                conn.exec_driver_sql(f"INSERT INTO {schema}.{table} VALUES ({values})")
        conn.commit()
    return schema, len(orders), len(invoices)


def seed():
    import httpx

    members = [email(n) for n in NAMES]
    out = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "agent" / "seed_org.py"), "--base-url", BASE, "--email", ADMIN,
         "--password", PASSWORD, "--name", "Robin Admin", "--org-name", "Acme Analytics",
         *sum((["--invite", m] for m in members), []), "--db-path", str(DB)],
        capture_output=True, text=True, check=True, cwd=BACKEND).stdout
    summary = json.loads(out[out.index("{"):])
    with sqlite3.connect(DB) as db:
        db.execute(f"UPDATE users SET is_verified = 1 WHERE email IN ({','.join('?' * (len(members) + 1))})",
                   [ADMIN, *members])
        for name in NAMES:
            db.execute("UPDATE users SET name = ? WHERE email = ?", (name, email(name)))
    token = summary.get("admin", {}).get("token") or summary.get("token")
    org = summary["organization"]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": org}
    base = f"/api/organizations/{org}"
    with httpx.Client(base_url=BASE, headers=headers, timeout=180) as client:
        client.put("/api/organization/onboarding", json={"completed": True, "dismissed": True})
        ids = {row["user"]["email"]: row["user"]["id"] for row in client.get(base + "/members").json() if row.get("user")}

        def group(name, people):
            gid = client.post(base + "/groups", json={"name": name}).raise_for_status().json()["id"]
            for person in people:
                client.post(f"{base}/groups/{gid}/members", json={"user_id": ids[email(person)]}).raise_for_status()
            return gid

        auditors = group("Auditors", NAMES[1:4])
        controllers = group("Controllers", NAMES[5:7])
        leadership = group("EMEA leadership", NAMES[7:9])
        finance = client.post(base + "/roles", json={"name": "Finance reviewers", "permissions": []}).raise_for_status().json()["id"]
        for ptype, pid in (("user", ids[email(NAMES[4])]), ("group", controllers)):
            client.post(base + "/role-assignments", json={"role_id": finance, "principal_type": ptype,
                                                         "principal_id": pid}).raise_for_status()
        with sqlite3.connect(DB) as db:
            # As the identity provider's group sync would have stored it.
            db.execute("UPDATE groups SET external_provider = 'azure_ad', external_id = 'b7c1-emea' WHERE id = ?",
                       (leadership,))

        exemptions = [{"principal_type": "user", "principal_id": ids[email(NAMES[0])]},
                      {"principal_type": "group", "principal_id": auditors},
                      {"principal_type": "role", "principal_id": finance}]
        connections = {}
        for kind, env, label in (("postgresql", "BOW_ACCESS_POSTGRESQL", "Sales warehouse (PostgreSQL)"),
                                 ("MSSQL", "BOW_ACCESS_MSSQL", "Finance warehouse (SQL Server)")):
            if not os.environ.get(env):
                print(f"skipping {kind}: {env} is not set", file=sys.stderr)
                continue
            cfg = json.loads(os.environ[env])
            schema, total_orders, total_invoices = _fill(kind, cfg)
            params = dict(cfg)
            credentials = {k: params.pop(k) for k in ("user", "password") if k in params}
            created = client.post("/api/connections", json={"name": label, "type": kind, "config": params,
                                                            "credentials": credentials, "auth_policy": "system_only"})
            if created.status_code != 200:
                sys.exit(f"create {kind} connection -> {created.status_code} {created.text}")
            cid = created.json()["id"]
            for _ in range(240):
                state = client.get(f"/api/connections/{cid}/indexing")
                if state.status_code == 200 and state.json()["status"] in ("completed", "failed", "cancelled"):
                    break
                time.sleep(0.25)
            root = f"/api/connections/{cid}/company-policy"
            policy = {
                "reader_source": "verified_email",
                "grants_table": f"{schema}.grants", "employee_column": "employee", "company_column": "company",
                "tables": [
                    {"table": f"{schema}.orders", "company_column": "owner_email", "row_attribute": "user.email",
                     "columns": {"order_id": None, "owner_email": None, "region": None, "amount": None, "margin": []}},
                    {"table": f"{schema}.invoices", "company_column": "company"},
                ],
                "row_exemptions": exemptions,
            }
            revision = client.get(root).json()["revision"]
            published = client.put(root, params={"revision": revision}, json=policy)
            if published.status_code != 200:
                sys.exit(f"publish {kind} rules -> {published.status_code} {published.text}")
            connections[kind] = {"id": cid, "schema": schema, "orders": total_orders, "invoices": total_invoices}
    state = {"organization": org, "token": token, "connections": connections, "admin": ADMIN,
             "exempt": [NAMES[0], *NAMES[1:4], NAMES[4], *NAMES[5:7]]}
    STATE.write_text(json.dumps(state))
    print(json.dumps({k: v for k, v in state.items() if k != "token"}, indent=2))


def verify():
    """Preview every member on every warehouse and check what each one reads."""
    import httpx

    state = json.loads(STATE.read_text())
    headers = {"Authorization": f"Bearer {state['token']}", "X-Organization-Id": state["organization"]}
    exempt = set(state["exempt"])
    failures = 0
    with httpx.Client(base_url=BASE, headers=headers, timeout=120) as client:
        for kind, info in state["connections"].items():
            root = f"/api/connections/{info['id']}/company-policy/draft/preview"
            started = time.time()
            for i, name in enumerate(NAMES):
                got = {}
                for table in ("orders", "invoices"):
                    body = client.get(root, params={"table": f"{info['schema']}.{table}", "member_email": email(name)}).json()
                    got[table] = (body.get("row_count"), body.get("row_exemption"), body.get("columns"))
                is_exempt = name in exempt
                want_orders = info["orders"] if is_exempt else i % 3 + 1
                want_invoices = info["invoices"] if is_exempt else (5 if i < len(NAMES) - 1 else 0)
                ok = (got["orders"][0] == want_orders and got["invoices"][0] == want_invoices
                      and (got["orders"][1] is not None) == is_exempt and "margin" not in (got["orders"][2] or []))
                failures += not ok
                print(f"{kind:10} {name:16} {'exempt  ' if is_exempt else 'filtered'} orders={got['orders'][0]:>3} "
                      f"invoices={got['invoices'][0]:>3} {'ok' if ok else 'MISMATCH'}")
            print(f"{kind}: {len(NAMES)} members checked in {time.time() - started:.1f}s")
    print("FAILURES:", failures)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    {"serve": serve, "seed": seed, "verify": verify}[sys.argv[1] if len(sys.argv) > 1 else "serve"]()
