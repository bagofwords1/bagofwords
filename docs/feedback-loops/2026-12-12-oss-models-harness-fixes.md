# Open-weight models: harness fixes, phase A (tool schemas, argument repair, think leaks, call index, sampling)

Status: **phase A shipped on `claude/busy-dirac-a7xw1h`; phase B (reasoning replay) planned, not
started.** Follows `2026-12-12-oss-models-repro-plan.md`.

## What a user saw

An analyst who points BOW at Gemma 4 31B and asks "which countries bring in the most money?"
waited, saw a red failed step, and got an answer only after the agent retried. Asking "how many
active customers do we have?" failed the clarifying question every time. Dashboard builds lost
whole steps to "prompt: Field required" errors when the model wrote a long code argument. The
model was not wrong in any of these: the harness sent it schemas it misread, then rejected
arguments it could have accepted.

## Root causes and fixes (one commit each)

| # | Problem | Root cause (before) | Fix | Commit |
|---|---|---|---|---|
| 1 | Near-miss arguments rejected (`visualization_type: "bar"`, `allow_other: "true"`, clarify `question` instead of `text`) | `openai_client._translate_tools` sent the raw Pydantic schema (`$ref`/`$defs`, `anyOf` with `null`), so nested fields and enums were one indirection away (`openai_client.py:518` before) | `app/ai/llm/tool_schema.py` `flatten_tool_schema` (inline local refs, collapse nullable `anyOf`); `toolcall_args.coerce_arguments_to_schema` (JSON-string lists/objects, `"true"`/`"false"`, unique enum prefix like `bar` → `bar_chart`), run from `planner_v3._repair_arguments`; unambiguous field aliases in `ClarifyQuestion`, `Finding`, `Evidence` | `2d4d63ce` |
| 2 | Gemma 4 `create_artifact` lost its `prompt`: the long text argument came back split into keys at every `<\|"\|>,` | the vLLM gemma4 parser ends a string at the delimiter inside the text; `repair_mangled_arguments` (`toolcall_args.py:315` before) handled leaked values, not text split across many keys | `_restore_split_text` rejoins the fragments into the lost field, only when restored keys are schema fields and fragments are not | `52771e2e` |
| 3 | `<think>…</think>` in OpenAI-compatible content shown as the answer | the stream treated all `delta.content` as answer text (`openai_client.py:653` before) | `app/ai/llm/think_tags.py` (`ThinkTagSplitter`, `StreamTextRouter`): tags split across chunks, a bare `</think>` after reasoning turns held text into reasoning | `fcc3dabf` |
| 4 | Two parallel calls merged when a server reuses `index` 0 | `open_calls` keyed by `index` only (`openai_client.py:665` before) | a new distinct `id` under a used index starts a new call; minted ids stay unique | `a17d44eb` |
| 5 | No sampling defaults for open models | nothing sent unless the admin set it | `app/ai/llm/sampling.py`: publisher defaults for Gemma 4 (T 1.0, top_p 0.95, top_k 64), gpt-oss (T 1.0, top_p 1.0), Nemotron 3.5 Super (T 1.0, top_p 0.95); only keys the request does not set, admin temperature wins, `top_k` via `extra_body`, one retry without it if the endpoint rejects it | `9cdc6038` |

Not affected: the Anthropic, Bedrock, Gemini and OpenAI Responses clients. #1 coercion and #2 run
in the planner for every provider. As first shipped, coercion applied its rules wherever they
matched, so on a schema the rules only partly read it could rewrite arguments that were already
valid. Since round 2 (`f949c6c5`) it validates against the tool's JSON schema first, returns valid
arguments unchanged, and keeps a fix only when it leaves fewer schema errors. #2 acts only on keys
and values that show the parser's delimiter damage.

## Loop A: unit tests

| Test file | Tests | Fails without the fix |
|---|---|---|
| `tests/unit/test_openai_compatible_tool_call_index.py` | 4 | 3 |
| `tests/unit/test_openai_compatible_think_leak.py` | 13 (stream shapes, tags split across chunks, held text) | 8 |
| `tests/unit/test_tool_schema_flatten.py` | 9 | n/a (new module) |
| `tests/unit/test_toolcall_near_miss_arguments.py` | 27 | the alias tests |
| `tests/unit/test_toolcall_skipped_delimiter.py` (+ fixture `fixtures/toolcall_args/gemma4_split_create_artifact.json`, 4 real Gemma payloads) | 37 | 13 |
| `tests/unit/test_open_model_sampling_defaults.py` | 19 | n/a (new module) |

