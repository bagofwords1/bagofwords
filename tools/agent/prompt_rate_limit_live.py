#!/usr/bin/env python3
"""Live proof of per-user prompt rate limits and webhook per-minute/per-hour
limits, against a running stack (tools/agent/boot_stack.sh) whose default
model is a stub (tools/agent/slow_stub_llm.py + setup_stub_llm.py).

Drives every HTTP entry point that creates a prompt, as two real users, and
checks each answer plus the database:

  report chat JSON / SSE stream / queue, viewer chat (/r/{id}/chat),
  run a saved prompt, REST with a personal API key, MCP tools (create_data
  counts, get_context does not), inbound webhooks (minute + hour windows).

    cd backend && .venv/bin/python ../tools/agent/prompt_rate_limit_live.py \
        --db-url postgresql://postgres@localhost:5433/bow_live

Admin login comes from BOW_EMAIL / BOW_PASSWORD (defaults: the seed_org.py
admin). Exit code 0 only if every check passes.
"""
import argparse
import json
import os
import sys
import time
import uuid

import httpx
from sqlalchemy import create_engine, text

p = argparse.ArgumentParser()
p.add_argument("--base-url", default="http://localhost:8000")
p.add_argument("--db-url", required=True, help="the app database (sync URL)")
p.add_argument("--out", default=None, help="write the transcript as JSON here")
a = p.parse_args()

EMAIL = os.environ.get("BOW_EMAIL", "admin@example.com")
PASSWORD = os.environ.get("BOW_PASSWORD", "Password123!")
c = httpx.Client(base_url=a.base_url, timeout=120, trust_env=False)
db = create_engine(a.db_url.replace("postgresql://", "postgresql+psycopg2://", 1)
                   if a.db_url.startswith("postgresql://") else a.db_url)

transcript, failures = [], []


def check(name, ok, detail=""):
    transcript.append({"check": name, "ok": bool(ok), "detail": detail})
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  — {detail}" if detail else ""))
    if not ok:
        failures.append(name)


def q(sql, **params):
    with db.connect() as conn:
        return conn.execute(text(sql), params).scalar()


def login(email, password):
    r = c.post("/api/auth/jwt/login", data={"username": email, "password": password})
    r.raise_for_status()
    return r.json()["access_token"]


admin_tok = login(EMAIL, PASSWORD)
ORG = c.get("/api/organizations", headers={"Authorization": f"Bearer {admin_tok}"}).json()[0]["id"]


def H(tok):
    return {"Authorization": f"Bearer {tok}", "X-Organization-Id": ORG}


def me(tok):
    return c.get("/api/users/whoami", headers=H(tok)).json()["id"]


def set_limits(**values):
    r = c.put("/api/organization/settings", json={"config": {k: {"value": v} for k, v in values.items()}},
              headers=H(admin_tok))
    assert r.status_code == 200, r.text


def all_off():
    set_limits(prompt_rate_limit_per_minute=0, prompt_rate_limit_per_hour=0, prompt_rate_limit_per_day=0,
               webhook_rate_limit_per_min=60, webhook_rate_limit_per_hour=0)


def events(uid, scope="prompt"):
    return q("select count(*) from rate_limit_events where scope=:s and organization_id=:o and subject_id=:u",
             s=scope, o=ORG, u=uid)


def user_prompts(report_id):
    return q("select count(*) from completions where report_id=:r and role='user'", r=report_id)


def new_report(tok, title):
    r = c.post("/api/reports", json={"title": title, "files": [], "data_sources": []}, headers=H(tok))
    r.raise_for_status()
    return r.json()["id"]


def body(content=None, **extra):
    return {"prompt": {"content": content or f"how many tracks? {uuid.uuid4().hex[:4]}", "mentions": [{}]}, **extra}


def send(tok, rid, mode):
    url = f"/api/reports/{rid}/completions"
    if mode == "json":
        return c.post(url, json=body(), headers=H(tok))
    if mode == "queue":
        return c.post(url, json=body(queue=True), headers=H(tok))
    if mode == "stream":
        with c.stream("POST", url, json=body(stream=True), headers=H(tok)) as r:
            r.read()
            return r
    if mode == "viewer_chat":
        with c.stream("POST", f"/api/r/{rid}/chat/completions", json=body(), headers=H(tok)) as r:
            r.read()
            return r
    raise ValueError(mode)


def refused(r, window, limit, name):
    try:
        b = r.json()
    except Exception:
        b = {}
    ok = (r.status_code == 429 and b.get("error_code") == "prompt.rate_limited"
          and b.get("params", {}).get("window") == window and b.get("params", {}).get("limit") == limit
          and r.headers.get("Retry-After") == str(b.get("params", {}).get("retry_after")))
    check(name, ok, f"{r.status_code} Retry-After={r.headers.get('Retry-After')} {b.get('message') or b.get('detail')}")


