# Feedback Loop — "a slow step holds the whole turn, and the agent can't tell how long its tools take"

Design: `docs/design/background-tool-execution.md` (as built: its §13).

Claim validated here: a tool marked *backgroundable* (first adopter
`create_data`) can keep running after the agent stops waiting for it. The model
picks how long to wait (`wait_s`); a person can move a step that has run for a
minute to the background; when the step ends, the agent is woken once on the
same report. Separately, the agent sees how long earlier calls took
(`took 3m40s`, `ran in background 41m`, `running in background`).

## Sandbox setup

Fresh cloud sandbox (`BOW_SANDBOX_DEVBOX` unset), SQLite.

```bash
tools/agent/boot_stack.sh --dev                      # backend :8000 (TESTING=true), frontend :3000
cd backend
uv run python ../tools/agent/seed_org.py --demo      # admin + org + the "Music Store" demo source
uv run python ../tools/agent/bg_tools_stub_llm.py &  # scripted OpenAI-compatible LLM on :9099
uv run python ../tools/agent/setup_stub_llm.py --base-url http://127.0.0.1:8000
```

Pin `BOW_ENCRYPTION_KEY` for the backend (any Fernet key, exported before
`tools/agent/restart_backend.sh`): the restart scenario restarts the backend,
and with an ephemeral key the stored LLM credentials stop decrypting, so the
wake turn fails for a reason unrelated to this feature.

`TESTING=true` (or `BOW_ENABLE_DEBUG_TOOLS=1`) registers the test-only
`debug_slow_probe` tool: `{steps, step_s, fail_at?}`, structured progress each
step, backgroundable, no database access. It isolates the generic machinery
from `create_data`.

## What was missing (validated on the base branch)

- **A long call holds the turn, then dies.** `backend/app/ai/runner/policies.py:17`
  caps every call at `hard_timeout_s = 300`; `tool_runner.py:326-331` enforces
  it. There is no way to keep a call running without keeping the turn open.
- **A still-running call would read as lost.** `backend/app/ai/context/durable_transcript.py:32-45`
  maps any status it doesn't know to `OUTCOME_UNKNOWN` ("inspect current state
  before deciding whether a retry is safe"), so a healthy background row would
  invite a re-run.
- **No tool time in context.** Only `inspect_data` reports a duration, from its
  own result field (`message_context_builder.py:1955`, `:2745`); the agent
  cannot see that the last `create_data` took 4 minutes.

Base-branch FAIL of the new unit suite (copied onto a clean `HEAD` worktree):

```
ImportError while importing test module '.../tests/unit/test_background_tools.py'.
E   ModuleNotFoundError: No module named 'app.ai.context.tool_time'
```

Base-branch UI ("before", `FEATURE_OFF=1 node tools/agent/bg_tools_ui.mjs <out> before`):
the same 120-step probe at 65 s shows the step and the run timer, nothing else —
no clock for the step, no way to let the turn go.

## Loop A — deterministic (stub LLM, test-only probe)

### A.1 Unit + route tests

```bash
cd backend
export TESTING=true BOW_DATABASE_URL="sqlite:///db/app.db"
uv run pytest tests/unit/test_background_tools.py tests/e2e/test_background_tool_routes.py -q
```

```
66 passed, 2087 warnings in 38.77s
```

Each test asserts an invariant, not one scenario: a call that ends in time is
an ordinary result and never `background`; one that outlives `wait_s`
detaches, keeps running and finalizes; the button's stamp detaches within the
poll; a stop ends a detached call and still wakes; a failure is reported, not
retried; caps keep a call attached; the sweep interrupts only lost jobs; a wake
is delivered once and re-delivered if lost before its flag cleared; a wake
queues behind a running turn; a detached call writes through the agent only
after the turn ends; a due detach waits for the tool's setup; arming a wake
retries and the sweep re-arms an owed wake; `format_tool_duration`
boundaries; context lines (`took`, `ran in background`, `running in
background`); replay maps `background` to `RUNNING`. Routes: status payload,
owner-only Stop/"Run in background" (idempotent), 409s, unattended runs
(scheduled/tool_job/wait) can't be moved, a member without report access sees
nothing, status access follows conversation access, another report is 404,
another org is 404.

**Mutation check** (each change applied to a copy of the backend, the suite
re-run, the change reverted; `KILLED` = a test failed for that reason):

