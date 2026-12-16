#!/usr/bin/env python3
"""Turn on agent sandboxes in a running BOW org on the FAKE compute, for local
end-to-end checks of what the agent does with sandbox output (e.g. citing the
files a run saved, docs/feedback-loops/file-citations.md).

The fake compute runs code as the BoW server's own user with NO isolation
(app/services/sandbox/drivers/fake.py). The backend must be started with
BOW_AGENT_SANDBOXES_FAKE_DRIVER=1. Never on a shared machine.

    cd backend && uv run python ../tools/agent/sandbox_fake_setup.py

Env: BOW_BASE_URL (default http://localhost:8000), BOW_ADMIN_EMAIL,
BOW_ADMIN_PASSWORD. Idempotent: reuses a compute/environment of the same name.
"""
import os
import sys

import httpx

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
EMAIL = os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com")
PASSWORD = os.environ.get("BOW_ADMIN_PASSWORD", "Password123!")
NAME = "local-fake"

c = httpx.Client(base_url=BASE, timeout=120)
tok = c.post("/api/auth/jwt/login", data={"username": EMAIL, "password": PASSWORD}).json()["access_token"]
me = c.get("/api/users/whoami", headers={"Authorization": f"Bearer {tok}"}).json()
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}


def call(method, path, **kw):
    r = c.request(method, path, headers=H, **kw)
    if r.status_code >= 400:
        sys.exit(f"{method} {path} -> {r.status_code} {r.text}")
    return r.json() if r.content else None


compute = next((x for x in call("GET", "/api/sandbox/computes") if x.get("name") == NAME), None)
if not compute:
    compute = call("POST", "/api/sandbox/computes", json={
        "name": NAME, "type": "fake", "capacity": 2, "labels": [NAME], "config": {}, "credentials": {},
    })
booted = call("POST", f"/api/sandbox/computes/{compute['id']}/bootstrap", json={"wait": True, "take_over": True})
print("bootstrap:", booted.get("bootstrap_status"))
call("PUT", f"/api/sandbox/computes/{compute['id']}", json={"enabled": True})

env = next((x for x in call("GET", "/api/sandbox/environments") if x.get("name") == "Local python"), None)
if not env:
    env = call("POST", "/api/sandbox/environments", json={
        "name": "Local python", "image": "python:3.12-slim", "network_policy": "none",
        "memory_mb": 1024, "disk_mb": 1024, "compute_labels": [NAME],
    })
call("PUT", f"/api/sandbox/environments/{env['id']}/access",
     json={"grants": [{"principal_type": "user", "principal_id": me["id"]}]})
settings = call("PUT", "/api/sandbox/settings", json={
    "enabled": True, "default_environment_id": env["id"], "max_running_per_user": 10,
})
print("sandboxes enabled:", settings.get("enabled"), "computes ready:", settings.get("computes_ready"))
