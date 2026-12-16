r"""Live loop for the QVD row-cap follow-up fixes, against a running stack
(tools/agent/boot_stack.sh --dev, enterprise license, real converter).

    cd backend && TESTING=true ENVIRONMENT=production TEST_DATABASE_URL=sqlite:///db/agent.db \
      BOW_ENCRYPTION_KEY=<the stack's key> QVD2PARQUET_BIN=<converter> \
      uv run python ../tools/agent/qvd_row_cap/followup_live.py <qvd dir> <small dir> <big dir> <phase>

<qvd dir> is the folder the connections read (starts as a copy of <small dir>);
<small dir>/<big dir> hold sales_orders.qvd under and over the 1,000,000 cap
(make_qvds.py --rows 400000 / 2000000). A connection "Qlik sales QVD folder"
with max_rows 1000000 on <qvd dir>/*.qvd must exist (connect_ui.cjs).

Phases: `setup` (bad caps are refused; two more connections on the same files),
`grow` (the file grows past the cap; tables keep answering), `sweep` (the
scheduled warmup converts and brings the catalog up to date). Prints one line
per check and exits non-zero on the first failed one.
"""
import asyncio
import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

import httpx

QVD, SMALL, BIG, PHASE = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]
BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
GLOB = str(QVD / "*.qvd")
DB = Path(__file__).resolve().parents[3] / "backend" / "db" / "agent.db"

c = httpx.Client(base_url=BASE, timeout=120)
tok = c.post("/api/auth/jwt/login", data={
    "username": os.environ.get("BOW_EMAIL", "admin@example.com"),
    "password": os.environ.get("BOW_PASSWORD", "Password123!"),
}).json()["access_token"]
H = {"Authorization": f"Bearer {tok}"}
H["X-Organization-Id"] = c.get("/api/organizations", headers=H).json()[0]["id"]


def check(label, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + label + (f"  [{detail}]" if detail != "" else ""), flush=True)
    if not ok:
        sys.exit(1)


def connections():
    return {x["name"]: x for x in c.get("/api/connections", headers=H).json()}


def wait_indexed(cid, after=None):
    for _ in range(600):
        p = c.get(f"/api/connections/{cid}/indexing", headers=H).json()
        if p and p.get("status") in ("completed", "failed", "cancelled") and p.get("id") != after:
            return p
        time.sleep(0.5)
    raise SystemExit(f"indexing of {cid} did not finish")


def catalog(cid):
    con = sqlite3.connect(DB)
    try:
        return {n: (json.loads(m) if m else {}).get("qvd_sample") for n, m in con.execute(
            "select name, metadata_json from connection_tables where connection_id = ?", (cid,))}
    finally:
        con.close()


def client(max_rows):
    from app.data_sources.clients.qvd_client import QVDClient
    return QVDClient(file_paths=GLOB, max_rows=max_rows)


def count(max_rows):
    return int(client(max_rows).execute_query("select count(*) n from sales_orders")["n"][0])


def cache_of(max_rows):
    return client(max_rows)._key(str(QVD / "sales_orders.qvd"))[1]


CAPS = {"Qlik sales QVD folder": 1_000_000, "Qlik full": None, "Qlik first 100k": 100_000}

