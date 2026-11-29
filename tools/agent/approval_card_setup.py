#!/usr/bin/env python3
"""Seed a report whose run pauses on an MCP approval card ('ask' policy).

Prereqs (fresh sandbox): boot_stack.sh + seed_org.py, then
    cd backend && uv run python tests/mocks/content_mcp_http_server.py --port 3334 &
    STUB_PORT=9311 STUB_MCP_TOOL=delete_branch STUB_MCP_ARGS='{"branch":"feature-x"}' \
        uv run python ../tools/agent/stub_llm_mcp_call.py &
    uv run python ../tools/agent/setup_stub_llm.py --stub-url http://127.0.0.1:9311/v1
    uv run python ../tools/agent/approval_card_setup.py      # prints the report id

`delete_branch` is destructiveHint, so it starts on 'ask': the stub LLM calls
it and the run waits for Allow / Deny. Drive the UI with
tools/agent/approval_card_ui.mjs.
"""
import argparse
import os
import uuid

import httpx

p = argparse.ArgumentParser()
p.add_argument("--base-url", default="http://localhost:8000")
p.add_argument("--mcp-url", default="http://127.0.0.1:3334/mcp")
p.add_argument("--email", default=os.environ.get("BOW_EMAIL", "admin@example.com"))
p.add_argument("--password", default=os.environ.get("BOW_PASSWORD", "Password123!"))
a = p.parse_args()

c = httpx.Client(base_url=a.base_url, timeout=60, trust_env=False)
tok = c.post("/api/auth/jwt/login", data={"username": a.email, "password": a.password}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}

c.put("/api/organization/settings", headers=H,
      json={"config": {"mcp_enabled": {"value": True}}}).raise_for_status()
r = c.post("/api/data_sources", headers=H, json={
    "name": f"Approval card MCP {uuid.uuid4().hex[:6]}", "type": "mcp",
    "config": {"server_url": a.mcp_url, "transport": "streamable_http"}, "credentials": {},
    "auth_policy": "system_only", "generate_summary": False,
    "generate_conversation_starters": False, "generate_ai_rules": False,
})
r.raise_for_status()
ds = r.json()
conn_id = ds["connections"][0]["id"]
c.post(f"/api/connections/{conn_id}/refresh-tools", headers=H).raise_for_status()
r = c.post("/api/reports", headers=H, json={"title": "Approval card", "data_sources": [ds["id"]]})
r.raise_for_status()
print(r.json()["id"])
