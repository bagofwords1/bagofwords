# `llm` in generated code, v2: decision models on DataFrames

**Status: design, ready to build. Nothing here is implemented.**
**Builds on:** PR #1950 (`llm.classify/filter/score/extract/generate` in
generated code), and `docs/design/background-tools-and-tool-time-context.md`
(background tools, progress, wake on finish). This doc assumes that design
lands.

Goal: let generated code run **decision models** (TypeSafe Jev, OpenAI
Decisions, a self-hosted Qwen or Beveridge model on vLLM or Ollama) over a
DataFrame reliably, at any size that fits the org's limits. The same holds for
chat models. Specifically:

- ask **several questions per row in one request**;
- **never lose answers** that were already paid for (when a run is interrupted
  or times out, the next run picks up where it stopped);
- **respect provider rate limits** across all concurrent work in the org;
- **report progress**, so long runs can move to the background;
- **know its time budget**, and refuse early instead of timing out late.

The doc deliberately adds **no new tool and no new framework**: one new
function (`llm.decide`), one storage table, one limiter, and settings. The
earlier separate-tool and pipeline ideas were dropped as too much machinery.

Validation follows `.agents/skills/sandbox-feedback-loop` (§9).

---

## 1. What #1950 has today

| Piece | Where (PR branch) | Behaviour |
|---|---|---|
| Sandbox stand-in `LLMHelper` | `backend/app/ai/code_execution/sandbox/namespace.py:~297-400` | Normalizes input (Series, list, or **DataFrame rows joined as `col: value` text**), removes duplicates, **one RPC per call**, maps answers back onto the index |
| Trusted engine `SandboxLLM` | `backend/app/ai/code_execution/sandbox_llm.py` | Model catalog and access, cache, per-run cap, chat batching, decision fan-out, validation, usage |
| Decision mapping | `sandbox_llm.py:40-41, 363-417` | classify → `choice`, filter → `predicate`, score → `score`; **one question per request** |
| Decision fan-out | `sandbox_llm.py:846-876` | One `LLM.decide` per distinct value, `DECISION_CONCURRENCY = 16`, 2 attempts |
| Chat batching | `sandbox_llm.py:43-47` | 100 values or 40k chars per prompt, 16 in flight (~230 values/s on Haiku 5.5) |
| Answer cache | `sandbox_llm.py:66-104` | **In-memory process LRU** (`ANSWER_CACHE`, 200k entries), key (org, model record, spec, value) |
| Cache writes | `sandbox_llm.py:756-761` | **Only after every request of the call finishes** |
| Default decision model | `sandbox_llm.py:609-646` | **Borrowed from `model_routing_decision.decision_model_id`**, else the first decision model |
| Per-run cap | `sandbox_llm.py:722-730`; settings `sandbox_llm_max_values` (5000, clamped 1-50,000) | Counts new distinct values sent |
| Call timeout | `sandbox_llm.py:53, 490` | 900 s, longer than every enclosing limit |
| Coder directive | `sandbox_llm.py:884-912` | API list, model list, "filter, aggregate, distinct values first" |
| Org switch | `enable_sandbox_llm` (off by default) | — |
| Live loop | `docs/feedback-loops/sandbox-llm-functions.md` | Haiku 5.5: 3,257 track names, 33 requests, 16 s; refresh 0.6 s with 0 requests |

On main, the decision layer that #1950 uses:

- `LLM.decide(input_value, questions, ...)` (`backend/app/ai/llm/llm.py:1797`).
- Two request formats in `backend/app/ai/llm/decisions.py`. Both take one
  input with many questions per request (`build_request_body`, `:200-211`).
- Per-model `decision_settings` (`decisions.py:107-133`): `max_questions`
  (default 64; Jev's catalog entry is 1000), `question_types`, and `timeout_ms`
  (**default 1000**).
- Jev's catalog entry: `backend/app/models/llm_model.py:655-680` ($0.042 per
  million input tokens, 64k context).

## 2. Problems to fix