Replay of every distinct rejected call recorded in the baseline planner dumps (56 calls):
30 validate after fix 1, 39 after fixes 1+2. The remaining 17 are genuinely wrong input (a
finding with no claim, evidence as bare ids, `edit_note` without `note_id`, a truncated edits
list, `visualization_type: "chart"`) and stay rejected on purpose.

Full unit suite: no failure in the touched areas. The failures it does show (SharePoint, SQL
guard dialects, Sybase, Fabric/ODBC, the OpenAI Responses client in `test_planner_upload_origin`,
JSX validation) fail identically on the commit before phase A (spot-checked file by file): they
come from missing system libraries in the sandbox.

## Loop B: live runs

Same stack, same data, tasks T1, T4, T6, T7 (EN+HE), T11 (HE) from the repro plan. "Rejected" =
a tool call refused before it ran (schema validation / malformed arguments). "Failed" includes
model-code errors (artifact parse/render), which these fixes do not target.

| Model | Runs | Rejected | Failed | Duplicates | Mean time |
|---|---|---|---|---|---|
| Gemma 4 31B, before | 16 (2 per variant) | **11** | 34 | 8 | 180 s |
| Gemma 4 31B, after | 16 | **0** | 18 | 10 | 151 s |
| Claude Haiku (control), before | 8 | 0 | 7 | 4 | 54 s |
| Claude Haiku (control), after | 8 | 0 | 5 | 3 | 50 s |
| gpt-oss-120b, before (T4, T6, T7) | 5 | 0 | 3 | 4 | 286 s |
| gpt-oss-120b, after | 5 | 0 | 2 | 8 | 338 s |

Gemma per task:

- **T1** (country revenue): before, every run had a rejected `create_data`
  (`visualization_type: "bar"`) and a retry; after, 1 call, 14–21 s, no failure.
- **T4** (active customers): before, the clarify call was rejected every run
  (`questions.0.text` missing, `allow_other: "true"`); after, it succeeds in 5–7 s.
- **T6** (sales dashboard): before, 5 `create_artifact` calls lost their `prompt` to the split
  text; after, none. EN builds on the first try (84–98 s vs 156–210 s).
- **T6 HE, T7, T11**: the remaining failures are model code: JSX with a Hebrew `"` inside an
  attribute (`title="סה\"כ הכנסות"`) or a geresh inside a single-quoted string, and chart
  contract errors (`TrendChart needs one row per time and asset`).

gpt-oss: no rejected calls before or after, so fixes 1–2 had nothing to fix there. Dashboards
built in 1 of 4 builder runs after vs 2 of 4 before, and duplicates went from 4 to 8. The
dumps show the repeats are separate planner iterations with distinct server call ids (the model
re-issues `describe_entity` / `create_data` with the same arguments after each result), not
calls split or merged by the stream (fix 4). That is the repeat-call problem phase B and the
separate loop guard target. The one dashboard (T6 HE) shows the correct $2,329. With one run
per variant the builder difference is within noise. The sampling defaults it now receives
(temperature 1.0, top_p 1.0) equal the OpenAI-compatible API defaults.

Control-model check: the post-fix EN T6 run ended in a clarify instead of a dashboard. None of
the phase A changes can reach that run: schema flattening, the think-tag router, the call-index
fix and the sampling defaults live only in the OpenAI-compatible client; the planner-side
repair and coercion return the arguments unchanged unless they log a change, and the backend log
has no repair or coercion line for the control runs. Two reruns of EN T6 both built a dashboard
(67–78 s; one shows the correct $2,329). Model variance, not a regression.

Where the improvement came from: in the live runs the model itself sent `bar_chart`, boolean
`allow_other` and `text` once it saw flattened schemas. The coercion and alias layer logged no
change in these 16 runs; it is a safety net proven by the replay above, not by the live runs.
The split-text repair fired twice (`create_artifact` `mode` and `prompt`). Gemma accepted
`top_k` (no rejection retry logged).

## Found, not fixed (out of scope)

- **Wrong numbers from model logic** (T6 should show $2,329 / 412 invoices on Music Store):
  Gemma's KPIs read $9,071, $1,021; the control model's post-fix HE run read $1,676 and left the
  date filter out (said so in its answer). Cause: sums computed client-side over a master table
  cut at the 1000-row org limit, or wrong SQL. The control model's post-fix EN T6 run ended in a
  clarify about unbound parameters instead of a dashboard.
