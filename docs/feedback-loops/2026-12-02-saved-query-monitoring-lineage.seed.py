#!/usr/bin/env python3
"""Seed a running stack with the nested-folder org used by the saved-query /
monitoring-lineage feedback loop (synthetic names only).

Run from backend/ after tools/agent/boot_stack.sh and
`uv run python ../tools/agent/seed_org.py --invite lead@example.com ...`:

    TEST_DATABASE_URL=sqlite:///db/agent.db \
      uv run python ../docs/feedback-loops/2026-12-02-saved-query-monitoring-lineage.seed.py

Everything goes through the HTTP API except the agent-run history (the
monitoring rows a BOW query reads), which only a live agent turn produces;
it is seeded with the test suite's own seed_agent_executions helper.
Prints a JSON summary for the Playwright verifier.
"""
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parents[2] / "backend"
sys.path.insert(0, str(BACKEND))
BASE = os.environ.get("BOW_BASE_URL", "http://localhost:8000")
PASSWORD = os.environ.get("BOW_PASSWORD", "Password123!")
PEOPLE = ("lead", "team_manager", "analyst", "alpha_analyst", "squad_analyst", "outsider")
CHINOOK = str(BACKEND / "demo-datasources" / "chinook.sqlite")

BOW_CODE = '''def generate_df(ds_clients, excel_files):
    return ds_clients["bow"].execute_query({"dataset": "runs", "group_by": ["status"],
                                            "metrics": [{"op": "count", "name": "runs"}]})
'''


def agent_code(key):
    return f'''def generate_df(ds_clients, excel_files):
    return ds_clients["{key}"].execute_query("select count(*) as albums from Album")
'''


# The run-history fixtures write to the stack's database directly; every
# model must be mapped first (importing the app does that).
os.environ.setdefault("TEST_DATABASE_URL", "sqlite:///" + str(BACKEND / "db" / "agent.db"))
import main  # noqa: E402,F401
from tests.fixtures import console_metrics as cm  # noqa: E402

client = httpx.Client(base_url=BASE, timeout=60)


def login(email):
    r = client.post("/api/auth/jwt/login", data={"username": email, "password": PASSWORD})
    r.raise_for_status()
    return r.json()["access_token"]


admin_token = login(os.environ.get("BOW_ADMIN_EMAIL", "admin@example.com"))
org_id = client.get("/api/organizations", headers={"Authorization": f"Bearer {admin_token}"}).json()[0]["id"]
tokens = {"admin": admin_token, **{p: login(f"{p.replace('_', '.')}@example.com") for p in PEOPLE}}
me = {k: client.get("/api/users/me", headers={"Authorization": f"Bearer {t}"}).json()["id"] for k, t in tokens.items()}


def ok(who, method, path, body=None, params=None):
    r = client.request(method, "/api/" + path, json=body, params=params,
                       headers={"Authorization": f"Bearer {tokens[who]}", "X-Organization-Id": org_id})
    if r.status_code >= 400:
        sys.exit(f"{who} {method} {path}: {r.status_code} {r.text}")
    return r.json()


def folder(name, parent=None):
    """The folder `name` under `parent`, reused when an earlier run made it."""
    listed = ok("admin", "GET", "folders")
    for f in (listed.get("folders", []) if isinstance(listed, dict) else listed):
        if f["name"] == name and f.get("parent_id") == parent:
            return f["id"]
    return ok("admin", "POST", "folders", {"name": name, **({"parent_id": parent} if parent else {})})["id"]


root = folder("Root")
region_a = folder("Region A", root)
team_1 = folder("Team 1", region_a)
region_b = folder("Region B", root)
team_2 = folder("Team 2", region_b)
squad_x = folder("Squad X", team_2)

agents, keys = {}, {}
existing = {d["name"]: d for d in ok("admin", "GET", "data_sources")}
for name, parent in (("alpha", team_1), ("beta", team_1), ("gamma", squad_x), ("outside", None)):
    ds = existing.get(f"Agent {name.title()}") or ok("admin", "POST", "data_sources", {"name": f"Agent {name.title()}", "type": "sqlite",
                                             "config": {"database": CHINOOK}, "credentials": {},
                                             "generate_summary": False, "generate_conversation_starters": False,
                                             "generate_ai_rules": False})
    ok("admin", "PUT", f"data_sources/{ds['id']}", {"is_public": False})
    if parent:
        ok("admin", "PUT", f"folders/items/agent/{ds['id']}/placement", {"parent_id": parent})
    # New agents start with no table enabled; the queries below read Album.
    ok("admin", "PUT", f"data_sources/{ds['id']}/update_tables_status", {"activate": ["Album"]})
    agents[name] = ds["id"]
    full = ok("admin", "GET", f"data_sources/{ds['id']}")
    keys[name] = f"{full['name']}:{full['connections'][0]['name']}"


