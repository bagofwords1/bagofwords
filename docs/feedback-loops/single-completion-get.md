# Feedback Loop — "is there a single-completion GET endpoint?"

An API client can start a run without holding a connection open
(`POST /api/reports/{report_id}/completions?background=true` returns the
placeholder user + system completions right away), but there was no way to
read that one completion back. The only option was the report-wide list
(`GET /api/reports/{report_id}/completions?until=<id>`), where the poller
had to find its completion in a page. This loop adds
`GET /api/reports/{report_id}/completions/{completion_id}` and proves a client
can poll a long (5+ tool steps) background run to its final result with it.

## Root cause (validated)

- `backend/app/routes/completion.py` had no GET route for
  `/api/reports/{report_id}/completions/{completion_id}`: only `/stream`
  (SSE), `/search`, the list and `.legacy`.
- `?background=true` (`completion.py`, `create_completion`) schedules the agent
  with `asyncio.create_task` in `CompletionService.create_completion` and
  returns `CompletionsV2Response` with the placeholders, so the system
  completion's id was already available. Only the read side was missing.

## The change

- `CompletionService._assemble_v2_page` (`backend/app/services/completion_service.py`):
  the serialization half of `_get_completions_v2_traced`, moved out as is, from the
  agent-execution, block, tool-execution, artifact, review-state, instruction,
  feedback, file and citation batching through to the `CompletionV2Schema` list.
  The list now calls it, so it behaves the same as before.
- `CompletionService.get_completion_v2`: loads the one row with the list's own
  visibility rule (`report_id` match + `visible_in_timeline()`), runs
  `_assemble_v2_page` under the same `display_redaction` (PII), and returns the
  `CompletionV2Schema`. If the row isn't visible it raises
  `AppError.not_found(ErrorCode.COMPLETION_NOT_FOUND)`.
