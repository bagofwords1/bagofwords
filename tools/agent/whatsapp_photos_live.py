#!/usr/bin/env python3
"""Live check of photos on WhatsApp: a fake Meta plus a driver.

    # 1. fake Graph API (send, reactions, media lookup + download) on :9777;
    #    http://localhost:9777/ shows the chat as the person would see it
    cd backend && uv run python ../tools/agent/whatsapp_photos_live.py serve

    # 2. the backend must talk to it
    WHATSAPP_GRAPH_BASE_URL=http://127.0.0.1:9777/v20.0 tools/agent/boot_stack.sh

    # 3. after seed_org.py + setup_haiku_llm.py: connect the number, link the
    #    admin's phone, then send scenarios with signed webhooks
    uv run python ../tools/agent/whatsapp_photos_live.py setup
    uv run python ../tools/agent/whatsapp_photos_live.py send album|nocaption|voice|expired|text

All data is made up. BOW_BASE_URL / BOW_ADMIN_EMAIL / BOW_ADMIN_PASSWORD
override the defaults of the other agent scripts.
"""
import asyncio
import hashlib
import hmac
import html
import io
import json
import os
import sys
import time
import uuid

import httpx

META = "http://127.0.0.1:9777"
BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
EMAIL = os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com")
PASSWORD = os.environ.get("BOW_ADMIN_PASSWORD", "Password123!")
PNID, WA_ID, SECRET, TOKEN = "PNID_DEMO", "15550001111", "demo-secret", "demo-token"


def chart(title, labels, values, color) -> bytes:
    from PIL import Image, ImageDraw, ImageFont
    font = lambda size: ImageFont.load_default(size)  # noqa: E731
    img = Image.new("RGB", (900, 600), "white")
    d = ImageDraw.Draw(img)
    d.text((40, 24), title, fill="#111", font=font(36))
    top = max(values)
    width = 760 // len(values)
    for i, (label, v) in enumerate(zip(labels, values)):
        x, h = 70 + i * width, int(380 * v / top)
        d.rectangle([x, 520 - h, x + width - 40, 520], fill=color)
        d.text((x + 10, 480 - h), f"{v}k", fill="#111", font=font(28))
        d.text((x + 10, 535), label, fill="#111", font=font(28))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return out.getvalue()


def serve():
    import uvicorn
    from fastapi import FastAPI, Request, Response

    app, media, log = FastAPI(), {}, []

    def authorized(request):
        return request.headers.get("authorization") == f"Bearer {TOKEN}"

    @app.post("/_media")
    async def put_media(request: Request):
        media_id = uuid.uuid4().hex
        media[media_id] = await request.body()
        return {"id": media_id}

    @app.post("/_inbound")
    async def inbound(request: Request):
        log.append({"in": True, "at": time.time(), **(await request.json())})

    @app.get("/_log")
    async def get_log():
        return log

    @app.delete("/_log")
    async def clear_log():
        log.clear()

    @app.get("/v20.0/{thing}")
    async def lookup(thing: str, request: Request):
        if not authorized(request):
            return Response(status_code=401)
        if thing == PNID:
            return {"id": PNID, "display_phone_number": "+1 555 000 2222", "verified_name": "Demo"}
        if thing not in media:
            return Response(status_code=404)
        return {"id": thing, "url": f"{META}/cdn/{thing}", "mime_type": "image/jpeg"}

    @app.get("/cdn/{media_id}")
    async def download(media_id: str, request: Request, view: int = 0):
        if not view and not authorized(request):
            return Response(status_code=401)
        if not view:
            log.append({"download": media_id, "at": time.time()})
        return Response(media[media_id], media_type="image/jpeg")

    @app.post("/v20.0/{pnid}/messages")
    async def messages(pnid: str, request: Request):
        log.append({"at": time.time(), **(await request.json())})
        return {"messages": [{"id": "wamid.out." + uuid.uuid4().hex}]}

    @app.post("/v20.0/{pnid}/media")
    async def upload(pnid: str, request: Request):
        form = await request.form()
        media_id = uuid.uuid4().hex
        media[media_id] = await form["file"].read()
        return {"id": media_id}

    @app.get("/")
    async def page():
        reactions, out = {}, []
        for m in log:
            if m.get("type") == "reaction":
                reactions[m["reaction"]["message_id"]] = m["reaction"]["emoji"]
        for m in log:
            text = photo = ""
            if m.get("type") in ("text", "image"):
                body = m[m["type"]]
                text = body.get("body") or body.get("caption") or ""
                if m["type"] == "image":
                    seen = body["id"] in media
                    photo = (f'<img src="/cdn/{body["id"]}?view=1">' if seen
                             else '<div class="gone">photo no longer available</div>')
            elif m.get("in"):
                text = "🎤 voice message"
            else:
                continue
            emoji = reactions.get(m.get("id"), "")
            out.append(f'<div class="m {"in" if m.get("in") else "out"}">{photo}'
                       f'<div>{html.escape(text)}</div>{f"<b>{emoji}</b>" if emoji else ""}</div>')
        return Response(f"""<!doctype html><meta charset=utf-8><style>
          body{{margin:0;background:#efeae2;font:15px/1.4 system-ui,sans-serif;width:460px;padding:12px;box-sizing:border-box}}
          h1{{font-size:13px;font-weight:500;color:#54656f;text-align:center}}
          .m{{max-width:80%;width:fit-content;background:#fff;border-radius:8px;padding:8px 10px;margin:8px 0;
              white-space:pre-wrap;position:relative;overflow-wrap:anywhere}}
          .in{{background:#d9fdd3;margin-left:auto}} img{{width:240px;display:block;border-radius:6px}}
          .gone{{color:#888;border:1px dashed #aaa;padding:24px}}
          b{{position:absolute;right:8px;bottom:-12px;background:#fff;border-radius:10px;padding:0 5px;font-size:13px}}
          </style><h1>Fake WhatsApp (tools/agent/whatsapp_photos_live.py)</h1>{"".join(out)}""",
                        media_type="text/html")

    uvicorn.run(app, port=9777, log_level="warning")