def share(fid, kind, pid, role):
    ok("admin", "PUT", f"folders/{fid}/share", {"principal_type": kind, "principal_id": pid, "role": role})


def group(name, *who):
    """A group of `who`, or None where groups are unavailable (they need an
    enterprise license): the shares then go to the people directly."""
    headers = {"Authorization": f"Bearer {tokens['admin']}", "X-Organization-Id": org_id}
    listed = client.get(f"/api/organizations/{org_id}/groups", headers=headers)
    if listed.status_code == 200:
        for g in (listed.json() if isinstance(listed.json(), list) else listed.json().get("groups", [])):
            if g.get("name") == name:
                return g["id"]
    r = client.post(f"/api/organizations/{org_id}/groups", json={"name": name}, headers=headers)
    if r.status_code != 200:
        return None
    gid = r.json()["id"]
    for w in who:
        ok("admin", "POST", f"organizations/{org_id}/groups/{gid}/members", {"user_id": me[w]})
    return gid


def share_group(fid, gid, who, role):
    if gid:
        share(fid, "group", gid, role)
    else:
        share(fid, "user", me[who], role)


share(root, "user", me["lead"], "Manager")
share_group(team_1, group("Team 1 managers", "team_manager"), "team_manager", "Manager")
analysts = group("Analysts", "analyst")
share_group(team_1, analysts, "analyst", "Viewer")
share(squad_x, "user", me["squad_analyst"], "Viewer")
client.post(f"/api/organizations/{org_id}/resource-grants", headers={
    "Authorization": f"Bearer {tokens['admin']}", "X-Organization-Id": org_id}, json={  # 409 on a rerun
    "resource_type": "data_source", "resource_id": agents["alpha"], "principal_type": "user",
    "principal_id": me["alpha_analyst"], "permissions": ["query"]})

# Monitoring history on Agent Alpha (admin conversation).
source = ok("admin", "POST", "reports", {"title": "Alpha history", "data_sources": [agents["alpha"]]})["id"]


def unwrap(fixture):
    fn = getattr(fixture, "__wrapped__", None) or fixture._get_wrapped_function()
    return fn()


seed, rollup = unwrap(cm.seed_agent_executions), unwrap(cm.rollup_agent_executions)
now = datetime.utcnow().replace(microsecond=0)
seed(org_id, source, [dict(user_id=me["admin"], prompt="alpha history", created_at=now - timedelta(days=1),
                           status="completed", exposed=[agents["alpha"]], used=[agents["alpha"]], tools=[])])
rollup()


def step(who, report, code):
    q = ok(who, "POST", "queries", {"title": "Album count", "report_id": report})
    run = ok(who, "POST", f"queries/{q['id']}/run", {"code": code})
    if run.get("error"):
        sys.exit(f"step failed: {run}")
    return ok(who, "GET", f"queries/{q['id']}")["default_step"]["id"]


# The reported flow: the lead reads run history, then queries Agent Alpha in
# the same conversation and saves that query, published.
review = ok("lead", "POST", "reports", {"title": "Weekly review", "mode": "training",
                                        "data_sources": [agents["alpha"], agents["beta"]]})["id"]
ok("lead", "PUT", f"reports/{review}", {"mode": "training"})
step("lead", review, BOW_CODE)
alpha_step = step("lead", review, agent_code(keys["alpha"]))
saved = ok("lead", "POST", f"entities/from_step/{alpha_step}", {"title": "Album count", "publish": True})
monitoring = ok("lead", "POST", f"entities/from_step/{step('lead', review, BOW_CODE)}",
                {"title": "Run status counts", "publish": True, "data_source_ids": [agents["alpha"]]})

# Later, the source conversation reaches an agent the lead does not manage.
seed(org_id, source, [dict(user_id=me["admin"], prompt="outside follow-up", created_at=now - timedelta(hours=1),
                           status="completed", exposed=[agents["outside"]], used=[agents["outside"]], tools=[])])
rollup()

# An analyst's own folder conversation, then the analyst's group loses Team 1.
folder_chat = ok("analyst", "POST", "reports", {"title": "Team 1 questions", "agent_folder_id": team_1})["id"]
share_group(team_1, analysts, "analyst", None)

print(json.dumps(dict(org_id=org_id, agents=agents, folders=dict(root=root, team_1=team_1, squad_x=squad_x),
                      review=review, saved=saved["id"], monitoring=monitoring["id"], folder_chat=folder_chat,
                      people={p: f"{p.replace('_', '.')}@example.com" for p in PEOPLE}), indent=2))