- Route `GET /api/reports/{report_id}/completions/{completion_id}`:
  `view_reports` + `owner_only=True` on `Report` (the transcript's access),
  plus `require_stored_company_content`, the same as the list. It is registered
  **after** `/completions/search` so that literal path is not caught by
  `{completion_id}`.
- `ErrorCode.COMPLETION_NOT_FOUND = "completion.not_found"`, with an
  `errors.completion.not_found` string in all 10 `locales/*.json`.

Status semantics a poller relies on (unchanged, now reachable per id):
`queued | in_progress` while running; `success | error | stopped | cancelled`
once the run is over. Block and tool-execution statuses are separate and are
not rolled up into the completion's status.

## Loop A — deterministic (no LLM)

`backend/tests/e2e/test_completion_get_single.py` writes transcript rows through
the ORM (no public API creates completions without an LLM run) and checks:

| Test | Invariant |
|---|---|
| `test_single_completion_equals_its_transcript_entry` | for every visible completion (user/system, success/error, 6 blocks), the single GET equals its entry in GET /completions |
| `test_single_completion_follows_the_run_status` | reads `in_progress` with mixed block statuses, then follows the row to `success`, `error`, `stopped` |
| `test_completions_the_transcript_does_not_show_are_not_found` | hidden trigger prompt, sub-agent child, another report's row, unknown id → 404 `completion.not_found` |
| `test_search_route_is_not_shadowed_by_the_id_route` | `/completions/search` still answers as the search route |
| `test_single_completion_access_matches_transcript_access` | owner 200, org admin 200, other member 403, other org 404, non-member 403, the same as the transcript |

```bash
cd backend
export TESTING=true BOW_DATABASE_URL="sqlite:///db/app.db"
uv run pytest tests/e2e/test_completion_get_single.py -m e2e --db=sqlite -q
```

Observed:

- With the route, service and error code stashed: `4 failed, 1 passed`. The
  shadowing guard passes either way. It is the guard, and with the id route
  temporarily registered *before* `/search` it fails `assert 404 == 200`.
- With the change: `5 passed`.
- The tests that read the list, re-run after the refactor (66 e2e files that
  call GET /completions or `get_completions_v2`): 752 passed; the 36 that did
  not fail identically with the change stashed (see the regression notes).

## Loop B — live, real LLM (Claude Haiku 5.5)

`tools/agent/background_poll_live.py` logs in, creates a report on the demo
data source, POSTs a multi-step prompt with `?background=true`, polls
the new route, prints each change, and asserts:

1. the POST returns well before the run ends;
2. the poll sees `in_progress` first, then a final status;
3. at least `MIN_STEPS` tool steps ran;
4. the final status is `success` (or, with `STOP_AFTER_TOOLS=N`, the run is stopped);
5. every block is terminal once the status is final;
6. `SETTLE_POLLS` further polls after the final status change nothing;
7. the final single read equals the completion's entry in GET /completions.

```bash
tools/agent/boot_stack.sh          # or backend only: alembic upgrade head + python main.py
cd backend && uv run python ../tools/agent/seed_org.py --demo
ANTHROPIC_API_KEY=... HAIKU_MODEL_ID=claude-haiku-5-5 uv run python ../tools/agent/setup_haiku_llm.py
uv run python ../tools/agent/background_poll_live.py                                   # run 1
POLL_S=0.2 SETTLE_POLLS=25 MIN_STEPS=10 PROMPT="<12 separate queries…>" \
  uv run python ../tools/agent/background_poll_live.py                                 # run 2
STOP_AFTER_TOOLS=3 POLL_S=0.3 SETTLE_POLLS=15 uv run python ../tools/agent/background_poll_live.py  # run 3
```

DevBox: skip boot/seed/LLM setup (already provisioned) and `source
tools/agent/devbox_env.sh` before the driver.

Observed (Claude Haiku 5.5, Music Store demo):

| Run | POST | Run time | Polls | Tool steps | Status sequence | Checks |
|---|---|---|---|---|---|---|
| 1: 7-step analysis, poll 1s | 0.27s | 33.5s | 37 | 8 (2 describe_tables, 6 create_data) | in_progress → success | 7/7 PASS |
| 2: 12 separate queries, poll 0.2s | 0.12s | 54.6s | 227 | 12 | in_progress → success | 7/7 PASS |
| 3: sigkill after 3 tools, poll 0.3s | 0.09s | 11.4s | 47 | 3 | in_progress → stopped | 7/7 PASS |

Excerpt (run 2):

```
[  43.9s] status=in_progress blocks=12 terminal=12 tools=12 last=('Planning (action) → create_data', 'completed', 'create_data', 'success')
[  44.9s] status=in_progress blocks=13 terminal=12 tools=12 last=('Planning (action)', 'in_progress', None, None)
[  47.5s] status=in_progress blocks=12 terminal=12 tools=12 ...
[  51.8s] status=in_progress blocks=13 terminal=12 tools=12 ...
[  54.3s] status=in_progress blocks=13 terminal=13 tools=12 last=('Planning (unknown)', 'completed', None, None)
[  54.6s] status=success     blocks=13 terminal=13 tools=12 last=('Planning (unknown)', 'completed', None, None)
PASS all blocks terminal once status is final
PASS no change in 25 polls after the final status
PASS single GET == its GET /completions entry
```

## What this proves / regression notes

- A client can start a long run with `?background=true` and poll it by id to
  its final answer. In these runs, once `status` was final the blocks were all
  saved and terminal (0 changes over 25 polls at 0.2s), so `status` is the
  signal to stop polling.
- **Block count is not monotonic while the run is going** (run 2: 13 → 12 → 13
  around 45–52s). The transcript rebuild re-keys blocks mid-run. The list shows the
  same, since both use one assembly. Pollers should key off `status`, not off
  block counts.
- The single GET and the list cannot drift apart: both serialize through
  `_assemble_v2_page`, and test 1 plus live check 7 assert they are equal.
- One intended difference: the list shows a step reused by several tool cards
  inline only on the page's latest such card (`_latest_block_per_step`). A
  single read is a page of one, so its card carries the step data inline even
  when a later completion re-uses that step. Same fields, never less data.
- Pre-existing, unrelated failures in the 66-file sweep (identical test ids with
  the change stashed): 9 artifact-build tests need the vendor libs
  (`scripts/download-vendor-libs.sh`; they pass once downloaded), 6
  `test_oauth_connection_recovery.py` cases need the system `libodbc.so.2`, and
  21 `dashboards/test_artifact_conversations.py` cases error in setup with
  `table llm_providers has no column named extra_secrets`.
- Earlier answers in this thread called the success status `completed`. It
  is `success` (`Completion.status`). `completed` is a *block* status.
