# AGENTS Guidelines for backend tests

The recurring failure mode in this suite is **overfit tests**: tests that
encode one reproduction scenario or today's incidental output instead of the
behavior we actually promise. Overfit tests pass while the feature is broken
for every input except the one in the test, and they break on harmless
refactors — both destroy trust in the suite. The rules below exist to prevent
that.

## Layout & how to run

| Dir | What belongs there | Run |
|-----|--------------------|-----|
| `unit/` | Pure logic, single service/helper, no HTTP. Opens a DB session? Mark it `@pytest.mark.db` (or `pytestmark = pytest.mark.db` for the module) — unmarked unit tests get no database at all | `uv run pytest tests/unit` |
| `e2e/` | Full API flows through `test_client` (routes → services → DB). `tests/e2e/conftest.py` marks every test here `e2e` (CI selects with `-m e2e`; before that hook, unmarked tests were silently skipped) | `uv run pytest tests/e2e -m e2e --db=sqlite` |
| `ai/` | Agent/planner behavior (needs `OPENAI_API_KEY_TEST`) | `uv run pytest -m ai` |
| `evals/` | LLM quality evals | manual |
| `integrations/` | Real third-party credentials (`integrations.json`) | manual / CI-gated |
| `fixtures/` | Shared pytest fixtures — **use these, don't hand-roll seeding** | — |

- `--db=sqlite` (default, fast) / `--db=postgres` (testcontainers) /
  `--db=external` (pre-set `TEST_DATABASE_URL`, for sandboxes without Docker).
  CI runs sqlite on pull requests and **both** sqlite and postgres on main —
  your test must pass on both, and a Postgres-only failure shows up after the
  merge, so run `--db=postgres` yourself when a change touches SQL; never
  rely on sqlite quirks (case-insensitive LIKE, loose typing, insertion order).
  **DevBox (`BOW_SANDBOX_DEVBOX=1`):** `TEST_DATABASE_URL` is pre-set to the
  running app's own database there, and both `--db=postgres` and `--db=external`
  use a pre-set value — so they would reset the DevBox's data. Point
  `TEST_DATABASE_URL` at a throwaway database first (e.g. a separate
  `devbox_postgres_deploy` instance; a DevBox has no Docker for testcontainers).
  `--db=sqlite` ignores it and is safe.
- The autouse `run_migrations` fixture gives every e2e/ai test a fresh,
  fully migrated database: the alembic chain runs **once per session** into a
  template (a SQLite file / a `<db>_template` Postgres database) and each test
  gets a clone (file copy on SQLite). On Postgres each worker clones its
  database once and then resets it in place before every test — rows deleted,
  the template's seed rows and sequences restored — because a per-test
  `DROP DATABASE` forces a server checkpoint that cost seconds per test under
  load. Tables the app creates at runtime are dropped, and a test that changes
  the schema (say, by re-running a migration) is caught by a schema
  fingerprint and gets a full re-clone. Under xdist each
  worker owns its own database on one shared Postgres container; a pre-set
  `TEST_DATABASE_URL` with `--db=postgres` reuses that server instead of
  starting a container. Set `TESTING=true` when running anything by hand.
- The dashboards `corpus` and `migrated_corpus` fixtures really build once per
  worker, then every test starts from a restored copy of that database, its
  files and its `Corpus` object (`tests/fixtures/dashboard_corpus/reuse.py`).
  A test may change anything, schema included. Ids repeat from test to test,
  so a new process-wide cache keyed by a row id must be cleared there.
- Per-test overhead is what makes this suite slow, not the tests: don't add
  `sleep`s, don't start background loops you don't drain, and never leak a
  pooled connection across the test boundary. On Postgres the app engine pools
  connections but only reuses one on the event loop that opened it — keep that
  in mind before building a second engine or a long-lived loop in a test.
- `test_client` runs all requests of a test on one event loop per test
  (`tests/fixtures/client.py`), so pooled connections are reused within the
  test and released when the loop stops at the test boundary. Tasks a request
  spawns are still cancelled when it returns, but executor work it started is
  joined at the end of the test, not at the end of the request. A test that
  issues `test_client` requests from more than one thread (a
  `ThreadPoolExecutor`, a `threading.Thread`, `asyncio.to_thread` inside a
  mocked provider) must be marked `@pytest.mark.per_request_loop`, which gives
  each of its requests a loop of its own. `BOW_TEST_PER_REQUEST_LOOP=1` does
  that for every test (the kill switch, for A/B runs and debugging; the `-m ai`
  CI step uses it; any other value than 1/true/yes or 0/false/no stops the
  run). An unmarked test with requests from two threads in flight at once
  fails (whichever thread came first), as does one with a request still
  running when its loop has to stop, a task that raises while being cancelled
  (at a request's end or at the loop's final stop), or a failed loop
  cleanup. The terminal summary prints the loop mode and one
  `test_client loop` line per worker; any non-zero counter there is a problem
  to investigate.
