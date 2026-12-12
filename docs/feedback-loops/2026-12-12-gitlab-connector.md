# Feedback Loop — native GitLab connector (instance-wide, per-user OAuth, review tools)

Ask: a GitLab integration on par with what customers get from GitHub, usable by
**on-prem, air-gapped** customers. One connection covers **many groups and projects**
(not one repo). Each user **signs in with their own GitLab account** (OAuth redirect,
like Power BI / Outlook), and the agent gets **native tools to review merge requests and
comment**, not just read files.

Branch: `claude/laughing-turing-m6eb88`. Evidence: `media/pr/laughing-turing-m6eb88/`.

## What was added

| Piece | Where |
|---|---|
| Client: 18 read + 8 write actions (`effect="external"`, scope `api`) | `backend/app/data_sources/clients/gitlab_client.py` |
| Config / credentials schemas (`instance_url`, `groups`, `projects`, `verify_ssl`, `include_archived`; OAuth app or access token) | `backend/app/schemas/data_sources/configs.py` (`GitLabConfig`, `GitLabOAuthAppCredentials`, `GitLabTokenCredentials`) |
| Registry entry, category **Developer tools**, `personal_connector=True`, default auth `oauth_app` | `backend/app/schemas/data_source_registry.py` |
| Per-user OAuth (PKCE, signed state; endpoints from `instance_url`; scope `read_api read_user` + `api` only once a write tool is on) | `backend/app/services/connection_oauth_service.py` (`get_oauth_params`) |
| Sign-in-only policy (an `oauth_app` GitLab connection is always `user_required` + `oauth`) and config normalization on create/update | `backend/app/services/connection_service.py` (`normalize_connection_config`, `sign_in_only_auth`, `_sign_in_only_policy`) |
| Native action wiring (sync, policies: reads `allow`, writes off + `ask`) | `backend/app/data_sources/clients/connector_actions.py` |
| UI: Developer tools chip, GitLab icon, "Each user signs in…" hint, GitLab in the Tools tab | `AddConnectionModal.vue`, `useDataSourcePicker.ts`, `DataSourceIcon.vue`, `datasources/ConnectForm.vue`, `EditConnectionModal.vue`, `datasources/ConnectionToolsPanel.vue` |
| Sandbox GitLab seeding | `tools/agent/seed_gitlab.py` |

Read actions: `list_projects get_project list_files read_file search list_branches list_commits
get_commit compare list_merge_requests get_merge_request get_merge_request_diff
list_merge_request_discussions list_issues get_issue list_pipelines get_pipeline get_job_log`.
Write actions: `comment_on_merge_request add_merge_request_line_comment reply_to_discussion
resolve_discussion approve_merge_request create_merge_request create_issue comment_on_issue`.

Design choices that matter for air-gapped installs:

- **REST v4 only, no SaaS dependency.** No GitLab MCP server, no `gitlab.com` default
  beyond the field's placeholder. GitLab ≥ 15.7 `/diffs`, with a fallback to `/changes`
  for older instances.
- **Internal CAs through the trust store, never a CA path in the form** (repo TLS rule):
  a `verify_ssl` switch (advanced), and a certificate error that says to add the authority
  to the BOW server's trust store.
- **Basic search works without Elasticsearch.** Group/instance blob search returns 400
  "scope does not have a valid value" without advanced search; the client detects
  exactly that message (not any 4xx) and fans out per project within the connection's
  scope.
- **Scope enforced client-side as well.** `groups`/`projects` limit every action (path,
  numeric id, or URL), so a token with wider rights can't reach outside the connection.

## Root causes found while building it

Each one was found by a loop below, not by reading code.

1. **Config was neither normalized nor validated on create.** `instance_url` kept a
   pasted `/api/v4/` suffix and accepted `https://user:pass@host`. Found by the e2e test;
   fixed with `normalize_connection_config` (create + update), which returns a 400 with
   `CONNECTION_CONFIG_INVALID`.
2. **The composer's Connectors menu never listed any connector** (Outlook and Teams
   included). `ConnectorsList.vue` called `useConnectors()` itself and read a list that
   nothing ever loaded; `ConnectorsMenu.vue` (which does load it) didn't pass it down.
   Introduced in `ad814c14`. Fixed by passing the list as a prop. Before/after:
   `03-before-connectors-menu-empty.png` → `03-after-connectors-menu-sign-in.png`.
3. **GitLab rotates refresh tokens on every refresh**, so two concurrent tool calls
   refreshing the same expired token made the second one spend an already-rotated
   token and sign the user out. `maybe_refresh_oauth_credentials` now takes a
   per-credential-row `asyncio.Lock`, re-reads the row inside it, and skips if another
   worker already refreshed. On a failed refresh it re-reads and returns the newer tokens.
   The e2e test fails without the lock (`['r-0','r-0']`).
