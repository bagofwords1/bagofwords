#!/usr/bin/env python3
"""Live loop for the trace modal's output speed (tokens per second per step).

Drives one real multi-step agent run on a running stack with a real LLM, then
checks, for every planner step, that the three numbers the rate is made of are
on the trace (HTTP) and equal plan_decisions.metrics_json (DB). Prints the
rate each step should show and the report id for tools/agent/trace_speed_ui.mjs.

    cd backend && uv run python ../tools/agent/trace_speed_live.py [--db-path db/agent.db]

Needs an org with an LLM configured and the demo data source (seed_org.py --demo).
With the paced stub (trace_speed_stub_llm.py + setup_stub_llm.py) the rates are
known in advance; pass them to assert them, "-" for a step that shows none:

    ... trace_speed_live.py --expect 60,-,150,7.5
"""
import argparse
import json
import os
import sqlite3
import sys

import httpx

p = argparse.ArgumentParser()
p.add_argument("--base-url", default=os.environ.get("BOW_BASE_URL", "http://localhost:8000"))
p.add_argument("--email", default=os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com"))
p.add_argument("--password", default=os.environ.get("BOW_ADMIN_PASSWORD", "Password123!"))
p.add_argument("--db-path", default="db/agent.db")
p.add_argument("--expect", default="", help='per-step tok/s, "-" for none, e.g. 60,-,150,7.5')
a = p.parse_args()

c = httpx.Client(base_url=a.base_url, timeout=900)
tok = c.post("/api/auth/jwt/login", data={"username": a.email, "password": a.password}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}
failures = []


def ok(r, what):
    if r.status_code >= 400:
        sys.exit(f"{what}: HTTP {r.status_code} {r.text[:300]}")
    return r.json()


def check(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


ds = ok(c.get("/api/data_sources/active", headers=H), "data sources")
report = ok(c.post("/api/reports", headers=H, json={"title": "Revenue by genre", "files": [],
                                                    "data_sources": [ds[0]["id"]] if ds else []}), "report")
ok(c.post(f"/api/reports/{report['id']}/completions", headers=H, params={"background": False},
          json={"prompt": {"content": "Which 5 genres bring in the most revenue? Look at the tables first, "
                                      "then show a bar chart and explain the result in a short paragraph.",
                           "widget_id": None, "step_id": None, "mentions": [{}], "mode": "chat"}}), "completion")

db = sqlite3.connect(a.db_path)
runs = db.execute("select id from agent_executions where report_id=? order by created_at", (report["id"],)).fetchall()
check(len(runs) == 1, f"the chat produced one run ({len(runs)})")
run_id = runs[0][0]
stored = {r[0]: json.loads(r[1] or "{}") for r in db.execute(
    "select id, metrics_json from plan_decisions where agent_execution_id=?", (run_id,))}
db.close()

trace = ok(c.get(f"/api/console/agent_executions/{run_id}", headers=H), "trace")
seen, rates = set(), []
for b in trace["completion_blocks"]:
    pd = b.get("plan_decision")
    if not pd or pd["id"] in seen:
        continue
    seen.add(pd["id"])
    m, raw = pd.get("metrics_json") or {}, stored.get(pd["id"]) or {}
    out = (m.get("token_usage") or {}).get("completion_tokens")
    total, first, gen = m.get("total_duration_ms"), m.get("first_token_ms"), m.get("generation_ms")
    check(out == (raw.get("token_usage") or {}).get("completion_tokens")
          and total == raw.get("total_duration_ms") and first == raw.get("first_token_ms")
          and gen == raw.get("generation_ms"),
          f"step {pd['id'][:8]}: trace carries the stored out={out} total_ms={total} "
          f"first_token_ms={first} generation_ms={gen}")
    # The client's own writing time when it sent one, else the call minus the wait.
    window = gen if gen is not None else None if None in (total, first) else total - first
    if out is None:
        window = None
    if window is not None and out >= 20 and window >= 250:
        rates.append(out / (window / 1000))
        print(f"     -> {rates[-1]:.1f} tok/s over {window / 1000:.2f}s of generating")
    else:
        rates.append(None)
        print(f"     -> no rate shown ({out} tokens, {window} ms of generating)")
check(len(seen) >= 2, f"multi-step run: {len(seen)} planner steps")
check(any(r is not None for r in rates), f"{sum(r is not None for r in rates)} step(s) long enough to show a rate")
if a.expect:
    want = [None if x.strip() == "-" else float(x) for x in a.expect.split(",")]
    check(len(rates) == len(want), f"{len(rates)} steps, {len(want)} expected")
    for i, (got, exp) in enumerate(zip(rates, want), 1):
        # The planner's clock adds its own few ms around the stub's pacing.
        fine = got is None if exp is None else got is not None and abs(got - exp) / exp <= 0.1
        check(fine, f"step {i}: {'none' if got is None else f'{got:.1f}'} tok/s, expected {'none' if exp is None else exp}")

print(f"\nreport_id={report['id']}\nrun_id={run_id}")
sys.exit(1 if failures else 0)
