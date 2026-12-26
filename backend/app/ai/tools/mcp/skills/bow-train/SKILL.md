---
name: bow-train
description: Improve how Bag of Words (BOW) answers - diagnose wrong or weak answers, teach BOW the organization's definitions with instructions and skills, and prove the change with evals. Use when the user wants to fix, train, document or test BOW's agents.
metadata:
  version: "1.1"
---

# Training BOW

BOW's agent answers from what the organization taught it: instructions (rules
it always follows), skills (playbooks it loads when they apply), table
descriptions and saved queries. Training means finding what is missing or wrong
there, fixing it, and proving the fix with evals. You need the right to manage
instructions on the agents involved; the tools refuse otherwise.

## 1. Diagnose

- `get_context` (on a report scoped to the agent) shows exactly what BOW knows:
  tables, columns, saved queries, instructions and skills.
- `list_instructions` / `read_instruction` read the existing rules in full.
  Search them before writing anything: duplicates and contradictions make BOW
  worse.
- Reproduce the problem: `run_completion` with the user's original question,
  then read the `answer` and `steps`. Admins can also query run history in the
  `bow.runs` and `bow.tool_calls` tables listed by `get_context`.
- `search_evals` shows what is already under test; `list_eval_suites` shows the
  groups the cases are filed in.

## 2. Fix: pick one of two ways

**Training run (default).** `run_completion` with `mode: "training"` and the
goal in `prompt` ("Revenue answers ignore refunds; document how net revenue is
computed and add an eval"). BOW's training agent explores the data, verifies
with real queries, searches existing instructions before writing, edits or
creates instructions, and can create and run evals. Its changes are collected
in a **draft build that a person must approve** in BOW; nothing goes live
until then. The result's `training` section lists the build and the drafted
instructions: show them to the user with the review link.

- Needs training mode turned on for the organization, and the right to manage
  instructions on every agent in the report. Start it on a new report (scoped
  to the agent) or on a report already in training mode.
- Use it for anything exploratory or touching several instructions.

**Direct edit.** `create_instruction` / `edit_instruction` / `delete_instruction`
for one precise change the user dictated. These are live immediately for
managers of that agent. Keep them small and say exactly what changed.

## 3. Writing good knowledge

- One topic per instruction; state the rule and the reason ("Net revenue =
  amount - refunds; finance reports net").
- Name the exact tables and columns, and the agent it applies to.
- Use a **skill** (`kind: "skill"`) for a multi-step playbook that only applies
  to some questions; its one-line `description` is what BOW reads to decide
  when to load it, so write it for that reader. Use a plain instruction for a
  rule that always applies.
- Correct contradictions instead of adding a competing rule.

## 4. Prove it with evals

- Turn the failing question into an eval with `create_eval`: `prompt.content`
  is the user's question verbatim (not "create an eval that..."), and
  `expectations` states what a correct answer must contain.
- `run_eval` runs cases. Pass the training run's `build_id` to test the draft
  before anyone approves it; omit it to test what is live. Compare the two.
- `get_eval_runs` / `get_eval_run` show results; `stop_eval_run` stops one.
- Report pass/fail counts and any failure reasons to the user. A fix is done
  when the eval passes on the draft and the user has approved the build.
