# Feedback loop — shared scheduled tasks: "Updated" badge and "Duplicate as mine"

Two additions to shared scheduled tasks (PR #2019):

1. **Updated badge.** When the admin changes what a shared task runs (title,
   prompt, schedule or agents), each person who has it sees an amber
   "Updated … · prompt" badge on their *Shared with me* card. It clears when they
   click it or open the task.
2. **Duplicate as mine.** From a shared card, a person gets an ordinary task of
   their own. It starts **off**, uses only the agents they can access, keeps
   their personal time, and is not changed by later edits to the shared task.
   "Turn off the shared one" is ticked by default so the task doesn't run twice.

## What changed

| Piece | File |
|---|---|
| `revised_at`, `revised_fields` on the definition; `template_seen_at` on each copy | `backend/alembic/versions/sharedtask01_shared_scheduled_tasks.py`, `app/models/shared_scheduled_task.py`, `app/models/scheduled_prompt.py` |
| Change detection (`_runs_as` before/after), `updated` flag, `seen`, `duplicate()` | `backend/app/services/shared_scheduled_task_service.py` |
| `POST /shared-scheduled-tasks/{id}/duplicate` (audited) | `backend/app/routes/shared_scheduled_task.py` |
| Badge, duplicate button and dialog | `frontend/components/automations/ScheduledTab.vue` |
| Opening a copy marks it seen | `frontend/components/ScheduledPromptModal.vue` |
| 14 `sharedTasks.*` strings, all 10 locales | `locales/*.json` |

Model and reasoning effort are dropped from the duplicate unless the caller
published the task: a person gets the org default, as their shared copy does.

## Loop A — contract tests

```bash
cd backend
TESTING=true ENVIRONMENT=production uv run pytest tests/e2e/test_shared_scheduled_tasks.py -m e2e --db=sqlite -q
```

The new tests: `test_updated_badge_until_the_person_looks`,
`test_duplicate_as_mine_is_an_ordinary_task_of_my_own`,
`test_duplicate_can_keep_the_shared_one_and_needs_access`. Result: 37 passed.

## Loop B — real UI

Stack: `tools/agent/boot_stack.sh --dev` with `BOW_ENCRYPTION_KEY` pinned, and
an org seeded with an admin and one member (`tools/agent/seed_org.py`). Then,
from a folder holding `seed.json`:

```bash
BOW_LOOP_DIR=$PWD node /path/to/repo/docs/feedback-loops/2026-12-03-shared-task-badge-duplicate.drive.js
```

The script works through the API, then the browser as the member:

1. The admin publishes "Weekday sales summary" (Mon–Fri 08:00) to the member.
2. The member turns it on at 07:30.
3. The admin edits the prompt.
4. In the browser, the member sees the badge, clicks it and it clears.
5. The member duplicates the task and lands in the new task's window.

### Observed

| Layer | Check | Result |
|---|---|---|
| UI | Badge text | `Updated just now · prompt` |
| UI | Badge after click | gone (`PUT …/enrollment {seen:true}` → 200) |
| UI | Duplicate dialog default name | `Weekday sales summary (my copy)`, "Turn off the shared one" ticked |
| UI | After confirm | toast "Duplicated. It's off until you turn it on"; the window opens on the new task, Active off |
| DB | `shared_scheduled_tasks.revised_fields` | `["prompt"]` |
| DB | duplicate row in `scheduled_prompts` | inactive, cron `30 7 * * 1-5` (personal time kept), no `template_id`, `spawn_new_report=1`, results to the member, report owned by the member |
| DB | member's shared copy | `is_active=0` |
| HTTP | `/api/` responses during the run | no 5xx; no page errors |
| UI (he) | badge and dialog in Hebrew | `dir=rtl`, laid out right to left (shots 5–6) |

Screenshots: `docs/feedback-loops/assets/shared-task-badge-duplicate/`.
