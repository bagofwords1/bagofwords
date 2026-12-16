#!/usr/bin/env python3
"""Seed a self-managed GitLab instance for the GitLab connector loop.

Builds a small but realistic estate through GitLab's own REST API (v4) so the
connector is exercised against the real thing, not a mock:

  groups      analytics, analytics/dbt (subgroup), platform
  projects    analytics/dbt/warehouse-models   dbt models, a merge request, issues
              analytics/dashboards             a README and an issue
              platform/infra                   only bob is a member
  users       alice  Developer in analytics (sees analytics/**, not platform/**)
              bob    Developer in platform  (sees platform/**, not analytics/**)
  oauth app   an instance-wide, confidential OAuth application whose
              redirect URI is BOW's connection OAuth callback. Not trusted:
              the API cannot set that (only Admin area > Applications can),
              so users see GitLab's consent screen on sign-in

Idempotent: re-running reuses what exists. Writes the ids, user passwords,
personal access tokens and the OAuth application's id/secret to
``--out`` (JSON, mode 600). Never prints a secret.

    GITLAB_URL=https://gitlab.internal:8443 \
    GITLAB_ADMIN_TOKEN=... \
    GITLAB_CA_BUNDLE=/path/ca.crt \
    python tools/agent/seed_gitlab.py --redirect-uri http://localhost:3000/api/connections/oauth/callback --out seed.json
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
from urllib.parse import quote

import httpx

DBT_PROJECT = """name: warehouse
version: '1.0.0'
profile: warehouse
model-paths: ["models"]
"""

STG_ORDERS = """-- Staging: one row per order, cleaned.
select
    id as order_id,
    customer_id,
    cast(ordered_at as date) as order_date,
    status,
    amount_cents / 100.0 as amount
from {{ source('shop', 'orders') }}
where status != 'test'
"""

FCT_REVENUE = """-- Daily revenue by status.
select
    order_date,
    status,
    sum(amount) as revenue
from {{ ref('stg_orders') }}
group by 1, 2
"""

FCT_REVENUE_CHANGED = """-- Daily revenue by status, refunds excluded.
select
    order_date,
    status,
    sum(amount) as revenue,
    count(*) as orders
from {{ ref('stg_orders') }}
where status != 'refunded'
group by 1, 2
"""

SCHEMA_YML = """version: 2
models:
  - name: stg_orders
    description: One row per order.
    columns:
      - name: order_id
        tests: [unique, not_null]
  - name: fct_revenue
    description: Daily revenue by order status.
"""

CI_YML = """stages: [test]
dbt-parse:
  stage: test
  script:
    - echo "dbt parse"
