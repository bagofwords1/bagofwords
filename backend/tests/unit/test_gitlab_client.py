"""Unit tests for GitLabClient, the native GitLab tool provider.

The contract under test:
- instance URLs are normalized (relative URL root kept, /api/v4 stripped) and
  unsafe ones refused;
- the connection's group / project scope is enforced on every project the
  agent names (path, id or URL), and on listings;
- scopes on the token gate writes: a read_api token can read but not write;
- review comments land on the right diff line (added, removed and context
  lines need different old/new numbers);
- code search falls back to a per-project fan-out when the instance has no
  advanced search (GitLab answers 400 for blobs at group / instance level);
- HTTP errors become messages a user can act on, writes are never retried.

GitLab is faked at the HTTP boundary (httpx.MockTransport). The fake serves
the payload shapes the real GitLab 19.x API returned in the sandbox run
(docs/feedback-loops/gitlab-connector.md).
"""
from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import unquote

import httpx
import pytest

from app.data_sources.clients.connector_actions import ActionError
from app.data_sources.clients.gitlab_client import (
    GITLAB_ACTIONS,
    GitLabClient,
    diff_line_position,
    normalize_instance_url,
)

BASE = "https://gitlab.example.test"

DIFF = (
    "@@ -1,5 +1,6 @@\n"
    " select\n"
    "   order_date,\n"
    "-  sum(amount) as revenue\n"
    "+  sum(amount) as revenue,\n"
    "+  count(*) as orders\n"
    " from {{ ref('orders') }}\n"
    " group by 1\n"
)

PROJECTS = {
    "analytics/dbt/warehouse-models": {"id": 11, "default_branch": "main"},
    "analytics/dashboards": {"id": 12, "default_branch": "main"},
    "platform/infra": {"id": 21, "default_branch": "main"},
}


def _project(path: str) -> Dict[str, Any]:
    meta = PROJECTS[path]
    return {"id": meta["id"], "path_with_namespace": path, "name": path.rsplit("/", 1)[-1],
            "default_branch": meta["default_branch"], "visibility": "private", "archived": False,
            "last_activity_at": f"2026-12-0{meta['id'] % 9}T00:00:00Z",
            "web_url": f"{BASE}/{path}", "namespace": {"full_path": path.rsplit("/", 1)[0]}}


class FakeGitLab:
    """A small GitLab: routes /api/v4 requests and records every one."""

    def __init__(self, scopes=("api", "read_api", "read_user"), username="alice", advanced_search=False):
        self.scopes = list(scopes)
        self.username = username
        self.advanced_search = advanced_search
        self.requests: List[httpx.Request] = []
        self.overrides: Dict[str, Callable[[httpx.Request], httpx.Response]] = {}

    def by_id(self, pid: int) -> Optional[str]:
        return next((p for p, m in PROJECTS.items() if m["id"] == pid), None)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = unquote(request.url.raw_path.decode().split("?")[0])
        for key, fn in self.overrides.items():
            if f"{request.method} {path}" == key:
                return fn(request)
        if not path.startswith("/api/v4"):
            if path == "/.well-known/openid-configuration":
                return httpx.Response(200, json={"issuer": BASE})
            return httpx.Response(404, json={"message": "404 Not Found"})
        path = path[len("/api/v4"):]
        q = request.url.params
        if path == "/user":
            return httpx.Response(200, json={"id": 2, "username": self.username})
        if path == "/version":
            return httpx.Response(200, json={"version": "19.6.3"})
        if path == "/personal_access_tokens/self":
            return httpx.Response(200, json={"scopes": self.scopes, "active": True})
        if path.startswith("/projects/"):
            rest = path[len("/projects/"):]
            # GitLab accepts a URL-encoded full path or a numeric id.
            for full, meta in PROJECTS.items():
                for ident in (full, str(meta["id"])):
                    if rest == ident:
                        return httpx.Response(200, json=_project(full))
                    if rest.startswith(ident + "/"):
                        return self.project_sub(request, full, rest[len(ident):], q)
            return httpx.Response(404, json={"message": "404 Project Not Found"})
        if path.startswith("/groups/"):
            group, _, sub = path[len("/groups/"):].partition("/")
            if sub == "projects":
                items = [_project(p) for p in PROJECTS if p.startswith(group + "/")]
                return httpx.Response(200, json=items)
            if sub == "search":
                if not self.advanced_search and q.get("scope") == "blobs":
                    return httpx.Response(400, json={"error": "scope does not have a valid value. Accepted values "
                                                              "are: projects, groups, issues, merge_requests"})
                return httpx.Response(200, json=[])
        if path == "/projects":
            return httpx.Response(200, json=[_project(p) for p in PROJECTS if not p.startswith("platform/")])
        if path == "/search":
            if not self.advanced_search and q.get("scope") == "blobs":
                return httpx.Response(400, json={"error": "scope does not have a valid value. Accepted values "
                                                          "are: projects, groups, issues, merge_requests"})
            return httpx.Response(200, json=[])
        return httpx.Response(404, json={"message": "404 Not Found"})

    def project_sub(self, request, full, sub, q) -> httpx.Response:
        if sub == "/search":
            return httpx.Response(200, json=[{"basename": "fct_revenue", "path": "models/fct_revenue.sql",
                                              "ref": "main", "startline": 1, "data": "sum(amount) as revenue",
                                              "project_id": PROJECTS[full]["id"]}])
        if sub == "/merge_requests/1":
            return httpx.Response(200, json={"iid": 1, "title": "Exclude refunds", "state": "opened",
                                             "source_branch": "exclude-refunds", "target_branch": "main",
                                             "diff_refs": {"base_sha": "b" * 40, "head_sha": "h" * 40,
                                                           "start_sha": "s" * 40},
                                             "web_url": f"{BASE}/{full}/-/merge_requests/1"})
        if sub == "/merge_requests/1/diffs":
            return httpx.Response(200, json=[{"old_path": "models/fct_revenue.sql",
                                              "new_path": "models/fct_revenue.sql", "diff": DIFF}])
        if sub == "/merge_requests/1/discussions" and request.method == "POST":
            body = json.loads(request.content)
            return httpx.Response(201, json={"id": "d1", "notes": [{"id": 501, "body": body["body"]}]})
        if sub == "/merge_requests/1/notes" and request.method == "POST":
            return httpx.Response(201, json={"id": 502, "body": json.loads(request.content)["body"]})
        return httpx.Response(404, json={"message": "404 Not Found"})