if PHASE == "setup":
    for bad in (0, -5, 1.5):
        r = c.post("/api/connections", headers=H, json={
            "name": "Qlik bad", "type": "qvd", "config": {"file_paths": GLOB, "max_rows": bad}, "credentials": {}})
        check(f"max_rows={bad!r} is refused on save", r.status_code == 400
              and r.json().get("error_code") == "connection.config_invalid", r.json().get("detail"))
    have = connections()
    for name, cap in CAPS.items():
        if name not in have:
            r = c.post("/api/connections", headers=H, json={
                "name": name, "type": "qvd", "config": {"file_paths": GLOB, "max_rows": cap}, "credentials": {}})
            check(f"created {name}", r.status_code == 200, r.text[:200])
    have = connections()
    for name in CAPS:
        p = wait_indexed(have[name]["id"])
        check(f"{name} indexed", p["status"] == "completed", p.get("stats"))
    r = c.put(f"/api/connections/{have['Qlik first 100k']['id']}", headers=H,
              json={"config": {"file_paths": GLOB, "max_rows": 0}})
    check("max_rows=0 is refused on update", r.status_code == 400, r.json().get("detail"))

    # Reindex each connection twice, in turn: nobody's cache is taken away or rebuilt.
    inodes = {name: cache_of(cap).stat().st_ino for name, cap in CAPS.items()}
    for _round in range(2):
        for name in CAPS:
            cid = have[name]["id"]
            last = (c.get(f"/api/connections/{cid}/indexing", headers=H).json() or {}).get("id")
            r = c.post(f"/api/connections/{cid}/reindex", headers=H)
            check(f"reindex {name} started", r.status_code == 200, r.text[:120])
            wait_indexed(cid, after=last)
            for other, cap in CAPS.items():
                want = min(cap or 400_000, 400_000)
                check(f"  after reindexing {name}: {other} answers {want:,} rows from the same cache",
                      count(cap) == want and cache_of(cap).stat().st_ino == inodes[other])
    check("catalog: only the 100k connection is a sample", [catalog(have[n]["id"]).get("sales_orders") for n in CAPS]
          == [None, None, {"kept_rows": 100_000, "total_rows": 400_000}])

elif PHASE == "grow":
    target = QVD / "sales_orders.qvd"
    shutil.copy2(BIG / "sales_orders.qvd", target)
    os.utime(target)
    for name, cap in CAPS.items():
        want = min(cap or 400_000, 400_000)
        with client(cap)._open() as (_con, views, not_ready):
            check(f"{name}: sales_orders still queryable after the reload", "sales_orders" in views and not not_ready,
                  f"views={views} not_ready={not_ready}")
        check(f"{name}: answers {want:,} rows (the previous conversion)", count(cap) == want)

elif PHASE == "sweep":
    have = connections()
    before = {n: (c.get(f"/api/connections/{have[n]['id']}/indexing", headers=H).json() or {}).get("id") for n in CAPS}
    import main  # noqa: F401  registers the ORM mappers
    from app.data_sources.clients.qvd_client import warm_all_qvd_caches

    async def sweep():
        await warm_all_qvd_caches()
        # The sweep started reindex runs in this process: let them finish.
        for _ in range(600):
            if all(t.done() for t in asyncio.all_tasks() if t is not asyncio.current_task()):
                break
            await asyncio.sleep(0.5)

    asyncio.run(sweep())
    for name, cap in CAPS.items():
        want = min(cap or 2_000_000, 2_000_000)
        check(f"{name}: answers {want:,} rows after the sweep", count(cap) == want)
    expected = {
        "Qlik sales QVD folder": {"kept_rows": 1_000_000, "total_rows": 2_000_000},
        "Qlik full": None,
        "Qlik first 100k": {"kept_rows": 100_000, "total_rows": 2_000_000},
    }
    for name, want in expected.items():
        got = catalog(have[name]["id"]).get("sales_orders")
        check(f"{name}: catalog says {want}", got == want, got)
        p = c.get(f"/api/connections/{have[name]['id']}/indexing", headers=H).json() or {}
        reran = p.get("id") != before[name]
        check(f"{name}: {'re-indexed by the sweep' if name != 'Qlik full' else 'not re-indexed (nothing changed)'}",
              reran == (name != "Qlik full"), p.get("status"))
    files = sorted(p.name for p in cache_of(None).parent.glob(cache_of(None).name[:16] + "_*.parquet"))
    check("one cache per cap for sales_orders, none left from the old version", len(files) == 3, files)
print("OK", PHASE)
