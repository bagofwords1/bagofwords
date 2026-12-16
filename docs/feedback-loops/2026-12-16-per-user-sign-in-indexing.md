# Feedback Loop — "every per-user sign-in should index the member's catalog, just like OAuth"

A member of a `user_required` (per-user) connection is answered only from their
own catalog. OAuth sign-in has always queued a background per-user indexing
run for it. The other ways a member signs in did not do the same: a manual
token or login (Jira DC, Confluence DC, SharePoint Server, Teamcenter, …)
queued nothing until PR #2195, and #2195 then left file sources out; credentials
saved on an agent (`/api/data_sources/{id}/my-credentials`) crawled the source
inside the save request. #2195 also added a catch-up that crawled a missing
catalog inside the agent's schema build, on the agent's own database session.

The claim validated here: every per-user sign-in (OAuth, manual token or
login, credentials saved on an agent) queues the same background run, file
sources included; and a member whose catalog was never built gets that run
from their next question, without the prompt crawling or waiting.

## Root cause (validated)

- `backend/app/services/connection_service.py` `save_windows_user_credentials`
  (manual login): on #2195, `_start_member_catalog_sync` skipped every type in
  `FILE_SOURCE_TYPES` (SharePoint Server, Confluence DC, Exchange, Documentum,
  KMS); OAuth (`routes/connection_oauth.py`) skips only tool providers.
- `backend/app/services/user_data_source_credentials_service.py`
  `upsert_my_credentials` / `patch_my_credentials`: called
  `get_user_data_source_schema` inline, so the save waited for a full crawl.
- `backend/app/ai/context/builders/schema_context_builder.py`
  `_warm_empty_overlay` (#2195): `_sync_user_overlay_for_connection(self.db, …)`
  crawled inside the build and committed or rolled back the agent's session.
- Found in Loop B, not by any test: starting the run from a second session
  while the agent's session holds uncommitted writes waits on SQLite's write
  lock (`database is locked` after a ~33 s stall, then no run at all).
- Found in Loop B: after a member signs in from the home page's sign-in strip,
  `frontend/components/prompt/DataSourceSelector.vue` kept its copy of the
  agent list from mount, so the composer still had no usable agent and Send
  stayed disabled until the page was reloaded.

## Loop A — deterministic (no external services)

The Jira and Confluence mocks run in-process on a real socket; the database
driver is stubbed for the per-agent case.

```bash
cd backend
export BOW_DATABASE_URL=sqlite:///db/app.db TESTING=true
uv run pytest tests/unit/test_member_catalog_sync.py \
  tests/e2e/test_member_catalog_sync.py tests/e2e/test_jira_dc.py -q
```

Against #2195's code (fix stashed): 5 fail, for the right reasons —

```
FAILED test_member_catalog_sync.py::test_saving_a_member_login_indexes_that_members_own_catalog[alice-file-source]
FAILED test_member_catalog_sync.py::test_saving_a_member_login_indexes_that_members_own_catalog[bob-file-source]
FAILED test_member_catalog_sync.py::test_credentials_saved_on_an_agent_index_the_members_catalog_in_the_background[alice]
FAILED test_member_catalog_sync.py::test_credentials_saved_on_an_agent_index_the_members_catalog_in_the_background[bob]
FAILED test_jira_dc.py::test_the_agent_indexes_a_signed_in_member_whose_catalog_was_never_built
```

`test_the_backstop_never_writes_through_or_waits_on_the_agents_own_transaction`
was added after Loop B and fails against this fix's first version (which
started the run from a second session inside the build): no run, no note.

