# Feedback Loop — sub-agent scope: "can a sub-agent be scoped to a sub-sub-folder?"

The question: on a report scoped to a folder of folders of folders, can the
main agent start a sub-agent limited to one grandchild folder? The answers
before this change:

1. **A sub-agent's agent list was a hint, not a limit.** `delegate(agent_ids=[A])`
   only *focused* the child on A. Every other agent of the report stayed in the
   child's run, with clients, in its roster, searchable and queryable.
2. **On an Auto report (nothing pinned), narrowing did nothing at all.**
   `delegate` checked the ids against `report.data_sources`, which is empty
   under Auto, so every id was dropped as "not attached" and the child got
   the whole org.
3. **There was no way to scope a child by folder.** `delegate` took agent ids
   only; "investigate the EMEA folder" meant listing agent ids by hand.
4. **A child's folder knowledge was the report's, never its own** — a child
   working on `Sales / EMEA` read the rules of the whole report scope.

Depth stays one (a sub-agent still cannot delegate): two waves cover a tree,
and nesting would need a fan-in per level and could deadlock on the per-report
concurrency cap. Hidden middle folders behave as in the Knowledge Explorer: a
visible folder under a hidden one is its own root and is not part of the
hidden folder's parent's subtree.

## Root cause (validated)

- Child runs resolved the *report's* scope like any chat turn:
  `SubAgentService.launch_pending` called `create_completion` with no run
  scope (`backend/app/services/sub_agent_service.py`, the `create_completion`
  call in `launch_pending`), and `AgentV2._init_sub_agent` only wrote the ids
  into the in-memory `focused_data_source_ids`
  (`backend/app/ai/agent_v2.py:9766-9774`), which drives which schemas render
  in full — not which agents the run has.
- `record_delegation` validated `agent_ids` against
  `report.data_sources` (old `sub_agent_service.py:195`), which Auto never fills:
  `resolve_run_agents` resolves Auto at run time without attaching
  (`backend/app/ai/tools/implementations/agent_focus_common.py`).
- `resolve_candidate_agents` (behind `search_agents`) re-resolved the report's
  folder or Auto scope, so even a correctly narrowed child could rediscover
  the agents it was narrowed away from — validated by reverting only that
  branch: `test_child_cannot_discover_agents_outside_its_scope[folder]` fails
  with `{'leaf', 'mid', 'root', 'side'} == {'leaf'}`.

## Loop A — deterministic reproduction (scripted LLM, no provider)

`backend/tests/e2e/rbac/test_sub_agent_scope.py`. The org has a three-level
tree, one agent per level, one rule per folder:

```
Root/ → agent_root        Mid/ → agent_mid        Leaf/ → agent_leaf
  Mid/                      Leaf/
    Leaf/                 Side/ → agent_side       (no folder) → agent_loose
  Side/
```

The parent is scripted to call `delegate(...)`; the child records every
prompt it is shown (and, in one test, calls `search_agents` twice); routes,
services, the agent loop, the wave launcher and the child's own run are real.
Invariants, each on Auto / manual / folder reports where it applies:

| test | invariant |
|---|---|
| `test_child_runs_on_exactly_the_agents_it_was_given` | `agent_ids=[leaf, side]` → the child is shown exactly those two agents |
| `test_folder_delegation_covers_the_visible_subtree` | `folders=[Mid]` (by id **and** by path) → exactly `mid` + `leaf`; Mid's rule present, Side's rule absent |
| `test_delegation_never_widens_the_parent_scope` | report on `Mid`: `folders=[Side]` and `agent_ids=[loose]` are refused, `folders=[Leaf]` starts |
| `test_child_cannot_discover_agents_outside_its_scope` | a child given `[leaf]` that runs `search_agents` (keyword + directory) still finds only `leaf` |

```bash
cd backend
export BOW_DATABASE_URL="sqlite:///db/app.db" TESTING=true
uv run pytest tests/e2e/rbac/test_sub_agent_scope.py -q --db=sqlite
```

Observed on the code before the fix (app changes stashed, test kept) — all nine fail:

