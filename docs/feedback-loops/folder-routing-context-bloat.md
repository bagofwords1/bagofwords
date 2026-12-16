# Feedback Loop — "with folders and sub-folders of agents, the context bloats fast because of routing — mostly the tool that picks the agent"

Reported: in a folder-scoped setup (nested folders, agents spread inside), planner
context grows quickly, and the agent-picking tool (`search_agents`) is the main
driver. This loop reproduces it against a live model (Claude Haiku 5.5) on
long, multi-step runs (6–8 planner steps per turn) and records what every
planner request actually carried.

**Status: reproduced and fixed (schema once per run; prefix stable mid-run). Turn-to-turn focus growth is still open, see below.**

## Root cause (validated)

1. **Folder scope always starts with no agent schema loaded.** For a
   folder-scoped report the preload threshold drops to 1
   (`backend/app/ai/agent_v2.py:2303`, and `:2072` for instructions). Any folder
   with 2+ agents starts with the roster only, so every run begins with a
   `search_agents` call.
2. **`search_agents` puts full schemas into its tool result.** It renders tables,
   tools and always-on instructions for up to 3 strong matches
   (`backend/app/ai/tools/implementations/search_agents.py:345` →
   `agent_focus_common.py:609`, `render_combined(index_limit=1000)`).
3. **The same schemas are then rendered into the context block as well.** The
   matches go into `loaded_agent_ids` (`search_agents.py:350`). That changes the
   focus key (`agent_v2.py:6949`), so the static context is rebuilt with the
   same schemas (`agent_v2.py:2326`). Both copies stay for the rest of the run.
   Measured: 106 of the 136 decoded lines in a `search_agents` result were also
   in the rebuilt context block. The rest was the hit list plus an
   `<available_skills>` catalog (~1.2k chars) that is attached to every result.
4. **The working set never shrinks during a run** (`agent_v2.py:2325`). Focus is
   also persisted on use, so later turns start with every agent used so far
   fully rendered, even a turn that only writes a doc.
5. **Folder paths cause false strong matches.** `folder_path` is in the
   strong-match text (`search_agents.py:256`). Searching for `["Growth"]` (the
   folder name) marks every agent in that folder strong. Searching for
   `["Paid Media","spend"]` marks every agent in that sub-folder strong. Either
   way the top 3 get full schemas.
6. **Trimming older results doesn't shrink them.** The digest step swaps a
   result for its `summary` (`transcript_bridge.py:130`), and for
   `search_agents` the summary already contains the schemas. Results from
   earlier turns do get compacted (~640 tokens each); within a run they stay
   full size.

Not routing, but measured too: the system prompt plus 44 tool definitions are
~53k chars/4 per step (~55–60% of each request). That's the biggest fixed cost.

## Loop B — live reproduction (real LLM)

There is no Loop A: the claim is about what the live planner sends. Loop B
records every Messages API request body with a local pass-through proxy. The
proxy keeps no headers, so no key is stored.

```bash
cd backend
export TESTING=true ENVIRONMENT=production TEST_DATABASE_URL=sqlite:///db/agent.db
export BOW_ENCRYPTION_KEY=<stable fernet key>   # the backend auto-reloads; a random key breaks stored creds
export ANTHROPIC_BASE_URL=http://127.0.0.1:8099
W=/tmp/folder-bloat; mkdir -p $W/caps
uv run python ../tools/agent/folder_routing_bloat/cap_proxy.py $W/caps 8099 &
uv run alembic upgrade head && uv run python main.py &
uv run python ../tools/agent/seed_org.py --demo
ANTHROPIC_API_KEY=... HAIKU_MODEL_ID=claude-haiku-5-5 uv run python ../tools/agent/setup_haiku_llm.py
ROOT=Growth WIDE=34 uv run python ../tools/agent/folder_routing_bloat/seed_folder_agents.py $W   # 8 agents in 3 sub-folders, ~40 tables each
uv run python ../tools/agent/folder_routing_bloat/drive.py $W x Growth rule      # folder routing instruction
uv run python ../tools/agent/folder_routing_bloat/drive.py $W wide_folder Growth folder   # 3-turn task
python3 ../tools/agent/folder_routing_bloat/usage.py $W/run_wide_folder.json
python3 ../tools/agent/folder_routing_bloat/share.py $W/caps $W/run_wide_folder.json
python3 ../tools/agent/folder_routing_bloat/copies.py run $W/caps   # schema copies per request
```

### Observed (Haiku 5.5, folder `Growth`, 8 agents of ~40 tables)

Planner input tokens per step, from `llm_usage_records` (uncached + cache read + cache write):

| Turn | Steps | Per-step input | Planner input | Cache writes |
|---|---|---|---|---|
| 1 (4-part funnel review) | 6 | 78k → **146k after first `search_agents`** → 166k | 825k | 269k |
| 2 (email + CRM) | 8 | 126k → 169k | 1.25M | 138k |
| 3 (write a doc) | 2 | 139k, 141k | 280k | 14k |

Composition of each planner request (chars/4 estimate):

