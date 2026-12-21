# Feedback Loop — pre-hook decisions before the planner's first step

A decision model (TypeSafe Jev here) makes five fast choices before the agent
plans: the starting model, which agents to focus, which earlier results the new
request still needs, which smart instructions to load, and whether a saved
query already answers the request. This loop checks two claims on the Chinook
demo data, through the real API, planner and prompt builder:

1. With decisions on, a request a saved query answers takes fewer planner calls.
2. The choices are right, and a request a saved query only *nearly* answers is
   not answered with it.

Code: `backend/app/ai/prehook.py` (what is asked, how answers are read) and
`AgentV2._run_prehook_context_decisions`, `_run_prehook_instructions`,
`_run_prehook_saved_query` in `backend/app/ai/agent_v2.py`.

## How it works (validated)

- **Where.** Two call sites before the loop in `AgentV2.main_execution`: after
  the earlier turns are loaded and before the first context render (agents,
  context, instructions), and after the tool catalog is final (saved query).
- **Recording.** Each decision is a `ToolExecution` with `kind="decision"`,
  `trigger="prehook"`, its own block, streamed to the UI: the same steps the
  model-routing decision already took (`_apply_upfront_routing_decision`).
- **Saved query.** A pick at 0.80 or more that also passes a yes/no check at
  0.70 becomes the run's first step: `_iter_planner_events_with_span` issues a
  `describe_entity(should_create=True)` decision instead of calling the
  planner. Everything downstream is the ordinary path, so the call is recorded,
  rendered and replayed like any other; its row carries `trigger="prehook"`.
- **Agents.** Asked only when the report has no focus. The pick is written to
  `report.focused_data_source_ids`, as `set_report_agents` writes it, and the
  standing instructions are rebuilt for the focused agents.
- **Fallback.** Any error, refusal or low confidence changes nothing.
- **Switch.** Org setting `enable_prehook_decisions` (on by default; needs a
  default decision model).

## Loop A — deterministic (no external services)

```bash
cd backend
export BOW_DATABASE_URL="sqlite:///db/app.db" TESTING=true
uv run pytest tests/unit/test_prehook_decisions.py tests/unit/test_prehook_replay.py -q
```

Observed: `31 passed`. With the thresholds and the replay filter removed on
purpose, 7 of them fail (agents picked below the bar, a borderline saved query
run, results hidden instead of summarized, decisions replayed to the model as a
`decision` tool call); restored, all pass.

## Loop B — live, Haiku 5.5 planner and Jev 1.14 decisions

Keys from the environment only.

```bash
export BOW_ENCRYPTION_KEY=<any fixed Fernet key>   # see "What went wrong", below
tools/agent/boot_stack.sh --dev
cd backend
uv run python ../tools/agent/seed_org.py --demo
ANTHROPIC_API_KEY=... uv run python ../tools/agent/setup_haiku_llm.py
TYPESAFE_API_KEY=... uv run python ../tools/agent/prehook_decisions_setup.py
uv run python ../tools/agent/prehook_decisions_live.py --reps 2
cd ../frontend && node ../tools/agent/prehook_decisions_ui.mjs <report_id> /tmp/shots
```

The setup script creates five agents over the one Chinook connection (Music
Store, Sales, Customers, Staff, Playlists), five saved queries without
parameters and four smart instructions. Each prompt runs in a fresh report with
no agents selected; only `enable_prehook_decisions` differs between the two
modes. The Auto model router is off, so the planner is Haiku 5.5 in every run.

### Results (mean of 2 runs per mode)

"Fresh input tokens" is the planner's uncached input; each planner call also
reads about 86k cached tokens of system prompt and tool definitions.

