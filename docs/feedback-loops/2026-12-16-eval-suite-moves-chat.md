# Moving evals between suites from chat

## Problem
In a training chat, "move these evals to suite X" failed. Reproduced on `main`
with a real model (Baseten `zai-org/GLM-5.2`); the agent answered:

> No suite named "Genre questions before" exists … I don't have a way to look up
> suite IDs … I can't create a new suite from here.

Causes:
1. No tool listed suites. The agent only learned a suite id from a `search_evals`
   hit on a case already inside it, so an empty or new suite was invisible.
2. Moves took a suite id only, one case per call, and no suite could be created.
3. `edit_eval` wrote `case.suite_id` itself, so chat could file a case into a
   project folder's suite, which `PATCH /api/tests/cases/{id}` refuses (409).

## Change
- `list_eval_suites` (training): suites with id, name, home agent and the count
  of cases the caller may see; empty suites included; folder suites excluded.
- `move_evals` (training): 1–50 cases → a suite by id or name
  (case-insensitive, exact; ambiguous names return the candidates);
  `create_if_missing` creates the suite under the REST create rule. Refusals are
  reported per case; the other cases still move.
- `edit_eval`: its suite move now goes through the same service, before any
  other field changes, so a refused move changes nothing.
- One rule set: `app/services/eval_suite_moves.py` → `TestCaseService.update_case`
  (what the route runs) + `app.core.eval_scope.can_edit_case`.

## Loop
`tools/agent/boot_stack.sh --dev`, `setup_custom_llm.py` (Baseten, through the
proxy), the Music Store agent with 25 cases in "Music Store checks".
Driver: `eval-suite-moves-chat/chat_loop.py <label>`. It creates an EMPTY
destination suite, sends two training-mode prompts, and then reads the cases'
suites back through the HTTP API rather than trusting the chat's reply.

| | main (`before.json`) | this branch (`after.json`) |
|---|---|---|
| "Move #1–#5 into 'Genre questions'" (empty suite) | 0 moved; "No suite named … exists" | 5/5 moved (`list_eval_suites` → one `move_evals` call) |
| "Create 'Artist checks' and move the artist eval" | not moved; "I can't create a new suite" | suite created, homed on Music Store; case moved |
| Tool calls | 9× `search_evals` | `search_evals`, `list_eval_suites`, 2× `move_evals` |

Screenshots: `eval-suite-moves-chat/before-chat.png` and `after-chat.png`
(the new card, "Moved 5 evals", and the "New suite" badge).

## Tests
`backend/tests/e2e/rbac/test_eval_suite_moves.py`: 8 tests, all passing. The
folder-suite regression test fails on the old `edit_eval` (`success: True`
where the API returns 409).