With the fix: all pass. `test_members_read_issues_as_themselves` (red in
#2195's CI on postgres) now waits for the members' sign-in runs before reading
the mock's request log.

## Loop B — live, real LLM, real browser

Stack: `tools/agent/boot_stack.sh --dev`, `seed_org.py --invite alice@example.com
--invite bob@example.com`, `setup_haiku_llm.py` (Claude Haiku 5.5, key from
`ANTHROPIC_API_KEY`, never written anywhere). Pin `BOW_ENCRYPTION_KEY` before
booting: without it every backend restart makes stored secrets unreadable.

Per-user sources are real connector types on the repo's mock servers, where
each identity sees different data:

| Agent | Member sign-in | alice@ | bob@ | admin (service account) |
|---|---|---|---|---|
| Jira DC (tables) | token / username+password | `alice`: OPS, HR, **SEC** | `bob`: OPS, HR (one OPS issue hidden) | `svc`: OPS, HR |
| SharePoint Server Lists (NTLM) | Windows login | `dana`: 5 lists incl. **Salaries** | `noa`: 4 lists, no Salaries | `svc-sharepoint`: 5 lists |

```bash
cd backend
uv run python ../tools/jira/mock_jira_server.py --port 8098 &
uv run python ../tools/agent/mock_sharepoint_lists_server.py --port 8444 &
uv run python ../tools/agent/per_user_catalog_setup.py > agents.json
uv run python ../tools/agent/per_user_catalog_run.py ../media/per-user-sign-in --agents agents.json
```

`per_user_catalog_run.py` drives `per_user_catalog_ui.mjs` (Playwright, as the
person: sign in to the app, Sign in chips on the home page, the credentials
modal, a question in the composer) and after each scenario snapshots the
database (`per_user_catalog_monitor.py`: sign-ins, every indexing run with its
trigger and who started it, each person's catalog) and the backend log.

| Scenario | Result | Evidence |
|---|---|---|
| alice signs in (Jira token, SharePoint `dana`), asks Jira | PASS — OPS 12, HR 2, SEC 1 | both saves `indexing_started=true`; two `sign_in` runs by alice, completed in < 1 s |
| alice asks which SharePoint lists she sees | PASS — 5 lists incl. Salaries | her own catalog: 5 tables |
| bob signs in (Jira username+password, SharePoint `noa`), asks Jira | PASS — OPS 11, HR 2, no SEC | `sign_in` runs by bob |
| bob asks SharePoint | PASS — 4 lists, no Salaries | his catalog: 4 tables |
| admin asks Jira / SharePoint | PASS — OPS 12, HR 2 / 5 lists | service-account catalog, unchanged |
| bob's catalog removed (pre-fix account), bob asks Jira | PASS — answered from his data | his question queued 2 `sign_in` runs (Jira 16, SharePoint 4) from the schema build; no stall, no lock |
| bob asks again | PASS | |

Before the SQLite fix, the catch-up scenario stalled the prompt ~33 s and
logged `schema_context: could not start the member catalog run … database is
locked`; before the composer fix, a member who signed in from the home page
could not send a question until they reloaded.

## The fix

- `backend/app/services/member_catalog_sync.py`: `start_member_catalog_sync`
  (OAuth's rule: every connection with a catalog, file sources included; never
  raises, rolls back on failure) and `request_member_catalog_sync` (queue the
  run from the indexing worker's own loop and session; deduplicated; retried
  while the database is busy) plus `backstop_should_start` (never indexed → yes;
  in flight, finished or stopped → no; failed → after 10 minutes).
- OAuth callback, manual login and per-agent credentials all call the helper.
  Credentials saved on an agent whose connection also serves other agents keep
  that agent's own sync, since a connection-wide run would read them through
  whichever agent comes first.
- Schema build: reads only; asks for the run and renders
  `<indexing_connections>` so the agent says the catalog is still indexing
  instead of concluding there is no data.
- `DataSourceSelector.vue`: follows the shared agent list, so a sign-in from
  anywhere on the page makes the agent usable at once.

## Regression notes

- Unrelated failures seen in this sandbox and reproduced with the fix stashed:
  `test_sharepoint_onprem.py` (the sandbox's `REQUESTS_CA_BUNDLE` reaches a
  TLS-verify assertion; passes with it unset) and `test_connection_oauth_flow.py` /
  `test_oauth_connection_recovery.py` (no `libodbc` here for the MS Fabric client).
- Not fixed here: the first scheduled index of a freshly created connection
  failed once with "User credentials required" right after a backend restart
  (a manual reindex succeeded); `per_user_catalog_setup.py` reindexes once
  when that happens.
