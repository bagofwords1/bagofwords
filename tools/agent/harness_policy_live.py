#!/usr/bin/env python3
"""Check who may change what in a harness, against a running sandbox.

    cd backend && uv run python ../tools/agent/harness_policy_live.py

Needs: the admin, a plain member (member@example.com) and a user who may only
create harnesses (builder@example.com; this script gives them a role with
`create_harnesses`). Create the two users with
`tools/agent/seed_org.py --invite member@example.com --invite builder@example.com`.

Checks, each through the real API:
  - a builder may tighten safety and limits, not loosen them; an admin may
  - a setting the admin locked cannot be changed in any harness
  - only a harness manager offers a harness to everyone
  - sharing with a role reaches the role's members
  - strictest wins: an agent's harness limit holds under another harness
    (needs a working model: one real prompt is sent)

Prints one line per check, exits 1 if any fails, and puts everything back.
"""
import argparse
import sys

import httpx

p = argparse.ArgumentParser()
p.add_argument("--base-url", default="http://localhost:8000")
p.add_argument("--password", default="Password123!")
p.add_argument("--agent", default="Sales", help="an agent the admin manages, for the strictest-wins check")
a = p.parse_args()

c = httpx.Client(base_url=a.base_url, timeout=600, trust_env=False)
failures = []


def login(email: str) -> dict:
    tok = c.post("/api/auth/jwt/login", data={"username": email, "password": a.password}).json()["access_token"]
    org = c.get("/api/organizations", headers={"Authorization": f"Bearer {tok}"}).json()[0]["id"]
    return {"Authorization": f"Bearer {tok}", "X-Organization-Id": org}


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  ' + detail if detail else ''}")
    if not ok:
        failures.append(name)


def code(r) -> str:
    try:
        return f"{r.status_code} {r.json().get('error_code', '')}".strip()
    except Exception:
        return str(r.status_code)


admin, member, builder = login("admin@example.com"), login("member@example.com"), login("builder@example.com")
org = admin["X-Organization-Id"]
made = []


def create(who, **body):
    body.setdefault("name", f"policy-{len(made)}-{abs(hash(str(body))) % 9999}")
    r = c.post("/api/harnesses", headers=who, json=body)
    if r.status_code == 200:
        made.append(r.json()["id"])
    return r


def pickable(who, agent_ids=()):
    q = "&".join(f"data_source_ids={i}" for i in agent_ids)
    return {o["id"] for o in c.get(f"/api/harnesses/available{'?' + q if q else ''}", headers=who).json()["items"]}


# the builder's role
roles = {r["name"]: r["id"] for r in c.get(f"/api/organizations/{org}/roles", headers=admin).json()}
if "Harness builder" not in roles:
    r = c.post(f"/api/organizations/{org}/roles", headers=admin,
               json={"name": "Harness builder", "permissions": ["create_harnesses"]})
    r.raise_for_status()
    roles["Harness builder"] = r.json()["id"]
me = c.get("/api/users/whoami", headers=builder).json()
c.post(f"/api/organizations/{org}/role-assignments", headers=admin,
       json={"role_id": roles["Harness builder"], "principal_type": "user", "principal_id": me["id"]})
builder = login("builder@example.com")

try:
    c.put("/api/harnesses/default", headers=admin, json={"locked": []}).raise_for_status()

    # tighten-only
    r = create(builder, config={"limit_row_count": 200, "prompt_rate_limit_per_minute": 5})
    check("builder tightens the row limit and adds a rate limit", r.status_code == 200, code(r))
    r = create(builder, config={"enable_web_fetch": True})
    check("builder cannot turn web fetch on", code(r) == "422 harness.setting_looser", code(r))
    r = create(admin, config={"enable_web_fetch": True})
    check("an organization admin can", r.status_code == 200, code(r))

    # locks
    r = c.put("/api/harnesses/default", headers=builder, json={"locked": ["agent_max_steps"]})
    check("builder cannot lock settings", r.status_code == 403, code(r))
    r = c.put("/api/harnesses/default", headers=admin, json={"locked": ["agent_max_steps"]})
    check("admin locks max agent steps", r.status_code == 200 and r.json()["locked"] == ["agent_max_steps"], code(r))
    for who, label in ((builder, "builder"), (admin, "admin")):
        r = create(who, config={"agent_max_steps": 9})
        check(f"{label} cannot set a locked setting", code(r) == "422 harness.setting_locked", code(r))
    c.put("/api/harnesses/default", headers=admin, json={"locked": []})
    r = create(builder, config={"agent_max_steps": 9})
    check("unlocked again, the builder can", r.status_code == 200, code(r))

    # public
    mine = create(builder).json()
    r = c.put(f"/api/harnesses/{mine['id']}", headers=builder, json={"is_public": True})
    check("builder cannot offer a harness to everyone", code(r) == "403 harness.publish_forbidden", code(r))
    check("so the member is not offered it", mine["id"] not in pickable(member))
    r = c.put(f"/api/harnesses/{mine['id']}", headers=admin, json={"is_public": True})
    check("a harness manager can; the member is offered it", r.status_code == 200 and mine["id"] in pickable(member), code(r))

    # roles
    private = create(admin).json()
    member_role = roles.get("member")
    r = c.put(f"/api/harnesses/{private['id']}/access", headers=admin,
              json={"grants": [{"principal_type": "role", "principal_id": member_role, "permission": "use"}]})
    check("shared with the member role, members are offered it",
          r.status_code == 200 and private["id"] in pickable(member), code(r))
    flags = {o["id"]: o["can_manage"] for o in c.get("/api/harnesses/available", headers=member).json()["items"]}
    check("use is not manage: the member gets no edit button", flags.get(private["id"]) is False)

    # strictest wins, on a real run
    agents = {d["name"]: d["id"] for d in c.get("/api/data_sources", headers=admin).json()}
    if a.agent in agents:
        agent_id = agents[a.agent]
        guard = create(admin, name="policy-agent-guard", data_source_ids=[agent_id],
                       config={"prompt_rate_limit_per_minute": 1}).json()
        loose = create(admin, name="policy-loose-pick", config={"prompt_rate_limit_per_minute": 0}).json()
        rep = c.post("/api/reports", headers=admin, json={"title": "policy-strictest-wins", "files": [],
                                                           "data_sources": [agent_id], "harness_id": loose["id"]})
        rep.raise_for_status()
        ask = lambda: c.post(f"/api/reports/{rep.json()['id']}/completions", headers=admin, params={"background": False},
                             json={"prompt": {"content": "How many invoices are there?", "widget_id": None,
                                              "step_id": None, "mentions": [{}]}})
        first, second = ask(), ask()
        check("strictest wins: the picked harness lifts the limit, the agent's harness still holds it",
              first.status_code == 200 and second.status_code == 429, f"first {first.status_code}, second {second.status_code}")
    else:
        print(f"SKIP  strictest wins: no agent named {a.agent!r}")
finally:
    c.put("/api/harnesses/default", headers=admin, json={"locked": []})
    for hid in made:
        c.delete(f"/api/harnesses/{hid}", headers=admin)

print(f"\n{len(failures)} failed" if failures else "\nall checks passed")
sys.exit(1 if failures else 0)