- Step 1: roster plus routing rule ≈ 0.8k. No schema yet.
- Step 2, after two parallel `search_agents` calls (6 agents):
  - The context block's schema went 0 → 13.9k.
  - The two tool results added 17.3k, nearly all of it the same tables.
  - **36% of the request is routing-loaded schema**, and half of that is a duplicate.
- After the first search, 26–36% of every step is agent schema brought in by
  routing: about **567k of 2.2M planner tokens** over the run.
- Turn 3 only wrote a doc, yet still carried 6 agents' full schemas on every step.

A smaller control (12 agents with 5–8 tables each, `Marketing` folder) showed
the same pattern at smaller scale. The context block went 822 → 3,928 tokens
and the `search_agents` result was 4,450 tokens. The 3-result cap also forced a
second search for the fourth agent.

## The fix

Finding an agent is one step, loading it another, and the planner owns the
schema:

- **`search_agents` returns a list, never schema** (`search_agents.py`). Each
  hit has name, id, folder, one-liner, table count, tool surface, status flags,
  and `matched: table(columns)` evidence. Matching now covers column names
  (`DataSourceTable.columns`, minus admin-excluded columns). A term found in
  most agents' schema (`id`, `created_at`) neither counts toward ranking nor
  shows up as evidence. Each query term counts once, whatever its plural
  variants. `folder_path` is no longer part of ranking. When exactly one agent
  matches by name or description, search loads it; otherwise nothing loads.
- **`set_report_agents` is the loader.** Its result is a one-line
  acknowledgement with no schema. `mode=add` (the default) keeps the agents
  already loaded; `mode=replace` keeps only the given ones and lets the model
  shrink the focus.
- **The planner appends, it doesn't rewrite.** When the working set grows
  mid-run, `AgentV2._append_loaded_agents` renders only the new agents
  (`render_loaded_agents`: the same `top_k`/`index_limit` as the run's block,
  always-on rules not already in context, no skills catalog). It adds them as
  a `<loaded_agents>` text part after the tool results that loaded them. The
  run-start context block stays byte-stable, and text parts are never trimmed.
  The next turn starts from the persisted focus. Without a transcript (legacy
  path), it falls back to the old re-render.
- Roster guidance and tool descriptions describe the find → load flow.

Tests:
- `tests/e2e/rbac/test_agent_loading_context.py` checks four things. A search
  result carries no schema. A loaded agent's schema appears exactly once in the
  next request. The first message is unchanged by the load. Agents that were
  never loaded never appear. It also covers the single-match auto-load and
  `add`/`replace`. Three of the four fail on the old code.
- `tests/unit/test_search_agents_matching.py` covers column matching, generic
  term damping and per-term counting.

### Observed after the fix (same task, same folder, Haiku 5.5)

| | Before | After (run 1) | After (run 2) |
|---|---|---|---|
| Planner steps (turns 1/2/3) | 6 / 8 / 2 | 6 / 7 / 3 | 8 / 8 / 2 |
| **Planner input per step, avg** | **147k** | **123k** | **122k** |
| Turn 1 per step | 137k | 102k | 106k |
| Turn 2 per step | 156k | 133k | 133k |
| Turn 3 per step (doc only) | 140k | 141k | 142k |
| Step 2 input (first step after loading 6 agents) | 146k | 107k | 107k |
| Copies of a loaded agent's schema per request | **2** | **1** | **1** |
| Context block (first message) during turn 1 | 0.8k → 14.7k (rebuilt) | 0.8k, unchanged | 0.8k, unchanged |
| `search_agents` result | 22.8k–31.6k chars | 504 chars | — (model loaded from the roster) |
| `set_report_agents` result | schema + rules | 148–279 chars | ~280 chars |
| Planner cache writes (3 turns) | 421k | 285k | 214k |
| Planner input total | 2.35M | 1.97M | 2.20M |

Both after-runs finished the same work (4 queries in turn 1, 3–4 in turn 2,
the doc). Totals depend on how many steps the model takes. In after-run 2,
turn 1 had three answer-without-tool steps before `create_doc`; those steps
don't touch agents. So **input per step** is the comparable number: −17%
overall, −24% in turn 1.

**Still open:** turn 3 did not improve. With `mode=add` the persisted focus now
collects every agent loaded across turns (8), where the old focus-on-use froze
it after turn 1 (6). A doc-only turn therefore carries all 8 schemas. Fixing
that needs the focus to record whether the user or the agent set it, so the
agent's part can be pruned to what was used last turn. That is a schema change
and is left for a follow-up. The fixed system prompt plus tool definitions
(~53k chars/4 per step) is now the largest share of each step and is also a
separate item.

## What this proves / regression notes

Before the fix, each searched agent's schema was paid for twice for the rest of the run, and
folder-scoped reports always take that path. The cost scaled with schema
width: a 3-agent search result was ~2× larger with ~40 tables per agent than
with ~7 (8.4–8.9k vs 4.5k), and `index_limit=1000` puts no practical cap on
warehouse-sized agents. The prefix rebuild after every working-set change also shows up
as large cache writes (269k in turn 1).

Setup issue found while building the loop: `main.py` runs with auto-reload. If
`BOW_ENCRYPTION_KEY` is unset, each reload generates a new key, and the next
completion fails with `cryptography.fernet.InvalidToken`. Pin the key.
