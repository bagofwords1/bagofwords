# Feedback Loop — "We need skip verify SSL on GitHub / GitLab / etc, like ServiceNow"

Self-hosted GitHub Enterprise, GitLab and Bitbucket Server instances often
serve a certificate from an internal CA that the backend host does not trust.
Every other connector with that problem (ServiceNow, MCP — including the
GitHub/GitLab MCP presets —, custom APIs, LLM providers) has a **Verify SSL**
switch. The git paths had none: connecting failed with a raw
`server certificate verification failed` and there was no way around it short
of installing the CA on the host.

Claim validated: with the switch off, every git path works against a server
whose certificate is not trusted; with it on (the default) every path refuses
it and says how to fix it.

## Root cause (validated)

There was no switch and no plumbing:

- Code connections (`github_repo` / `gitlab_repo` / `bitbucket_repo`):
  `GitRepoConfig` (`backend/app/schemas/data_sources/configs.py`) had no
  `verify_ssl`; `GitRepoClient.__init__` swallowed unknown kwargs; the clone /
  ls-remote env (`repo_cache._git_env`) always verified.
- Git repository for instruction sync (`git_repositories` table): no column; every
  git command env came from `GitService._git_env` / `_pat_env`, which always
  verified; the three PR API calls (`_create_github_pr` / `_create_gitlab_pr` /
  `_create_bitbucket_pr`) used `pinned_async_client(Policy.ADMIN)` with no TLS
  kwargs.
- `git_hardening.hardened_env` drops global git config on purpose, so an
  operator-level `~/.gitconfig` `http.sslVerify=false` could not help either.

## Loop A — deterministic reproduction (no external services)

The repo's real HTTPS git server (`tests/mocks/git_https_server.py`, git
http-backend over uvicorn + TLS) with a self-signed cert, while the process
trusts a **different** CA (`GIT_SSL_CAINFO` / `SSL_CERT_FILE` point at another
cert) — exactly the internal-CA situation. The mock now also answers provider
REST calls (`srv.api`) so PR creation runs over the same TLS port.

```bash
cd backend && uv sync --frozen --extra dev
export BOW_DATABASE_URL="sqlite:///db/app.db" TESTING=true; mkdir -p db
uv run pytest tests/unit/test_git_verify_ssl.py -q
uv run pytest tests/e2e/test_git_verify_ssl_e2e.py -m e2e --db=sqlite -q
```

| | unit (15) | e2e (6) |
|---|---|---|
| original code (`git stash push -- app alembic`) | **15 failed** | **6 failed** |
| with the change | **15 passed** | **6 passed** |

Also green on PostgreSQL 16 (`--db=external`, throwaway local cluster):
`7 passed, 1 skipped` for the new e2e + `test_git_repository.py`.

What the tests pin down:
- code connections: default / `true` refuse with the certificate hint (token
  never echoed); `false` / `"false"` / `0` test, list and read files; an
  unverified clone is never served to a verifying connection (separate cache key);
- instruction sync: test connection, clone, push (`_clone_for_push` +
  `_push_branch`) and PR creation (GitLab MR + GitHub PR) follow the switch; with
  it on, no request reaches the API server at all;
- API: create stores it, GET/list return it, PUT changes it, `null` leaves it
  alone, a `member` without `manage_instructions` gets 403 and cannot change it,
  and a repository created without the field verifies.

## Loop B — live confirmation (full stack, local self-signed server)

```bash
# self-signed "git.internal.test:8443" (127.0.0.1 in /etc/hosts), git http-backend
# behind Python's https server, Basic auth with a fake token; receivepack on.
export BOW_ENCRYPTION_KEY=<stable fernet key> NO_PROXY=127.0.0.1,localhost,git.internal.test
tools/agent/boot_stack.sh --dev && (cd backend && uv run python ../tools/agent/seed_org.py)
```

Driven through the real API (`/api/git/...`) as the seeded admin:

| step | Verify SSL on | Verify SSL off |
|---|---|---|
| `POST /repositories/test` | 400 `Git error: Could not verify the server's TLS certificate … turn off Verify SSL for this connection.` | `{"success":true}` |
| `POST /repositories` (create + index) | 400, same hint | 200, `verify_ssl:false`, index job `completed`, 2 files → instructions |
| `POST /{id}/push` (build → `BOW-14`) | 500 `Failed to push build: Could not verify …` | `pushed:true`, branch `BOW-14` on the server |
| `POST /{id}/sync` | 500 `Failed to clone repository: Could not verify …` | draft build created |
| `POST /{id}/index` | 500 `Failed to index repository: Failed to clone repository: Could not verify …` | — |

UI (Playwright against `nuxt dev`, Instructions → Connect Git → Custom):
before (old modal, new backend) the error tells the admin to turn off Verify SSL
but the modal has no such switch; after, a
**Verify SSL** toggle (on by default, existing `data.verifySslLabel` /
`data.verifySslHint` strings, already translated for es/he) sits under the
credentials; turning it off makes Test Connection succeed, the repository
saves and indexes, and reopening shows the stored switch (off), editable by
admins only. Screenshots: `media/pr/git-verify-ssl/`.

Code connections: `GET /api/data_sources/{github_repo,gitlab_repo,bitbucket_repo}/fields`
now lists `verify_ssl` (default true), which `components/datasources/ConnectForm.vue`
renders as a toggle like every other boolean field (the ServiceNow switch
uses the same mechanism).

Sandbox note: without a stable `BOW_ENCRYPTION_KEY` the dev backend makes a new
in-memory key on every auto-reload, so stored tokens stop decrypting and
git calls fail with an empty error. That is the environment, not this change.

## The fix

- `git_hardening.with_tls_verification(env, verify_ssl)` — off adds
  `http.sslVerify=false` as command-scope `GIT_CONFIG_*` (never on disk, overrides
  config files); `is_git_certificate_error(text)` recognises libcurl's wording.
- `GitService._git_env(..., verify_ssl=)` / `_pat_env(..., verify_ssl=)` thread the
  switch into test connection, clone, clone-for-push and push; the PR API clients
  pass `tls_kwargs(...)` (same helper as MCP/OAuth). Host checks and the
  `http.curloptResolve` address pin are unchanged.
- `GitService._git_error(e)` — certificate failures become
  `CERTIFICATE_ERROR_HINT` on every user-facing git error (test, clone, index,
  sync, push), other errors stay redacted.
- `GitRepository.verify_ssl` (NOT NULL, server default true) + migration
  `gitverifyssl01`; `GitRepositoryCreate/Update/Schema.verify_ssl`; an explicit
  `null` on update is ignored; turning it off is logged.
- `GitRepoConfig.verify_ssl` (default true, "Verify SSL" toggle rendered by the
  schema-driven connection form) → `GitRepoClient(verify_ssl=)` →
  `RepoSpec.verify_ssl` → `repo_cache._git_env`; the cache key includes the
  switch; certificate failures carry the hint.
- `GitRepoModalComponent.vue`: toggle in the connect step and in the connected
  repository's settings; sent on test, create and update.

## What this proves / regression notes

- Default behaviour is unchanged: every existing git test passes
  (`test_git_credentials_hardening`, `test_git_test_connection`, `test_repo_cache`,
  `test_git_repository_symlinks`, `test_git_sync_archive`, `test_git_write_layout`,
  `test_git_file_walker`: 112 unit passed; `test_git_repository`, `test_git_sync_builds`,
  `test_git_write`, `test_git_repo_connector_e2e`: 37 e2e passed, 3 skipped).
- Migration: upgrade → column `verify_ssl BOOLEAN NOT NULL DEFAULT 1`; downgrade
  drops it; upgrade again works.
- Pre-existing, unrelated: `test_egress.py::test_requests_tls_certificate_is_verified_against_the_hostname`
  and `test_connector_egress.py::test_every_connector_on_requests_has_a_row_in_the_matrix`
  fail in this sandbox with the change stashed too (the sandbox's
  `REQUESTS_CA_BUNDLE`).
- Not covered by a live third party: real GHES / GitLab / Bitbucket Server. The
  loop uses real git and real TLS, so the only provider-specific part left
  is the REST response shape, which the mock reproduces per provider.
