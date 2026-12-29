---
name: sandbox-feedback-loop
description: Boot a full local BOW sandbox (backend + frontend + real LLM), drive it end-to-end through the UI with Playwright, and verify behavior at the DB / backend-log / HTTP layers. Use when a change needs real e2e validation (agent context, chat flows, file uploads, LLM behavior) rather than just unit tests.
---

# Sandbox feedback loop

Boot the app, drive it through the real UI, verify at every layer. Iterate.

Check `echo $BOW_SANDBOX_DEVBOX` first. If it is `1`, follow section 0 and
skip sections 1 and 2 entirely; if it is unset or `0`, skip section 0.

## 0. DevBox (`BOW_SANDBOX_DEVBOX=1`)

- Skip section 1 (boot + all its caveats) — none of it applies in a DevBox.
- Skip section 2 — the user, org and LLM are already seeded.
- The backend and frontend are managed by `bow-stack`; run `bow-stack --help`
  for the available commands (start, stop, restart, etc.). Never start or kill
  backend/frontend processes yourself.
- Playwright browsers are pre-installed in the default location: don't set
  `executablePath` or `PLAYWRIGHT_BROWSERS_PATH`, and never run
  `playwright install` (this overrides the `executablePath` note in section 3).
- Log in as the DevBox admin: `source tools/agent/devbox_env.sh` exports its
  login as `BOW_EMAIL`/`BOW_PASSWORD` (and `BOW_ADMIN_EMAIL`/`BOW_ADMIN_PASSWORD`).
- The database in section 5 is `$BOW_DATABASE_URL` (`$BOW_SQLITE_DB` after
  sourcing `devbox_env.sh`), not `backend/db/app.db`; the backend log is
  `bow-stack logs backend` (`$BOW_WORKSPACE/run/backend.log`).
- Branches: `bow-stack switch <ref>`, not `git checkout`. A fresh database:
  `bow-stack reset-db`, never deleting db files.
- `pytest --db=postgres` and `--db=external` would run against the app
  database here (`TEST_DATABASE_URL` is pre-set to it): see
  `backend/tests/AGENTS.md` before using either. The default `--db=sqlite` is safe.
- Full mapping of setup steps to DevBox equivalents: root `AGENTS.md`, "DevBox".
- Sections 3–6 (driving the UI, agents, verification, iterating) still apply.

## 1. Boot the sandbox

The app targets **Python 3.13** (3.12+ works; a sandbox's default `python` may
be 3.11). `tools/agent/boot_stack.sh` followed by
`cd backend && uv run python ../tools/agent/seed_org.py` does this section and
the next in one go; the manual steps are below.

Backend (FastAPI, port 8000) — sqlite needs `BOW_DATABASE_URL`:

```bash
cd backend
uv sync --frozen --extra dev   # --frozen: never rewrite uv.lock
mkdir -p db
BOW_DATABASE_URL='sqlite:///db/app.db' uv run alembic upgrade head
BOW_DATABASE_URL='sqlite:///db/app.db' uv run python main.py   # run in background, log to a file
# health: curl http://localhost:8000/health  (200; /docs is 404 in dev — not an error)
```

Frontend (Nuxt, port 3000):

```bash
cd frontend && yarn install && yarn dev   # background; ready when /users/sign-up returns 200
```