| Mutation | Caught by |
|---|---|
| `background` no longer maps to `RUNNING` | `test_replay_of_a_running_job_is_running_not_unknown_and_not_an_error` |
| The sweep also interrupts jobs this worker holds | `test_the_sweep_interrupts_only_lost_jobs` |
| The wake flag is never cleared | `test_a_finished_job_wakes_the_agent_once[success]` |
| No `took` suffix | `test_fast_calls_add_no_time_and_slow_ones_say_how_long` |
| Owner check removed from Stop/"Run in background" | `test_member_without_report_access_sees_nothing_and_changes_nothing` |
| Per-report cap ignored | `test_at_the_cap_a_call_stays_attached` |
| Detached events written while the turn runs | `test_a_detached_call_writes_through_the_agent_only_after_the_turn_ends` |
| Finalizer doesn't wait for the turn | same |
| Arming not retried | `test_arming_a_wake_is_retried_when_the_job_store_refuses` |
| Sweep re-arms over a queued retry | `test_the_sweep_rearms_a_wake_that_is_owed_and_not_scheduled` |
| Sweep never re-arms | `test_every_sweep_also_rearms_owed_wakes` |
| `detach_after_setup` gate never closed | `test_a_due_detach_waits_for_the_tool_to_finish_its_setup[False]` |
| Runner ignores the gate | same |
| Always wait for the turn (even with a session per writer) | `test_with_a_session_per_writer_a_detached_call_does_not_wait_for_the_turn` |
| Never wait for the turn | `test_a_detached_call_writes_through_the_agent_only_after_the_turn_ends` |

15/15 killed.

### A.2 End to end through the API (stub LLM)

```bash
cd backend
uv run python ../tools/agent/bg_tools_loop.py --stub-url http://127.0.0.1:9099 --scenario happy
uv run python ../tools/agent/bg_tools_loop.py --stub-url http://127.0.0.1:9099 --scenario stop
```

Turn 1 "run the probe" → `debug_slow_probe {steps:12, step_s:1, wait_s:3}`;
the wake turn answers from the wake's status; turn 3 asks how long it took.

```
PASS  setting enable_background_tools on  200
PASS  turn 1 called the probe once  1 rows
PASS  turn 1 ended while the probe ran  4.1s
PASS  status route: background  {"status": "background", "background_reason": "wait_elapsed", "progress": {"done": 3, "total": 12, "unit": "steps", "message": "step 3/12", "stage": "probing"}}
PASS  row marked to wake on finish
PASS  probe ended success  success 12216ms
PASS  exactly one tool_job wake turn  1 wake turns
PASS  wake head is a tool_job_event  tool_job_event
PASS  wake flag cleared after delivery
PASS  still one wake after 5 s
PASS  turn 3 context states the probe's time  [ran in background 12s] {"success":true,"summary":"probe done","steps":12,"elapsed_s":12}
PASS  wake turn's prompt names the tool and status
PASS  wake turn did not re-run the probe
PASS  turn 3 answered  The probe took about 12 seconds.
PASS  turn 3 answer is the duration answer  The probe took about 12 seconds.
PASS  no session-concurrency error in the backend log (A.3)  149 log lines scanned
16/16 checks passed
```

```
PASS  setting enable_background_tools on  200
PASS  turn 1 called the probe once  1 rows
PASS  turn 1 ended while the probe ran  4.8s
PASS  status route: background  {"status": "background", "background_reason": "wait_elapsed", "progress": {"done": 3, "total": 12, "unit": "steps", "message": "step 3/12", "stage": "probing"}}
PASS  row marked to wake on finish
PASS  stop accepted  200
PASS  stopped within the grace window  stopped after 1.3s
PASS  probe ended stopped  stopped 4567ms
PASS  exactly one tool_job wake turn  1 wake turns
PASS  wake head is a tool_job_event  tool_job_event
PASS  wake flag cleared after delivery
PASS  still one wake after 5 s
PASS  no session-concurrency error in the backend log (A.3)  122 log lines scanned
13/13 checks passed
```

### A.2b Worker restart mid-job

`--scenario restart-arm` stops after the probe detaches; the backend's process
group is then `SIGKILL`ed and restarted (`tools/agent/restart_backend.sh`):

```
PASS  setting enable_background_tools on  200
PASS  turn 1 called the probe once  1 rows
PASS  turn 1 ended while the probe ran  4.2s
PASS  status route: background  {"status": "background", "background_reason": "wait_elapsed", "progress": {"done": 3, "total": 12, "unit": "steps", "message": "step 3/12", "stage": "probing"}}
PASS  row marked to wake on finish
SIGKILL backend at 22:39:26
ended at 22:43:04
[('interrupted', 0, 'background job lost (worker restart or crash)', 220119.375)]
('user', 'success', None, 'table')
('system', 'success', None, 'table')
('external', 'success', 'tool_job', 'tool_job_event')
('user', 'success', 'tool_job', 'table')
('system', 'success', 'tool_job', 'table')
```

