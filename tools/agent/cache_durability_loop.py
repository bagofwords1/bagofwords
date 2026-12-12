#!/usr/bin/env python3
"""The live cache durability loop: cache 10,000,000 rows from PostgreSQL and
SQL Server, then stop refreshes, break the source and kill workers, and check
that each refresh ends the way docs/feedback-loops/cache-durability.md says.

Prereqs: the stack with at least two backend workers, a seeded org, the two
`shopdb` databases behind tools/agent/cache_durability_proxy.py, and
tools/agent/cache_durability_setup.py. Run on the backend's host (it kills a
worker by pid and reads the cached files to compare them with the source):

    cd backend && uv run python ../tools/agent/cache_durability_loop.py [--only a,c] [--engine postgres]

Env:
    CACHE_LOOP_PG_URL / CACHE_LOOP_MSSQL_URL          the databases, through the proxies
    CACHE_LOOP_PG_CONTROL / CACHE_LOOP_MSSQL_CONTROL  the proxies' control URLs
    CACHE_LOOP_APP_DB_URL, BOW_ENCRYPTION_KEY         to open the cached files
    CACHE_LOOP_BACKEND_PIDFILE, CACHE_LOOP_BACKEND_START  for the restart case
    CACHE_LOOP_MAX_SECONDS    the backend's BOW_CUSTOM_TABLE_MAX_SECONDS, for `--only t`
    CACHE_LOOP_REPORT         write the results here as JSON
    BOW_BASE_URL, BOW_ADMIN_EMAIL, BOW_ADMIN_PASSWORD

Groups: a caching, b job model, c stop, d failure and retry, e logs and
errors, r restart (PostgreSQL only), t time limit (needs a backend started
with a short BOW_CUSTOM_TABLE_MAX_SECONDS; not part of the default run).

Point it only at disposable databases: it creates logins and changes rows.
Exit code 0 only if every check passed.
"""
import argparse
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import time

import httpx
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
EMAIL = os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com")
PASSWORD = os.environ.get("BOW_ADMIN_PASSWORD", "Password123!")
ROWS = 10_000_000
BIG_SQL = "SELECT id, customer_id, status, region, amount, created_at, updated_at FROM shop.orders"
SMALL_SQL = BIG_SQL + " WHERE id <= 300000"
MEDIUM_SQL = BIG_SQL + " WHERE id <= 2000000"

p = argparse.ArgumentParser()
p.add_argument("--only", default="a,b,c,d,e,r")
p.add_argument("--engine", default="postgres,mssql")
args = p.parse_args()
GROUPS = set(args.only.split(","))

# No keep-alive: every request picks a worker afresh, so Stop regularly lands
# on a different worker than the one running the refresh.
c = httpx.Client(base_url=BASE, timeout=120, limits=httpx.Limits(max_keepalive_connections=0))
results: list = []
seen_secrets: list = []


def login() -> dict:
    tok = c.post("/api/auth/jwt/login", data={"username": EMAIL, "password": PASSWORD}).json()["access_token"]
    org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
    return {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}


H = login()


def check(engine: str, case: str, ok: bool, detail: str = "") -> bool:
    results.append({"engine": engine, "case": case, "ok": bool(ok), "detail": detail})
    print(f"{'PASS' if ok else 'FAIL'}  [{engine}] {case}{' — ' + detail if detail else ''}", flush=True)
    return bool(ok)