4. **Admins couldn't manage GitLab's tools, and users were never told to sign in
   again.** Two hard-coded lists: `EditConnectionModal.TOOL_TYPES` (no Tools tab for
   GitLab) and `ConnectionToolsPanel.loadPermissions`, which only ran for Outlook/Teams,
   so the "missing scope → Sign in again" banner never appeared. The banner text was
   also Entra-specific ("an admin grants it in the Entra app registration"). Now
   permissions load for any connection with `source == "native"` tools, and GitLab gets
   `connectionTools.missingScopesSignIn` ("…Sign in again to grant it"), since GitLab adds
   the scope on the next consent. Before/after: `07-before-…no-tools-tab.png` →
   `07-after-tools-tab-sign-in-again.png`.
5. **The agent posted a review comment twice.** After an approved
   `comment_on_merge_request`, the `execute_mcp` summary said "No record list was found
   … Inspect it with read_file", although the preview held the whole receipt
   (`{"posted": true, "note_id", "web_url"}`). The model re-called the write to "check",
   which raised a second approval card. `_result_summary` now says the complete response
   is shown and not to call the tool again whenever the preview is untruncated. Re-run:
   one card, one note.
6. **Approval card showed "internal__comment_on_merge_request".** A connection named
   "GitLab (internal)" sanitized to `GitLab__internal`, so the native tool name
   `mcp__GitLab__internal__comment_on_merge_request` had an extra `__` separator, and the
   card (which splits on `__`) took `internal__…` as the tool. `build_tool_name` now
   collapses `_` runs in the connection half. This affected any MCP connection whose name
   has adjacent punctuation.
7. **A wrong `path` was a dead end.** The model asked for `path="Project diff"`. The
   refusal now lists the files the MR changes, for both `get_merge_request_diff` and
   line comments.
8. **The connect form's inputs ran under the column divider** for every connector whose
   setup guide has a code line (GitLab, Outlook, Teams). ConnectForm's inner `<fieldset>`
   kept the browser default `min-inline-size: min-content`, so the redirect-URI `<pre>`
   widened the form. Fixed with `class="min-w-0"`; measured: form width 469 → 425 px in a
   425 px column (ServiceNow, which has no code line, was already 425).

Smaller fixes along the way: the missing-scope message differs for a token ("replace it
with a token that has api") and for an OAuth sign-in ("an admin must allow it on the
GitLab OAuth application, then sign in again"). A 403 is never mistaken for "no
advanced search". `test_connection` says "(read-only access)" rather than "read-only
token" for OAuth.

## Loop A: deterministic (no network)

```bash
cd backend
BOW_DATABASE_URL=sqlite:///db/app.db TESTING=true \
  uv run pytest -q tests/unit/test_gitlab_client.py \
                   tests/unit/test_mcp_inline_budget.py \
                   tests/unit/test_mcp_tool_registry.py           # 41 + 28 + registry: all pass
uv run pytest -q tests/e2e/test_gitlab_connection.py              # 8 pass
```

`test_gitlab_client.py` serves a fake GitLab through `httpx.MockTransport` (the only
mock, at the HTTP boundary). It covers URL normalization, scope enforcement (path, id, URL;
group prefix), the token-scope gate on writes, diff-line → position mapping (added /
removed / context lines), line comments refused before any POST when outside the diff,
the changed-files hint, search fan-out, 403 vs 400, 401 wording, read retries on 429
(writes never retried), the certificate error, and `additionalProperties: false`.

`test_gitlab_connection.py` drives the real API:
- `oauth_app` is forced to `user_required`, URL normalized, secret not returned;
- tools exist before sign-in (reads on, writes off + `ask`);
- the authorize URL asks for exactly `read_api read_user`, and turning on a write tool
  adds `api`;
- a mocked callback stores the user's token;
- a member can't create/update/refresh/toggle tools;
- an unsafe URL returns 400;
- concurrent refreshes don't spend a rotated token.

Regression set (all pass, 152):
`tests/e2e/{test_data_source,test_connection,test_connection_oauth_flow,
test_oauth_connection_recovery,test_teams_messages_connector,
test_connection_tools_concurrent_refresh,test_mcp,test_mcp_tools,test_mcp_agent_tools,
test_mcp_result_content,test_agent_yaml_apply,test_gitlab_connection}.py`, plus 403 unit
tests touching `execute_mcp` / native MCP names. Full unit suite: the same 175
environment failures as a clean `HEAD` worktree (SharePoint, egress), no new ones.

## Loop B: live GitLab CE in Docker

### Boot

```bash
# self-signed CA + leaf for gitlab.internal (SAN: gitlab.internal, localhost, 127.0.0.1)
echo '127.0.0.1 gitlab.internal' >> /etc/hosts
docker run -d --name gitlab --shm-size 256m -p 8443:8443 -p 2222:22 \
  -v "$PWD/ssl:/etc/gitlab/ssl" \
  -e GITLAB_OMNIBUS_CONFIG="$(cat docs/feedback-loops/scripts/gitlab-connector/gitlab.rb)" \
  gitlab/gitlab-ce:latest            # ~4 min to healthy; tested on GitLab 19.6.3
# BOW backend must trust the CA (the "deployment trust store"):
export SSL_CERT_FILE=trust-bundle.crt REQUESTS_CA_BUNDLE=trust-bundle.crt
export NO_PROXY=gitlab.internal,localhost,127.0.0.1
```

### Seed

```bash
GITLAB_URL=https://gitlab.internal:8443 GITLAB_ADMIN_TOKEN=<root PAT> GITLAB_CA_BUNDLE=ca.crt \
  python tools/agent/seed_gitlab.py --out seed.json \
  --redirect-uri http://localhost:3000/api/connections/oauth/callback
```

Creates alice (analytics) and bob (platform), groups `analytics`, `analytics/dbt`,
`platform`, projects with a dbt repo, MR !1 (`fct_revenue.sql`: exclude refunds, add
`orders`), issues, PATs (`read_api` and `api`), and an instance OAuth app with scopes
`api read_api read_user`. Secrets go to `seed.json` (mode 600) only. The app is **not**
trusted: the Applications API can't set that, so users see GitLab's consent screen.

### Client against the live instance

```bash
cd backend
uv run python ../docs/feedback-loops/scripts/gitlab-connector/smoke.py seed.json        # every read action
uv run python ../docs/feedback-loops/scripts/gitlab-connector/live_writes.py seed.json  # writes
```

`live_writes.py`: **ALL PASS**.
- Succeeded: overall comment, line comment on an added line, on a context line, reply,
  resolve, approve/unapprove, create issue, issue comment.
- Correctly refused: a line outside the diff (before any POST), a duplicate MR (409), a
  project outside the connection's scope, a write with a `read_api` token (scope
  message), and bob on alice's project (not found).