The sweep (every 60 s, stale after 180 s) marked the lost job `interrupted`,
set `wake_on_finish`, and the agent was woken once (`tool_job_event`).

## Loop B — live (real stack, Claude Haiku 5.5)

Key from the environment only (`ANTHROPIC_API_KEY`, never echoed), registered
with `tools/agent/setup_haiku_llm.py` as the org default. Same driver without
`--stub-url`; every run also fails if the backend log shows a session-
concurrency error during it (design A.3).

| Run | Prompt (turn 1) | Result |
|---|---|---|
| Probe, asked to background | "Run debug_slow_probe with 20 steps of 1 second each. Do not wait for it: start it in the background and tell me when it is done." | 12/12; turn 1 ended in 3.5 s; one wake; flag cleared; turn 3: "The probe took about 20 seconds" |
| Probe, no hint (×3) | "Run debug_slow_probe with 140 steps of 1 second each." | Haiku backgrounded it at once twice (turn 1 ended in ~3.5 s; 11/11, "took 2 minutes 21 seconds") and once chose to wait the whole 141 s inline. Both are legitimate uses of `wait_s`. (The first run was on the earlier backend; the later session fixes do not touch this path.) |
| Stop | "Run debug_slow_probe with 60 steps of 1 second each in the background." + Stop | 13/13; stopped 2.1 s after the request; the wake turn: "The probe was stopped by you after its first step, so the 60-second run didn't finish. Nothing else was affected. If you want it rerun to completion, I can start it again." — no automatic re-run (one probe row) |
| `create_data` on the demo source (×3) | "Create one table of the number of tracks per genre from the Music Store data. Run it in the background (wait_s 0) and tell me when it is ready." | 3/3 runs 12/12: turn 1 ended in 4.4-4.8 s; the step finished in the background (2.7-3.4 s) with its table and visualization; one wake each; no session error in the log. Turn 3: "The table took about 3 seconds to run in the background…" |

What Haiku said, verbatim, in the asked-to-background run: turn 1 "The probe is
running in the background (20 steps, 1 second each, about 20 seconds total).
I'll let you know once it finishes."; wake "The debug probe finished: all 20
steps ran successfully in about 20 seconds."; turn 3 "The probe took about 20
seconds: 20 steps at 1 second each, and it finished with status success."

The common case, with the feature on: "Create a table of the top 5 artists by
number of tracks." stayed attached (`create_data` 3.8 s, no `background_at`,
no wake; the turn took 8.6 s) — behaviour as today.

### What Loop B caught that Loop A could not

The probe never touches the database, so the stub loops were green. The first
live `create_data` run failed in 357 ms:

```
[agent] create_data … detached (wait_elapsed) after 0s
[agent] loop iteration 0 crashed: InvalidRequestError('This session is provisioning a new connection; concurrent operations are not permitted')
Error handling streaming event data_model_type_determined for create_data: This transaction is closed
tool job …: could not arm wake: (sqlite3.OperationalError) database is locked
```

Two bugs:

