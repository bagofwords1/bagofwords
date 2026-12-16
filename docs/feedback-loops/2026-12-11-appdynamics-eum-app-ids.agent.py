"""Loop C: a real LLM agent asks about a Browser (EUM) app by numeric ID.

Needs: the stack (tools/agent/boot_stack.sh), an org + LLM
(seed_org.py, setup_haiku_llm.py), and the mock controller on :8090.
Creates an AppDynamics connection to the mock, asks one question, then
prints the agent's tool steps and the answer. The authority is the mock
controller's access log: a 200 on /rest/applications/301/metric-data.

  cd backend && uv run python ../docs/feedback-loops/2026-12-11-appdynamics-eum-app-ids.agent.py
"""
import json
import os
import sys
import time

import httpx

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
EMAIL = os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com")
PASSWORD = os.environ.get("BOW_ADMIN_PASSWORD", "Password123!")
MOCK = os.environ.get("APPD_MOCK_URL", "http://127.0.0.1:8090")
PROMPT = os.environ.get("LOOP_PROMPT", (
    "In AppDynamics, our browser (EUM) app has application ID 301. "
    "What was its average End User Response Time (ms) over the last hour?"
))

c = httpx.Client(base_url=BASE, timeout=120)
tok = c.post("/api/auth/jwt/login", data={"username": EMAIL, "password": PASSWORD}).json()["access_token"]
H = {"Authorization": f"Bearer {tok}"}
H["X-Organization-Id"] = c.get("/api/organizations", headers=H).json()[0]["id"]

name = "AppDynamics (mock)"
existing = {d["name"]: d["id"] for d in c.get("/api/data_sources", headers=H).json()}
ds_id = existing.get(name)
if not ds_id:
    r = c.post("/api/data_sources", headers=H, json={
        "name": name, "type": "appdynamics",
        "config": {"controller_url": MOCK, "account_name": "customer1",
                   "verify_ssl": False, "auth_type": "userpass"},
        "credentials": {"username": "admin", "password": "Secret123!"},
        "auth_policy": "system_only", "generate_summary": False,
        "generate_conversation_starters": False, "generate_ai_rules": False,
    })
    if r.status_code != 200:
        sys.exit(f"create failed: {r.status_code} {r.text[:400]}")
    ds_id = r.json()["id"]
    names = []
    for _ in range(120):
        fr = c.get(f"/api/data_sources/{ds_id}/full_schema", headers=H)
        body = fr.json() if fr.status_code == 200 else {}
        items = body.get("tables", body) if isinstance(body, dict) else body
        names = [t.get("name") for t in items] if isinstance(items, list) else []
        if names:
            break
        time.sleep(2)
    c.put(f"/api/data_sources/{ds_id}/update_tables_status",
          json={"activate": names, "deactivate": []}, headers=H)

rep = c.post("/api/reports", headers=H, json={"title": "EUM by app id", "data_sources": [ds_id]}).json()
r = c.post(f"/api/reports/{rep['id']}/completions", params={"background": "true"}, headers=H,
           json={"prompt": {"content": PROMPT, "mode": "chat"}})
r.raise_for_status()
cid = next(x for x in r.json()["completions"] if x["role"] == "system")["id"]
t0 = time.monotonic()
while True:
    comp = c.get(f"/api/reports/{rep['id']}/completions/{cid}", headers=H).json()
    if comp["status"] in ("success", "error", "stopped", "failed"):
        break
    if time.monotonic() - t0 > 600:
        sys.exit("timed out")
    time.sleep(3)

print(f"report={rep['id']} status={comp['status']} ({time.monotonic() - t0:.0f}s)")
for b in comp.get("completion_blocks") or []:
    te = b.get("tool_execution") or {}
    if te:
        print(f"  tool {te.get('tool_name')}: {te.get('status')}")
for b in comp.get("completion_blocks") or []:
    content = ((b.get("content") or "") if isinstance(b.get("content"), str) else "").strip()
    if content:
        print("  text:", content[:300].replace("\n", " "))
text = json.dumps(comp)
ok = comp["status"] == "success" and "not found" not in text
print("RESULT:", "PASS" if ok else "FAIL")
sys.exit(0 if ok else 1)
