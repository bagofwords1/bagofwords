#!/usr/bin/env python3
"""Live run for the sub-agent full-run view (docs/feedback-loops/sub-agent-full-run.md).

Creates a report on the Checkout Ops demo, asks the planted RCA question so
the agent launches a wave of sub-agents, waits for the fan-in, then checks
that the transcript endpoint returns each child's full run and that the
console trace nests the children. Prints the report id for the UI capture.

Requires the stack (boot_stack.sh), seed_org.py, setup_haiku_llm.py and
seed_rca_incident.py --install. Run from backend/:
    uv run python ../tools/agent/sub_agent_trace_live.py
"""
import os
import sys
import time

import httpx

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
EMAIL = os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com")
PASSWORD = os.environ.get("BOW_ADMIN_PASSWORD", "Password123!")
PROMPT = os.environ.get("BOW_RCA_PROMPT", (
    "Paid orders dropped about 15% since mid-September. Why? Test the likely causes "
    "separately with sub-agents and tell me which one it is, with evidence, and which ones you ruled out."
))

c = httpx.Client(base_url=BASE, timeout=600)
tok = c.post("/api/auth/jwt/login", data={"username": EMAIL, "password": PASSWORD}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}

ds = next(d for d in c.get("/api/data_sources", headers=H).json() if d["name"] == "Checkout Ops")
report = c.post("/api/reports", json={"title": "Paid orders drop — RCA", "data_sources": [ds["id"]]}, headers=H).json()
rid = report["id"]
print("report", rid)

r = c.post(f"/api/reports/{rid}/completions", params={"background": True},
           json={"prompt": {"content": PROMPT, "widget_id": None, "step_id": None, "mentions": [{}]}}, headers=H)
assert r.status_code == 200, r.text

deadline = time.time() + 1200
wave = None
while time.time() < deadline:
    data = c.get(f"/api/reports/{rid}/sub-agents", headers=H).json()
    waves = data.get("waves") or []
    if waves and all(w["status"] in ("done", "timed_out", "stopped") for w in waves):
        comps = c.get(f"/api/reports/{rid}/completions", headers=H).json()
        comps = comps.get("completions", comps) if isinstance(comps, dict) else comps
        if all(x.get("status") != "in_progress" for x in comps):
            wave = waves[-1]
            break
    time.sleep(5)
if wave is None:
    sys.exit("no finished wave within the deadline")

ok = True
for run in wave["sub_agents"]:
    t = c.get(f"/api/reports/{rid}/sub-agents/{run['sub_agent_id']}/transcript", headers=H).json()
    blocks = next(x for x in t["completions"] if x["role"] == "system")["completion_blocks"]
    tools = [b["tool_execution"]["tool_name"] for b in blocks if b.get("tool_execution")]
    print(f"  {run['title']!r}: {run['status']}/{run['exit_reason']} outcome={run.get('outcome')} "
          f"blocks={len(blocks)} tools={tools}")
    ok &= bool(blocks)

conv = c.get(f"/api/console/reports/{rid}/conversation", headers=H).json()
kids = [x for x in conv["turns"] if x.get("parent_agent_execution_id")]
print(f"trace: total_turns={conv['total_turns']} sub_agent_runs={conv['sub_agent_runs']} nested={len(kids)}")
ok &= len(kids) == sum(len(w["sub_agents"]) for w in c.get(f"/api/reports/{rid}/sub-agents", headers=H).json()["waves"])
print("RESULT", "PASS" if ok else "FAIL")
with open(os.environ.get("BOW_REPORT_ID_FILE", "/tmp/bow-agent/sub_agent_trace_report"), "w") as f:
    f.write(rid)
