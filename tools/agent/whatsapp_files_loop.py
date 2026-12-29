#!/usr/bin/env python3
"""End-to-end check that files the agent makes reach the person on WhatsApp.

Real app, real webhook, real sandbox run; only Meta (whatsapp_simulator.py) and
the model (stub_llm_whatsapp_files.py) are stand-ins. Setup and commands:
docs/feedback-loops/whatsapp-file-delivery.md

    cd backend && uv run --no-sync python ../tools/agent/whatsapp_files_loop.py

Exits non-zero when any scenario fails.
"""
from __future__ import annotations

import io
import os
import re
import sys
import time
import zipfile

import httpx

BASE = os.environ.get("BOW_BASE_URL", "http://127.0.0.1:8000")
SIM = os.environ.get("SIM_URL", "http://127.0.0.1:9320")
EMAIL = os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com")
PASSWORD = os.environ.get("BOW_ADMIN_PASSWORD", "Password123!")
WAIT = float(os.environ.get("LOOP_WAIT", "40"))
PHONE, FIRST, SECOND = "15550001111", "100000001", "100000002"

c = httpx.Client(timeout=60, trust_env=False)
token = c.post(f"{BASE}/api/auth/jwt/login", data={"username": EMAIL, "password": PASSWORD}).json()["access_token"]
H = {"Authorization": f"Bearer {token}"}
H["X-Organization-Id"] = c.get(f"{BASE}/api/organizations", headers=H).json()[0]["id"]


def connect(number: str) -> None:
    have = c.get(f"{BASE}/api/settings/integrations", headers=H).json()
    if any((p.get("platform_config") or {}).get("phone_number_id") == number for p in have):
        return
    c.post(f"{BASE}/api/settings/integrations/whatsapp", headers=H, json={
        "access_token": "sim-token", "phone_number_id": number, "waba_id": "waba",
        "app_secret": "sim-secret", "verify_token": "v-" + number, "name": "Line " + number[-1],
    }).raise_for_status()


def received() -> list[dict]:
    return c.get(f"{SIM}/phone/chat").json()


def say(number: str, text: str) -> list[dict]:
    """Send a message; what arrived once the chat has been quiet for a while."""
    start = len(received())
    c.post(f"{SIM}/phone/send", json={"to": number, "from": PHONE, "text": text}).raise_for_status()
    deadline, seen, quiet = time.time() + WAIT, 0, time.time()
    while time.time() < deadline:
        got = received()[start + 1:]
        if len(got) != seen:
            seen, quiet = len(got), time.time()
        if got and time.time() - quiet > 5:
            break
        time.sleep(0.5)
    return received()[start + 1:]


def ask(number: str, text: str) -> list[dict]:
    """The request in a conversation of its own."""
    c.post(f"{SIM}/phone/send", json={"to": number, "from": PHONE, "text": "new"}).raise_for_status()
    return say(number, text)


def link_phone(number: str) -> None:
    """The first message from an unknown phone is answered with a verify link."""
    for m in say(number, "hello"):
        found = re.search(r"/verify/(\S+)", m.get("text") or "")
        if found:
            c.post(f"{BASE}/api/settings/integrations/verify/{found.group(1)}/complete", headers=H).raise_for_status()


results: list[tuple[str, bool, str]] = []


def check(name: str, got: list[dict], ok: bool) -> None:
    seen = "; ".join(
        f"{m['kind']} via {m['number'][-1]}: " + str(m.get("filename") or m.get("text") or f"{m.get('type')} refused={m.get('refused')}").replace("\n", " ")
        for m in got) or "nothing"
    results.append((name, ok, seen))
    print(("PASS " if ok else "FAIL ") + name + "\n       " + seen, flush=True)


def files(got):
    return [m for m in got if m["kind"] == "document"]


def one_file(got, ext, number) -> bool:
    f = files(got)
    if len(f) != 1 or not f[0]["filename"].endswith(ext) or f[0]["number"] != number:
        return False
    data = c.get(f"{SIM}/phone/media/{f[0]['media_id']}").content
    return bool(data) if ext == ".csv" else zipfile.is_zipfile(io.BytesIO(data))


# Every conversation gets a sandbox of its own; the fake compute starts with 2 slots.
for compute in c.get(f"{BASE}/api/sandbox/computes", headers=H).json():
    c.put(f"{BASE}/api/sandbox/computes/{compute['id']}", headers=H, json={"capacity": 20}).raise_for_status()
c.post(f"{SIM}/sim", json={"clear": True, "reject_media": False})
connect(FIRST)
link_phone(FIRST)
for kind, ext in (("Excel", ".xlsx"), ("Word", ".docx"), ("CSV", ".csv")):
    got = ask(FIRST, f"make me a {kind} file with the top shops")
    check(f"{kind} file made in the sandbox arrives", got, one_file(got, ext, FIRST))

c.post(f"{SIM}/sim", json={"reject_media": True})
got = ask(FIRST, "make me an Excel file with the top shops")
hebrew = ask(FIRST, "תכין לי קובץ אקסל")
c.post(f"{SIM}/sim", json={"reject_media": False})
check("the notice is in the language of the question", hebrew,
      any("בדוח" in (m.get("text") or "") for m in hebrew))
check("a refused upload is answered with a link", got,
      not files(got) and any("top_shops.xlsx" in (m.get("text") or "") and "/sessions/" in m["text"] for m in got))

connect(SECOND)
for n in (FIRST, SECOND):
    if n == SECOND:
        link_phone(n)
    got = ask(n, "make me an Excel file with the top shops")
    check(f"with two numbers connected, number {n[-1]} sends its own file", got,
          one_file(got, ".xlsx", n) and {m["number"] for m in got} == {n})

sys.exit(0 if all(ok for _, ok, _ in results) else 1)