def make_client(fake: FakeGitLab, **kwargs) -> GitLabClient:
    kwargs.setdefault("token", "glpat-test")
    client = GitLabClient(instance_url=BASE, **kwargs)
    client._http = httpx.Client(transport=httpx.MockTransport(fake.handler))
    return client


# ── Instance URL ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw, expected", [
    ("https://gitlab.example.com/", "https://gitlab.example.com"),
    ("https://gitlab.example.com/api/v4", "https://gitlab.example.com"),
    ("https://example.com/gitlab/api/v4/", "https://example.com/gitlab"),
    ("gitlab.internal:8443", "https://gitlab.internal:8443"),
])
def test_instance_url_is_normalized(raw, expected):
    assert normalize_instance_url(raw) == expected


@pytest.mark.parametrize("raw", [
    "ftp://gitlab.example.com",
    "https://user:secret@gitlab.example.com",
    "https://gitlab.example.com/?next=evil",
    "",
])
def test_unsafe_instance_urls_are_refused(raw):
    with pytest.raises(ValueError):
        normalize_instance_url(raw)


def test_relative_url_root_is_kept_in_api_calls():
    client = GitLabClient(instance_url="https://example.com/gitlab", token="t")
    seen = []
    client._http = httpx.Client(transport=httpx.MockTransport(
        lambda r: seen.append(r.url.path) or httpx.Response(200, json={"username": "alice", "version": "19"})))
    client.test_connection()
    assert seen and all(p.startswith("/gitlab/") for p in seen)


# ── Scope ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("ref", [
    "platform/infra",
    "21",
    f"{BASE}/platform/infra/-/merge_requests/3",
    "platform/infra.git",
])
def test_projects_outside_the_group_scope_are_refused_however_named(ref):
    client = make_client(FakeGitLab(), groups="analytics")
    out = client.call_tool("get_project", {"project": ref})
    assert out["success"] is False
    assert "outside this connection's scope" in out["error"]


@pytest.mark.parametrize("ref", [
    "analytics/dbt/warehouse-models",
    "11",
    f"{BASE}/analytics/dbt/warehouse-models/-/tree/main",
])
def test_projects_in_a_subgroup_of_the_scope_are_allowed(ref):
    client = make_client(FakeGitLab(), groups="analytics")
    out = client.call_tool("get_project", {"project": ref})
    assert out["success"] is True, out
    assert out["data"]["path"] == "analytics/dbt/warehouse-models"


def test_group_prefix_is_not_a_scope_match():
    # "analytics" must not admit "analytics-secret/x".
    client = make_client(FakeGitLab(), groups="analytics")
    assert client._in_scope("analytics-secret/x") is False
    assert client._in_scope("analytics/x") is True


def test_project_scope_admits_only_that_project():
    client = make_client(FakeGitLab(), projects="analytics/dashboards")
    assert client.call_tool("get_project", {"project": "analytics/dashboards"})["success"] is True
    refused = client.call_tool("get_project", {"project": "analytics/dbt/warehouse-models"})
    assert refused["success"] is False and "outside" in refused["error"]


