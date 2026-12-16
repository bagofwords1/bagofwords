#!/usr/bin/env python3
"""Publish two per-user agents on mock sources, for a live per-user sign-in run.

The "mock connectors" are real connector types pointed at the repo's mock
servers, in which every identity sees different data:

    jira_dc (manual token or login; same tables, different rows)
        alice: projects OPS, HR, SEC     bob: OPS, HR     svc: OPS, HR
    sharepoint_onprem_lists (NTLM; a different set of lists per person)
        dana: every list, Salaries too   noa: every list but Salaries
        svc-sharepoint: every list

Both agents are `user_required`: each member signs in as themselves, and the
admin's catalog is the service account's (svc). Start the mocks first:

    cd backend
    uv run python ../tools/jira/mock_jira_server.py --port 8098 &
    uv run python ../tools/agent/mock_sharepoint_lists_server.py --port 8444 &
    uv run python ../tools/agent/per_user_catalog_setup.py

Prints the agent and connection ids as JSON. The member tokens/logins to type
in the sign-in form are the mocks' lab identities (see each mock's USERS and
TOKENS).
"""
import argparse
import json
import pathlib
import sys
import time

import httpx

SHAREPOINT_MOCK = "tools/agent/mock_sharepoint_lists_server.py"


def _mock(path, name):
    """A mock server module, for its lab identities (USERS / TOKENS)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, pathlib.Path(__file__).resolve().parents[2] / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sharepoint_password(login):
    import sys as _sys
    _sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "backend"))
    return _mock(SHAREPOINT_MOCK, "mock_sharepoint_lists_server").USERS[login]


def _jira_token(login):
    tokens = _mock("tools/jira/mock_jira_server.py", "mock_jira_server").TOKENS
    return next(t for t, user in tokens.items() if user == login)


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--base-url", default="http://localhost:8000")
    p.add_argument("--email", default="admin@example.com")
    p.add_argument("--password", default="Password123!")
    p.add_argument("--jira-url", default="http://127.0.0.1:8098/jira")
    p.add_argument("--sharepoint-site", default="http://localhost:8444/sites/ops")
    args = p.parse_args()

    c = httpx.Client(base_url=args.base_url, timeout=120)
    token = c.post("/api/auth/jwt/login", data={"username": args.email, "password": args.password}).json()["access_token"]
    org = c.get("/api/organizations", headers={"Authorization": f"Bearer {token}"}).json()[0]["id"]
    h = {"Authorization": f"Bearer {token}", "X-Organization-Id": org}

    def agent(name, ds_type, config, credentials):
        r = c.post("/api/data_sources", headers=h, json={
            "name": name, "type": ds_type, "config": config,
            "credentials": credentials, "auth_policy": "user_required",
            "generate_summary": False, "generate_conversation_starters": False, "generate_ai_rules": False,
        })
        if r.status_code != 200:
            sys.exit(f"create {name}: {r.status_code} {r.text}")
        ds_id = r.json()["id"]
        c.put(f"/api/data_sources/{ds_id}", headers=h, json={"is_public": True}).raise_for_status()
        conn_id = c.get(f"/api/data_sources/{ds_id}/connections", headers=h).json()[0]["id"]
        def wait_org_run():
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                r = c.get(f"/api/connections/{conn_id}/indexing", params={"scope": "org"}, headers=h)
                if r.status_code == 200 and r.json()["status"] in ("completed", "failed", "cancelled"):
                    return r.json()["status"]
                time.sleep(0.5)
            return "timeout"

        status = wait_org_run()
        if status != "completed":
            # The first run can be picked up by the background sweep before
            # the catalog is reachable; one explicit reindex settles it.
            c.post(f"/api/connections/{conn_id}/reindex", headers=h).raise_for_status()
            status = wait_org_run()
        tables = c.get(f"/api/data_sources/{ds_id}/full_schema", params={"page": 1, "page_size": 500},
                       headers=h).json()["tables"]
        c.put(f"/api/data_sources/{ds_id}/update_tables_status", headers=h,
              json={"activate": [t["id"] for t in tables], "deactivate": [], "excluded_columns": {}}).raise_for_status()
        return {"data_source_id": ds_id, "connection_id": conn_id, "org_run": status,
                "catalog": sorted(t["name"] for t in tables)}

    out = {
        "organization_id": org,
        "jira": agent("Jira (per-user)", "jira_dc",
                      {"base_url": args.jira_url, "allow_http": True, "auth_type": "token"},
                      {"personal_access_token": _jira_token("svc")}),
        "sharepoint": agent("SharePoint Lists (per-user)", "sharepoint_onprem_lists",
                            {"site_url": args.sharepoint_site, "allow_http": True},
                            {"username": "CORP\\svc-sharepoint", "password": _sharepoint_password("svc-sharepoint")}),
    }
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
