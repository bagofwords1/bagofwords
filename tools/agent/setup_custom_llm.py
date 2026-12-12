#!/usr/bin/env python3
"""Configure an OpenAI-compatible endpoint (vLLM, Baseten, Ollama, a gateway)
as the default LLM of a running BOW org, via the API.

Reads the key from CUSTOM_LLM_API_KEY and never prints it. Reuses the provider
of the same name if present, then makes the model the default + small default.

    cd backend && CUSTOM_LLM_BASE_URL=https://host/v1 CUSTOM_LLM_API_KEY=... \
        CUSTOM_LLM_MODEL_ID=google/gemma-4-31B-it uv run python ../tools/agent/setup_custom_llm.py

Env: CUSTOM_LLM_BASE_URL, CUSTOM_LLM_API_KEY (may be empty for a local server),
CUSTOM_LLM_MODEL_ID, CUSTOM_LLM_MODEL_NAME, CUSTOM_LLM_PROVIDER_NAME,
CUSTOM_LLM_CONTEXT_TOKENS, CUSTOM_LLM_MAX_OUTPUT_TOKENS, BOW_BASE_URL,
BOW_ADMIN_EMAIL, BOW_ADMIN_PASSWORD.
"""
import os
import sys

import httpx

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
EMAIL = os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com")
PASSWORD = os.environ.get("BOW_ADMIN_PASSWORD", "Password123!")
URL = os.environ.get("CUSTOM_LLM_BASE_URL")
KEY = os.environ.get("CUSTOM_LLM_API_KEY", "")
MODEL_ID = os.environ.get("CUSTOM_LLM_MODEL_ID")
MODEL_NAME = os.environ.get("CUSTOM_LLM_MODEL_NAME") or MODEL_ID
PROVIDER = os.environ.get("CUSTOM_LLM_PROVIDER_NAME", "Custom endpoint")
CONTEXT = int(os.environ.get("CUSTOM_LLM_CONTEXT_TOKENS", "128000"))
MAX_OUT = int(os.environ.get("CUSTOM_LLM_MAX_OUTPUT_TOKENS", "8192"))

if not URL or not MODEL_ID:
    sys.exit("CUSTOM_LLM_BASE_URL and CUSTOM_LLM_MODEL_ID are required.")

c = httpx.Client(base_url=BASE, timeout=300)
tok = c.post("/api/auth/jwt/login", data={"username": EMAIL, "password": PASSWORD}).json()["access_token"]
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}

body = {"name": PROVIDER, "provider_type": "custom", "credentials": {"api_key": KEY, "base_url": URL},
        "additional_config": {"base_url": URL}}


def shown(response) -> str:
    """A response's text, safe to print: validation errors echo the input."""
    text = response.text[:400]
    return text.replace(KEY, "<key>") if KEY else text


prov = next((p for p in c.get("/api/llm/providers", headers=H).json()
             if p.get("provider_type") == "custom" and p.get("name") == PROVIDER), None)
if prov:
    pid = prov["id"]
    r = c.put(f"/api/llm/providers/{pid}", json={**body, "is_enabled": True}, headers=H)
    print("reusing provider", pid, r.status_code)
else:
    r = c.post("/api/llm/providers", json=body, headers=H)
    if r.status_code not in (200, 201):
        sys.exit(f"create provider failed: {r.status_code} {shown(r)}")
    pid = r.json()["id"]
    print("created provider", pid)

existing = next((m for m in c.get("/api/llm/models", headers=H).json()
                 if m.get("model_id") == MODEL_ID and str((m.get("provider") or {}).get("id") or m.get("provider_id")) == str(pid)), None)
if existing:
    r = c.patch(f"/api/llm/models/{existing['id']}",
                json={"is_default": True, "is_small_default": True, "is_enabled": True}, headers=H)
    print("reused + defaulted model", existing["id"], r.status_code)
else:
    r = c.post("/api/llm/models", json={
        "provider_id": pid, "name": MODEL_NAME, "model_id": MODEL_ID,
        "is_default": True, "is_small_default": True,
        "context_window_tokens": CONTEXT, "max_output_tokens": MAX_OUT}, headers=H)
    if r.status_code not in (200, 201):
        sys.exit(f"create model failed: {r.status_code} {shown(r)}")
    print("created default model", r.json().get("id"))

print("CUSTOM LLM CONFIGURED:", MODEL_ID)
