# Feedback Loop — "with folders and sub-folders of agents, the context bloats fast because of routing — mostly the tool that picks the agent"

Reported: in a folder-scoped setup (nested folders, agents spread inside), planner
context grows quickly, and the agent-picking tool (`search_agents`) is the main
driver. This loop reproduces it against a live model (Claude Haiku 5.5) on
long, multi-step runs (6–8 planner steps per turn) and records what every
planner request actually carried.

**Status: reproduced, not fixed.**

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

Not implemented. Candidates, biggest gain first:

1. Return only a ranked list (name, id, folder, one-liner) from `search_agents`
   and let the context-block rebuild show each schema once.
2. Give `search_agents` a real digest so its results can shrink when the
   context is trimmed.
3. Remove `folder_path` from the strong-match text, or make it a weak match.
4. Drop `<available_skills>` from `render_agents_full`'s instruction render.
5. Limit or age out `loaded_agent_ids` and persisted focus (keep agents actually
   used this turn).
6. Look separately at the ~53k fixed system prompt plus tool definitions on
   every step.

## What this proves / regression notes

Each searched agent's schema is paid for twice for the rest of the run, and
folder-scoped reports always take that path. The cost scales with schema
width: a 3-agent search result was ~2× larger with ~40 tables per agent than
with ~7 (8.4–8.9k vs 4.5k), and `index_limit=1000` puts no practical cap on
warehouse-sized agents. The prefix rebuild after every working-set change also shows up
as large cache writes (269k in turn 1).

Setup issue found while building the loop: `main.py` runs with auto-reload. If
`BOW_ENCRYPTION_KEY` is unset, each reload generates a new key, and the next
completion fails with `cryptography.fernet.InvalidToken`. Pin the key.
