# Feedback Loop — "all of the agent's saved queries disappeared, and today's reports too"

An organization runs agents nested several folders deep and drives them
through the API. A manager of the top folder saved queries on an agent several
levels down. Running those queries started failing, then every saved query on
the agent vanished for everyone except the full admin, and the manager's own
conversations from that day disappeared from their sidebar and from
/monitoring. "Can query" users saw 1 of 10 queries; a query set to Published in
the editor stayed invisible to them; a full admin opening one of the vanished
conversations got 404.

The claim validated here is that one mechanism caused most of this (a
monitoring-data marker, `bow_source_access`, that spread to work which never
read monitoring data and then hid it), plus five independent rule gaps (#8–#13)
that compounded it. The loop rebuilds the same shape with **synthetic names
only**:

```
Root/                      lead: Manager (user share)
  Region A/
    Team 1/                "Team 1 managers" group: Manager; "Analysts" group: Viewer
      Agent Alpha          alpha.analyst: direct "query" grant
      Agent Beta
  Region B/
    Team 2/
      Squad X/             squad.analyst: Viewer (user share)
        Agent Gamma
Agent Outside              (no folder; only the admin manages it)
```

## Root cause (validated)

The built-in BOW source (`ds_clients["bow"]`) lets code read agent-run history
(monitoring). Rows it returns are stamped with a marker,
`bow_source_access = {report_ids, scope_ids, principal_id, …}`, and anything
carrying the marker is shown only to people who could read every one of those
runs *right now*. On main:

| # | What breaks | Where (origin/main) |
|---|---|---|
| 1 | The marker's `scope_ids` records **every agent the reader manages**, not the agents whose runs were returned, so readers must manage that whole set | `backend/app/services/bow_source_service.py:270` |
| 2 | Saving any step copies the **conversation's** marker onto the saved query, so a plain SQL query saved in a conversation that once read monitoring is marked | `backend/app/services/entity_service.py:626-630` |
| 3 | Merely listing a marked query into a conversation's context marks that conversation, which then marks every query saved from it | `backend/app/ai/context/builders/entity_context_builder.py:162-164` |
| 4 | The marker is re-checked against the **current** state of every source conversation, including other people's; a later run on an agent you don't manage locks you out of your own work | `backend/app/services/bow_source_access.py:12-60` |
| 5 | No owner exemption: marked queries and conversations disappear from their own author | `bow_source_access.py:181` (`visible_reports_clause`), `:225` (`visible_entities_clause`) |
| 6 | "Can query" readers always fail the check (it needs *manage* on at least one agent), so they see only unmarked queries | `backend/app/core/console_access.py:239-250` |
| 7 | The marker can't be seen or cleared in the UI; refusals are a bare 403/404 | (no UI) |
| 9 | /monitoring shows a scoped manager a conversation only if every agent its runs were *exposed* to is one they manage; a folder-wide run exposes every agent in the folder, so their own conversations vanish | `backend/app/services/folder_monitoring.py:187-228` |
| 10 | Deleting a saved query, or the agent/folder/connection it lives on, **hard-deletes** it | `entity_service.py:1116` (called from `data_source_service.py` agent deletion) |
| 11 | A saved query is linked to every agent of the conversation (or none, in folder conversations), not the agents its code ran on | `entity_service.py:664-674` |
| 12 | Setting a suggestion to "Published" in the editor changes only `status`; it stays `private_status=published, global_status=suggested`, so readers never see it | `entity_service.py:1643` (`_handle_admin_edit`) |
| 13a | The planner, `describe_entity` and the MCP describe tool offer any `status == published` row; the /agents list applies the full catalog rule, so the agent uses queries its user can't see | `entity_context_builder.py:64`, `ai/tools/implementations/describe_entity.py`, `ai/tools/mcp/entities.py:206` |
| 14 | A full admin is refused marked conversations whose source conversations lost a knowledge revision | `bow_source_access.py:35-42`, `folder_knowledge.py:133` |

#8 (admin 404 when a report's recorded agent was deleted) is fixed separately
by the open admin-exemption PR and is not touched here. #13b (legacy
`data_source_memberships` counted in some checks only) is out of scope.

## Loop A — deterministic reproduction (no external services)

`backend/tests/e2e/rbac/test_saved_query_lineage.py` builds the tree above
through the real HTTP API as each person (folder shares, group shares, a direct
grant), seeds agent-run history with the suite's `seed_agent_executions`
fixture, and asserts the invariant for each issue. One test per issue:

```bash
cd backend
export BOW_DATABASE_URL="sqlite:///db/app.db" TESTING=true
uv run pytest tests/e2e/rbac/test_saved_query_lineage.py -m e2e --db=sqlite -p no:cacheprovider -W ignore
```

Observed on origin/main (fix stashed) — **16 failed** (the migration test fails on main because the `entlink01` revision does not exist there):

