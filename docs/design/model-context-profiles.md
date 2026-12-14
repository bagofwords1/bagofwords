# Model context profiles: slim, compact, regular

Status: implemented. Policy in `backend/app/ai/context_profiles.py`; settings
and the overview in `backend/app/services/context_profile_service.py`.

## Problem

Every planner call carries a large fixed part before any data or conversation:
the system prompt plus the full definition of every offered tool. With every
built-in tool an organization can have, that is about **78K tokens** in chat
(characters ÷ 4).

That suits frontier hosted models. It suits self-hosted open models
(Gemma 4, gpt-oss) much less:

- **Quality.** Mid-size open models get worse on long prompts well before
  their window is full.
- **Latency and throughput.** Every call prefills the fixed part. A per-minute
  token limit on a hosted open-model API is used up by a handful of calls.
- **Concurrency.** The KV cache is GPU memory shared by every user.
- **Fit.** A deployment with a reduced `max_model_len` (32K–64K) cannot hold
  the fixed part at all.

The existing trimming shrinks only the variable parts (transcript, schemas,
instructions). The system prompt and tool definitions were never trimmed.

## The profiles

A profile decides only the **fixed part**: which tools are sent in full,
which are searchable or off, how long parameter descriptions are, and how
long the system prompt is. The variable part (transcript, schemas, rows) is
still budgeted by the context window, except that compact and slim also cap
the preloaded columns per table (40 and 20).

| | Regular | Compact | Slim |
|---|---|---|---|
| Core tools | full | full | full |
| Standard tools | full | full | searchable |
| Extended tools | full | searchable | off |
| Sub-agent tools | full | full | off (no delegation) |
| Conditional tools | as before | join when their condition holds | join when their condition holds |
| Parameter descriptions (non-core tools) | full | 2 sentences / 280 chars | 1 sentence / 160 chars, no `examples` |
| System prompt | full | full, with the artifact essentials in place of the authoring guide | short prompt, with the artifact essentials |
| Artifact authoring guide | in the prompt | essentials (~2.3K tokens); the full guide joins after a failed build or edit | same as compact |
| Preloaded columns per table | org setting | ≤ 40 | ≤ 20 |

Estimated fixed size per call, with every built-in tool (an upper bound:
connection tools only appear with their connection):

| Profile | System | Tools | Total | Tools sent in full |
|---|---|---|---|---|
| Regular | ~16.7K | ~61.6K | ~78K | 75 |
| Compact | ~8.8K | ~39.7K | ~48.5K | 54 |
| Slim | ~6.1K | ~11.0K | ~17K | 9 (plus the search gateway) |

The AI settings page shows the same estimates, computed for the org's own
overrides.

**Regular is the prompt as it was.** A test renders it in chat, training and
deep mode, with and without built-in tool deferral, and it is byte-identical
to the code before this change. #2103's `defer_builtin_tools` still applies to
regular. One addition applies to every profile: `run_query` joins the
conditional tools (it needs a query to exist, like `read_query`).

### Tool tiers

