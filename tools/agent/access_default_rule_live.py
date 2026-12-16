"""Sandbox for the access-rules default rule (one rule for every table that has
the filter column), driven through the real API and UI.

    cd backend
    BOW_ENCRYPTION_KEY=<fernet key> uv run python ../tools/agent/access_default_rule_live.py serve   # backend :8000
    uv run python ../tools/agent/access_default_rule_live.py seed                                    # org, member, warehouse, connection

`serve` runs the backend on its own SQLite file with an enterprise license
faked in-process (the `rls` feature gates authoring access rules). Start the
frontend separately (`cd frontend && yarn dev`); it proxies /api to :8000.

`seed` creates the admin and a member through the real API (seed_org.py),
marks both verified (the identity provider's verification is outside the
sandbox), and connects a synthetic SQLite warehouse:

* `grants(employee, company_id)`: the admin is granted company 1, the member 2.
* 24 tables with an INTEGER `company_id`: covered by a default rule on `company_id`.
* `crm_accounts` filters on `org_id` instead (an alternative column name).
* `legacy_ledger` keeps `company_id` as TEXT: its key can't match the grant
  table's INTEGER key, so publishing reports it as needing attention.
* `countries`, `currencies`, `calendar`: reference data without the column.

Prints the ids it created as JSON. Data is synthetic; nothing here is real.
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
DB = Path(os.environ.get("BOW_SANDBOX_DB") or BACKEND / "db" / "access_default_rule_live.db").resolve()
WAREHOUSE = Path(os.environ.get("BOW_SANDBOX_WAREHOUSE") or BACKEND / "db" / "access_default_rule_warehouse.sqlite").resolve()
PORT = int(os.environ.get("BOW_SANDBOX_PORT", "8000"))
BASE = f"http://127.0.0.1:{PORT}"
ADMIN, MEMBER, PASSWORD = "admin@example.com", "member@example.com", "Password123!"

COMPANY_TABLES = [
    "orders", "order_lines", "invoices", "invoice_lines", "payments", "refunds", "shipments", "returns",
    "customers", "contacts", "contracts", "subscriptions", "renewals", "quotes", "opportunities", "leads",
    "tickets", "ticket_events", "usage_daily", "usage_monthly", "budgets", "forecasts", "expenses", "timesheets",
]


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


def _warehouse():
    WAREHOUSE.parent.mkdir(parents=True, exist_ok=True)
    if WAREHOUSE.exists():
        WAREHOUSE.unlink()
    with sqlite3.connect(WAREHOUSE) as db:
        db.execute("CREATE TABLE grants(employee TEXT, company_id INTEGER)")
        db.executemany("INSERT INTO grants VALUES (?,?)", [(ADMIN, 1), (MEMBER, 2)])
        for index, table in enumerate(COMPANY_TABLES):
            db.execute(f"CREATE TABLE {table}(id INTEGER PRIMARY KEY, company_id INTEGER, amount INTEGER, note TEXT)")
            db.executemany(f"INSERT INTO {table}(company_id, amount, note) VALUES (?,?,?)",
                           [(company, (index + 1) * 10 + row, f"company {company} row {row}")
                            for company in (1, 2, 3) for row in range(1, 4)])
        db.execute("CREATE TABLE crm_accounts(id INTEGER PRIMARY KEY, org_id INTEGER, account TEXT)")
        db.executemany("INSERT INTO crm_accounts(org_id, account) VALUES (?,?)",
                       [(1, "Acme North"), (2, "Globex South"), (3, "Initech East")])
        db.execute("CREATE TABLE legacy_ledger(company_id TEXT, entry TEXT)")
        db.executemany("INSERT INTO legacy_ledger VALUES (?,?)", [("1", "opening"), ("2", "opening")])
        db.execute("CREATE TABLE countries(code TEXT, name TEXT)")
        db.executemany("INSERT INTO countries VALUES (?,?)", [("IL", "Israel"), ("US", "United States"), ("DE", "Germany")])
        db.execute("CREATE TABLE currencies(code TEXT, symbol TEXT)")
        db.executemany("INSERT INTO currencies VALUES (?,?)", [("USD", "$"), ("EUR", "€")])
        db.execute("CREATE TABLE calendar(day TEXT, quarter TEXT)")
        db.executemany("INSERT INTO calendar VALUES (?,?)", [("2026-01-01", "Q1"), ("2026-04-01", "Q2")])


def seed():
    import httpx

    out = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "agent" / "seed_org.py"), "--base-url", BASE, "--email", ADMIN,
         "--password", PASSWORD, "--org-name", "Acme Analytics", "--invite", MEMBER, "--db-path", str(DB)],
        capture_output=True, text=True, check=True, cwd=BACKEND).stdout
    summary = json.loads(out[out.index("{"):])
    with sqlite3.connect(DB) as db:
        db.execute("UPDATE users SET is_verified = 1 WHERE email IN (?, ?)", (ADMIN, MEMBER))
    _warehouse()
    token = summary.get("admin", {}).get("token") or summary.get("token")
    org = summary["organization"]["id"]
    headers = {"Authorization": f"Bearer {token}", "X-Organization-Id": org}
    with httpx.Client(base_url=BASE, headers=headers, timeout=120) as client:
        client.put("/api/organization/onboarding", json={"completed": True, "dismissed": True})
        created = client.post("/api/connections", json={
            "name": "Acme warehouse", "type": "sqlite", "config": {"database": str(WAREHOUSE)},
            "credentials": {}, "auth_policy": "system_only"})
        if created.status_code != 200:
            sys.exit(f"create connection -> {created.status_code} {created.text}")
        connection = created.json()["id"]
        for _ in range(200):
            state = client.get(f"/api/connections/{connection}/indexing")
            if state.status_code == 200 and state.json()["status"] in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.25)
        tables = client.get(f"/api/connections/{connection}/tables").json()
    print(json.dumps({"organization": org, "connection": connection, "tables": len(tables),
                      "admin": ADMIN, "member": MEMBER, "password": "see seed_org defaults",
                      "warehouse": str(WAREHOUSE)}, indent=2))


if __name__ == "__main__":
    {"serve": serve, "seed": seed}[sys.argv[1] if len(sys.argv) > 1 else "serve"]()