```
FAILED ...::test_saved_query_links_to_the_agent_its_code_queries                       #11  {alpha, beta} == {alpha}
FAILED ...::test_query_saved_in_a_monitoring_conversation_is_visible_to_every_reader_of_its_agent   #2 #6  analyst: id in set()
FAILED ...::test_listing_saved_queries_into_a_conversation_does_not_mark_it             #3
FAILED ...::test_author_keeps_their_conversation_after_a_source_conversation_changes    #4 #5  id in []
FAILED ...::test_author_keeps_their_folder_conversation_after_losing_the_folder         #9
FAILED ...::test_author_sees_their_own_runs_in_monitoring                               #9
FAILED ...::test_marker_requires_only_the_agents_the_rows_came_from                     #1  scope_ids = every managed agent
FAILED ...::test_full_admin_opens_marked_conversations_whose_sources_lost_knowledge     #14 403 == 200
FAILED ...::test_monitoring_query_shares_no_rows_and_checks_each_runner                 lead's rows served to others
FAILED ...::test_older_marked_queries_keep_working                                      backward compatibility
FAILED ...::test_can_query_readers_run_an_older_marked_plain_query_with_parameters      describe_entity: "Code execution failed: access.denied"
FAILED ...::test_deleted_queries_can_be_restored                                        #10 GET entities/deleted: 404
FAILED ...::test_queries_deleted_with_their_agent_come_back_as_their_authors_drafts     #10
FAILED ...::test_publishing_a_suggestion_puts_it_in_the_catalog                         #12 published + suggested
FAILED ...::test_planner_offers_exactly_the_catalog_the_list_shows                      #13a
FAILED ...::test_older_rows_are_repaired_by_the_migrations                              #11 #12 existing rows
```

## Loop B — live confirmation as real users (Playwright)

A booted stack, seeded through the HTTP API with the same tree, driven in a real
browser as each person. No LLM is needed: the steps are run through the query
API, the agent-run history comes from the seed fixture.

```bash
tools/agent/boot_stack.sh --dev
cd backend
uv run python ../tools/agent/seed_org.py --invite lead@example.com --invite team.manager@example.com \
  --invite analyst@example.com --invite alpha.analyst@example.com --invite squad.analyst@example.com \
  --invite outsider@example.com
TEST_DATABASE_URL=sqlite:///db/agent.db \
  uv run python ../docs/feedback-loops/2026-12-02-saved-query-monitoring-lineage.seed.py > /tmp/lineage-seed.log
# the JSON summary is the last thing printed (log lines come first)
python3 -c "import sys;t=open('/tmp/lineage-seed.log').read();print(t[t.rindex('\n{')+1:])" > /tmp/lineage-seed.json
cd ../frontend
node ../docs/feedback-loops/2026-12-02-saved-query-monitoring-lineage.verify.mjs /tmp/lineage-seed.json /tmp/lineage-evidence
```

The seeder replays the reported sequence: the lead reads run history, queries
Agent Alpha in the same conversation and saves that query published; saves a
monitoring query too; later an admin conversation that fed the lead's
monitoring rows reaches Agent Outside; an analyst starts a Team 1 folder
conversation, then the Analysts group loses Team 1.

To reproduce the reported state faithfully, the seed was run against a stack
on **origin/main** (old code writes the old markers and links), then the
same database was upgraded to the fix (`alembic upgrade head`, which runs
`entpub01` and `entlink01`) and re-verified. That second run is also the
backward-compatibility check: every row was written by the old code.

| Check (as whom) | origin/main | fix + migrations |
|---|---|---|
| lead-sidebar-shows-own-conversation (lead) | FAIL | PASS |
| lead-opens-own-conversation (lead) | FAIL (access denied) | PASS |
| alpha-reader-sees-saved-query-on-agent ("can query" reader) | FAIL (0 queries) | PASS |
| alpha-reader-opens-saved-query-with-rows | FAIL | PASS |
| alpha-reader-sees-monitoring-query-without-rows | FAIL | PASS |
| alpha-reader-running-monitoring-query-is-told-why | (no such message) | PASS |
| analyst-sidebar-keeps-own-folder-conversation (analyst, group lost the folder) | FAIL | PASS |
| analyst-opens-own-folder-conversation | FAIL | PASS |
| other-person-cannot-open-the-folder-conversation (other branch) | PASS | PASS |
| other-branch-reader-cannot-open-the-saved-query | PASS | PASS |

**origin/main: 2/9 — fix: 10/10.** The two checks that pass on main are the
negative controls (nobody gains access). Before/after screenshots are in
`media/pr/saved-query-monitoring-lineage/`.

## The fix

Decision taken with the product owner: **trust the runner**. A saved query is
never stamped. A query that reads monitoring data re-checks the *runner's* own
monitoring access every time it runs, and its rows are never stored or shared.
A conversation is marked only where it really placed stored monitoring rows.