### Through the product (Playwright, `ui/step*.cjs` in the run's scratchpad)

1. **Add connection** → Developer tools → GitLab (`01-after-…`, `02-gitlab-connect-form.png`).
   GitLab (internal) created with `user_required`, `["oauth"]`, 26 tools, and URL
   `https://gitlab.internal:8443` (trailing slash stripped).
2. **Composer → Connectors → Sign in** → GitLab login as alice → consent for *Read Api*
   and *Read your personal information* only (`04-…`). Callback 307, menu shows
   **Connected** (`05-…`). `/tools/permissions` reports granted `read_api, read_user`.
3. **Agent read.** "What does MR !1 change … risk for revenue?" → one
   `execute_mcp(get_merge_request_diff)` as alice. The answer names the file, the
   `status != 'refunded'` filter, and the new `orders` column (`06-…`).
4. **Turn on a write tool** (`comment_on_merge_request`). The Tools tab shows the
   *Sign in again* banner (`07-after-…`). Clicking it re-consents with *Access the API on
   your behalf* (`08-…`) and returns to `/agents`; granted becomes
   `api, read_api, read_user`, nothing missing.
5. **Agent write.** "Post one short review comment…" → approval card marked
   **External**, with the preview "Comment on analytics/dbt/warehouse-models!1: …",
   *Via GitLab (internal)* (`09-…`). *Allow once* → note posted on the MR **authored by
   @alice** (her token, not a service account). After fix 5, exactly one card and one
   note per run.

## What this proves / what it doesn't

- Proves: the connector works end to end against a real, self-managed GitLab behind an
  internal CA, with per-user identity (GitLab enforces each user's own permissions: bob
  can't see analytics), least-privilege scopes that grow only when an admin turns on
  writes, and every write behind an approval card.
- The agent runs used a small open model on a rate-limited endpoint. One final answer
  was cut by 429s after the write had already succeeded; that's the sandbox's endpoint,
  not the connector.
- Not covered live: GitLab < 15.7 (`/changes` fallback is unit-tested only), advanced
  search (Elasticsearch) path, GitLab.com.

## Sandbox quirks (so the next run doesn't rediscover them)

- Chromium reset connections to `gitlab.internal:8443` through the agent proxy. Launch
  with `--no-proxy-server --host-resolver-rules="MAP gitlab.internal 127.0.0.1"` and
  relay `https://gitlab.internal:8443/*` with `ctx.route` → `route.fetch({maxRedirects:0})`
  → `fulfill`, then `ctx.unrouteAll({behavior:'ignoreErrors'})` before closing. GitLab's
  *Authorize* button needed `el.evaluate(b => b.click())`.
- `ENVIRONMENT=production` defaults `base_url` to `http://0.0.0.0:3000`, so the redirect URI
  won't match the OAuth app. Use a config copy with `base_url: http://localhost:3000`.
- `uvicorn --reload` hung on "Waiting for background tasks". Run without reload and
  restart by PID.
- Locale catalogs live outside the frontend root, so Vite doesn't invalidate
  `locales/*.json` on edit. Restart `nuxt dev` after adding keys.
- A workspace with only a connector (no agent) can't send a chat. Install the demo
  agent (`seed_org.py --demo`).
- Use `curl -w '%{http_code}' --noproxy '*' http://localhost:…`, not `curl -sf`, for health checks.
