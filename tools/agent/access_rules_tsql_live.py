"""Sandbox for access rules on a SQL Server connection: ordinary T-SQL from the
agent (N'...' literals, sized casts, CONVERT, ISNULL, date functions) has to run
on the reader's rows. See docs/feedback-loops/2026-12-15-access-rules-tsql-coverage.md.

Needs a disposable SQL Server (the loop used the 2022 container) and the
Microsoft ODBC driver 18:

    docker run -d --name bow-mssql -e ACCEPT_EULA=Y -e MSSQL_SA_PASSWORD='<password>' -p 14330:1433 \
        mcr.microsoft.com/mssql/server:2022-latest
    export BOW_SANDBOX_MSSQL='{"host":"127.0.0.1","port":14330,"user":"sa","password":"<password>"}'

    cd backend
    BOW_ENCRYPTION_KEY=<fernet key> uv run python ../tools/agent/access_rules_tsql_live.py serve   # backend :8000
    uv run python ../tools/agent/access_rules_tsql_live.py seed                                    # org, warehouse, rules

`serve` runs the backend on its own SQLite file with an enterprise license
faked in-process (the `rls` feature gates access rules). Start the frontend
separately (`cd frontend && yarn dev`).

`seed` creates the admin through the real API (seed_org.py), marks them
verified, builds a synthetic purchasing warehouse (Hebrew supplier and buyer
names, text line numbers), connects it as a SQL Server connection and publishes
access rules: `dbo.purchase_orders` and `dbo.suppliers` are filtered by
`company_id` through `dbo.user_companies`, where the admin is granted company 1
of 3. Prints the ids as JSON. All data is invented.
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
DB = Path(os.environ.get("BOW_SANDBOX_DB") or BACKEND / "db" / "access_rules_tsql_live.db").resolve()
PORT = int(os.environ.get("BOW_SANDBOX_PORT", "8000"))
BASE = f"http://127.0.0.1:{PORT}"
ADMIN, PASSWORD = "admin@example.com", "Password123!"
WAREHOUSE = "bow_purchasing_demo"

SUPPLIERS = ["אלפא אספקה", "בטא לוגיסטיקה", "גמא תעשיות", "דלתא סחר"]
BUYERS = ["דנה", "יואב", "נועה"]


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
        licensed=True, tier="enterprise", org_name="access-rules-sandbox",
        features=["rls", "custom_roles", "audit_logs"],
    )
    lic.clear_license_cache()

    from alembic.config import Config

    from alembic import command
    command.upgrade(Config(str(BACKEND / "alembic.ini")), "head")

    import uvicorn

    from main import app
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")


def _server():
    config = os.environ.get("BOW_SANDBOX_MSSQL")
    if not config:
        sys.exit("Set BOW_SANDBOX_MSSQL to the disposable SQL Server's host, port, user and password (JSON).")
    return json.loads(config)


def _warehouse(server):
    import pyodbc

    conn = pyodbc.connect(
        "DRIVER={ODBC Driver 18 for SQL Server};"
        f"SERVER={server['host']},{server['port']};UID={server['user']};PWD={server['password']};"
        "Encrypt=yes;TrustServerCertificate=yes", autocommit=True)
    cur = conn.cursor()
    cur.execute(f"IF DB_ID('{WAREHOUSE}') IS NULL CREATE DATABASE {WAREHOUSE} COLLATE Hebrew_CI_AS")
    cur.execute(f"USE {WAREHOUSE}")
    for table in ("purchase_orders", "suppliers", "user_companies"):
        cur.execute(f"DROP TABLE IF EXISTS dbo.{table}")
    cur.execute("CREATE TABLE dbo.user_companies(employee VARCHAR(128), company_id INT)")
    cur.execute("CREATE TABLE dbo.suppliers(supplier_id INT, company_id INT, supplier_name NVARCHAR(100))")
    cur.execute("""CREATE TABLE dbo.purchase_orders(
        pur_ord INT, line VARCHAR(8), seq VARCHAR(8), company_id INT, supplier_id INT, buyer NVARCHAR(50),
        order_date DATE, line_creation_date DATETIME2 NULL, amount DECIMAL(18, 4))""")
    cur.execute("INSERT INTO dbo.user_companies VALUES (?, 1)", ADMIN)
    cur.executemany("INSERT INTO dbo.suppliers VALUES (?,?,?)",
                    [(company * 10 + i, company, name) for company in (1, 2, 3) for i, name in enumerate(SUPPLIERS)])
    rows = []
    for n in range(1, 241):
        company = n % 3 + 1
        rows.append((5000 + n // 3, str(n % 4 + 1), f"{n % 2 + 1:02d}", company, company * 10 + n % 4, BUYERS[n % 3],
                     f"2026-{n % 12 + 1:02d}-{n % 27 + 1:02d}",
                     None if n % 5 == 0 else f"2026-{n % 12 + 1:02d}-{n % 27 + 1:02d} 08:00:00",
                     round(n * 137.25 % 9000 + 50, 4)))
    cur.executemany("INSERT INTO dbo.purchase_orders VALUES (?,?,?,?,?,?,?,?,?)", rows)
    conn.close()


def seed():
    import httpx

    server = _server()
    out = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "agent" / "seed_org.py"), "--base-url", BASE, "--email", ADMIN,
         "--password", PASSWORD, "--org-name", "Acme Purchasing", "--db-path", str(DB)],
        capture_output=True, text=True, check=True, cwd=BACKEND).stdout
    summary = json.loads(out[out.index("{"):])
    with sqlite3.connect(DB) as db:
        db.execute("UPDATE users SET is_verified = 1 WHERE email = ?", (ADMIN,))
    _warehouse(server)
    token = summary.get("admin", {}).get("token") or summary.get("token")
    org = summary["organization"]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": org}
    with httpx.Client(base_url=BASE, headers=headers, timeout=120) as client:
        client.put("/api/organization/onboarding", json={"completed": True, "dismissed": True})
        created = client.post("/api/connections", json={
            "name": "Purchasing warehouse", "type": "MSSQL",
            # The container's certificate is self-signed and the client never trusts one.
            "config": {"host": server["host"], "port": server["port"], "database": WAREHOUSE, "schema": "dbo",
                       "encrypt": False},
            "credentials": {"user": server["user"], "password": server["password"]}, "auth_policy": "system_only"})
        if created.status_code != 200:
            sys.exit(f"create connection -> {created.status_code} {created.text}")
        connection = created.json()["id"]
        for _ in range(400):
            state = client.get(f"/api/connections/{connection}/indexing")
            if state.status_code == 200 and state.json()["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.25)
        tables = client.get(f"/api/connections/{connection}/tables").json()
        policy = {
            "reader_source": "verified_email", "grants_table": "dbo.user_companies",
            "employee_column": "employee", "company_column": "company_id",
            "tables": [{"table": "dbo.purchase_orders", "company_column": "company_id"},
                       {"table": "dbo.suppliers", "company_column": "company_id"}],
        }
        revision = client.get(f"/api/connections/{connection}/company-policy").json()["revision"]
        published = client.put(f"/api/connections/{connection}/company-policy", params={"revision": revision},
                               json=policy)
        if published.status_code != 200:
            sys.exit(f"publish access rules -> {published.status_code} {published.text}")
    print(json.dumps({"organization": org, "connection": connection, "tables": len(tables), "admin": ADMIN,
                      "password": "see seed_org defaults", "warehouse": WAREHOUSE,
                      "rules": "live: purchase_orders, suppliers by company_id (admin: company 1)"}, indent=2))


if __name__ == "__main__":
    {"serve": serve, "seed": seed}[sys.argv[1] if len(sys.argv) > 1 else "serve"]()
