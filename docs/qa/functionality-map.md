# Functionality map

Living inventory of user-facing flows (see `docs/qa/README.md`). Seeded
2026-08-04 by a change-scoped QA pass over the **Settings → LLM (models)**
area; other areas are enumerated at the screen level only and still need
their flow rows filled in by a future full pass.

## Settings → LLM (models page)

Routes: `/settings/models` (meta permissions: `manage_llm`).
API: `backend/app/routes/llm.py` (`/api/llm/*`).
Guards: `frontend/middleware/permissions.global.ts` (org-perm gate),
`onboarding` redirect until dismissed.
Automated coverage: `backend/tests/e2e/rbac/test_rbac_llm_models.py` (API-level
RBAC), `frontend/tests/onboarding/onboarding-wizard.spec.ts` (onboarding LLM
step only — the settings page itself has no Playwright spec).

| Area | Flow | Route(s) | API | Automated coverage | Last QA | Status |
|------|------|----------|-----|--------------------|---------|--------|
| Model training | Connect Tinker, choose a harness in chat, review tool examples, train, compare, download and remove the agent assignment | /settings/models?tab=training, /reports/{id}, /agents/chart | /api/model-training | test_step_models.py, test_chat_model_training.py | 2026-12-26 | PASS |
| LLM | Add a provider (Add Provider → New Provider step → test connection → save) and its models appear | /settings/models | POST /api/llm/providers, POST /api/llm/test_connection | none (UI) | 2026-08-04 | PASS |
| LLM | Provider chip filters the model list; gear opens provider settings (key/URL/models/danger zone) | /settings/models | GET /api/llm/providers, PUT /api/llm/providers/{id} | none | 2026-08-04 | PASS |
| LLM | Add a model to an existing provider (Add Model: provider icon select, model id, vision/image-gen/context/cost) and it appears in the list | /settings/models | POST /api/llm/models | none | 2026-08-04 | PASS |
| LLM | Duplicate model id is rejected with a visible error and the modal stays open | /settings/models | POST /api/llm/models (409) | none | 2026-08-04 | PASS |
| LLM | Open model card (row click or Actions → Model Settings), edit context/cost, save; values persist | /settings/models | POST /api/llm/models/{id}/set_context_window, /pricing | none | 2026-08-04 | PASS |
| LLM | Toggle enabled/vision/image-gen from the model card; default model's enabled + image-gen toggles are blocked with explanation | /settings/models | POST /api/llm/models/{id}/toggle, /toggle_vision, /toggle_image_generation | none | 2026-08-04 | PASS (image-gen block added this pass) |
| LLM | Make default / make small default from Actions; badges move | /settings/models | POST /api/llm/models/{id}/set_default | test_rbac_llm_models (API) | 2026-08-04 | PASS |
| LLM | Delete a model (Actions → Delete → confirm, or card → Delete → inline confirm); row disappears; default model cannot be deleted | /settings/models | DELETE /api/llm/models/{id} | none | 2026-08-04 | PASS |
| LLM | Delete a provider from Danger Zone; its chip and models disappear; blocked while it holds the default model | /settings/models | DELETE /api/llm/providers/{id} | none | 2026-08-04 | PASS |
| LLM | Auto router toggle shows Routing column, seeds hints, guidance editable per model | /settings/models | PUT /api/organization/settings, POST /api/llm/models/{id}/routing_hint | none | 2026-08-04 | PASS |
| LLM | LLM fallback toggle shows Fallback column + chain; priorities editable | /settings/models | POST /api/llm/fallback_order | none | 2026-08-04 | PASS |
| LLM | Member (no manage_llm) is redirected away from /settings/models | /settings/models | — | none | 2026-08-04 | PASS |
| LLM | Per-model access modal opens from Access column (EE) | /settings/models | GET/POST /api/llm/models/{id}/access | test_rbac_llm_models (API) | 2026-08-04 | PASS (modal open only; grant editing not exercised) |

## Other areas (screens enumerated, flows not yet mapped)

## LDAP and delegated SQL (change-scoped pass)

Mapped from `users/sign-in.vue`, `settings/identity-provider.vue`, the connection
router, and LDAP admin routes. Auth middleware requires verified sessions;
permissions middleware gates admin screens; onboarding redirects apply to
admins, not newly provisioned ordinary members. These rows are not claims that
the UI has passed: client-only network probes do not exercise them.

