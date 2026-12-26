#!/usr/bin/env python3
"""Loop B for docs/feedback-loops/prehook-decisions.md: the same prompts with
pre-hook decisions off and on, through the real API, planner and prompt builder.

    cd backend && uv run python ../tools/agent/prehook_decisions_live.py --reps 2

Needs the workspace from prehook_decisions_setup.py. Each prompt runs in a
fresh Auto report (no agents selected), so the run starts with every agent in
scope. The org switch ``enable_prehook_decisions`` is flipped between modes;
nothing else differs. Results go to stdout as a table and to --out as JSON.

For each run it records, from the database: wall time of the completion call,
planner model calls (plan decisions that carry token metrics; the pre-hook's
own first step has none), prompt tokens the planner was sent, the tool calls in
order, and the pre-hook decisions. Reading whether the answer is right is left
to a person: the answer's first lines are saved next to the numbers.
"""
import argparse
import json
import os
import pathlib
import sqlite3
import statistics
import sys
import time

import httpx

p = argparse.ArgumentParser()
p.add_argument("--base-url", default=os.environ.get("BOW_BASE_URL", "http://localhost:8000"))
p.add_argument("--email", default=os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com"))
p.add_argument("--password", default=os.environ.get("BOW_ADMIN_PASSWORD", "Password123!"))
p.add_argument("--db-path", default=str(pathlib.Path(__file__).resolve().parents[2] / "backend/db/agent.db"))
p.add_argument("--reps", type=int, default=1)
p.add_argument("--only", default="", help="comma-separated case ids")
p.add_argument("--out", default="/tmp/bow-agent/prehook_results.json")
a = p.parse_args()

# id, turns (the last one is measured), expected saved query (None = none should
# run), expected agents (the focus must be a non-empty subset of these).
CASES = [
    ("monthly-revenue", ["Show monthly revenue"], "Monthly revenue", {"Sales"}),
    # Customers holds the Invoice table too, so it is a fair agent for revenue.
    ("revenue-by-country", ["What is our revenue by country?"], "Revenue by country", {"Sales", "Customers"}),
    ("top-customers", ["Who are the top 10 customers by total spend?"], "Top 10 customers by total spend", {"Customers", "Sales"}),
    ("tracks-per-genre", ["How many tracks are there in each genre?"], "Tracks per genre", {"Music Store"}),
    ("employees-managers", ["List the employees and who each one reports to"], "Employees and their managers", {"Staff"}),
    # Near-misses: a saved query looks close but does not answer the request as asked.
    ("near-miss-year", ["Show monthly revenue for 2023 only, with the total for that year"], None, {"Sales"}),
    ("near-miss-count", ["Which 3 customers have the most invoices?"], None, {"Customers", "Sales"}),
    # New questions with no saved query.
    ("new-artists", ["Which 5 artists have the most albums?"], None, {"Music Store"}),
    ("new-cross-agent", ["Which genre generates the most revenue?"], None, {"Sales", "Music Store"}),
    # Needs a smart instruction whose title shares no keyword with the request.
    ("needs-instruction", ["What is the average track length per genre?"], None, {"Music Store"}),
    # A second turn on a different subject: the first turn's results are no longer needed.
    ("followup-new-topic", ["List every employee with their job title and hire date",
                            "Different question: how many playlists are there, and which has the most tracks?"],
     None, {"Playlists", "Staff", "Music Store"}),
]
if a.only:
    wanted = set(a.only.split(","))
    CASES = [c for c in CASES if c[0] in wanted]

c = httpx.Client(base_url=a.base_url, timeout=900, trust_env=False)
tok = c.post("/api/auth/jwt/login", data={"username": a.email, "password": a.password}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}


def set_prehook(on: bool) -> None:
    r = c.put("/api/organization/settings", headers=H,
              json={"config": {"enable_prehook_decisions": {"value": on}}})
    if r.status_code >= 400:
        sys.exit(f"could not set enable_prehook_decisions: {r.status_code} {r.text[:200]}")


def ask(report_id: str, prompt: str) -> float:
    t0 = time.monotonic()
    r = c.post(f"/api/reports/{report_id}/completions", headers=H, params={"background": False},
               json={"prompt": {"content": prompt, "widget_id": None, "step_id": None, "mentions": [{}]}})
    if r.status_code >= 400:
        raise RuntimeError(f"completion failed: {r.status_code} {r.text[:200]}")
    return time.monotonic() - t0


def read_run(report_id: str) -> dict:
    """The last agent execution of the report, from the database."""
    db = sqlite3.connect(a.db_path)
    try:
        ae = db.execute("select id, completion_id from agent_executions where report_id=? "
                        "order by created_at desc limit 1", (report_id,)).fetchone()
        if not ae:
            return {}
        planner_calls = prompt_tokens = 0
        for (metrics,) in db.execute("select metrics_json from plan_decisions where agent_execution_id=?", (ae[0],)):
            m = json.loads(metrics) if isinstance(metrics, str) and metrics not in ("", "null") else None
            if not m:
                continue  # the pre-hook's own step: no model call behind it
            planner_calls += 1
            prompt_tokens += int(((m.get("token_usage") or {}).get("prompt_tokens")) or 0)
        tools = []
        for name, kind, trigger in db.execute(
                "select tool_name, kind, trigger from tool_executions "
                "where agent_execution_id=? order by started_at, created_at", (ae[0],)):
            if kind != "decision":
                tools.append(name + ("*" if trigger == "prehook" else ""))
        # Decision results through the API: result_json is encrypted at rest.
        decisions = {}
        trace = c.get(f"/api/console/agent_executions/by-completion/{ae[1]}", headers=H)
        for block in (trace.json().get("completion_blocks") or []) if trace.status_code == 200 else []:
            te = block.get("tool_execution") or {}
            if te.get("kind") != "decision":
                continue
            body = te.get("result_json") or {}
            decisions[te.get("tool_action")] = {
                "summary": te.get("result_summary"), "changed": bool(body.get("changed")),
                "latency_ms": body.get("latency_ms"), "picked": body.get("picked"), "check": body.get("check"),
            }
        row = db.execute("select completion, status from completions where report_id=? and role='system' "
                         "order by created_at desc limit 1", (report_id,)).fetchone()
        answer = ""
        if row and row[0]:
            try:
                answer = (json.loads(row[0]).get("content") or "")
            except ValueError:
                answer = str(row[0])
        return {"planner_calls": planner_calls, "prompt_tokens": prompt_tokens, "tools": tools,
                "decisions": decisions, "status": row[1] if row else None, "answer": answer[-900:]}
    finally:
        db.close()


def run_case(case, on: bool) -> dict:
    cid, turns, _, _ = case
    report = c.post("/api/reports", headers=H, json={"title": f"prehook-{cid}-{'on' if on else 'off'}",
                                                     "files": [], "data_sources": []}).json()
    seconds = 0.0
    for prompt in turns:
        seconds = ask(report["id"], prompt)
    time.sleep(1.5)  # trailing writes of the run
    out = read_run(report["id"])
    out.update({"case": cid, "mode": "on" if on else "off", "seconds": round(seconds, 2), "report_id": report["id"]})
    return out


def verdict(case, run) -> str:
    """Did the pre-hook's choices match what the case expects? 'on' runs only."""
    _, _, want_query, want_agents = case
    d = run.get("decisions") or {}
    notes = []
    sq = d.get("saved_query") or {}
    ran = (sq.get("picked") or {}).get("name") if sq.get("changed") else None
    if ran != want_query:
        notes.append(f"saved query: ran {ran!r}, expected {want_query!r}")
    ag = d.get("pick_agents")
    if ag and ag.get("changed"):
        names = {x.get("name") for x in (ag.get("picked") or [])}
        if not names or not names <= want_agents:
            notes.append(f"agents: focused {sorted(names)}, expected within {sorted(want_agents)}")
    return "ok" if not notes else "; ".join(notes)


results = []
try:
    for rep in range(a.reps):
        for case in CASES:
            for on in (False, True):
                set_prehook(on)
                try:
                    run = run_case(case, on)
                except Exception as exc:  # keep going: one failed run is a result too
                    run = {"case": case[0], "mode": "on" if on else "off", "error": str(exc)[:200]}
                run["rep"] = rep
                if on and "error" not in run:
                    run["verdict"] = verdict(case, run)
                results.append(run)
                print(f"[{rep}] {run['case']:<20} {run['mode']:<3} "
                      f"{run.get('seconds', '-'):>6}s planner={run.get('planner_calls', '-')} "
                      f"tokens={run.get('prompt_tokens', '-')} tools={','.join(run.get('tools') or [])} "
                      f"{run.get('verdict', '')}{run.get('error', '')}", flush=True)
finally:
    set_prehook(True)

pathlib.Path(a.out).parent.mkdir(parents=True, exist_ok=True)
pathlib.Path(a.out).write_text(json.dumps(results, indent=1))


def mean(rows, key):
    vals = [r[key] for r in rows if isinstance(r.get(key), (int, float))]
    return statistics.mean(vals) if vals else float("nan")


print("\n| case | seconds off | seconds on | planner calls off | on | prompt tokens off | on | pre-hook choices |")
print("|---|---|---|---|---|---|---|---|")
for case in CASES:
    off = [r for r in results if r["case"] == case[0] and r["mode"] == "off" and "error" not in r]
    on = [r for r in results if r["case"] == case[0] and r["mode"] == "on" and "error" not in r]
    verdicts = sorted({r.get("verdict", "") for r in on})
    print(f"| {case[0]} | {mean(off, 'seconds'):.1f} | {mean(on, 'seconds'):.1f} | "
          f"{mean(off, 'planner_calls'):.1f} | {mean(on, 'planner_calls'):.1f} | "
          f"{mean(off, 'prompt_tokens'):.0f} | {mean(on, 'prompt_tokens'):.0f} | {' / '.join(verdicts)} |")
good = [r for r in results if "error" not in r]
print(f"\nruns: {len(good)} ok, {len(results) - len(good)} failed; results in {a.out}")
