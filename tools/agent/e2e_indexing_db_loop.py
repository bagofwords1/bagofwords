"""Indexing stop/reindex loop against real Postgres, SQL Server and Oracle.

For each source: create the connection (its first index starts), stop it
mid-crawl through the API, check nothing was published, reindex, reindex again.

Databases (local, throwaway; DB_TEST_PW is any strong password, env only):
    docker run -d --name bow-mssql -e ACCEPT_EULA=Y -e MSSQL_SA_PASSWORD="$DB_TEST_PW" \
        -p 1433:1433 mcr.microsoft.com/mssql/server:2022-latest
    docker run -d --name bow-oracle -e ORACLE_PWD="$DB_TEST_PW" -p 1521:1521 \
        container-registry.oracle.com/database/free:latest-lite
    Postgres 16 on port 5433, trust auth (initdb + pg_ctl).
Seed: a `bowsrc` database / user with N tables `t_00000…` each referencing
`t_root` (see docs/feedback-loops/indexing-durability.md for the exact SQL).
SQL Server also needs ODBC Driver 18 (msodbcsql18).

Usage (stack up, admin@example.com):
    cd backend && uv run python ../tools/agent/e2e_indexing_db_loop.py <postgresql|MSSQL|oracledb> <stop_after_s>
"""
import json, os, sys, time, requests
B = os.environ.get("BOW_API_URL", "http://localhost:8000/api")
PW = os.environ["DB_TEST_PW"]
SPECS = {
    "postgresql": ({"host": "localhost", "port": 5433, "database": "bowsrc", "schema": "public"}, {"user": "postgres", "password": "x"}),
    "MSSQL": ({"host": "localhost", "port": 1433, "database": "bowsrc", "schema": "dbo", "encrypt": False}, {"user": "sa", "password": PW}),
    "oracledb": ({"host": "localhost", "port": 1521, "service_name": "FREEPDB1", "schema": "BOWSRC"}, {"user": "bowsrc", "password": PW}),
}
typ, stop_after = sys.argv[1], float(sys.argv[2])
tok = requests.post(f"{B}/auth/jwt/login", data={"username": os.environ.get("BOW_EMAIL", "admin@example.com"), "password": os.environ.get("BOW_PASSWORD", "Password123!")}).json()["access_token"]
org = requests.get(f"{B}/users/whoami", headers={"Authorization": f"Bearer {tok}"}).json()["organizations"][0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}

def run(cid):
    return requests.get(f"{B}/connections/{cid}/indexing?scope=org", headers=H).json()

def wait(cid, not_id=None, timeout=1800):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = run(cid)
        if r["status"] in ("completed", "failed", "cancelled") and r["id"] != not_id:
            return r, time.time() - t0
        time.sleep(1)
    raise SystemExit("timeout")

def tables(cid):
    return len(requests.get(f"{B}/connections/{cid}/tables", headers=H).json())

def show(label, r, secs=None):
    s = r.get("stats") or {}
    keep = {k: s[k] for k in ("table_count", "units_saved", "units_reused", "resumed_from", "attempt", "elapsed_s") if k in s}
    print(f"  {label}: {r['status']} phase={r.get('phase')} {r['progress_done']}/{r['progress_total']}"
          + (f" in {secs:.1f}s" if secs else "") + f" error={(r.get('error') or '')[:90]!r} {keep}")

cfg, creds = SPECS[typ]
t0 = time.time()
c = requests.post(f"{B}/connections", headers=H, json={"name": f"{typ} loop {int(t0)%10000}", "type": typ, "config": cfg, "credentials": creds})
assert c.status_code == 200, c.text[:300]
cid = c.json()["id"]
print(f"[{typ}] create: HTTP 200 in {time.time()-t0:.1f}s")

# 1. First run, stopped mid-crawl.
time.sleep(stop_after)
r0 = run(cid)
show("before stop", r0)
s = requests.post(f"{B}/connections/{cid}/indexing/cancel", headers=H)
print(f"  stop: HTTP {s.status_code}")
r1, _ = wait(cid)
time.sleep(3)
show("after stop", run(cid))
print(f"  published tables after stop: {tables(cid)}")

# 2. Reindex: continues (or starts over, for clients without units).
requests.post(f"{B}/connections/{cid}/reindex", headers=H)
r2, secs = wait(cid, not_id=r1["id"])
show("reindex", r2, secs)
print(f"  published tables: {tables(cid)}")

# 3. Reindex again on a complete catalog (no regression, nothing staged left).
requests.post(f"{B}/connections/{cid}/reindex", headers=H)
r3, secs = wait(cid, not_id=r2["id"])
show("second reindex", r3, secs)
print(f"  published tables: {tables(cid)}")
