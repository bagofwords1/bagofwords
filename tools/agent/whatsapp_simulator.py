#!/usr/bin/env python3
"""A local WhatsApp: Meta's Cloud API on one side, the person's phone on the other.

    cd backend && uv run --no-sync python ../tools/agent/whatsapp_simulator.py

Start the BOW backend with
WHATSAPP_GRAPH_BASE_URL=http://127.0.0.1:9320/graph and every outbound call
(credential probe, text, reactions, typing, media upload, documents) lands here.

Graph API side
  GET  /graph/{phone_number_id}            credential probe
  GET  /graph/{media_id}                   where to download what the person sent
  GET  /graph/cdn/{media_id}               its bytes (needs the access token)
  POST /graph/{phone_number_id}/media      upload. Refuses a declared type that
       is not on Meta's published "Supported media types" list. Meta documents
       the list but not the exact refusal, so the 400 here is an assumption.
  POST /graph/{phone_number_id}/messages   text / document / image / reaction

Phone side (what a test drives)
  POST /phone/send   {"to": phone_number_id, "from": wa_id, "text": ...}
       delivers a signed webhook to BOW, like Meta does. A voice message:
       {"audio": <base64>, "mime_type": "audio/ogg; codecs=opus"} in place of "text"
  GET  /phone/chat   everything the person received, as JSON
  GET  /phone/media/{id}   the bytes of a received file
  GET  /             the chat as a page, for a screenshot

Env: SIM_PORT (9320), BOW_BASE_URL (http://127.0.0.1:8000),
SIM_APP_SECRET (sim-secret: connect the numbers with the same one),
SIM_REJECT_MEDIA=1 to refuse every upload (a Meta outage).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import re
import time
import uuid

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

BOW = os.environ.get("BOW_BASE_URL", "http://127.0.0.1:8000")
SECRET = os.environ.get("SIM_APP_SECRET", "sim-secret")
OOXML = "application/vnd.openxmlformats-officedocument."
# developers.facebook.com -> WhatsApp -> Media -> "Supported media types"
SUPPORTED = {
    "text/plain", "application/pdf", "application/msword", "application/vnd.ms-excel",
    "application/vnd.ms-powerpoint", OOXML + "spreadsheetml.sheet",
    OOXML + "wordprocessingml.document", OOXML + "presentationml.presentation",
    "image/jpeg", "image/png", "image/webp",
    "audio/aac", "audio/amr", "audio/mpeg", "audio/mp4", "audio/ogg", "video/3gpp", "video/mp4",
}

app = FastAPI()
media: dict[str, dict] = {}
chat: list[dict] = []
state = {"reject_media": os.environ.get("SIM_REJECT_MEDIA") == "1"}


def _error(message: str, code: int = 100) -> JSONResponse:
    return JSONResponse({"error": {"message": message, "type": "OAuthException", "code": code}}, 400)


@app.get("/graph/cdn/{mid}")
async def cdn(mid: str, request: Request):
    if not request.headers.get("authorization") or mid not in media:
        return Response(status_code=401 if mid in media else 404)
    return Response(media[mid]["bytes"], media_type=media[mid]["type"])


@app.get("/graph/{number}")
async def probe(number: str, request: Request):
    if number in media:
        return {"id": number, "mime_type": media[number]["type"],
                "url": str(request.base_url) + f"graph/cdn/{number}"}
    return {"id": number, "display_phone_number": "+1555" + number[-7:], "verified_name": "Sim " + number}


@app.post("/graph/{number}/media")
async def upload(number: str, request: Request):
    form = await request.form()
    part, declared = form.get("file"), str(form.get("type") or "")
    refused = state["reject_media"] or declared not in SUPPORTED or part.content_type != declared
    chat.append({"kind": "upload", "number": number, "type": declared, "refused": refused, "at": time.time()})
    if refused:
        return _error(f"(#100) Param file has an unsupported type: {declared}")
    mid = uuid.uuid4().hex
    media[mid] = {"type": declared, "bytes": await part.read()}
    return {"id": mid}


@app.post("/graph/{number}/messages")
async def message(number: str, request: Request):
    body = await request.json()
    kind = body.get("type")
    if body.get("status") == "read" or kind == "reaction":
        return {"success": True}
    entry = {"kind": kind, "number": number, "to": body.get("to"), "at": time.time()}
    if kind == "text":
        entry["text"] = body["text"]["body"]
    elif kind in ("document", "image"):
        obj = body[kind]
        if obj.get("id") not in media:
            return _error("Media id not found", 131052)
        entry.update(media_id=obj["id"], filename=obj.get("filename"), caption=obj.get("caption"),
                     type=media[obj["id"]]["type"], size=len(media[obj["id"]]["bytes"]))
    else:
        return _error(f"unsupported message type {kind}")
    chat.append(entry)
    return {"messages": [{"id": "wamid." + uuid.uuid4().hex}]}


@app.post("/phone/send")
async def phone_send(request: Request):
    b = await request.json()
    if b.get("audio"):
        mid = uuid.uuid4().hex
        mime = b.get("mime_type") or "audio/ogg; codecs=opus"
        media[mid] = {"type": mime.split(";")[0], "bytes": base64.b64decode(b["audio"])}
        content = {"type": "audio", "audio": {"id": mid, "mime_type": mime, "voice": True}}
        mine = {"kind": "voice", "media_id": mid}
    else:
        content = {"type": "text", "text": {"body": b["text"]}}
        mine = {"kind": "mine", "text": b["text"]}
    payload = json.dumps({"object": "whatsapp_business_account", "entry": [{"id": "waba", "changes": [{
        "field": "messages", "value": {
            "metadata": {"phone_number_id": b["to"]},
            "contacts": [{"wa_id": b["from"], "profile": {"name": "Demo User"}}],
            "messages": [{"from": b["from"], "id": "wamid." + uuid.uuid4().hex,
                          "timestamp": str(int(time.time())), **content}]}}]}]}).encode()
    sig = "sha256=" + hmac.new(SECRET.encode(), payload, hashlib.sha256).hexdigest()
    chat.append({**mine, "number": b["to"], "at": time.time()})
    async with httpx.AsyncClient(timeout=60, trust_env=False) as c:
        r = await c.post(f"{BOW}/api/settings/integrations/whatsapp/webhook", content=payload,
                         headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"})
    return JSONResponse(r.json(), r.status_code)


@app.get("/phone/chat")
async def phone_chat():
    return chat


@app.get("/phone/media/{mid}")
async def phone_media(mid: str):
    return Response(media[mid]["bytes"], media_type=media[mid]["type"])


@app.post("/sim")
async def configure(request: Request):
    """{"reject_media": bool, "clear": bool}"""
    b = await request.json()
    if "reject_media" in b:
        state["reject_media"] = bool(b["reject_media"])
    if b.get("clear"):
        chat.clear()
    return state


@app.get("/", response_class=HTMLResponse)
async def page():
    rows = []
    for m in chat:
        if m["kind"] == "upload":
            continue
        if m["kind"] == "voice":
            body = f"🎤 <audio controls src='/phone/media/{m['media_id']}'></audio>"
        elif m["kind"] in ("document", "image"):
            body = f"<div class=file>📄 <b>{html.escape(m['filename'] or m['kind'])}</b><small>{m['size']:,} bytes</small></div>"
        else:
            body = html.escape(m["text"]).replace("\n", "<br>")
            body = re.sub(r"\*([^*<]+)\*", r"<b>\1</b>", body)
        rows.append(f"<section class='{'me' if m['kind'] in ('mine', 'voice') else 'bot'}' dir=auto>{body}</section>")
    return ("<meta charset=utf-8><style>body{background:#efeae2;font:15px system-ui;max-width:440px;margin:0 auto;"
            "padding:16px;display:flex;flex-direction:column}section{padding:8px 12px;border-radius:8px;margin:4px 0;"
            "max-width:85%;background:#fff;overflow-wrap:anywhere}.me{align-self:flex-end;background:#d9fdd3}"
            ".bot{align-self:flex-start}.file{background:#f5f6f6;padding:10px;border-radius:6px}"
            "small{display:block;color:#667}</style>" + "".join(rows))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("SIM_PORT", "9320")), log_level="warning")
