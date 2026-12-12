# Open-weight models in the agent harness: reproduce first, then decide

Status: **plan, not started.** Nothing here changes code. The output of this plan is
evidence; what to build is decided only after it.

## Why

A review of the planner prompt builder (`backend/app/ai/agents/planner/prompt_builder_v3.py`,
`planner_v3.py`, `llm/clients/openai_client.py`) against other harnesses (opencode, Hermes
Agent, OpenClaw, Goose, Aider, OpenHands, Codex CLI) produced a list of *suspected* problems
for open-weight models. All of them came from reading code. Some may not matter in practice
(the first Gemma 4 smoke test already returned clean native tool calls), so we measure before
we build.

## Models

| Model | Role | How it is served | Notes |
|---|---|---|---|
| Claude Haiku 4.5 | control (current default) | Anthropic provider | the bar the others are measured against |
| gpt-oss-120b | open-weight | Baseten Model APIs (OpenAI-compatible, hosted) | returns reasoning in `reasoning_content` |
| Gemma 4 31B-it | open-weight | Baseten dedicated deployment, vLLM, 2× H100, scale-to-zero | returns reasoning in `reasoning`; thinking off by default, on via `chat_template_kwargs.enable_thinking` |
| Qwen (variant TBD) | open-weight | Baseten dedicated deployment, vLLM | not on Baseten's hosted list; needs its own deployment (see open decisions) |

All open-weight models go through the existing OpenAI-compatible provider, **unchanged**: the
point is to see how today's harness behaves. Deployment URLs and keys stay out of the repo.

## Setup (once)

1. A dev BOW stack (DevBox: `bow-stack`, otherwise `tools/agent/boot_stack.sh`) with the three
   demo data sources installed (Music Store, Checkout Ops, Financial Market) and the T8/T9
   fixtures seeded (see Task suite).
2. One provider/model per row above. Set `context_window_tokens` explicitly for each model
   except where a task deliberately leaves it unset.
3. `BOW_PLANNER_DUMP_FILE` on, so every planner request is recorded exactly as sent.
4. Keep for each run: the dump, backend log excerpt, agent execution and tool-execution rows,
   judge scores, and for builder tasks the viewer verification evidence.

## Suspected issues and how each is checked

| # | Suspected issue | Where in code | How checked | Confirmed if |
|---|---|---|---|---|
| 1 | Reasoning dropped between tool calls | `agent_v2.py` `_flush_transcript_batch`; `context/transcript.py` ThinkingPart; `openai_client._translate_messages` | **Dedicated A/B**: multi-step tasks with thinking on, as-is vs. reasoning replayed by hand on the raw API | reasoning never reaches later requests (dumps) AND the replayed arm scores measurably better |
| 2 | Fixed prompt too large (artifact reference ~37k chars always appended; ~117 tool descriptions) | `prompt_builder_v3.py:648`, tool descriptions | read real token counts from dumps; one run per model with the artifact reference removed by hand | first request > ~30k tokens and/or the trimmed run scores better |
| 3 | Tool calls leak into answer text | `planner_v3.py` text handling | observed in the main runs | raw call markup (`<\|tool_call>`, Harmony channels, `<tool_call>`) in an answer |
| 4 | Small models stop early | `planner_v3.py` `analysis_complete` | observed in the main runs | a turn ends with intent ("I'll now…") and no tool call |
| 5 | Raw Pydantic schemas (`$ref`, `anyOf`-null) confuse models | `openai_client._translate_tools` | inspect schemas in one dump; look at argument errors per tool | wrong or missing arguments concentrated on nested/optional-argument tools |
| 6 | Thinking tags leak into answers / break JSON parsing | answer stream; `judge.py`, `reporter.py`, `suggest_instructions.py` | part of the suite with thinking on | tags in answers, or judge/reporter JSON fails to parse |
| 7 | Ollama parallel calls merged (index 0 reuse) | `openai_client` `open_calls` keyed by index | unit test with Ollama's stream shape, only if Ollama is a target | two calls come out as one |
| 8 | Context window assumed to be 128k when unset | `transcript_bridge.py:51` | one run with the window unset and a deliberately small server limit | prompt silently cut or rejected |
| 9 | Sampling defaults hurt quality | `openai_client` sends no temperature/top_p/top_k unless set | **deferred**: only if a quality gap remains after the above | — |

Only #1 needs its own comparison runs. #2–#6 come out of the main runs; #5, #7, #8 are mostly
static checks.

## Task suite

### How prompts are written

