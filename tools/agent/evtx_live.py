#!/usr/bin/env python3
"""Live loop: an agent answers incident questions from Windows event logs (.evtx).

Before the change, an .evtx file on a network-directory connection was an
opaque binary: the agent could only pull printable strings out of it, with no
time, Event ID or message, and could not say what happened at a given minute.

Needs, already running: the backend (tools/agent/boot_stack.sh), seeded with
tools/agent/seed_org.py, and a real model registered as the org default
(tools/agent/setup_haiku_llm.py). The share holds the fixtures from
backend/tests/fixtures/evtx (System.evtx; Application.evtx with
LocaleMetaData/Application_1033.MTA).

    cd backend && uv run python ../tools/agent/evtx_live.py --root /mnt/winlogs/srv-web01

Prints the coverage, the agent's SQL and its answer; exits non-zero when the
agent did not query the events table or missed the facts in the logs.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid

import httpx

p = argparse.ArgumentParser()
p.add_argument("--base-url", default="http://localhost:8000")
p.add_argument("--email", default=os.environ.get("BOW_EMAIL", "admin@example.com"))
p.add_argument("--password", default=os.environ.get("BOW_PASSWORD", "Password123!"))
p.add_argument("--root", required=True)
a = p.parse_args()

c = httpx.Client(base_url=a.base_url, timeout=600, trust_env=False)
tok = c.post("/api/auth/jwt/login", data={"username": a.email, "password": a.password}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}


def ok(r):
    if r.status_code >= 400:
        sys.exit(f"{r.request.method} {r.request.url} -> {r.status_code} {r.text[:400]}")
    return r.json()


conn = ok(c.post("/api/connections", headers=H, json={
    "name": f"srv-web01 logs {uuid.uuid4().hex[:4]}", "type": "network_dir", "auth_policy": "system_only",
    "credentials": {}, "config": {"root_path": a.root, "index_mode": "fulltext"}}))
deadline = time.time() + 300
while time.time() < deadline:
    r = c.get(f"/api/connections/{conn['id']}/indexing", headers=H)
    if r.status_code == 200 and r.json()["status"] in ("completed", "failed", "cancelled"):
        break
    time.sleep(1)
print("indexing:", r.json()["status"])

agent = ok(c.post("/api/data_sources", headers=H, json={
    "name": f"Server logs {uuid.uuid4().hex[:4]}", "connection_ids": [conn["id"]], "kind": "agent",
    "is_public": True, "generate_summary": False, "generate_conversation_starters": False,
    "generate_ai_rules": False, "use_llm_sync": False}))
tables = ok(c.get(f"/api/data_sources/{agent['id']}/full_schema?page=1", headers=H))["tables"]
print("agent tables:", sorted((t["name"], t.get("is_active")) for t in tables if not t["name"].endswith(".txt")))

QUESTION = (
    "Users of srv-web01 reported trouble. Using the server's Windows event logs: what happened in the System "
    "log between 17:17 and 17:18 UTC on 12 July 2017 (which providers and event IDs, how many events), and "
    "what errors or warnings does the Application log record, with their messages?"
)
report = ok(c.post("/api/reports", headers=H, json={"title": "evtx live", "files": [], "data_sources": [agent["id"]]}))
started = time.time()
ok(c.post(f"/api/reports/{report['id']}/completions", headers=H, params={"background": False},
          json={"prompt": {"content": QUESTION}}))
print(f"completion took {time.time() - started:.0f}s")
dump = json.dumps(ok(c.get(f"/api/reports/{report['id']}/completions", headers=H)))
print("report:", report["id"])
with open(os.environ.get("EVTX_LIVE_DUMP", "/tmp/bow-agent/evtx_live.json"), "w") as out:
    out.write(dump)

checks = {
    "queried events": "FROM events" in dump or "from events" in dump,
    "named a System provider": "Microsoft-Windows" in dump,
    "quoted the rendered warning": "Classic warning" in dump,
    "quoted the rendered error": "Classic error" in dump,
}
for name, passed in checks.items():
    print(f"{'PASS' if passed else 'FAIL'}  {name}")
sys.exit(0 if all(checks.values()) else 1)
