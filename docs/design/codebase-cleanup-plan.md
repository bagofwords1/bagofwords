# BoW codebase cleanup and simplification plan

**Status:** ACTIVE, approved 2026-12-15; every scheduled step is done or closed; #2232 merged on 2026-12-21 · **Baseline:** `main` @ `b78279894`, measured 2026-12-15
**Progress:** 68 / 82 steps done, 14 more closed without a change (`⊘`, reason in each row), 0 open · **PRs:** #2194 (steps 1–36, merged 2026-12-19) #2232 (remaining steps, merged 2026-12-21) and the lint workflow on `claude/lint-ci` (see "Pull requests") · **Open decisions:** D1, D5 (see "Decisions needed")

> This file is the single tracker for the cleanup: every step updates its own row in the
> same PR that does the work.
>
> **Where the work is:** steps 1–36 were merged to `main` on 2026-12-19 as #2194 (the PR
> numbers on those rows are the original per-step PRs, closed in its favour). Everything after
> that is on one branch, `claude/cleanup-remaining-steps`, in one PR, #2232, one commit per step.

## Context

The codebase has grown fast (backend `app/` ≈ 553k LOC in 1,481 files; frontend ≈ 205k LOC)
with very heavy parallel work (414 remote branches active in the last month) and **no lint,
format or typecheck gate in CI**. The result, measured by a read-only survey:

| Area | Finding |
|---|---|
| Backend unused code | 620 unused imports, 109 unused variables, 31 redefinitions (ruff F401/F841/F811) |
| Backend latent bugs | 28 undefined-name sites (F821); at least 2 are real `NameError`s on error paths |
| Backend dead modules | unused `Planner` v1 (764 LOC), 2 unregistered data source clients, 2 inactive tools, ~35 never-imported modules (~5.5k LOC), empty files and shims |
| Backend duplication | 69 groups of identical function bodies; `_now`/`_utcnow` in 13 files, `_env_int` in 7, `_audit` in 11, text clippers in 22, identical `get_tables` in 8 SQL clients, `azure_client` ≈ copy of `openai_client` |
| Backend tests | ~220 copies of an auth-header helper, 112 `_run`, 144 `generate_df` |
| Frontend unused code | 9 unreferenced components, 11 dead exports, 33+ unused imports, 6 unused dependencies, 7 undeclared ones, 776 KB unused images |
| Frontend duplication | `formatDate` re-implemented in 28 files, `formatDuration` 17, `formatBytes` 9, `timeAgo` 6, clipboard in 40, debounce in 24; 5 integration modals, 7 console charts and 2 instruction-create components repeat structure |
| Repo hygiene | duplicate workflow, stale root config, stray dirs (`documents/`, `audit/`, `sbom/`), 75 one-off `backend/scripts`, doc drift in `AGENTS.md` |

Intended outcome: less code, one implementation per concept, and a small set of CI checks
that stops the cleaned-up categories from growing back.

## Guardrails (apply to every step)

1. **Behaviour-preserving.** A cleanup step changes no user-visible behaviour. Bugs found on
   the way (P0.3, P0.4) are fixed in their own PRs, never mixed into a refactor.
2. **One step = one commit, one PR for the batch** (decided 2026-12-16 and again 2026-12-20:
   42 small PRs proved harder to manage and review than one). Each step is its own commit on a
   single branch; do not open a PR per step. Target ≤ ~400 changed lines or one directory. Split further
   rather than grow a PR.
3. **Merge fast, avoid hot files.** These files change daily; touch them only in a dedicated,
   minimal PR and rebase right before merge: `backend/app/ai/agent_v2.py`,
   `services/data_source_service.py`, `services/connection_service.py`,
   `services/report_service.py`, `frontend/pages/reports/[id]/index.vue`,
   `components/KnowledgeExplorer.vue`, `components/dashboard/ArtifactFrame.vue`,
   `components/prompt/PromptBoxV2.vue`. Never touch `locales/*.json`, `CHANGELOG.md`, `VERSION`.
4. **No mass reformat.** `ruff format` would rewrite 1,328 of 1,481 backend files and conflict
   with every open branch (see D1).
5. **Re-verify before deleting.** Survey lists are a snapshot. Before removing anything, grep
   again for the name, for string/dynamic references, and check the discovery mechanisms:
   tools are auto-imported by `pkgutil` (`ai/tools/implementations/__init__.py`), data source
   clients resolve by `{type}_client` name, Nuxt components by path-derived name
   (`frontend/.nuxt/components.d.ts`), icons by runtime-built path.
6. **Never touch** `backend/alembic/versions/**` or `tests/fixtures/released_migrations`.
7. **Reuse before adding.** A shared helper goes into an existing module when one fits
   (`backend/app/utils/`, `frontend/composables/useFormatDate.ts`, `useRelativeTime`,
   `useErrorMessage`, `utils/fileTree.ts`); a new module only when none does.
   Since D11 there is one formatter per kind of value in the frontend: `useFormatDuration`,
   `useFormatDate` (`formatDate` / `formatDateTime`), `formatBytes`, `useRelativeTime`,
   `useFormatNumber`, `truncateText`. Do not write a local one.

## Per-step procedure

