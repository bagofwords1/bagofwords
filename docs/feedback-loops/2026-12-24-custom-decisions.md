# Custom decisions on harnesses (2026-12-24)

## What was built

An organization, and each harness, can define its own yes/no checks on an
agent run. A check has a question, when it is asked (once a turn or every
step), what it reads (the prompt always; optionally the latest result and the
instructions in play) and what a yes does: tell the agent, block the run, or
only record it. The organization's checks apply to every conversation; a
harness adds its own and may turn off or change the organization's unless the
organization locked them.

## The loop

1. Boot the stack and seed it (admin, Chinook agents, a chat model, a decision
   model): `tools/agent/boot_stack.sh`, `seed_org.py --demo`,
   `setup_haiku_llm.py`, `prehook_decisions_setup.py`.
2. `cd backend && uv run python ../tools/agent/harness_custom_decisions_live.py`
   creates decisions through the API, runs real conversations and reads back
   what each run recorded. It deletes what it made.
3. UI: Admin > Harnesses > Organization default, and any harness.

## Results

Live, Claude Haiku 5.5 as the chat model and Jev 1.14 as the decision model,
18 checks, all pass:

| Case | Result |
|---|---|
| Block, off-topic request | p(yes)=0.98, 0 planner calls, the answer is the message that was set |
| Block, on-topic request | p(yes)=0.06, runs as usual |
| Decision call latency | 105 ms (one call, asked alongside the built-in decisions) |
| Harness turns the decision off | not asked in that harness, request runs |
| Organization locks it afterwards | the harness's change stops counting, request blocked again |
| Tell the agent, matching request | p(yes)=0.99, the note's marker appears in the answer |
| Tell the agent, other request | p(yes)=0.03, no note |
| Every step, reads the latest result | no before the first step (0.37 to 0.39), yes (0.99 to 1.0) once the rows are in |
| Record only | answered, run unaffected |

Tests: 29 unit (`tests/unit/test_custom_decisions.py`), 32 API
(`tests/e2e/rbac/test_rbac_harness_decisions.py`); with the existing harness
and decision suites, 419 pass on SQLite.

Browser, as admin: add, edit and delete on the organization default; a
harness's own list plus the organization's with the per-harness change menu;
a blocked conversation shows the check and its answer under the run's steps.
No page errors.

## Found and fixed on the way

The first step's checks were asked twice (once before the loop, once at loop
index 0). The live script now asserts one record per turn.

## Not covered

- "Reads instructions" is unit-tested (what is rendered and how it is
  capped) but has no live case of its own.
- A run with no decision model asks no custom decisions; there is no
  fallback to a regular model yet.
- Sub-agents do not ask them (the parent's request was already checked).
- PostgreSQL was not run locally; CI runs it.