def wait_for(predicate, timeout: float, every: float = 1.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            value = predicate()
        except (httpx.HTTPError, KeyError, IndexError):
            value = None
        if value:
            return value
        time.sleep(every)
    return None


class Engine:
    def __init__(self, label: str, url: str, control: str, ids: dict):
        self.label, self.control = label, control
        self.cid, self.ds_id = ids["connection_id"], ids["data_source_id"]
        u = make_url(url)
        self.url = u
        seen_secrets.append(u.password)
        if label == "mssql":
            sa = u.set(drivername="mssql+pyodbc", query={
                "driver": "ODBC Driver 18 for SQL Server", "TrustServerCertificate": "yes"})
        else:
            sa = u
        # Not pooled: the proxy cuts connections, this script's included.
        self.db = create_engine(sa, isolation_level="AUTOCOMMIT", poolclass=NullPool)
        self.base = f"/api/connections/{self.cid}/custom-queries"

    # the source, directly
    def scalar(self, sql: str, **params):
        with self.db.connect() as conn:
            return conn.execute(text(sql), params).scalar()

    def execute(self, sql: str, **params) -> None:
        with self.db.connect() as conn:
            conn.execute(text(sql), params)

    def totals(self, where: str = "1=1") -> tuple:
        with self.db.connect() as conn:
            n, total, top = conn.execute(text(
                f"SELECT COUNT(*), SUM(amount), MAX(id) FROM shop.orders WHERE {where}")).one()
        return int(n), float(total), int(top)

    def queries_on_orders(self) -> int:
        """Statements reading shop.orders that the source is still running."""
        if self.label == "mssql":
            return self.scalar(
                "SELECT COUNT(*) FROM sys.dm_exec_requests r CROSS APPLY sys.dm_exec_sql_text(r.sql_handle) t "
                "WHERE t.text LIKE '%shop.orders%' AND r.session_id <> @@SPID")
        return self.scalar(
            "SELECT COUNT(*) FROM pg_stat_activity WHERE state = 'active' AND query ILIKE '%shop.orders%' "
            "AND pid <> pg_backend_pid()")

    def proxy(self, command: str) -> dict:
        return httpx.get(f"{self.control}/{command}", timeout=10).json()

    # the API
    def tables(self, cid: str | None = None) -> list:
        return c.get(f"/api/connections/{cid or self.cid}/custom-queries", headers=H).json()

    def table(self, tid: str, cid: str | None = None) -> dict:
        return next(t for t in self.tables(cid) if t["id"] == tid)

    def runs(self, tid: str, cid: str | None = None) -> list:
        return c.get(f"/api/connections/{cid or self.cid}/custom-queries/{tid}/runs", headers=H,
                     params={"limit": 20}).json()["runs"]

    def run(self, tid: str, run_id: str, cid: str | None = None) -> dict:
        return c.get(f"/api/connections/{cid or self.cid}/custom-queries/{tid}/runs/{run_id}", headers=H).json()

    def settled(self, tid: str, timeout: float = 900, cid: str | None = None):
        """The table once nothing is running and no retry is waiting."""
        def done():
            t = self.table(tid, cid)
            return t if not t.get("active_run") and not t.get("next_retry") else None
        return wait_for(done, timeout, every=2)

    def ensure(self, name: str, sql: str, cid: str | None = None, ds_id: str | None = None, **extra) -> dict:
        existing = next((t for t in self.tables(cid) if t["name"] == name), None)
        if existing:
            return self.settled(existing["id"], cid=cid) or existing
        r = c.post(f"/api/connections/{cid or self.cid}/custom-queries", headers=H, json={
            "name": name, "definition_sql": sql, "refresh_schedule_mode": "interval",
            "refresh_interval_minutes": 1440, "activate_for_datasource_id": ds_id or self.ds_id, **extra})
        if r.status_code != 200:
            sys.exit(f"create {name} failed: {r.status_code} {r.text[:400]}")
        return self.settled(r.json()["id"], cid=cid)

    def refresh(self, tid: str, full: bool = False, cid: str | None = None) -> tuple:
        started = time.monotonic()
        r = c.post(f"/api/connections/{cid or self.cid}/custom-queries/{tid}/refresh", headers=H,
                   params={"full": full})
        return r, time.monotonic() - started

    def stop(self, tid: str, cid: str | None = None) -> tuple:
        started = time.monotonic()
        r = c.post(f"/api/connections/{cid or self.cid}/custom-queries/{tid}/refresh/stop", headers=H)
        return r.json(), time.monotonic() - started

    def loading(self, tid: str, rows: int = 1, timeout: float = 180):
        """The active run once it has read at least `rows` rows."""
        def reading():
            run = self.table(tid).get("active_run")
            return run if run and int(run.get("rows_read") or 0) >= rows else None
        return wait_for(reading, timeout, every=0.5)


def cached_totals(table_id: str) -> tuple:
    """(count, sum(amount), max(id)) read from the table's cached file."""
    code = (
        "import sys, json, sqlalchemy as sa\n"
        "from app.data_sources.fast import artifacts\n"
        "e = sa.create_engine(sys.argv[1])\n"
        "with e.connect() as conn:\n"
        "    path, key = conn.execute(sa.text('select artifact_path, artifact_key_enc from connection_tables "
        "where id = :i'), {'i': sys.argv[2]}).one()\n"
        "con = artifacts.connect_encrypted(path, artifacts.decrypt_key(key), read_only=True)\n"
        "name = [r[0] for r in con.execute('show tables').fetchall() if not r[0].startswith('_')][0]\n"
        "print(json.dumps([float(x) for x in con.execute(f'select count(*), sum(amount), max(id) from \"{name}\"')"
        ".fetchone()]))\n"
    )
    out = subprocess.run([sys.executable, "-c", code, os.environ["CACHE_LOOP_APP_DB_URL"], table_id],
                         capture_output=True, text=True, cwd=os.getcwd(),
                         env={**os.environ, "BOW_DATABASE_URL": os.environ["CACHE_LOOP_APP_DB_URL"]})
    if out.returncode != 0:
        print(out.stderr[-600:], file=sys.stderr)
        return (-1, -1.0, -1)
    n, total, top = json.loads(out.stdout.strip().splitlines()[-1])
    return int(n), float(total), int(top)


def same(a: tuple, b: tuple) -> bool:
    return a[0] == b[0] and abs(a[1] - b[1]) < 0.01 and a[2] == b[2]


def messages(run: dict) -> list:
    return [e.get("message", "") for e in run.get("events") or []]


def worker_pid(run: dict) -> int | None:
    m = re.search(r"pid (\d+)", run.get("worker") or "")
    return int(m.group(1)) if m else None


# ── the groups ───────────────────────────────────────────────────────────

def group_a(e: Engine, big: dict) -> None:
    # A2 first: it changes rows at the source, and A1 then caches all of them.
    incr = e.ensure("orders_incr", MEDIUM_SQL, refresh_mode="merge",
                    refresh_config={"cursor_column": "updated_at", "unique_key": ["id"], "lookback_seconds": 60})
    now = "SYSUTCDATETIME()" if e.label == "mssql" else "(now() AT TIME ZONE 'UTC')"
    e.execute(f"UPDATE shop.orders SET amount = amount + 1, updated_at = {now} WHERE id <= 2000000 AND id % 2000 = 7")
    e.refresh(incr["id"])
    incr = e.settled(incr["id"])
    last = e.runs(incr["id"])[0]
    truth = e.totals("id <= 2000000")
    cached = cached_totals(incr["id"])
    check(e.label, "A2 an incremental refresh reads only the changed rows and the cache equals the source",
          last["status"] == "success" and last["mode"] != "full" and 0 < (last["rows_read"] or 0) < 50000
          and same(cached, truth),
          f"mode={last['mode']} rows_read={last['rows_read']} cache={cached} source={truth}")

    r, seconds = e.refresh(big["id"], full=True)
    big = e.settled(big["id"])
    first = e.runs(big["id"])[0]
    truth = e.totals()
    check(e.label, "A1 10,000,000 rows cached in one refresh; the request itself returns at once",
          big["no_rows"] == ROWS and big["last_refresh_status"] == "ok" and first["status"] == "success"
          and seconds < 3,
          f"rows={big['no_rows']:,} in {first['elapsed_ms'] / 1000:.0f}s, request {seconds:.2f}s, "
          f"file {(big.get('artifact_bytes') or 0) / 1e6:.0f} MB")
    cached = cached_totals(big["id"])
    check(e.label, "A1 cached count, sum(amount) and max(id) equal the source", same(cached, truth),
          f"cache={cached} source={truth}")

    settings = lambda rows: c.put("/api/organization/settings", headers=H, json={
        "config": {"custom_table_max_rows": {"value": rows}}})
    settings(5_000_000)
    try:
        e.refresh(big["id"], full=True)
        after = e.settled(big["id"], 300)
        last = e.runs(big["id"])[0]
        check(e.label, "A3 over the default 5,000,000-row limit: refused, not retried, previous data kept",
              last["status"] == "failed" and "5,000,000" in (last["error"] or "") and not last["next_retry_at"]
              and after["no_rows"] == ROWS and same(cached_totals(big["id"]), e.totals()),
              (last["error"] or "")[:200])
    finally:
        settings(20_000_000)


def group_b(e: Engine, big: dict) -> None:
    r, seconds = e.refresh(big["id"], full=True)
    body = r.json()
    run = body.get("active_run") or {}
    check(e.label, "B1 Refresh answers at once with the run it queued",
          r.status_code == 200 and seconds < 3 and run.get("status") in ("pending", "running"),
          f"{seconds:.2f}s status={run.get('status')}")
    again, _ = e.refresh(big["id"], full=True)
    check(e.label, "B2 a second Refresh joins the run in flight instead of starting another",
          (again.json().get("active_run") or {}).get("id") == run.get("id")
          and sum(1 for x in e.runs(big["id"]) if x["status"] in ("pending", "running")) == 1)
    e.loading(big["id"])
    e.stop(big["id"])
    e.settled(big["id"], 60)

    if e.label != "postgres":
        return
    names = [f"queue_{i}" for i in range(6)]
    made = [e.ensure(n, BIG_SQL + " WHERE id <= 1500000") for n in names]
    for t in made:
        e.refresh(t["id"], full=True)
    waited = False
    deadline = time.monotonic() + 240
    while time.monotonic() < deadline:
        active = [t.get("active_run") for t in e.tables() if t["name"] in names and t.get("active_run")]
        # One refresh at a time per connection; the rest are held as pending.
        if [a["status"] for a in active].count("running") == 1 and any(
                a["status"] == "pending" and a.get("phase") == "queued" for a in active):
            waited = True
        if not active:
            break
        time.sleep(0.5)
    final = [t for t in e.tables() if t["name"] in names]
    check(e.label, "B3 six refreshes at once: some wait for their turn, all finish",
          waited and all(t["last_refresh_status"] == "ok" and t["no_rows"] == 1_500_000 for t in final),
          f"saw a queued run: {waited}; rows {[t['no_rows'] for t in final]}")


def group_c(e: Engine, big: dict) -> None:
    truth = e.totals()
    e.refresh(big["id"], full=True)
    e.loading(big["id"], rows=1_000_000)
    out, seconds = e.stop(big["id"])
    after = e.settled(big["id"], 30)
    last = e.runs(big["id"])[0]
    time.sleep(2)
    check(e.label, "C1 Stop mid-load: stopped in seconds, named, previous data kept, not retried",
          out.get("stopped") and last["status"] == "cancelled" and seconds < 12
          and "Stopped by" in (last["error"] or "") and not last["next_retry_at"]
          and after and after["no_rows"] == ROWS and same(cached_totals(big["id"]), truth),
          f"stop took {seconds:.1f}s; {last['error']!r}; table status {after and after['last_refresh_status']}")
    check(e.label, "C1 the source is no longer running the query", e.queries_on_orders() == 0,
          f"{e.queries_on_orders()} statements still running")

    crossed = None
    for attempt in range(1, 9):
        e.refresh(big["id"], full=True)
        run = e.loading(big["id"])
        e.stop(big["id"])
        e.settled(big["id"], 30)
        detail = e.run(big["id"], run["id"])
        m = re.search(r"received by worker pid (\d+)", " ".join(messages(detail)))
        if detail["status"] == "cancelled" and m and int(m.group(1)) != worker_pid(detail):
            crossed = (attempt, worker_pid(detail), int(m.group(1)))
            break
    check(e.label, "C2 Stop received by a different worker than the one running the refresh",
          crossed is not None, f"attempt {crossed[0]}: ran on pid {crossed[1]}, stop received by pid {crossed[2]}"
          if crossed else "never landed on the other worker in 8 tries")

    e.refresh(big["id"], full=True)
    e.loading(big["id"])
    e.proxy("stall")
    time.sleep(4)
    try:
        out, seconds = e.stop(big["id"])
        after = e.settled(big["id"], 30)
        last = e.runs(big["id"])[0]
        check(e.label, "C3 Stop while the source has gone silent",
              last["status"] == "cancelled" and seconds < 12 and after and after["no_rows"] == ROWS,
              f"stop took {seconds:.1f}s, status {last['status']}")
    finally:
        e.proxy("drop")


def group_d(e: Engine, big: dict) -> None:
    truth = e.totals()
    # D1: the connection drops mid-load, once.
    e.proxy("drop?after=60000000&times=1")
    e.refresh(big["id"], full=True)
    failed = wait_for(lambda: next((r for r in e.runs(big["id"])[:2] if r["status"] == "failed"), None), 240)
    serving = e.table(big["id"])
    check(e.label, "D1 dropped connection: the run fails with the step and a retry time, old data still served",
          bool(failed) and "while loading rows" in (failed["error"] or "") and failed["next_retry_at"]
          and serving["no_rows"] == ROWS,
          (failed or {}).get("error", "no failed run")[:260])
    after = e.settled(big["id"], 600)
    runs_ = e.runs(big["id"])
    retry = runs_[0]
    check(e.label, "D1 the retry runs by itself as its own run and succeeds",
          retry["trigger"] == "retry" and retry["attempt"] == 2 and retry["status"] == "success"
          and retry["retry_of_run_id"] == (failed or {}).get("id") and after["last_refresh_status"] == "ok"
          and same(cached_totals(big["id"]), truth),
          f"attempt {retry['attempt']} {retry['status']} in {(retry['elapsed_ms'] or 0) / 1000:.0f}s")
    e.proxy("pass")

    # D2: the worker running the refresh is killed outright.
    e.refresh(big["id"], full=True)
    run = e.loading(big["id"], rows=500_000)
    pid = worker_pid(run)
    os.kill(pid, signal.SIGKILL)
    killed_at = time.monotonic()
    reaped = wait_for(lambda: (lambda r: r if r["status"] == "failed" else None)(e.run(big["id"], run["id"])), 180)
    took = time.monotonic() - killed_at
    check(e.label, "D2 killed worker: the run is closed by another worker, says why, and is retried",
          bool(reaped) and "stopped reporting" in (reaped["error"] or "") and reaped["next_retry_at"],
          f"closed {took:.0f}s after kill -9 of pid {pid}: {(reaped or {}).get('error', '')[:200]!r}")
    after = e.settled(big["id"], 600)
    retry = e.runs(big["id"])[0]
    check(e.label, "D2 the retry succeeds on a live worker and the data is right",
          retry["trigger"] == "retry" and retry["status"] == "success" and worker_pid(retry) != pid
          and after["last_refresh_status"] == "ok" and same(cached_totals(big["id"]), truth),
          f"retry ran on pid {worker_pid(retry)}")

    # D3: an error that waiting will not fix is not retried.
    view = "shop.orders_loop_view"
    e.execute(f"DROP VIEW IF EXISTS {view}")
    e.execute(f"CREATE VIEW {view} AS SELECT id, amount FROM shop.orders WHERE id <= 100000")
    gone = e.ensure("orders_view", f"SELECT id, amount FROM {view}")
    e.execute(f"DROP VIEW {view}")
    e.refresh(gone["id"])
    after = e.settled(gone["id"], 120)
    last = e.runs(gone["id"])[0]
    check(e.label, "D3 a query the source rejects: failed with the source's words, no retry, old data kept",
          last["status"] == "failed" and not last["next_retry_at"] and "orders_loop_view" in (last["error"] or "")
          and after["no_rows"] == 100000 and last["attempt"] == 1,
          (last["error"] or "")[:260])

    # D4: wrong password, on a connection with its own login.
    secret, changed = "Lp" + secrets.token_hex(8) + "aA1!", "Lp" + secrets.token_hex(8) + "bB2!"
    seen_secrets.extend([secret, changed])
    if e.label == "mssql":
        e.execute("IF SUSER_ID('cache_loop_ro') IS NOT NULL DROP LOGIN cache_loop_ro")
        e.execute("IF USER_ID('cache_loop_ro') IS NOT NULL DROP USER cache_loop_ro")
        e.execute(f"CREATE LOGIN cache_loop_ro WITH PASSWORD = '{secret}', CHECK_POLICY = OFF")
        e.execute("CREATE USER cache_loop_ro FOR LOGIN cache_loop_ro")
        e.execute("GRANT SELECT ON SCHEMA::shop TO cache_loop_ro")
        kind, config = "MSSQL", {"host": e.url.host, "port": e.url.port, "database": e.url.database,
                                 "encrypt": False}
    else:
        e.execute("DROP OWNED BY cache_loop_ro") if e.scalar(
            "SELECT 1 FROM pg_roles WHERE rolname = 'cache_loop_ro'") else None
        e.execute("DROP ROLE IF EXISTS cache_loop_ro")
        e.execute(f"CREATE ROLE cache_loop_ro LOGIN PASSWORD '{secret}'")
        e.execute("GRANT USAGE ON SCHEMA shop TO cache_loop_ro")
        e.execute("GRANT SELECT ON ALL TABLES IN SCHEMA shop TO cache_loop_ro")
        kind, config = "postgresql", {"host": e.url.host, "port": e.url.port, "database": e.url.database,
                                      "schema": "shop"}
    name = f"Shop own login ({e.label})"
    ds = next((d for d in c.get("/api/data_sources", headers=H).json() if d.get("name") == name), None)
    if ds:
        c.delete(f"/api/data_sources/{ds['id']}", headers=H)
    r = c.post("/api/data_sources", headers=H, json={
        "name": name, "type": kind, "config": config, "auth_policy": "system_only",
        "credentials": {"user": "cache_loop_ro", "password": secret}})
    if r.status_code not in (200, 201):
        check(e.label, "D4 wrong password is not retried", False, f"setup: {r.status_code} {r.text[:200]}")
    else:
        ds = r.json()
        cid = (ds.get("connections") or [{}])[0].get("id") or c.get(
            f"/api/data_sources/{ds['id']}", headers=H).json()["connections"][0]["id"]
        locked = e.ensure("orders_own_login", SMALL_SQL, cid=cid, ds_id=ds["id"])
        if e.label == "mssql":
            e.execute(f"ALTER LOGIN cache_loop_ro WITH PASSWORD = '{changed}'")
        else:
            e.execute(f"ALTER ROLE cache_loop_ro PASSWORD '{changed}'")
        e.proxy("drop")  # a pooled session would still be logged in with the old password
        e.refresh(locked["id"], cid=cid)
        after = e.settled(locked["id"], 120, cid=cid)
        last = e.runs(locked["id"], cid=cid)[0]
        detail = json.dumps(e.run(locked["id"], last["id"], cid=cid))
        check(e.label, "D4 wrong password: failed once, not retried, old data kept, password not shown",
              last["status"] == "failed" and not last["next_retry_at"] and last["attempt"] == 1
              and after["no_rows"] == 300000 and secret not in detail and changed not in detail,
              (last["error"] or "")[:260])

    # D5: the source is down for longer than the retries last.
    small = e.ensure("orders_small", SMALL_SQL)
    e.proxy("refuse")
    try:
        e.refresh(small["id"])
        first = wait_for(lambda: next((r for r in e.runs(small["id"])[:1] if r["status"] == "failed"), None), 90)
        waiting = e.table(small["id"]).get("next_retry")
        out, _ = e.stop(small["id"])
        time.sleep(25)
        check(e.label, "D5 Stop calls off a retry that is waiting",
              bool(first) and bool(waiting) and out.get("stopped") and not e.table(small["id"]).get("next_retry")
              and e.runs(small["id"])[0]["id"] == first["id"],
              f"retry was due {waiting and waiting.get('at')}")
        # By id, not by count: the run list is a page, so its length stops growing.
        before = {r["id"] for r in e.runs(small["id"])}
        e.refresh(small["id"])
        after = e.settled(small["id"], 300)
        chain = [r for r in e.runs(small["id"]) if r["id"] not in before]
        last = chain[0]
        check(e.label, "D5 source down throughout: four attempts, then it stops trying and says so",
              [r["attempt"] for r in reversed(chain)] == [1, 2, 3, 4] and all(r["status"] == "failed" for r in chain)
              and not last["next_retry_at"] and after["no_rows"] == 300000 and after["last_refresh_status"] == "error",
              f"attempts {[r['attempt'] for r in reversed(chain)]}; last: {(last['error'] or '')[:200]!r}")
    finally:
        e.proxy("pass")
    e.refresh(small["id"])
    healed = e.settled(small["id"], 120)
    check(e.label, "D5 once the source is back, Refresh works again",
          healed["last_refresh_status"] == "ok" and not healed.get("last_refresh_error"))


def group_e(e: Engine, big: dict) -> None:
    # A first attempt: a retry's log opens differently.
    ok_run = next(r for r in e.runs(big["id"]) if r["status"] == "success" and r["attempt"] == 1)
    lines = messages(e.run(big["id"], ok_run["id"]))
    wanted = ["Queued (worker", "Connecting to the source", "The source estimates", "Query sent to the source",
              "First rows received", "Loaded 5,000,000 rows", "Publishing the new data", "Done: 10,000,000 rows"]
    missing = [w for w in wanted if not any(w in line for line in lines)]
    check(e.label, "E1 a successful run's log names every step", not missing,
          f"{len(lines)} lines" if not missing else f"missing {missing}")
    leaked = []
    for t in e.tables():
        for r in e.runs(t["id"]):
            blob = json.dumps(e.run(t["id"], r["id"])) + json.dumps(t)
            leaked += [t["name"] for s in seen_secrets if s and s in blob]
    check(e.label, "E2 no run log, error or table carries a database password", not leaked, str(leaked[:3]))


def group_r(e: Engine, big: dict) -> None:
    pidfile, start = os.environ.get("CACHE_LOOP_BACKEND_PIDFILE"), os.environ.get("CACHE_LOOP_BACKEND_START")
    if e.label != "postgres" or not pidfile or not start:
        return
    truth = e.totals()
    e.refresh(big["id"], full=True)
    run = e.loading(big["id"], rows=500_000)
    os.kill(int(open(pidfile).read().strip()), signal.SIGTERM)
    time.sleep(8)
    subprocess.run(start, shell=True, check=True)
    global H
    H = login()
    closed = e.run(big["id"], run["id"])
    after = e.settled(big["id"], 600)
    retry = e.runs(big["id"])[0]
    check(e.label, "R1 backend restarted mid-refresh: the run is closed as interrupted and retried after the restart",
          closed["status"] == "failed" and retry["id"] != run["id"] and retry["trigger"] == "retry"
          and retry["status"] == "success" and after["last_refresh_status"] == "ok"
          and same(cached_totals(big["id"]), truth),
          f"{closed['error']!r}; retry {retry['status']} on pid {worker_pid(retry)}")


def group_t(e: Engine, big: dict) -> None:
    limit = float(os.environ.get("CACHE_LOOP_MAX_SECONDS") or 0)
    if not limit:
        sys.exit("--only t needs CACHE_LOOP_MAX_SECONDS, the backend's BOW_CUSTOM_TABLE_MAX_SECONDS")
    medium = e.ensure("orders_medium", MEDIUM_SQL)
    e.refresh(medium["id"], full=True)
    e.loading(medium["id"])
    started = time.monotonic()
    e.proxy("stall")
    try:
        failed = wait_for(lambda: next((r for r in e.runs(medium["id"])[:1] if r["status"] == "failed"), None),
                          limit + 90)
        took = time.monotonic() - started
    finally:
        e.proxy("drop")
    check(e.label, "T1 a source that goes silent: the run ends at the time limit and is retried",
          bool(failed) and took < limit + 60 and "exceeded the" in (failed["error"] or "")
          and failed["next_retry_at"],
          f"ended after {took:.0f}s (limit {limit:.0f}s): {(failed or {}).get('error', '')[:220]!r}")
    after = e.settled(medium["id"], 300)
    check(e.label, "T1 the retry succeeds once the source answers again",
          after and after["last_refresh_status"] == "ok" and after["no_rows"] == 2_000_000)


def main() -> int:
    setup = c.get("/api/data_sources", headers=H).json()
    wanted = {"postgres": ("CACHE_LOOP_PG_URL", "CACHE_LOOP_PG_CONTROL", "Shop 10M (Postgres)"),
              "mssql": ("CACHE_LOOP_MSSQL_URL", "CACHE_LOOP_MSSQL_CONTROL", "Shop 10M (SQL Server)")}
    ran = False
    for label in args.engine.split(","):
        url_env, control_env, name = wanted[label]
        if not os.environ.get(url_env):
            continue
        ds = next((d for d in setup if d.get("name") == name), None)
        if not ds:
            sys.exit(f"{name} is not set up; run cache_durability_setup.py first")
        cid = (ds.get("connections") or [{}])[0].get("id") or c.get(
            f"/api/data_sources/{ds['id']}", headers=H).json()["connections"][0]["id"]
        e = Engine(label, os.environ[url_env], os.environ[control_env],
                   {"connection_id": cid, "data_source_id": ds["id"]})
        e.proxy("pass")
        ran = True
        started = time.monotonic()
        created = time.monotonic()
        exists = any(t["name"] == "orders_10m" for t in e.tables())
        big = e.ensure("orders_10m", BIG_SQL)
        if not exists:
            print(f"      [{label}] orders_10m created and cached in {time.monotonic() - created:.0f}s", flush=True)
        for key, group in (("a", group_a), ("b", group_b), ("c", group_c), ("d", group_d), ("e", group_e),
                           ("r", group_r), ("t", group_t)):
            if key in GROUPS:
                try:
                    group(e, big)
                except Exception as error:  # a crashed group is a failed group
                    check(label, f"group {key} did not complete", False, f"{type(error).__name__}: {error}"[:300])
                    e.proxy("pass")
                    e.settled(big["id"], 600)
                big = e.table(big["id"])
        print(f"      [{label}] {time.monotonic() - started:.0f}s", flush=True)
    if not ran:
        sys.exit("Set CACHE_LOOP_PG_URL and/or CACHE_LOOP_MSSQL_URL.")
    out = os.environ.get("CACHE_LOOP_REPORT")
    if out:
        with open(out, "w") as f:
            json.dump(results, f, indent=2)
    bad = [r for r in results if not r["ok"]]
    print(f"\n{len(results) - len(bad)} passed, {len(bad)} failed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
