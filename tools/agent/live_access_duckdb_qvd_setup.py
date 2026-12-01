#!/usr/bin/env python3
"""Seed the live access rules loop for DuckDB and QVD connections
(docs/feedback-loops/duckdb-qvd-live-access-rules.md) through the real API.

Creates, as the admin of a running stack seeded by seed_org.py:
  - "Retail DuckDB": a duckdb connection over the CSV copies of
    tests/config/live_access (sales, grants, targets, payroll),
  - "Retail QVD": a qvd connection over the QVD files of the same fixture,
  - "Retail": one public agent using both,
  - the same access rules saved as a draft on each connection (grant table
    with a resource column, a margin column only alice@example.com sees).

Publishing is left to the UI (Manage connection -> Access rules) or to
--publish. Prints the ids as JSON.

    cd backend && uv run python ../tools/agent/live_access_duckdb_qvd_setup.py --data-dir /tmp/live-access
"""
import argparse
import json
import os
import shutil
import time

import httpx

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FIXTURES = os.path.join(ROOT, "backend", "tests", "config", "live_access")
TABLES = ("sales", "grants", "targets", "payroll")
POLICY = {
    "reader_source": "verified_email", "grants_table": "grants", "employee_column": "employee",
    "company_column": "company", "source_column": "resource",
    "tables": [
        {"table": "sales", "company_column": "company", "source": "sales",
         "columns": {"order_id": None, "company": None, "region": None, "amount": None,
                     "margin": ["alice@example.com"]}},
        {"table": "targets", "company_column": "company", "source": "targets"},
    ],
}

p = argparse.ArgumentParser()
p.add_argument("--base-url", default="http://localhost:8000")
p.add_argument("--email", default="admin@example.com")
p.add_argument("--password", default="Password123!")
p.add_argument("--data-dir", required=True, help="where the CSV copies go")
p.add_argument("--publish", action="store_true", help="publish the rules through the API too")
a = p.parse_args()

c = httpx.Client(base_url=a.base_url, timeout=120, trust_env=False)
tok = c.post("/api/auth/jwt/login", data={"username": a.email, "password": a.password}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}


def ok(r):
    if r.status_code >= 400:
        raise SystemExit(f"{r.request.method} {r.request.url} -> {r.status_code} {r.text[:400]}")
    return r.json() if r.content else None


os.makedirs(a.data_dir, exist_ok=True)
for name in TABLES:
    shutil.copy(os.path.join(FIXTURES, f"{name}.csv"), os.path.join(a.data_dir, f"{name}.csv"))

connections = {}
for name, kind, config in (
    ("Retail DuckDB", "duckdb", {"uris": "\n".join(os.path.join(a.data_dir, f"{n}.csv") for n in TABLES)}),
    ("Retail QVD", "qvd", {"file_paths": os.path.join(FIXTURES, "*.qvd")}),
):
    conn = ok(c.post("/api/connections", headers=H, json={
        "name": name, "type": kind, "config": config, "credentials": {}, "auth_policy": "system_only"}))
    connections[kind] = conn["id"]

agent = ok(c.post("/api/data_sources", headers=H, json={
    "name": "Retail", "connection_ids": list(connections.values()), "kind": "agent", "is_public": True,
    "generate_summary": False, "generate_conversation_starters": False, "generate_ai_rules": False,
    "use_llm_sync": False}))

# Indexing (and, for QVD, the Parquet warm-up) runs in the background.
for kind, cid in connections.items():
    for _ in range(90):
        tables = ok(c.get(f"/api/connections/{cid}/tables", headers=H))
        items = tables.get("items", tables) if isinstance(tables, dict) else tables
        if len(items) >= len(TABLES):
            break
        time.sleep(2)
    else:
        raise SystemExit(f"{kind} connection did not index its tables")

# A new multi-connection agent starts with no table selected: select them all,
# as an admin would on the agent's Tables page. Access is the rules' job.
ok(c.post(f"/api/data_sources/{agent['id']}/bulk_update_tables", headers=H, json={"action": "activate"}))

for kind, cid in connections.items():
    ok(c.put(f"/api/connections/{cid}/company-policy/draft", headers=H, json=POLICY))
    if a.publish:
        revision = ok(c.get(f"/api/connections/{cid}/company-policy", headers=H))["revision"]
        ok(c.put(f"/api/connections/{cid}/company-policy", headers=H, params={"revision": revision}, json=POLICY))

print(json.dumps({"organization_id": org, "agent_id": agent["id"], "connections": connections}, indent=2))