def test_group_listing_outside_scope_is_refused():
    client = make_client(FakeGitLab(), groups="analytics")
    out = client.call_tool("list_projects", {"group": "platform"})
    assert out["success"] is False and "outside" in out["error"]


def test_scoped_listing_lists_only_scope_projects():
    client = make_client(FakeGitLab(), groups="analytics")
    out = client.call_tool("list_projects", {})
    paths = {p["path"] for p in out["data"]["projects"]}
    assert paths == {"analytics/dbt/warehouse-models", "analytics/dashboards"}


# ── Token scopes gate writes ───────────────────────────────────────────────

def test_read_only_token_reads_but_cannot_write():
    fake = FakeGitLab(scopes=["read_api"])
    client = make_client(fake)
    assert client.call_tool("get_project", {"project": "analytics/dashboards"})["success"] is True
    out = client.call_tool("comment_on_merge_request",
                           {"project": "analytics/dbt/warehouse-models", "iid": 1, "body": "hi"})
    assert out["success"] is False
    assert "api" in out["error"]
    assert not any(r.method == "POST" for r in fake.requests)


def test_missing_scope_message_tells_the_user_what_to_do_for_their_auth_method():
    token = make_client(FakeGitLab(scopes=["read_api"])).call_tool(
        "create_issue", {"project": "analytics/dashboards", "title": "x"})
    assert "access token" in token["error"] and "sign in" not in token["error"]
    fake = FakeGitLab(scopes=["read_api", "read_user"])
    signed_in = make_client(fake, token=None, access_token="oauth-token", auth_type="oauth_app").call_tool(
        "create_issue", {"project": "analytics/dashboards", "title": "x"})
    assert "signs in again" in signed_in["error"]


def test_token_without_api_scope_fails_the_connection_test():
    result = make_client(FakeGitLab(scopes=["read_user"])).test_connection()
    assert result["success"] is False


def test_connection_test_names_the_user_and_read_only_tokens():
    ok = make_client(FakeGitLab(scopes=["api"])).test_connection()
    assert ok["success"] and "@alice" in ok["message"] and "read-only" not in ok["message"]
    ro = make_client(FakeGitLab(scopes=["read_api"])).test_connection()
    assert ro["success"] and "read-only" in ro["message"]


def test_sign_in_only_connection_test_checks_the_instance_without_a_token():
    fake = FakeGitLab()
    client = make_client(fake, token=None, auth_type="oauth_app")
    result = client.test_connection()
    assert result["success"] is True
    assert all("Authorization" not in r.headers for r in fake.requests)


def test_writes_are_declared_external_and_reads_read():
    effects = {a.name: a.effect for a in GITLAB_ACTIONS}
    for name in ("comment_on_merge_request", "add_merge_request_line_comment", "approve_merge_request",
                 "create_merge_request", "create_issue", "comment_on_issue", "reply_to_discussion",
                 "resolve_discussion"):
        assert effects[name] == "external", name
    assert effects["read_file"] == "read" and effects["search"] == "read"
    for a in GITLAB_ACTIONS:
        if a.effect != "read":
            assert a.preview is not None, f"{a.name} needs an approval preview"


# ── Diff line positions ────────────────────────────────────────────────────

def test_added_line_has_only_a_new_number():
    assert diff_line_position(DIFF, 3, "new") == (None, 3)
    assert diff_line_position(DIFF, 4, "new") == (None, 4)


def test_removed_line_has_only_an_old_number():
    assert diff_line_position(DIFF, 3, "old") == (3, None)


def test_context_line_needs_both_numbers():
    # "from {{ ref('orders') }}" is old line 4, new line 5; "group by 1" old 5, new 6.
    assert diff_line_position(DIFF, 5, "new") == (4, 5)
    assert diff_line_position(DIFF, 4, "old") == (4, 5)
    assert diff_line_position(DIFF, 6, "new") == (5, 6)


def test_line_outside_the_diff_is_none():
    assert diff_line_position(DIFF, 40, "new") is None


def test_line_comment_posts_the_position_gitlab_needs():
    fake = FakeGitLab()
    client = make_client(fake)
    out = client.call_tool("add_merge_request_line_comment", {
        "project": "analytics/dbt/warehouse-models", "iid": 1,
        "path": "models/fct_revenue.sql", "line": 4, "body": "Count distinct orders?"})
    assert out["success"] is True, out
    post = next(r for r in fake.requests if r.method == "POST")
    position = json.loads(post.content)["position"]
    assert position["new_line"] == 4 and "old_line" not in position
    assert position["head_sha"] == "h" * 40 and position["new_path"] == "models/fct_revenue.sql"


