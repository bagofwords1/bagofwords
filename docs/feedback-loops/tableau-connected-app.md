# Feedback Loop — Tableau connected app (Direct Trust) and connector fixes

The Tableau connector signed in with a personal access token only. An on-prem
Tableau Server customer needs a server-to-server sign-in that is not tied to a
person, and queries that run as each member's own Tableau user.

## What changed
- `backend/app/data_sources/clients/tableau_client.py`
  - Sign-in by connected app with Direct Trust: BOW signs a 5-minute HS256 JWT
    (`kid` = secret ID, `iss` = client ID, `aud` = `tableau`, one-time `jti`,
    `scp` as a list). `sub` is the "Run queries as" user.
  - Signed-in sessions are shared per process and identity. Tableau keeps one
    session per personal access token, so a second sign-in used to end the
    session a concurrent query was using.
  - A call answered 401 signs in again once and is retried.
  - The connection test fails when VizQL Data Service is missing (404) or
    switched off (403, code 403157). It used to pass.
  - `ca_certificate` (pasted PEM) for a server on an internal CA; `verify_ssl`
    reads form strings.
  - The Metadata API query takes the data source id as a GraphQL variable.
  - `projects` limits the connection to some Tableau projects, by name, path
    (`Finance/Sales`) or id, sub-projects included unless
    `include_sub_projects` is off. The limit applies to the listing and to
    every query: `execute_query` looks up the data source's project and refuses
    one outside the limit before calling VizQL Data Service. A name that
    matches no project fails the connection test, and marks a discovery run
    incomplete so the catalog is kept. `default_project_id` still means
    exactly that project, without sub-projects, and now bounds queries too.
- `backend/app/schemas/data_sources/configs.py`: `TableauConnectedAppCredentials`,
  `TableauConfig.ca_certificate`, `.projects`, `.include_sub_projects`.
- `backend/app/ai/code_execution/client_profiles.py` cites `tableau_client.py`
  by line; update both lines when `execute_query` moves.
- `backend/app/schemas/data_source_registry.py`: the `connected_app` variant
  (system scope, `run_as_user` is member-bindable), methods exclusive.

Per-user auth needs no new code: `run_as_user` carries `ui:memberBindable`, so
"Require user authentication" binds it to a member attribute
(`services/member_identity.py`, the path Qlik and Neo4j impersonation use).

## Loop A — client against a Tableau server on loopback
`backend/tests/unit/fake_tableau.py` is a real HTTP server that verifies the JWT
(signature, header, audience, 10-minute limit, single-use `jti`, list `scp`,
known `sub`), keeps one session per token, applies per-user content
permissions, and can run with VizQL Data Service missing or switched off.

```bash
cd backend && uv sync --frozen --extra dev
TESTING=true ENVIRONMENT=production uv run pytest \
  tests/unit/test_tableau_auth.py tests/unit/test_tableau_incremental.py -q
```
Result: `85 passed`.

Each fix was switched off in turn to see its tests fail:

| Change reverted | Tests that fail |
|---|---|
| shared sessions | 5 |
| 401 retry | 4 |
| VizQL Data Service detection | 6 |
| pasted CA certificate | 2 |
| `auth_type` decides the method | 1 |
| GraphQL variable | 3 |
| query-time project check | 3 |
| sub-projects | 10 |
| path matching | 6 |
| unknown project fails the test | 1 |
| limit matching nothing is an error | 1 |

## Loop B — through the API
```bash
cd backend && TESTING=true ENVIRONMENT=production uv run pytest \
  tests/e2e/test_tableau_connected_app.py tests/e2e/test_member_identity.py -m e2e --db=sqlite -q
```
`tests/e2e/test_tableau_connected_app.py` creates the connection through
`POST /api/connections` (which runs the real connection test against the fake
server), then builds the client as each member:

| Who | Tableau session user | Sees |
|---|---|---|
| shared connection, any member | `svc-bow` | Payroll, Superstore |
| member mapped to `dana` | `dana` | Payroll, Superstore |
| member mapped to `noa` | `noa` | Superstore |
| member with no attribute, admin included | none (403) | nothing |
| indexing (no user) | `svc-bow` | Payroll, Superstore |
| connection limited to `Sales`, member mapped to `dana` | `dana` | Superstore; a query for Payroll by id is refused |

## Loop C — by hand against the app
```bash
cd backend && uv run python -m tests.unit.fake_tableau 8850
```
Add a Tableau connection with server URL `http://127.0.0.1:8850`, method
"Connected App (Direct Trust)", client ID `bow-client-id`, secret ID
`bow-secret-id`, secret value `bow-secret-value-0123456789abcdef0123456789`,
run as `svc-bow`. Users `ana` and `ben` exist for per-user runs; `ben` may not
see `Finance/Payroll`.

## Not verified
- No real Tableau Server or Tableau Cloud was used. Claims, scopes and error
  codes follow Tableau's documentation; the fake server enforces the same rules.
- Tableau's documentation disagrees on the VizQL Data Service scope
  (`tableau:viz_data_service:read` on one page, `tableau:content:read` on
  another). Both are sent. Whether a server refuses a scope it does not know is
  not documented; the Scopes field on the connection overrides the default.
