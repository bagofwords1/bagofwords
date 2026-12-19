#!/usr/bin/env python3
"""Check the decision actions a harness controls, on a real model.

Against a booted sandbox with a default decision model and the Chinook agents
(tools/agent/prehook_decisions_setup.py):

    cd backend && uv run python ../tools/agent/harness_actions_live.py

Three harnesses, one conversation each:

  guard-turn   continue-or-stop once a turn: an off-topic request is stopped
               before the planner is called; an on-topic one runs as usual
  every-step   clean context and the guard before every step of a multi-step
               request: decisions are recorded between the steps
  actions-off  saved query and agent pick switched off: neither decision runs

Prints one line per check, exits 1 if any fails, deletes its harnesses.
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
a = p.parse_args()

CONDITION = "The request is about the music store's data: artists, albums, tracks, customers, invoices or staff"

c = httpx.Client(base_url=a.base_url, timeout=900, trust_env=False)
tok = c.post("/api/auth/jwt/login", data={"username": a.email, "password": a.password}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}
failures, made = [], []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  ' + detail if detail else ''}")
    if not ok:
        failures.append(name)


def harness(name: str, config: dict) -> str:
    for h in c.get("/api/harnesses", headers=H).json():
        if h["name"] == name:
            c.delete(f"/api/harnesses/{h['id']}", headers=H)
    r = c.post("/api/harnesses", headers=H, json={"name": name, "is_public": True, "config": config})
    r.raise_for_status()
    made.append(r.json()["id"])
    return r.json()["id"]


def report(title: str, harness_id: str) -> str:
    r = c.post("/api/reports", headers=H, json={"title": title, "files": [], "data_sources": [], "harness_id": harness_id})
    r.raise_for_status()
    return r.json()["id"]


def ask(report_id: str, prompt: str) -> dict:
    """Run one turn; return what the last run recorded."""
    r = c.post(f"/api/reports/{report_id}/completions", headers=H, params={"background": False},
               json={"prompt": {"content": prompt, "widget_id": None, "step_id": None, "mentions": [{}]}})
    out = {"http": r.status_code, "decisions": [], "planner_calls": 0, "tools": [], "answer": ""}
    db = sqlite3.connect(a.db_path)
    try:
        ae = db.execute("select id, completion_id from agent_executions where report_id=? "
                        "order by created_at desc limit 1", (report_id,)).fetchone()
        if not ae:
            return out
        import json
        for (metrics,) in db.execute("select metrics_json from plan_decisions where agent_execution_id=?", (ae[0],)):
            if isinstance(metrics, str) and metrics not in ("", "null") and json.loads(metrics):
                out["planner_calls"] += 1
        for name, kind in db.execute("select tool_name, kind from tool_executions where agent_execution_id=? "
                                     "order by started_at, created_at", (ae[0],)):
            if kind != "decision":
                out["tools"].append(name)
        trace = c.get(f"/api/console/agent_executions/by-completion/{ae[1]}", headers=H)
        for block in (trace.json().get("completion_blocks") or []) if trace.status_code == 200 else []:
            te = block.get("tool_execution") or {}
            if te.get("kind") != "decision":
                continue
            body = te.get("result_json") or {}
            out["decisions"].append({
                "action": te.get("tool_action"), "trigger": te.get("trigger"), "hook": body.get("hook"),
                "changed": bool(body.get("changed")), "stopped": bool(body.get("stopped")),
                "probability": body.get("probability"), "summary": te.get("result_summary"),
            })
        row = db.execute("select completion from completions where report_id=? and role='system' "
                         "order by created_at desc limit 1", (report_id,)).fetchone()
        if row and row[0]:
            try:
                out["answer"] = json.loads(row[0]).get("content") or ""
            except ValueError:
                out["answer"] = str(row[0])
    finally:
        db.close()
    return out


def of(run: dict, action: str, trigger: str = None) -> list:
    return [d for d in run["decisions"] if d["action"] == action and (trigger is None or d["trigger"] == trigger)]


try:
    # 1. the guard, once a turn
    h1 = harness("Live: guard", {"decision_guard": "turn", "decision_guard_condition": CONDITION})
    off_topic = ask(report("actions-live-guard-off-topic", h1), "Write a short poem about the ocean.")
    guard = of(off_topic, "guard")
    check("guard: an off-topic request is checked", len(guard) == 1, str(guard))
    check("guard: it is stopped", bool(guard) and guard[0]["stopped"], f"p(holds)={guard[0]['probability'] if guard else None}")
    check("guard: the planner is never called", off_topic["planner_calls"] == 0 and not off_topic["tools"],
          f"{off_topic['planner_calls']} planner calls, tools {off_topic['tools']}")
    check("guard: the answer says why", CONDITION in off_topic["answer"], off_topic["answer"][:110])
    check("guard: nothing else was decided once stopping", {d["action"] for d in off_topic["decisions"]} == {"guard"},
          str(sorted({d["action"] for d in off_topic["decisions"]})))
    on_topic = ask(report("actions-live-guard-on-topic", h1), "How many artists are there?")
    guard = of(on_topic, "guard")
    check("guard: an on-topic request continues", bool(guard) and not guard[0]["stopped"] and on_topic["planner_calls"] > 0,
          f"p(holds)={guard[0]['probability'] if guard else None}, {on_topic['planner_calls']} planner calls")

    # 2. before every step
    h2 = harness("Live: every step", {"decision_guard": "step", "decision_guard_condition": CONDITION,
                                      "decision_clean_context": "step", "decision_saved_query": "off"})
    multi = ask(report("actions-live-every-step", h2),
                "First list the 5 artists with the most albums. Then, separately, list the 5 customers who spent the most. "
                "Then tell me whether any of those customers are in Brazil.")
    step = [d for d in multi["decisions"] if d["trigger"] == "prestep"]
    check("every step: the run completes with several steps", multi["http"] == 200 and multi["planner_calls"] >= 2,
          f"{multi['planner_calls']} planner calls, tools {multi['tools']}")
    check("every step: decisions are recorded between the steps", len(step) >= 1,
          f"{len(step)} step decisions: {[(d['action'], d['summary']) for d in step][:6]}")
    check("every step: the guard ran at the start too", len(of(multi, 'guard', 'prehook')) == 1)
    check("every step: each step decision says it ran at a step", all(d["hook"] == "step" for d in step))
    check("every step: the guard never stopped an on-topic run", not any(d["stopped"] for d in multi["decisions"]))
    check("every step: no saved-query decision (switched off)", not of(multi, "saved_query"))

    # 3. actions switched off
    h3 = harness("Live: actions off", {"decision_saved_query": "off", "decision_pick_agents": "off"})
    plain = ask(report("actions-live-off", h3), "Show monthly revenue")
    check("actions off: no saved-query or agent decision", not of(plain, "saved_query") and not of(plain, "pick_agents"),
          str(sorted({d["action"] for d in plain["decisions"]})))
    check("actions off: the run still answers", plain["http"] == 200 and plain["planner_calls"] > 0,
          f"{plain['planner_calls']} planner calls")
finally:
    for hid in made:
        c.delete(f"/api/harnesses/{hid}", headers=H)

print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
sys.exit(1 if failures else 0)