1. Set the step's row to `◐` and branch `claude/cleanup-<ID>-<slug>` from fresh `main`.
2. Re-measure the step's scope (command in the phase's "Method") and note the number.
3. Make the change. Keep to the step's scope.
4. Run the verification set for the side touched (below).
5. Open the PR: title `refactor(<scope>): <outcome>` (`chore`/`test`/`ci` where apt), body per
   `.agents/templates/PR_DESCRIPTION_STANDARD.md` (`.claude/templates/` until #2179 merges). Pure refactors need **no** CHANGELOG/VERSION
   change. Frontend PRs under `pages|components|layouts|assets` either state "zero visual
   effect" or carry before/after screenshots per the `ui-evidence` skill.
6. In the same PR, update this file: status `☑`, PR number, one-line note with the measured
   before → after, bump the Progress counter, append to the Progress log.

**Status legend:** `☐` todo · `◐` in progress · `☑` done · `⊘` skipped (reason in Notes) · `⏸` blocked on a decision

## Verification set

DevBox (`BOW_SANDBOX_DEVBOX=1`): the stack is already running; use `bow-stack`, never start
processes or re-sync the venv. The DevBox venv is on `PATH`, so the invocation is plain
`python -m pytest` / `ruff` from `backend/` with `TESTING=true ENVIRONMENT=production` (the
env the CI unit job sets); exact commands are in Appendix A.

| Side | Commands |
|---|---|
| Backend, always | `ruff check --select F401,F811,F841,F821 --no-fix <touched paths>` · `pytest tests/unit -n 4 --db=sqlite` (≈7 min) · `bow-stack status` healthy after reload |
| Backend, targeted | `pytest tests/e2e/<area> -m e2e --db=sqlite` for the area touched (always pass a path) |
| Frontend, always | `node --test --test-concurrency=4 tests/unit/*.mjs` · `yarn build` (check only, do not serve) · load the touched pages on `http://localhost:3000` with the DevBox admin, no console errors |
| Compare | Failures are judged against the P0.2 baseline, not against zero (backend unit tests are `continue-on-error` in CI today) |

---

## Phase 0 — Setup and safety net

| ID | Step | Status | PR | Notes |
|---|---|---|---|---|
| P0.1 | Copy this plan to `docs/design/codebase-cleanup-plan.md`; set Status to ACTIVE | ☑ | #2163 | Plan stored in repo |
| P0.2 | Record baselines in an appendix of the plan: ruff counts per directory, backend unit + frontend unit pass/fail lists on `main`, `yarn build` result, exact test commands that work in the DevBox | ☑ | #2163 | See "Appendix A". Backend unit: 44 failed / 43,492 passed; frontend unit 252 / 252; `yarn build` ok |
| P0.3 | Triage all 28 F821 undefined names. Fix the real ones with a test each: `services/report_service.py:5002` (`logging`), `ai/tools/implementations/create_data.py:2071` (`ToolErrorEvent`); check `llm_service.py:2224`, `agent_reliability_service.py:695`, `external_platform_service.py:926`, `routes/connection.py:2357`. `fix(...)` PR; CHANGELOG per `release-notes` skill if user-facing | ☑ | #2142 | 28 F821 triaged: 6 real bugs fixed with 13 test cases, 22 are unimported names in annotations (no runtime error) and remain for a later step. F821 28 → 22 |
| P0.4 | Check at runtime whether `<DocFileEmbed>` in `components/dashboard/DocViewer.vue:12,28` resolves (registered name is `DashboardDocFileEmbed`). Fix with UI evidence if broken | ☑ | #2141 | Confirmed broken at runtime (`Failed to resolve component: DocFileEmbed`): images in shared and exported documents rendered nothing. Fixed by importing the component; before/after in the PR |

## Phase 1 — Backend: unused imports, variables, redefinitions

**Method.** Per directory: `ruff check --select F401,F811 --fix app/<dir> --exclude '**/__init__.py'`,
then review the diff. Rules:
- `__init__.py` (48 hits) is handled by hand: keep intentional re-exports and make them explicit
  (`__all__` or `import x as x`); `ai/tools/schemas/__init__.py` has 33 of them.
- `app/models/**`: imports can exist only to register SQLAlchemy mappers. Keep any model import
  whose removal changes mapper configuration; mark it `# noqa: F401` with a reason.
- F841 is never auto-fixed: the right-hand side may have side effects. Keep the call, drop the name.
- F811: remove the redundant local re-import, keep the module-level one.

| ID | Step (baseline findings) | Status | PR | Notes |
|---|---|---|---|---|
| P1.1 | `app/core`, `app/ee`, `app/data_sources` (51) | ☑ | #2150 | 43 → 15. Eleven connector clients keep their unused imports (`client_profiles.py` cites `file:line` in them and a test checks the citations); `_graph_throttle.py` is left to #2165 |
| P1.2 | `app/schemas` (54) | ☑ | #2151 | 54 → 0. One duplicated pydantic `Config` removed by hand |
| P1.3 | `app/models` (76), mapper-import rule above | ☑ | #2152 | 75 → 0. 9 imports of other model modules kept with `noqa`; each was tested by removing it alone, and its comment names the models it keeps loaded |
| P1.4 | `app/routes` (108) | ☑ | #2153 | 88 → 0. 1 import kept: `app/dependencies.py` resolves `get_current_organization` lazily, and that lookup is what loads 36 model modules for `bow_settings.py` |
| P1.5 | `app/ai` except `agent_v2.py` and `tools/schemas/__init__.py` (≈165) | ☑ | #2154 | 115 → 5. `create_widget.py` left alone: it fails to import today, and removing its unused import would register a dormant tool (see P2.5). `planner.py` left to #2173 |
| P1.6 | `app/ai/tools/schemas/__init__.py` explicit re-exports (33) | ☑ | #2155 | 48 → 3 across `app/ai` package `__init__.py` files, via `__all__` (the planner package is set by #2173). Adds 33 names to what `app.ai.tools` star-imports; removes none |
| P1.7 | `app/services` A–L except hot files (≈110) | ☑ | #2156 | 113 → 0 in scope. 4 imports kept with `noqa`. The two hot files were in this PR by mistake until review and are out |
| P1.8 | `app/services` M–Z except hot files (≈100) | ☑ | #2157 | 91 → 3. 4 imports kept with `noqa`. Generated `sandboxd_proto/*_pb2*.py` left alone (their imports are load-bearing). `report_service.py` was in this PR by mistake until review and is out |
| P1.9 | Hot files, one tiny PR each: `agent_v2.py`, `data_source_service.py`, `connection_service.py`, `report_service.py` | ☑ | #2167, #2168, #2169, #2170 | 8, 11, 9 and 4 findings → 0, one file per PR. `agent_v2` keeps one alias a unit test imports from it |
| P1.10 | All F841 unused variables (109), by hand | ☑ | #2232 | 102 findings → 5. Outside the hot files: 28 `x = await f()` keep the call and drop the name, 63 assignments from an expression that calls nothing (or only pure helpers) are deleted, 7 `except … as e` lose the name, 11 sites by hand. `data_source_service.py` has its own commit. Left on purpose: 3 in `agent_v2.py` (two read ORM relationships, one calls the context hub) and 2 database queries whose result is never read (`ee/ldap/sync_service.py:444`, `models/completion_block.py:610`), which are the owners' call. A deleted computation can no longer raise: in `coder.py` and `create_data.py` a failing `render()` of a section nobody reads no longer aborts the prompt build |
| P1.11 | `backend/tests`: same F401/F811 pass, by sub-suite | ☑ | #2171, #2172 | `tests/unit` 94 → 0 (2 fixture imports kept); e2e and shared helpers 65 removed, 25 kept (fixtures, models, `from main import app` for its side effect). Every `conftest.py` skipped; F811 not touched; `tests/{contracts,load,prompts,training}` not done |
| P1.12 | Ratchet: add a CI job running `ruff check --select F401,F811,F841,F821 app` (D6: yes) | ☑ | #2194 (config), `claude/lint-ci` (workflow) | `backend/ruff-gate.toml`: F401, F811, F821 with a commented exception list; passes on #2194. **No workflow runs it yet, by decision (2026-12-16):** the YAML is in #2186's description. F841 and `backend/tests` are not covered **Update 2026-12-20 (#2232):** the exception list is down to the generated protobuf files (the 11 line-cited clients are clean, citations re-pointed by `tools/agent/repoint_client_citations.py`); F841 is at 5, all deliberate (P1.10), so it could join the gate with those five marked. **2026-12-21:** now 6, the sixth is `as refused` in `artifact_resource_service.py`, restored on purpose (`d353a9657`) **Done 2026-12-22:** `.github/workflows/lint.yml` runs both lints on every pull request and on `main`: `backend-ruff-gate` (`ruff check --config ruff-gate.toml app`) and `frontend-eslint-unused` (`yarn lint`). Both pass on `main` @ `f251a9b83` and each fails on a planted finding. F841 and `backend/tests` are still not covered |

## Phase 2 — Backend: dead code

**Method.** Per candidate: grep the module path and every public name across `backend/`,
`tools/`, `docs/`, `k8s/`, `deploy/`; check dynamic discovery (guardrail 5) and subprocess
entry points (`*_worker.py`); delete; run unit tests plus the e2e path of the owning area.
Tests that exist only to exercise a deleted module are deleted in the same PR; a test that
also covers live behaviour is kept and repointed. List every removed test file in the PR body.

| ID | Step | Status | PR | Notes |
|---|---|---|---|---|
| P2.1 | Delete empty files and pure shims: `ai/agent.py`, `ai/agents/router.py`, `schemas/application_schema.py`, `services/git_repository_service.py` | ☑ | #2146 | 4 files (3 empty). Same import results as `main` |
| P2.2 | Delete stray root scripts `backend/repro_dup_schedule.py`, `backend/bow-eval.py` | ☑ | #2147 | Both conditions in `tests/evals/PLAN.md` for deleting `bow-eval.py` hold |
| P2.3 | Delete `ai/agents/planner/planner.py` (`Planner` v1, never instantiated) and its re-export | ☑ | #2173 | 764 lines; the package `__init__` gets `__all__ = ["PlannerV2", "PlannerV3"]` |
| P2.4 | Delete `data_sources/clients/gcp_client.py` and `google_analytics_client.py` after confirming no registry type maps to them | ☑ | #2174 | No registry type; both modules fail to import on `main` |
| P2.5 | Delete inactive tools `create_widget.py`, `create_dashboard.py` after confirming stored tool executions still render (frontend keeps `CreateWidgetTool.vue`) | ☑ | #2232 | `create_widget.py` deleted: it never registered (import error), so nothing changes; 108 tools before and after. `create_dashboard.py` kept on purpose: it is registered (inactive), listed in the AI-settings tool list, and `agent_v2` still branches on its name |
| P2.6 | Remove deprecated `CodeExecutionManager` shim (`code_execution.py:2401`), migrate its single caller | ☑ | #2232 | The shim had no caller left; removed |
| P2.7 | Never-imported non-tool modules, verify then delete in one PR: `schemas/dbt_config_schema.py`, `schemas/completion_block_schema.py`, `schemas/llm_usage_schema.py`, `services/agent/tool_execution_service.py`, `services/agent/plan_decision_service.py`, `ai/runner/errors.py`, `ai/context/persisted_summary.py`, `ai/context/data_preview.py` | ☑ | #2232 | All eight deleted; no importer by module path, relative import or package import. Every module under `app/` imports (0 failures) |
| P2.8 | Never-imported tool implementations (~20): for each, confirm `is_active`/catalog status; delete only the inactive ones | ☑ | #2232 | Nothing to delete. Of 121 files in `tools/implementations`, 108 register a tool and only `create_dashboard` is inactive (see P2.5); the 22 files without a tool class are helpers with 1–42 importers each |
| P2.9 | Make tool auto-import failures visible: `ai/tools/implementations/__init__.py` swallows `Exception` silently; log the failure (no behaviour change otherwise) | ☑ | #2175 | Warning names the module and error; 111 tools before and after. The test breaks the first module in discovery order and checks every later one is still imported. `create_widget` now logs one warning per start until P2.5 |
| P2.10 | Run `vulture` (via `uvx`, not added to deps) at 80% confidence on `app/`; triage into a follow-up list in this file | ☑ | #2232 | 32 findings at 80% confidence; triaged in Appendix C. 4 are real dead code, the rest are required callback parameters or known keeps |
| P2.11 | Decouple `PromptBuilderV3` from deprecated `PromptBuilder` (move shared pieces into v3 or a base) (D2: yes) | ☑ | #2183 | Seven helpers and two constants moved unchanged to `prompt_parts.py` (`PromptParts`); syntax-tree identical |
| P2.12 | Remove `planner_v2.py`, `prompt_builder.py` and the `BOW_PLANNER=v2` branch (D2: yes) | ☑ | #2184 | Contains #2183 and #2173. The knowledge harness already used `PlannerV3`, so v2 was reachable only through the env switch. `BOW_PLANNER=v2` now logs a warning instead of being ignored silently. Legacy-only test cases removed, listed in the PR |
| P2.13 | Triage the ~61 app modules imported only by tests: confirm each is unreachable at runtime (guardrail 5), then delete module and its tests together, one PR per package. Modules reached by `pkgutil`/registry name are live and stay | ☑ | #2232 | Re-measured: 134 modules have no importer in `app/`, 129 of them in packages loaded by name (tools, clients, routes). Of the other 5: two sandbox drivers are loaded by name, `org_scope_inventory` is a guard's data, `artifact_maintenance` is a scheduler entry point; `agent_execution_service` was test-only and is deleted |

## Phase 3 — Backend: unify duplicated helpers

**Method.** Start each step by re-running the identical-body scan (script saved to
`tools/agent/find_duplicate_functions.py` in P3.1) and diffing the near-duplicates. Pick the
most complete copy as canonical, move it to the shared home, replace the others with imports,
delete the local definitions. Where bodies differ, keep behaviour: either parametrise or leave
that copy alone and note it. Every shared helper introduced here ships with a unit test in
`tests/unit` covering the behaviours of the copies it replaces (written before the call sites
are migrated, so it pins the contract).

| ID | Step | Status | PR | Notes |
|---|---|---|---|---|
| P3.1 | Commit the duplicate-function scan script; record the group count (baseline 69) | ☑ | #2164 | 83 groups (182 functions) at the script's default `--min-nodes 25`; 45 at 40, 130 at 15 (generated `*_pb2*` stubs skipped). This replaces the unreproducible 69 |
| P3.2 | Time helpers: one `utcnow`/`naive_utc` in `app/utils` replacing `_now` (9 files), `_utcnow` (4), `_naive_utc` (5). Raw `datetime.utcnow()` calls (515) stay out of scope | ⊘ |  | Not real duplication. `_now` (7 identical) and `_utcnow` (3 identical) are two-line functions that exist as per-module test seams (tests patch `checkin_service._utcnow`, `usage_policy_service._utcnow`, `whatsapp_typing._now` by name); an alias import saves one line per module and removes nothing. The 6 `_naive_utc` bodies all differ |
| P3.3 | Env helpers: one `env_int`/`env_float` replacing 7 + 4 copies (`trino_client.py:137`, `schema_discovery.py:56`, `_graph_throttle.py`, `repo_cache.py`, `connection_status_sweep.py`, `dashboard_run_jobs.py`, `agent_v2.py:647`, `ai/viz_refinement.py`) | ☑ | #2165 | Six modules on `app/utils/env.py`; 702-case differential run, 0 differences. `dashboard_run_jobs`, `agent_v2` and the three `_int_env` variants behave differently and stay |
| P3.4 | Text clippers: one `clip_text` replacing `_clip`/`_short`/`_snippet`/`_truncate` (22 copies) where semantics match | ☑ | #2232 | 25 helpers, 22 distinct bodies (different limits, markers, whitespace handling): those stay. The 3 identical pairs are gone: `_short` (Graph mail, Teams) and `_snippet` (Slack, Teams) → `app/utils/one_line.py`, with `tests/unit/test_one_line.py` pinned against the old bodies; `web_fetch._truncate` was an uncalled copy of `safe_client`'s |
| P3.5 | Singletons: `_jsonable` (4 files), `_english_stem` (2), `parse_html` (`ai/http/safe_client.py:97` vs `web_fetch.py:72`), `public_sharing_allowed` (3 policy services), `_is_anthropic_model_id` (`llm.py:285`, `pricing.py:102`), `_record_usage_limit_sync` (twice in `llm.py`) | ☑ | #2232 | Six singletons, one copy each: `parse_html` and `is_anthropic_model_id` imported from their first home; `app/utils/stem.py`, `app/utils/jsonable.py`, `app/services/org_setting_flag.py` (3 policy services; 41-case test, 30 of them also pass against the old copies); `LLM._record_usage_limit_async` delegates to the sync one |
| P3.6 | Audit wrappers: one shared helper for the 6 service-side `_audit` copies (`dashboard_collab`, `dashboard_folders`, `dashboard_prerun`, `dashboard_refresh`, `dashboard_settings_service`, `retention/jobs`) | ⊘ |  | Not real duplication: the 14 `_audit` functions (service and route side) have 14 different bodies (different actions, resource types, details and commit behaviour). A shared wrapper would need a parameter per difference |
| P3.7 | Same for the 5 route-side `_audit` copies (`frame_ancestors`, `trigger_sharing`, `app_log`, `shared_scheduled_task`, `mcp_apps`) | ⊘ |  | Same measurement as P3.6 |
| P3.8 | Data source clients, small helpers: `short_error` (db2, ibmi, teradata), `_split_list` (4 clients), `planner_scope_note` (6) into a shared `clients/_common.py` | ⊘ |  | Not real duplication: `short_error` 5 definitions / 5 bodies, `_split_list` 6 / 6, `planner_scope_note` 6 / 6 (each client's own text) |
| P3.9 | Data source clients, pairs: opensearch/elasticsearch `_flatten_properties` + `_union_table`; mariadb/mysql `_attach_foreign_keys`; graph mail/teams clip helper | ☑ | #2232 | `OpenSearchClient` takes `_flatten_properties`, `_union_table` and `_table_from_mapping` from `ElasticsearchClient`; `MariadbClient` takes `_attach_foreign_keys` and `get_routines` from `MysqlClient`; the Graph clip helper went with P3.4. Same commit clears the 14 unused imports in the 11 line-cited clients, so `ruff-gate.toml` now excepts only the generated protobuf files |
| P3.10 | Data source clients: shared `get_tables` for the 8 SQL clients with identical bodies (mixin or base method) | ☑ | #2232 | `clients/_tables_fallback.py: get_tables_with_fallback`, assigned as a class attribute in Oracle, Databricks SQL, MS Fabric, Redshift, ClickHouse, MySQL, SAP HANA and BigQuery (no base class or MRO change). `tests/unit/test_tables_fallback.py` |
| P3.11 | LLM clients: `azure_client` reuses `openai_client` `_translate_messages`/`_attach_images`/`_build_content`; single `generate_image` for `openai_client` + `openai_responses_client` | ☑ | #2232 | `AzureClient` takes `_build_content`, `_translate_messages`, `_attach_images` from `OpenAi`; `OpenAIResponsesClient` takes `generate_image`. About 150 lines. 36 LLM test files: only the 3 baseline `_azure_mode` failures |
| P3.12 | Clear remaining identical-body groups from the P3.1 scan, one PR per package | ☑ | #2232 | Scan groups 83 → 59. Every remaining pair was checked for interchangeability (same body and same module-level names): 60 pass. Removed where one module is the natural owner: `sanitize_extracted_text`, `_json_leaves`, `_generate_pkce_pair`, `_content_type_matches`, three `_ext`, plus P3.9–P3.11. `tests/unit/test_single_implementations.py` fails if a copy comes back. Left on purpose: methods on unrelated connectors or on models/schemas (sharing would couple classes that only match today), `execute_query` bodies (their line is cited), and bodies of 2–5 lines |
| P3.13 | Replace `print(` with module loggers (203 calls, 45 files), one PR per package | ☑ | #2232 | Done (D12): 184 `print(` calls in 36 files now go through `logger.info` on a module logger, the message text unchanged. 16 are left on purpose: the subprocess workers and sandbox children whose stdout is their protocol, and 3 in `app/settings/config.py` that run before logging is configured |

## Phase 4 — Tests: unify helpers, close coverage gaps

**Method.** Add the shared helper to `tests/fixtures` (or reuse one already there), then
migrate one test directory per PR. Tests-only PRs; no production code changes. A failing
test is fixed or its root cause filed as an issue; it is never skipped, disabled or deleted
to get a green run.

| ID | Step | Status | PR | Notes |
|---|---|---|---|---|
| P4.1 | Add one `auth_headers(token, org_id)` helper; migrate `tests/e2e/rbac` first as the pattern | ☑ | #2232 | `tests/fixtures/http.py: auth_headers(token, org_id)`. 111 exact copies under `tests/e2e/rbac` now import it under their local name; no call site changes |
| P4.2 | Migrate remaining auth-header copies (~220 total), one PR per top-level test directory | ☑ | #2232 | 105 more files migrated (216 exact copies in total). Re-measured: 248 definitions in 12 shapes; the 32 with another shape (no `str()`, a dict argument, other parameter names) are left as they are |
| P4.3 | Replace 112 local `_run = asyncio.run` wrappers with one shared helper or async tests | ☑ | #2232 | `tests/fixtures/aio.py: run(coro)`. All 120 exact wrappers migrated, 108 now-unused `import asyncio` lines removed. Full `tests/e2e/rbac` run after the change: 2170 passed, 3 failed, 3 errors; the five files involved re-run alone give 61 passed and the one failure `main` has too (`test_saved_query_lineage`), so the rest were load flakes. 54 wrappers with a different body (own event loop, timeouts) stay |
| P4.4 | One shared `generate_df` (144 copies) | ⊘ |  | Not duplication. There are only 2 real `generate_df` functions in tests; the rest are 450 code strings fed to the executor as test data, 369 of them distinct (the largest identical group is 12) |
| P4.5 | One shared `_Planner` stub (11 files) and one fake LLM (7 files) in `tests/mocks` | ⊘ |  | Not duplication. The 11 `_Planner` stubs have 11 different bodies (19 to 41 lines, each scripted for its test) and the 11 fake LLM classes 10 different bodies. A shared stub would be a new configurable test double, not a merge |
| P4.6 | Frontend: confirm whether the 42 `.mjs` test files outside `frontend/tests/unit` run anywhere (CI globs only `tests/unit/*.mjs`). For each: run it; passing and useful → move under `tests/unit` or widen the CI glob; obsolete → delete; failing → fix or file an issue | ☑ | #2232 | Of the 42 files: 37 drive a running stack (feedback-loop tools) and stay, 1 is a replay tool that needs an input directory, 2 are helpers. The 2 real offline tests that pass moved to `tests/unit` (`connectionSigninStatus.mjs`, `toolOutcome.mjs`), so CI now runs them |
| P4.7 | Frontend: survey the 181 `.mjs` unit tests for duplicated setup/helpers (not measured in the baseline survey); record the count here and unify the repeated ones into a shared test helper | ☑ |  | Surveyed 146 files. Two support modules already exist (`support/chromium.mjs` used by 24 files, `support/chatHarness.mjs` by 15). What repeats beyond them is one-liners: an iframe lookup (15 files), a `scenario` collector (8), three variants of a `read` helper (13) and a `transpile` wrapper (8). Not worth a shared module; nothing changed |
| P4.8 | Make backend unit tests gate CI: fix the failures listed in the P0.2 baseline, then remove `continue-on-error: true` from the unit-test job in `.github/workflows/e2e-tests.yml` (blocked on D7) | ⊘ |  | D7: no. The unit-test job stays non-blocking |

## Phase 5 — Frontend: unused code

**Method.** Before deleting a component, grep PascalCase, kebab-case, `Lazy` prefix, the
prefixed auto-import name and the bare basename across the repo. After each step: unit tests,
`yarn build`, open the affected pages.

| ID | Step | Status | PR | Notes |
|---|---|---|---|---|
| P5.1 | Remove the 33 confirmed unused imports (e.g. `DataSourceIcon` in 7 tool components, `Spinner` in 4 files, permission composables in 5) excluding hot files | ☑ | #2158 | 30 removed in 27 files (re-measured: 34 candidates, 4 in hot or legacy files). Zero visual effect |
| P5.2 | Same for hot files (`layouts/default.vue`, `KnowledgeExplorer.vue`), one tiny PR | ☑ | #2166 | 2 lines in 2 files |
| P5.3 | Delete unreferenced components: `ExportMenu`, `InstructionFolderPicker`, `PublishModal`, `RunStepHeader`, `TrainingInstructionsSummary`, `datasources/ResourcesSelector`, `home/RecentReports`, `monitoring/ManageSuitesModal`, `ee/components/UpgradeBanner` (1,443+ LOC) | ☑ | #2159 | 9 components, 1,473 lines |
| P5.4 | Delete dead exports: `publishStatusDotClass`, `publishStatusOptions`, `isExcelSession`, `baseConnectionName`, `dominantDir`, `PromptMode`, `defaultRecurringSchedule`, `getOperatorsForType`, `mentionsField`. Keep `useDebouncedRef` (adopted in P6.7) | ☑ | #2160 | 9 exports plus `PUBLISH_STATUSES`, which only one of them read, and the `decideDir` import they left unused |
| P5.5 | Remove unused dependencies: `gridstack` + `plugins/gridstack.min.css`, `vue-draggable-resizable` + its plugin, `http-proxy`, `@nuxt/types`, `@nuxt/typescript-build`, `@nuxt/typescript-runtime` | ☑ | #2232 | All six removed, with the unused `vue-draggable-resizable` plugin, its stylesheet and `gridstack.min.css`. 70 packages leave `yarn.lock`; none is added or upgraded |
| P5.6 | Declare the 7 dependencies imported but not listed: `echarts`, `markdown-it`, `dompurify`, `@vueuse/core`, `@tiptap/vue-3`, `@tiptap/starter-kit`, `@tiptap/pm` (pin to the versions currently resolved) | ☑ | #2232 | All seven declared at the exact versions already installed (echarts 5.6.0, markdown-it 14.3.3, dompurify 3.5.1, @vueuse/core 13.9.0, tiptap 2.27.2) |
| P5.7 | Delete unused images `public/assets/empty-states/empty-{waterfall,dunes,leaves,meadow}.png`. Do not touch `data_sources_icons/` or `llm_providers_icons/` | ☑ | #2161 | 4 images, 784 KB |
| P5.8 | Remove the 24 `console.log` leftovers (13 in `GitRepoModalComponent.vue`, 6 in `ArtifactFrame.vue`) | ☑ | #2162 | 17 removed; `ArtifactFrame.vue` (6) and `pages/reports/[id]/index.vue` (1) remain as hot files |
| P5.9 | Remove `frontend/.repro/`; fold the 6 Playwright configs into as few as CI and the skills need | ⊘ |  | Closed without a change (decided 2026-12-21): both Playwright configs and their five `*.shot.ts` specs stay, so the existing screenshot runs keep working. `.repro/` kept (D10) |
| P5.10 | Add ESLint (flat config, `eslint-plugin-vue` + `typescript-eslint`) with **only** unused-import/unused-variable rules and a `yarn lint` script (D6: yes) | ☑ | #2232 | `frontend/eslint.config.mjs`: one rule, `@typescript-eslint/no-unused-vars` (arguments and caught errors not checked, `_name` means intentionally unused), on `.vue` and `.ts`. `yarn lint` passes. In CI since 2026-12-22 (`lint` workflow, job `frontend-eslint-unused`) |
| P5.11 | Fix what P5.10 reports (multi-line imports, unused locals), one PR per components subfolder | ☑ | #2232 | 241 findings → 0 in 4 commits: 217 declarations nothing references (functions, refs, computeds, imports; 76 files, ≈1,230 lines), then import names, unused results of calls that must still run (the call stays), unused destructured names, and a few by hand. The four hot files are in their own commit (191 lines; the largest piece is the unreachable merged-suggestion review code in `KnowledgeExplorer.vue`). Checks beyond the build: ESLint `no-undef` on `main` vs the branch shows one new undefined name, `truncateText`, a registered Nuxt auto-import; none of the 306 removed names is still used in a template. Zero visual effect: nothing removed was reachable |
| P5.12 | Remove legacy island `pages/old_agents/**` (11 pages), `layouts/data.vue`, `datasources/DataSourceGrid.vue`, `instructions/PrimaryInstructionMenu.vue` (≈4.9k LOC) (D3: yes) | ☑ | #2182 | 4,946 lines incl. one Playwright spec that only opened the legacy list. Build ok, unit 252 / 252 |

## Phase 6 — Frontend: unify duplicated logic

**Method.** These touch rendered output, so each step must keep the exact output of every
call site. Where a local copy formats differently from the shared one, either pass options to
preserve it or capture before/after screenshots (Hebrew capture where direction matters).
One PR per components subfolder. Every shared util or composable introduced here ships with
a `tests/unit/*.mjs` test that pins the output of the local copies it replaces.

| ID | Step | Status | PR | Notes |
|---|---|---|---|---|
| P6.1 | `formatDate`: replace local copies with `composables/useFormatDate.ts` in `components/tools`, `console`, integration modals | ☑ | #2232 | Done with P6.2 (D11): every local date formatter returns a `useFormatDate` preset (`formatDate` "Dec 21, 2026", `formatDateTime` "Dec 21, 2026, 3:05 PM"), which also applies the organization timezone |
| P6.2 | `formatDate`: remaining files (28 total; skip `pages/old_agents` until D3) | ☑ | #2232 | Done (D11), including inline `Intl.DateTimeFormat` / `toLocale*String` calls that mean a date or a date and time. Left on purpose: log timestamps with seconds (`audit.vue`, `system-logs.vue`, `AuditLogDrawer`, run history), chart axis and range labels (diagnosis, broadcast), month-only and weekday labels, and the date inside the connection-fix prompt text (`AffectedDashboards.vue`, pinned by a unit test) |
| P6.3 | `formatDuration`: one util, replace 17 copies (10 in `components/tools/*Tool.vue`) | ☑ | #2232 | Done (D11): `utils/formatDuration.ts` + `composables/useFormatDuration.ts` ("350ms", "1.5s", "45s", "2m 5s", "1h 5m", localized), about 35 call sites, unit test added. Left: the wait countdown and three setting labels written in words |
| P6.4 | `formatBytes`: use the auto-imported `utils/fileTree.ts` version, delete 9 shadowing copies | ☑ | #2232 | Done (D11): eight local `formatBytes` copies removed; all use `utils/fileTree.ts` |
| P6.5 | `timeAgo` → `useRelativeTime` (6 files); `truncateText` (9) and `formatNumber` (7) → one util each | ☑ | #2232 | Done (D11): nine local `timeAgo` copies use `useRelativeTime`; `utils/formatNumber.ts` + `useFormatNumber` replace five plain-number formatters; the last three `truncateText` copies use `utils/truncateText.ts`. Left: the KPI formatters (`RenderCount`, `MetricCard`) and the two relative-time helpers that also describe the future (`AuditStreams`, `useSandboxFormat`) |
| P6.6 | Clipboard: one `useClipboardCopy` composable (extend `useCodeBlockCopy` if it fits); migrate 40 direct `navigator.clipboard` call sites, per subfolder | ⊘ |  | Already done on `main` outside this plan: `58d05c325` (2026-12-14) added `utils/clipboard.ts` (`copyText`, with a fallback for plain-http installs) and moved every call site onto it. No direct `navigator.clipboard` call is left |
| P6.7 | Debounce: migrate ~24 hand-rolled timers to `useDebouncedRef`, per subfolder | ⊘ | #2232 | Not real duplication: the 9 hand-rolled debounces are 3 or 4 lines each, with different delays, and most clear their timer from a second place (unmount, close, a newer request). `useDebouncedRef` cannot cancel and had no user; it is deleted, with its line in `frontend/AGENTS.md` |
| P6.8 | Polling: one `usePolling` composable for the 14 `startPolling`/`stopPolling` pairs | ⊘ |  | Not real duplication: the 10 start/stop pairs have 9 different bodies (`setInterval` or a re-armed `setTimeout`, with or without an immediate first call, generation counters, different stop conditions). The one identical pair (`RunEvalTool`, `GetEvalRunTool`) is 12 lines in two otherwise different components |
| P6.9 | Console charts: extract the shared card header + chart setup from the 7 `components/console/*Chart.vue` files | ☑ | #2232 | `ConsoleChartCard.vue` holds the frame, spinner, chart element, empty state and style that 5 charts repeated (7 files: 320 lines removed, 111 added). `TopPromptTypesChart.vue` was rendered nowhere and is deleted; `DiagnosisActivityChart` has another layout and stays. Zero visual effect: same DOM and pixel-identical page on `/monitoring` |
| P6.10 | Integration modals: move the shared parts of Slack/Teams/GoogleChat/Email/WhatsApp modals onto `IntegrationConnectionForm.vue` (or a shared base), one modal per PR | ☑ | #2232 | `composables/useChannelIntegrationSettings.ts` replaces the functions the 5 modals repeated with only the platform name changed (announce setting 4 copies, session window 3, auto-link 3, loaders 5, date format 3): 386 lines removed from the modals, with a unit test. Connect forms, texts and layouts stay per modal, so nothing moved onto `IntegrationConnectionForm.vue` (a data source form, unrelated). Driven in the browser before and after against a mocked API: same requests, toasts and DOM |
| P6.11 | Instruction create: extract a shared composable for the logic common to `InstructionGlobalCreateComponent.vue` and `InstructionPrivateCreateComponent.vue` (56% line overlap) | ⊘ |  | Not real duplication at function level: of the 16 functions the two components share by name, 3 have the same body (30 lines) and 13 differ. The "56% line overlap" is template markup and similar-looking branches. Sharing more means redesigning the two forms as one, which is not a cleanup |
| P6.12 | Error toasts: add one `useApiErrorToast` on top of `useErrorMessage`; adopt per subfolder (487 red toasts in 148 files; stop when remaining sites are genuinely bespoke) | ⊘ |  | Closed under this plan (D13): error toasts move onto `getErrorMessage` as a product change per page group with the texts reviewed; here the helper is only added when a page is touched anyway. Measured: 454 red toasts in 142 files, 273 distinct call shapes; 171 calls in 87 files already use `getErrorMessage` |

## Phase 7 — Repo hygiene

| ID | Step | Status | PR | Notes |
|---|---|---|---|---|
| P7.1 | Delete `.github/workflows/ds-integrations.yml` (subset of `integrations.yml`) | ☑ | #2143 | Same workflow name, jobs and steps as `integrations.yml` |
| P7.2 | Delete stale root `bow-config.dev.yaml` after confirming only `configs/bow-config.dev.yaml` is loaded (`app/settings/config.py:58`) | ☑ | #2144 | Loader reads `configs/bow-config.dev.yaml` or root `bow-config.yaml`; no other reference |
| P7.3 | Move `documents/*` and the ~22 loose `docs/*.md` design docs into `docs/design/`; fix links; remove `audit/` (1 file) into docs | ☑ | #2232 | Done (D9): the ten `*-plan` / `*-analysis` / `*-audit` / `*-gap` docs moved to `docs/design/`, every reference re-pointed (0 broken relative links). Setup guides, `documents/` and `audit/` stay where they are |
| P7.4 | `sbom/`: stop tracking generated output if CI regenerates it; otherwise leave and note | ⊘ |  | No workflow regenerates `sbom/`; it is committed by hand (last: `498847a52`). Left tracked |
| P7.5 | Keep one `sandbox-feedback-loop` skill: the `.claude` runbook becomes the `.agents/skills` copy and `.claude/skills` keeps a stub that points to it; list `security-scan` in `AGENTS.md`. (Originally "remove the duplicate `.claude` copy"; the two files turned out to be different documents, see D8) | ☑ | #2178, #2145 | The report process and template from the old `.agents` file are kept as section 7. The stub repeats the skill's `name` and `description`; keeping them in step is manual, by decision |
| P7.6 | Fix doc drift: `AGENTS.md`/`frontend/AGENTS.md` say 3 locales (10 ship); PR standard cites a missing `.github/pull_request_template.md`; `docs/design/i18n.md` cites a sync check that does not exist | ☑ | #2145 | Also lists `security-scan` in `AGENTS.md` (from P7.5). Measured, not fixed: catalogs differ from `en.json` by 11 (`he`), 31 (`es`) and 1,746 keys (the other seven) |
| P7.7 | `backend/scripts` (75 files, CI uses only `ci_time_budget.py`): delete one-off `repro_*`/`verify_*`/`screenshot_*` scripts not referenced by any doc or skill (D4: yes) | ☑ | #2180 | 9 of 75 files had no reference by file or module name; the other 66 are cited (mostly by feedback-loop reports) and stay |
| P7.8 | `tools/agent` (306 scripts): same triage, keep everything referenced by a skill or `AGENTS.md` (D4: yes) | ☑ | #2181 | 7 of 439 files. 26 more have no direct reference but sit in directories a report cites as a whole, and stay |

## Phase 8 — Structural simplification (backlog, not scheduled)

These are the largest wins but sit in the hottest files, so each needs its own short design
doc and owner before any step is scheduled. Listed so the plan is complete; they start only
after Phases 1–7 and are tracked as their own tables when opened.

| ID | Candidate | First slice |
|---|---|---|
| S1 | `AgentV2` (11,288 lines; `main_execution` 3,673) | Extract one self-contained stage of `main_execution` behind unchanged tests |
| S2 | `pages/reports/[id]/index.vue` (7,700 LOC, 37 fetches, ~261 functions) | Move one feature's state + fetches into a composable |
| S3 | SQL data source clients (114 `*_client.py`) | Shared SQL base for `test_connection`/`get_schemas`, starting from P3.10 |
| S4 | `HTTPException` → `AppError` (1,288 raises; 59 services raise HTTP errors) | Add `get_or_404` helpers, convert one service |
| S5 | `KnowledgeExplorer.vue` (4,898 LOC, Options API) and the 7 other Options API files | Convert the small ones to `<script setup lang="ts">` first |
| S6 | Settings access (227 `os.environ` reads, 455 `BOW_*` names) | Inventory, then route one package through `app.settings` |
| S7 | Other 300+ line functions (76 total) and god services | Pick by churn after S1 |

## Decisions needed

| # | Question | Recommendation |
|---|---|---|
| D1 | Apply ruff's 24.7k auto-fixes (`UP`, `I`, `W293`) and `ruff format` (1,328 files)? | **Not now.** It conflicts with every open branch. Revisit as a single coordinated commit with `.git-blame-ignore-revs` during a quiet window. |
| D2 | Remove planner v2 (`BOW_PLANNER=v2`) and the deprecated prompt builder? | **Decided 2026-12-15: yes.** No deployment sets `BOW_PLANNER=v2`. |
| D3 | Remove the `pages/old_agents` island? | **Decided 2026-12-15: yes.** `pages/old_agents` is not a supported route. |
| D4 | Prune one-off scripts in `backend/scripts` and `tools/agent`? | **Decided 2026-12-15: yes**, for scripts no doc or skill references. |
| D5 | `media/pr` is 674 MB of PR screenshots in git (no LFS). | Out of scope for this plan; needs a storage policy (LFS or external bucket). Flagged only. #2232 itself adds four small images there (136 KB), as the `ui-evidence` skill requires. |
| D6 | Add CI gates so cleaned categories stay clean (P1.12 backend ruff subset, P5.10 frontend ESLint unused rules)? | **Decided 2026-12-15: yes.** |
| D7 | Make the backend unit-test job blocking (it is `continue-on-error: true` today, so a broken unit test still shows green)? | **Decided 2026-12-15: no.** The job stays `continue-on-error`; steps keep comparing against the baseline by hand. |
| D8 | Two different files shared the skill name `sandbox-feedback-loop` (8 lines in common). Which one is the source of truth? | **Decided 2026-12-15:** the `.claude` version. It becomes the `.agents/skills` copy and `.claude/skills` keeps a stub that points to it (P7.5). |
| D9 | P7.3: which loose docs move to `docs/design/`? | **Decided 2026-12-21:** move only the ten `*-plan` / `*-analysis` / `*-audit` / `*-gap` files. Done in P7.3. |
| D10 | P5.9: delete `frontend/.repro/` although a feedback-loop report cites it? Fold which Playwright configs? | **Decided 2026-12-15:** keep `.repro/`; delete only `pw.shot.config.ts` and `pw.empty.config.ts` if nobody uses them by hand. **2026-12-21:** both configs and their five specs stay, so earlier screenshot runs keep working (P5.9 closed). |
| D11 | Phase 6 formatters (P6.1–P6.5): the "copies" are different implementations (`formatDate` 26 definitions / 23 bodies, `formatBytes` 9 / 7, `formatDuration` 6 / 5, `timeAgo` 5 / 5, `formatNumber` 7 / 7). One shared function changes what those screens show (a zero byte count is `0 B`, `0 KB` or blank today). Pick one canonical format per formatter? | **Decided 2026-12-21:** one canonical format per formatter. Done in P6.1–P6.5; this is an intended visible change (durations, sizes, relative times, numbers and dates read the same on every screen). |
| D12 | P3.13: replace 203 `print(` calls with loggers? Output moves from stdout to the logging config (levels, format, filtering), which changes what operators see. | **Decided 2026-12-21:** replace them, each `print` becomes `logger.info`. Done in P3.13. |
| D13 | P6.12: route every error toast through `getErrorMessage`? 454 red toasts, 273 different call shapes; about half already do. The rest show the server's raw `detail` or a fixed text, so users would see different (localized) messages on those screens. | **Decided 2026-12-21:** as recommended: a product change per page group with the texts reviewed, not part of this cleanup. P6.12 closed under this plan. |

## Out of scope

Alembic migrations, locale catalogs and their key drift, `CHANGELOG.md`/`VERSION`, the
`any` count in the frontend (4,977), `except Exception: pass` sites (~830), raw
`datetime.utcnow()` calls, a redundancy audit of the ~18,000 existing test functions, and any
behaviour or UI change other than the two decided on 2026-12-21 (D11: one format per
formatter; D12: prints become INFO log lines).

## Suggested order

P0 → P1 and P5 in parallel (mechanical, independent) → P2 and P7 → P3, P4, P6 → gated steps
as decisions land → Phase 8 by separate design.

## Pull requests

| PR | Contains | State |
|---|---|---|
| #2194 | Steps 1–36 | **Merged to `main` on 2026-12-19** as a merge commit, so each step can still be reverted on its own |
| #2232 | The remaining steps, on `claude/cleanup-remaining-steps` | **Merged to `main` on 2026-12-21** |
| #2263 | P1.12: the `lint` workflow, the two guide notes, this tracker, on `claude/lint-ci` | Open since 2026-12-22 (pushed by a maintainer: the agent token cannot push workflow files) |

- **What is left:** decisions D1 and D5, and the Phase 8 backlog. Possible later additions to the gate: F841 (six deliberate sites to mark first) and `backend/tests`.
- **No PR per step.** New steps are commits on the open branch.
- **The lint gate is on from the `lint` workflow** (off by decision from 2026-12-16 to 2026-12-22). To make it block merges, add its two jobs to the required checks of the `main` branch protection.
- **Updating the branch from `main`:** merge, then run `ruff check --config ruff-gate.toml app` and import the app. A merge with no conflicts has twice hidden a break (see Appendix B).

The table below is the review record for #2194.

| Closed PR (now part of #2194) | Step | Title |
|---|---|---|
| #2141 | P0.4 | fix(docs): render images embedded in shared and exported documents |
| #2142 | P0.3 | fix(backend): six undefined names that turned handled errors into server errors |
| #2143 | P7.1 | ci: remove the duplicate ds-integrations workflow |
| #2144 | P7.2 | chore: remove the stale root bow-config.dev.yaml |
| #2145 | P7.6 | docs: bring agent guides in line with the repo |
| #2146 | P2.1 | refactor(backend): delete three empty modules and an unused shim |
| #2147 | P2.2 | chore(backend): delete two one-off scripts from the backend root |
| #2150 | P1.1 | refactor(backend): remove unused imports in app/core, app/ee, app/data_sources |
| #2151 | P1.2 | refactor(backend): remove unused imports in app/schemas |
| #2152 | P1.3 | refactor(backend): remove unused imports in app/models |
| #2153 | P1.4 | refactor(backend): remove unused imports in app/routes |
| #2154 | P1.5 | refactor(backend): remove unused imports in app/ai |
| #2155 | P1.6 | refactor(backend): make package re-exports explicit with __all__ |
| #2156 | P1.7 | refactor(backend): remove unused imports in app/services (A-L) |
| #2157 | P1.8 | refactor(backend): remove unused imports in app/services (M-Z) |
| #2158 | P5.1 | refactor(frontend): remove 30 unused imports |
| #2159 | P5.3 | refactor(frontend): delete nine components nothing renders |
| #2160 | P5.4 | refactor(frontend): delete nine exports nothing uses |
| #2161 | P5.7 | chore(frontend): delete four unused empty-state images |
| #2162 | P5.8 | refactor(frontend): remove leftover console.log debug output |
| #2163 | P0.1 | docs(design): codebase cleanup plan, baselines and tracker |
| #2164 | P3.1 | chore(tools): add a scan for functions with identical bodies |
| #2165 | P3.3 | refactor(backend): one env_int/env_float helper for six modules |
| #2166 | P5.2 | refactor(frontend): remove two unused imports in hot files |
| #2167 | P1.9 | refactor(backend): remove unused imports in agent_v2.py |
| #2168 | P1.9 | refactor(backend): remove unused imports in data_source_service.py |
| #2169 | P1.9 | refactor(backend): remove unused imports in connection_service.py |
| #2170 | P1.9 | refactor(backend): remove unused imports in report_service.py |
| #2171 | P1.11 | test(backend): remove unused imports in tests/unit |
| #2172 | P1.11 | test(backend): remove unused imports in tests/e2e and the shared test helpers |
| #2173 | P2.3 | refactor(backend): delete the unused Planner v1 |
| #2174 | P2.4 | refactor(backend): delete two data source clients no type resolves to |
| #2175 | P2.9 | fix(tools): log a tool module that fails to import instead of skipping it silently |
| #2178 | P7.5 | docs(skills): one sandbox-feedback-loop skill, under .agents/skills |
| #2179 | follow-up to P7.5 | docs: move the issue and PR templates to .agents/templates |
| #2180 | P7.7 | chore(backend): delete nine one-off scripts nothing references |
| #2181 | P7.8 | chore(tools): delete seven one-off agent scripts nothing references |
| #2182 | P5.12 | refactor(frontend): remove the legacy /old_agents pages |
| #2183 | P2.11 | refactor(planner): move the prompt pieces both builders share into prompt_parts |
| #2184 | P2.12 | refactor(planner): remove planner v2, its prompt builder and the BOW_PLANNER switch |
| #2185 | P1 | refactor(backend): clear the remaining unused imports and annotation-only undefined names |
| #2186 | P1.12 | ci: add the ruff gate config for backend/app |

## Progress log

| Date | Step | PR | Result |
|---|---|---|---|
| 2026-12-15 | — | — | Plan drafted from read-only survey at `b78279894` |
| 2026-12-15 | P0.1 | branch `claude/cleanup-P0.1-plan` | Plan approved and stored in `docs/design/` |
| 2026-12-15 | — | — | Plan extended for tests: P2.13, P4.6–P4.8, D7, helper-test rule in Phases 3 and 6 |
| 2026-12-15 | P0.2 | branch `claude/cleanup-P0.1-plan` | Baselines recorded in Appendix A |
| 2026-12-15 | P0.3, P0.4 | #2142, #2141 | Six undefined-name bugs and the unresolved `DocFileEmbed` fixed, each with a failing-first test |
| 2026-12-15 | P1.1–P1.9, P1.11 | #2150–#2157, #2167–#2172 | Backend `app/`: F401 621 → 34, F811 31 → 0, F821 28 → 22 with every step PR merged (measured on a local merge of all 33 branches: no conflicts). Tests: 155 unused imports removed |
| 2026-12-15 | P2.1–P2.4, P2.9 | #2146, #2147, #2173–#2175 | 9 dead files removed (≈1,300 lines); tool import failures are logged |
| 2026-12-15 | P3.1, P3.3 | #2164, #2165 | Duplicate-function scan committed (84 groups); env helpers unified |
| 2026-12-15 | P5.1–P5.4, P5.7, P5.8 | #2158–#2162, #2166 | 32 unused imports, 9 components (1,473 lines), 10 exports, 4 images, 17 `console.log` removed |
| 2026-12-15 | P7.1, P7.2, P7.6 | #2143–#2145 | Duplicate workflow, stale config and doc drift fixed; P7.3, P7.5, P5.9 wait on D8–D10 |
| 2026-12-15 | P7.5 (D8) | #2178, #2179 | One `sandbox-feedback-loop` skill under `.agents/skills` with a stub in `.claude`; the two templates moved to `.agents/templates` |
| 2026-12-15 | P2.11, P2.12 (D2) | #2183, #2184 | Planner v2, the legacy prompt builder and `BOW_PLANNER` removed |
| 2026-12-15 | P5.12 (D3), P7.7, P7.8 (D4) | #2182, #2180, #2181 | Legacy `/old_agents` pages removed (4,946 lines); 16 unreferenced scripts deleted |
| 2026-12-15 | P1.12 (D6) | #2185, #2186 | Remaining F401/F821 cleared; gate config written. With every branch merged: F401 21 (all listed exceptions), F811 0, F821 0; 42 branches merge without conflict, net ≈ −10,400 lines |
| 2026-12-16 | review round 1 | 41 PRs | Reviewer findings applied: hot files taken out of #2156/#2157, 6 unneeded keeps removed and the rest given exact reasons, a vacuous test assertion in #2175 replaced, `BOW_PLANNER=v2` now warns (#2184), stale references and doc lines fixed. Follow-up after #2160 and #2182 both merge: `publishStatusLabel`, `publishStatusDescription` and `publishStatusBadgeClass` in `useDataSourcePublishStatus.ts` become unused |
| 2026-12-16 | consolidation | #2194 | The 42 step PRs were merged into one branch on current `main` (19 new commits there caused two conflicts, both resolved) and closed in favour of #2194 |
| 2026-12-16 | decisions | #2194 | Squash merge is fine; the lint gate config ships but no workflow runs it yet |
| 2026-12-16 | verification of #2194 | #2194 | On its exact tree (current `main` + the cleanup): backend unit 43,538 passed / 47 failed (baseline, plus one test that now fails on `main` itself and three timing tests that pass alone); frontend unit 253 / 253; `yarn build` ok; gate config passes; 168 mappers and 189 tables, as on `main` |
| 2026-12-17 | `main` merged into #2194 | #2194 | 73 commits, no textual conflicts, three semantic fixes: `routes/mcp.py` (`main` now uses `settings`, which the cleanup had removed), two new unused imports from `main` removed, and the two unused names in the new `workday_client.py` removed (they sit inside import lines that keep other names, so no cited line number moves). Backend unit 43,821 passed / 42 failed, all in the baseline; frontend unit 254 / 254; `yarn build` ok |
| 2026-12-19 | #2194 merged | #2194 | Steps 1–36 are on `main` |
| 2026-12-20 | follow-up to #2194 | #2232 | Three unused imports that reached `main` after the merge removed; three `publishStatus*` helpers left unused by the `/old_agents` removal deleted |
| 2026-12-20 | P2.5–P2.8, P2.10, P2.13 | #2232 | Phase 2 finished: `create_widget` tool, the `CodeExecutionManager` shim, eight never-imported modules and one test-only service deleted. Every module under `app/` now imports; same 108 tools, 168 mappers, 189 tables |
| 2026-12-20 | P4.1–P4.7 | #2232 | 216 auth-header copies and 100 `asyncio.run` wrappers replaced by two shared helpers; two offline frontend tests moved under `tests/unit` so CI runs them. P4.4 and P4.5 skipped after measuring: the "copies" are distinct test data and distinct stubs |
| 2026-12-20 | P5.5, P5.6 | #2232 | Six unused frontend dependencies removed, seven used ones declared |
| 2026-12-20 | P2.5–P2.8, P2.10, P2.13 | #2232 | Phase 2 closed: the never-registered `create_widget` tool, one deprecated shim, eight never-imported modules and one test-only service deleted; every `app` module imports (1 failed on `main`) |
| 2026-12-20 | P4.1–P4.3, P4.6 | #2232 | 216 auth-header copies and 120 `asyncio.run` wrappers in tests replaced by `tests/fixtures/http.py` and `tests/fixtures/aio.py`; two offline frontend tests moved under `tests/unit` so CI runs them. P4.4, P4.5, P4.7 measured and skipped |
| 2026-12-20 | P5.5, P5.6, P5.10, P5.11 | #2232 | Six unused frontend dependencies removed, seven used ones declared; ESLint with one rule added (`yarn lint`); its 241 findings cleared (≈1,600 lines of unreachable code), hot files in their own commit |
| 2026-12-20 | P3.4, P3.5, P3.9–P3.12, P1.10 | #2232 | Duplicate scan 83 → 59 groups; shared helpers each with a test; `ruff-gate.toml` excepts only generated protobuf; F841 102 → 5. P3.2, P3.6–P3.8 measured and skipped |
| 2026-12-21 | `main` merged into #2232 | #2232 | 38 commits, one textual conflict (`ReportBroadcastPanel.vue` imports). Three unused names that `main` brought in removed (1 frontend, 2 backend). All 1,520 `app` modules import; 169 mappers and 191 tables (`main` added the harness tables). CI on the previous head (`d353a9657`): 49 failing tests, every one also failing on `main` |
| 2026-12-21 | P6.6–P6.12 | #2232 | Phase 6 closed as far as it can be without a decision: P6.9 and P6.10 done (one chart card, one integration-settings composable; ≈590 lines removed), P6.6 already done on `main`, P6.7, P6.8, P6.11 measured and skipped, P6.12 waits on D13 |
| 2026-12-21 | verification of #2232 | #2232 | Backend unit 44,704 passed / 50 failed: 44 from the baseline and 6 that fail the same way on a clean `main` in this DevBox (see Appendix A). Frontend unit 284 / 284; `yarn lint` clean; `yarn build` ok; gate config passes |
| 2026-12-21 | P3.13, P7.3, P6.1–P6.5; P5.9, P6.12 closed | #2232 | Decisions D9, D11, D12, D13 and P5.9 taken. 184 prints now log through module loggers; ten design docs moved; one canonical format for durations, sizes, relative times, numbers and dates (81 frontend files, ≈370 lines removed net). Backend unit: 49 failures, all in the baseline or devbox-only list. Frontend: unit 286/286, lint clean, build passes; page text compared before and after on 18 pages, only the intended format changes differ |
| 2026-12-21 | #2232 ready for review | #2232 | Marked ready after the decisions were applied. Open after this PR: P1.12 (set aside), D1, D5, Phase 8 |
| 2026-12-22 | P1.12 | `claude/lint-ci` | #2232 merged on 2026-12-21. `main` was still clean 59 commits later (both lints pass, no new prints or duplicate helpers). `lint` workflow written with a ruff job and an ESLint job; both commands pass in a clean checkout and fail on a planted finding |

## Appendix A — Baselines (P0.2)

Measured 2026-12-15 in a DevBox on `main` @ `5037f058c` (the plan branch adds docs only).

### Commands that work in the DevBox

| What | Command (from the directory shown) | Time |
|---|---|---|
| Ruff subset | `backend/`: `ruff check --select F401,F811,F841,F821 --no-fix app` (ruff 0.15.18, already in the venv) | seconds |
| Backend unit | `backend/`: `TESTING=true ENVIRONMENT=production python -m pytest tests/unit -n 4 --db=sqlite -q -p no:cacheprovider` | ≈29 min here (≈7 min on a CI runner) |
| Backend e2e, targeted | `backend/`: `TESTING=true ENVIRONMENT=production python -m pytest tests/e2e/<path> -m e2e --db=sqlite -q -p no:cacheprovider` | per file |
| Frontend unit | `frontend/`: `node --test --test-concurrency=4 tests/unit/*.mjs` | ≈4 min |
| Frontend build | `frontend/`: `yarn build` (check only; leaves `.output/`, which is git-ignored) | ≈12 min |

A step can run in a `git worktree` next to the DevBox checkout: the venv is on `PATH` and
pytest resolves `app` from the working directory, so the running stack is not disturbed.

### Ruff, `backend/app` (789 findings)

| Directory | F401 | F811 | F841 | F821 |
|---|---|---|---|---|
| `core` | 11 | 0 | 2 | 0 |
| `ee` | 5 | 0 | 1 | 0 |
| `data_sources` | 27 | 0 | 5 | 1 |
| `schemas` | 50 | 4 | 0 | 1 |
| `models` | 73 | 2 | 1 | 5 |
| `routes` | 88 | 0 | 20 | 1 |
| `ai` | 171 | 0 | 44 | 4 |
| `services` | 183 | 25 | 36 | 16 |
| other (`app/*.py`, `settings`) | 13 | 0 | 0 | 0 |
| **Total** | **621** | **31** | **109** | **28** |

`backend/tests`: F811 925 (almost all pytest fixtures re-declared as parameters, which is how
fixtures work; P1.11 must not "fix" those), F401 376, F841 71, F821 3.

### Backend unit tests

`44 failed, 43492 passed, 271 skipped, 2 xfailed`. Failures by file:

| File | Failed | Cause seen |
|---|---|---|
| `test_qvd_max_rows.py` | 29 | DevBox-only: the preinstalled `/usr/local/bin/qvd2parquet` exits 0 without writing a parquet file (`qvd.warm.failed`); CI builds the current `tools/qvd2parquet` |
| `test_qvd_resumable_conversion.py` | 4 | same |
| `test_qvd_client.py` | 2 | same |
| `test_network_dir_packet_index.py` | 1 | same (mixed QVD + document) |
| `test_planner_upload_origin.py` | 3 | `'OpenAIResponsesClient' object has no attribute '_azure_mode'` |
| `test_client_classification.py` | 1 | source-line citation drifted |
| `test_connector_egress.py` | 1 | a connector on `requests` has no row in the egress matrix |
| `test_connected_application_upgrade.py` | 1 | released-database upgrade |
| `test_query_concurrency.py` | 1 | timing (burst ordering); failed in one of the two full runs on 2026-12-21 |
| `test_splunk_client.py` | 1 | timing (linear-time check) |

A step's run is compared against this list; the two timing tests may flip either way.

**Update 2026-12-21.** Six more tests fail in the DevBox on a clean `main` and pass in CI:
`test_browser_identity.py` (2; the DevBox Chromium reports `headlesschrome` in its brand list)
and `test_network_dir_event_log_index.py` (4). They are environment failures, like the QVD ones.

**Update 2026-12-16.** `main` has moved since the baseline:

- `test_renderer_completeness` now fails on `main` itself: a commit there shifted a line in
  `exchange_onprem_client.py` that `client_profiles.py` cites by number (1074 vs 1147).
- `main`'s CI is red on its own: 33 failing tests in its latest run (24 dashboards e2e, 3 other
  e2e, and the 6 non-QVD unit failures above), plus `integration-llms`. A red check on a PR has
  to be compared with `main` by test name.
- More timing-sensitive tests fail at random under load, on unrelated PRs too:
  `test_sql_guard_dialects` ("linear time"), `sandbox/test_pause`, `test_encrypted_json_perf`,
  `test_custom_table_jobs`, `test_browser_file_downloads`.

### Frontend

`node --test` over the 138 files in `tests/unit/*.mjs`: 252 tests, 252 pass. `yarn build`: exit 0.

## Appendix B — What the first steps taught (read before continuing)

**How the steps landed.** Each step was built and reviewed as its own PR from `main`. Those 42
PRs were then merged into one branch and closed in favour of #2194, which also carries this
file. The remaining steps follow the same rule from the start: commits on one branch, one PR (#2232).

**Merge order.** None: see "Pull requests" above.

**Verification in batches.** The backend unit suite takes 25–30 min in a DevBox. Steps that
touch disjoint files were merged into a local throwaway branch and verified together once;
each PR says so. A failure is then bisected by re-running the failing test on the single branch.

**Traps found (each one bit at least once):**

| Trap | What happens | Rule |
|---|---|---|
| `app/models` has no `__init__.py` | A model is mapped only when something imports its module. An "unused" model import can be what registers it | After an F401 fix, import each edited module alone on `main` and on the branch and diff the loaded `app.models.*` set; keep the import with `# noqa: F401` and the reason where it differs |
| Re-exports through a module | A test or another module imports the name from the edited module (`tests/unit/test_vision_image_retention.py` ← `agent_v2`; `web_fetch.cf_requests`) | AST-scan `backend/` and `tools/` for `from <module> import <name>`, `<alias>.<name>` and `"<module>.<name>"` patch targets |
| Tool auto-discovery swallows import errors | `create_widget.py` fails to import today and is silently skipped; removing its unused import would register the tool | Compare the set of loaded `app.*` modules after `import main` (1,058 on `main`). Leave that file to P2.5 |
| Generated protobuf (`services/sandbox/sandboxd_proto/*_pb2*.py`) | Its "unused" imports register descriptor dependencies; removing one breaks the module | Never lint generated files; exclude them in P1.12 |
| Line numbers cited in code | `app/ai/code_execution/client_profiles.py` cites `file:line` in connector clients; `test_renderer_completeness` and `test_client_classification` check them | Do not add or remove lines above a cited position in those clients without updating the citation in the same PR |
| `pkgutil.walk_packages` skips namespace packages | An "import everything" check built on it silently covers a fraction of `app/` | Enumerate `app/**/*.py` instead (1,484 modules; 3 fail on `main`: `create_widget`, `gcp_client`, `google_analytics_client`) |
| `__all__` naming something another PR deletes | Git merges both cleanly and the package then exports a name that does not exist (ruff F822; two such names already exist in `schemas/data_sources/configs.py` on `main`) | Merge all open step branches locally and lint the result before opening PRs |
| `ruff --exclude` with explicit paths | Ruff ignores `--exclude` for files named on the command line, so the hot files were cleaned in the wide PRs as well as in their own (caught in review of #2156/#2157) | Pass directories, or add `--force-exclude` |
| A lazy module `__getattr__` | `app/dependencies.py` resolves some names lazily; importing such a name is what loads the modules behind it, so the import looks unused and is not | Test a doubtful import by removing it alone and comparing the modules loaded, on the same branch |
| A keep attributed by batch | A `noqa` reason copied onto every kept line was wrong for several of them | Test each kept import on its own; the comment names the models it keeps loaded |
| pytest fixtures look like unused imports | `conftest.py` and some test modules import fixtures by name; F811 in tests is almost always a fixture parameter | Skip every `conftest.py`; keep any imported name that is a fixture; never fix F811 in tests |
| Spread syntax in the frontend | A name used only as `...name(...)` looks unused to a naive scan | Count `...name` as a use; confirm zero remaining occurrences after removal |
| A merge with no conflicts | `main` started using an import the cleanup had removed as unused (`settings` in `routes/mcp.py`); git merged both cleanly and the module then failed at import | After every merge of `main`, run the gate config and import the app; resolve by re-applying the cleanup rule to `main`'s current file, not by patching the old result |
| A token without the `workflow` scope | A push that adds or edits a file under `.github/workflows` is rejected (deleting one is allowed) | Put the workflow text in the PR description for a maintainer to add |
| `yarn build` in the live checkout | It rewrites `.nuxt` under the running dev server, which then stops answering | Build in a `git worktree` with `node_modules` symlinked, or run `bow-stack restart frontend` afterwards |
| A `git worktree` lacks downloaded vendor files | `frontend/public/libs` is filled at boot, so 9 Babel/PDF unit tests fail in a fresh worktree | Copy `frontend/public/libs/` into the worktree before running `tests/unit` |
| Removing a `<style>` block under the dev server | Vite keeps requesting the old style module: 404s in the console and an error overlay that names a line of the script | `bow-stack restart frontend` before judging the page |
| DOM and pixel comparison for a "zero visual effect" claim | The Nuxt devtools badge animates, so two shots of the same page always differ in one small box at the bottom | Compare the DOM (without `data-v-*`) and ignore that box; mock the API with Playwright `route` to reach states the DevBox has no data for |
| Citations outside `client_profiles.py` | `tests/unit/test_client_classification.py` cites client lines in its reason strings and no test checks them: 20 went stale without any failure | Run `python tools/agent/repoint_client_citations.py` after editing any backend file (it covers `backend/app` and `backend/tests`, can be run repeatedly, and `--check` exits 1 if a citation would move). Older drift exists on `main` and is not fixed: e.g. `powerbi_client.py:2267` in `client_profiles.py` is 450 lines from the text it was written for |
| A fix-up tool that is not idempotent | The first citation tool shifted already-corrected numbers when run twice; `test_renderer_completeness` caught it | Derive the target from the base revision every time, never from the number currently in the file |
| An unused variable that keeps a query | `x = (await db.execute(...)).scalar…()` with `x` never read is either a dead query or a missing step; dropping the name hides which | Leave it and report it (two such sites, see P1.10) |
| Ruff ignores `_names` for F841 | Deleting `x = _obj.render()` leaves `_obj = …` dead and unreported | Re-read the block by hand after an F841 pass |
| ESLint and several findings in one statement | Two unused names in one destructuring produce overlapping edits | Apply from the end of the file and re-run until a pass changes nothing |
| Hot files in a wide automated pass | The first P5.11 commit touched the four frontend hot files with 72 others | The next commit put them back to `main` and they got their own; keep the hot list in the tool, not in memory |
| A unit test that evaluates a component's script | `tests/unit/affectedDashboardsConnection.mjs` extracts functions from `AffectedDashboards.vue` and runs them with a fixed scope; a new composable call inside them is undefined there. The date it formats goes into a prompt text, not onto the screen | Run the whole `tests/unit` suite after a wide frontend pass, not only the tests of the new helpers; leave text built for the model alone |
| The full backend unit suite next to the running app | The DevBox backend stopped answering HTTP once while the suite ran (scheduler jobs kept logging); `bow-stack restart backend` fixed it, cause not found | A blank page with no console error: check `bow-stack status` before suspecting the change |
| Stashing new composables under the dev server | Before/after captures with `git stash -u` remove and re-add auto-imported files | `bow-stack restart frontend` after the stash and again after the pop |

## Appendix C — Vulture triage (P2.10)

`uv tool run vulture app --min-confidence 80` on 2026-12-20: 32 findings. (Vulture also
reports two files it cannot parse, `core/sqlx_parser.py:204` and `schemas/data_source_schema.py:1`;
both are fine for Python, the tool trips on a comment and a docstring.)

| Finding | Count | Verdict |
|---|---|---|
| Unused variable that is a required callback or protocol parameter (`flush_context`, `instances`, `cargs`, `exc_value`, `__context`, `master_key_identifier`) | 12 | Keep: the caller dictates the signature |
| Unused variable that is a function parameter no caller's value is read from (`persona`, `intelligent_limit`, `max_context`, `max_selected`, `hide_settings`, `file_total`, `force_global`, `keywords_fn`) | 10 | Follow-up with P1.10: each needs its callers checked before the parameter can go |
| Unused import | 5 | Known: two kept on purpose (`_MAX_RETAINED_IMAGES`, generated `process_pb2`), two in line-cited or excepted files, one in a `TYPE_CHECKING` block |
| `ai/llm/clients/base.py:60` `if False: yield` after `raise` | 2 | Keep: it is what makes the method an async generator |
| `data_sources/clients/bigquery_client.py:352` code after `return` | 1 | Real dead code (5 lines). Not removed yet: check the file's cited line numbers first |
| `services/sandbox/service.py:1279` `return run` after a `try` whose every path raises or returns | 1 | Real dead code; one line |
| `ai/tools/implementations/search_files.py:356` `if True:` | 1 | Real: a leftover from a removed condition; de-indent in a tool-focused change |
