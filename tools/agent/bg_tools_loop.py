#!/usr/bin/env python3
"""Background tool runs: the live detach → wake → "took" loop.

docs/feedback-loops/2026-12-14-background-tools.md (Loops A.2 and B). Drives
a RUNNING backend through its real API, as a person would:

  turn 1  "run the probe"         → debug_slow_probe (12 × 1 s, wait_s=3)
                                    moves to the background; the turn ends
  (wake)  the probe finishes      → exactly one tool_job wake turn
  turn 3  "how long did the probe take?" → its context says how long

and asserts at the HTTP / DB layers. With ``--stub-url`` it also asserts on
what the planner was sent (the stub keeps every request). With a real model
(Loop B) the model decides wait_s itself, so only the outcome is asserted.

The backend must run with TESTING=true or BOW_ENABLE_DEBUG_TOOLS=1 (the probe
is a debug tool). Credentials come from env (BOW_EMAIL / BOW_PASSWORD) or the
seed_org.py defaults; no secret is printed.

    cd backend && uv run python ../tools/agent/bg_tools_loop.py \\
        --base-url http://localhost:8000 --stub-url http://127.0.0.1:9099
    # Loop B, real model: drop --stub-url and pass --prompt-1 / --prompt-3
    # The adopter:  --tool create_data --with-data-source (with a create_data prompt)
    # Stop test:    --scenario stop
    # Restart test: --scenario restart-arm (it kills nothing itself: it stops
    #               once the probe has detached; kill and restart the backend)

Every run also fails if the backend log (--backend-log) shows a session-
concurrency error while it ran (design A.3).
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time

import httpx

p = argparse.ArgumentParser()
p.add_argument("--base-url", default="http://localhost:8000")
p.add_argument("--stub-url", default=None, help="bg_tools_stub_llm.py root; omit for a real model")
p.add_argument("--db", default=os.environ.get("BOW_LOOP_DB", "db/agent.db"), help="SQLite app DB (read-only checks)")
p.add_argument("--scenario", choices=["happy", "stop", "restart-arm"], default="happy")
p.add_argument("--prompt-1", default="Please run the probe: debug_slow_probe with 12 steps of 1 second.")
p.add_argument("--prompt-3", default="How long did the probe take?")
p.add_argument("--wake-timeout", type=float, default=90)
p.add_argument("--tool", default="debug_slow_probe", help="the backgroundable tool the prompt makes the agent call")
p.add_argument("--with-data-source", action="store_true", help="attach the org's first data source (create_data)")
p.add_argument("--backend-log", default=os.environ.get("BOW_BACKEND_LOG", "/tmp/bow-agent/backend.log"),
               help="checked for session-concurrency errors during the run (design A.3)")
a = p.parse_args()

EMAIL = os.environ.get("BOW_EMAIL", "admin@example.com")
PASSWORD = os.environ.get("BOW_PASSWORD", "Password123!")

# A turn may wait inline up to wait_s=280 s on a call before it detaches.
c = httpx.Client(base_url=a.base_url, timeout=330, trust_env=False)
tok = c.post("/api/auth/jwt/login", data={"username": EMAIL, "password": PASSWORD}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")
    return ok


def db():
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def probe_rows(report_id: str):
    with db() as con:
        return [dict(r) for r in con.execute(
            "SELECT te.* FROM tool_executions te JOIN agent_executions ae ON ae.id = te.agent_execution_id "
            "WHERE ae.report_id = ? AND te.tool_name = ? ORDER BY te.started_at", (report_id, a.tool))]


def completions(report_id: str):
    with db() as con:
        return [dict(r) for r in con.execute(
            "SELECT id, role, status, trigger_source, message_type, created_at FROM completions "
            "WHERE report_id = ? ORDER BY created_at", (report_id,))]


def send(report_id: str, prompt: str) -> float:
    """POST a completion and wait for its turn to end (background=False);
    seconds taken."""
    t0 = time.monotonic()
    r = c.post(f"/api/reports/{report_id}/completions", headers=H, params={"background": False},
               json={"prompt": {"content": prompt, "widget_id": None, "step_id": None, "mentions": [{}]}})
    r.raise_for_status()
    return time.monotonic() - t0


def wait_until(fn, timeout: float, every: float = 1.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = fn()
        if v:
            return v
        time.sleep(every)
    return fn()


# Design A.3 (session isolation): a detached tool must never use the agent's
# session while the turn does. These are the signatures of that collision.
SESSION_ERRORS = ("provisioning a new connection", "concurrent operations are not permitted",
                  "This transaction is closed", "MissingGreenlet", "Session is already flushing")
try:
    log_start = os.path.getsize(a.backend_log)
except OSError:
    log_start = None

# --- setup: the lab flag on, a fresh report ---------------------------------
r = c.put("/api/organization/settings", headers=H, json={"config": {"enable_background_tools": {"value": True}}})
check("setting enable_background_tools on", r.status_code == 200, str(r.status_code))
if a.stub_url:
    httpx.post(f"{a.stub_url}/reset", trust_env=False)
ds_ids = [d["id"] for d in c.get("/api/data_sources", headers=H).json()][:1] if a.with_data_source else []
report = c.post("/api/reports", headers=H, json={"title": f"Background {a.tool} {a.scenario}", "files": [], "data_sources": ds_ids}).json()
rid = report["id"]
print("report", rid)

# --- turn 1: detaches --------------------------------------------------------
secs = send(rid, a.prompt_1)
rows = probe_rows(rid)
check("turn 1 called the probe once", len(rows) == 1, f"{len(rows)} rows")
if not rows:
    sys.exit(1)
te = rows[0]
check("turn 1 ended while the probe ran", secs < 12, f"{secs:.1f}s")
st = c.get(f"/api/reports/{rid}/tool_executions/{te['id']}/status", headers=H).json()
check("status route: background", st["status"] == "background", json.dumps({k: st[k] for k in ("status", "background_reason", "progress")}))
check("row marked to wake on finish", bool(te["wake_on_finish"]) or st["status"] != "background")

if a.scenario == "stop":
    r = c.post(f"/api/reports/{rid}/tool_executions/{te['id']}/stop", headers=H)
    check("stop accepted", r.status_code == 200, str(r.status_code))
    t0 = time.monotonic()
    final = wait_until(lambda: (s := c.get(f"/api/reports/{rid}/tool_executions/{te['id']}/status", headers=H).json())["status"] != "background" and s, 30)
    check("stopped within the grace window", final and final["status"] == "stopped", f"{final and final['status']} after {time.monotonic() - t0:.1f}s")

if a.scenario == "restart-arm":
    # The operator kills the backend now and starts it again; the sweep marks
    # the lost job interrupted and the wake reports it.
    print(f"ARMED: kill the backend's process group now and start it again; within ~4 min the sweep "
          f"marks tool_execution {te['id']} interrupted and wakes report {rid} once")
    print(json.dumps({"report_id": rid, "tool_execution_id": te["id"]}))
    sys.exit(0)

# --- the wake ----------------------------------------------------------------
def woke():
    wakes = [x for x in completions(rid) if x["trigger_source"] == "tool_job" and x["role"] == "system"]
    return wakes if wakes and all(w["status"] != "in_progress" for w in wakes) else None

wakes = wait_until(woke, a.wake_timeout) or []
row = probe_rows(rid)[0]
expected = "stopped" if a.scenario == "stop" else "success"
check(f"probe ended {expected}", row["status"] == expected, f"{row['status']} {row['duration_ms'] and round(row['duration_ms'])}ms")
check("exactly one tool_job wake turn", len(wakes) == 1, f"{len(wakes)} wake turns")
heads = [x for x in completions(rid) if x["trigger_source"] == "tool_job" and x["role"] != "system"]
check("wake head is a tool_job_event", heads and heads[0]["message_type"] == "tool_job_event",
      heads and heads[0]["message_type"] or "none")
# The flag clears only once the wake turn has been delivered (it ends), so
# a real model's turn takes a few seconds here; the stub's is instant.
cleared = wait_until(lambda: not probe_rows(rid)[0]["wake_on_finish"], 120)
check("wake flag cleared after delivery", bool(cleared))
time.sleep(5)  # a duplicate wake would land within the claim window
check("still one wake after 5 s", len([x for x in completions(rid) if x["trigger_source"] == "tool_job" and x["role"] == "system"]) == 1)

if a.scenario == "happy":
    # --- turn 3: the context says how long the probe took --------------------
    send(rid, a.prompt_3)
    if a.stub_url:
        reqs = httpx.get(f"{a.stub_url}/requests", trust_env=False).json()
        last = reqs[-1]["text"] if reqs else ""
        # The probe's own history line, not the prompt's guidance text.
        probe_lines = [ln.strip() for ln in last.splitlines()
                       if ln.strip().startswith(("[ran in background ", "[took "))]
        check("turn 3 context states the probe's time", bool(probe_lines),
              probe_lines[0][:200] if probe_lines else "none")
        wake_req = next((r for r in reqs if "[Background tool finished]" in r["text"]), None)
        check("wake turn's prompt names the tool and status",
              bool(wake_req) and "debug_slow_probe" in wake_req["text"] and "success" in wake_req["text"])
        check("wake turn did not re-run the probe", not any(
            r["tool_call"] for r in reqs if "[Background tool finished]" in r["text"]))
    msgs = c.get(f"/api/reports/{rid}/completions?limit=20", headers=H).json().get("completions", [])
    answer = " ".join(b.get("content") or "" for b in (msgs[-1].get("completion_blocks") or [])) if msgs else ""
    check("turn 3 answered", bool(answer.strip()), answer[:120])
    if a.stub_url:
        check("turn 3 answer is the duration answer", "took about 12 seconds" in answer, answer[:80])

if log_start is not None:
    with open(a.backend_log, "rb") as fh:
        fh.seek(log_start)
        tail = fh.read().decode("utf-8", "replace")
    hits = [ln for ln in tail.splitlines() if any(sig in ln for sig in SESSION_ERRORS)]
    check("no session-concurrency error in the backend log (A.3)", not hits,
          (hits[0][:160] if hits else f"{len(tail.splitlines())} log lines scanned"))

failed = [n for n, ok, _ in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} checks passed" + (f"; FAILED: {failed}" if failed else ""))
sys.exit(1 if failed else 0)
