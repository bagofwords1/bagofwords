#!/usr/bin/env python3
"""Ask the agent something over WhatsApp and see what the phone would get.

Runs a fake Meta Graph API, connects a WhatsApp number to the sandbox org,
links the admin to a made-up phone, posts a signed webhook message, and saves
every reply (messages.jsonl, chart PNGs) to OUT. Demo data only.

    # start the backend with WHATSAPP_GRAPH_BASE_URL=http://127.0.0.1:8099
    # and BOW_CHROMIUM_EXECUTABLE set (tools/agent/boot_stack.sh, seed_org.py --demo,
    # an LLM), then:
    cd backend && uv run python ../tools/agent/whatsapp_chart_live.py /tmp/wa \\
        "Revenue by billing country as a bar chart, green, Canada in red"

Env: BOW_BASE_URL, BOW_ADMIN_EMAIL, BOW_ADMIN_PASSWORD, BOW_SQLITE_DB
(default db/agent.db), WAIT_S (default 90).
"""
import datetime
import hashlib
import hmac
import itertools
import json
import os
import pathlib
import sqlite3
import sys
import threading
import time
import uuid

import httpx
import uvicorn
from fastapi import FastAPI, Request

PHONE, NUMBER_ID, SECRET = "15550002", "15550100", "sandbox-secret"
if len(sys.argv) != 3:
    sys.exit(__doc__)
out, question = pathlib.Path(sys.argv[1]), sys.argv[2]
out.mkdir(parents=True, exist_ok=True)

graph, ids, done = FastAPI(), itertools.count(1), threading.Event()


@graph.post("/{number}/media")
async def media(number: str, request: Request):
    form, n = await request.form(), next(ids)
    path = out / f"image_{n}.png"
    path.write_bytes(await form["file"].read())
    print("image:", path)
    return {"id": str(n)}


@graph.api_route("/{path:path}", methods=["GET", "POST"])
async def anything(path: str, request: Request):
    if request.method == "POST":
        message = json.loads(await request.body())
        with open(out / "messages.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(message, ensure_ascii=False) + "\n")
        if message.get("type") == "text":
            print("text:", message["text"]["body"])
        if (message.get("reaction") or {}).get("emoji") == "\u2705":
            done.set()
    return {"messages": [{"id": f"wamid.{next(ids)}"}], "id": path, "display_phone_number": "+1 555 0100", "verified_name": "Demo"}


server = uvicorn.Server(uvicorn.Config(graph, host="127.0.0.1", port=8099, log_level="warning"))
thread = threading.Thread(target=server.run, daemon=True)
thread.start()
while not server.started:
    time.sleep(0.1)

api = httpx.Client(base_url=os.environ.get("BOW_BASE_URL", "http://localhost:8000"), timeout=60)
login = {"username": os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com"), "password": os.environ.get("BOW_ADMIN_PASSWORD", "Password123!")}
auth = {"Authorization": f"Bearer {api.post('/api/auth/jwt/login', data=login).json()['access_token']}"}
org = api.get("/api/organizations", headers=auth).json()[0]["id"]
headers = {**auth, "X-Organization-Id": org}
user = api.get("/api/users/whoami", headers=headers).json()["id"]
# 400 when the number is already connected (a second run).
api.post("/api/settings/integrations/whatsapp", headers=headers, json={
    "access_token": "sandbox", "phone_number_id": NUMBER_ID, "waba_id": "sandbox", "app_secret": SECRET, "verify_token": "sandbox", "name": "Demo"})
with sqlite3.connect(os.environ.get("BOW_SQLITE_DB") or "db/agent.db", timeout=20) as db:
    platform = db.execute("select id from external_platforms where platform_type='whatsapp' and organization_id=? and platform_config like ?", (org, f'%{NUMBER_ID}%')).fetchone()[0]
    if not db.execute("select 1 from external_user_mappings where external_user_id=?", (PHONE,)).fetchone():
        now = datetime.datetime.now(datetime.UTC).replace(tzinfo=None).isoformat(" ")
        db.execute(
            "insert into external_user_mappings (id, created_at, updated_at, organization_id, platform_id, platform_type, external_user_id, app_user_id, is_verified) values (?,?,?,?,?,'whatsapp',?,?,1)",
            (str(uuid.uuid4()), now, now, org, platform, PHONE, user))

message = {"from": PHONE, "id": f"wamid.{uuid.uuid4().hex}", "timestamp": str(int(time.time())), "type": "text", "text": {"body": question}}
value = {"metadata": {"phone_number_id": NUMBER_ID}, "contacts": [{"wa_id": PHONE, "profile": {"name": "Demo"}}], "messages": [message]}
body = json.dumps({"object": "whatsapp_business_account", "entry": [{"id": "sandbox", "changes": [{"field": "messages", "value": value}]}]}).encode()
signature = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
print("webhook:", api.post("/api/settings/integrations/whatsapp/webhook", content=body, headers={"x-hub-signature-256": signature}).status_code)
finished = done.wait(float(os.environ.get("WAIT_S", "90")))
time.sleep(5)  # the image and the text are sent by separate tasks
server.should_exit = True
thread.join(5)
print("finished" if finished else "timed out")
