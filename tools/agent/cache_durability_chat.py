#!/usr/bin/env python3
"""Ask the agent (a real LLM) questions over the 10M-row cached tables while
their refresh jobs succeed, run, and fail — the chat end of the cache
durability loop (docs/feedback-loops/cache-durability.md).

For each engine:
  G1  a count over the cached 10,000,000-row table matches the source, and
      the source saw no query while the agent answered;
  G2  a join of two cached tables on the same connection matches the source;
  G3  the same count is still answered, from the previous data, while a full
      refresh of that table is running (and after that refresh is stopped);
  G4  a table whose last refresh failed and is waiting to be retried still
      answers from the data it had.

Prereqs: the stack, a seeded org, an LLM (tools/agent/setup_haiku_llm.py with
ANTHROPIC_API_KEY in the environment), tools/agent/cache_durability_setup.py
and the proxies of tools/agent/cache_durability_proxy.py.

    cd backend && uv run python ../tools/agent/cache_durability_chat.py [--engine postgres]

Env: CACHE_LOOP_PG_URL / CACHE_LOOP_MSSQL_URL, CACHE_LOOP_PG_CONTROL /
CACHE_LOOP_MSSQL_CONTROL, CACHE_LOOP_CHAT_REPORT, BOW_BASE_URL,
BOW_ADMIN_EMAIL, BOW_ADMIN_PASSWORD. Exit code 0 only if every answer matched.
"""
import argparse
import json
import os
import re
import sys
import time

import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
EMAIL = os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com")
PASSWORD = os.environ.get("BOW_ADMIN_PASSWORD", "Password123!")
COLUMNS = "id, customer_id, status, region, amount, created_at, updated_at"

p = argparse.ArgumentParser()
p.add_argument("--engine", default="postgres,mssql")
args = p.parse_args()

c = httpx.Client(base_url=BASE, timeout=900, limits=httpx.Limits(max_keepalive_connections=0))
tok = c.post("/api/auth/jwt/login", data={"username": EMAIL, "password": PASSWORD}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}
results: list = []