"""


class GitLab:
    def __init__(self, url: str, token: str, ca: str | None):
        self.base = url.rstrip("/") + "/api/v4"
        verify = ca if ca else True
        self.c = httpx.Client(headers={"PRIVATE-TOKEN": token}, verify=verify, timeout=60, trust_env=False)

    def req(self, method: str, path: str, ok=(200, 201, 202, 204), **kw):
        r = self.c.request(method, self.base + path, **kw)
        if r.status_code not in ok:
            raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
        return r.json() if r.content and r.headers.get("content-type", "").startswith("application/json") else None

    def get_or_none(self, path: str, **kw):
        r = self.c.get(self.base + path, **kw)
        return r.json() if r.status_code == 200 else None


def ensure_user(gl: GitLab, username: str, name: str, state: dict) -> dict:
    users = gl.req("GET", "/users", params={"username": username})
    pw = state.get("users", {}).get(username, {}).get("password") or ("Bow-" + secrets.token_urlsafe(14))
    if users:
        user = users[0]
        gl.req("PUT", f"/users/{user['id']}", json={"password": pw, "skip_reconfirmation": True})
    else:
        user = gl.req("POST", "/users", json={
            "username": username, "name": name, "email": f"{username}@example.test",
            "password": pw, "skip_confirmation": True,
        })
    return {"id": user["id"], "username": username, "password": pw}


def ensure_group(gl: GitLab, path: str, name: str, parent_id: int | None = None) -> dict:
    full = path if parent_id is None else None
    if full is None:
        parent = gl.req("GET", f"/groups/{parent_id}")
        full = f"{parent['full_path']}/{path}"
    g = gl.get_or_none(f"/groups/{quote(full, safe='')}")
    if g:
        return g
    body = {"path": path, "name": name, "visibility": "private"}
    if parent_id:
        body["parent_id"] = parent_id
    return gl.req("POST", "/groups", json=body)


def ensure_project(gl: GitLab, group: dict, path: str, description: str) -> dict:
    full = f"{group['full_path']}/{path}"
    p = gl.get_or_none(f"/projects/{quote(full, safe='')}")
    if p:
        return p
    return gl.req("POST", "/projects", json={
        "name": path, "path": path, "namespace_id": group["id"], "description": description,
        "visibility": "private", "initialize_with_readme": True, "default_branch": "main",
    })


def ensure_member(gl: GitLab, kind: str, target_id: int, user_id: int, level: int = 30) -> None:
    existing = gl.get_or_none(f"/{kind}/{target_id}/members/{user_id}")
    if existing:
        return
    gl.req("POST", f"/{kind}/{target_id}/members", json={"user_id": user_id, "access_level": level})


def commit_files(gl: GitLab, project_id: int, branch: str, message: str, files: dict[str, str],
                 start_branch: str | None = None) -> None:
    actions = []
    for path, content in files.items():
        exists = gl.get_or_none(
            f"/projects/{project_id}/repository/files/{quote(path, safe='')}",
            params={"ref": start_branch or branch},
        )
        actions.append({"action": "update" if exists else "create", "file_path": path, "content": content})
    body = {"branch": branch, "commit_message": message, "actions": actions}
    if start_branch:
        body["start_branch"] = start_branch
    gl.req("POST", f"/projects/{project_id}/repository/commits", json=body)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--redirect-uri", required=True, help="BOW's connection OAuth callback URL")
    ap.add_argument("--out", required=True, help="where to write the seed result (JSON, secrets)")
    args = ap.parse_args()

    url = os.environ["GITLAB_URL"]
    gl = GitLab(url, os.environ["GITLAB_ADMIN_TOKEN"], os.environ.get("GITLAB_CA_BUNDLE"))
    state: dict = {}
    if os.path.exists(args.out):
        with open(args.out) as f:
            state = json.load(f)

    # Instance settings a real on-prem admin sets: allow the instance to call
    # back into the internal network (webhooks to BOW), keep sign-up closed.
    gl.req("PUT", "/application/settings", json={
        "signup_enabled": False,
        "allow_local_requests_from_web_hooks_and_services": True,
    })

    alice = ensure_user(gl, "alice", "Alice Analyst", state)
    bob = ensure_user(gl, "bob", "Bob Platform", state)
    # GitLab expires a password an admin sets (the user must change it at the
    # next sign-in), and an expired password blocks the user's tokens too. The
    # API cannot clear that; with the instance in a local container, the Rails
    # runner can.
    container = os.environ.get("GITLAB_CONTAINER")
    if container:
        import subprocess
        subprocess.run(
            ["docker", "exec", container, "gitlab-rails", "runner",
             "User.where(username: %w[alice bob]).update_all(password_expires_at: nil)"],
            check=True, capture_output=True,
        )

    analytics = ensure_group(gl, "analytics", "Analytics")
    dbt = ensure_group(gl, "dbt", "dbt", parent_id=analytics["id"])
    platform = ensure_group(gl, "platform", "Platform")
    ensure_member(gl, "groups", analytics["id"], alice["id"])
    ensure_member(gl, "groups", platform["id"], bob["id"])

    models = ensure_project(gl, dbt, "warehouse-models", "dbt models for the warehouse (orders, revenue).")
    dashboards = ensure_project(gl, analytics, "dashboards", "Dashboard definitions and docs.")
    infra = ensure_project(gl, platform, "infra", "Platform infrastructure (Terraform).")

    if not gl.get_or_none(f"/projects/{models['id']}/repository/files/dbt_project.yml", params={"ref": "main"}):
        commit_files(gl, models["id"], "main", "Add dbt project", {
            "dbt_project.yml": DBT_PROJECT,
            "models/staging/stg_orders.sql": STG_ORDERS,
            "models/marts/fct_revenue.sql": FCT_REVENUE,
            "models/schema.yml": SCHEMA_YML,
            ".gitlab-ci.yml": CI_YML,
        })
    if not gl.get_or_none(f"/projects/{models['id']}/repository/branches/exclude-refunds"):
        commit_files(gl, models["id"], "exclude-refunds", "Exclude refunds from revenue",
                     {"models/marts/fct_revenue.sql": FCT_REVENUE_CHANGED}, start_branch="main")
    mrs = gl.req("GET", f"/projects/{models['id']}/merge_requests",
                 params={"source_branch": "exclude-refunds", "state": "opened"})
    mr = mrs[0] if mrs else gl.req("POST", f"/projects/{models['id']}/merge_requests", json={
        "source_branch": "exclude-refunds", "target_branch": "main",
        "title": "Exclude refunds from daily revenue",
        "description": "Refunded orders inflate revenue. This filters them out and adds an order count.",
        "assignee_id": alice["id"],
    })

    def ensure_issue(project: dict, title: str, description: str, labels: str) -> dict:
        found = gl.req("GET", f"/projects/{project['id']}/issues", params={"search": title, "in": "title"})
        if found:
            return found[0]
        return gl.req("POST", f"/projects/{project['id']}/issues",
                      json={"title": title, "description": description, "labels": labels})

    issue1 = ensure_issue(models, "Revenue double-counts refunded orders",
                          "fct_revenue includes refunded orders. Finance reported a 3% gap vs the ledger.", "bug,revenue")
    issue2 = ensure_issue(models, "Add customer dimension", "We need dim_customers for cohort analysis.", "enhancement")
    issue3 = ensure_issue(dashboards, "Revenue dashboard shows stale data", "The nightly refresh failed twice this week.", "bug")
    ensure_issue(infra, "Rotate warehouse credentials", "Quarterly rotation is due.", "security")

    # Personal access tokens for the token-mode tests (read-only and full).
    def ensure_pat(user: dict, name: str, scopes: list[str]) -> str:
        key = f"pat_{name}"
        if state.get("users", {}).get(user["username"], {}).get(key):
            return state["users"][user["username"]][key]
        t = gl.req("POST", f"/users/{user['id']}/personal_access_tokens", json={
            "name": f"bow-{name}", "scopes": scopes,
            "expires_at": time.strftime("%Y-%m-%d", time.gmtime(time.time() + 300 * 86400)),
        })
        return t["token"]

    alice["pat_read"] = ensure_pat(alice, "read", ["read_api"])
    alice["pat_api"] = ensure_pat(alice, "api", ["api"])
    bob["pat_api"] = ensure_pat(bob, "api", ["api"])

    # Instance-wide OAuth application (Admin > Applications). Trusted skips the
    # consent screen; confidential means the token call carries the secret.
    app = state.get("oauth_app")
    apps = gl.req("GET", "/applications")
    if app and any(a["application_id"] == app["client_id"] for a in apps):
        pass
    else:
        for a in apps:
            if a["application_name"] == "Bag of Words":
                gl.req("DELETE", f"/applications/{a['id']}")
        created = gl.req("POST", "/applications", json={
            "name": "Bag of Words", "redirect_uri": args.redirect_uri,
            "scopes": "api read_api read_user", "confidential": True,
        })
        app = {"client_id": created["application_id"], "client_secret": created["secret"], "id": created["id"]}

    out = {
        "gitlab_url": url,
        "users": {"alice": alice, "bob": bob},
        "groups": {"analytics": analytics["full_path"], "dbt": dbt["full_path"], "platform": platform["full_path"]},
        "projects": {
            "models": {"id": models["id"], "path": f"{dbt['full_path']}/warehouse-models"},
            "dashboards": {"id": dashboards["id"], "path": f"{analytics['full_path']}/dashboards"},
            "infra": {"id": infra["id"], "path": f"{platform['full_path']}/infra"},
        },
        "merge_request": {"project": f"{dbt['full_path']}/warehouse-models", "iid": mr["iid"]},
        "issues": {"models": [issue1["iid"], issue2["iid"]], "dashboards": [issue3["iid"]]},
        "oauth_app": app,
    }
    fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(out, f, indent=2)
    print(json.dumps({
        "projects": {k: v["path"] for k, v in out["projects"].items()},
        "merge_request": out["merge_request"],
        "users": list(out["users"]),
        "oauth_app": "created" if app else "missing",
    }, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