1. **Session collision.** In single-writer mode (always on SQLite) the
   agent's writer *is* the turn's session until the turn ends
   (`agent_v2.py` sets `self._writes = self.db`, drops it in
   `main_execution`'s `finally`). A detached call kept writing through it:
   its streaming persistence, and — detached during setup — `create_data`'s
   `context_hub.db` commit. **Fix:** detached streaming events are deferred
   and the finalizer waits for the turn to end (`AgentV2._run_over`), then
   replays them in order; and a tool can declare `detach_after_setup`, so a
   detach that comes due during its setup waits (still attached) until the
   tool sets `runtime_ctx["_background_ready"]` — `create_data` sets it after
   its pre-codegen commit, past every read through the agent's session.
2. **Lost wake.** Arming the wake writes the scheduler's job store; under the
   SQLite write lock it failed and nothing retried, so the job owed a wake
   forever. **Fix:** `arm_wake` retries 5 times (1-16 s apart) and every sweep
   re-arms a finished job that still owes its wake with none scheduled after
   120 s. The stranded run's wake was delivered by the sweep at the next
   backend start ("wake still owed with none scheduled; re-arming"), once.

Both are pinned by unit tests (mutation table above). The same prompt then
passed 3/3 with no session error in the log.

**A disclosure about this run:** an earlier restart of mine targeted a stale
pid file; the replacement backend could not bind :8000 and exited, so Loop B's
first pass ran against a backend started before some of these edits. Every
loop in this document was re-run on a backend started from the code of that
time (process start time checked against the edits).

One later edit (the single-writer check `_detached_writes_must_wait`, so a
PostgreSQL stack does not wait for the turn) landed after the UI loop. On a
backend restarted after it: Loop A happy 16/16, stop 13/13; Loop B
`create_data` 12/12 on a clean run. The run before it scored 9/12 for a
reason outside this change: Haiku sent a malformed first call (its other
arguments packed into `title`), the tool rejected it in 103 ms as an ordinary
attached error ("Validation failed: interpreted_prompt: Field required"), and
the retry detached, finished and woke once, so the driver's "called once" and
first-row checks failed. After merging `main` (59 commits, including a migration and changes to the
report page), Loop C was re-run in English on a production build of the
merged frontend against that backend: all checks passed (button at 61 s,
chip 0.2 s after the click, wake strip 2.4 s after Stop). Also seen: for a 2.9 s step Haiku
answered "about 1.6 seconds". Times under 10 s are deliberately not in the
context, so the model estimates.

## Loop C — UI (Playwright, English and Hebrew)

```bash
cd frontend
VIDEO=1 node ../tools/agent/bg_tools_ui.mjs <out> after
BOW_LOCALE=he BOW_PROMPT='הרץ את הבדיקה הארוכה' node ../tools/agent/bg_tools_ui.mjs <out> he
FEATURE_OFF=1 node ../tools/agent/bg_tools_ui.mjs <out> before
```

The progress bar and percentage were removed after review (a tool's total is
often an estimate, so the bar was not reliable). Loop C was re-run on that
code, from a production build; these are its outputs.

```
report 760bd25f-800f-4d30-a84a-dd06681bd841
sent
PASS nothing shows for the first 10 s
PASS clock visible at 30 s
PASS no button at 30 s
shot 1-inline-30s
PASS button appears at ~60 s (62 s)
shot 2-inline-65s
PASS chip within 5 s of the click (0.2 s)
PASS chip shows elapsed and no percentage (Running in background · 1m09s)
PASS no progress bar
shot 3-background
PASS wake strip reports the stop (1.4 s after Stop)
PASS background chip gone once stopped
shot 4-stopped
all checks passed
```

```
report d591644b-6d84-499f-b934-fe5aae4a2b11
sent
PASS nothing shows for the first 10 s
PASS clock visible at 30 s
PASS no button at 30 s
shot 1-inline-30s
PASS button appears at ~60 s (61 s)
shot 2-inline-65s
PASS chip within 5 s of the click (0.2 s)
PASS chip shows elapsed and no percentage (רץ ברקע · 1m09s)
PASS no progress bar
shot 3-background
PASS wake strip reports the stop (2.4 s after Stop)
PASS background chip gone once stopped
shot 4-stopped
all checks passed
```

Hebrew (RTL): the chip and Stop (`עצירה`) mirror, and the event strip reads `שלב שרץ ברקע נעצר: debug_slow_probe (1m10s)`.
The step's progress text ("step 69/120") is the probe's own message, not a UI
string. The strip's labels follow the response's language
(`useResponseI18n`), like the rest of the message: an English answer in a
Hebrew UI keeps English labels, by design.

Screenshots and the GIF: `media/pr/background-tools/`.

## What this proves / regression notes

- The machinery is generic (probe) and holds for the real adopter
  (`create_data` on a live model), including the paths a stub can't reach:
  the tool's own database use after detach, and SQLite write-lock contention
  on the scheduler.
- A failed or lost wake is never silent: it is retried, then re-armed by the
  sweep; a delivered wake is not repeated.
- Unrelated failures: the full unit suite shows 642 failures that are
  identical, test for test, to a clean `HEAD` worktree run of the same tests
  (MS Fabric / Sybase / SharePoint / SQL-guard suites; this sandbox has no
  ODBC driver, `libodbc.so.2`). None is in a file this change touches.
- Stop latency (request → row `stopped`) ranged 0.1-5.4 s across runs, inside
  the 15 s grace; the finalizer now waits for the starting turn's `finally`
  before it writes, which adds up to a second or two right after turn 1.
- Not verified: PostgreSQL (the deferral is a no-op there in effect — writers
  open their own sessions — but no Postgres run was made); multi-worker
  deployments (the cross-worker "Run in background" and Stop stamps are
  covered by unit tests only); a `create_data` that runs for many minutes on a
  real warehouse (the longest live detached run here is the 141 s probe).
