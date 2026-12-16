# Feedback Loop — "auto-refresh on saved queries doesn't seem to run, so the agent was answering from stale stored rows"

Saved queries (entities) carried `auto_refresh_enabled`, `auto_refresh_interval`
and `auto_refresh_interval_unit` columns, but nothing set them and nothing read
them. Every reader of a saved query — the agent's per-turn context, the
`describe_entity` tool, `load_entity` in generated code and dashboards, the
query's own page — was served the snapshot stored by the last manual Run,
however old. The workaround was an instruction telling the agent to re-run
queries, which relies on the LLM.

The feature built here is a **live** saved query: with the flag on, every read
runs the query (for the reader, with their access), optionally reusing a result
within a max age. There is no timer: a live query nobody reads costs nothing.

## Root cause (validated)

- **The setting could not be stored.** `EntityCreate` inherited the fields but
  `EntityService.create_entity` never copied them; `EntityUpdate` and
  `EntityFromStepCreate` did not have them (`backend/app/schemas/entity_schema.py`).
  No UI offered them.
- **Nothing read it.** No scheduler, service or tool referenced
  `auto_refresh_*` outside the model and schemas.
- **Every read path served the stored snapshot:**
  - per-turn agent context: up to 5 stored rows per entity, with no time
    (`backend/app/ai/context/sections/entities_section.py`,
    `backend/app/ai/context/builders/entity_context_builder.py`);
  - `describe_entity` (and the MCP `describe_entity`): stored rows unless the
    agent passes `should_rerun` (`backend/app/ai/tools/implementations/describe_entity.py`,
    `backend/app/ai/tools/mcp/entities.py`);
  - `load_entity`: `EntityService.resolve_entity_data_and_access_for_user` returns
    `entity.data` (`backend/app/services/entity_service.py`);
  - @-mentions: stored sample rows (`backend/app/ai/context/builders/mention_context_builder.py`).
- **A failed run stamped the refresh time.** The failure branch of
  `run_entity_with_update` set `last_refreshed_at = utcnow()` without new rows.
  That made old rows look freshly refreshed and expired every reader's cached
  result. With a max age it would also make old rows count as fresh.

## Loop A — deterministic reproduction (no external services)

A real SQLite agent whose table changes between the run that stored the
snapshot and the read, so a stale read shows as the old value. The agent's
tool is driven directly (no LLM).

```bash
cd backend
uv sync --frozen --extra dev
export BOW_DATABASE_URL="sqlite:///db/app.db" TESTING=true
uv run pytest tests/e2e/rbac/test_entity_live_reads.py -m e2e -q
```

On the base code (fix stashed, tests kept): **18 failed, 5 passed**, each for
the intended reason:

```
test_the_live_setting_is_saved_and_changed_like_any_other_field     assert False is True   (setting dropped)
test_an_incomplete_or_unknown_max_age_is_refused[bad0..3]          200, not 422
test_describe_entity_serves_current_rows_only_for_a_live_query[True-admin|member]
                                                                    "a live query is run when the agent loads it"
test_load_entity_reads_a_live_upstream_current[True-admin|member]   assert [1] == [378]   (stored value served)
test_a_live_query_reuses_a_result_within_its_max_age               assert [1] == [312]
test_the_agent_context_shows_stored_rows_only_...[True|False]      EntityItem has no 'live'
test_opening_a_live_query_runs_it_and_...                          assert [124] == [1]
test_opening_a_live_query_within_its_max_age_does_not_run_it
test_an_auto_run_carries_no_values_or_edits                        200, not 400
test_a_failed_run_keeps_the_rows_and_the_time_...[True|False]      '…17:26:25.08Z' == '…17:26:24.79Z'   (failure moved the time)
test_a_live_query_that_fails_is_reported_without_its_old_rows      assert (True is False)
```

## Loop B — live confirmation (full stack, real browser)

```bash
tools/agent/boot_stack.sh --dev
cd backend && uv run python ../tools/agent/seed_org.py --demo --invite member@example.com
uv run python ../tools/agent/live_entity_setup.py /tmp/live/state.json   # Meters agent + 2 queries, stored rows 100/200
cd .. && export BOW_CHROMIUM=/opt/pw-browsers/chromium                    # cloud sandbox only
node tools/agent/live_entity_ui.mjs /tmp/live/state.json /tmp/live/out after
node tools/agent/live_entity_save_ui.mjs /tmp/live/state.json /tmp/live/out
```

