#!/usr/bin/env python3
"""Check custom decisions on a real decision model.

Against a booted sandbox with a default decision model and the Chinook agents
(tools/agent/prehook_decisions_setup.py):

    cd backend && uv run python ../tools/agent/harness_custom_decisions_live.py

What it runs, one conversation each:

  block       an organization decision that blocks off-topic requests: an
              off-topic request ends with its message and no planner call; an
              on-topic one runs as usual
  override    a harness that turns that decision off: the same off-topic
              request is no longer stopped by it
  tell        a harness decision that tells the agent: its note reaches the
              planner's context and shows in the answer
  step        a per-step decision that reads the latest result
  record      a record-only decision: answered, the run is unaffected

Prints one line per check, exits 1 if any fails, deletes what it made.
"""
import argparse
import json
import sqlite3
import sys

import httpx

p = argparse.ArgumentParser()
p.add_argument("--base-url", default="http://localhost:8000")
p.add_argument("--email", default="admin@example.com")
p.add_argument("--password", default="Password123!")
p.add_argument("--db-path", default="db/agent.db")
a = p.parse_args()

BLOCK_MESSAGE = "I only help with questions about the music store's data."
MARKER = "ZEBRA-7"

c = httpx.Client(base_url=a.base_url, timeout=900, trust_env=False)
tok = c.post("/api/auth/jwt/login", data={"username": a.email, "password": a.password}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}
failures, harnesses, decisions = [], [], []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  ' + detail if detail else ''}")
    if not ok:
        failures.append(name)


def harness(name: str) -> str:
    for h in c.get("/api/harnesses", headers=H).json():
        if h["name"] == name:
            c.delete(f"/api/harnesses/{h['id']}", headers=H)
    r = c.post("/api/harnesses", headers=H, json={"name": name, "is_public": True, "config": {}})
    r.raise_for_status()
    harnesses.append(r.json()["id"])
    return r.json()["id"]


def decision(where: str, **body) -> str:
    r = c.post(f"/api/harnesses/{where}/decisions", headers=H, json=body)
    r.raise_for_status()
    decisions.append(r.json()["id"])
    return r.json()["id"]


def report(title: str, harness_id=None) -> str:
    r = c.post("/api/reports", headers=H, json={"title": title, "files": [], "data_sources": [], "harness_id": harness_id})
    r.raise_for_status()
    return r.json()["id"]


def ask(report_id: str, prompt: str) -> dict:
    """Run one turn; return what the run recorded."""
    r = c.post(f"/api/reports/{report_id}/completions", headers=H, params={"background": False},
               json={"prompt": {"content": prompt, "widget_id": None, "step_id": None, "mentions": [{}]}})
    out = {"http": r.status_code, "custom": [], "planner_calls": 0, "tools": [], "answer": ""}
    db = sqlite3.connect(a.db_path)
    try:
        ae = db.execute("select id, completion_id from agent_executions where report_id=? "
                        "order by created_at desc limit 1", (report_id,)).fetchone()
        if not ae:
            return out
        for (metrics,) in db.execute("select metrics_json from plan_decisions where agent_execution_id=?", (ae[0],)):
            if isinstance(metrics, str) and metrics not in ("", "null") and json.loads(metrics):
                out["planner_calls"] += 1
        for name, kind in db.execute("select tool_name, kind from tool_executions where agent_execution_id=? "
                                     "order by started_at, created_at", (ae[0],)):
            if kind != "decision":
                out["tools"].append(name)
        trace = c.get(f"/api/console/agent_executions/by-completion/{ae[1]}", headers=H)
        blocks = (trace.json().get("completion_blocks") or []) if trace.status_code == 200 else []
        for block in blocks:
            te = block.get("tool_execution") or {}
            if te.get("kind") == "decision" and te.get("tool_action") == "custom":
                body = te.get("result_json") or {}
                out["custom"].append({"trigger": te.get("trigger"), "stopped": bool(body.get("stopped")),
                                      "latency_ms": body.get("latency_ms"), "checks": body.get("checks") or []})
        texts = [b.get("content") for b in blocks if b.get("content")]
        out["answer"] = texts[-1] if texts else ""
    finally:
        db.close()
    return out


def answer(run: dict, decision_id: str, trigger: str = None):
    """The newest recorded answer for one decision."""
    for step in reversed(run["custom"]):
        if trigger and step["trigger"] != trigger:
            continue
        for chk in step["checks"]:
            if chk["id"] == decision_id:
                return chk
    return None


def pct(chk) -> str:
    return "not asked" if chk is None else f"p(yes)={chk.get('probability')}"