| Area | Flow | Route(s) | API | Automated coverage | Last QA | Status |
|------|------|----------|-----|--------------------|---------|--------|
| LDAP | Directory member signs in and enters the configured organization | /users/sign-in | POST /api/auth/jwt/login; GET /api/users/whoami | test_ldap_auth_security.py; real AD password-form logins for two members | 2026-09-06 | Pass, browser |
| LDAP | Admin tests directory and previews/synchronizes groups | /settings/identity-provider | /api/enterprise/ldap/test-connection; /sync/preview; /sync | test_ldap.py; test_ldap_sync_security.py | — | Pending live UI |
| SQL | Member uses trusted directory identity without entering another principal | connection credentials form | /api/connections/{id}/my-credentials | test_ldap_identity_security.py; Kerberos overlay tests | — | Pending live UI |
| SQL | Each member prompts for an identity/constant query and receives their own SQL identity | /reports/[id] | report/completion routes and connection resolver | Real LLM/create_data; SQL identity and KERBEROS verified in stored and visible tables; reader cold-schema pass | 2026-09-06 | Pass, browser/LLM; no table contents read |
| SQL | Concurrent first viewer runs retain identity and do not race on result insertion | /reports/[id] | POST /api/queries/{id}/run | Live 12-request cold-cache test, two identities; SQLite/PostgreSQL endpoint regression | 2026-09-06 | Pass, API |
| SQL | Restricted table stays inaccessible to the reader | /reports/[id] | completion/query execution | Live SQL permission denial only | — | Pending browser/LLM |
| LDAP | Revoked directory access invalidates an existing session | /users/sign-in; authenticated pages | JWT session validation | Real AD reader disable: existing JWT 401, analyst 200; reader restored | 2026-09-06 | Pass, live API; UI redirect not asserted |

From `frontend/pages/**`: home/reports (`/`, `/reports/[id]`), agents
(`/agents/**`), dashboards, automations (`/automations`, scheduled prompts),
prompts, queries, monitoring, projects, settings (access/members, AI settings,
PII, general, channels, audit, identity provider, SMTP, license,
instructions, integrations), onboarding wizard (`/onboarding/**`), auth
(`/users/sign-in`, `/users/sign-up`, verify), share links (`/r/`, `/c/`).
A future full QA pass should expand these into behavioral flow rows.

## Artifact resources (opt-in)

| Area | Flow | Routes | API | Automated coverage | Last QA | Status |
|---|---|---|---|---|---|---|
| Artifacts | Existing saved artifact renders and responds to controls | `/reports/:id`, `/r/:id` | Existing artifact/data APIs | Legacy artifact regressions; `legacy-browser.mjs` | 2026-10-02 | Passed before/after browser and targeted regressions |
| Artifact data | Save a record in generated UI and read it after refresh | `/reports/:id` | `/artifacts/:id/runtime/collections/:resource/records` | Resource API tests; `interactions.mjs` | 2026-10-02 | Passed SQLite + browser |
| Artifact files | Upload a private file, authorize delivery and reject unsafe deletion | `/reports/:id` | `/artifacts/:id/runtime/files/*` | Resource API tests; `interactions.mjs` | 2026-10-02 | Passed PostgreSQL + browser |
| Artifact AI | Stream an approved operation and explicitly save its result | `/reports/:id` | `/artifacts/:id/runtime/ai/:operation/stream` | Controlled-provider API/browser tests, cancellation and revocation | 2026-10-02 | Controlled provider passed; real models pending |
| Shared artifacts | Anonymous reader sees published rows and no drafts/edit controls | `/r/:id` | Existing sharing + scoped records | Resource policy tests; `public-blog.mjs` | 2026-10-02 | Passed |
| Inspection | Browse schemas/records and inspect view counts without editing | Artifact dialog | Runtime read APIs + `/analytics` | Resource API tests; screenshots | 2026-10-02 | Passed; Hebrew checked |
| Publication | Pin shared UI while preserving resource data and UI history | Authoring tools | `/artifacts/:id/runtime/publication` | Resource API tests | 2026-10-02 | Passed PostgreSQL |

## Shared folders in Knowledge Explorer

| Area | Flow | Route | API | Automated coverage | Last QA | Result |
|---|---|---|---|---|---|---|
| Roles | Add a searchable folder path, choose Can query or Can manage, save and reopen | /settings/members?tab=roles | /api/organizations/{id}/roles | shared-folders.spec.ts | 2026-11-14 | Verified in Chromium |
| Agents | Drag an agent to a nested folder or organization root and preview access | /agents | /api/folders/items/agent/{id}/placement | shared-folders.spec.ts | 2026-11-14 | Real pointer drag and persisted destination |
| Completions | Resolve the current folder scope and focus across 300 agents | /reports/{id} | /api/reports/{id}/completions | test_agent_folders.py | 2026-11-14 | Captured actual planner prompts at the model boundary |
| Agents | Create, rename, move, browse and share a folder | /agents | /api/folders | test_agent_folders.py and shared-folders.spec.ts | 2026-11-14 | Exercised with admin, Can query and Can manage |
| Reporting | Select a folder as report scope and retain explicit agent pins on legacy reports | /reports/new | /api/reports | test_agent_folders.py and agent-scope.spec.ts | 2026-11-14 | Selector, API round-trip and runtime roster checked |
| Evals | Run a case on an inherited agent | /evals/runs/[id] | /api/tests/runs | test_rbac_evals.py and run-evals-modal.spec.ts | 2026-11-14 | Live group Manager run passed, Viewer denied |
