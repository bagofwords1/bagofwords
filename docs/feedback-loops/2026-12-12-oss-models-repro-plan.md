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

10 tasks. Each runs **3×** per model, so a single fluke is not a finding.

| ID | Task | Main things it exercises |
|---|---|---|
| T1 | One-query question asked in Hebrew ("how many users signed up last week") | basic tool call, reply language |
| T2 | Multi-step analysis that starts by inspecting three tables at once, then a join, a breakdown and a comparison | parallel calls, reasoning across steps (#1) |
| T3 | Root-cause "why did revenue drop in March" (sub-agents off) | long tool loop, early stops (#4), reasoning across steps (#1) |
| T4 | Ambiguous ask that should trigger `clarify` | calling the right tool instead of answering in text |
| T5 | Error recovery: the first query fails on a wrong column | reading tool errors, not repeating the failing call |
| T6 | Complex parameterized dashboard: several queries sharing server-side filters (date range + a dimension), filter options from a query (`options_source`), KPIs and charts | large code arguments, parameters, schemas (#5) |
| T7 | Data app: interactive controls and drill-down through the `bow.*` SDK, checked in the real viewer | large code arguments, SDK use |
| T8 | Edit an existing dashboard with `edit_artifact` find/replace ops | exact-match editing |
| T9 | Reuse a saved parameterized query with new values (`run_query`), not rebuild it | following reuse hints in the context |
| T10 | 4-turn follow-up conversation building on earlier results, ending with "add a region filter to the dashboard" (`add_parameter`) | conversation history, transcript growth, context window (#8) |

Left out to keep the suite small; add back only if the results point at them: sub-agent
delegation, written reports (`create_doc`), uploaded files, MCP tools, chat-channel formatting,
training mode, web fetch/search.

## Scoring

Per run:

- **Outcome**: judge score, plus pass/fail against a written expected result per task.
- **Builder pass** (T6–T8, T10) requires all of: render validation passed; filters/parameters change
  what the queries return; no failed SDK calls in the viewer evidence. The judge alone is not enough.
- **Harness signals**: valid tool-call rate, leaked-markup count, early stops, wrong/missing
  arguments per tool, retries and circuit-breaker trips, steps to finish.
- **Cost**: input/output/reasoning tokens, first-request prompt size, latency, provider cost
  (GPU-time for dedicated deployments).

## Run order and budget

- Main runs: 10 tasks × 3 runs × 4 models = **120 runs**.
- Reasoning A/B (#1): T2 and T3 with thinking on, reasoning replayed by hand, × 3 runs × the
  3 open-weight models = **18 runs**.
- Dedicated deployments are scale-to-zero: batch runs per model so each deployment wakes once
  per session, and deactivate them when the runs are done.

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