```
FAILED test_child_runs_on_exactly_the_agents_it_was_given[auto]    {'leaf','loose','mid','root','side'} == {'leaf','side'}
FAILED test_child_runs_on_exactly_the_agents_it_was_given[manual]
FAILED test_child_runs_on_exactly_the_agents_it_was_given[folder]  {'leaf','mid','root','side'} == {'leaf','side'}
FAILED test_folder_delegation_covers_the_visible_subtree[auto]      (delegate has no `folders`)
FAILED test_folder_delegation_covers_the_visible_subtree[folder]
FAILED test_delegation_never_widens_the_parent_scope
FAILED test_child_cannot_discover_agents_outside_its_scope[auto]
FAILED test_child_cannot_discover_agents_outside_its_scope[manual]
FAILED test_child_cannot_discover_agents_outside_its_scope[folder]
```

After the fix: `9 passed`. With the existing sub-agent, folder and delegate
suites (`tests/e2e/test_sub_agents.py`, `tests/e2e/test_sub_agent_messages.py`,
`tests/e2e/rbac/test_agent_folders.py`, `tests/unit/test_delegate_input.py`,
`tests/unit/test_sub_agent_*.py`): `75 passed`.

## Loop B — live, as a user (Claude Haiku 5.5)

Real stack, real model (`claude-haiku-5-5`, org default), a real browser
signing in and typing. The key comes from the environment only.

```bash
tools/agent/boot_stack.sh --dev
cd backend && uv run python ../tools/agent/seed_org.py
ANTHROPIC_API_KEY=… HAIKU_MODEL_ID=claude-haiku-5-5 uv run python ../tools/agent/setup_haiku_llm.py
uv run python ../tools/agent/seed_sub_agent_scope.py > /tmp/seed.json     # Company › Sales › EMEA / Americas, Finance, a loose agent
cd ../frontend && SEED_JSON=/tmp/seed.json node ../tools/agent/verify_sub_agent_scope.mjs   # screenshots → media/pr/sub-agent-scope/
cd ../backend && uv run python ../tools/agent/check_sub_agent_scope.py --db db/agent.db <report ids from results.json>
```

The user asks, on a report scoped to the Company folder and again on an Auto
report: *"What was total revenue in each sales region last month? Investigate
each region separately with its own sub-agent, one per region folder under
Company… / Sales, and give me both totals."* `check_sub_agent_scope.py`
compares, per child, the recorded scope with the agents its execution was
exposed to and the agent ids its tool calls named.

Observed (2026-11-29, Haiku 5.5). Four reports, eight children, every one
`PASS` in `check_sub_agent_scope.py` — exposure and tool calls never left the
recorded scope:

| report | user asked | parent's delegate calls | child scope (exposed = touched) | answer |
|---|---|---|---|---|
| folder (Company) | one sub-agent per region | `agent_ids=[Americas]`, `agent_ids=[EMEA]` | Americas Orders / EMEA Orders | 3,700 + 2,500 |
| **Auto** | same | same | Americas Orders / EMEA Orders — before the fix every id was dropped and each child got the whole org | 3,700 + 2,500 |
| folder (Company), split | one per folder: Sales, Finance | `agent_ids=[Americas, EMEA]`, `agent_ids=[Finance]` | both Sales agents (two subfolders) / Finance Budget | 6,200; 300,000 |
| folder (Company), folder-scoped | "scope each sub-agent to its region folder" | `folders=["Company… / Sales / Americas"]`, `folders=["… / EMEA"]` | Americas Orders / EMEA Orders, `folder_ids_json` set | EMEA **€2,500.00** — the EMEA folder's rule reached its child; the Americas child's code labels revenue "$ USD" |

```
report caa3c9ba…: 2 sub-agent(s)
  [PASS] Americas region revenue total (finished)
      scope:   ['Americas Orders 8120']  folders=['a5dc58c1-…']
      exposed: ['Americas Orders 8120']
      touched: ['Americas Orders 8120']
  [PASS] EMEA region revenue total (finished)
      scope:   ['EMEA Orders 8120']  folders=['9a1b5649-…']
      exposed: ['EMEA Orders 8120']
      touched: ['EMEA Orders 8120']
```

