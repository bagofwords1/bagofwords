# Feedback Loop — "every built-in tool is sent on every planner call"

The planner (PlannerV3, native tool_use) sends the full JSON schema of every built-in tool on
every call: 46 tools in chat mode and 56 in training mode, about 80k–100k input tokens before
the conversation even starts. Most of these tools (scheduling, email, broadcasts, evals,
prompt authoring…) are used in a small share of runs. MCP tools already sit behind
`search_tools` + `call_tool` once there are more than `tools_max`. This loop checks that the
same mechanism works for rarely used built-in tools, without hurting tool choice or prompt
caching.

## Design (validated)

- **Policy** — `backend/app/ai/tools/deferred_tools.py`.
  - `_COMMON` (chat and training) and `_TRAINING` (training only) list the always-deferred
    tools.
  - `CONDITIONAL` lists tools that load only once they have something to act on:
    `edit_artifact` (a page exists), `edit_doc` (a doc exists), `edit_note` (a note exists),
    `read_query` (a query exists, after `create_data`), and `describe_entity` (the
    conversation's agents have saved queries).
  - Nothing is deferred for scheduled, webhook, wait or sub-agent runs, or in knowledge
    mode. Those runs have no person to wait on a search and use a narrow tool set.
  - Off unless the org turns on the `defer_builtin_tools` AI setting (added later, see
    `2026-12-13-defer-builtin-tools-setting.md`). `BOW_DEFERRED_TOOLS` (0/1) overrides the
    setting for the whole server.
- **Catalog** — `ToolDescriptor.deferred` / `.conditional` (`app/schemas/ai/planner.py`). A
  deferred tool stays in the catalog, so every existing "is this tool offered" check is
  unchanged. `_tool_specs_from_catalog` (`prompt_builder_v3.py:61`) leaves it out of the
  tools list.
- **Hint** — `_more_tools_text` (`prompt_builder_v3.py:75`) lists each always-deferred tool
  in `<more_tools>` with a one-line description. It also lists every conditional tool with
  its condition, **whether or not the condition is met**, so the system prompt stays the
  same when a tool joins the tools list. This keeps the cache prefix stable.
- **Search** — `search_tools` searches deferred built-ins first, then deferred MCP tools.
  It matches words, globs (`edit_*`) and regexes (`/^get_eval/`). An exact name comes first,
  with its full `input_schema`.
- **Call** — `call_tool(name=<built-in>)` is rewritten to the real tool before dispatch
  (`agent_v2.py` `_rewrite_deferred_builtin_action`). From there on it runs the same code
  path, permissions and UI card as a native call. call_tool's own `title` is *not* copied
  into the arguments, because `title` is real data for `create_scheduled_task`.
- **Conditions** — `_unmet_conditions` (`agent_v2.py:11058`) runs a few cheap EXISTS queries
  scoped to the report (and to the org's agents, for entities). It runs at init and again at
  each loop head, for the tools still waiting (`_refresh_conditional_tools`). If a check
  fails, all conditions count as met, so a tool is never hidden because of an error.
- **edit_instruction** — the description was cut from 3,528 to 1,418 characters (1,202 → 481
  tokens) while keeping every rule. This also fixed a real bug: two rejection messages told
  the model to append with `old_text: ""`, which the tool itself rejects.

## Loop A — deterministic (no external services)

```bash
cd backend
TESTING=true BOW_DATABASE_URL=sqlite:///db/app.db .venv/bin/pytest --db=sqlite -q \
  tests/unit/test_deferred_builtin_tools.py tests/e2e/test_conditional_tool_checks.py
# 49 passed (unit) + 7 passed (e2e)
```

- The **unit** tests cover:
  - Policy: core tools are never deferred; automated, sub-agent and knowledge runs defer
    nothing; the kill switch works.
  - Prompt: deferred tools are out of the tools list and named in `<more_tools>`; the
    system prompt is byte-identical when a conditional tool joins; tool definitions shrink
    by more than 10%.
  - search_tools: glob, regex and exact-name ranking.
  - The call_tool rewrite: a switched-off tool stays unreachable, and other call_tool
    calls are left alone.
- The **e2e** tests run `_unmet_conditions` against a real DB. An empty conversation leaves
  all five tools unmet. Seeding a page, doc, note or query meets only its own tool. Another
  report's objects don't count. A failing DB returns "all met".
- **Mutation check.** Each of these, applied alone, turned tests red (10 failures in all):
  - dropping the deferred skip in the prompt builder;
  - breaking the rewrite;
  - ignoring `unmet`;
  - reverting the search entry join (a leading space broke anchored globs and regexes for
    built-ins; this was a real bug caught during the loop).

## Loop B — live (Claude Haiku 5.5, Music Store demo)

Stack: `tools/agent/boot_stack.sh --dev`, `seed_org.py --demo`, `setup_haiku_llm.py`. The API
key comes from an environment variable only.

```bash
python tools/agent/deferred_tools_live.py --scenario all --label after
BOW_DEFERRED_TOOLS=0 (restart backend; or turn the org setting off) ; python tools/agent/deferred_tools_live.py --scenario all --label before
python tools/agent/deferred_tools_ab_summary.py
```

- **schedule** — "Every Monday at 9am, send me the total number of customers…". The
  sequence was `search_tools("create_scheduled_task")` → `call_tool` →
  `create_scheduled_task` (success). The log shows
  `call_tool -> deferred built-in create_scheduled_task`.
- **conditional** — four turns: table → "show me the SQL" → dashboard → retitle.
  - `read_query` became native mid-run, right after `create_data`.
  - `edit_artifact` became native after `create_artifact`.
  - The retitle used `edit_artifact` natively, with no search.

### Token count (Anthropic `count_tokens`, system prompt + tools, default org)

| Mode / state | Native tools | Before | After | Δ |
|---|---|---|---|---|
| chat, new conversation | 46 → 27 | 79,601 | 58,124 | **−27.0%** |
| chat, after artifact + query + doc | 46 → 31 | — | — | −21.5% |
| training, new conversation | 56 → 31 | 102,297 | 73,284 | **−28.4%** |
| training, after objects exist | — | — | — | −24.1% |

### Live A/B with caching (planner calls, 5 turns each)

| | Before | After | Δ |
|---|---|---|---|
| planner calls | 9 | 10 | +1 (the search step) |
| input tokens | 785,399 | 692,918 | −11.8% |
| input per call | 87,266 | 69,291 | **−20.6%** |
| cache read | 738,304 | 637,124 | −13.7% |
| cache write | 24,673 | 30,887 | +25.2% |
| cache hit rate | 94.0% | 91.9% | −2.1 pt |
| planner cost | $0.0141 | $0.0140 | −0.4% |

How to read this:
- At a 94% cache hit rate, cost stays flat. The extra search call and its cache write
  cancel out the smaller prompt.
- The real gains are elsewhere:
  - about 18k fewer tokens on every call, which is more context left for data and history;
  - a cheaper cold cache, for a first message or after the cache expires;
  - fewer tools for the model to choose between.
- Conditional tools joining the list did **not** change the system prompt, which is why the
  cache hit rate stayed above 91%.

### UI

- A built-in tool reached through `call_tool` renders its own card (here, the scheduled
  task card). While it runs, the step reads "Finding the scheduling tool (2)", and no raw
  `call_tool` card appears (see `media/pr/exciting-cray-ceg91x/live-schedule.gif`).
- Simple UI change in `MCPTool.vue`:
  - `search_tools` shows "Searching tools…" (en/es/he);
  - each search result is shown as one line, `name — first sentence`, instead of the
    tool's full manual.

## What this proves / regression notes

- Deferral works end to end on a small model. It finds the deferred tool, runs it, and the
  user sees the same result card.
- Conditional tools appear exactly when there is something for them to act on, and the
  prompt cache prefix stays stable.
- Full unit suite: 15,031 passed, 48 failed, 9 errors. The failures are all in files that
  also fail with the change stashed (58 failed, 9 errors). They come from the environment:
  no libodbc, Sybase/Fabric drivers, self-signed TLS, JSX validation.
- Sandbox gotcha: `restart_backend.sh` without a pinned `BOW_ENCRYPTION_KEY` makes stored
  provider keys unreadable ("Agent failed:", `InvalidToken`). Re-run `setup_haiku_llm.py`
  after a restart.
