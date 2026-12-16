# Feedback loop — triggers: sharing and owner transfer

Two additions to triggers (webhooks with no report, `/webhooks/{token}`):

1. **Sharing.** A full admin shares a trigger with people, groups or the whole
   organization. Those people see it under *Triggers → Shared with me* and can
   turn it on for themselves. Each accepted event then runs once for the owner
   and once for each person who turned it on, as that person, with their own
   agents and their default model. People it is shared with never see the URL,
   token, secret or the last event. Their card shows an amber "Updated … ·
   prompt" badge after the owner changes what it runs, until they open it.
2. **Owner transfer.** The owner, or a full admin, can hand a trigger to
   someone else; full admins can also hand over a shared scheduled task.
   Nothing changes until the new owner accepts on the Automations page. On
   accept, whatever the new owner cannot use is dropped and listed back to
   them: agents, folders, the project and the model. The sender can ask for a
   new secret, and for URL-token triggers a new URL too. Earlier runs stay
   with the person they ran as.

## Decisions

| Question | Choice |
|---|---|
| Who can share | Full admins only (sharing makes events run for other people) |
| Classifier | The owner's AI filter decides once per event; everyone enrolled gets the same decision |
| Fan-out | Max 50 enrolled people per event (`trigger_share_fanout_cap` in org config); over the cap, the oldest enrollments win and the rest are counted in `last_event.shared_left_out` |
| Failure isolation | Each person's run has its own DB session; one failure is logged and rolled back for that person only |
| No usable agent | That person's run is skipped and they get a failure notification (`no_agent_access`) linking to *Shared with me* |
| Transfer acceptance | Always needed, including when an admin recovers the trigger of someone who left (it arrives off, as leaving switched it off) |
| Shared things | Can only go to a full admin, since the new owner must be able to keep sharing them |

## What changed

| Piece | File |
|---|---|
| `webhooks.visibility`, `revised_at`, `revised_fields`; `trigger_enrollments`; `automation_transfers` | `backend/alembic/versions/trigshare01_trigger_sharing_and_transfers.py`, `app/models/{webhook,trigger_enrollment,automation_transfer}.py` |
| Who it reaches, enrollment, badge, fan-out targets | `backend/app/services/trigger_sharing_service.py` |
| Request / accept / decline / cancel, dropping what the new owner can't use | `backend/app/services/automation_transfer_service.py` |
| Owner run + per-person runs on each delivery; run lists filtered by `Report.user_id` | `backend/app/services/webhook_service.py` |
| Routes (all mutations audited) | `backend/app/routes/trigger_sharing.py` |
| Shared-with-me chips/cards/view, sharing + transfer sections, incoming requests | `frontend/components/automations/{TriggersTab,TriggerOwnership,TransferOwnership,TransferRequests,AudiencePicker}.vue`, `pages/automations/index.vue`, `components/ScheduledPromptModal.vue` |
| Notification types `share_trigger`, `automation_transfer{,_accepted,_declined}` | `frontend/utils/notifications.ts`, `locales/*.json` |
| `sharedTriggers.*` and `transfers.*` strings | all 10 `locales/*.json` |

## Loop A — contract tests

```bash
cd backend
TESTING=true ENVIRONMENT=production uv run pytest tests/e2e/test_trigger_sharing_and_transfer.py -m e2e --db=sqlite -q
```

11 tests, each named after the behavior it pins, for example
`test_each_person_who_turned_it_on_gets_a_run_as_themselves`,
`test_people_it_is_shared_with_never_see_how_it_is_reached` and
`test_accept_drops_what_the_new_owner_cannot_use_and_can_issue_a_new_url`.
Together with `test_triggers.py`, `test_shared_scheduled_tasks.py` and the
notification catalog guard, 85 passed. The org-scope guard and inventory
passed too (26).

## Loop B — real UI

Stack: backend + `nuxt dev`, an admin and one member (`tools/agent/seed_org.py`),
and an agent only the admin can use. The org's default model was a local stub
LLM (`tools/agent/slow_stub_llm.py` + `setup_stub_llm.py`). The runs therefore
show that the right person ran with the right inputs. They say nothing about
what a real model would answer.

```bash
export BOW_LOOP_DIR=/path/with/seed.json
node docs/feedback-loops/2026-12-03-trigger-sharing-and-transfer.share.js     # share, turn on, real event
node docs/feedback-loops/2026-12-03-trigger-sharing-and-transfer.badge.js     # owner edits -> badge, own runs
node docs/feedback-loops/2026-12-03-trigger-sharing-and-transfer.transfer.js  # hand over, accept, new URL
LOC=he node docs/feedback-loops/2026-12-03-trigger-sharing-and-transfer.transfer.js
```

### Sharing

| | |
|---|---|
| ![](assets/trigger-sharing-transfer/1-admin-shares.png) | ![](assets/trigger-sharing-transfer/2-member-turned-on.png) |
| The admin picks "People and groups" in *Who else gets it* | The member sees it under *Shared with me* and turns it on |
| ![](assets/trigger-sharing-transfer/3-member-updated-badge.png) | ![](assets/trigger-sharing-transfer/4-member-own-runs.png) |
| After the admin edits the prompt: "Updated just now · prompt" | The shared view lists only the member's own runs; there is no URL or secret |

Checked below the UI:
- The member's page HTML does not contain the token.
- One `POST /webhooks/{token}` returned 200 `accepted`.
- `reports` then had two rows with this `webhook_id`, one owned by the admin and one by the member. Each had its own external event and a successful stub run.
- After the member opened it, `updated` was false and `run_count` 1.

### Transfer

| | |
|---|---|
| ![](assets/trigger-sharing-transfer/5-transfer-dialog.png) | ![](assets/trigger-sharing-transfer/6-transfer-request.png) |
| The admin hands a trigger using *Finance ledger* to the member and asks for a new secret | The request waits on the member's Automations page |
| ![](assets/trigger-sharing-transfer/7-accepted-now-mine.png) | ![](assets/trigger-sharing-transfer/9-he-accepted-now-mine.png) |
| Accepted: the agent they can't use was removed and the new secret is shown once (redacted here) | The same in Hebrew (RTL) |

![](assets/trigger-sharing-transfer/8-he-transfer-dialog.png)

Checked below the UI:
- Before accept, the member's `GET /triggers/{id}` returned 404.
- After accept:
  - The member owns the trigger and it has 0 agents.
  - The token changed and the admin's GET returns 404.
  - The old URL returns 404 and the new URL returns 200.
  - The next run is owned by the member.
- `automation_transfers` row: `accepted`, `rotate_secret=1`, `dropped={"agents": ["Finance ledger"]}`.
- Audit log: `trigger.created`, `automation.transfer_requested`, `automation.transfer_accepted`.
- Notifications: the member got `share_trigger` and `automation_transfer`; the admin got `automation_transfer_accepted`.
- No 5xx responses and no page errors in either person's API log.