def wait_runs_done(rid, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        busy = q("select count(*) from completions where report_id=:r and role='system' "
                 "and status in ('in_progress','queued')", r=rid)
        queued = q("select count(*) from completions where report_id=:r and status='queued'", r=rid)
        if not busy and not queued:
            return True
        time.sleep(0.5)
    return False


# ── setup: a member with their own login and a personal API key ─────────────
member_email = f"rl-member-{uuid.uuid4().hex[:6]}@example.com"
member_pw = "MemberPass123!"
r = c.post(f"/api/organizations/{ORG}/members",
           json={"organization_id": ORG, "email": member_email, "role": "member"}, headers=H(admin_tok))
r.raise_for_status()
invite = q("select invite_token from memberships where email=:e and user_id is null "
           "order by created_at desc limit 1", e=member_email)
r = c.post("/api/auth/register", json={"name": "RL Member", "email": member_email, "password": member_pw,
                                        "invite_token": invite})
assert r.status_code == 201, r.text
member_tok = login(member_email, member_pw)
ADMIN, MEMBER = me(admin_tok), me(member_tok)
api_key = c.post("/api/api_keys", json={"name": "rl-live"}, headers=H(member_tok)).json()["key"]
KEY = {"X-API-Key": api_key}

# Start every run from empty windows (earlier runs of this script leave events).
with db.begin() as conn:
    conn.execute(text("delete from rate_limit_events where organization_id=:o"), {"o": ORG})

print("\n[0] limits off (the default): nothing is recorded, nothing refused")
all_off()
cfg = c.get("/api/organization/settings", headers=H(admin_tok)).json()["config"]
check("defaults: prompt limits 0, webhook 60/min and 0/hour",
      [cfg[k]["value"] for k in ("prompt_rate_limit_per_minute", "prompt_rate_limit_per_hour",
                                  "prompt_rate_limit_per_day", "webhook_rate_limit_per_min",
                                  "webhook_rate_limit_per_hour")] == [0, 0, 0, 60, 0],
      json.dumps({k: cfg[k]["value"] for k in cfg if "rate_limit" in k}))
rid = new_report(admin_tok, "rate limits off")
codes = [send(admin_tok, rid, "json").status_code for _ in range(5)]
wait_runs_done(rid)
check("5 prompts accepted with limits off", codes == [200] * 5, str(codes))
check("no rate_limit_events written while off", events(ADMIN) == 0, f"events={events(ADMIN)}")
done = q("select count(*) from completions where report_id=:r and role='system' and status='success'", r=rid)
check("the stub model answered every prompt", done == 5, f"successful system completions={done}")

print("\n[1] per-minute limit 4, admin: JSON, SSE stream, queue, viewer chat each count")
set_limits(prompt_rate_limit_per_minute=4)
rid = new_report(admin_tok, "rate limits minute")
r_json = send(admin_tok, rid, "json")
wait_runs_done(rid)
r_stream = send(admin_tok, rid, "stream")
wait_runs_done(rid)
r_queue = send(admin_tok, rid, "queue")
wait_runs_done(rid)
put = c.put(f"/api/reports/{rid}/visibility/artifact",
            json={"visibility": "internal", "artifact_chat_enabled": True, "artifact_chat_data_source_ids": []},
            headers=H(admin_tok))
r_chat = send(admin_tok, rid, "viewer_chat")
check("JSON, SSE, queue and viewer-chat prompts accepted",
      [r_json.status_code, r_stream.status_code, r_queue.status_code, r_chat.status_code] == [200] * 4,
      f"{[r_json.status_code, r_stream.status_code, r_queue.status_code, r_chat.status_code]} (visibility {put.status_code})")
check("4 events recorded for the admin", events(ADMIN) == 4, f"events={events(ADMIN)}")
before = user_prompts(rid)
for mode in ("json", "stream", "queue", "viewer_chat"):
    refused(send(admin_tok, rid, mode), "minute", 4, f"5th prompt refused via {mode}")
check("refused prompts stored nothing", user_prompts(rid) == before and events(ADMIN) == 4,
      f"user prompts {before}->{user_prompts(rid)}, events={events(ADMIN)}")

pr = c.post("/api/prompts", json={"text": "how many tracks?", "scope": "private"}, headers=H(admin_tok)).json()
reports_before = q("select count(*) from reports where user_id=:u", u=ADMIN)
refused(c.post(f"/api/prompts/{pr['id']}/run", json={}, headers=H(admin_tok)), "minute", 4,
        "running a saved prompt refused")
check("refused saved-prompt run created no report",
      q("select count(*) from reports where user_id=:u", u=ADMIN) == reports_before)

mcp_admin_key = c.post("/api/api_keys", json={"name": "rl-live-admin"}, headers=H(admin_tok)).json()["key"]


def mcp(key, name, args):
    r = c.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": name, "arguments": args}}, headers={"X-API-Key": key})
    return r.status_code, r.json().get("result", {})


st, res = mcp(mcp_admin_key, "create_data", {"prompt": "count tracks", "report_id": rid})
check("MCP create_data refused (isError, prompt.rate_limited)",
      st == 200 and res.get("isError") and res.get("_meta", {}).get("error_code") == "prompt.rate_limited",
      (res.get("content") or [{}])[0].get("text", "")[:120])
st, res = mcp(mcp_admin_key, "get_context", {"report_id": rid})
check("MCP get_context is not a prompt: still served", st == 200 and not res.get("isError"),
      f"{st} {json.dumps(res)[:160]}")

print("\n[2] the member has their own budget; API key and MCP share it")
mrid = new_report(member_tok, "member budget")
codes = []
for i in range(3):
    codes.append(c.post(f"/api/reports/{mrid}/completions", json=body(), headers={**KEY}).status_code)
    wait_runs_done(mrid)
check("member: 3 prompts with a personal API key accepted while the admin is blocked", codes == [200] * 3, str(codes))
st, res = mcp(api_key, "create_data", {"prompt": "count tracks", "report_id": mrid})
check("member: MCP create_data accepted as the 4th prompt", st == 200 and not res.get("isError"),
      (res.get("content") or [{}])[0].get("text", "")[:80])
wait_runs_done(mrid)
check("member: 4 events", events(MEMBER) == 4, f"events={events(MEMBER)}")
refused(c.post(f"/api/reports/{mrid}/completions", json=body(), headers={**KEY}), "minute", 4,
        "member: 5th prompt over the API key refused")
check("admin still at 4 events (budgets are separate)", events(ADMIN) == 4)

print("\n[3] per-hour limit: minute off, hour 6 — admin has 4 in the hour")
set_limits(prompt_rate_limit_per_minute=0, prompt_rate_limit_per_hour=6)
codes = [send(admin_tok, rid, "json").status_code for _ in range(2)]
wait_runs_done(rid)
check("2 more prompts accepted up to the hour limit", codes == [200, 200], str(codes))
refused(send(admin_tok, rid, "json"), "hour", 6, "7th prompt in the hour refused (window=hour)")

print("\n[4] raising / clearing the limit applies at once; cleared records nothing")
set_limits(prompt_rate_limit_per_hour=0)
n = events(ADMIN)
r = send(admin_tok, rid, "json")
wait_runs_done(rid)
check("limit cleared: accepted again", r.status_code == 200, str(r.status_code))
check("limit cleared: no new event recorded", events(ADMIN) == n, f"{n} -> {events(ADMIN)}")

print("\n[5] webhooks: 3 per minute, 5 per hour")
set_limits(webhook_rate_limit_per_min=3, webhook_rate_limit_per_hour=5)
wrid = new_report(admin_tok, "webhook target")
hook = c.post(f"/api/reports/{wrid}/webhooks", json={"name": "rl", "auth_mode": "url_token"},
              headers=H(admin_tok)).json()
token = hook["token"]
codes = [c.post(f"/webhooks/{token}", json={"type": "ping", "n": i}).status_code for i in range(3)]
check("3 deliveries accepted", codes == [200] * 3, str(codes))
r = c.post(f"/webhooks/{token}", json={"type": "ping"})
b = r.json()
check("4th delivery in the minute → 429 window=minute",
      r.status_code == 429 and b.get("window") == "minute" and r.headers.get("Retry-After") == str(b.get("retry_after")),
      f"{r.status_code} {b}")
# Move the 3 events 2 minutes into the past: the minute window is free, the hour is not.
with db.begin() as conn:
    conn.execute(text("update rate_limit_events set occurred_at = occurred_at - interval '2 minutes' "
                      "where scope='webhook' and organization_id=:o"), {"o": ORG})
codes = [c.post(f"/webhooks/{token}", json={"type": "ping"}).status_code for _ in range(2)]
r = c.post(f"/webhooks/{token}", json={"type": "ping"})
b = r.json()
check("2 more accepted after the minute passes (5 in the hour)", codes == [200, 200], str(codes))
check("6th delivery in the hour → 429 window=hour", r.status_code == 429 and b.get("window") == "hour",
      f"{r.status_code} {b}")
check("webhook events recorded = 5 (refusals record nothing)", events(ORG, "webhook") == 5,
      f"events={events(ORG, 'webhook')}")

all_off()
print(f"\n{len(transcript) - len(failures)}/{len(transcript)} checks passed")
if a.out:
    with open(a.out, "w") as f:
        json.dump(transcript, f, indent=2)
sys.exit(1 if failures else 0)