| Tier | Tools |
|---|---|
| **Core** (full in every profile, schemas never shortened) | `create_data`, `describe_entity` (once its condition holds, see below), `describe_tables`, `inspect_data`, `clarify`, `read_instruction`, `search_instructions`, `create_artifact`, `search_agents`, `set_report_agents`. Training mode adds `create_instruction`, `edit_instruction`, `create_eval`, `search_evals`. An app's own conversation adds `read_artifact`, `edit_artifact`, `read_artifact_activity`. |
| **Conditional** | From `deferred_tools.CONDITIONAL`: `edit_artifact` (an artifact exists), `read_query` and `run_query` (a query exists), `describe_entity` (the run's agents have saved entities), `edit_doc`, `edit_note`. The condition decides first: a conditional core tool (`describe_entity`) joins in full when it holds and has nothing to act on until then. |
| **Extended** | Scheduling, `wait`/`cancel_wait`, `send_email`, broadcasts, `artifact_settings`, `manage_artifact_resources`, `generate_image`, `write_csv`, `request_agent_signin`, `delete_list_rows`, `read_artifact_activity`, sub-agent tools. |
| **Standard** | Everything else built in. A new tool lands here, so it is never hidden by default. |
| **Never shaped** | `search_tools`, `call_tool`, `execute_mcp`, `submit_list`, and every `mcp__*`, `browser_*`, `submit_*` tool. Their availability is decided where they are added (MCP: Tools max). |

Why `read_instruction` and `search_instructions` are core and locked: they
are the only way to load the org's instructions and skills, and the
"instructions first, never invent a definition" rule depends on them.

Why `create_artifact` is core: without it "build me a dashboard" is
impossible on that model.

Why core schemas are never shortened: their parameter text carries rules a
turn depends on ("every create_data call must name its data source"). In the
first live run, shortened `create_data` parameters produced repeated "No data
source specified" errors on Gemma and Haiku that regular never had.

Why sub-agent tools are never searchable: when sub-agents are on, the prompt
tells the model to delegate. A searchable `delegate` was called without its
schema and failed four times before succeeding. Slim turns delegation off
entirely (the prompt then says nothing about it).

### The slim system prompt

One builder (`PromptBuilderV3._build_slim_system`) says the same policy once
and short: identity and grounding, output protocol and `<more_tools>`,
routing with the instructions-first rule, org directives, platform, clarify
posture, error handling, analytics standards, dashboards in brief, language,
communication (actual values, row counts, citations, no internal ids) and the
trust rule for tool output. A unit test asserts the critical rules are in
every profile's prompt, in chat and training mode.

### Artifact essentials, and the full guide on failure

Compact and slim carry the **artifact essentials** in place of the ~11K-token
artifact authoring guide. That is about 2.3K tokens: the page skeleton and UI
v1 building blocks, the sandbox runtime rules (no imports, hook order), data
access by viz id, server-side parameters (the params contract the validator
enforces), provenance, the chart components (TrendChart, RankChart) and the
layout rule. A closing line says to chart data already fetched and names the
chart aliases the runtime draws (BarChart, LineChart, AreaChart, PieChart). The essentials are cut from the guide itself
(`artifact_authoring.build_artifact_essentials`), so the two cannot drift;
a unit test fails if a section heading they are cut at disappears.

The first `create_artifact` is a normal build. A model that writes valid code
is done in one call. When a `create_artifact` or `edit_artifact` call fails,
the full guide replaces the essentials in the system prompt for the rest of the
run (`PlannerInput.authoring_guide_loaded`). The failure tells the model
so: "Nothing was saved. The full ARTIFACT AUTHORING REFERENCE is now in your
system prompt: fix exactly what the error names, using it, and call the tool
again." Slim also keeps regular's rule that a failed build saved nothing and
must be fixed and called again.

Loading the guide changes the system prompt once in that run, so the next call
writes the prompt cache again. A run whose first build validates never pays
that cost.

Three earlier shapes failed in live runs:

- **The guide returned by a refused first call.** gpt-oss read the refusal
  as a failure, abandoned the dashboard and answered with code. Users would
  also have seen a red failed step.
- **The guide returned by a successful first call that built nothing.**
  gpt-oss never made the second call.
- **The guide loaded into the system prompt by a first call that built
  nothing.** gpt-oss still never made the second call, so the round trip
  itself was the problem.

The build-first shape has no round trip on the happy path.

### The searchable-tool list

Compact and slim list every searchable tool in `<more_tools>`: its name and a
one-line summary (70 characters in slim, without a leading "Purpose:" label).
The rule above the list says to fetch a tool's input schema with
`search_tools` (by name, a glob such as `edit_*`, or a regex) and run it with
`call_tool`. Off tools are not listed, because they cannot be called.
Conditional tools are named with their condition instead.

## Choosing a profile

Resolution, first match wins:

1. The model's own setting, `LLMModel.config["context_profile"]`, set on the
   model card (LLM page): Auto, Slim, Compact or Regular.
2. The organization's setting, `context_profile` (AI settings → Tools & MCP),
   default Auto.
3. Auto picks by the model's context window: below 48K slim, below 100K
   compact, otherwise regular. An unknown window keeps regular, so nothing
   changes for a model until someone chooses.

The model card shows what Auto resolves to and why ("Auto uses Compact
(organization setting)").

Not shaped, whatever the profile: automated turns (scheduled runs, webhooks,
wakes, check-ins), sub-agents and knowledge mode. They run a known task, often
exactly a tool a conversation would defer (`send_email` for a scheduled
report), and keep the regular prompt. An organization's Off still applies.

## Customization (AI settings)

Under Tools & MCP, the Context profile control has four cards (Auto with its
thresholds, and each profile with its estimated tokens per call) and a
"Customize tools" table. Each built-in tool shows its size, its state in each
profile (sent in full, on search, joins when needed, off) and an availability
select:

- **Default**: follow the profile.
- **Always on**: sent in full to every model, whatever the profile.
- **Off**: no model can use it (it is also refused if called by name).

Core tools that answer a data question (`create_data`, `describe_tables`,
`clarify`, `read_instruction`, `search_instructions`) cannot be switched off;
the API refuses it with 400. Overrides are stored in
`context_tool_overrides` as `{tool: "always" | "off"}` and merged on update
("default" removes one). System prompt sections are not customizable.

Precedence: the report's own disabled tools → org Off → org Always on →
profile tier → conditional.

## API

| Route | Who | What |
|---|---|---|
| `PUT /organization/settings` with `context_profile` / `context_tool_overrides` | `manage_settings` | Validated in `context_profile_service.validate_settings_update` |
| `GET /organization/context_profile` | any member | Profile, per-profile estimates, auto thresholds, tool rows |
| `POST /llm/models/{id}/set_context_profile?profile=` | `manage_llm`, or the provider's manager | `auto` removes the model's own setting; audited as `llm_model.context_profile_set` |
| `GET /llm/models/{id}/context_profile` | same | `{choice, profile, source}` |

## Live verification

See the PR for the measured run (Haiku 5.5, Gemma 4 31B, gpt-oss 120B, each
task under each profile).

## Not done

- The transcript budget still takes a flat share of the window. With a slim
  fixed part a small-window model could give the transcript more.
- Data-source schemas are capped by column count, not sent as table names
  only. With a real warehouse the preloaded schema can be bigger than the
  whole slim prompt.
- Instructions' text is not shortened.