| Case | Seconds off | on | Planner calls off | on | Fresh input tokens off | on | Pre-hook choices (first run) |
|---|---|---|---|---|---|---|---|
| monthly-revenue | 4.5 | 3.8 | 2.0 | 1.0 | 4917 | 2215 | Focused on Sales; loaded "Money figures and currency"; matched Monthly revenue |
| revenue-by-country | 4.2 | 3.7 | 2.0 | 1.0 | 4150 | 1445 | Focused on Sales, Customers; loaded "Money figures and currency"; matched Revenue by country |
| top-customers | 4.2 | 3.5 | 2.0 | 1.0 | 4640 | 1435 | Focused on Customers, Sales; matched Top 10 customers by total spend |
| tracks-per-genre | 3.8 | 3.6 | 2.0 | 1.0 | 3871 | 1490 | Focused on Music Store; matched Tracks per genre |
| employees-managers | 4.7 | 4.0 | 2.0 | 1.0 | 5065 | 1305 | Focused on Staff; matched Employees and their managers |
| near-miss-year | 4.7 | 8.0 | 2.0 | 2.5 | 5460 | 6168 | Focused on Sales; no saved query matched |
| near-miss-count | 10.6 | 9.0 | 3.0 | 2.0 | 6099 | 6960 | Focused on Customers, Sales; no saved query matched |
| new-artists | 10.4 | 9.7 | 3.5 | 2.5 | 6163 | 5704 | Focused on Music Store; no saved query matched |
| new-cross-agent | 12.3 | 12.0 | 4.0 | 3.5 | 9699 | 8530 | Focused on Sales; loaded "Money figures and currency"; no saved query matched |
| needs-instruction | 11.2 | 11.9 | 3.0 | 2.0 | 7921 | 7342 | Focused on Music Store; no saved query matched |
| followup-new-topic | 13.3 | 12.7 | 3.0 | 3.0 | 4612 | 4346 | Hid the earlier turn's result; no saved query matched |

| Group | Measure | Off | On | Change |
|---|---|---|---|---|
| 5 saved-query matches | seconds | 4.3 | 3.7 | −13% |
| | planner calls | 2.0 | 1.0 | −50% |
| | fresh input tokens | 4,529 | 1,578 | −65% |
| 6 other prompts | seconds | 10.4 | 10.5 | +1% |
| | planner calls | 3.1 | 2.6 | −16% |
| | fresh input tokens | 6,659 | 6,508 | −2% |

- Saved-query choice: right in 22 of 22 runs with decisions on (10 matches, 12
  correct "none", including the 4 near-miss runs).
- Pre-hook decision time per turn: median 237 ms, 144 to 368 ms.
- 44 of 44 runs completed.

### What this does and does not show

- Claim 1 holds: one planner call instead of two on every saved-query match.
- Claim 2 holds on these prompts. It is 11 prompts written for this test, not
  real traffic.
- The time gain is small. Haiku is fast, the workspace is small, and without
  decisions the planner already picks the saved query in its first call. Two
  runs per mode cannot separate differences under about a second; the
  `near-miss-year` mean (4.7 s off, 8.0 s on) is one slow run of two, in which
  the planner tried the saved query first and then wrote its own.
- `near-miss-year`, off, in an earlier batch: one run answered from the full
  saved query and gave a 2023 total of 504.42 where three other runs gave
  469.58. Not caused by the pre-hook; recorded because the answers differ.
- `new-cross-agent` ("which genre generates the most revenue?") fails in both
  modes: table access is per agent in this workspace and no agent holds both
  `InvoiceLine` and `Genre`. The pre-hook focused Sales only, where the
  question needs Music Store as well.
- `needs-instruction`: the instruction it needs was already loaded by keyword
  matching, so nothing was left for the decision to choose.
- Answers were read by a person, not graded.

## UI

| Before (decisions off) | After (decisions on, steps expanded) |
|---|---|
| ![before](../../media/pr/claude-wonderful-wozniak-psujuw/before-report.png) | ![after](../../media/pr/claude-wonderful-wozniak-psujuw/after-report.png) |

Collapsed, each decision is one line in the tool-step style
(`after-report-collapsed.png`). A decision that changed nothing is not shown in
the report. The trace lists every decision under "Before the first step":

![trace](../../media/pr/claude-wonderful-wozniak-psujuw/after-trace.png)

A second turn on a new subject, where the earlier result is hidden:

![follow-up](../../media/pr/claude-wonderful-wozniak-psujuw/after-followup.png)

## What went wrong along the way

- **Encryption key.** Without `BOW_ENCRYPTION_KEY` the backend invents a key
  per process, so a restart made the stored provider credentials and saved
  query code unreadable ("Failed to decrypt credentials"). Pin the key before
  the first boot. With a pinned key `tool_executions.result_json` is encrypted
  at rest, so the live script reads decisions through the trace API.
- **Instruction scope.** Focusing an agent before the first render left the
  standing instructions built for the earlier scope (globals only). The
  pre-hook now rebuilds them after the pick, as the loop does after a mid-run
  `set_report_agents`.

## Not done

- Saved queries with parameters; they are skipped.
- A harness object, per-decision switches and shadow mode.
- Postgres run of the unit tests (they open no database).
- Locale catalogs: the 19 new keys are in all ten files. English, Spanish and
  Hebrew already differed by 31 and 11 keys before this change.
