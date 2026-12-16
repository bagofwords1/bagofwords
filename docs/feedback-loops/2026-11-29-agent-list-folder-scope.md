# Feedback Loop — "Submit list tool … is not visible if folder only is in scope"

A report scoped only to an agent folder (no agents attached directly) never
offered the planner a `submit_<list>` tool, even though the folder's agents
had Agent Lists the user could write to. The rest of the run (roster,
schemas, queries) used the folder's agents normally. Claim validated: the
list tools and the `submit_list` gateway computed scope from report
attachments only, and folder agents are never attachments.

## Root cause (validated)

- `backend/app/ai/tools/list_tool_registry.py:35-41` (before) built the list
  tools from `report_data_source_association` only and returned `[], {}` when
  it was empty, which it always is for a folder-only report.
- `backend/app/ai/tools/implementations/submit_list.py:96-107` (before)
  checked the list's agent against that same table, so a direct call was
  refused with "list '…' is not available in this conversation". Fixing only
  the registry would have moved the failure from "not offered" to "refused".
- Folder agents are resolved at run time by `resolve_run_agents` /
  `folder_branch_agents` (`app/ai/tools/implementations/agent_focus_common.py:118,313`)
  and passed to `AgentV2` as `data_sources`. They are never written to the
  attachment table.

The tool description (`app/services/agent_lists/compiler.py:140`) already
names the list and the agent. It never reached the model because the tool
was never registered.

## Loop A — deterministic reproduction (no external services)

```bash
cd backend
uv sync --frozen --extra dev
export BOW_DATABASE_URL="sqlite:///db/app.db" TESTING=true
mkdir -p db
uv run pytest tests/e2e/rbac/test_agent_list_folder_scope.py -q --db=sqlite
```

The fixture builds folder `Legal` with subfolder `EMEA`, plus an unrelated
folder and an unfiled agent, each agent with one list. Reports are created
through `POST /api/reports` with `agent_folder_ids` only. The LLM is the only
thing scripted. The full-loop test drives `POST /reports/{id}/completions`
and calls `submit_contracts` if the planner is offered it.

Observed on the old code (fix stashed):

```
E   assert set() == {'120ca6c0-…'}                      # folder viewer: no tools
E   AssertionError: {}                                   # admin: registry returns nothing
E   AssertionError: [['add_parameter', …, 'create_data', …]]   # planner catalog, no submit_contracts
FAILED …::test_folder_scoped_report_offers_and_accepts_every_list_in_the_branch
FAILED …::test_folder_viewer_gets_only_the_lists_open_to_viewers
FAILED …::test_agent_run_in_a_folder_only_report_saves_rows_through_the_list_tool
3 failed, 3 passed
```

The three that pass on both versions are the guards: lists outside the
folder (another folder, unfiled) and a user whose folder share was revoked
must get nothing.

## The fix

One helper, `report_list_scope_ids` in
`backend/app/services/agent_lists/access.py`, gives a report's list scope:
the attached agents, plus the agents in every folder branch of the report
(primary and additional folders, subfolders included) that the user can see.
It skips curator-only training folders, and folders that were deleted or are
no longer visible. The registry and the gateway both call it, so a tool that
is offered is always accepted. Per-agent access is unchanged:
`viewable_agent_ids` and `can_submit_to_list` (MANAGE, or VIEW when the list
allows viewer submissions) still run after it.

The helper reads additional folders with a query, not through the
relationship, because the gateway runs on its own session where the report
object is detached.

After the fix:

```
6 passed in 25.71s
```

Regression sweep (lists, sub-agent submit, delete rows, list files, submit
guards, replay, plus this file):

```
uv run pytest tests/e2e/rbac/test_agent_lists.py tests/e2e/rbac/test_sub_agent_list_submit.py \
  tests/e2e/rbac/test_delete_list_rows_tool.py tests/e2e/rbac/test_list_files_persist.py \
  tests/unit/test_agent_list_submit_guards.py tests/unit/test_agent_list_replay.py \
  tests/e2e/rbac/test_agent_list_folder_scope.py -q --db=sqlite -n 4
150 passed
```

## What this proves / regression notes

- A folder-only report is offered `submit_<list>` for the lists in its
  branch, and the row lands with the report as provenance, through the real
  agent loop.
- Scope does not widen: other folders, unfiled agents and users without
  folder access get nothing, and viewers only get lists that opt in.
- Not changed: Auto reports (no agents and no folder) still get no list
  tools. Their working set is every agent the user can access, which could
  register a very large number of tools. Whether they should get them is a
  product decision.
- Only the SQLite leg was run here. There is no Docker in this sandbox, so
  the Postgres leg was not run.
