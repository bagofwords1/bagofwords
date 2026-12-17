# Evals: tests list is the main view, and a run links back to its test case

**Route:** `/agents/{id}/evals` (the evals panel in `KnowledgeExplorer`)

## Ask
1. The test list should be the main view of an agent's evals.
2. A test run should link to the test case that produced each result.

## Change
- `frontend/components/AgentEvalsPanel.vue`
  - The **Tests** tab comes first and is the default (it used to open on **Test Runs**). A run passed in from outside (`initialRunId`, e.g. "run suite" in the tree) still opens straight into that run.
  - New `openCaseFromRun(caseId)` closes the run, switches to Tests, clears the search, goes to the page that holds the case, highlights and scrolls to its row, and opens the case editor when the viewer may edit it (`canEditCase`). If the case is not in the list (deleted, or outside a suite filter), it shows a toast.
- `frontend/components/EvalRunDetail.vue`: each expanded case result gets an **Open test case** link next to **Open report**. It shows only when the run detail is embedded in the panel, so the standalone `/evals/runs/{id}` page is unchanged. The link emits `open-case`.
- `locales/{en,es,he}.json`: `evals.run.openTestCase`, `evals.tests.caseNotFound`.

## Loop
Stack: `tools/agent/boot_stack.sh --dev`, `seed_org.py --demo`, `setup_haiku_llm.py`.
Seed: one suite on the Music Store agent with 25 cases (20 per page, newest first), plus one run on the newest case (page 1) and one on the oldest (page 2), through `POST /api/tests/runs`.
Driver: `evals-tests-main-run-to-case/evals_loop.mjs` (Playwright).

| Check | Before | After |
|---|---|---|
| Landing table on `/agents/{id}/evals` | Runs table (`TITLE, STARTED, TRIGGER…`) | Tests table (`PROMPT, RULES, SUITE, OPTIONS`) |
| Tab order | Test Runs, Tests | Tests, Test Runs |
| Run result → test case (page 1 case) | no link | editor opens on that case |
| Run result → test case (page 2 case) | no link | `Page 2`, 1 highlighted row = "Sample question #1…", editor "Edit Test Case" with that prompt |

HTTP layer: every `/api/tests/*` call in the flows returned 200. The case lookup reuses the panel's loaded list, so the link makes no extra request.

Note: the sandbox's Anthropic key had no credit, so the seeded evals failed ("credit balance exhausted"). That only affects the pass/fail result, not this navigation.

## Evidence
- `shots/before-landing-runs-default.png`
- `shots/after-run-open-test-case-link.png`
- `shots/after-case-editor-opened.png`
- `shots/after-case-highlighted-page2.png`
