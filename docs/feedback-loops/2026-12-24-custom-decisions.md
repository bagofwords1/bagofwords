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
37 checks, all pass:

| Case | Result |
|---|---|
| Block, off-topic request | p(yes)=0.98, 0 planner calls, the answer is the message that was set |
| Block, on-topic request | p(yes)=0.07, runs as usual |
| Decision call latency | 70 ms (asked alongside the built-in decisions) |
| Harness turns the decision off | not asked in that harness, request runs |
| Organization locks it afterwards | the harness's change stops counting, request blocked again |
| Tell the agent, matching request | p(yes)=0.99, the note's marker appears in the answer |
| Every step, reads the latest result | no before the first step (0.39), yes (1.0) once the rows are in |
| What the conversation is served | no probability, no model name, no rule that did not match or was not marked to show; the admin's trace has all of it |
| Use model | p(yes) high on a forecast request, the turn ran on Claude Sonnet 5.5; another request stayed on Haiku |
| Add agent | the named agent joined the focus only for the matching request |
| Start fresh | a change of subject answered yes (0.90); 4 earlier results dropped |
| Answered by a chat model | Haiku answered in 721 ms; off-topic blocked (0.97), on-topic not (0.03) |
| Harness whose decision model cannot be used | the run's own model answered and the rule still blocked |
| Reads instructions | yes with them (0.99), no without (0.24) |

Tests: 53 unit (`tests/unit/test_custom_decisions.py`), 13 unit
(`tests/unit/test_decision_visibility.py`), 39 API
(`tests/e2e/rbac/test_rbac_harness_decisions.py`).

Browser, as admin: add, edit and delete on the organization default and on a
harness; the form's model and agent pickers, "Answered by" and "Show in the
conversation" (default follows the action); the harness's "Decision model"
setting; the prompt-box modal's Decisions tab, adding a decision there; a
conversation that shows a matched check with no score, and a blocked one
that shows only its message. No page errors.

## Found and fixed on the way

- The first step's checks were asked twice (once before the loop, once at
  loop index 0). The live script asserts one record per turn.
- "Start fresh" reused the built-in cleaning's candidates, which leave small
  results alone, so it dropped nothing. It now drops every earlier result.
- The first add-agent live case passed because the built-in pick had already
  focused the agent. It now names an agent the request would not bring in.

## Not covered

- Sub-agents do not ask custom decisions (the parent's request was checked).
- Only the run's own harness adds decisions; harnesses attached to the
  conversation's other agents do not contribute theirs.
- A chat model's probabilities are rougher than a decision model's; the
  sensitivity levels were tuned on the decision model.
- The trace's full detail goes to `manage_settings` or `manage_harnesses`;
  other people with trace access see the public version.
- PostgreSQL was not run locally; CI runs it.