Prompts read the way a user would type them: plain business language, no tool names, no table
or column names, no hints about how to solve the task. Each prompt targets a demo data source
that ships with BOW (`backend/app/schemas/demo_data_source_schema.py`), so anyone can rerun the
suite:

- **Music Store** (`chinook`): customers, invoices, tracks, genres, artists.
- **Checkout Ops** (`checkout_ops`): daily orders, sessions, deploys, payment providers, price
  changes and campaigns, with a planted incident in mid-September 2026.
- **Financial Market** (`stocks`): gold vs bitcoin prices, candles, bank failures, country stats.

Where a prompt cannot force a behaviour (an early tool error in T5), the behaviour is scored
wherever it occurs across all runs, not only in that task.

### Tasks

Language: **EN+HE** means the task runs once in English and once as a natural Hebrew prompt
(not a word-for-word translation). The Hebrew prompts below are the ones to use.

| ID | Source | Prompt | Lang | Main things it exercises |
|---|---|---|---|---|
| T1 | Music Store | "which countries bring in the most money?" | EN+HE | basic tool call, reply language |
| T2 | Music Store | "I want to understand our customers better — who are the VIPs, where are they, and what do they buy compared to everyone else?" | EN+HE | multi-step analysis, parallel inspection, an org definition (VIP), reasoning across steps (#1) |
| T3 | Checkout Ops | "orders look way down the last couple of weeks, what happened?" | EN | root cause, long tool loop, early stops (#4), reasoning across steps (#1) |
| T4 | Music Store | "how many active customers do we have?" | EN | "active" is undefined: should ask, with options |
| T5 | Financial Market | "what's the average daily swing in bitcoin vs gold this year?" | EN | messy mapping to columns; recovery from failed queries |
| T6 | Music Store | "build me a sales dashboard for the team — they should be able to pick a date range and a country and see revenue, the top genres and artists, and how sales are trending" | EN+HE | complex parameterized dashboard: shared server-side filters, filter options from a query, KPIs and charts |
| T7 | Checkout Ops | "I need something the on-call team can use to dig into checkout problems — choose a platform and a payment provider, see the failure rate over time, and click on a day to see which deploys and price changes happened then" | EN+HE | data app: controls, drill-down, the `bow.*` SDK |
| T8 | Music Store (T6 fixture) | "this is too busy — make it cleaner, one accent color, and put total revenue up top" | EN+HE | editing an existing dashboard with exact find/replace ops |
| T9 | Music Store (saved query fixture) | "can you pull revenue by genre for Brazil?" | EN | reusing a saved parameterized query instead of rebuilding it |
| T10 | Music Store | 4 turns: "how did sales do last year?" → "break that down by country" → "just Europe" → "put this on a dashboard and let people filter by region" | EN | conversation history, transcript growth, adding a filter later, context window (#8) |
| T11 | Financial Market | Hebrew only (below) | HE | complex dashboard written natively in Hebrew |
| T12 | Checkout Ops | Hebrew only, 2 turns (below) | HE | Hebrew dashboard, then a follow-up change to it |

Hebrew prompts:

- **T1**: "מאילו מדינות מגיעות הכי הרבה הכנסות?"
- **T2**: "אני רוצה להבין טוב יותר את הלקוחות שלנו — מי לקוחות ה-VIP, איפה הם נמצאים ומה הם קונים לעומת כל השאר?"
- **T6**: "תבנה לי דשבורד מכירות לצוות — שיוכלו לבחור טווח תאריכים ומדינה ולראות הכנסות, ז'אנרים ואמנים מובילים ואת מגמת המכירות"
- **T7**: "אני צריך כלי שצוות התורנות יוכל לחקור איתו תקלות בצ'קאאוט — לבחור פלטפורמה וספק תשלומים, לראות את אחוז הכישלונות לאורך זמן וללחוץ על יום כדי לראות אילו דיפלויים ושינויי מחיר היו בו"
- **T8**: "זה עמוס מדי — תעשה את זה נקי יותר, צבע הדגשה אחד, ושההכנסות הכוללות יופיעו למעלה"
- **T11**: "תכין לי דשבורד שמשווה בין זהב לביטקוין — שאפשר יהיה לבחור תקופה ולראות שינוי באחוזים, תנודתיות ואת המתאם ביניהם"
- **T12**: turn 1 "תכין לי סקירה של התפעול בספטמבר — הזמנות, אחוז כישלונות, דיפלויים וקמפיינים"; turn 2 "תוסיף אפשרות לסנן לפי פלטפורמה"

Native-speaker review of the Hebrew prompts before the runs: they should read like a real
Israeli user, not a translation.

### Hebrew checks (every HE run)

- The answer is in Hebrew; SQL, field keys and raw data values stay unchanged.
- Dashboards: titles, labels, KPI captions and filter controls in Hebrew; the layout reads
  right-to-left (`dir="rtl"`), charts and number formats still correct, no broken mixed-direction
  text (numbers, dates, English names inside Hebrew sentences).
- Compared against the same task in English: same data result, same structure.

### Fixtures

- **T8**: a saved copy of a passing T6 dashboard (one English, one Hebrew), so every model edits
  the same starting point.
- **T9**: a saved "Revenue by genre" query on Music Store with a `country` parameter.
- Seeded through the API before the runs, in the style of `tools/agent/seed_*.py`.

## Scoring

Per run:

- **Outcome**: judge score, plus pass/fail against a written expected result per task.
- **Builder pass** (T6–T8, T10–T12) requires all of: render validation passed; filters and
  parameters change what the queries return; no failed SDK calls in the viewer evidence. The
  judge alone is not enough.
- **Harness signals**: valid tool-call rate, leaked-markup count, early stops, wrong or missing
  arguments per tool, retries and circuit-breaker trips, steps to finish.
- **Cost**: input/output/reasoning tokens, first-request prompt size, latency, provider cost
  (GPU-time for dedicated deployments).

## Dashboard screenshots (style review)

Every run that produces or edits a dashboard or data app is screenshotted so style can be
compared side by side across models and languages.

- **When**: after the build finishes and the viewer has rendered (no spinners); for T8 and T12
  both before and after the change.
- **How**: `tools/agent/capture.mjs` with the DevBox admin's session, full page, fixed 1440×900
  viewport, `deviceScaleFactor: 2`, same theme for every run. One extra 390×844 mobile shot of
  the first run per model/task.
- **Naming**: `<task>-<lang>-<model>-run<n>.png`, e.g. `T6-he-gemma4-run2.png`.
- **Where**: the full set goes in `docs/feedback-loops/2026-12-xx-oss-models-repro/screenshots/`
  only if it stays small; otherwise kept outside git (a shared folder), with one contact sheet
  per task and language committed next to the results report (one tile per model, run 1).
- **Review page**: a side-by-side gallery (rows = task and language, columns = Haiku, gpt-oss,
  Qwen, Gemma 4) with each tile linked to its run, for the style review.
- **Style rubric** (scored per screenshot, 1–3 each): visual hierarchy; layout and alignment;
  chart choice fits the data; readability and density; consistency (one palette, units,
  number formats); RTL correctness for Hebrew.

## Run order and budget

- Prompt variants: 10 English (T1–T10), 5 Hebrew twins (T1, T2, T6, T7, T8), 2 Hebrew-only
  (T11, T12) = **17 variants**, 9 of them dashboard builds or edits.
- Main runs: 17 variants × 3 runs × 4 models = **204 runs**.
- Reasoning A/B (#1): T2 and T3 in English with thinking on, reasoning replayed by hand, × 3
  runs × the 3 open-weight models = **18 runs**.
- Order: one model at a time, English then Hebrew, so each dedicated deployment wakes once per
  session; deactivate deployments when their runs are done.
- If budget is tight: cut the Hebrew twins of T1 and T2 to 1 run each before touching the
  dashboard tasks.

## Output and decision gate

- One report next to this plan (`2026-12-xx-oss-models-repro-results.md`): per issue —
  confirmed / not, frequency, severity, per-model breakdown, evidence (dump excerpts, run ids).
- A per-model scorecard against Haiku: task outcomes, builder passes, harness signals, cost,
  English vs Hebrew, and style rubric scores.
- The screenshot gallery and contact sheets.
- Confirmed bugs filed as GitHub issues per `.claude/templates/issue_schema.md`.
- **Then** decide what to build, ranked by measured impact. Candidate directions (not committed):
  per-model settings table, reasoning replay, schema cleanup, leaked-call conversion, early-stop
  guard, conditional artifact reference, lean prompt profile.

## Open decisions

- **Qwen variant**: which model and size (closest to Gemma 4 31B for a fair comparison), and the
  matching vLLM tool-call parser. Needs a dedicated Baseten deployment.
- **gpt-oss-20b**: include or not (not on Baseten's hosted list).
- **Ollama**: in scope? Decides whether #7 and the local half of #8 are tested.
- **Screenshots**: commit the full set, or keep it outside git and commit only contact sheets.
- **Hebrew prompts**: native-speaker sign-off before the runs.
- **Budget**: GPU-hours for the Gemma and Qwen deployments across both passes.

## Out of scope until results are in

Any code change to the planner, prompt builder, LLM clients or tools.
