# Feedback Loop — "Waiting for your approval to run tool…" with no buttons

Reported from production (mobile Safari): a run paused on an MCP tool that needs
approval. The chat showed "Waiting for your approval to run tool…", the prompt
box showed Stop, and there was no Allow / Deny to click. Refreshing did not
help. The run stays paused until the approval times out (240 s), then goes on
without the tool. Claim validated here: the client can miss the one approval
card event, and nothing afterwards brings the card back.

## Root cause (validated)

- The card is sent **once**, as a `tool.confirmation` event
  (`backend/app/ai/tools/implementations/execute_mcp.py`, the ask flow;
  same shape in `backend/app/ai/tools/confirmation.py::stream_user_confirmation`
  for builtin tools).
- While it waits, the run sends a `tool.progress` keepalive every 15 s with
  `stage: "awaiting_approval"`, and before this fix the keepalive carried **no card**.
- The report page records that stage on the tool row (`frontend/pages/reports/[id]/index.vue`,
  `case 'tool.progress'`). When it cannot match the event to a block it falls
  back to the last block and builds a bare placeholder (no arguments, no card).
- `MCPTool.vue`'s header said "Waiting for your approval to run {name}…" from
  the stage alone, while the card needs `confirmation.confirmation_id`. Hence
  "run **tool**…" (no tool name), no "· connection" suffix, and no buttons:
  exactly the reported screenshot.
- A reload re-attaches to the live stream, which again only carries keepalives.

Validated: dropping the one `tool.confirmation` event reproduces the screenshot
on the old code (Loop B "before"). Not validated: which of reconnect / reload /
misrouting dropped it in the production report. That report was not visible to
the account that was checked.

## Loop A — deterministic (no browser, no LLM)

```bash
cd backend
TESTING=true BOW_DATABASE_URL=sqlite:///db/app.db uv run pytest -q \
  tests/unit/test_tool_confirmation_service.py tests/e2e/test_permission_modes.py -k keepalive
```

- `test_every_approval_keepalive_carries_the_card`: the real `execute_mcp`
  against a real MCP server (`delete_branch`, which starts on 'ask').
- `test_builtin_tool_keepalives_carry_the_card`: `stream_user_confirmation`.

Before the fix: `2 failed` (`assert all(k.get("confirmation") == cards[0] ...)`).
After the fix: `2 passed`.

## Loop B — live UI (stub LLM, real MCP server, real stack)

```bash
tools/agent/boot_stack.sh --dev && (cd backend && uv run python ../tools/agent/seed_org.py)
cd backend
uv run python tests/mocks/content_mcp_http_server.py --port 3334 &
STUB_PORT=9311 STUB_MCP_TOOL=delete_branch STUB_MCP_ARGS='{"branch":"feature-x"}' \
  uv run python ../tools/agent/stub_llm_mcp_call.py &
uv run python ../tools/agent/setup_stub_llm.py --stub-url http://127.0.0.1:9311/v1
REPORT_ID=$(uv run python ../tools/agent/approval_card_setup.py)
cd ../frontend && REPORT_ID=$REPORT_ID OUT=/tmp/approval-card node ../tools/agent/approval_card_ui.mjs
```

`approval_card_ui.mjs` wraps the page's `fetch` so every `tool.confirmation`
SSE event is dropped (`DROP_CONFIRMATION=0` turns that off, as a control), at
a 390×844 phone viewport.

| Leg | Header while paused | Card | After "Allow once" |
|---|---|---|---|
| before (event dropped) | "Waiting for your approval to run delete_branch…" (no connection) | never, 30 s | run still paused |
| after (event dropped) | "Calling delete_branch…" then "Waiting … · mcp-4" | after 15.5 s (first keepalive) | run finished, "MCP RESULT" |
| after, control (nothing dropped) | "Waiting … · mcp-5" | after 1.1 s | run finished |

Each leg used a new report, because the stub answers from the tool result
once one is in the history. Restarting a dev backend: `tools/agent/restart_backend.sh`
generates a new in-memory encryption key unless `BOW_ENCRYPTION_KEY` is set,
which breaks the stub provider's stored credentials (`InvalidToken`). Pin the
key, or register the stub again after each restart.

## The fix

- Backend: every `awaiting_approval` keepalive carries `confirmation`, the
  same payload as the `tool.confirmation` event (`execute_mcp.py`, `confirmation.py`).
- Frontend `index.vue` (`tool.progress`): restore `tool_execution.confirmation`
  from the keepalive unless the tool already finished or this tab already
  answered that confirmation id.
- `MCPTool.vue`: the header only asks for approval while the card is on
  screen (`showApprovalCard`); otherwise it reads "Calling {tool}…". The tool
  name falls back to the card's `tool_name`.

## Regression notes

Approval-related suites pass with the fix (192 passed): `test_tool_confirmation_service`,
`test_policy_review_fixes`, `test_permission_modes`, `test_rbac_tool_policies`,
`test_delete_list_rows_tool`, `test_list_schema_tools`,
`test_tool_confirmation_authority`, `test_create_demo_dataset_tool`.
Evidence: `media/pr/bold-mendel-4zbfay/`.
