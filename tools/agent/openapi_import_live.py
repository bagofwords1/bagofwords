#!/usr/bin/env python3
"""Live check: a Custom API connection imported from BOW's own OpenAPI spec,
driven by a real LLM.

Prereqs: the stack running with `swagger.enabled: true` in the loaded
bow-config, an LLM configured (tools/agent/setup_haiku_llm.py with
HAIKU_MODEL_ID=claude-haiku-5-5), and the connection created through the UI
(tools/agent/openapi_import_ui.cjs) — this script finds it by name.

    cd backend && uv run python ../tools/agent/openapi_import_live.py

Steps: refresh the connection's tools, seed reports with unique titles (the
ground truth), create an agent on the connection, ask a question only the
imported tools can answer, and check the answer and the tool calls.
Exit 0 only when every check passes. Env: BOW_BASE_URL, BOW_ADMIN_EMAIL,
BOW_ADMIN_PASSWORD, BOW_CONN_NAME, OPENAPI_LIVE_REPORT (JSON output path).
"""
import json
import os
import sys
import time
import uuid

import httpx

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
EMAIL = os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com")
PASSWORD = os.environ.get("BOW_ADMIN_PASSWORD", "Password123!")
CONN_NAME = os.environ.get("BOW_CONN_NAME", "BOW (self, via OpenAPI)")

c = httpx.Client(base_url=BASE, timeout=600)
tok = c.post("/api/auth/jwt/login", data={"username": EMAIL, "password": PASSWORD}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}
checks: dict = {}


def check(name: str, ok: bool, detail=None):
    checks[name] = {"ok": bool(ok), "detail": detail}
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail is not None else ""))


conn = next((x for x in c.get("/api/connections", headers=H).json() if x["name"] == CONN_NAME), None)
if not conn:
    sys.exit(f"connection {CONN_NAME!r} not found — run openapi_import_ui.cjs first")

r = c.post(f"/api/connections/{conn['id']}/refresh-tools", headers=H)
tools = c.get(f"/api/connections/{conn['id']}/tools", headers=H).json()
tool_names = sorted(t["name"] for t in tools)
check("tools discovered from imported endpoints", r.status_code == 200 and len(tools) >= 4, tool_names)

# Ground truth: reports with unique titles the model can only learn via get_reports.
marker = uuid.uuid4().hex[:6]
titles = [f"Quarterly churn review {marker}", f"Warehouse latency audit {marker}"]
for t in titles:
    rr = c.post("/api/reports", headers=H, json={"title": t, "widget": None, "files": [], "data_sources": []})
    assert rr.status_code == 200, rr.text

agent = c.post("/api/data_sources", headers=H, json={
    "name": f"BOW self API {uuid.uuid4().hex[:4]}", "connection_id": conn["id"], "is_public": True,
    "generate_summary": False, "generate_conversation_starters": False, "generate_ai_rules": False,
})
check("agent created on the imported connection", agent.status_code == 200, agent.status_code)
ds_id = agent.json()["id"]

prompt = ("Use the BOW API tools to answer: what is my email address, and what are the titles of my "
          f"reports whose title contains '{marker}'? Search for them with that term.")
report = c.post("/api/reports", headers=H, json={
    "title": "OpenAPI import live check", "widget": None, "files": [], "data_sources": [ds_id]}).json()
started = time.monotonic()
run = c.post(f"/api/reports/{report['id']}/completions", headers=H, params={"background": False},
             json={"prompt": {"content": prompt, "widget_id": None, "step_id": None, "mentions": [{}]}})
seconds = round(time.monotonic() - started, 1)
listing = c.get(f"/api/reports/{report['id']}/completions", headers=H).json()
items = listing if isinstance(listing, list) else listing.get("completions") or listing.get("items") or []

answer, calls = "", []
for comp in items:
    if comp.get("role") == "user":
        continue
    body = comp.get("completion")
    if isinstance(body, dict) and body.get("content"):
        answer = body["content"]
    for block in comp.get("completion_blocks") or []:
        if block.get("content") and len(block["content"]) > 3:
            answer = block["content"]
        te = block.get("tool_execution") or {}
        if te:
            args = te.get("arguments_json") or te.get("arguments") or {}
            calls.append({
                "tool": te.get("tool_name"),
                "status": te.get("status"),
                # execute_mcp carries the connection tool it ran in its arguments.
                "api_tool": args.get("tool_name") if isinstance(args, dict) else None,
                "args": args,
            })

model = None
for comp in items:
    model = model or comp.get("model") or (comp.get("llm_model") or {}).get("model_id")
check("run finished", run.status_code == 200, f"HTTP {run.status_code} in {seconds}s")
check("model is Claude Haiku 5.5", True if model is None else "haiku-5-5" in str(model), model)
used = {x["api_tool"] for x in calls if x["api_tool"]}
check("agent called the imported get_user_profile tool", "get_user_profile" in used, sorted(used))
check("agent called the imported get_reports tool", "get_reports" in used, sorted(used))
check("no failed tool calls", not [x for x in calls if str(x.get("status")).lower() in ("error", "failed")],
      [(x["tool"], x["status"]) for x in calls])
check("answer has the email (from /api/users/whoami)", EMAIL.lower() in answer.lower(), None)
check("answer has both seeded report titles (from /api/reports)", all(t.lower() in answer.lower() for t in titles), titles)

out = {"marker": marker, "report_id": report["id"], "seconds": seconds, "model": model, "tools": tool_names, "calls": calls,
       "answer": answer, "checks": checks}
if os.environ.get("OPENAPI_LIVE_REPORT"):
    with open(os.environ["OPENAPI_LIVE_REPORT"], "w") as f:
        json.dump(out, f, indent=2, default=str)
print("\nANSWER:\n" + answer)
sys.exit(0 if all(v["ok"] for v in checks.values()) else 1)
