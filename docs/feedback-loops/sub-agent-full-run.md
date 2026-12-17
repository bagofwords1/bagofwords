# Feedback Loop — "show the full trace / steps / turns of a sub-agent run, not just the summary"

In a report, a sub-agent appeared only as its delegate card: while running, its
last 6 tool calls; once finished, only its record (summary, findings, ruled
out, caveats). The child's reasoning, assistant text and tool calls with
arguments and results were stored but unreachable: no route returned them to
a report viewer. In the console trace modal the children were listed as
unlabeled "Machine turn (sub_agent)" turns between the parent and the fan-in,
counted as conversation turns, with no link to the delegate call that
launched them.

## Root cause (validated)

- `sub_agent_service.snapshot()` (`backend/app/services/sub_agent_service.py`)
  returns tool name, title, status and a 200-char summary per call: no
  reasoning, no assistant text, no arguments or results.
- The child's completions are hidden from the timeline by
  `visible_in_timeline()` (`backend/app/services/report_message_search.py:36`),
  so `GET /completions/{id}` is a 404 for them. Correct, but nothing else
  served them.
- `DelegateTool.vue` showed `calls.slice(-6)` only while live.
- `console_service.get_report_conversation` made every agent execution a turn
  and ignored `AgentExecution.parent_agent_execution_id` /
  `parent_tool_execution_id`, which already link a child to its parent.

## The change

**Backend**
- `GET /reports/{id}/sub-agents/{sub_agent_id}/transcript` (`routes/report.py`,
  `sub_agent_service.transcript`): the child's goal prompt and reply through
  the timeline's own serializer (`CompletionService._assemble_v2_page`), PII
  display redaction included. Authorized by the sub-agent row (report-scoped)
  plus the usual `view_reports` check; loaded only on demand.
- Console conversation: each turn carries `parent_agent_execution_id`,
  `parent_tool_execution_id`, a `sub_agent` brief (title, profile, wave and
  its number, goal, parent context, model, steps/budget, status, exit reason,
  outcome, confidence, record) and, for fan-in turns, `sub_agent_wave_id`.
  `total_turns` / `failed_turns` count top-level turns only; `sub_agent_runs`
  counts children. A scoped manager who sees a parent run sees its children.

**Frontend**
- `utils/toolComponentRegistry.ts`: the chat's tool-card registry, extracted
  from `pages/reports/[id]/index.vue` so the run view renders tools exactly as
  the chat does.
- `components/report/SubAgentRunPanel.vue`: a side-pane tab ("View full run"
  on the delegate card): goal + parent context, every assistant message,
  reasoning (collapsible) and tool card in order, parent/child messages, then
  the record. Wrapped in `ResponseLanguageScope`, so it reads in the run's
  language and direction like the chat. Refreshes every 3 s while the child
  runs. Console users get a bug button that opens the trace on the child.
- `components/report/SubAgentRecord.vue`: the record view, shared by the
  card, the panel and the trace.
- `DelegateTool.vue`: "Show all N calls" for finished runs, "View full run".
- `TraceModal.vue`: children nested under the parent turn as wave groups
  (title, outcome + confidence, steps/budget, duration); a child selected
  shows a breadcrumb (Turn N › delegate "title" › Sub-agent run) and a card
  with profile, model, steps, how it ended, goal, context and record; fan-in
  turns are labeled "Sub-agent results · wave N"; the delegate block renders
  as the delegate card, whose "View full run" selects the child; the header
  shows "N sub-agent runs".

## Loop A — deterministic (scripted LLM, no provider)

```bash
cd backend
TESTING=true BOW_DATABASE_URL=sqlite:///db/app.db \
  uv run pytest tests/e2e/test_sub_agent_trace.py -q --db=sqlite
```

`test_transcript_returns_full_child_run_and_trace_nests_children` (same
scripted LLM as `test_sub_agents.py`) asserts: every child's transcript is
`[user, system]` with blocks, a finished child shows `finish_subtask` and full
tool executions (arguments + results), a prose-only child shows its text;
another report's id and an unknown id are 404; an org member without access is
refused; the timeline still hides the children; the conversation trace nests
each child under the parent run and its delegate call, with the right wave,
counts children apart, and ties the fan-in turn to its wave.
Before the change the route does not exist (404) and the trace has no parent
fields. After: `1 passed`. Neighbouring suites (sub-agents, sub-agent messages,
check-ins, memory, console RBAC scope, code visibility…): `276 passed, 5 skipped`.

## Loop B — live (Claude Haiku 5.5)

```bash
tools/agent/boot_stack.sh --dev           # pin BOW_ENCRYPTION_KEY first, see note
cd backend && uv run python ../tools/agent/seed_org.py
ANTHROPIC_API_KEY=… HAIKU_MODEL_ID=claude-haiku-5-5 uv run python ../tools/agent/setup_haiku_llm.py
uv run python ../tools/agent/seed_rca_incident.py --install
uv run python ../tools/agent/sub_agent_trace_live.py
cd ../frontend && node ../tools/agent/capture_sub_agent_trace.mjs <report_id> ../media/pr/sub-agent-full-run/en
node ../tools/agent/capture_sub_agent_trace.mjs <report_id> ../media/pr/sub-agent-full-run/he he
```

Observed: one wave of 4 sub-agents; each transcript holds its full run (e.g.
`describe_tables, inspect_data (failed), create_data, finish_subtask` plus the
assistant text between them); trace `total_turns=2 sub_agent_runs=4 nested=4`;
`RESULT PASS`. Screenshots in `media/pr/sub-agent-full-run/{en,he}/`.

Note: without a pinned `BOW_ENCRYPTION_KEY` the backend generates a random key
per process, and a provider key stored before a restart can no longer be
decrypted ("Failed to decrypt credentials for provider 'anthropic'"). Export a
stable Fernet key before booting.

## Regression notes

- The live run caught two panel bugs the scripted loop could not: assistant
  text silently missing (`MarkdownRender` is not a global component; import it
  from `markstream-vue`), and Hebrew labels / RTL bullets around an English run
  (fixed with `ResponseLanguageScope`).
- `vue-tsc` reports many pre-existing `$t` typing errors in `TraceModal.vue`;
  none new from this change.
