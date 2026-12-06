"""Create a connection (or re-index one) through the real API and watch its indexing run.

Env: BOW_EMAIL, BOW_PASSWORD (source tools/agent/devbox_env.sh); BOW_URL (default
http://localhost:8000). Postgres mode: PG_PASSWORD. Any other type: CONN_TYPE
(registry key, e.g. MSSQL, trino), CONN_CONFIG and CONN_CREDENTIALS as JSON.

Usage:
  python 2026-12-06-large-schema-indexing-failure.drive.py <name> <pg_host> <pg_database> [schema]
  CONN_TYPE=trino CONN_CONFIG='{"host":..,"port":8080,"protocol":"http","catalog":"bigpg"}' \
    CONN_CREDENTIALS='{"user":"bow","password":""}' python ...drive.py <name> x x
  python ...drive.py x x x --reindex <connection_id>
Prints every new indexing event as it appears, then the final status/error.
"""
import os, sys, time, json
import httpx

name, host, database = sys.argv[1:4]
schema = sys.argv[4] if len(sys.argv) > 4 and not sys.argv[4].startswith("--") else None
# Generic mode: CONN_TYPE / CONN_CONFIG (json) / CONN_CREDENTIALS (json) env vars.
CONN_TYPE = os.environ.get("CONN_TYPE", "postgresql")
reindex = sys.argv[sys.argv.index("--reindex") + 1] if "--reindex" in sys.argv else None

c = httpx.Client(base_url=os.environ.get("BOW_URL", "http://localhost:8000"), timeout=900)
tok = c.post("/api/auth/jwt/login", data={"username": os.environ["BOW_EMAIL"],
                                          "password": os.environ["BOW_PASSWORD"]}).json()["access_token"]
h = {"Authorization": f"Bearer {tok}"}
org = c.get("/api/organizations", headers=h).json()[0]["id"]
h["X-Organization-Id"] = org

t0 = time.time()
if reindex:
    cid = reindex
    r = c.post(f"/api/connections/{cid}/reindex", headers=h)
    print("reindex:", r.status_code, r.text[:300], flush=True)
else:
    cfg = {"host": host, "port": 5432, "database": database, "sslmode": "disable"}
    if schema:
        cfg["schema"] = schema
    creds = {"user": os.environ.get("PG_USER", "bow"), "password": os.environ.get("PG_PASSWORD", "")}
    if CONN_TYPE != "postgresql":
        cfg = json.loads(os.environ["CONN_CONFIG"]); creds = json.loads(os.environ["CONN_CREDENTIALS"])
    r = c.post("/api/connections", headers=h, json={
        "name": name, "type": CONN_TYPE, "config": cfg,
        "credentials": creds,
        "auth_policy": "system_only",
    })
    print("create:", r.status_code, f"{time.time()-t0:.1f}s", flush=True)
    if r.status_code != 200:
        sys.exit(r.text[:2000])
    cid = r.json()["id"]
print("connection_id:", cid, flush=True)

seen = 0
while True:
    r = c.get(f"/api/connections/{cid}/indexing", headers=h, params={"scope": "org"})
    if r.status_code != 200:
        print("poll", r.status_code, r.text[:200]); time.sleep(5); continue
    p = r.json()
    evs = p.get("events") or []
    for e in evs[seen:]:
        print(f"  [{time.time()-t0:7.1f}s] EVENT {json.dumps(e)[:400]}", flush=True)
    seen = len(evs)
    if p["status"] in ("completed", "failed", "cancelled"):
        print(f"FINAL status={p['status']} phase={p.get('phase')} after {time.time()-t0:.0f}s")
        print("error:", p.get("error"))
        print("stats:", json.dumps(p.get("stats"))[:600])
        break
    time.sleep(5)