def check(engine: str, case: str, ok: bool, detail: str = "") -> None:
    results.append({"engine": engine, "case": case, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  [{engine}] {case}{' — ' + detail if detail else ''}", flush=True)


def ask(ds_id: str, prompt: str, tables: tuple) -> dict:
    report = c.post("/api/reports", headers=H, json={
        "title": prompt[:60], "widget": None, "files": [], "data_sources": [ds_id]}).json()
    started = time.monotonic()
    r = c.post(f"/api/reports/{report['id']}/completions", headers=H, params={"background": False},
               json={"prompt": {"content": prompt, "widget_id": None, "step_id": None, "mentions": [{}]}})
    listing = c.get(f"/api/reports/{report['id']}/completions", headers=H).json()
    items = listing if isinstance(listing, list) else listing.get("completions") or listing.get("items") or []
    answer, everything = "", ""
    for comp in items:
        if comp.get("role") == "user":
            continue
        body = comp.get("completion")
        if isinstance(body, dict) and body.get("content"):
            answer = body["content"]
        for block in comp.get("completion_blocks") or []:
            if block.get("content") and len(block["content"]) > 3:
                answer = block["content"]
            everything += json.dumps(block, default=str)
    return {"http": r.status_code, "seconds": round(time.monotonic() - started, 1), "answer": answer,
            "all": everything, "read_cache": all(t in everything for t in tables), "report_id": report["id"]}


def numbers(text_: str) -> list:
    return [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text_ or "")]


def says(turn: dict, truth: float) -> bool:
    """The number is in the reply, or in what the agent's query returned."""
    return any(abs(n - truth) < 1 for n in numbers(turn["answer"])) or any(
        abs(n - truth) < 1 for n in numbers(turn["all"]))


def wait_for(predicate, timeout: float, every: float = 1.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(every)
    return None


def run(label: str, url: str, control: str, ds_name: str) -> None:
    ds = next((d for d in c.get("/api/data_sources", headers=H).json() if d.get("name") == ds_name), None)
    if not ds:
        sys.exit(f"{ds_name} is not set up; run cache_durability_setup.py first")
    cid = (ds.get("connections") or [{}])[0].get("id") or c.get(
        f"/api/data_sources/{ds['id']}", headers=H).json()["connections"][0]["id"]
    base = f"/api/connections/{cid}/custom-queries"
    u = make_url(url)
    if label == "mssql":
        u = u.set(drivername="mssql+pyodbc", query={"driver": "ODBC Driver 18 for SQL Server",
                                                    "TrustServerCertificate": "yes"})
    db = create_engine(u, isolation_level="AUTOCOMMIT", poolclass=NullPool)

    def scalar(sql: str) -> float:
        with db.connect() as conn:
            return float(conn.execute(text(sql)).scalar())

    def proxy(command: str) -> dict:
        return httpx.get(f"{control}/{command}", timeout=10).json()

    def table(name: str):
        return next((t for t in c.get(base, headers=H).json() if t["name"] == name), None)

    def settled(name: str, timeout: float = 900):
        return wait_for(lambda: (lambda t: t if t and not t.get("active_run") and not t.get("next_retry") else None)(
            table(name)), timeout, 2)

    def ensure(name: str, sql: str) -> dict:
        if not table(name):
            r = c.post(base, headers=H, json={
                "name": name, "definition_sql": sql, "refresh_schedule_mode": "interval",
                "refresh_interval_minutes": 1440, "activate_for_datasource_id": ds["id"]})
            if r.status_code != 200:
                sys.exit(f"create {name} failed: {r.status_code} {r.text[:300]}")
        t = settled(name)
        if t["last_refresh_status"] != "ok":
            c.post(f"{base}/{t['id']}/refresh", headers=H, params={"full": True})
            t = settled(name)
        return t

    proxy("pass")
    orders = ensure("orders_10m", f"SELECT {COLUMNS} FROM shop.orders")
    ensure("customers_cache", "SELECT id, name, region, segment FROM shop.customers")
    small = ensure("orders_small", f"SELECT {COLUMNS} FROM shop.orders WHERE id <= 300000")
    count_q = ("Using the orders_10m table, how many orders have the status 'returned'? "
               "Reply with the exact number.")

    # G1: the cache answers, the source is not touched.
    truth = scalar("SELECT COUNT(*) FROM shop.orders WHERE status = 'returned'")
    quiet = proxy("status")
    turn = ask(ds["id"], count_q, ("orders_10m",))
    after = proxy("status")
    sent = after["bytes_back"] - quiet["bytes_back"]
    check(label, "G1 a count over 10,000,000 cached rows matches the source",
          turn["http"] == 200 and says(turn, truth) and turn["read_cache"],
          f"source={truth:,.0f}; agent ({turn['seconds']}s): {turn['answer'][:140]!r}")
    check(label, "G1 the source saw no query while the agent answered",
          after["connections"] == quiet["connections"] and sent == 0,
          f"{after['connections'] - quiet['connections']} new connections, {sent} bytes from the source")

    # G2: two cached tables of one connection, joined.
    truth = scalar("SELECT COUNT(*) FROM shop.orders o JOIN shop.customers c ON c.id = o.customer_id "
                   "WHERE c.segment = 'enterprise' AND o.status = 'returned'")
    turn = ask(ds["id"], "Join orders_10m to customers_cache on orders_10m.customer_id = customers_cache.id. "
                         "How many orders with status 'returned' belong to customers in the 'enterprise' "
                         "segment? Reply with the exact number.", ("orders_10m", "customers_cache"))
    check(label, "G2 a join of two cached tables matches the source",
          turn["http"] == 200 and says(turn, truth) and turn["read_cache"],
          f"source={truth:,.0f}; agent ({turn['seconds']}s): {turn['answer'][:140]!r}")

    # G3: while the table is being refreshed, and after that refresh is stopped.
    truth = scalar("SELECT COUNT(*) FROM shop.orders WHERE status = 'returned'")
    c.post(f"{base}/{orders['id']}/refresh", headers=H, params={"full": True})
    wait_for(lambda: int(((table("orders_10m") or {}).get("active_run") or {}).get("rows_read") or 0) >= 500_000,
             180, 0.5)
    turn = ask(ds["id"], count_q, ("orders_10m",))
    still = (table("orders_10m") or {}).get("active_run")
    check(label, "G3 the agent answers from the previous data while a refresh of the table is running",
          turn["http"] == 200 and says(turn, truth) and bool(still),
          f"refresh still {still and still['status']} at {still and still['rows_read']:,} rows; "
          f"agent ({turn['seconds']}s): {turn['answer'][:120]!r}")
    c.post(f"{base}/{orders['id']}/refresh/stop", headers=H)
    stopped = settled("orders_10m", 60)
    turn = ask(ds["id"], count_q, ("orders_10m",))
    check(label, "G3 and after that refresh is stopped",
          stopped["last_refresh_status"] == "cancelled" and turn["http"] == 200 and says(turn, truth),
          f"table status {stopped['last_refresh_status']}; agent: {turn['answer'][:120]!r}")

    # G4: the last refresh failed and a retry is waiting.
    truth = scalar("SELECT COUNT(*) FROM shop.orders WHERE id <= 300000 AND status = 'paid'")
    proxy("refuse")
    try:
        c.post(f"{base}/{small['id']}/refresh", headers=H)
        failed = wait_for(lambda: (lambda t: t if t.get("next_retry") else None)(table("orders_small")), 90)
        turn = ask(ds["id"], "Using the orders_small table, how many orders have the status 'paid'? "
                             "Reply with the exact number.", ("orders_small",))
        check(label, "G4 a table whose refresh failed (retry waiting, source down) still answers",
              bool(failed) and failed["last_refresh_status"] == "error" and turn["http"] == 200 and says(turn, truth),
              f"table status {failed and failed['last_refresh_status']}; source={truth:,.0f}; "
              f"agent ({turn['seconds']}s): {turn['answer'][:120]!r}")
    finally:
        proxy("pass")
        c.post(f"{base}/{small['id']}/refresh/stop", headers=H)
        c.post(f"{base}/{small['id']}/refresh", headers=H)
        settled("orders_small", 120)
    c.post(f"{base}/{orders['id']}/refresh", headers=H, params={"full": True})
    settled("orders_10m")


ENGINES = {
    "postgres": ("CACHE_LOOP_PG_URL", "CACHE_LOOP_PG_CONTROL", "Shop 10M (Postgres)"),
    "mssql": ("CACHE_LOOP_MSSQL_URL", "CACHE_LOOP_MSSQL_CONTROL", "Shop 10M (SQL Server)"),
}
ran = False
for label in args.engine.split(","):
    url_env, control_env, name = ENGINES[label]
    if os.environ.get(url_env):
        ran = True
        run(label, os.environ[url_env], os.environ[control_env], name)
if not ran:
    sys.exit("Set CACHE_LOOP_PG_URL and/or CACHE_LOOP_MSSQL_URL.")
out = os.environ.get("CACHE_LOOP_CHAT_REPORT")
if out:
    with open(out, "w") as f:
        json.dump([{k: v for k, v in r.items()} for r in results], f, indent=2)
bad = [r for r in results if not r["ok"]]
print(f"\n{len(results) - len(bad)} passed, {len(bad)} failed")
sys.exit(1 if bad else 0)
