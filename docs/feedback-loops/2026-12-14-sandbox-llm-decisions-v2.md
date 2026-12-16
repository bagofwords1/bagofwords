# Feedback Loop — `llm` in generated code, v2: decision models on DataFrames

Builds on [sandbox-llm-functions.md](sandbox-llm-functions.md)
(bagofwords1/bagofwords#1950). That version made `llm.classify / filter / score`
work on a column. This one makes **many typed questions about every row of a
table** work at scale on a decision model, and keeps it working when a run is
stopped, times out, or the backend restarts.

```python
def generate_df(ds_clients, excel_files, llm):
    df = ds_clients["Music Store:SQLite Chinook"].execute_query(
        "SELECT t.TrackId, t.Name, t.Composer, g.Name AS genre FROM Track t JOIN Genre g ON t.GenreId = g.GenreId")
    r = llm.decide(df[["Name", "Composer", "genre"]], {
        "mood": {"type": "choice", "q": "Mood of this track", "choices": ["love", "party", "sad", "angry", "other"]},
        "is_instrumental": {"type": "predicate", "q": "Is this track likely an instrumental piece?"},
        "energy": {"type": "score", "q": "How energetic is this track likely to be?", "low": 1, "high": 5},
    })
    ...
```

The live agent wrote that code unedited, then labelled all 3,503 tracks with
one `llm.decide` call: one request per track carrying all three questions.

## Problems this loop fixes (reproduced first)

| | Problem | On #1950 (baseline) | Now |
|---|---|---|---|
| P1 | A run stopped half-way loses everything it received | 32 answered before Stop → re-run **sent 200 / 200** | 48 answered → re-run **sent 152** (exactly the rest) |
| P2 | Answers live only in process memory | after a restart **sent 200 / 200** again | **0** sent; live: 30k rows × 4 questions from the table in 6.5 s |
| P3 | Several questions per row = several requests per row | `classify` + `filter` + `score` = 3 requests / row | `llm.decide` = **1 request / row** (split only by `max_questions`) |
| P4 | No shared rate limit; a 429 fails values | per-call `Semaphore(16)` | one limiter per (org, model): AIMD on 429, Retry-After, retries |
| P5 | Work that can't finish in time runs until the tool is killed | silent 300 s kill, nothing saved | refused up front with a number and a fix; cut-off runs keep their answers |
| P6 | No feedback during a long call | spinner | `Asking Jev 1.14: 12,000 / 30,000 values` on the create_data card |
| P7 | The decision model was the Auto router's, by accident | router's `decision_model_id` | org setting **Default decision model** (migrated from the router's) |
| P8 | Decision timeout 1 s fails under load | failures at ~100 in flight | ≥ 10 s per request in code (the router keeps its own) |
| P9 | *(found here)* a new HTTP client per request | 51 req/s, p50 850 ms | pooled client: **429 req/s, p50 90 ms** (8×) |

P1/P2 baseline numbers come from the same script run against a worktree of the
rebased #1950 commit and against this branch (fake decision server, 200 values).

## Design (what was built)

| Piece | Where |
|---|---|
| `llm.decide(values, questions, model=None, with_proba=False\|True\|"full")` → DataFrame `<q>`, `<q>_p`, `<q>_probs`; a DataFrame row goes over the wire as a JSON object | `sandbox/namespace.py` (`LLMHelper.decide`) |
| Questions normalized one by one (NQ) and hashed with `SPEC_VERSION`; `classify/filter/score` are one-question `decide`s, so they **share answers** | `sandbox_llm.py` (`validate_questions_spec`, `op_question`, `question_hash`) |
| Engine: per-question cache lookup → cap → time budget → one request per value with all its missing questions → answers saved as they arrive | `sandbox_llm.py` (`acall`, `_run_decisions`, `_run_chat`) |
| Persistent answer cache: table `llm_answer_cache` (hash keys, answer `EncryptedJSON`, no FKs), LRU in front, buffered writes `ON CONFLICT DO NOTHING`, nightly purge | `models/llm_answer_cache.py`, `code_execution/answer_store.py`, migration `llmanswercache01`, `main.py` job |
| Limiter per (org, model record): max concurrency, optional max rps (÷ `BOW_WORKERS`), halve on 429 (to 1/32), double back every 30 s quiet, Retry-After honoured | `ai/llm/rate_limit.py`; `LLM.decide` → `call_with_retries` |
| Pooled decision HTTP client per event loop; errors carry status, Retry-After, transient | `ai/llm/decisions.py` |
| Jev catalog entry: `max_concurrency: 48` (measured, below) | `models/llm_model.py` |
| Time budget: the tool's deadline (ToolRunner) and the sandbox attempt's; refuse when the estimate (measured throughput EWMA, else a seed) exceeds 80 % of what is left, unless the run may continue in the background | `sandbox_llm.py`, `tool_runner.py`, `create_data.py`, `code_execution.py` |
| Progress ≤ 1/s (`stage: "llm"`, done/total/cached/model), streamed by the executor and drawn on the card | `code_execution.py` (`progress_probe`), `pages/reports/[id]/index.vue`, `components/tools/CreateDataTool.vue` |
| Org settings: `default_decision_model_id` (validated: an enabled decision model), `sandbox_llm_max_values_background` (200,000), `sandbox_llm_cache_days` (90; 0 = memory only); bounds validated (400) | `organization_settings_schema.py`, `organization_settings_service.py`, `DefaultDecisionModelSetting.vue`, `ai_settings.vue`, `locales/*` |
| Tool judge "Automatic" and the router fall back to the default decision model | `model_router.py`, `execute_mcp.py` |
| Agent sees one line per run: `llm: 30,000 values (0 cached), 30,000 requests, 2m59s, ~$0.61, model Jev 1.14` | `SandboxLLM.observation_line` |
| Coder + planner prompts document `decide`, "every question in one call", "don't sample when every row is needed" | `llm_directive_text`, `prompt_builder_v3.py` |

Background mode (§4.9 of the design) is a hook, not a feature: `SandboxLLM`
takes `can_background` (default False) and a background cap; the
background-tools design is not on main yet.

## Loop A — deterministic (fake decision server)

`tests/mocks/fake_decision_server.py` gained per-value answers, latency, a
requests/s limit answering 429 + Retry-After, every-Nth 503, and counters
(`status_counts`, `max_in_flight`).

```
cd backend
TESTING=true uv run pytest tests/e2e/rbac/test_sandbox_llm_v2.py tests/e2e/rbac/test_sandbox_llm.py \
  tests/unit/test_llm_rate_limit.py tests/unit/test_sandbox_llm_questions.py \
  tests/unit/test_default_decision_model_migration.py tests/unit/test_usage_log_coalescing.py \
  tests/unit/test_llm_progress_stream.py -p no:cacheprovider
```

`test_sandbox_llm_v2.py` (21 tests) checks:
- **One request per row:** a DataFrame with 3 questions sends 1 request per distinct row carrying all 3, as a JSON object.
- **`max_questions` split:** 5 questions with a limit of 2 → 3 requests per value.
- **Per-question cache:** a 3rd question sends only that one, and classify, filter, score and decide share answers.
- **Persistence and isolation:** answers survive a cleared LRU, are stored as hashes plus encrypted answers (no text), and stay per org.
- **Stop and timeout:** Stop mid-call, then the re-run sends exactly the rest; a timeout mid-call says how far it got.
- **Failures:** failures are not cached, while refusals and omitted answers are.
- **Endpoint change:** a changed `api_model_id` misses the cache.
- **Load:** 429s and 503s are absorbed with 0 failed values and in-flight ≤ the limit, and two concurrent calls share one limit.
- **Up-front refusals:** the budget refusal and the values cap both fire before any request.
- **Progress:** monotonic, ≤ 1/s, and `done` includes cached values.
- **Default decision model:** validated (400 for unknown or chat ids, 403 for members) and used.
- **Chat fallback:** decide on a chat model is one prompt for all questions (`_p` None), and a decision model that can't answer a type falls back to chat.
- **Validation:** question-spec errors name what to fix.
- **Retention:** the nightly purge drops answers past the window and those of deleted models, and `cache_days = 0` keeps none.

## Loop B — live: real backend, real sandbox, real TypeSafe Jev

`tools/agent/sandbox_llm_decisions_live.py` drives `POST /api/queries/{id}/run`
(the code editor's Run). It generates 30,000 distinct synthetic support
tickets in code and asks Jev three or more questions per row. The key comes
from `TYPESAFE_API_KEY` and is never printed.

| Phase | Rows × questions | Requests | Time | Throughput | Answers saved | Cost |
|---|---|---|---|---|---|---|
| big (before the usage-log fix) | 30,000 × 3 | 30,000 | 385 s | 78 req/s | 90,000 | $0.61 |
| **big** | 30,000 × 3 | **30,000** | **179 s** | **168 req/s** | 90,000 | $0.61 |
| again (same process) | 30,000 × 3 | **0** | 1.3 s | — | 0 | $0 |
| plus1: a 4th question | 30,000 × 4 | 30,000 × **1 question** | 141 s | 212 req/s | 30,000 | $0.40 |
| many | 1,000 × **20** | **1,000** | 14 s | — | 20,000 | $0.02 |
| Stop after 25 s, then re-run | 30,000 × 5 | 3,739 saved + **26,261** re-sent = 30,000 | 154 s | 170 req/s | 26,261 | $0.35 |
| **restart** (new process, empty LRU), before the index fix | 30,000 × 4 | **0** | 18.7 s | — | 0 | $0 |
| **restart**, after | 30,000 × 4 | **0** | **6.5 s** | — | 0 | $0 |

Every row got every answer in every phase (0 failed). No 429 was returned at
48 in flight.

Security phase: a member running code gets **403**. The Jev key appears in
**0** backend log lines and in no providers API response, and is not stored in
clear. The cache table holds **no ticket text** (hashes + encrypted answers).

### Found by measuring, fixed here

1. **59 % of the worker's CPU was the spend-cap check** (py-spy).
   `UsageLimitContext` appended one log entry per LLM request and summed the
   whole log before each one. That is O(n²): at 30k requests it halved
   throughput. Entries are now merged per minute, so the daily window stays
   exact (`usage_policy_service._log_add`, `test_usage_log_coalescing.py`).
   This affected any large batch with the usage-limits license.
2. **Cache reads scanned the org's whole cache.** With `created_at >= cutoff`
   in the WHERE, the planner picked the `(organization_id, created_at)` index
   over the unique key. Age is now checked in Python, and one query per chunk
   fetches every question (`IN` × `IN` on the unique index): 23.4 s → 8.7 s
   offline, 18.7 s → 6.5 s live.
3. **SQLite writer contention** ("database is locked" in the scheduler):
   answer flushes went from every 200 answers / 1 s to every 1,000 / 2 s.
4. **P9:** see the problem table.

Jev throughput, probed with a bare pooled client: 48 in flight gives 200–430
req/s at p50 ~95 ms. 128 or 256 in flight only adds queueing (p95 4–8 s).
The response headers carry no rate-limit fields.

## Loop C — UI

Agent run (GLM-5.3 via Baseten as the chat model, Jev as the decision model)
on the demo Music Store, captured with `tools/agent/sandbox_llm_decisions_ui.mjs`:
the create_data card shows `Asking Jev 1.14: n / 3,456 values` while the call
runs (59 frames over ~52 s, counting up live), then the result table.

Finding: the run folds tool cards while the agent works, so the counter inside
the card body was invisible during the run. The counter now also shows in the
card header (`data-testid="llm-progress-header"`) while the card is folded. AI settings show the new **Default decision model**
picker (Tools & MCP) and the two new sandbox numbers, in en and he (RTL).
Screenshots: `media/pr/ai-adoring-goodall-q48wgy/` (`llm-progress.gif`,
`run-frame-*.png`, `run-final-en.png`, `settings-*-{en,he}.png`).

## Limits and follow-ups

- An agent's create_data is still bounded by the ToolRunner's 300 s. At the
  measured ~170 req/s, about 40k single-request rows fit. A larger call is
  refused up front with the estimate, and a re-run pays only for the rest.
  Truly larger jobs need the background-tools design (`can_background`).
- The limiter is per process (`max_rps / BOW_WORKERS`); a cross-process
  limiter would need Redis or the database.
- On SQLite the cache read decrypts every answer (Fernet), ~40 µs each. 120k
  answers take ~6 s; Postgres deployments read faster.