- Pass the `tests/e2e` path, not just `-m e2e`: without it pytest imports the
  whole tree (~11.5k tests) before deselecting, ~110s per xdist process.

## Anti-overfit rules

1. **Test the contract, not the implementation.** Go through the public
   surface — HTTP routes via `test_client` (e2e) or a service's public methods
   (unit). Never assert on private helpers, internal call order, or
   `mock.assert_called_once_with(...)` chains for code we own. If renaming an
   internal function breaks your test while behavior is unchanged, the test is
   wrong.
2. **Assert invariants, not incidental values.** Assert the fields and
   properties the behavior promises (`status_code == 403`, `error_code ==
   "..."`, `len(rows) > 0`, `total == created_count`) — not exact
   human-readable message strings, not exact float formatting, not response
   ordering unless ordering IS the contract, not IDs beyond "present and
   well-formed".
3. **Generalize regression tests past the bug report.** A repro test that only
   encodes the reported scenario ("second admin sees 0 tables") should land as
   the general invariant ("any org admin with a valid token sees the canonical
   catalog"). Name the test after the behavior, not the incident. Vary the
   magic values from the report — if the test only passes with the reported
   values, you've tested the anecdote.
4. **Mock at boundaries only**: LLM providers, OAuth/identity providers,
   external data-source drivers (ODBC/HTTP), SMTP, clocks. Everything inside
   the app (services, models, DB) runs real — that's what e2e means here.
5. **Seed through fixtures/API, not raw SQL.** Use `tests/fixtures/*`
   (`create_user`, `login_user`, `create_organization`, …) which go through the
   real endpoints. Direct DB writes are a last resort for states the API can't
   produce, and need a comment saying why.
6. **Every test must be able to fail.** Before committing, break the code (or
   stash the fix) and watch the test fail for the right reason. A test born
   green against broken code is worthless. No `assert True`, no try/except
   swallowing the assertion, no asserting only that "no exception was raised".
7. **Both roles, not just admin.** For anything permission-adjacent, cover the
   non-admin path too — permission gaps are this codebase's recurring bug
   class (see `e2e/rbac/`).
8. **No time/order flakiness.** No `sleep`-based synchronization, no wall-clock
   assertions (use the clock utilities — see `unit/test_clock.py`), no
   dependence on test execution order; every test owns its data (unique names
   via `uuid`, as the fixtures already do).
9. **Snapshot/golden assertions need review.** Never paste actual output into
   the expected value without verifying by hand that the output is *correct*,
   not merely *current*.

## Keeping the suite small

The suite grew faster than the code it tests, mostly one new file per change.
Every test is code somebody has to keep passing.

- **Extend before you add.** Find the test file that already covers the
  module or route (`grep -rl "<module>" tests/`) and add to it. Create a file
  only for a module or flow that has none.
- **One test per behavior, not per input.** If two cases run the same lines
  and can only fail together, keep one. Use `parametrize` for inputs that hit
  different branches, and keep a product of lists (every function × every
  spelling) for where the product is the contract: pull requests run only a
  sample of those (`--sample-params`, see `tests/param_sample.py`).
- **No test for one alembic revision.** A test that upgrades, downgrades or
  backfills revision X is dead weight once X is merged. Migrations as a whole
  are covered by the fixtures that build every test database from the chain.
- **No assertions on source text.** `inspect.getsource`, reading a `.py`,
  `.vue` or `.ts` file and matching a regex: these pin the spelling, not the
  behavior. A check that two real lists agree (permissions used in the
  frontend exist in the registry) is fine.
- **Delete with the code.** When a change removes or replaces behavior, remove
  its tests in the same change.

## Placement guide

New endpoint or flow → `e2e/`. Pure logic extracted from a service → `unit/`.
Planner/tool behavior → `ai/`. Needs real third-party credentials →
`integrations/` (secrets via env/`integrations.json`, never committed).
Reproduction for a reported bug → start from the **sandbox-feedback-loop**
skill, land the generalized version per rule 3.
