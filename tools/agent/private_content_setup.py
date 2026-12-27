#!/usr/bin/env python3
"""Set up the "private connections in Monitoring" scenario on a running stack.

Through the real HTTP API, as the admin that tools/agent/seed_org.py created:

* a custom role "Workspace settings" (``manage_settings`` only) for sam: the
  org-wide console without being a full admin;
* "Personal mail": an Exchange connection every person signs in to themselves
  (it must come out at monitoring level ``metadata``), and the agent "My mail";
* "Team mailbox": the same server behind one service account (``full``), and
  the agent "Support inbox";
* mia and dana get ``manage`` on both agents (an agent manager's scoped console;
  dana so that she can open her own runs there).

Expects tools/agent/mock_exchange_server.py on https://localhost:8443 and the
members dana, mia and sam (seed_org.py --invite ...). See
the "Feedback loops" folder in Linear (private connectors in Monitoring).

    cd backend && uv run python ../tools/agent/private_content_setup.py

Prints the ids as JSON. Safe to run twice.
"""
import json
import os
import sys

import httpx

BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
ADMIN = os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com")
PASSWORD = os.environ.get("BOW_ADMIN_PASSWORD", "Password123!")
EWS = os.environ.get("EWS_URL", "https://localhost:8443/EWS/Exchange.asmx")
# Lab identity of the mock server (tools/agent/mock_exchange_server.py USERS).
SERVICE_USER = os.environ.get("EWS_SERVICE_USER", "CORP\\svc-mail")
SERVICE_PASSWORD = os.environ.get("EWS_SERVICE_PASSWORD", "Lab-Svc-1!")

c = httpx.Client(base_url=BASE, timeout=120)


def login(email):
    r = c.post("/api/auth/jwt/login", data={"username": email, "password": PASSWORD})
    if r.status_code != 200:
        sys.exit(f"login {email} failed: {r.status_code} {r.text}")
    return r.json()["access_token"]


token = login(ADMIN)
org = c.get("/api/organizations", headers={"Authorization": f"Bearer {token}"}).json()[0]["id"]
H = {"Authorization": f"Bearer {token}", "X-Organization-Id": org}


def ok(r, what):
    if r.status_code not in (200, 201):
        sys.exit(f"{what} failed: {r.status_code} {r.text[:400]}")
    return r.json()


members = {m.get("email") or (m.get("user") or {}).get("email"): m
           for m in ok(c.get(f"/api/organizations/{org}/members", headers=H), "list members")}


def user_id(email):
    m = members.get(email)
    if not m:
        sys.exit(f"{email} is not a member; run seed_org.py --invite {email} first")
    return m.get("user_id") or (m.get("user") or {}).get("id")


# --- custom role: manage_settings only ---------------------------------------
roles = ok(c.get(f"/api/organizations/{org}/roles", headers=H), "list roles")
role = next((r for r in roles if r["name"] == "Workspace settings"), None)
if role is None:
    role = ok(c.post(f"/api/organizations/{org}/roles", headers=H, json={
        "name": "Workspace settings", "permissions": ["manage_settings"],
        "description": "Org-wide settings and monitoring; not a full admin.",
    }), "create role")
r = c.post(f"/api/organizations/{org}/role-assignments", headers=H, json={
    "role_id": role["id"], "principal_type": "user", "principal_id": user_id("sam@example.com")})
if r.status_code not in (200, 201, 409):
    sys.exit(f"assign role failed: {r.status_code} {r.text[:300]}")

# --- connections ---------------------------------------------------------------
existing = {x["name"]: x for x in ok(c.get("/api/connections", headers=H), "list connections")}


def connection(name, auth_policy, credentials, config):
    if name in existing:
        return existing[name]
    return ok(c.post("/api/connections", headers=H, json={
        "name": name, "type": "exchange_onprem", "config": config,
        "credentials": credentials, "auth_policy": auth_policy,
    }), f"create connection {name}")


personal = connection("Personal mail", "user_required", {}, {"ews_url": EWS})
team = connection("Team mailbox", "system_only", {"username": SERVICE_USER, "password": SERVICE_PASSWORD},
                  {"ews_url": EWS, "shared_mailboxes": "support@corp.example", "include_own_mailbox": False})

# --- agents ---------------------------------------------------------------------
agents = {a["name"]: a for a in ok(c.get("/api/data_sources", headers=H), "list agents")}


def agent(name, connection_id):
    a = agents.get(name)
    if a is None:
        a = ok(c.post("/api/data_sources", headers=H, json={
            "name": name, "connection_ids": [connection_id], "is_public": True,
            "generate_summary": False, "generate_conversation_starters": False, "generate_ai_rules": False,
        }), f"create agent {name}")
    ok(c.put(f"/api/data_sources/{a['id']}", headers=H, json={"is_public": True}), f"publish agent {name}")
    # mia manages the agents; dana too, so she can open her own runs in Monitoring.
    for email in ("mia@example.com", "dana@example.com"):
        g = c.post(f"/api/organizations/{org}/resource-grants", headers=H, json={
            "resource_type": "data_source", "resource_id": a["id"], "principal_type": "user",
            "principal_id": user_id(email), "permissions": ["manage"]})
        if g.status_code not in (200, 201, 409):
            sys.exit(f"grant on {name} failed: {g.status_code} {g.text[:300]}")
    return a


my_mail = agent("My mail", personal["id"])
support = agent("Support inbox", team["id"])

levels = {x["name"]: x["monitoring_level"] for x in ok(c.get("/api/connections", headers=H), "list connections")
          if x["name"] in ("Personal mail", "Team mailbox")}
print(json.dumps({
    "organization_id": org,
    "role": {"id": role["id"], "name": role["name"], "permissions": role.get("permissions")},
    "connections": {"personal": personal["id"], "team": team["id"]},
    "monitoring_levels": levels,
    "agents": {"my_mail": my_mail["id"], "support": support["id"]},
}, indent=1))
if levels != {"Personal mail": "metadata", "Team mailbox": "full"}:
    sys.exit(f"unexpected monitoring levels: {levels}")
