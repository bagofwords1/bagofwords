#!/usr/bin/env python3
"""Live check that a voice message on WhatsApp is transcribed and answered.

Real app, real webhook, real OpenAI (speech-to-text and the agent's model);
only Meta is a stand-in (whatsapp_simulator.py). The recordings are made with
OpenAI text-to-speech as OGG/Opus, the format WhatsApp voice messages use.
Setup and commands: docs/feedback-loops/whatsapp-voice-messages.md

    cd backend && OPENAI_API_KEY=sk-... uv run --no-sync python ../tools/agent/whatsapp_voice_loop.py

Exits non-zero when any scenario fails.
"""
from __future__ import annotations

import base64
import os
import re
import sys
import time

import httpx

BASE = os.environ.get("BOW_BASE_URL", "http://127.0.0.1:8000")
SIM = os.environ.get("SIM_URL", "http://127.0.0.1:9320")
EMAIL = os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com")
PASSWORD = os.environ.get("BOW_ADMIN_PASSWORD", "Password123!")
WAIT = float(os.environ.get("LOOP_WAIT", "180"))
PHONE, NUMBER = "15550002222", "100000009"
OGG = "audio/ogg; codecs=opus"

c = httpx.Client(timeout=120, trust_env=False)
token = c.post(f"{BASE}/api/auth/jwt/login", data={"username": EMAIL, "password": PASSWORD}).json()["access_token"]
H = {"Authorization": f"Bearer {token}"}
H["X-Organization-Id"] = c.get(f"{BASE}/api/organizations", headers=H).json()[0]["id"]


def record(text: str) -> bytes:
    """``text`` spoken aloud, as OGG/Opus."""
    r = httpx.post(
        "https://api.openai.com/v1/audio/speech", timeout=120,
        headers={"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]},
        json={"model": "gpt-4o-mini-tts", "voice": "alloy", "response_format": "opus", "input": text},
    )
    r.raise_for_status()
    return r.content


def received() -> list[dict]:
    return c.get(f"{SIM}/phone/chat").json()


def send(wait: float = WAIT, **message) -> list[dict]:
    """Send a message; what arrived once the chat has been quiet for a while."""
    start = len(received())
    c.post(f"{SIM}/phone/send", json={"to": NUMBER, "from": PHONE, **message}).raise_for_status()
    deadline, seen, quiet = time.time() + wait, 0, time.time()
    while time.time() < deadline:
        got = received()[start + 1:]
        if len(got) != seen:
            seen, quiet = len(got), time.time()
        if got and time.time() - quiet > 8:
            break
        time.sleep(0.5)
    return received()[start + 1:]


def speak(audio: bytes, mime_type: str = OGG, fresh: bool = True) -> list[dict]:
    if fresh:  # a conversation of its own
        send(wait=15, text="new")
    return send(audio=base64.b64encode(audio).decode(), mime_type=mime_type)


def transcription_models() -> list[dict]:
    models = c.get(f"{BASE}/api/llm/models", params={"kind": "all"}, headers=H).json()
    return [m for m in models if m.get("model_kind") == "transcription"]


def last_question() -> str:
    """The newest thing the person asked, as their report shows it."""
    reports = c.get(f"{BASE}/api/reports", params={"limit": 3}, headers=H).json()["reports"]
    for report in reports:
        done = c.get(f"{BASE}/api/reports/{report['id']}/completions", headers=H).json()["completions"]
        asked = [m for m in done if m.get("role") == "user"]
        if asked:
            return (asked[-1].get("prompt") or {}).get("content") or ""
    return ""


results: list[tuple[str, bool]] = []


def check(name: str, got: list[dict], ok: bool, note: str = "") -> None:
    seen = "; ".join(str(m.get("text") or m["kind"]).replace("\n", " ")[:160] for m in got) or "nothing"
    results.append((name, ok))
    print(("PASS " if ok else "FAIL ") + name + (f"\n       stored question: {note}" if note else "")
          + "\n       replies: " + seen, flush=True)


def texts(got):
    return [m.get("text") or "" for m in got if m["kind"] == "text"]


c.post(f"{SIM}/sim", json={"clear": True})
have = c.get(f"{BASE}/api/settings/integrations", headers=H).json()
if not any((p.get("platform_config") or {}).get("phone_number_id") == NUMBER for p in have):
    c.post(f"{BASE}/api/settings/integrations/whatsapp", headers=H, json={
        "access_token": "sim-token", "phone_number_id": NUMBER, "waba_id": "waba",
        "app_secret": "sim-secret", "verify_token": "v-" + NUMBER, "name": "Voice line",
    }).raise_for_status()
for m in send(wait=20, text="hello"):
    found = re.search(r"/verify/(\S+)", m.get("text") or "")
    if found:
        c.post(f"{BASE}/api/settings/integrations/verify/{found.group(1)}/complete", headers=H).raise_for_status()

stt = transcription_models()
check("the OpenAI provider brings a transcription model", [], bool(stt) and all(m["is_enabled"] for m in stt),
      ", ".join(m["model_id"] for m in stt))
pickers = c.get(f"{BASE}/api/llm/models", headers=H).json()
check("it is not offered where a chat model is picked", [],
      not {m["id"] for m in stt} & {m["id"] for m in pickers})

english = "How many customers do we have in total?"
got = speak(record(english))
asked = last_question()
check("an English voice message is answered", got,
      bool(texts(got)) and "customers" in asked.lower() and "can't read" not in " ".join(texts(got)), asked)

hebrew = "כמה לקוחות יש לנו בסך הכול?"
got = speak(record(hebrew))
asked = last_question()
check("a Hebrew voice message is answered in Hebrew", got,
      "לקוחות" in asked and any(re.search(r"[\u0590-\u05ff]", t) for t in texts(got)), asked)

got = speak(os.urandom(4000))
check("a recording that cannot be understood is reported to the person", got,
      len(got) == 1 and "voice message" in texts(got)[0])

for m in stt:
    c.post(f"{BASE}/api/llm/models/{m['id']}/toggle", params={"enabled": False}, headers=H).raise_for_status()
got = speak(record(english), fresh=False)
check("with the transcription model off, voice is answered as unreadable", got,
      len(got) == 1 and "can't read" in texts(got)[0])
for m in stt:
    c.post(f"{BASE}/api/llm/models/{m['id']}/toggle", params={"enabled": True}, headers=H).raise_for_status()

sys.exit(0 if all(ok for _, ok in results) else 1)
