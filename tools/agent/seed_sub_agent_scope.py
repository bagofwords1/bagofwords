#!/usr/bin/env python3
"""Seed a nested agent-folder tree for the sub-agent scope loop
(docs/feedback-loops/sub-agent-scope.md), through the real API.

    Company<tag>/
      Sales/
        EMEA/       → agent "EMEA Orders"      (orders, revenue in EUR)
        Americas/   → agent "Americas Orders"  (orders, revenue in USD)
      Finance/      → agent "Finance Budget"   (budget lines)
    (no folder)     → agent "Loose Inventory"  (stock levels)

Each region folder carries a published rule naming its currency, so a child
scoped to one region shows which folder knowledge it got. Prints JSON with
the ids and paths. Reads BOW_BASE_URL / BOW_ADMIN_EMAIL / BOW_ADMIN_PASSWORD.

    cd backend && uv run python ../tools/agent/seed_sub_agent_scope.py [--out DIR]
"""
import argparse
import json
import os
import sqlite3
import time
import uuid
from pathlib import Path

import httpx

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
EMAIL = os.environ.get("BOW_ADMIN_EMAIL") or os.environ.get("BOW_EMAIL") or "admin@example.com"
PASSWORD = os.environ.get("BOW_ADMIN_PASSWORD") or os.environ.get("BOW_PASSWORD") or "Password123!"


def make_db(path: Path, ddl: str, rows_sql: list):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    con = sqlite3.connect(path)
    con.executescript(ddl)
    for sql in rows_sql:
        con.execute(sql)
    con.commit()
    con.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path(__file__).resolve().parents[2] / "backend" / "db" / "sub_agent_scope"))
    args = ap.parse_args()
    out = Path(args.out)
    tag = uuid.uuid4().hex[:4]

    orders = "CREATE TABLE orders (order_id INTEGER PRIMARY KEY, country TEXT, order_date TEXT, revenue REAL);"
    dbs = {
        "emea": (out / "emea.db", orders, [
            "INSERT INTO orders VALUES (1,'Germany','2026-10-01',1200.0)",
            "INSERT INTO orders VALUES (2,'France','2026-10-02',800.0)",
            "INSERT INTO orders VALUES (3,'Spain','2026-10-05',500.0)",
        ]),
        "americas": (out / "americas.db", orders, [
            "INSERT INTO orders VALUES (1,'USA','2026-10-01',3000.0)",
            "INSERT INTO orders VALUES (2,'Brazil','2026-10-03',700.0)",
        ]),
        "finance": (out / "finance.db", "CREATE TABLE budget (line TEXT, amount REAL);", [
            "INSERT INTO budget VALUES ('marketing',50000)", "INSERT INTO budget VALUES ('payroll',250000)",
        ]),
        "loose": (out / "loose.db", "CREATE TABLE stock (sku TEXT, qty INTEGER);", [
            "INSERT INTO stock VALUES ('A-1',10)",
        ]),
    }
    for path, ddl, rows in dbs.values():
        make_db(path, ddl, rows)

    c = httpx.Client(base_url=BASE, timeout=120)
    tok = c.post("/api/auth/jwt/login", data={"username": EMAIL, "password": PASSWORD}).json()["access_token"]
    org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
    H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}

    def api(method, path, **kw):
        r = c.request(method, "/api/" + path, headers=H, **kw)
        assert r.is_success, (method, path, r.status_code, r.text[:500])
        return r.json()

    company = api("POST", "folders", json={"name": f"Company{tag}"})["id"]
    sales = api("POST", "folders", json={"name": "Sales", "parent_id": company})["id"]
    emea = api("POST", "folders", json={"name": "EMEA", "parent_id": sales})["id"]
    americas = api("POST", "folders", json={"name": "Americas", "parent_id": sales})["id"]
    finance = api("POST", "folders", json={"name": "Finance", "parent_id": company})["id"]

    spec = [
        ("emea", "EMEA Orders", emea, "Orders and revenue for European countries."),
        ("americas", "Americas Orders", americas, "Orders and revenue for North and South America."),
        ("finance", "Finance Budget", finance, "Company budget lines."),
        ("loose", "Loose Inventory", None, "Warehouse stock levels."),
    ]
    agents = {}
    for key, name, folder, desc in spec:
        ds = api("POST", "data_sources", json={
            "name": f"{name} {tag}", "type": "sqlite", "config": {"database": str(dbs[key][0])},
            "credentials": {}, "description": desc, "is_public": True,
        })
        # The schema is indexed in the background after creation: activate
        # once its table exists, or the agent has nothing to query.
        for _ in range(60):
            r = api("POST", f"data_sources/{ds['id']}/bulk_update_tables", json={"action": "activate", "filter": None})
            if r.get("total_selected"):
                break
            time.sleep(1)
        else:
            raise SystemExit(f"no tables appeared for {name}")
        if folder:
            api("PUT", f"folders/items/agent/{ds['id']}/placement", json={"parent_id": folder})
        agents[key] = {"id": ds["id"], "name": ds["name"]}

    api("POST", f"folders/{emea}/knowledge/instructions",
        json={"title": "EMEA currency", "text": "EMEA revenue is in EUR: always state amounts with the € sign."})
    api("POST", f"folders/{americas}/knowledge/instructions",
        json={"title": "Americas currency", "text": "Americas revenue is in USD: always state amounts with the $ sign."})

    print(json.dumps({
        "tag": tag, "org_id": org,
        "folders": {"company": company, "sales": sales, "emea": emea, "americas": americas, "finance": finance},
        "paths": {"emea": f"Company{tag} / Sales / EMEA", "americas": f"Company{tag} / Sales / Americas",
                  "sales": f"Company{tag} / Sales"},
        "agents": agents,
    }, indent=2))


if __name__ == "__main__":
    main()
