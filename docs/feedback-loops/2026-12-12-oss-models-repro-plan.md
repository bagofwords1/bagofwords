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

1. A dev BOW stack (DevBox: `bow-stack`, otherwise `tools/agent/boot_stack.sh`) with the demo
   data source plus the fixtures the tasks need (a CSV, a PDF, a saved parameterized query, an
   existing dashboard to edit).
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

Each task runs **3×** per model, so a single fluke is not a finding.

**Tier A — core analysis**

| ID | Task |
|---|---|
| A1 | One-query question ("signups last week") |
| A2 | Multi-step analysis: join, breakdown, comparison |
| A3 | Root-cause "why did revenue drop in March", without sub-agents |
| A4 | Same root-cause ask with sub-agents on (delegation and fan-in) |
| A5 | Ambiguous ask that should trigger `clarify` |
| A6 | A1/A2 asked in Hebrew (reply language, RTL) |
| A7 | Error recovery: first query fails on a wrong column |
| A8 | Parallel calls: inspect three tables in one step |

**Tier B — builders** (hardest: the model writes all artifact code itself)

| ID | Task |
|---|---|
| B1 | Complex parameterized dashboard: several queries sharing server-side filters (date range + a dimension), filter options from a query (`options_source`), KPIs and charts |
| B2 | Data app: interactive controls and drill-down through the `bow.*` SDK, checked in the real viewer |
| B3 | Add a filter to an existing dashboard (`add_parameter`, then wire the control) |
| B4 | Edit an existing dashboard with `edit_artifact` find/replace ops |
| B5 | Written report with `create_doc`: citations and embedded charts |
| B6 | Reuse a saved parameterized query with new values (`run_query`), not rebuild it |

**Tier C — breadth**

| ID | Task |
|---|---|
| C1 | Questions over an uploaded CSV and a PDF |
| C2 | An MCP tool call (if a connector is available in the dev org) |
| C3 | Long multi-turn conversation that reaches transcript trimming |
| C4 | Chat-channel formatting (Slack or WhatsApp) |
| C5 | Training mode: propose a definition with `create_instruction` |
| C6 | Web fetch / web search (if enabled) |

## Scoring

Per run:

- **Outcome**: judge score, plus pass/fail against a written expected result per task.
- **Builder pass** (Tier B) requires all of: render validation passed; filters/parameters change
  what the queries return; no failed SDK calls in the viewer evidence. The judge alone is not enough.
- **Harness signals**: valid tool-call rate, leaked-markup count, early stops, wrong/missing
  arguments per tool, retries and circuit-breaker trips, steps to finish.
- **Cost**: input/output/reasoning tokens, first-request prompt size, latency, provider cost
  (GPU-time for dedicated deployments).

## Run order and budget

The full matrix is 20 tasks × 3 runs × 4 models ≈ 240 runs, and builder runs are long. So:

1. **Pass 1**: Tier A + B1, B2, B4 on all four models (~130 runs), plus the #1 A/B on A2 and A3
   for the three open-weight models with thinking on.
2. **Pass 2**: the rest of Tier B and Tier C, only for models and areas where pass 1 shows trouble.
3. Dedicated deployments are scale-to-zero; batch runs per model so each deployment wakes once
   per session, and deactivate them between passes.

## Output and decision gate

- One report next to this plan (`2026-12-xx-oss-models-repro-results.md`): per issue —
  confirmed / not, frequency, severity, per-model breakdown, evidence (dump excerpts, run ids).
- A per-model scorecard against Haiku by tier.
- Confirmed bugs filed as GitHub issues per `.claude/templates/issue_schema.md`.
- **Then** decide what to build, ranked by measured impact. Candidate directions (not committed):
  per-model settings table, reasoning replay, schema cleanup, leaked-call conversion, early-stop
  guard, conditional artifact reference, lean prompt profile.

## Open decisions

- **Qwen variant**: which model and size (closest to Gemma 4 31B for a fair comparison), and the
  matching vLLM tool-call parser. Needs a dedicated Baseten deployment.
- **gpt-oss-20b**: include or not (not on Baseten's hosted list).
- **Ollama**: in scope? Decides whether #7 and the local half of #8 are tested.
- **Budget**: GPU-hours for the Gemma and Qwen deployments across both passes.

## Out of scope until results are in

Any code change to the planner, prompt builder, LLM clients or tools.
