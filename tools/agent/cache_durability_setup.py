#!/usr/bin/env python3
"""Connect the two 10M-row `shopdb` databases to a running BOW org for the
cache durability loop (docs/feedback-loops/cache-durability.md).

Each database is reached through tools/agent/cache_durability_proxy.py so the
loop can break the connection on command. Raises the organization's custom
table limits so a 10,000,000-row table is allowed.

    cd backend && CACHE_LOOP_PG_URL=postgresql://user:pw@127.0.0.1:15432/shopdb \\
        CACHE_LOOP_MSSQL_URL=mssql://sa:pw@127.0.0.1:15433/shopdb \\
        uv run python ../tools/agent/cache_durability_setup.py

Env: BOW_BASE_URL, BOW_ADMIN_EMAIL / BOW_ADMIN_PASSWORD (seed_org defaults),
CACHE_LOOP_MAX_ROWS (default 20000000), CACHE_LOOP_MAX_GB (default 8).
Prints {engine: {data_source_id, connection_id}}. Idempotent.
"""
import json
import os
import sys
import time

import httpx
from sqlalchemy.engine import make_url

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
EMAIL = os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com")
PASSWORD = os.environ.get("BOW_ADMIN_PASSWORD", "Password123!")

c = httpx.Client(base_url=BASE, timeout=600)
tok = c.post("/api/auth/jwt/login", data={"username": EMAIL, "password": PASSWORD}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}

r = c.put("/api/organization/settings", headers=H, json={"config": {
    "enable_custom_queries": {"value": True},
    "custom_table_max_rows": {"value": int(os.environ.get("CACHE_LOOP_MAX_ROWS", 20_000_000))},
    "custom_table_max_gb": {"value": int(os.environ.get("CACHE_LOOP_MAX_GB", 8))},
}})
if r.status_code != 200:
    sys.exit(f"could not set custom table settings: {r.status_code} {r.text[:300]}")


def engines():
    pg, mssql = os.environ.get("CACHE_LOOP_PG_URL"), os.environ.get("CACHE_LOOP_MSSQL_URL")
    if pg:
        u = make_url(pg)
        yield "postgres", {
            "name": "Shop 10M (Postgres)", "type": "postgresql",
            "config": {"host": u.host, "port": u.port or 5432, "database": u.database, "schema": "shop"},
            "credentials": {"user": u.username, "password": u.password},
        }
    if mssql:
        u = make_url(mssql)
        yield "mssql", {
            "name": "Shop 10M (SQL Server)", "type": "MSSQL",
            # The throwaway container has a self-signed certificate.
            "config": {"host": u.host, "port": u.port or 1433, "database": u.database, "encrypt": False},
            "credentials": {"user": u.username, "password": u.password},
        }


def data_source(engine: dict) -> dict:
    existing = next((d for d in c.get("/api/data_sources", headers=H).json() if d.get("name") == engine["name"]), None)
    if existing:
        return existing
    r = c.post("/api/data_sources", headers=H, json={**engine, "auth_policy": "system_only"})
    if r.status_code not in (200, 201):
        sys.exit(f"create data source failed: {r.status_code} {r.text[:500]}")
    return r.json()


def connection_id(ds: dict) -> str:
    ids = [x.get("id") for x in (ds.get("connections") or []) if x.get("id")]
    if not ids and ds.get("connection_id"):
        ids = [ds["connection_id"]]
    if not ids:
        full = c.get(f"/api/data_sources/{ds['id']}", headers=H).json()
        ids = [x.get("id") for x in (full.get("connections") or []) if x.get("id")]
    if not ids:
        sys.exit(f"data source {ds['id']} has no connection")
    return ids[0]


def wait_indexed(cid: str) -> None:
    for _ in range(90):
        p = c.get(f"/api/connections/{cid}/indexing", headers=H)
        body = p.json() if p.status_code == 200 else {}
        status = (body or {}).get("status") or (body or {}).get("state")
        if status in ("completed", "complete", "success", "done", "idle", None):
            return
        if status in ("failed", "error", "cancelled"):
            sys.exit(f"indexing failed: {body}")
        time.sleep(2)


summary = {}
for label, engine in engines():
    ds = data_source(engine)
    cid = connection_id(ds)
    wait_indexed(cid)
    summary[label] = {"data_source_id": ds["id"], "connection_id": cid}
if not summary:
    sys.exit("Set CACHE_LOOP_PG_URL and/or CACHE_LOOP_MSSQL_URL.")
print(json.dumps(summary, indent=2))