| # | Problem | Effect |
|---|---|---|
| P1 | **Answers are cached only at the end of a call** (`sandbox_llm.py:756-761`) | When a run is cut off by a timeout, Stop or a crash, everything answered in that call is lost but still billed. A retry starts from zero and can time out again: repeated cost and no result |
| P2 | **The cache lives in process memory** (`ANSWER_CACHE`) | Lost on restart or deploy and not shared between workers. "Refresh only pays for new values" holds only on the same worker since its last restart, so a dashboard refresh can redo the whole column |
| P3 | **One question per request** | K questions over N rows = N×K requests, each re-sending the row. Jev answers up to 1000 questions per request |
| P4 | **No shared rate limit** | Each call sends 16 requests at a time on its own. Parallel steps, background jobs, refreshes, router and judge calls all compete for the same provider limit (Jev ~1,200 requests/min per account, per third-party sources), with no handling of 429 errors beyond 2 attempts |
| P5 | **No time awareness** | The enclosing limits are 300 s for the tool (ToolRunner; `create_data` effectively has 300 s) and 600 s for the sandbox. The 900 s call timeout never applies. A run that can't fit starts anyway and dies late |
| P6 | **No progress** | 180 s with no progress event kills the tool (idle timeout). The user sees nothing, and background mode has no liveness signal |
| P7 | **The default decision model is borrowed from the router's setting** | Unexpected coupling, and a third place to configure a decision model once the gates and judge are counted |
| P8 | **The per-request decision timeout is 1 s by default** | Long row inputs can exceed it and fail as timeouts |

---

## 3. Goals and non-goals

**Goals**