- **Hebrew quotes break generated JSX** (Gemma, T6 HE): the model writes `סה"כ` inside a
  double-quoted attribute.
- **Hebrew request, English answer** once (Gemma T6 HE run 1), and the viewer showed a v1 artifact
  with "Script error" while the reply said nothing was saved.
- **Row cap hides data in charts** (Gemma T7 HE: only August shown).
- ~~A bare `</think>` with no reasoning field before it was not caught~~: fixed in round 2
  (`1ea6e0cf`) for a `</think>` that arrives within the hold window. A leak longer than the
  window still streams; only the tag is dropped, because text already shown is never taken back.
  The legacy `inference_stream` path has no splitter.

## Not verified

- Nemotron 3.5 Super was not rerun live; the think-leak fix is covered by unit tests built from
  the observed stream shape.
- Whether hosted Model APIs accept `top_k` (gpt-oss and Nemotron get no `top_k`; Gemma's
  deployment accepted it).

## Round 2: code-review fixes

| # | Finding | Fix | Commit | Test (fails without the fix) |
|---|---|---|---|---|
| 1 | After any reasoning delta, all answer text was held until `</think>`, a tool call or the end; gpt-oss and Gemma never send `</think>`, so their answer appeared only at the end | `think_tags.StreamTextRouter` holds only the first `hold_chars` of content (400; 4000 for `<think>`-template families such as Nemotron and Qwen; 0 for gpt-oss, Gemma 4, Claude and GPT, which have no think tag) and then streams | `1ea6e0cf`, `bde84ed1` | `test_openai_compatible_think_leak.py::test_answer_streams_before_the_response_ends`, `::test_a_short_answer_streams_at_once_for_models_without_think_tags` |
| 2 | A bare `</think>` with no reasoning field streamed the planning, with only the tag stripped | the same window applies with or without a reasoning field | `1ea6e0cf` | `::test_bare_close_tag_without_reasoning_field_moves_the_leak_to_reasoning` |
| 7 | A literal `</think>` in a real answer turned the answer before it into reasoning | only text still held can become reasoning; after release the tag is dropped | `1ea6e0cf` | `::test_close_tag_inside_a_streamed_answer_keeps_the_answer` |
| 3 | A dashboard with KPI, bar, table and line widgets on one query got REPEATED RESULT, then its turn ended | the produced-query key includes the view kind (rendered data model type, else `visualization_type`) | `d4804f49` | `test_agent_loop_guard.py::test_one_query_behind_several_different_widgets_is_not_flagged` |
| 8 | The loop guard casefolded every string, so `'web'` and `'Web'` filters were the same call | case, quotes and final punctuation are folded only for prose fields; SQL, code, values and identifiers are compared exactly apart from whitespace | `9c36b1c5` | `::test_values_that_differ_only_in_case_are_different_calls` |
| 4 | Coercion ran for every provider and could rewrite valid arguments | validate against the JSON schema first; coerce only on failure; keep the fix only when it leaves fewer errors | `f949c6c5` | `test_toolcall_near_miss_arguments.py::test_arguments_that_satisfy_the_schema_are_never_rewritten` |
| 5 | A call without an id followed by a second call on index 0 merged into `{...}{...}` | a new id or name closes a minted-id call whose arguments already parse as a complete object | `6fdc2af9` | `test_openai_compatible_tool_call_index.py::test_a_call_without_an_id_is_closed_by_the_next_call_on_its_index` |
| 6 | Family sampling defaults (T 1.0) reached one-shot calls such as titles and judges | applied only in `inference_stream_v2` | `175f9010` | `test_open_model_sampling_defaults.py::test_one_shot_calls_get_no_family_sampling` |