def setup():
    c = httpx.Client(base_url=BASE, timeout=60)
    login = c.post("/api/auth/jwt/login", data={"username": EMAIL, "password": PASSWORD}).json()
    c.headers["Authorization"] = f"Bearer {login['access_token']}"
    me = c.get("/api/users/whoami").json()
    c.headers["X-Organization-Id"] = me["organizations"][0]["id"]
    r = c.post("/api/settings/integrations/whatsapp", json={
        "access_token": TOKEN, "phone_number_id": PNID, "waba_id": "waba-demo",
        "app_secret": SECRET, "verify_token": "verify-demo", "name": "Demo",
    })
    print("connect number:", r.status_code)
    # The first message returns a verification link; opening it links the phone.
    send("text")
    link = next(m["text"]["body"] for m in reversed(httpx.get(f"{META}/_log").json())
                if not m.get("in") and m.get("type") == "text")
    token = link.rsplit("/", 1)[-1].strip()
    r = c.post(f"/api/settings/integrations/verify/{token}/complete")
    print("link phone:", r.status_code, r.text[:200])
    httpx.delete(f"{META}/_log")


async def deliver(messages):
    """Each message as its own signed webhook, all in flight at once."""
    async with httpx.AsyncClient(timeout=60) as c:
        async def one(kind, body):
            message = {"from": WA_ID, "id": "wamid." + uuid.uuid4().hex,
                       "timestamp": str(int(time.time())), "type": kind, kind: body}
            await c.post(f"{META}/_inbound", json=message)
            raw = json.dumps({"object": "whatsapp_business_account", "entry": [{"id": "waba-demo", "changes": [{
                "field": "messages", "value": {
                    "metadata": {"phone_number_id": PNID},
                    "contacts": [{"wa_id": WA_ID, "profile": {"name": "Dana Demo"}}],
                    "messages": [message]}}]}]}).encode()
            sig = "sha256=" + hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
            started = time.time()
            r = await c.post(f"{BASE}/api/settings/integrations/whatsapp/webhook", content=raw,
                             headers={"content-type": "application/json", "x-hub-signature-256": sig})
            print(f"{kind}: {r.status_code} in {time.time() - started:.2f}s {r.text[:120]}")
        await asyncio.gather(*(one(k, b) for k, b in messages))


def upload(content):
    return httpx.post(f"{META}/_media", content=content).json()["id"]


def send(scenario):
    months = ["Jan", "Feb", "Mar", "Apr"]
    if scenario == "album":
        charts = [("North region revenue", [42, 45, 51, 58], "#2b7a78"),
                  ("South region revenue", [61, 55, 47, 38], "#c8553d"),
                  ("West region revenue", [30, 31, 30, 32], "#588157")]
        out = [("image", {"id": upload(chart(t, months, v, c)), "mime_type": "image/jpeg"}) for t, v, c in charts]
        out[0][1]["caption"] = "Which region is in trouble, and by how much did it fall from Jan to Apr?"
    elif scenario == "nocaption":
        out = [("image", {"id": upload(chart("Support tickets", months, [12, 19, 27, 40], "#6d597a")),
                          "mime_type": "image/jpeg"})]
    elif scenario == "voice":
        out = [("audio", {"id": "voice-1", "mime_type": "audio/ogg; codecs=opus", "voice": True})]
    elif scenario == "expired":
        out = [("image", {"id": "expired", "mime_type": "image/jpeg"})]
    else:
        out = [("text", {"body": "hello"})]
    asyncio.run(deliver(out))


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "serve":
        serve()
    elif command == "setup":
        setup()
    elif command == "send":
        send(sys.argv[2])
    else:
        sys.exit(__doc__)