Left alone, Haiku narrows by `agent_ids` (the roster gives it ids); it used
`folders` when the user asked for folder scoping. Both are hard limits now.

Screenshots in `media/pr/sub-agent-scope/` (`01…09`, `folders/`), and the
card before/after in `media/pr/sub-agent-scope/card/`: the delegate card now
says what the child may reach — "Folders: Company… / Sales / EMEA" or
"Agents: Americas Orders, EMEA Orders".

## The fix

- **Hard child scope** — `prepare_run_agents(restrict_agent_ids=…)`
  (`agent_focus_common.py`): after the run's own scope is resolved, agents
  outside the ceiling get no client, no schema and no roster line, and the
  in-memory `report.data_sources` is scoped to them. Personal connectors stay
  (they are never an agent choice). It can only narrow. `launch_pending`
  passes the child's `agent_ids_json` as that ceiling and its
  `folder_ids_json` as the run's folders, through
  `CompletionService.create_completion(run_restrict_agent_ids=…, run_folder_ids=…)`.
- **Validation against the run, not the report** — `delegate` hands
  `run_scope_agents(runtime_ctx)` (what Auto actually resolved) to
  `resolve_child_scope` (`sub_agent_service.py`), which accepts agent ids or
  exact names and folder ids or roster paths, refuses anything outside the
  parent's scope by name (a folder outside a folder-scoped report's branch,
  an agent the run lacks), and refuses a call that would start a child with
  nothing.
- **`delegate(folders=[…])`** — expands each folder to its visible subtree's
  agents (the Knowledge Explorer's clipping, via `visible_branch`), combinable
  with `agent_ids`; stored on `sub_agent_runs.folder_ids_json` (migration
  `subscope01`). The child's folder knowledge comes from those folders.
- **Search stays inside** — `resolve_candidate_agents(mode="subagent")` returns
  the child's own run agents.
- **UI** — the delegate card shows the child's scope ("Folders: …" or
  "Agents: …") when the parent narrowed it (`DelegateTool.vue`, `en/es/he`).

## What this proves / regression notes

- A narrowed child cannot see, search or query an agent outside its scope, on
  every report kind; a folder delegation reaches grandchild folders; nothing
  widens the parent's scope.
- `ERROR … recording run exposure failed` appears in the test logs with and
  without this change (seen on the stashed run too): pre-existing, unrelated.
- Folder rules load per folder, not per agent: a run follows the rules of the
  folders it is scoped to (`instruction_scope`,
  `backend/app/services/folder_knowledge.py:30`); focusing an agent loads that
  agent's own rules only. So a child narrowed by `agent_ids` alone now also
  gets its agents' home folders as its knowledge folders (visible to the user,
  and inside the report's folders when the report is folder-scoped) —
  `knowledge_folders` in `resolve_child_scope`. Seen live before this
  follow-up: `agent_ids` children answered "2,500", the `folders` child
  "€2,500". Checked by `test_child_runs_on_exactly_the_agents_it_was_given`
  (Leaf/Side rules present, Mid's absent; fails with the change reverted).
- `tests/e2e/rbac/test_list_files_persist_per_user.py` errors in this sandbox
  (`session.verify` is the proxy's CA-bundle path, the test expects `True`);
  environment-only, unrelated. The rest of `tests/e2e/rbac` plus the
  focus/search/scheduled/folder suites: `1889 passed`.
- Live, `inspect_data` sometimes returned no frame on its first sandbox
  attempt (`code sandbox: done … rows=None`), succeeded on the retry
  (`rows=1`), and the child still reported "no results". The queries ran on
  the right agent and returned rows; the same code succeeds when run directly
  (sync and async, sandbox on). Code-execution behaviour, not scope — filed
  separately.
- `search_agents(path_glob="Sales/**")` is anchored at the root, so a model
  that guesses a top-level `Sales` misses `Company / Sales`; seen live on the
  Auto report before the prompt named the full path. Pre-existing behaviour,
  not changed here.