1. `llm.decide(df, questions)`: many typed questions per row, **one request
   per distinct row** (split only by the model's `max_questions`).
2. Answers stored persistently and **as they arrive**. Re-runs and refreshes
   on any worker pay only for values not yet answered.
3. One rate limiter per (org, model record) shared by every caller of the
   process, with backoff on 429.
4. A time budget: estimate before sending; refuse early when the work can't
   fit; otherwise rely on background mode for long work.
5. Progress (`done/total`) from `llm.*` to `create_data` progress events.
   This also keeps the tool alive under the idle timeout.
6. An org-level default decision model, with per-feature overrides.
7. Caps that scale with background mode.
8. The existing `classify/filter/score/extract/generate` keep their signatures
   and behaviour.

**Non-goals**

- A new tool, pipeline objects, or decision-flow graphs. Chains and ensembles
  are written in pandas, and the coder is taught the patterns (§4.9).
- Async `llm.*` inside generated code. One call at a time is fine, because
  each call already sends its requests in parallel.
- Training or hosting our own decision model (separate track). This doc only
  makes self-hosted endpoints work well (throughput settings, §4.4).

---

## 4. Design

### 4.1 One engine: `decide`, with the existing functions as thin wrappers

Internally, every decision-model call becomes a **decide call** with a list of
questions. `classify/filter/score` turn into a one-question decide call, and
`decision_questions()` (`sandbox_llm.py:363`) becomes the mapper. Chat-model
paths keep their batching. Splitting at model level, not function level,
means the cache, limiter, progress and budget (§4.2-4.6) are built once.

**New sandbox API** (`LLMHelper.decide`, `namespace.py`):

```python
llm.decide(
    values,                     # Series | list | DataFrame (rows → one input each)
    questions,                  # dict name -> question spec (below)
    model=None,                 # record id or unique model_id; default: org decision model
    with_proba=False,           # False: answer columns only; True: + <name>_p; "full": + per-choice probs
) -> pd.DataFrame               # index aligned to the input; one column per question
```

Question spec, a deliberately small subset of the internal OpenAI shape that
`decisions.py` translates:

```python
{
  "is_complaint": {"type": "predicate", "q": "Is the customer complaining?", "threshold": 0.5},
  "topic":        {"type": "choice", "q": "Main topic", "choices": ["billing", "shipping", "product", "other"]},
  #                 choices may be a dict label -> description, as llm.classify labels
  "severity":     {"type": "score", "q": "How severe is the issue?", "low": 1, "high": 5},
}
```

- **Output:** `is_complaint` (bool), `topic` (str), `severity` (float). With
  `with_proba=True`, also `is_complaint_p`, `topic_p`, `severity_p` (the
  probability of the answer given). `"full"` adds a column holding a dict of
  probabilities per choice or level (for ensembles or calibration checks). An
  invalid answer or refusal is `None`, as today.
- **Validation:** reuse `validate_spec` limits (`MAX_LABELS`, score range ≤ 100
  levels and ≤ `MAX_DECISION_SCORE_LEVELS` on decision models). At most 64
  questions per call. Names must be valid identifiers and must not collide
  with each other or with their `_p` suffixes.
- **Request shaping:** one request per distinct input carrying all questions.
  If `len(questions) > decision_settings(model)["max_questions"]`, split into
  ceil(n/max) requests per input. Types the model doesn't support
  (`question_types`) are refused with a message naming them.
- **Chat-model fallback:** if `model` resolves to a chat model, or the org has
  no decision model, batch as today and ask for a JSON object with all
  question names per value. Answers are validated per question with the
  existing coercion (`_coerce`, `validate_answer`). Generated code then works
  the same with or without a decision model; only the probabilities differ
  (`None` on chat models).
- **The DataFrame as input:** keep today's `col: value` text for chat models.
  For **decision models, send each row as a JSON object** (columns as keys,
  values JSON-safe, each value cut to `MAX_VALUE_CHARS`). `LLM.decide`
  already accepts any `input_value`. The cache key uses the canonical JSON
  (sorted keys).

### 4.2 Persistent answer cache, saved as answers arrive (fixes P1, P2)

A new table `llm_answer_cache` (one migration):

| Column | Type | Notes |
|---|---|---|
| `id` | String(36) PK | |
| `organization_id` | String(36), FK | Part of every lookup; never shared across orgs |
| `model_record_id` | String(36), FK `llm_models.id` ON DELETE CASCADE | |
| `model_fingerprint` | String(64) | sha256 of `api_model_id`, `decision_format` and `decision_path`. A pinned model version change (e.g. Jev 1.14 → 1.15) misses the cache instead of reusing stale answers |
| `spec_hash` | String(64) | sha256 of the normalized single-question spec (§4.2.1) |
| `value_hash` | String(64) | sha256 of the canonical input text or JSON |
| `answer_json` | EncryptedJSON | `{"a": ..., "p": ..., "probs"?: ...}`, or the `DECLINED` sentinel |
| `created_at`, `last_hit_at` | DateTime | `last_hit_at` is updated at most once a day per row |

- Unique `(organization_id, model_record_id, model_fingerprint, spec_hash, value_hash)`.
  Index `(organization_id, created_at)` for retention.

**4.2.1 Cache per question, not per call.** A multi-question decide call
stores one row per (value, question). So `llm.decide(df, {a, b})` followed by
`llm.classify(df, a's labels)` is a cache hit, and adding a third question to
an existing call sends only that question. The request sends only the
**missing questions** for each value, grouped per value.

**4.2.2 Read path.** The in-memory LRU stays in front (process-local, fast).
On a miss, read the table in chunks of 500 value hashes per query (fresh
session, `read_session_maker`). Hits warm the LRU.

**4.2.3 Write path, as answers arrive.** Validated answers go into an
in-memory buffer that is flushed **every 200 answers or every 1 s**, whichever
comes first, plus once on call end and on cancel (best effort, in `cancel()`
and `finally`). Inserts use `ON CONFLICT DO NOTHING` (SQLite and Postgres
both support it through SQLAlchemy's dialect insert). Failures are **never**
cached: only valid answers and explicit refusals (`DECLINED`, as #1950
already decides).

**4.2.4 Retention and privacy.** Answers are derived from customer data, so
they are encrypted at rest and included in data-retention purges
(`backend/app/services/retention/purge.py`): delete rows older than the org's
retention window. A new setting `sandbox_llm_cache_days` (default 90, 0 means
memory only) bounds it separately. Deleting a model record cascades.

**4.2.5 Who can see it.** The cache is per org. A user only receives cached
answers for values their own code already read through their own access,
because the cache key is the value itself. Caching therefore cannot leak data
across users.

### 4.3 Removing duplicates across calls in one run

`LLMHelper` already removes duplicates within a call. With the per-question
cache, repeated values across calls in one run hit the LRU. No extra work.

### 4.4 Shared rate limiter (fixes P4)

`backend/app/ai/llm/rate_limit.py`: a process-level registry of async token
buckets keyed by `(organization_id, model_record_id)`.

- **Settings per model** (in `decision_settings` and the equivalent chat
  model config): `max_rps` and `max_concurrency`. Catalog defaults:
  - **Jev:** `max_rps=18`, `max_concurrency=32` (below the ~20/s account
    limit);
  - **chat models:** unlimited RPS, `max_concurrency=16` (today's behaviour);
  - **self-hosted** (OpenAI-compatible providers): admin-set; default
    `max_concurrency=64`, `max_rps` unset.
- **Multiple workers:** each process gets `max_rps / BOW_WORKERS` (default
  workers 1, configurable). This is approximate but safe. A shared limiter
  would need Redis or the database; deferred (§11).
- **Who uses it:** every `LLM.decide` call (sandbox, router, tool judge, the
  future gates and hooks) and sandbox chat batches. The router and judge
  calls are small, but they share the account limit too.
- **429 and 503:** wait for `Retry-After`, or back off exponentially (0.5 s ×
  2ⁿ with jitter, capped at 8 s), up to **5 attempts**, then the value fails
  (`None`, counted in `failed_values`). A 429 also halves the bucket's rate for
  30 s (AIMD-style) so a mis-set `max_rps` corrects itself.
- `DECISION_CONCURRENCY` and `CHAT_CONCURRENCY` become upper bounds per call,
  under the shared limiter.

### 4.5 Time budget (fixes P5)

- `SandboxLLM` receives a **deadline** (`time.monotonic()` based) from the code
  executor. That is the earlier of the sandbox deadline (`sandbox/runner.py:774`)
  and the tool's remaining time: the attached limit, or `max_background_s`
  when the tool can run in the background (background design §4.1, §6.1).
  `CALL_TIMEOUT_SECONDS` becomes `remaining_time`.
- **Estimate before sending:** `requests_needed / effective_rate`.
  `effective_rate = min(limiter rate, measured EWMA throughput for this (org,
  model))`. The EWMA is kept in memory per process, seeded from the model's
  `max_rps`, or for chat models from 230 values/s ÷ 100 per request.
- **Decision rule:**
  - estimate ≤ 0.8 × remaining: send.
  - estimate > 0.8 × remaining **and the run can go to the background**
    (backgroundable tool, background enabled, under the caps): send anyway.
    The tool will move to the background at its wait budget and keep working.
  - otherwise: **refuse before any request** with
    `"llm.decide: ~N new values need ~T at this model's rate, but this run has R left. Filter, sample or aggregate first, or ask an admin to enable background runs."`
- **Partial results never happen silently.** If the deadline hits mid-call,
  the call raises (answers stay cached, §4.2.3). A re-run continues from
  there.

### 4.6 Progress (fixes P6)

- `SandboxLLM` takes a `progress_sink(dict)` callback. During a call it
  reports, at most once a second:
  `{"stage": "llm", "op": "decide", "done": answered_or_cached, "total": distinct_values, "unit": "values", "model": name, "cached": hits}`.
- `create_data` already maps progress from code execution onto its own events
  (`create_data.py:2440-2451`, `_stage_map`). Wire the sink into that same
  channel, so events become `ToolProgressEvent` with the structured
  `done/total` the background design's card renders.
- These events also count as the tool's **heartbeat** (background design
  §4.1). A 30-minute labelling run never hits the 180 s idle timeout and is
  never mistaken for a dead job.
- **Dashboard refresh runs** (no tool, no SSE): the sink is a no-op.

### 4.7 Default decision model (fixes P7)

- A new org setting `default_decision_model_id` (in
  `organization_settings_schema.py`, editable in AI Settings next to the
  default chat models). It must be a `model_kind == "decision"` record the org
  has enabled.
- **Order for the sandbox:** `model=` in code → `sandbox_llm.decision_model_id`
  override (optional) → `default_decision_model_id` → the first usable
  decision model (today's last fallback) → chat default.
- **Same order for the other features:** the router
  (`model_routing_decision.decision_model_id`), the tool judge
  (`tool_permission_mode.judge_decision_model_id`), and the future gates and
  hooks keep their own optional override and fall back to the default. **Stop
  borrowing the router's setting** (`sandbox_llm.py:609-617`).
- **Migration:** if `default_decision_model_id` is unset and the router has a
  decision model, copy it into the default once, so behaviour doesn't change
  for existing orgs.

### 4.8 Per-request timeout (fixes P8)

For sandbox calls, use `max(decision_settings.timeout_ms, 10_000)` ms per
request. A row input can be much longer than a router prompt. The admin's
`timeout_ms` still applies to latency-critical callers (router, judge, gates).

### 4.9 Caps with background mode

| Setting | Default | Applies to |
|---|---|---|
| `sandbox_llm_max_values` (exists) | 5,000 (1-50,000) | New distinct values per run **when the run cannot go to the background** |
| `sandbox_llm_max_values_background` (new) | 200,000 (1-2,000,000) | New distinct values per run **when the run can go to the background** |
| `sandbox_llm_cache_days` (new) | 90 (0 = memory only) | Persistent cache retention |
| `default_decision_model_id` (new) | unset | §4.7 |

"Values" stays the unit: one distinct input. A decide call with 3 questions
over 1,000 values counts 1,000. Cache hits don't count.

**Dashboard refreshes** run as jobs already (`dashboard_run_jobs.py`).
Phase 0 must confirm their time limit. If it is long enough they use the
background cap; otherwise they use the attached cap and say so in the step
error. The persistent cache keeps steady-state refreshes near zero requests
either way.

### 4.10 Coder and planner guidance (cascades and ensembles without new API)

Extend `llm_directive_text` (`sandbox_llm.py:884`) with a short section:

```
Several questions about the same rows → one llm.decide call (one request per row, not one per question).
Cascade: cheap decision model first, chat model only where unsure:
    r = llm.decide(df, {"topic": {...}}, with_proba=True)
    unsure = r["topic_p"] < 0.8
    r.loc[unsure, "topic"] = llm.classify(df[unsure], labels, model="<chat record id>")
Narrow first: llm.filter / SQL WHERE to the rows that matter, then classify those.
Ensemble (when asked to cross-check): ask two models, keep agreements, flag disagreements.
Large runs (> {max_values} new values) may run in the background; don't sample if the user needs every row labelled.
```

Planner hint (`prompt_builder_v3.py`): when the user wants every row labelled
and the table is large, call `create_data` with `wait_s=0` (background design
§4.1) and tell the user it will run in the background.

### 4.11 What the agent and the step record

- `SandboxLLM.summary()` is already returned. Add `est_cost_usd` (from the
  model's input price and tokens recorded), `elapsed_ms` and `throughput`.
- `create_data`'s observation gets one line when `llm.*` ran:
  `"llm: 40,000 values (31,200 cached), 8,800 requests, 7m12s, ~$0.04, model Jev 1.14"`.
  With the time-in-context design, the agent learns how expensive a re-run is.
- **Usage:** unchanged (`scope sandbox_llm`, step as `scope_ref_id`, written in
  batches). Background runs keep the same attribution.

---

## 5. Request flow after the change

```
generated code: llm.decide(df, {a, b, c}, with_proba=True)
 └─ LLMHelper (sandbox child): rows → canonical inputs, dedupe → RPC "llm" {op: decide, values, spec}
     └─ SandboxLLM.acall (trusted side)
         1. resolve model (record → decision? questions supported?)            §4.1, §4.7
         2. per (value, question): LRU → llm_answer_cache (chunked reads)      §4.2
         3. cap check on values with ≥1 missing question                       §4.9
         4. budget: estimate vs deadline → send | proceed-for-background | refuse   §4.5
         5. group missing questions per value; split by max_questions
         6. for each request: limiter.acquire(org, model) → LLM.decide → 429 backoff   §4.4
         7. validate → buffer → flush to cache every 200 / 1 s                 §4.2.3
         8. progress_sink every 1 s                                             §4.6
         9. usage rows in one write; summary counters                          §4.11
     ← answers per value per question → LLMHelper builds the DataFrame on the input index
```

---

## 6. Security and privacy

- **Values are data:** unchanged (#1950 sends them as JSON and validates every
  answer). With decision models there is no free-text answer to inject
  through.
- **The cache** is encrypted, scoped to the org, keyed by value hash, subject
  to retention, and cascades on model delete (§4.2.4-4.2.5).
- **Access:** #1950's rules are unchanged. The agent's run checks the user can
  use each model; saved code re-runs on the model it names while the org has
  it enabled; code a user supplies is checked against that user.
- **Limiter fairness:** buckets are per org, so one tenant's backfill can't
  drain another tenant's limit on a shared deployment. Account-level limits
  (one Jev key for many orgs) are a deployment concern, noted in §11.
- **Self-hosted endpoints** go through the existing provider SSRF checks
  (`UnsafeURLError` at LLM construction). No new outbound path.

---

## 7. Landing plan

#1950 is open, unreviewed and **~634 commits behind main**, touching
`agent_v2.py`, `llm.py`, `create_data.py`, the sandbox runner and child,
settings and locales.

1. **Rebase #1950 onto main as is.** Resolve conflicts, re-run its tests
   (`backend/tests/e2e/rbac/test_sandbox_llm.py`,
   `backend/tests/unit/test_sandbox_llm_shapes.py`,
   `backend/tests/unit/test_sandbox_helpers.py`) and its live loop. Note the
   ToolRunner's 300 s limit in its loop doc.
2. **Before merge (must-fix), in the same PR or a stacked one:** §4.2 (cache
   saved as answers arrive, persistent), §4.5 (deadline and refusing early),
   §4.6 (progress, which is needed for the idle timeout). These turn P1, P2, P5
   and P6 from "loses money and data" into "safe".
3. **Follow-up PR A:** §4.1 `llm.decide` and the per-question cache, §4.8.
4. **Follow-up PR B:** §4.4 shared limiter (also used by router and judge),
   §4.7 default decision model and migration.
5. **After background tools land:** §4.9 background cap, §4.10 planner and
   coder guidance for large runs, the observation line in §4.11.

---

## 8. Phase 0: questions to answer before building

1. The time limit of dashboard refresh jobs (`dashboard_run_jobs.py`,
   `dashboard_refresh.py`), and whether they use `SandboxLimits.from_env`.
2. Whether the code executor can pass its deadline to the `SandboxLLM` instance
   (the `LLMScope` and `sandbox_helpers` wiring), in both sandbox modes
   (subprocess and in-process).
3. How `create_data` progress mapping (`_stage_map`) receives events from code
   execution today, so `progress_sink` reuses it without a new channel.
4. The ON CONFLICT insert helper used elsewhere in the codebase (reuse it)
   and the EncryptedJSON column pattern for a new table.
5. Whether the TypeSafe API returns `Retry-After` on 429 (test with the real
   key in Loop B; fall back to backoff otherwise).

---

## 9. Sandbox feedback loops

Follow `.agents/skills/sandbox-feedback-loop/SKILL.md`. Write the report to
`docs/feedback-loops/<date>-sandbox-llm-decisions-v2.md`. Check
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
  Logs: `bow-stack logs backend`.

### Loop A: deterministic, no external services

**A.0 A fake decision server**, `tools/agent/fake_decision_server.py`
(FastAPI). It serves `POST /v1/systemone` and `POST /v1/decisions` with
deterministic answers from a hash of (input, question), so tests can predict
them. Configurable with env or query parameters:

- `LATENCY_MS` (per request);
- `RPS_LIMIT` (above it, return 429 with `Retry-After: 1`);
- `FAIL_EVERY` (return a 503 every n requests);
- `MAX_QUESTIONS`.

It counts requests and questions per input, served at `GET /stats` for test
assertions. Register it as an OpenAI-compatible provider with
`decision_format=systemone`, following the existing `tools/agent/setup_custom_llm.py`.

**A.1 Unit and engine tests** (`backend/tests/unit/test_sandbox_llm_v2.py`,
with `pytest.mark.db` where the cache table is used). Assert general
invariants:

- **One request per distinct input for any number of questions** ≤
  `max_questions`; `ceil(n/max)` above that. Count requests through the fake
  server's `/stats`, or by stubbing `LLM.decide` in unit tests.
- **The per-question cache:** decide({a,b}) then decide({a,b,c}) sends only
  `c`. decide({a}) after classify (same spec) sends nothing.
- **Cache across instances:** a new `SandboxLLM` (a new worker) with an empty
  LRU sends 0 requests for answered values (reads from the table).
- **Saved as answers arrive:** cancel a call after ~50% of answers. The table
  holds those answers, and a re-run sends only the rest. On #1950 as it is,
  the same test shows a full re-send: this is the reproduction for P1.
- **Fingerprint:** changing the model's `api_model_id` makes the cache miss.
- **Failures are not cached;** `DECLINED` is.
- **Limiter:** with fake `RPS_LIMIT=20` and 400 values, there are zero failed
  values, throughput is ≤ about 20/s, and 429s are absorbed by backoff. Two
  concurrent calls for the same org and model share the limit (total
  throughput still ≤ the limit).
- **Budget:** with the deadline 10 s away and 400 values at 20/s, the run is
  refused before any request when it can't go to the background, and proceeds
  when it can.
- **Progress:** `done` never decreases, ends at `total`, at most ~1 event per
  second.
- **Default model order** (§4.7), including the one-time migration copy from
  the router setting.
- **Chat fallback for `decide`:** same output columns; `_p` columns are
  `None`.
- **Question validation:** name collisions with `_p`, unsupported types for
  the model, over 64 questions.

**A.2 E2E** (`backend/tests/e2e/rbac/test_sandbox_llm_v2.py`, `-m e2e`, both
`--db=sqlite` and `--db=postgres`). Run a saved step whose code calls
`llm.decide` with the fake server as the org's default decision model:

- an agent-style run, then a **re-run through the step re-run route** (a
  different code path, `services/step_service.py`) sends 0 new requests;
- a viewer re-run runs the model the code names (#1950's access rule kept);
- retention purge removes cache rows older than `sandbox_llm_cache_days`.

```bash
cd backend
uv run python ../tools/agent/fake_decision_server.py &
TESTING=true uv run pytest tests/unit/test_sandbox_llm_v2.py -q
TESTING=true uv run pytest tests/e2e/rbac/test_sandbox_llm_v2.py -m e2e --db=sqlite -q
```

For each must-fix item, record the **FAIL output on #1950 rebased** (the
cancel-and-resume test, the cross-instance test, the idle-timeout kill) and
the PASS output after the fix.

### Loop B: live

`tools/agent/sandbox_llm_decisions_live.py`, extending #1950's
`tools/agent/sandbox_llm_live.py`. Env: `BOW_BASE_URL`,
`BOW_EMAIL`/`BOW_PASSWORD`. The TypeSafe key is provided through the
environment's credential mechanism, never in the doc or logs.

1. **Chat path (Haiku 5.5):** the #1950 loop, i.e. 3,257 Chinook track names,
   plus `llm.decide` with 3 questions. Record requests, time, and that a
   refresh sends 0 requests **after a backend restart** (P2 fixed).
2. **Decision path (Jev 1.14):** the same data and questions. Check: requests
   ≈ distinct values (not × 3), no 429 failures at the configured `max_rps`,
   measured throughput, cost from usage rows.
3. **Interrupted run:** start a ~20k value run, restart the backend partway,
   re-run, and confirm only the remaining values are sent.
4. **With background tools enabled:** a ~30k value request detaches; the card
   shows progress; the wake arrives; the step has every row labelled.

Record each number in the loop report (requests, cached, failed, elapsed,
cost).

### Loop C: UI evidence

The AI Settings page changes (default decision model picker, new caps and
cache retention) need before and after screenshots in en and he, using the
`ui-evidence` skill and `tools/agent/capture.mjs`. The `create_data` card's
progress (`done/total` from `llm.*`) is covered by the background design's
Loop C.

---

## 10. Failure modes

| Failure | Behaviour |
|---|---|
| Provider 429 storm | The limiter backs off and halves its rate for 30 s; values fail only after 5 attempts; throughput recovers |
| Worker restart mid-call | Answers already flushed are kept (≤ 1 s or 200 answers lost). The background job is marked `interrupted` and the agent is woken. A re-run sends only the remainder |
| Model version changes | Fingerprint miss: answers are recomputed (and billed) once |
| The cache table grows large | Retention purge plus `sandbox_llm_cache_days`; index on `(org, created_at)` |
| Self-hosted endpoint slower than configured | EWMA throughput lowers estimates; the budget check refuses or moves to the background earlier |
| A chat model returns malformed JSON in decide-fallback | Per-question validation gives `None` for the bad fields, as today |
| Org without a decision model | `decide` runs on the chat default; probabilities are `None` |

---

## 11. Open questions

1. **A limiter across workers.** Per-process division is approximate. Do we
   need a shared limiter (Redis, or a database token table) for large
   multi-worker deployments sharing one Jev account?
2. **Account-level keys shared across orgs** (one TypeSafe key for a whole
   deployment): add a provider-level bucket in addition to per-org buckets?
3. **Cache sharing across orgs for identical public values** (e.g. product
   names): no. Kept strictly per org; revisit only with an explicit opt-in.
4. **Calibration checks:** should `with_proba="full"` feed an admin view of
   calibration per model (reliability curves) from cached answers plus user
   corrections?
5. **LoRA and self-hosted models:** once a fine-tuned Qwen-based decision
   model exists, its adapter version must be part of `model_fingerprint`.

---

## 12. Context map

| Area | Files |
|---|---|
| Engine | `backend/app/ai/code_execution/sandbox_llm.py` (PR #1950): `validate_spec`, `decision_questions`, `decision_answer`, `SandboxLLM.acall`, `_run_decisions`, `_run_chat`, `AnswerCache`, `llm_directive_text` |
| Sandbox stand-in | `backend/app/ai/code_execution/sandbox/namespace.py` (`LLMHelper`), `sandbox/child.py`, `sandbox/runner.py` (RPC and deadline `:774, 864`) |
| Wiring | `backend/app/ai/code_execution/sandbox_helpers.py` (`LLMScope`, caps), `code_execution.py`, `services/step_service.py`, `services/query_service.py`, `services/dashboard_runs.py` |
| Decision layer | `backend/app/ai/llm/llm.py:1797` (`LLM.decide`), `backend/app/ai/llm/decisions.py:107-133, 200-260, 383` |
| New | `backend/app/ai/llm/rate_limit.py`, model `llm_answer_cache` and migration, settings in `backend/app/schemas/organization_settings_schema.py` |
| Default model consumers | `backend/app/ai/model_router.py:318-367, 435`, `backend/app/ai/tools/implementations/execute_mcp.py:1845-1854`, `backend/app/services/tool_permission_mode.py` |
| Progress channel | `backend/app/ai/tools/implementations/create_data.py:2440-2451` |
| Retention | `backend/app/services/retention/purge.py` |
| UI | `frontend/pages/settings/ai_settings.vue`, `locales/{en,es,he}.json` |
| Catalog | `backend/app/models/llm_model.py:655-680` (Jev) |
| Loops | new `tools/agent/fake_decision_server.py`, `tools/agent/sandbox_llm_decisions_live.py`; existing `tools/agent/sandbox_llm_live.py`, `tools/agent/setup_custom_llm.py`, `docs/feedback-loops/sandbox-llm-functions.md` (PR #1950) |
| Related designs | `docs/design/background-tools-and-tool-time-context.md`, `docs/design/auto-model-routing.md` |