| # | Change | Where |
|---|---|---|
| 1 | The marker's `scope_ids` = the agents the returned runs were exposed to / used / pinned on (never wider than the reader's scope) | `bow_source_service.py` `_contributing_agents` |
| 2, 6 | No marker on saved queries. `visible_entities_clause` no longer hides anything; the agents a query is attached to decide who sees it | `entity_service.py` `create_entity_from_step`, `bow_source_access.py` |
| 3 | Listing a query marks nothing; only an *older* query's stored monitoring rows, actually served, mark the conversation | `entity_context_builder.py` |
| 4, 5 | The stamp's principal (and a report's owner) skips the revision re-check; owners always see their own conversations | `bow_source_access.can_read(owner_id=…)`, `visible_reports_clause` |
| — | Monitoring queries: the BOW client is installed with `record=False` for saved queries: the runner's console scope decides, rows are returned but never persisted; a runner without monitoring access gets an explicit 403 "This saved query reads monitoring data (run history)…" | `bow_client.py`, `entity_service.run_entity_for_user` / `run_entity_with_update`, `viewer_data_policy.py`, `loadables.py` |
| 7 | Refusals say why: a new typed error `entity.monitoring_run_refused`, translated in every shipped locale, instead of a bare 403/404 | `errors/codes.py`, `locales/*.json` |
| 9 | Scoped managers' monitoring always includes their own conversations and runs (`ScopeIds.owner_id`), and folder conversations stay **readable** by their author (`can_read_folder_output(author_reads=True)`, used only for view routes and listings; continuing the conversation still needs the folder) | `folder_monitoring.py`, `console_access.py`, `console_service.py`, `folder_service.py`, `derived_access.py` |
| 10 | Soft delete (`deleted_at` + a global ORM filter), `GET /entities/deleted`, `POST /entities/{id}/restore`; a query restored after its agent was deleted comes back as its author's private draft | `models/entity.py`, `entity_service.py`, `routes/entity.py` |
| 11 | A saved query links to the agents its code addresses (`ds_clients["<agent>:<connection>"]`), falling back to the conversation's agents only when the code names none or names one that no longer exists. Migration `entlink01` removes links an existing query's code never queries (never adds any) | `entity_service.step_report_data_source_ids`, `alembic/versions/entlink01_…` |
| 12 | Publishing in the editor publishes to the catalog (`private_status=None, global_status=approved`); approving someone's *suggestion* needs an org admin. Migration `entpub01` repairs rows a reviewer already published that way | `entity_service.publish_to_catalog`, `alembic/versions/entpub01_…` |
| 13a | One rule (`entity_scope.offered_clause`: catalog tier or the caller's own) for the planner, `describe_entity` and the MCP describe tool | `core/entity_scope.py` |
| 14 | A full admin passes `can_read` and `can_read_knowledge_scope`, after the organization-wide gates every user is held to (withheld unverified content, email verification, membership) | `bow_source_access.py`, `folder_knowledge.py` |

**Backward compatibility.** Existing stamps are left in place and still honored
where they are meaningful: an older saved query whose code really reads BOW (or
loads a step/entity) keeps its marker semantics; an older marked query whose
code is plain SQL is now visible and runnable by its agent's readers
(`test_older_marked_queries_keep_working`). `entpub01` touches only rows a
reviewer published with a mismatched dual status; `entlink01` only removes
links of live queries whose code names every agent it reads, all of which
still exist (`test_older_rows_are_repaired_by_the_migrations`). Both
downgrades are no-ops. Loop B's second run is the same check on a database
written entirely by the old code.

Re-run of Loop A with the fix: **16 passed**.

The describe_entity test was added after a follow-up report: a "can query"
user's agent answered "access denied" when describing an ordinary
(non-monitoring) saved query with parameter values, before the query vanished
from the list. On main the query had inherited its conversation's marker; for a
reader who manages no agent that marker withholds the snapshot and refuses
every run, so describe_entity fails with or without values
(`Code execution failed: access.denied`). With the fix both succeed for the
Team 1 readers, and a reader of another branch is still refused.

## What this proves / regression notes

- **Loop A** proves each issue is a real defect on main (16 failing tests, one
  per issue plus backward compatibility and the data migrations) and that the
  fix resolves it (16 passing).
- **Loop B** proves it as the people affected see it, in a real browser, on a
  database written by the old code: main 2/9 → fix 10/10. The negative
  controls (another branch's reader opening the folder conversation or the
  saved query) pass on both: nothing became visible to someone who could not
  already reach it.
- **Targeted e2e** (14 files exercising entities, the BOW source, dashboard
  publish/release/copies, the visibility golden files, agent folders, MCP and
  describe entity, list facets): 168 passed, 1 skipped, 0 failed.
- **Wide e2e** (first run on the fix): 5 failures caused by the first cut were
  found and fixed — an author could *continue* a folder conversation after
  losing the folder (the exemption is now read-only), a full admin skipped the
  organization's withhold/verification gates (they now run first for
  everyone), and three dashboard tests relied on a stamp-on-save behavior that
  this fix removes by design (rewritten to the same invariant with a query
  that really reads monitoring data). One browser-publish failure and 28
  fixture errors (`llm_providers.extra_secrets` missing in the test database)
  are identical on main.
- **Unit**: no test fails on the fix that passes on main (641 vs 642 failures,
  13 vs 13 errors, all environmental in this sandbox: no ODBC driver, no JSX
  validator).

Not proven here: a live LLM agent turn (steps are run through the query API,
run history comes from the suite's seed fixture), PostgreSQL, and a restore
UI for deleted queries (API only).
