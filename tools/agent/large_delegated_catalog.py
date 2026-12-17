#!/usr/bin/env python3
"""Large delegated catalog: set up an agent whose user can see more tables than
one SQL statement can bind, then build that user's schema context and report
time, statement count and the widest statement.

Sandbox tool (not a test). Loop: docs/feedback-loops/large-delegated-catalog-bind-limit.md

    # a warehouse with ~45k tables (tools/agent/fixtures/large_catalog_warehouse.sql)
    cd backend
    uv run python ../tools/agent/large_delegated_catalog.py setup     # via the API
    uv run python ../tools/agent/large_delegated_catalog.py profile   # in-process

`setup` drives the real API as the admin: creates a PostgreSQL agent with
"Require user authentication" (user_required), indexes the shared catalog with
the service login, saves the admin's OWN warehouse login, builds their per-user
catalog, and activates a few tables spread across it. `profile` needs the
backend's BOW_DATABASE_URL (it imports the app and reads the same database).
State is kept in --state (default /tmp/large_delegated_catalog.json).
"""
import argparse
import asyncio
import json
import sys
import time

ACTIVE = ["erp.sales_orders", "erp.ledger_00007", "erp.ledger_32766", "erp.ledger_44999"]


def _client(a):
    import httpx
    c = httpx.Client(base_url=a.base_url, timeout=1800, trust_env=False)
    tok = c.post("/api/auth/jwt/login", data={"username": a.email, "password": a.password}).json()["access_token"]
    org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
    c.headers.update({"Authorization": f"Bearer {tok}", "X-Organization-Id": org})
    return c


def _wait_indexing(c, cid):
    t = time.time()
    while True:
        p = c.get(f"/api/connections/{cid}/indexing").json() or {}
        if p.get("status") in ("completed", "failed", "cancelled", None):
            print(f"  indexing {p.get('status')} in {time.time() - t:.0f}s ({p.get('progress_done')} items)")
            if p.get("status") != "completed":
                sys.exit(f"indexing ended {p.get('status')}: {p.get('error')}")
            return
        time.sleep(5)


def setup(a):
    c = _client(a)
    ds = c.post("/api/data_sources", json={
        "name": "ERP Warehouse", "type": "postgresql",
        "config": {"host": a.pg_host, "port": a.pg_port, "database": "warehouse", "schema": "erp",
                   "sslmode": "disable"},
        "credentials": {"user": "wh_svc", "password": "svc_pw"},
        "auth_policy": "user_required",
    })
    ds.raise_for_status()
    ds = ds.json()
    cid = c.get(f"/api/data_sources/{ds['id']}").json()["connections"][0]["id"]
    print("agent", ds["id"], "connection", cid)
    print("indexing the shared catalog (service login)")
    c.post(f"/api/connections/{cid}/refresh").raise_for_status()
    _wait_indexing(c, cid)
    print("saving the admin's own warehouse login and building their catalog")
    c.post(f"/api/data_sources/{ds['id']}/my-credentials", json={
        "auth_mode": "userpass", "credentials": {"user": "wh_analyst", "password": "analyst_pw"},
    }).raise_for_status()
    c.post(f"/api/connections/{cid}/my-schema/refresh", params={"background": "true"}).raise_for_status()
    _wait_indexing(c, cid)
    r = c.put(f"/api/data_sources/{ds['id']}/update_tables_status", json={"activate": ACTIVE, "deactivate": []})
    r.raise_for_status()
    print("activated", r.json())
    json.dump({"data_source_id": ds["id"], "connection_id": cid, "email": a.email}, open(a.state, "w"))
    print("state ->", a.state)


async def _profile(a):
    import main  # noqa: F401 — registers mappers; uvicorn only runs under __main__
    from sqlalchemy import event, select
    from sqlalchemy.orm import selectinload
    from app.dependencies import async_session_maker, engine
    from app.models.data_source import DataSource
    from app.models.organization import Organization
    from app.models.user import User
    from app.ai.context.builders.schema_context_builder import SchemaContextBuilder

    st = json.load(open(a.state))
    n, widest, sql = [0], [0], [0.0]

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def _b(conn, cur, stmt, params, ctx, many):
        conn.info.setdefault("t", []).append(time.perf_counter())

    @event.listens_for(engine.sync_engine, "after_cursor_execute")
    def _a(conn, cur, stmt, params, ctx, many):
        sql[0] += time.perf_counter() - conn.info["t"].pop()
        n[0] += 1
        widest[0] = max(widest[0], len(params) if params else 0)

    async with async_session_maker() as db:
        ds = (await db.execute(select(DataSource).options(selectinload(DataSource.connections))
                               .where(DataSource.id == st["data_source_id"]))).scalar_one()
        org = await db.get(Organization, ds.organization_id)
        user = (await db.execute(select(User).where(User.email == st["email"]))).scalar_one()
        for active_only in (True, False) if a.all else (True,):
            n[0], widest[0], sql[0] = 0, 0, 0.0
            t = time.perf_counter()
            ctx = await SchemaContextBuilder(db, [ds], org, None, user=user).build(active_only=active_only)
            tables = [tb for d in ctx.data_sources for tb in (d.tables or [])]
            so = next((tb for tb in tables if tb.name.endswith("sales_orders")), None)
            print(json.dumps({
                "active_only": active_only, "seconds": round(time.perf_counter() - t, 2),
                "sql_seconds": round(sql[0], 2), "statements": n[0], "widest_statement_binds": widest[0],
                "tables": len(tables), "sales_orders_columns": [c.name for c in so.columns] if so else None,
            }))


def main_():
    p = argparse.ArgumentParser()
    p.add_argument("command", choices=["setup", "profile"])
    p.add_argument("--base-url", default="http://localhost:8000")
    p.add_argument("--email", default="admin@example.com")
    p.add_argument("--password", default="Password123!")
    p.add_argument("--pg-host", default="localhost")
    p.add_argument("--pg-port", type=int, default=5432)
    p.add_argument("--state", default="/tmp/large_delegated_catalog.json")
    p.add_argument("--all", action="store_true", help="profile also active_only=False (renders every table)")
    a = p.parse_args()
    setup(a) if a.command == "setup" else asyncio.run(_profile(a))


if __name__ == "__main__":
    main_()
