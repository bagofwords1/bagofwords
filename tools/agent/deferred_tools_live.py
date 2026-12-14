#!/usr/bin/env python3
"""Live loop for deferred / conditional built-in tools (real LLM, real stack).

Drives chat turns through the API and prints, per turn, the tools the agent
ran (tool_executions) and the prompt tokens it sent (llm_usage_records), so the
deferral can be watched end to end:

- a deferred tool (create_scheduled_task) is found with search_tools and run
  with call_tool, landing in tool_executions under its own name;
- a conditional tool (edit_artifact, read_query) is not in the first turn's
  tool list and joins it once its object exists.

Prereqs: tools/agent/boot_stack.sh, seed_org.py --demo, setup_haiku_llm.py.

    cd backend && uv run python ../tools/agent/deferred_tools_live.py \
        [--scenario schedule|conditional|all] [--db-path db/agent.db]
"""
import argparse
import json
import os
import sqlite3
import time

import httpx

p = argparse.ArgumentParser()
p.add_argument("--base-url", default=os.environ.get("BOW_BASE_URL", "http://localhost:8000"))
p.add_argument("--email", default=os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com"))
p.add_argument("--password", default=os.environ.get("BOW_ADMIN_PASSWORD", "Password123!"))
p.add_argument("--db-path", default="db/agent.db")
p.add_argument("--scenario", default="all", choices=["schedule", "conditional", "all"])
p.add_argument("--label", default="", help="tag for this leg's report titles (e.g. before / after)")
a = p.parse_args()

c = httpx.Client(base_url=a.base_url, timeout=600)
tok = c.post("/api/auth/jwt/login", data={"username": a.email, "password": a.password}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}
ds_ids = [d["id"] for d in c.get("/api/data_sources/active", headers=H).json()]


def new_report(title):
    r = c.post("/api/reports", headers=H, json={"title": f"{title} {a.label}".strip(), "files": [], "data_sources": ds_ids})
    r.raise_for_status()
    return r.json()["id"]


def turn(report_id, prompt):
    since = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() - 1))
    t0 = time.monotonic()
    r = c.post(f"/api/reports/{report_id}/completions", headers=H, params={"background": False},
               json={"prompt": {"content": prompt, "widget_id": None, "step_id": None, "mentions": [{}]}})
    took = time.monotonic() - t0
    time.sleep(2)
    db = sqlite3.connect(a.db_path)
    tools = db.execute(
        """select te.tool_name, te.success, te.arguments_json from tool_executions te
           join agent_executions ae on ae.id = te.agent_execution_id
           where ae.report_id=? and te.created_at >= ? order by te.created_at""", (report_id, since)).fetchall()
    usage = db.execute(
        """select coalesce(prompt_tokens,0) + coalesce(cache_read_tokens,0) + coalesce(cache_creation_tokens,0),
                  coalesce(total_cost_usd,0)
           from llm_usage_records where report_id=? and created_at >= ? and scope='planner'
           order by created_at""",
        (report_id, since)).fetchall()
    answer = db.execute(
        """select completion from completions where report_id=? and role='system'
           order by created_at desc limit 1""", (report_id,)).fetchone()
    print(f"\n>>> {prompt}\n    http {r.status_code} in {took:.0f}s")
    for name, success, args in tools:
        extra = ""
        if name in ("search_tools", "call_tool"):
            j = json.loads(args or "{}")
            extra = f" {j.get('query') or j.get('name') or ''}"
        print(f"    tool: {name}{extra} success={success}")
    if usage:
        print(f"    planner calls: {len(usage)}; input tokens per call (incl. cached): "
              f"first={usage[0][0]} avg={sum(u[0] for u in usage) // len(usage)} "
              f"total={sum(u[0] for u in usage)}; cost=${sum(u[1] for u in usage):.4f}")
    if answer and answer[0]:
        text = (json.loads(answer[0]) if answer[0].startswith("{") else {"content": answer[0]}).get("content", "")
        print("    answer:", " ".join(str(text).split())[:300])
    return [t[0] for t in tools]


if a.scenario in ("schedule", "all"):
    print("\n=== deferred: scheduling goes through search_tools + call_tool ===")
    rid = new_report("deferred-schedule")
    print("report", rid)
    turn(rid, "Every Monday at 9am, send me the total number of customers. Set it up as a scheduled task.")

if a.scenario in ("conditional", "all"):
    print("\n=== conditional: read_query / edit_artifact join once their object exists ===")
    rid = new_report("deferred-conditional")
    print("report", rid)
    turn(rid, "Show the top 5 customers by total payments as a table.")
    turn(rid, "Show me the SQL of the query you just made.")
    turn(rid, "Make a simple dashboard with that table.")
    turn(rid, "Change the dashboard title to 'Top customers'.")
