#!/usr/bin/env python3
"""Check that a harness governs a real run (docs/feedback-loops, harness).

Against a booted sandbox with a working model (tools/agent/boot_stack.sh):

    cd backend && uv run python ../tools/agent/harness_live.py

Creates a harness that turns the pre-hook decisions off, caps the agent at one
step and allows one prompt a minute, then asks the same question three ways:

  1. no harness              -> the organization's settings (decisions on)
  2. harness on the report   -> the run records the harness, makes no pre-hook
                                decision and stops after one step
  3. a second prompt at once -> refused by the harness's one-a-minute limit

Prints one line per check and exits 1 if any fails. Deletes the harness after.
"""
import argparse
import sqlite3
import sys

import httpx

p = argparse.ArgumentParser()
p.add_argument("--base-url", default="http://localhost:8000")
p.add_argument("--email", default="admin@example.com")
p.add_argument("--password", default="Password123!")
p.add_argument("--db-path", default="db/agent.db")
p.add_argument("--prompt", default="How many artists are there?")
a = p.parse_args()

c = httpx.Client(base_url=a.base_url, timeout=900, trust_env=False)
tok = c.post("/api/auth/jwt/login", data={"username": a.email, "password": a.password}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}
failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  ' + detail if detail else ''}")
    if not ok:
        failures.append(name)


def new_report(title: str, harness_id=None) -> str:
    body = {"title": title, "files": [], "data_sources": []}
    if harness_id:
        body["harness_id"] = harness_id
    r = c.post("/api/reports", headers=H, json=body)
    r.raise_for_status()
    return r.json()["id"]


def ask(report_id: str):
    return c.post(f"/api/reports/{report_id}/completions", headers=H, params={"background": False},
                  json={"prompt": {"content": a.prompt, "widget_id": None, "step_id": None, "mentions": [{}]}})


def last_run(report_id: str) -> dict:
    db = sqlite3.connect(a.db_path)
    try:
        harness_ids = [r[0] for r in db.execute(
            "select harness_id from completions where report_id=? order by created_at", (report_id,))]
        ae = db.execute("select id from agent_executions where report_id=? order by created_at desc limit 1",
                        (report_id,)).fetchone()
        steps = decisions = 0
        if ae:
            steps = db.execute("select count(*) from plan_decisions where agent_execution_id=?", (ae[0],)).fetchone()[0]
            decisions = db.execute("select count(*) from tool_executions where agent_execution_id=? and kind='decision'",
                                   (ae[0],)).fetchone()[0]
        return {"harness_ids": harness_ids, "steps": steps, "decisions": decisions}
    finally:
        db.close()


for h in c.get("/api/harnesses", headers=H).json():
    if h["name"] == "Live check":
        c.delete(f"/api/harnesses/{h['id']}", headers=H)
r = c.post("/api/harnesses", headers=H, json={
    "name": "Live check", "is_public": True,
    "config": {"enable_prehook_decisions": False, "agent_max_steps": 1, "prompt_rate_limit_per_minute": 1},
})
r.raise_for_status()
harness_id = r.json()["id"]
try:
    plain = new_report("harness-live-plain")
    r1 = ask(plain)
    run1 = last_run(plain)
    check("no harness: the run completes", r1.status_code == 200, f"http {r1.status_code}")
    check("no harness: nothing recorded on the turn", all(h is None for h in run1["harness_ids"]), str(run1["harness_ids"]))
    check("no harness: pre-hook decisions ran", run1["decisions"] > 0, f"{run1['decisions']} decision steps")

    with_h = new_report("harness-live-harness", harness_id)
    check("the report stores the pick", c.get(f"/api/reports/{with_h}", headers=H).json().get("harness_id") == harness_id)
    r2 = ask(with_h)
    run2 = last_run(with_h)
    check("harness: the run completes", r2.status_code == 200, f"http {r2.status_code}")
    check("harness: recorded on every completion of the turn",
          bool(run2["harness_ids"]) and all(h == harness_id for h in run2["harness_ids"]), str(run2["harness_ids"]))
    check("harness: no pre-hook decisions", run2["decisions"] == 0, f"{run2['decisions']} decision steps")
    check("harness: stops after one step", run2["steps"] == 1 < run1["steps"],
          f"{run2['steps']} planner steps (without: {run1['steps']})")

    r3 = ask(with_h)
    check("harness: a second prompt within the minute is refused", r3.status_code == 429,
          f"http {r3.status_code} {r3.text[:120]}")
    r4 = ask(plain)
    check("the limit belongs to the harness: the plain report still answers", r4.status_code == 200, f"http {r4.status_code}")
finally:
    c.delete(f"/api/harnesses/{harness_id}", headers=H)

print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
sys.exit(1 if failures else 0)