`live_entity_ui.mjs` changes the source to 111/222 after both queries stored
100/200, opens each query page as the admin, then changes it to 333/444 and
opens the live one as a member. For the "before" leg, stash `backend/app`,
`frontend/components` and `locales`, then restart the backend
(`tools/agent/restart_backend.sh db/agent.db`, relative to `backend/`).

| | before (base) | after (fix) |
|---|---|---|
| Admin opens the live query | no run, **100/200** (stale) | `POST /run {"auto":true}`, Live badge, **111/222** |
| Admin opens the normal query | 100/200 | no run, 100/200 (unchanged by design) |
| Member opens the live query | 100/200 (stale) | **333/444**, "Only you see this result" |
| Edit dialog | no setting | "Live data" toggle + "Reuse results for" |

`live_entity_save_ui.mjs` turns Live on (5-minute max age) for the normal
query in the edit dialog: the PUT carries `auto_refresh_enabled: true,
auto_refresh_interval: 5, auto_refresh_interval_unit: "minutes"` (200). Before
saving, the page showed 100/200 while the source held 343/454; reopened after
saving, it shows 343/454. The same form in Hebrew renders right-to-left.

Screenshots: `media/pr/live-saved-queries/`.

## The fix

- `backend/app/services/entity_live.py` (new): `is_live`, `max_age`, `is_fresh`.
  No max age means every read runs.
- **Setting it:** `LiveSettingsInput` validates the max age (both fields or
  neither, unit in minutes/hours/days, interval 1–10000) for create, update and
  save-from-step. `apply_live_settings` stores only the fields a save sent.
- **Reading it:**
  - `run_entity_for_user` — a cached per-user result of a live query is reused
    only within its max age;
  - `resolve_entity_data_and_access_for_user` (`load_entity`) — a live query is
    run for its reader. An anonymous reader keeps the old rules;
  - `describe_entity` and the MCP `describe_entity` — a live query always goes
    through the run path. A failed run never falls back to old rows;
  - agent context and @-mentions — no stored rows for a live query, a factual
    "Live query" note and `live="true"`. Queries that are not live now carry
    `refreshed_at`.
- **The page:** `POST /entities/{id}/run {"auto": true}` runs a live query
  unless the rows the caller would see are within the max age. It never runs a
  query that is not live, and refuses values or edits (400). The query page
  calls it on open and shows the stored rows until the current ones arrive.
- **Failed runs** no longer stamp `last_refreshed_at`.
- **UI:** `EntityForm` (edit dialog, new query, report Save Query) gets the
  toggle and max-age select. `EntityDetailPanel` shows a Live badge and
  "Getting current data…". Strings in en/es/he.

After the fix: **26 passed** (`tests/e2e/rbac/test_entity_live_reads.py`,
including 3 save-from-step cases).

## What this proves / regression notes

- Every reader of a live query (agent tool, `load_entity`, agent context, the
  page, admin and member) gets rows run now. Queries that are not live behave
  exactly as before.
- Regression run, all green: the entity, describe, loadables, MCP, mention and
  context suites (216 tests) plus `tests/e2e/test_connection_rate_limit.py` and
  `tests/e2e/rbac/test_connection_management_identity.py`.
- `test_an_entity_run_refusal_survives_a_failed_save_of_the_refresh_time`
  asserted the removed behaviour (a refused run saves a refresh time). It is now
  `test_an_entity_run_refusal_writes_nothing_even_with_the_database_down`:
  the refusal still reaches the caller, and nothing is written. It fails on the
  base code with the old "Refresh time … was not saved" log.
- Not exercised with a real LLM (the sandbox has none configured). The tool and
  the context section the planner reads are covered directly by Loop A.
- Environment note, not caused by this change: during Loop B the backend
  stopped answering HTTP after several browser sessions were closed while
  holding `/api/reports/activity/stream`. It happened on the base code too.
  Restarting the backend cleared it.