Trade-off (#1/#2): a leak longer than the window (the 3.2k-character Nemotron one fits in 4000,
but an unknown model's 1k leak does not fit in 400) streams, and only its tag is dropped. Text is
never taken back once shown.

### Live, round 2 (1 run each of T1, T4, T6 EN, T6 HE, T7 EN)

| Model | Runs | Rejected | Failed | Duplicates | Mean time | Final answer streaming |
|---|---|---|---|---|---|---|
| Gemma 4 31B | 5 | 0 | 5 | 2 | 95 s | 21–203 text events per answer; first visible text 0.8–12.8 s before the stream ends; 93–95% of dashboard-answer text arrived more than 1 s before the end |
| gpt-oss-120b | 5 | 0 | 3 | 3 | 198 s | 5–27 text events per answer, but the hosted endpoint generates the whole answer in under 0.5 s, so it is on screen at once |
| Claude Haiku 5.5 (control) | 5 | 0 | 3 | 0 | 46 s | 32–162 events, as before |

- **Streaming, before vs after.** An intermediate build with a 400-character window for every model
  still delivered gpt-oss's 333-character T1 answer and Gemma's 218-character one as one event at
  the end of the stream. That led to the zero window for families that have no think tag (`bde84ed1`).
- **Dashboards with several widgets on one query** were not cut off: no REPEATED RESULT warning
  and no refused call in any of the 15 runs. Eight of the nine dashboard runs saved a dashboard
  (gpt-oss T7 did not; 2 duplicate calls).
- **Guards:** no `loop guard refused`, `repaired tool name`, coercion or split-text repair log line
  fired in these runs.
- **Failures** are all known classes. Gemma and gpt-oss T6 EN sent a `date_range` default as a
  string (`ParamError`); this also happened in the baseline runs before phase A. Gemma T6 HE had
  the Hebrew-quote JSX parse error. The other failures were `edit_artifact`, `add_parameter` and
  `create_memory` errors that the model recovered from.
- **Against phase A:** 0 rejected calls on every model, and no `</think>` in any output. Gemma's
  mean time is lower, but the task mix differs (no T7 HE or T11), so that is not a like-for-like
  comparison.
- The artifact render check was unavailable in this sandbox: the installed Chromium build does not
  match the Playwright version. Dashboards were saved without it.

## Round 3: quote repair, model notes, date-range parameters

| Problem | Fix | Commit |
|---|---|---|
| Dashboard code fails to parse when a word contains a quote mark (Hebrew abbreviations such as `סה"כ`, English `Don't`); backslash escapes do not work in JSX attribute values, and the repair loop wrote the same code again | Only when the parse check fails: take Babel's error position, swap the plain quote there for its typographic form (`״` `׳` next to Hebrew letters, otherwise `’` `”`), re-parse, at most 5 times; keep the result only if it parses. Code that parses is never changed. `_artifact_parse.parse_check_with_quote_repair`, used by every create/edit path | `746a31e09` |
| Same | One line in the `create_artifact` / `edit_artifact` code-field descriptions: text containing `'` or `"` goes in a template literal | `9595d69e9` |
| gpt-oss narrates and repeats calls; Gemma 4 sums rows itself after the row limit cut the table | Short per-family notes appended to the system prompt (`planner/model_notes/`), chosen by `sampling.model_family`; only gpt-oss and Gemma 4 have notes, every other model gets a byte-identical prompt. Off switch: `features.model_notes` | `8cb49f18e` |
| A date-range filter failed in a loop: one model passed the parameter's name to `calendar_date_bounds`, another declared `"default": "null"` as a string | `"null"`/`"None"` defaults and values mean no value; the injected helper also accepts a declared parameter's name; the coder instruction names the real parameter; the error says what it received | `a2aa69b3a`, `be7b797cb`, `58b86c19e`, `059575a25` |

Unit tests: `test_artifact_quote_repair.py` (13, real Gemma excerpts as fixtures),
`test_artifact_code_quote_guidance.py` (2), `test_model_notes.py` (36),
`test_date_range_param_mistakes.py` (34). Each fix has tests that fail without it.

Not verified live: how often the quote repair fires, and whether the notes change gpt-oss or Gemma
behaviour. The notes are kept only if a live A/B shows they help.

## Phase B: reasoning replay A/B (done, not adopted)

Four mid-turn Gemma 4 chains (T2, T3, T6 EN, T6 HE), 6 samples per arm, thinking on, publisher
sampling. Arm A sends earlier assistant tool calls without reasoning (as today); arm B replays the
model's own reasoning on them (the chat template consumed it: +680 to +1,470 prompt tokens).

| Arm | Repeated calls | Invalid calls | Next call correct | Mean prompt tokens |
|---|---|---|---|---|
| A, no replay | 0 | 8 / 29 | 15 / 24 | 51,994 |
| B, replay | 0 | 6 / 25 | 17 / 24 | 52,960 |

No repeats in either arm, and the correctness difference is within run-to-run variance
(Fisher p = 0.76). Replay is not implemented. The T6 EN invalid calls were the Gemma long-text
split, which the request went around because it called the endpoint directly; the existing
`_restore_split_text` repair recovers the text in all 12 of them.
