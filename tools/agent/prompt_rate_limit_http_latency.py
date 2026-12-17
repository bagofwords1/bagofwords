#!/usr/bin/env python3
"""End-to-end latency of sending a prompt (POST /api/reports/{id}/completions,
background=true: the request returns once the prompt is stored and the run is
started) against a running stack, with the prompt rate limit off or on.

Each request is timed on its own; between requests the script waits (untimed)
for the stub run to finish, so runs never pile up and skew the numbers.

    cd backend && .venv/bin/python ../tools/agent/prompt_rate_limit_http_latency.py \
        --db-url postgresql://postgres@localhost:5433/bow_live --label new-limits-on --limit 100000 -n 150

--limit 0 = limit off; --limit N sets every prompt window to N (never reached,
so every request takes the accept path: lock + count + insert). --limit -1
leaves the settings untouched (use on base code, which has no such settings).
"""
import argparse
import json
import os
import statistics
import time

import httpx
from sqlalchemy import create_engine, text

p = argparse.ArgumentParser()
p.add_argument("--base-url", default="http://localhost:8000")
p.add_argument("--db-url", required=True)
p.add_argument("--label", required=True)
p.add_argument("--limit", type=int, required=True)
p.add_argument("-n", type=int, default=150)
p.add_argument("--warmup", type=int, default=10)
p.add_argument("--out", default=None, help="append the result as a JSON line here")
a = p.parse_args()

c = httpx.Client(base_url=a.base_url, timeout=120, trust_env=False)
db = create_engine(a.db_url.replace("postgresql://", "postgresql+psycopg2://", 1))
tok = c.post("/api/auth/jwt/login", data={"username": os.environ.get("BOW_EMAIL", "admin@example.com"),
                                          "password": os.environ.get("BOW_PASSWORD", "Password123!")}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}

if a.limit >= 0:
    r = c.put("/api/organization/settings", json={"config": {
        k: {"value": a.limit} for k in ("prompt_rate_limit_per_minute", "prompt_rate_limit_per_hour",
                                        "prompt_rate_limit_per_day")}}, headers=H)
    assert r.status_code == 200, r.text

rid = c.post("/api/reports", json={"title": f"latency {a.label}", "files": [], "data_sources": []},
             headers=H).json()["id"]


def idle():
    with db.connect() as conn:
        return not conn.execute(text(
            "select count(*) from completions where report_id=:r and status in ('in_progress','queued')"),
            {"r": rid}).scalar()


samples = []
for i in range(a.warmup + a.n):
    t = time.perf_counter()
    r = c.post(f"/api/reports/{rid}/completions?background=true",
               json={"prompt": {"content": f"how many tracks? {i}", "mentions": [{}]}}, headers=H)
    ms = (time.perf_counter() - t) * 1000
    assert r.status_code == 200, (r.status_code, r.text[:300])
    if i >= a.warmup:
        samples.append(ms)
    t0 = time.time()
    while not idle() and time.time() - t0 < 60:
        time.sleep(0.05)

with db.connect() as conn:
    n_completions = conn.execute(text("select count(*) from completions")).scalar()
s = sorted(samples)
res = {"label": a.label, "n": len(s), "completions_in_db": n_completions,
       "p50_ms": round(statistics.median(s), 1), "p95_ms": round(s[int(0.95 * (len(s) - 1))], 1),
       "mean_ms": round(statistics.fmean(s), 1)}
print(json.dumps(res))
if a.out:
    with open(a.out, "a") as f:
        f.write(json.dumps(res) + "\n")