def test_line_comment_on_a_line_outside_the_diff_is_refused_before_posting():
    fake = FakeGitLab()
    client = make_client(fake)
    out = client.call_tool("add_merge_request_line_comment", {
        "project": "analytics/dbt/warehouse-models", "iid": 1,
        "path": "models/fct_revenue.sql", "line": 99, "body": "x"})
    assert out["success"] is False and "not part of the diff" in out["error"]
    assert not any(r.method == "POST" for r in fake.requests)


def test_a_path_the_merge_request_does_not_change_names_the_files_it_does():
    """Seen live: the model passed path="Project diff". The refusal names the
    real files so the next call can be right, for reads and line comments."""
    fake = FakeGitLab()
    client = make_client(fake)
    out = client.call_tool("get_merge_request_diff", {
        "project": "analytics/dbt/warehouse-models", "iid": 1, "path": "Project diff"})
    assert out["success"] is False
    assert "Project diff is not changed" in out["error"]
    assert "Files it changes: models/fct_revenue.sql" in out["error"]
    out = client.call_tool("add_merge_request_line_comment", {
        "project": "analytics/dbt/warehouse-models", "iid": 1,
        "path": "README.md", "line": 1, "body": "x"})
    assert out["success"] is False and "Files it changes: models/fct_revenue.sql" in out["error"]
    assert not any(r.method == "POST" for r in fake.requests)


# ── Search ─────────────────────────────────────────────────────────────────

def test_code_search_without_advanced_search_fans_out_over_scope_projects():
    fake = FakeGitLab(advanced_search=False)
    client = make_client(fake, groups="analytics")
    out = client.call_tool("search", {"query": "revenue"})
    assert out["success"] is True, out
    searched = set(out["data"]["searched"])
    assert searched == {"analytics/dbt/warehouse-models", "analytics/dashboards"}
    assert out["data"]["results"] and out["data"]["results"][0]["project"] in searched


def test_unscoped_code_search_falls_back_to_member_projects():
    fake = FakeGitLab(advanced_search=False)
    out = make_client(fake).call_tool("search", {"query": "revenue"})
    assert out["success"] is True
    assert "platform/infra" not in out["data"]["searched"]


def test_a_permission_error_is_not_mistaken_for_missing_advanced_search():
    fake = FakeGitLab()
    fake.overrides["GET /api/v4/groups/analytics/search"] = lambda r: httpx.Response(
        403, json={"message": "403 Forbidden"})
    out = make_client(fake, groups="analytics").call_tool("search", {"query": "revenue"})
    assert out["success"] is False and "permission" in out["error"]


# ── Errors and retries ─────────────────────────────────────────────────────

def test_expired_token_asks_the_user_to_sign_in_again():
    fake = FakeGitLab()
    fake.overrides["GET /api/v4/projects/analytics/dashboards"] = lambda r: httpx.Response(
        401, json={"message": "401 Unauthorized"})
    out = make_client(fake).call_tool("get_project", {"project": "analytics/dashboards"})
    assert out["success"] is False and "Sign in to GitLab again" in out["error"]


def test_reads_are_retried_on_rate_limit(monkeypatch):
    monkeypatch.setattr("app.data_sources.clients.gitlab_client.time.sleep", lambda s: None)
    fake = FakeGitLab()
    calls = {"n": 0}

    def flaky(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "1"}, json={})
        return httpx.Response(200, json=_project("analytics/dashboards"))

    fake.overrides["GET /api/v4/projects/analytics/dashboards"] = flaky
    out = make_client(fake).call_tool("get_project", {"project": "analytics/dashboards"})
    assert out["success"] is True and calls["n"] == 2


def test_writes_are_never_retried(monkeypatch):
    monkeypatch.setattr("app.data_sources.clients.gitlab_client.time.sleep", lambda s: None)
    fake = FakeGitLab()
    posts = {"n": 0}

    def limited(request):
        posts["n"] += 1
        return httpx.Response(429, json={})

    fake.overrides["POST /api/v4/projects/11/merge_requests/1/notes"] = limited
    out = make_client(fake).call_tool("comment_on_merge_request",
                                      {"project": "analytics/dbt/warehouse-models", "iid": 1, "body": "x"})
    assert out["success"] is False and posts["n"] == 1


def test_certificate_errors_name_both_fixes():
    client = GitLabClient(instance_url=BASE, token="t")

    def boom(request):
        raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")

    client._http = httpx.Client(transport=httpx.MockTransport(boom))
    out = client.call_tool("get_project", {"project": "analytics/dashboards"})
    assert out["success"] is False
    assert "trust store" in out["error"] and "Verify SSL" in out["error"]


def test_unknown_arguments_are_rejected_by_the_schema():
    for action in GITLAB_ACTIONS:
        assert action.input_schema.get("additionalProperties") is False, action.name