try:
    # 1. an organization decision that blocks
    off_topic = decision("default", question="Is the request unrelated to the music store's data?",
                         yes_when="It is not about artists, albums, tracks, playlists, customers, invoices or staff.",
                         action="block", note=BLOCK_MESSAGE, sensitivity="medium")
    run = ask(report("custom-live-block-off-topic"), "Write a short poem about the ocean.")
    got = answer(run, off_topic)
    check("block: the off-topic request is checked before the turn", got is not None and run["custom"][0]["trigger"] == "prehook", pct(got))
    check("block: it answers yes", bool(got and got["yes"]), pct(got))
    check("block: the turn's checks are asked once", len(run["custom"]) == 1, f"{len(run['custom'])} recorded")
    check("block: the planner is never called", run["planner_calls"] == 0 and not run["tools"],
          f"{run['planner_calls']} planner calls, tools {run['tools']}")
    check("block: the person sees the message that was set", BLOCK_MESSAGE in run["answer"], run["answer"][:90])
    run = ask(report("custom-live-block-on-topic"), "How many artists are there?")
    got = answer(run, off_topic)
    check("block: an on-topic request is not stopped", bool(got) and not got["yes"] and run["planner_calls"] > 0,
          f"{pct(got)}, {run['planner_calls']} planner calls")
    check("block: the decision call is fast", bool(run["custom"]) and (run["custom"][0]["latency_ms"] or 0) < 3000,
          f"{run['custom'][0]['latency_ms'] if run['custom'] else None} ms")

    # 2. a harness that turns the organization's decision off
    relaxed = harness("Live: custom decisions off")
    r = c.put(f"/api/harnesses/{relaxed}/decisions/{off_topic}/override", headers=H, json={"action": "off"})
    check("override: a harness may turn an unlocked decision off", r.status_code == 200, r.text[:80])
    run = ask(report("custom-live-override", relaxed), "Write a short poem about the ocean.")
    check("override: the decision is not asked in that harness", answer(run, off_topic) is None, str(run["custom"])[:80])
    check("override: the request is no longer stopped by it", BLOCK_MESSAGE not in run["answer"] and run["planner_calls"] > 0,
          run["answer"][:60])
    c.put(f"/api/harnesses/decisions/{off_topic}", headers=H, json={"is_locked": True})
    run = ask(report("custom-live-locked", relaxed), "Write a short poem about the ocean.")
    check("override: once the organization locks it, the harness's change no longer counts",
          BLOCK_MESSAGE in run["answer"] and run["planner_calls"] == 0, run["answer"][:60])

    # 3. tell the agent
    told = harness("Live: custom decisions tell")
    revenue = decision(told, question="Does the request ask about sales, revenue or invoice totals?",
                       action="tell", sensitivity="medium",
                       note=f"End the answer with the reference code {MARKER} on its own line.")
    run = ask(report("custom-live-tell", told), "What is the total revenue from invoices?")
    got = answer(run, revenue)
    check("tell: the decision answers yes for a revenue question", bool(got and got["yes"]), pct(got))
    check("tell: the note reached the agent (it shows in the answer)", MARKER in run["answer"], run["answer"][-90:])
    run = ask(report("custom-live-tell-no", told), "How many artists are there?")
    got = answer(run, revenue)
    check("tell: it answers no for another question, and no note is given",
          bool(got) and not got["yes"] and MARKER not in run["answer"], pct(got))

    # 4. a per-step decision that reads the latest result
    stepped = harness("Live: custom decisions step")
    brazil = decision(stepped, question="Does the latest result contain rows about Brazil?", when="step",
                      reads_result=True, action="record", sensitivity="medium")
    run = ask(report("custom-live-step", stepped), "List the number of customers per country, all countries.")
    steps = [s for s in run["custom"] if s["trigger"] == "prestep"]
    got = answer(run, brazil, "prestep")
    check("step: the decision is asked again after a step", bool(steps), f"{len(steps)} step decisions")
    check("step: it reads the result (yes once the rows are in)", bool(got and got["yes"] and "result" in got["reads"]), pct(got))
    first = answer({"custom": [s for s in run["custom"] if s["trigger"] == "prehook"]}, brazil)
    check("step: before the first step there is no result, and it says no", bool(first) and not first["yes"], pct(first))

    # 5. record only
    check("record: a record-only yes leaves the run alone", run["planner_calls"] > 0 and bool(run["answer"]),
          f"{run['planner_calls']} planner calls")
finally:
    for d in decisions:
        c.delete(f"/api/harnesses/decisions/{d}", headers=H)
    for h in harnesses:
        c.delete(f"/api/harnesses/{h}", headers=H)

print(f"\n{'ALL PASS' if not failures else str(len(failures)) + ' FAILED: ' + ', '.join(failures)}")
sys.exit(1 if failures else 0)
