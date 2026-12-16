# Background tool execution + tool time in context

**Status: implemented (v1), behind the lab setting `enable_background_tools`, off by default.**
§13 lists where the build differs from this design and why; the loop report is
`docs/feedback-loops/2026-12-14-background-tools.md`.

Two related changes to the agent harness:

1. **Background tools.** A tool that is marked *backgroundable* can keep
   running after the agent stops waiting for it. The model chooses how long to
   wait (`wait_s`, the same idea as Codex's `yield_time_ms`). The user can also
   send a running tool to the background with a button, which appears after
   60 s. When the work finishes, the agent is woken on the same report. It does
   not poll.
2. **Tool time in context.** The agent sees how long earlier tool calls took
   (for example "took 3m40s" or "ran in background 41m"), so it can pick
   `wait_s` sensibly and warn the user before repeating slow work.

`create_data` is the first adopter. The machinery is generic, so other slow
tools (`agent_sandbox`, long MCP calls, `create_broadcast`, later `run_eval`)
can opt in without any new design.

Validation follows `.agents/skills/sandbox-feedback-loop`, with deterministic
loops (stub LLM, test-only probe tool) plus a live loop. See §9.

---

## 0. Decisions already made

These were settled in the design discussion and are not reopened here.

| Decision | Choice | Rejected alternatives |
|---|---|---|
| Who decides to background | **The model, up front**, via `wait_s` on the tool call. **The user**, with a button. | Detaching automatically after a fixed N seconds that the model cannot influence |
| How the agent learns it finished | **Wake on finish**, using `wait_service`-style resume through `run_machine_turn` | Model polling (Codex's `write_stdin` loop costs a full model turn per poll) |
| Safety net | A stale sweep marks dead jobs `interrupted` and wakes the agent anyway | — |
| When the button appears | **After 60 s** of a backgroundable tool running, in interactive runs only | Always shown; shown on every tool |
| Scope | **Generic**, with a `backgroundable` flag on any tool | A separate `label_data` tool; machinery specific to `create_data` |
| Status check | A cheap read-only `tool_job_status` tool, for when the agent wants to look | Mandatory polling |

Reference behavior:

- **Claude Code:** the model sets `run_in_background` up front, the user can
  background a running command by hand, and a notification re-invokes the
  model when the work finishes.
- **Codex:** the model sets `yield_time_ms`; when it expires the command keeps
  running, a session id is returned, and the model polls with `write_stdin`.

We take the model-chosen wait from Codex, and the notification and user
button from Claude Code.

---

## 1. Problem

**Who is affected.** An analyst asks a question that needs a slow step: a
heavy warehouse query, or (after PR #1950) `llm.classify` over a large column
with a decision model such as TypeSafe Jev.

**What they see.** The turn spins until the tool is killed, followed by a
generic timeout error. The agent often retries the same work, which times out
again and is billed again. Nothing in the UI says how far the step got or
whether waiting would help.

**Why.** Every tool runs inside the turn, under the ToolRunner's limits:

| Limit | Value | Where |
|---|---|---|
| Time to first event | 10 s | `backend/app/ai/runner/policies.py:15`, set at `backend/app/ai/agent_v2.py:1578` |
| Time with no events (idle) | 180 s | `policies.py:16` |
| Hard limit | 300 s, raised to the tool's `timeout_seconds` when that is larger | `policies.py:17`, `backend/app/ai/runner/tool_runner.py:321-331` |
| `create_data` declared timeout | 180 s, so the effective limit is **300 s** | `backend/app/ai/tools/implementations/create_data.py:1907` |
| Sandbox wall clock (generated code) | 600 s (`BOW_SANDBOX_TIMEOUT_SECONDS`) | `backend/app/ai/code_execution/sandbox/config.py:40, 98-101`; one deadline for the whole run, including RPCs (`sandbox/runner.py:774, 864`) |
| PR #1950 per-`llm.*` call | 900 s | `sandbox_llm.py:53` on the PR branch, so it never binds |

So today `create_data` is capped at **5 minutes**, not the sandbox's 10, and
it is killed after **3 minutes without a progress event**.

**The agent can't see time.** `ToolExecution` stores `started_at`,
`completed_at` and `duration_ms` (`backend/app/models/tool_execution.py:48-50`).
The UI receives `duration_ms` (`agent_v2.py:3555, 8980, 9139`). The
model-visible history shows a duration only for `inspect_data`, read from that
tool's own `execution_duration_ms` field
(`backend/app/ai/context/builders/message_context_builder.py:1955, 2745`). The
generic line is `Tool: <name> (<status>)` (`message_context_builder.py:1852-1855`)
with no time. The agent cannot know that step 12 took four minutes last time.

---

## 2. What already exists

### 2.1 `run_eval`: this exact pattern, for one tool

`backend/app/ai/tools/implementations/run_eval.py:1-25` already does what we
want, built for one tool:

- **`wait_s`** (0-600, default 0) on the input schema
  (`backend/app/ai/tools/schemas/run_eval.py:30-44`). `0` detaches immediately.
  `>0` keeps the tool attached and streams progress until the budget runs out,
  then detaches (`run_eval.py:300, 377-537`).
- **Wake on finish.** A `wake_on_finish` flag on the run. A deterministic
  APScheduler job id per run, a claim so only one worker delivers it, and the
  flag is cleared only after delivery, so delivery is at least once
  (`backend/app/services/test_run_service.py:20-40, 1215-1320`). The wake is a
  `run_machine_turn(trigger_source="eval_run", message_type="eval_run_event",
  instruction=...)` whose text ends "If this run was already handled in the
  conversation, acknowledge briefly and stop." (`test_run_service.py:1272-1290`).
- **A heartbeat progress event every ~30 s** so the idle timeout never kills a
  healthy run (`run_eval.py:15-19`).
- **Stop in both modes.** While attached, a sigkill of the completion cascades
  to `stop_run`. After detach, the UI calls the run's own stop endpoint
  (`frontend/components/tools/RunEvalTool.vue:288-310`).
- **The UI polls the detached run** while it is in progress
  (`RunEvalTool.vue:223, 280-286`).
- **A read-on-demand tool**, `get_eval_run`.

**The difference.** A TestRun is durable server-side work with its own
executor. A generic tool is an in-process coroutine bound to the agent turn:
its runtime context, `sigkill_event`, SSE emitter and output handlers. That
difference shapes §4.2.

### 2.2 Resume and wake plumbing

- `wait_service` (`backend/app/services/wait_service.py:1-60`): a one-shot
  APScheduler `date` job, a module-level callback so it survives restarts, and
  `claim_scheduled_run` so exactly one worker runs it.
- `run_machine_turn` (`backend/app/services/machine_turn.py:72-90`): posts a
  visible event strip plus a hidden trigger, and runs the agent on the same
  report.
- Trigger policy: `ToolPolicyService.WATCHED_TRIGGERS = {"wait", "checkin",
  "sub_agent_message", "sub_agent_wave"}`
  (`backend/app/services/tool_policy_service.py:276`). A new `tool_job`
  trigger belongs here.
- Job-as-row with heartbeat, stale sweep and cross-worker stop:
  `backend/app/services/custom_table_jobs.py:1-40, 82, 756` (`STALE_AFTER_SECONDS`,
  `request_stop`, `_reap_if_stale`).

### 2.3 Tool runtime

- `Tool.run_stream(tool_input, runtime_ctx)` yields typed events
  (`backend/app/ai/tools/base.py`). `ToolProgressEvent` has a free-form
  `payload` (`backend/app/ai/tools/schemas/events.py:10-12`).
- `ToolMetadata` (`backend/app/ai/tools/metadata.py:5-70`) has
  `timeout_seconds`, `idempotent` and `max_retries`. It has no
  backgroundable flag.
- Parallel tool calls are on by default (`ai_tool_concurrency`, which ships at
  4): `agent_v2.py:5995-6011`, with gather at `agent_v2.py:6318-6340`.
- Progress events are forwarded to SSE with the `tool_execution_id`
  (`agent_v2.py:3440-3460`, `8782`). The frontend routes them by that id
  (`frontend/pages/reports/[id]/index.vue:4244, 4569, 4662`).
- **The output handlers already open fresh short-lived sessions.**
  `_handle_streaming_event` (`agent_v2.py:11508-11530`) and
  `_handle_tool_output` (`agent_v2.py:11918`) avoid the long-lived `self.db`.
  This is what makes in-process detach feasible.
- Stop today: `POST /api/completions/{id}/sigkill` stamps `completion.sigkill`.
  The `after_update` broadcast sets the agent's `sigkill_event`
  (`backend/app/routes/completion.py:403-408`,
  `backend/app/services/completion_service.py:3494-3534`, `agent_v2.py:4605-4616`).
- Steering uses the same broadcast fast path (`agent_v2.py:4617-4628`).

### 2.4 History replay

`backend/app/ai/context/durable_transcript.py:32-45` maps
`ToolExecution.status` to an `Outcome`. **Unknown statuses map to
`OUTCOME_UNKNOWN`**, and the planner is told the result is unknown and must
not retry blindly. A new `background` status must be mapped explicitly, or
the agent will misread a running job (§4.7).

---

## 3. Goals and non-goals

**Goals**

1. A tool marked backgroundable can outlive the agent's wait without being
   killed, and its result lands in the report exactly as an inline run's would
   (step, query, visualization, usage).
2. The model picks the wait (`wait_s`) per call. A per-tool default applies
   when it omits it.
3. The user can move a running backgroundable tool to the background with a
   button, shown after 60 s.
4. When the background job finishes (success, error, stopped or interrupted),
   the agent is woken on the same report, exactly once in practice and at
   least once guaranteed.
5. Progress (`done/total`, a message, elapsed time) is visible on the card,
   during and after detach, and survives a page reload.
6. The agent sees tool durations and background states in its context.
7. Generic: adding background support to another tool is a metadata flag plus
   heartbeats.

**Non-goals (v1)**

- **Durability across worker restarts.** v1 is in-process: a restart marks the
  job `interrupted` and wakes the agent, which can re-run it cheaply when the
  tool's work is cached (`llm.*` answers, §6.3). A durable job queue is a later
  option (§10).
- Moving `run_eval` onto the generic mechanism. It already works; migrate it
  later.
- A report-level websocket push of background progress. v1 polls, following
  the `RunEvalTool` precedent.
- Async `llm.*` inside generated code, and the labelling-table job. These are
  separate tracks.

---

## 4. Design

### 4.1 The tool contract

New `ToolMetadata` fields (`backend/app/ai/tools/metadata.py`):

```python
backgroundable: bool = False          # may outlive the agent's wait
default_wait_s: int = 120             # used when the call omits wait_s
max_background_s: int = 1800          # hard limit once detached
```

**The `wait_s` input.** For backgroundable tools, the catalog builder injects
an optional `wait_s` property into the tool's JSON schema at catalog-build time.
Tools do not edit their own input models. Description text (en, used for the
model):

> `wait_s` (optional, 0-280): seconds to wait for this call inline. If it is
> still running after that, it continues in the background, you get a
> `job_id`, and you are woken when it finishes. Use 0 for work you know is
> long (large `llm.*` runs, slow warehouses, steps that took minutes before).
> Omit it for the default.

| `wait_s` | Behaviour |
|---|---|
| `0` | Start and detach at once (Claude Code `run_in_background`) |
| omitted | `default_wait_s` (120 s for `create_data`) |
| `1-280` | Wait that long, then detach if still running |

The cap of 280 keeps the attached phase under the runner's 300 s hard limit,
so attached semantics are unchanged.

**What a backgroundable tool must do:**

1. **Emit a progress event at least every 30 s** while working, as `run_eval`
   does. This is the liveness signal for both the idle timeout and the stale
   sweep. For `create_data`, the sandbox wait loop emits
   `{"stage": "executing_code", "heartbeat": true}` every 30 s.
2. **Never write through `runtime_ctx["db"]` once detached.** All writes go
   through `runtime_ctx["session_maker"]` short-lived sessions.
   `create_data.py:1869, 2403, 2420` use the shared writer today and must
   switch (§6.1).
3. **Optionally emit structured progress:**
   `payload = {"done": int, "total": int, "unit": "values|rows|cases", "message": str}`.
   The generic card renders a bar when `done` and `total` are present (§4.8).

Non-backgroundable tools are unchanged: no `wait_s`, no button, today's
limits.

### 4.2 Execution: attached, detach, background

The mechanism lives in a new module, `backend/app/ai/runner/background.py`. It
is used by `ToolRunner` when `tool.spec.backgroundable` and the org setting
allows it (§4.10).

```
ToolRunner.run(tool, args, ctx, emit)
  └─ if backgroundable:
       task = asyncio.create_task(_consume(tool.run_stream(args, ctx)))   # the work
       wait = min(args.wait_s ?? default_wait_s, 280)
       race:  task done            → normal result (exactly today's path)
              wait elapsed         → detach("wait_elapsed")
              detach_requested     → detach("user")        # button, §4.5
              sigkill (attached)   → cancel task → today's stopped path
```

**Detach** (one function, the same for every trigger):

1. Hand the task to the process-level `BackgroundToolRegistry`, keyed by
   `tool_execution_id`. The registry keeps a strong reference to the task and
   to the agent's handler closures (`_handle_streaming_event`,
   `_handle_tool_output`, bound to this invocation's `inv`). The agent object
   stays alive for as long as its detached tools run.
2. Swap the task's `emit` target:
   - **Before detach:** events go to the SSE stream (today's path).
   - **After detach:** progress is persisted to the row (throttled to one
     write every 2 s, fresh session) and still passed to
     `_handle_streaming_event`, which creates the query, step and
     visualization exactly as inline.
3. Update the row in a fresh session: `status='background'`,
   `background_at=now`, `background_reason='wait_elapsed'|'user'`,
   `wake_on_finish=True`, `heartbeat_at=now`.
4. Return a **synthetic observation** to the planner (§4.4). From here the
   turn continues as for any finished tool call.

**The background phase**, run by the registry:

- Keep consuming the tool's event stream. The deadline is
  `max_background_s` from tool start, and the idle limit is 180 s with no
  event.
- Every progress event updates `heartbeat_at` and `progress_json`.
- Every 10 s, check the row for `stop_requested_at`, so Stop works from any
  worker (the `custom_table_jobs` pattern). If set, cancel the task and treat
  the job as stopped.
- **On end:** run `_handle_tool_output(...)` with the tool's final observation
  and output. These are the same handlers as inline, on fresh sessions. Then
  finalize the row: `status` (`success|error|stopped|interrupted`),
  `completed_at`, `duration_ms`, `result_json`, `context_summary_json`,
  `result_summary`. Then arm the wake (§4.3).
- **No automatic retry after detach** unless `tool.spec.idempotent`. A failed
  background job reports the failure and lets the agent decide.

**The turn after detach.** The planner gets the synthetic observation and may
do independent work, or end the turn with a message such as "I'm labelling
40k rows; I'll continue when it's done." `completion_service` finishes the
turn normally (`completion.finished` SSE). **The turn finishing must not mark
the detached tool's block or row as failed** (verify in Phase 0, §8).

**Blocks.** On detach, the tool's `CompletionBlock` is marked
`completed`: its job of showing the call is done. The card renders state from
`tool_execution.status`.

### 4.3 Wake on finish

Modelled on `run_eval_wake` (`test_run_service.py:20-40`):

- Job id `tooljob:<tool_execution_id>`, deterministic, with `replace_existing`.
- A module-level callback `run_tool_job_wake(job_id, tool_execution_id)`, in
  `backend/app/services/tool_job_service.py`, that:
  1. returns at once if `claim_scheduled_run(job_id)` fails;
  2. re-reads the row and returns if `wake_on_finish` is false;
  3. re-reads the user's access to the report and the org's settings, as
     check-ins do;
  4. calls `run_machine_turn(trigger_source="tool_job",
     message_type="tool_job_event", summary=..., instruction=..., meta=...)`;
  5. clears `wake_on_finish` only after the completion is created, so a crash
     re-fires the wake (at least once).
- Scheduled for "now" when the job ends.
- The instruction, kept short and constant so the start of the prompt stays
  cacheable:

```
[Background tool finished] {tool_name} ({tool_execution_id}) ended with status
{status} after {duration}. {result_summary}
Continue the user's request using this result. If it was already handled in
the conversation, acknowledge briefly and stop.
```

- `meta` carries structured fields (`tool_name`, `status`, `duration_ms`,
  `tool_execution_id`), so the event strip renders a locale-aware label (as
  `eval_run_event` does).
- Add `"tool_job"` to `ToolPolicyService.WATCHED_TRIGGERS`. Someone started
  the turn and is around, as for `wait`.
- **Busy report.** If a turn is running on the report when the wake fires,
  behave exactly as `wait` wakes do today (queue behind it). Confirm the
  current behaviour in Phase 0 and record it in this doc.

**The stale sweep (safety net).** A periodic scheduler job runs every 60 s
and on startup. It finds `status='background' AND heartbeat_at < now - 180s`,
sets `status='interrupted'` and `error_message='background job lost (worker
restart or crash)'`, and arms the same wake. The agent then sees
"interrupted" and can re-run the work. This replaces the "check in after
X minutes" idea: liveness is what matters, not wall time.

### 4.4 What the planner sees

**At detach** (the observation returned to the planner):

```json
{
  "success": true,
  "status": "running_in_background",
  "job_id": "<tool_execution_id>",
  "elapsed_s": 120,
  "progress": {"done": 12400, "total": 40000, "unit": "values"},
  "summary": "create_data 'Ticket topics' is still running (12,400/40,000 values, 2m). It continues in the background; you will be woken when it finishes.",
  "guidance": "Do independent work, or end the turn and tell the user. Do not re-run this call. Use tool_job_status(job_id) only if you need to check."
}
```

**`tool_job_status(job_id)`**, a new tool
(`backend/app/ai/tools/implementations/tool_job_status.py`): read-only,
`category="research"`, `timeout_seconds=10`, scoped to the current report.
Returns `{status, elapsed_s, progress, result_summary?, error?}` and never the
full output. It is the counterpart of Codex's `write_stdin`, but used only on
demand.

**Prompt guidance** (`prompt_builder_v3.py`), one short block:

- prefer `wait_s=0` when the work is known to be long;
- never re-issue a call that is `running_in_background`;
- a pending job appears in history as `running in background`.

### 4.5 "Run in background" button

- **Endpoint:** `POST /api/completions/{completion_id}/tool_executions/{tool_execution_id}/background`,
  next to `clarify_response` in `backend/app/routes/completion.py`.
  `@requires_permission('create_reports')` plus the same report access check
  as sigkill.
  - Refuse with 409 if the tool is not backgroundable, is not
    `in_progress`, or the run is not interactive.
  - It stamps `background_requested_at` on the row and broadcasts an
    `update_tool_execution` event.
- **Delivery to the waiting runner.** The attached race in §4.2 listens on an
  in-process `asyncio.Event` registered by `tool_execution_id`. The agent's
  broadcast handler (`_handle_completion_update`, `agent_v2.py:4605`) sets it
  when the broadcast arrives. As a cross-worker fallback, the attached waiter
  re-reads `background_requested_at` every 2 s.
- **When the button is shown** (all must hold):
  - `tool.backgroundable` is true. The catalog exposes it to the frontend as
    `tool_execution.backgroundable`, from the tool spec at row creation.
  - The status is `in_progress`, **and it has been running for at least 60 s**
    (client timer from `started_at`).
  - The run is interactive: the head completion's `trigger_source` is not
    scheduled, webhook, check-in, eval or sub-agent, and the platform is not
    Slack or Teams.
  - The viewer can edit the report (the same rule as Stop).
- **After the click:** the card switches to its background state as soon as
  the next poll or broadcast shows `status='background'`. The planner receives
  the §4.4 observation with `background_reason: "user"` and the summary "The
  user moved this to the background."

### 4.6 Stop

- **While attached:** unchanged. A completion sigkill cancels the task.
- **While detached:** `POST /api/tool_executions/{id}/stop`, with the same
  permissions. It stamps `stop_requested_at`. The owning worker sees it within
  10 s, cancels the task, and finalizes `status='stopped'`. The wake still
  fires, so the agent knows: "stopped by user".
- Once detached, a sigkill of the original completion does nothing, because
  that turn has ended. This matches `RunEvalTool`.

### 4.7 History and replay: the `background` status

- **`durable_transcript._outcome`:** map `background` to a new
  `Outcome.RUNNING`, and `interrupted` to `INTERRUPTED` (already mapped).
  `_result_content` for `RUNNING` renders:
  `"running in background since {background_at} ({progress}); do not re-run. You will be woken when it finishes."`
- **`message_context_builder` generic line** (`:1852-1855`): see §5.
- **A newer turn while a job is running** (the user sends another message): the
  `RUNNING` line is in history, so the agent tells the user it is still running
  instead of starting it again.

### 4.8 Progress (UI and storage)

- **Storage:** `tool_executions.progress_json`, the last structured payload
  plus `updated_at`, written at most once every 2 s during the background
  phase. While attached, progress keeps flowing over SSE as today.
- **Polling:** `GET /api/tool_executions/{id}/status` returns
  `{status, started_at, background_at, elapsed_ms, progress, result_summary,
  error_message}`. It reads one row; no blocks or result.
- **Frontend:** a shared composable `useToolJob(toolExecution)` that polls
  every 3 s while `status === 'background'`, plus a `ToolJobStrip.vue` mounted
  by the tool card wrapper (the component that renders `GenericTool.vue` and
  the specific tool cards) for backgroundable tools:
  - `in_progress`: elapsed timer, plus the
    "Run in background" button at ≥ 60 s.
  - `background`: a chip "Running in background · 4m12s" and Stop.
  - `stopped` or `interrupted`: a muted chip with the reason.
- **i18n:** new keys in `locales/en.json`, `es.json` and `he.json`
  (`toolJob.runInBackground`, `toolJob.runningInBackground`, `toolJob.stop`,
  `toolJob.stopped`, `toolJob.interrupted`, `toolJob.elapsed`). Check RTL
  layout in `he`.

### 4.9 Data model (one migration)

`tool_executions` gets new columns, all nullable and additive:

| Column | Type | Purpose |
|---|---|---|
| `backgroundable` | Boolean, default false | Frozen from the tool spec at creation; drives the UI |
| `background_at` | DateTime | When it detached |
| `background_reason` | String(16) | `wait_elapsed` or `user` |
| `background_requested_at` | DateTime | Button stamp (cross-worker) |
| `stop_requested_at` | DateTime | Stop stamp (cross-worker) |
| `heartbeat_at` | DateTime | Liveness for the sweep |
| `progress_json` | JSON | Last structured progress |
| `wake_on_finish` | Boolean, default false | Cleared after wake delivery |

New `status` values: `background`, `stopped`, `interrupted`. `status` is a
free `String`, so no enum migration is needed. Add an index on
`(status, heartbeat_at)` for the sweep.

### 4.10 Settings and limits

An org setting in `backend/app/schemas/organization_settings_schema.py`:

```python
background_tools: FeatureConfig = FeatureConfig(
    value={"enabled": False, "max_per_report": 3, "max_per_org": 20},
    name="Background tool runs", is_lab=True, editable=True,
    description="Let slow steps (such as large data or LLM runs) continue in the "
                "background and wake the agent when they finish.")
```

- If the setting is disabled, `wait_s` is not injected into schemas, the
  button is never shown, and behaviour is exactly as today.
- **Caps** are counted from rows with `status='background'`. When a cap is
  hit, the tool does not detach: it stays attached under today's limits, and
  the observation says so on timeout.
- Spending limits (`usage_limit_context`) continue to apply to work done in
  the background, because the tool keeps the same `runtime_ctx`.
- Env override for ops: `BOW_BACKGROUND_TOOLS=0` disables the feature
  globally.

---

## 5. Tool time in context

1. **Generic line, for every tool** (`message_context_builder.py:1852-1855`,
   and the second builder path around `:2738`):
   - `status == 'success'` and `duration_ms ≥ 10_000`: append ` · took 3m40s`.
   - `background_at` set and finished: append ` · ran in background · 41m`,
     plus the final `done/total` when present.
   - `status == 'background'`: append ` · running in background · 4m · 12,400/40,000`.
   - `status in ('stopped', 'interrupted')`: append the status and the reason.
   - Format: `<60s → "42s"`, `<60m → "3m40s"`, else `"1h12m"`. One helper,
     `format_tool_duration`, in `backend/app/ai/context/`.
2. **Read the column, not the tool's own field.** `inspect_data`'s special
   case (`:1955`, `:2745`) switches to `tool_execution.duration_ms`, so there
   is one source for all tools.
3. **Durable transcript** (`durable_transcript._result_content`): prefix the
   replayed result with `[took 3m40s]` when ≥ 10 s, and
   `[ran in background 41m]` when `background_at` is set. Past rows are
   immutable, so the prompt cache prefix is stable.
4. **Current turn:** a long attached tool's observation gets
   `"elapsed_s": N` when ≥ 10 s, set by `ToolRunner`, so the planner learns
   within the same turn too.
5. **Fast tools add no tokens.** The 10 s threshold keeps the common case
   unchanged.

---

## 6. `create_data` as the first adopter

### 6.1 Changes

- Metadata: `backgroundable=True`, `default_wait_s=120`,
  `max_background_s=1800`.
- **Heartbeat:** while the sandbox runs (the section around
  `create_data.py:2403-2451`), emit `{"stage": "executing_code", "heartbeat": true,
  "elapsed_s": n}` every 30 s. Forward `llm.*` progress (from #1950) as
  `{"done", "total", "unit": "values", "message": "Classifying…"}`.
- **Shared-session writes** at `create_data.py:1869, 2403, 2420`
  (`runtime_ctx.get("db")` used as a writer): switch to fresh
  `session_maker` sessions. This is a hard requirement for detach. Add a test
  that fails if a detached `create_data` touches the agent's session after
  detach.
- **The sandbox limit for a detached run** must follow `max_background_s`, not
  the global 600 s. `SandboxLimits` is read from the environment once
  (`sandbox/config.py:98`). Add a per-run override:
  `SandboxLimits.with_timeout(seconds)`, passed through `CodeExecutionManager`
  for runs started by a backgroundable tool. The total budget is
  `max_background_s`; `default_wait_s` only decides when to detach.

### 6.2 Visualization inference

`create_data` already runs visualization inference after the data, partly in
the background (`create_data.py:2636-2641`). After detach, it runs inside the
background phase like everything else. Its SSE events go nowhere, and the
viz is picked up by the woken turn and the UI on reload.

### 6.3 Re-running is cheap

With PR #1950's answer cache made persistent and filled one answer at a time
(tracked separately), an `interrupted` or `error` background `create_data` can
be re-run and pays only for values not yet answered. This is why in-process
durability (§3 non-goals) is acceptable for v1.

---

## 7. Security, RBAC, audit

- **The background and stop endpoints** require `create_reports`, report
  access and the org, exactly as `sigkill` does
  (`completion_service.update_completion_sigkill`). Report viewers never see
  the controls.
- **`tool_job_status`** only reads rows belonging to the current report.
- **The wake runs as the original user.** It re-checks access and settings
  when it fires (as `checkin_service` does). If access was revoked, it marks
  the job delivered and does not run.
- **The detached task keeps the original `runtime_ctx`,** including connection
  clients and the user's data access. No privilege is gained by detaching.
  The background phase must not outlive `max_background_s`.
- **Audit:** emit `tool_job.backgrounded`, `tool_job.stopped` and
  `tool_job.finished` events through the existing audit contract
  (`docs/design/audit-event-contract.md`).

---

## 8. Implementation phases (each closed by its loop in §9)

**Phase 0: verify assumptions (no product change).** Answer each question in
this doc before Phase 1:

1. When the turn ends, does `completion_service` or the agent's teardown mark
   in-progress blocks or tool rows as failed or stopped? Where?
2. Is `self.db` closed at turn end? Which handlers still touch it
   (`project_manager.next_seq(self.db, …)` inside `_harness_emit`,
   `agent_v2.py:3447`)?
3. How does a `wait` wake behave on a busy report (queued or concurrent)?
4. Does the frontend's per-turn SSE subscription survive a `tool_execution`
   update after `completion.finished`? (This decides polling vs. broadcast for
   the card.)
5. List every `runtime_ctx["db"]` write in `create_data` and its helpers.

**Phase 1: tool time in context (independent, ships first).** §5 in full.
Smallest change, immediately useful, no new states.

**Phase 2: data model and registry.** The migration (§4.9),
`BackgroundToolRegistry`, `tool_job_service` (wake, sweep, stop), settings
(§4.10), `durable_transcript` `RUNNING` mapping (§4.7). No tool is
backgroundable yet.

**Phase 3: runner detach.** `ToolRunner` attached/detach race,
`wait_s` schema injection, the synthetic observation, `tool_job_status`,
prompt guidance. Proven with the test-only probe tool (§9 Loop A).

**Phase 4: `create_data` adoption.** §6.1 (heartbeat, fresh sessions, sandbox
time override).

**Phase 5: UI.** Progress strip, 60 s button, background chip, Stop,
`useToolJob` polling, i18n en/es/he, before/after evidence (`ui-evidence`
skill).

**Phase 6: adopt more tools** (`agent_sandbox` run, long `execute_mcp`,
`create_broadcast`), each with its heartbeat. Optionally migrate `run_eval`.

---

## 9. Sandbox feedback loops

Follow `.agents/skills/sandbox-feedback-loop/SKILL.md`. Write the loop report
to `docs/feedback-loops/<date>-background-tools.md`. Check
`echo $BOW_SANDBOX_DEVBOX` first.

**Setup:**

- **Fresh sandbox:**

  ```bash
  cd backend && pip install uv && uv sync --frozen --extra dev
  export BOW_DATABASE_URL="sqlite:///db/app.db" && mkdir -p db
  ```

  For the full stack: `tools/agent/boot_stack.sh`, then
  `cd backend && uv run python ../tools/agent/seed_org.py`.
- **DevBox:** `bow-stack status`, then `source tools/agent/devbox_env.sh`.
  Stack, admin and LLM are already provisioned. Restart with
  `bow-stack restart backend`, and read logs with `bow-stack logs backend`.

### Loop A: deterministic, no external services

**A.0 The test-only probe tool.** `debug_slow_probe`, registered only when
`TESTING=true` or `BOW_ENABLE_DEBUG_TOOLS=1`. Input
`{steps:int, step_s:float, fail_at?:int}`. It emits structured progress
`{done, total, unit: "steps"}` each step, ends with `{"summary": "probe done"}`,
and is `backgroundable=True`. It isolates the generic machinery from
`create_data`.

**A.1 Unit tests** (`backend/tests/unit/test_background_tools.py`, with
`pytestmark = pytest.mark.db` where a session is used). Each asserts a general
invariant, not one scenario:

- A run that finishes before `wait_s` gives a normal result, and the row is
  never marked `background`.
- A run that outlives `wait_s` detaches: the observation has
  `status=running_in_background` and the row has `status=background` with
  `background_at`. The task keeps running and later finalizes to `success`
  with `duration_ms ≥ steps*step_s`.
- `wait_s=0` detaches before the first progress event.
- A detach request stamp detaches an attached run within 2 s, with
  `background_reason=user`.
- A stop stamp cancels a detached run within 10 s, gives `stopped`, and still
  arms the wake.
- `fail_at` gives `error` with the message, no automatic retry, and the wake
  is armed.
- Sweep: a `background` row with `heartbeat_at` older than 180 s becomes
  `interrupted`, and the wake is armed.
- Wake: called twice for the same job, it creates exactly one machine turn
  (claim plus `wake_on_finish`). A simulated crash between the completion
  insert and the flag clear re-delivers it.
- Caps: with `max_per_report` reached, the run does not detach.
- `format_tool_duration` boundaries (59 s, 60 s, 3599 s, 3600 s).
- Context line: success ≥ 10 s shows `took`; < 10 s shows nothing;
  `background` shows `running in background`; `durable_transcript` maps
  `background` to `RUNNING`.

**A.2 E2E through the API** (`backend/tests/e2e/test_background_tools.py`,
`-m e2e`, SQLite and Postgres). Use a scripted OpenAI-compatible stub LLM,
`tools/agent/bg_tools_stub_llm.py`, modelled on
`tools/agent/run_control_stub_llm.py`:

- Round 1: the planner calls `debug_slow_probe {steps: 12, step_s: 1, wait_s: 3}`.
- Round 2, after the `running_in_background` observation: a final answer
  "I'll continue when it's done."
- On the wake turn (prompt contains `[Background tool finished]`): a final
  answer "Probe finished".

Assertions: the first completion finishes in under 6 s; the probe row is
`background`, then `success`; exactly one `tool_job_event` completion follows
with `trigger_source=tool_job`; its answer is "Probe finished"; the
`completion.finished` of turn 1 did not mark the probe row failed (Phase 0
Q1 guard); and the context for a third turn contains `took 12s` for the probe.

Commands:

```bash
cd backend
uv run python ../tools/agent/bg_tools_stub_llm.py &
TESTING=true uv run pytest tests/unit/test_background_tools.py -q
TESTING=true uv run pytest tests/e2e/test_background_tools.py -m e2e --db=sqlite -q
```

Record the FAIL output on the base branch (the probe is killed at the runner
limit, or no `background` status exists) and the PASS output after each phase.

**A.3 Session-isolation guard.** Wrap the agent's `self.db` in the test with a
proxy that raises on any use after detach. Run a detached `create_data`
against a stubbed sandbox that sleeps with heartbeats. It must finish without
touching the proxy (§6.1).

### Loop B: live, real stack and LLM

Script `tools/agent/bg_tools_live.py`, in the style of
`tools/agent/background_poll_live.py`. Env: `BOW_BASE_URL`,
`BOW_EMAIL`/`BOW_PASSWORD`.

1. Enable `background_tools` for the org through the settings API.
2. Prompt on the demo data source a `create_data` that takes about 4 minutes:
   either a deliberately heavy recursive query, or (with #1950) `llm.classify`
   over about 3k distinct values with `wait_s` left at the default.
3. Check: the turn ends in under ~150 s with a "running in background"
   message; `GET /api/tool_executions/{id}/status` shows progress increasing;
   a wake turn arrives; the step has data; the third-turn context shows
   `ran in background`.
4. Restart the backend mid-run (`bow-stack restart backend`, or
   `tools/agent/restart_backend.sh`). Within about 4 minutes the row becomes
   `interrupted` and a wake arrives saying so.
5. Stop: start again, call the stop endpoint, check `stopped` plus a wake.

### Loop C: UI evidence (Phase 5, `ui-evidence` skill)

Script `tools/agent/bg_tools_ui.mjs`, using `tools/agent/capture.mjs`
helpers:

- Before and after screenshots of a long `create_data` card at 30 s (no
  button) and 65 s (button visible).
- After the click: the background chip with progress, and Stop.
- The wake event strip and the follow-up answer.
- The `he` locale, for an RTL check of the chip and button.
- A GIF of the whole flow.

---

## 10. Failure modes

| Failure | Behaviour |
|---|---|
| Worker restart during a background job | The task dies. The sweep marks it `interrupted` within ~4 min and wakes the agent, which can re-run (cheap with caches) |
| Wake delivery crashes | `wake_on_finish` stays set and the job re-fires (at least once). The wake text tells the agent to stop if it was already handled |
| User sends a message while the job runs | History shows `running in background`; the agent says so and does not re-run |
| Wake arrives while another turn is running | Same as `wait` wakes (confirmed in Phase 0) |
| The tool emits no progress for 180 s | Idle limit: `error: idle timeout`, plus a wake |
| A tool is marked backgroundable but writes through the shared session | Caught by Loop A.3; a hard requirement before a tool can be marked backgroundable |
| Cap reached | The tool stays attached under today's limits, and the observation says background was unavailable |
| Feature disabled mid-run | Running jobs finish. New calls get no `wait_s` |
| Two workers both see the stop stamp | Only the owner (the registry has the task) acts. The others ignore it |

---

## 11. Open questions

1. **Durable execution (v2):** move detached work to a job worker (the
   `custom_table_jobs` style) so it survives restarts? That needs tools whose
   persistence doesn't live in the agent instance's handlers. Defer until
   v1's interruption rate is measured.
2. **Report-level push:** replace card polling with an `update_tool_execution`
   broadcast on the report channel, if Phase 0 Q4 shows the plumbing is cheap.
3. **Agent stop:** should the agent be able to stop its own background job
   (`stop_tool_job`), or only the user? v1: only the user.
4. **Step-level time:** add `last_run_duration_ms` on `Step` so dashboard
   refreshes and re-runs can warn before they start?
5. **Migrating `run_eval`:** once the generic version is stable, should
   `run_eval` keep its own TestRun durability and only share the UI strip and
   wake helper?

---

## 12. Context map

| Area | Files |
|---|---|
| Runner limits and detach | `backend/app/ai/runner/tool_runner.py:168-575`, `backend/app/ai/runner/policies.py:14-17`, new `backend/app/ai/runner/background.py` |
| Tool contract | `backend/app/ai/tools/metadata.py`, `backend/app/ai/tools/base.py`, `backend/app/ai/tools/schemas/events.py` |
| Agent dispatch and handlers | `backend/app/ai/agent_v2.py:1578, 3370-3470, 4605-4630, 5995-6340, 8730-8790, 11508, 11918` |
| Wake, sweep, stop | new `backend/app/services/tool_job_service.py`; patterns in `backend/app/services/wait_service.py`, `backend/app/services/test_run_service.py:20-40, 1215-1320`, `backend/app/services/custom_table_jobs.py` |
| Machine turn and trigger policy | `backend/app/services/machine_turn.py:72`, `backend/app/services/tool_policy_service.py:276` |
| Routes | `backend/app/routes/completion.py` (background endpoint), new `GET /api/tool_executions/{id}/status`, `POST /api/tool_executions/{id}/stop` |
| Model and migration | `backend/app/models/tool_execution.py`, new file in `backend/alembic/versions/` |
| Context and time | `backend/app/ai/context/builders/message_context_builder.py:1852-1985, 2738-2752`, `backend/app/ai/context/durable_transcript.py:32-90`, `backend/app/ai/agents/planner/prompt_builder_v3.py` |
| First adopter | `backend/app/ai/tools/implementations/create_data.py:1869, 1907, 2403-2451, 2636`, `backend/app/ai/code_execution/sandbox/config.py:84-110` |
| Reference implementation | `backend/app/ai/tools/implementations/run_eval.py`, `backend/app/ai/tools/schemas/run_eval.py:30-44`, `frontend/components/tools/RunEvalTool.vue:223-310` |
| Frontend | `frontend/pages/reports/[id]/index.vue:4244, 4569, 4662`, `frontend/components/tools/GenericTool.vue`, new `frontend/components/tools/ToolJobStrip.vue`, new `frontend/composables/useToolJob.ts` |
| i18n | `locales/en.json`, `locales/es.json`, `locales/he.json` |
| Settings | `backend/app/schemas/organization_settings_schema.py` |
| Loops | new `tools/agent/bg_tools_stub_llm.py`, `bg_tools_live.py`, `bg_tools_ui.mjs`; patterns in `tools/agent/run_control_stub_llm.py`, `tools/agent/background_poll_live.py` |
| Related | PR #1950 (`llm.*` in generated code), `docs/design/concurrent-multi-tool-execution.md`, `docs/design/agent-tool-results.md` |

---

## 13. As built (v1)

What shipped differs from the sections above in these places. Each is
deliberate; the reason is given.

| Design | As built | Why |
|---|---|---|
| §4.10 one `background_tools` setting holding `{enabled, max_per_report, max_per_org}` | Three lab settings: `enable_background_tools` (bool), `background_tools_max_per_report` (3, clamped 1-20), `background_tools_max_per_org` (20, clamped 1-200). The caps sit under the toggle on the AI settings page (`FEATURE_PARENT`) | The AI settings page and its schema render scalar `FeatureConfig` values; a dict value would need a new control |
| §12 routes `GET /api/tool_executions/{id}/status`, `POST /api/tool_executions/{id}/stop`, plus the completion background endpoint | `GET /api/reports/{rid}/tool_executions/{te}/status`, `POST .../stop`, `POST .../background` (`backend/app/routes/tool_jobs.py`) | Access is the report's: status follows `GET /completions` access, Stop and "Run in background" follow the completion stop (run owner or report owner). A step of another report is 404 |
| §4.4/§4.8 card updates | A detached job pushes no SSE: the strip polls the status route every 3 s (`frontend/composables/useToolJob.ts`) | §11 Q2 left report-level push open; polling one small route is enough for one card |
| §4.2 detach at any point once `wait_s` elapses | A tool may declare `detach_after_setup`; a detach that comes due earlier (wait elapsed or the button) waits, still attached, until the tool sets `runtime_ctx["_background_ready"]`. `create_data` sets it after its pre-codegen commit | Loop B found that `create_data`'s setup (schema excerpt, table resolution, audit, sandbox helpers) reads through the agent's session; detaching there made both use it at once (§13.1) |
| §4.2 detached persistence through the inline handlers | The same handlers, but a detached call's streaming events are deferred and its output handling waits until the turn that started it has ended (`AgentV2._run_over`), then replays in order | In single-writer mode (always on SQLite) those handlers write through the turn's own session until the turn ends (§13.1) |
| §10 "Wake delivery crashes: re-fires" | A wake whose follow-up turn ran and failed is delivered once (the turn shows "Follow-up failed"; the flag is cleared). A wake that fails before its turn exists is retried 5 × 30 s apart. Arming retries 5 times (1-16 s), and every sweep (60 s) re-arms a finished job that still owes its wake with none scheduled after 120 s | A failed turn re-fired forever would spam the report; a lost arm (SQLite job store locked) would lose the wake for good, so "at least once" needs the sweep's safety net |
| §9 A.2 `tests/e2e/test_background_tools.py` (pytest + stub) | The stub e2e runs against a running stack with `tools/agent/bg_tools_loop.py --stub-url` (scenarios `happy`, `stop`, `restart-arm`); `backend/tests/e2e/test_background_tool_routes.py` covers the routes and their access rules in pytest | The repo has no in-pytest harness that drives a full agent turn against a stub LLM; the stack driver matches the `tools/agent/*` loops |
| §9 A.3 proxy around `self.db` while a detached `create_data` runs | Unit tests pin the mechanism (`runtime_ctx["db"]` is None once detached; no write through the agent before the turn ends; a due detach waits for setup), and every `bg_tools_loop.py` run fails if the backend log shows a session-concurrency error during it | Driving `create_data` end to end in a unit test needs its coder, data sources, schema hub and sandbox stubbed; the live loop exercises the real ones |
| §9 Loop B script `bg_tools_live.py` | One driver, `bg_tools_loop.py`: `--stub-url` for Loop A, without it for a real model; `--tool create_data --with-data-source` for the adopter | One set of checks for both loops |
| §4.5 the strip | Hidden for the first 10 s; then the step's clock; the button at 60 s (interactive runs, run owner or report owner). Once detached: a chip with the elapsed time, the tool's own progress text (its message, or done/total such as "step 69/120"), and Stop. No percentage and no bar, here or while attached. When a backgrounded step ends, the run folds it away and the wake's event strip reports the outcome ("Background step stopped: ...") | A tool's `total` is often an estimate or absent (`create_data` reports only stages), so a bar would look precise without being reliable; the run fold hides settled steps; the event strip is where machine turns already announce themselves |
| §6.1 sandbox budget | `SandboxLimits.with_timeout()` raises the sandbox wall clock (and CPU, when it was tied to it) to `max_background_s` for backgroundable runs; never lowers it | A detached query must not die at the attached limit |

### 13.1 The session-isolation bug Loop B caught

The stub loops passed because `debug_slow_probe` never touches the database.
The first live `create_data` run with `wait_s: 0` detached during the tool's
setup and failed in 357 ms with `This session is provisioning a new
connection; concurrent operations are not permitted`: the detached tool's
streaming persistence and its `context_hub.db` commit ran on the agent's
session while the turn's own `record_used_agents` used it. The turn crashed,
and arming the wake then hit `database is locked` on the scheduler's job store,
so no wake was ever delivered. Fixed by the setup gate and the deferred
persistence above, and by the arm retry plus the sweep's re-arm. The same
prompt then passed 3/3 runs with no session error in the log; the sweep
delivered the stranded run's wake at the next start.