Caveats:
- The backend runs uvicorn with `--reload` watching the repo; running pytest in parallel creates `db/test_*.db` files that trigger restarts. Fine for a sandbox, but don't be surprised by restart noise in the log.
- In Claude Code remote env, TLS/proxy env vars (`SSL_CERT_FILE`, `HTTPS_PROXY`, `REQUESTS_CA_BUNDLE`) are pre-set and inherited — Anthropic API calls from the backend just work. The API key is in `$ANTHROPIC_KEY`.
- **Pin `BOW_ENCRYPTION_KEY`** (any Fernet key: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`) in the env you start the backend with. Unset, the key is invented per process — every restart/reload makes stored LLM-provider credentials undecryptable ("Agent failed:" with `Failed to decrypt stored payload` in the log) and invalidates every JWT (the auth secret is the same key), so Playwright `storageState` stops working.
- **Set `BOW_CHROMIUM_EXECUTABLE=/opt/pw-browsers/chromium`.** The backend's Playwright expects its own headless-shell download, which isn't in the container; without this the artifact render-validation and thumbnail steps fail silently (`BrowserType.launch: Executable doesn't exist`) and a syntactically broken artifact is persisted as "completed".
- **Run `bash scripts/download-vendor-libs.sh frontend/public/libs` once.** The artifact sandbox loads React/Babel/ECharts/Tailwind from `/libs/*.js`, which the Docker build downloads but a fresh checkout lacks — artifacts stay on "Loading..." with `React is not defined` in the iframe.
- Start the backend from `backend/` with an absolute-or-correct cwd (a relative `sqlite:///db/app.db` is resolved against the process cwd — a backgrounded start from the repo root silently creates a second, empty database).
- Never delete `db/app.db-wal`/`-shm` after a `kill -9`: the WAL holds un-checkpointed rows (users, providers, reports). Kill the whole process tree (uvicorn spawns `multiprocessing` helpers that keep the DB and port 8000 alive: `fuser -k 8000/tcp`), then restart — SQLite replays the WAL itself.
- The frontend's pinned Playwright (locale sweep, `playwright.i18n.config.ts`) looks for `chromium_headless_shell-<rev>/chrome-linux/headless_shell` under `/opt/pw-browsers`, which the container lacks; alias it to the installed browser instead of downloading: `mkdir -p /opt/pw-browsers/chromium_headless_shell-<rev>/chrome-linux && ln -sf /opt/pw-browsers/chromium /opt/pw-browsers/chromium_headless_shell-<rev>/chrome-linux/headless_shell` (the revision is in the error message).
- Uvicorn's `--reload` can hang at "Waiting for background tasks to complete" after the app has served chats; the new worker never starts and health goes to 000. Kill the process tree (`ps -eo pid,cmd | grep backend/.venv/bin/python`, then `fuser -k 8000/tcp`) and start again — do not touch the WAL.
- Nuxt dev pages compile on first hit and `networkidle` never settles (HMR socket); wait on a selector with a long timeout instead. The LLM settings page button is "Add Provider"; provider tiles are `img[alt="<provider> logo"]`; model checkboxes are identified by walking up to the text containing `Model ID:`.

## 2. Seed a user + org + LLM (one-time per fresh DB)

UI flow (Playwright): `/users/sign-up` has `#name`, `#email`, `#password` + `button[type=submit]`. Registration auto-logs-in and lands on `/onboarding` (org "Main Org" is auto-created for the first user).

**LLM setup — do it in `/settings/models`, not onboarding** (the onboarding LLM form is fiddly and marks the step done even if no models were saved):
1. All non-onboarding pages redirect to `/onboarding` until it's completed or dismissed; dismiss by clicking "Skip onboarding" on `/onboarding` (bottom of card) — after that settings pages render.
2. `/settings/models` → "Integrate Models" → "New Provider" → click `img[alt="anthropic logo"]` (provider tiles are images, no text).
3. Fill provider name (placeholder mentions "provider name") — must be unique **including soft-deleted providers** (409 otherwise; use e.g. `Anthropic-Haiku`).
4. Fill the API key input (the empty input with no placeholder) with `$ANTHROPIC_KEY`.
5. Model checkboxes carry no accessible label — resolve each checkbox's model by walking up ancestors until `innerText` contains `"Model ID:"`. For cheap tests keep ONLY "Claude 4.5 Haiku" checked (a single enabled model becomes both default and small-default automatically).
6. "Test Connection" should show "Successfully connected to LLM", then "Save Provider".
7. Verify in DB: `llm_models` has exactly the expected row with `is_enabled=1, is_default=1`.

## 3. Drive the chat UI

- The message input is `[contenteditable="true"]` (MentionInput), NOT a textarea.
- File attach: click the paperclip `button:has([class*="paper-clip"])` → a UModal opens with a hidden `input[type="file"]` (multiple) — `setInputFiles()` works on it. Wait for per-file check icons before closing.
- Close the modal by clicking the page background (`page.mouse.click(60,60)`), NOT Escape (Escape can eat the draft).
- Submit gating (`canSubmit`): needs non-empty text AND (a data source attached OR ≥1 uploaded file) AND no upload in flight AND a selected model. The draft (files + text) does NOT survive a page reload — do attach+type+send in one page session.
- Send = the last `button[class*="rounded-full"]`; Enter alone does not submit reliably.
- On send the URL becomes `/sessions/{report_id}` — grab the id for DB checks. Wait for completion by polling for absence of `[data-testid="stop-button"]` and "Thinking" text.

Playwright setup (scratchpad, not the repo): `npm install playwright`, launch with `executablePath: '/opt/pw-browsers/chromium'`. Reuse login via `storageState`. Log every `/api/` response with `page.on('response')` into a jsonl file — that's your HTTP-layer verification. Screenshot every step; read screenshots to adapt selectors instead of guessing.

## 4. Agents (data sources) and their file libraries — API is fine for setup

Auth for direct API calls: the JWT is in the `auth.token` cookie (see Playwright `state.json`); send `Authorization: Bearer <jwt>` + `X-Organization-Id: <org id from GET /api/organizations>`.

- Create a files agent: `POST /api/data_sources` with `{name, type: "network_dir", config: {root_path: "<abs dir>"}, credentials: {auth_type: "none"}, auth_policy: "system_only"}`.
- Upload to its library: `POST /api/data_sources/{id}/files` (multipart field `file`).
- A NEW report created after this snapshots the agent's files into `report.files` (report_service).

## 5. Verify at the lower layers

DB (sqlite): `backend/db/app.db` — key tables: `completions` (role/status + `completion` JSON with content), `files`, `report_file_association` (has `completion_id` for turn attribution), `data_source_file_association`, `llm_models`, `reports`.

Backend log: `context_hub` INFO lines show prime_static/refresh_warm timings; `httpx` lines show real `POST https://api.anthropic.com/v1/messages` calls and status.

Context internals against real rows — import the app's full mapper registry via `import main`, then run any builder directly (run from `backend/` with `BOW_DATABASE_URL` set):

```python
import main  # registers all SQLAlchemy mappers; safe, uvicorn only runs under __main__
# ... create async sqlite session, load Report with selectinload(files, data_sources),
# run e.g. FilesContextBuilder(db, org, report).build() and inspect/render the section
```

This is the highest-signal check for context changes: it shows exactly what the planner would see for that report.

## 5b. Outbound email (SMTP)

System email resolves per organization: **org SMTP** (`OrganizationSettings.config.smtp`,
set on `/settings/smtp`) → **global bow-config SMTP** (`settings.email_client`).
To prove *which* transport carried a message you need two local relays on
different ports — with one sink the two are indistinguishable, which is how org
SMTP came to be silently bypassed for invites and shares.

```python
# aiosmtpd is already a dev dependency; see backend/email_sandbox/relay.py
org    = Controller(Recorder("org"),    hostname="127.0.0.1", port=2526,
                    authenticator=auth("user", "pw"), auth_required=True,
                    auth_require_tls=False)     # the org's own relay
glob   = Controller(Recorder("global"), hostname="127.0.0.1", port=2527)
```

Point the **global** SMTP at port 2527 by copying `configs/bow-config.dev.yaml`,
rewriting `smtp_settings` (`use_credentials: false`, `use_tls: false`), and
booting with `BOW_CONFIG_PATH=/abs/path/to/your.yaml`. Configure the **org**
relay (port 2526) through the real settings UI. Then every assertion is
mechanical: *the invite landed in `org.jsonl` and `global.jsonl` is empty.*

- **Never set `BOW_EMAIL_SMTP_OVERRIDE_HOST` for this.** It rewrites whatever
  host is configured to a local sink, so a nonsense hostname "succeeds" and the
  run proves nothing about the host the admin typed.
- `MAIL_FROM` is validated by fastapi-mail: reserved TLDs (`.test`, `.invalid`)
  make the app fail to boot. Use `.example.com`.
- **Outbound SMTP is blocked in this container** (only HTTPS egress via the agent
  proxy), so a real provider such as Resend times out at connect. To exercise the
  STARTTLS + `AUTH LOGIN` path a hosted provider uses, run a third local relay
  with a self-signed cert (`openssl req -x509 -newkey rsa:2048 -nodes -subj
  /CN=localhost`), `auth_require_tls=True`, `require_starttls=True`, and turn
  *Validate TLS certificates* off in the UI.
- Paths worth asserting, all of which must reach the org relay: the settings
  page's **Save & send test email**, member invites (`/settings/members`),
  password reset (`/users/forgot-password`, signed *out* — a signed-in context
  redirects away), report shares (`POST /api/reports/{id}/notify`), and the
  welcome email sent at sign-up.
- API calls from `page.evaluate` must use **relative** `/api/...` URLs (the Nuxt
  dev server proxies; hitting `:8000` directly is blocked by CORS) and an
  `Authorization: Bearer <auth.token cookie>` header.

## 6. Iterate

Small numbered Playwright scripts (01_signup.js, 02_login.js, ...) beat one monolith: each failure is cheap to rerun, and `storageState` carries the session between them. When a selector fails: screenshot, read it, fix, rerun.

## 7. Write it up as a feedback-loop report

When the loop was built for a bug or a fix, record it so anyone can re-run it:
put the full report in a Linear document in the team's "Feedback loops" folder, and
a short version (symptom, root cause, test, before/after result) in the PR
description. Without Linear, the PR description (or your reply when there is no PR)
holds the report. Never commit report files, run output or screenshots, not even
temporarily: the repo is public and its history keeps them. The regression test is
what stays in the repo.

1. **Reproduce first.** Never fix a bug you haven't watched fail. Write the
   smallest deterministic reproduction (a pytest test, a Playwright spec, or a
   static harness) that fails on current code for the reported reason.
2. **Isolate the root cause** and cite it as `file.py:line` references.
3. **Fix**, re-run the same loop, and show the observed output flipping.
4. **Write the report** from this template:

The reproduction is usually a test. Tests run on SQLite by default, and the
autouse `run_migrations` fixture gives each one a migrated database
(`backend/tests/conftest.py`); `--db=postgres` is the testcontainers leg and
`--db=external` is for when Docker is unavailable (but see the DevBox note in
section 0).

```markdown
# Feedback Loop — <symptom, quoted from the report>

One-paragraph statement of the reported behavior and the claim being validated.

## Root cause (validated)
What actually breaks, citing file:line. Distinguish validated facts from hypotheses.

## Loop A — deterministic reproduction (no external services)
Exact commands + the observed FAIL output. Stub external boundaries (LLMs,
OAuth providers, ODBC) — the loop must run in a clean sandbox.

## Loop B — live confirmation (optional, real credentials)
Only when the premise itself needs a real third party. Secrets via env vars
only — never commit them, never echo them into logs or docs.

## The fix
What changed and where. Re-run Loop A output showing the flip to PASS.

## What this proves / regression notes
What the loop demonstrates; any pre-existing unrelated failures you hit
(verify they reproduce with your change stashed before calling them unrelated).
```

Rules for the report:

- **Loop A must be self-contained** — seeded data, stubbed boundaries, no live
  credentials. Loop B is the exception, not the default.
- **Secrets: env vars only.** Never in the report, the repo, or command output.
- The reproduction test should survive as a regression test — follow
  `backend/tests/AGENTS.md`: assert the general invariant, not the one magic
  scenario that happened to be reported.
- If the change affects UI/UX, the loop must include before/after evidence —
  invoke the **ui-evidence** skill.
