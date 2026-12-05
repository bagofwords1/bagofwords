# Broadcasts — plan

Status: design agreed in brainstorm, not built.
Mock: "Broadcasts — report page mock" design canvas (report page + /automations tab).

## 1. What and why

Data teams want to send one message to a group, where each person can get
**their own data**: "Every Monday, send each sales rep their quota status vs
the team, with their open deals attached." Or the simple case: "Send the
weekly KPI summary to Leadership."

Today: report bursting (fixed documents, no reasoning, no replies) or
AI SDR tools (personal text, not grounded in governed data). We do both,
inside the normal agent flow, with review before anything is sent.

Scale: dozens to a few hundred recipients per run (v1 cap 500, org setting).

## 2. Principles

1. **The agent reasons; the broadcast delivers.** The normal agent
   (`agent_v2`, prompt builder, `create_data`) does the analysis, over as many
   steps as it needs. The broadcast only uses its **final table**.
2. **Numbers come from data, never from the LLM.** The LLM writes text around
   a person's rows, and each person's call sees only their own rows.
3. **Nothing real is sent without approval.** First send always; later runs
   auto-send only if the org allows it and the run looks like the last one
   sent (see §7). Nothing is sent when there is no one to send to.
4. **AI is optional.** A plain template is a valid broadcast.
5. **Reuse what exists**: scheduled tasks, platform adapters, member
   attributes, `llm` usage/cache machinery, row-level security.

## 3. Product flow

1. **Ask in a report.** The agent analyzes normally and ends with a table:
   one row per recipient (key + numbers, optional `send` / `reason`), or
   shared data for the same-message case.
2. **"Broadcast this table."** The agent calls `create_broadcast`, or the user
   clicks it on any result card with an email/ID column. The **Broadcast**
   tab opens in the right panel.
3. **Set up:** audience, message (template + optional AI prompt), per-person
   file, channels, schedule.
4. **Samples:** 4 representative drafts stream in (top, median, bottom, edge
   case). Edit the prompt → **Remake samples**. Edit one draft by hand (it is
   then kept when samples are remade). **Send test to me.**
5. **Approve:** "Approve & send now" or "Approve for <next scheduled time>".
   A thin progress bar shows drafts being written (`x / N`), then messages
   sending (`x / N`, per channel), then "Sent N · 0 failed". Sending
   continues if the page is closed.
6. **Recurring:** a scheduled task fires the broadcast; same review rules.
7. **Replies:** the recipient clicks the BOW notification (opens
   `/reports/new` with a broadcast chip in the prompt box) or replies in
   Slack / email. The agent answers with what was sent as context, using only
   the recipient's data access. See §3b.
8. **Manage** in **/automations → Broadcasts**. Pending approvals also go to
   notifications.

Shown in the review list: Sample / Edited (kept) / Failed / Left out / **Skipped
(reason from the agent's `send = false`)** / Unreachable.

### 3a. Inline review card in the chat

`create_broadcast` renders an inline card in `/reports/[id]`, the same
pattern as `create_demo_dataset` (`components/tools/CreateDemoDatasetTool.vue`;
backend `stream_user_confirmation(kind=KIND_BUILTIN_TOOL, timeout_s=…)`):

- **Header:** name, "Broadcast" badge, schedule; "119 to send · 9 skipped ·
  channels · attachment".
- **Samples:** the 4 drafts as rows (name, subject, status); a row expands
  to the draft text and its file. Skipped count with an example reason.
- **Actions:** **Approve & send** · **Request changes** (a text box; the
  feedback goes back to the agent, which edits the broadcast and calls the
  tool again, like demo-data rejection) · **Open in panel** (the Broadcast
  tab for detailed edits: prompt, single drafts, recipients).
- **After approval:** the tool returns right away ("approved, run started")
  so the agent's turn ends; the card follows the run's events and shows a
  2 px progress bar: writing `x / N` → sending `x / N` → "Sent N · 0 failed".
- **Timeout or no answer:** unlike demo data, the broadcast is kept as a
  draft; it can be approved later from the panel or /automations.
- The card and the panel show the same run state.

### 3b. Replies and follow-up questions

One mechanism for every channel: **a delivery attached to a report.**

**In the app (v1 default channel for BOW users)**
- Every BOW-user recipient gets a `Notification` (source `broadcast`, title =
  subject, body = first line, link `/broadcasts/deliveries/{id}/open`),
  in addition to Slack/email (org/broadcast setting, on by default).
- The link opens **`/reports/new?broadcast=<delivery_id>`**. PromptBoxV2
  shows a **broadcast chip** in its inline chip area (where file chips go):
  icon, broadcast name + run date, subject. Click/hover expands a small
  preview (message text, file name, "Open full message"). Removable like a
  file chip. Composer focused, with 2–3 suggested questions.
- **Nothing is created until the user sends.** The first prompt creates the
  report with the delivery attached (like a file association). Reading the
  preview alone creates nothing.
- Agents: preselect the source report's agents if the recipient can access
  them; otherwise their default.
- If the delivery is already attached to a report of theirs, the chip adds
  "You asked about this before → open conversation".

**Slack / email replies**
- At send, each delivery stores the channel's message id (Slack `ts`, email
  `Message-ID`); email goes out with **Reply-To = the org's BOW inbound
  address**.
- In `services/external_platform_manager.py`, before the existing report
  lookups (`_find_report_by_thread_ts`, recent-report reuse), match the reply
  to a delivery (Slack `thread_ts` = delivery `ts`; email `In-Reply-To` =
  delivery `Message-ID`). On a match, create a report for the recipient with
  the delivery attached and save the completion with `external_thread_ts`,
  so later replies continue there through the existing lookup.
- Today, without this, a Slack reply starts a new report with no context and
  Teams/email reuse the user's latest platform report (possibly unrelated).
- Teams / Google Chat / WhatsApp (with those channels): match the user's
  latest delivery on that channel if newer than their latest platform report.

**Agent context**
- New context section (`ai/context/sections/broadcast_section.py`) for a
  report with an attached delivery: message as sent (incl. hand edits), the
  person's recipient row and detail rows, broadcast name and run date, source
  table names. Data sent to them is theirs; new queries run with the
  recipient's own access. Without access to the source agents, the agent
  answers from what was sent and says it can't look further.
- Unverified sender or non-BOW recipient: the reply is forwarded to the
  broadcast owner as a notification.
- App users (no workspace access): the notification opens a read-only view of
  the message (no chat in v1).

## 4. Inputs

```python
create_broadcast(
  audience   = group("Sales")                 # OR
  recipients = step_A, key = "rep_email",     # one row per person
  shared     = [step_K],                      # same for everyone (optional)
  details    = [{step: step_B, key: "owner_email", as: "file"},
                {step: step_C, key: "owner_email", as: "inline", limit: 5}],
  message    = {subject, template, ai_prompt?},
  channels   = ["slack", "email"],
)
```

| Input | Shape | Use |
|---|---|---|
| **Audience** | Groups/users picked directly | Same-message broadcasts |
| **Recipients** | One step, **one row per person**, unique key column, optional `send` / `reason` / `angle` | Personal broadcasts: who and their numbers |
| **Shared** | 0..n steps, same for everyone (KPI table, chart) | Same-message content, or a shared section in personal ones |
| **Details** | 0..n steps, **many rows per person**, same key | Per-person file (xlsx/csv), small inline table, extra facts |

Rules:
- **Several queries:** one value per person → the agent joins it into the
  recipients table (team benchmarks via window functions). A list per person
  → a details step. No other input types.
- **Filter first:** each message and file only ever gets that person's
  recipient row and detail rows. Full detail steps never reach the LLM or a
  file.
- **Same snapshot:** on each run, all bound steps rerun together from saved
  code (with their dependencies).
- **Validated when binding:** unique key, key present in every details step,
  caps (1,000 rows per file, 10 inline, 10 MB per recipient), key matches at
  least one user.

## 5. Mapping rows to users

First match wins; the preview shows which rule matched each row.
1. **Member attribute** `membership.attr:<key>` (e.g. `salesforce_owner_id`),
   admin-set or IdP-synced; members can't set their own
   (`services/member_attributes.py`), like per-user filters in report bursting.
2. **Email**, case-insensitive, among org members.
3. **External email** if allowed and on an approved domain; else unreachable.

Channel: verified `ExternalUserMapping` (Slack/Teams/Google Chat) in the
broadcast's preference order, falling back to email. App users (role
`app_user`) can be recipients.

**Running as each recipient** (v2, like row-level security in report bursting):
if the recipients step uses `viewer.*` parameters
(`ai/code_execution/query_params.py`) or the source has RLS policies
(`data_sources/fast/rls.py` `Identity`), run it once per recipient as that
person. Team benchmarks then come from an aggregate-only step run as the
author.

## 6. Message generation and checks

- Template = fixed text with merge fields + optional AI slot(s). Modes:
  template only / template + AI (default) / fully AI (org setting).
- **Personal:** one small LLM call **per row, never batched** (prevents one
  person's numbers leaking into another's message; enables streaming).
  Structured output `{subject, body, short_body}`.
  **Same-message:** one call (or none) for everyone.
- Reuse from `llm` column functions
  ([bagofwords1/bagofwords#1950](https://github.com/bagofwords1/bagofwords/pull/1950)):
  model access, usage records, cache on (org, model, prompt, row values).
  Samples are the first rows of the run, so they're not paid twice.
- If the recipients step already has `subject` / `body`, use them; only check.
- **Checks (code, not LLM):** the message is not empty, its file was made,
  and a channel reaches the person. A message that fails any of these is
  **failed**, not sent, and blocks approval until it is written again or the
  person is left out. There is no "flagged" state: a per-message check that
  numbers come from the data was tried and dropped, because it flagged correct
  arithmetic (a percentage, a difference) far more often than real mistakes.
- A reviewer can **leave out** one person from a run and put them back.

## 7. Scheduling and runs

- No scheduler of its own. A **scheduled task** (`ScheduledPrompt`) gets a
  target: `prompt` (today) or `broadcast` (new).
- Two run modes:
  - **Rerun saved code** (default): the task runs the broadcast directly —
    rerun bound steps → drafts → checks → send or wait for approval. No
    agent, cheap, predictable.
  - **Rerun the agent:** a normal scheduled prompt; the agent redoes the
    analysis and calls `run_broadcast(id, step_id=new)`. Always needs
    approval.
- The scheduled task decides **when**; the broadcast decides **who, what,
  and whether it may send**. Same guardrails whatever started the run.

## 8. Where it lives and scope

- **Created and edited in the report** (chat + Broadcast tab).
  **Managed in /automations → Broadcasts** (third tab next to Scheduled and
  Triggers; visible with `create_broadcasts` / `manage_broadcasts`): list,
  last run, next run, history, pause, link to the report.
- **Owned by the report and its owner**, like scheduled tasks. Not by an
  agent (a table can combine several agents; it's a person's message).
- Agents still matter: data access rules, optional per-agent policy ("can't
  be broadcast", "must run as each recipient"), reply conversations use the
  report's agents, and the Slack/Teams bot of that agent sends the DM if one
  is configured (`external_platform_agent`).

## 8a. Collaborators and ownership

Mirrors collaborative dashboards (`services/dashboard_collab.py`,
`ArtifactShare` with role `edit`, `transfer()`).

- **Editors** (users or groups, `broadcast_share` role `edit`): change the
  message, audience, details, channels and schedule; remake samples; send
  tests to themselves. **Approving a real send** also needs
  `send_broadcasts`. Viewers (role `view`) see setup, runs and deliveries.
- **Changing the source table** (rebinding to another step) is done from a
  report the editor can open; it counts as an edit like any other.
- **Any edit to what is sent** (message, audience, inputs, channels) creates
  a new definition version and **clears approval**: the next run needs
  approval again, even with auto-send on. Schedule-only edits don't.
- **Transfer ownership** only to an existing editor; the previous owner stays
  an editor. Because the input steps run with the **owner's** data access,
  a transfer clears approval and the next run is reviewed by the new owner.
  Audited (`broadcast.ownership_transferred`).
- **Owner leaves the org or loses `create_broadcasts`:** the broadcast
  pauses; someone with `manage_broadcasts` transfers or deletes it.

## 8b. Scheduled run waiting for approval

A scheduled task never blocks and never sends unapproved content.

1. The task fires → new run: rerun steps → write drafts → checks.
2. **No one to send to** (the data has no rows, the audience is empty, or no
   one can be reached): the run is not sent and the owner is told why. A
   broadcast that uses no data still sends; what blocks is having no
   recipients.
3. If it may auto-send (auto-send on, definition approved) **and the run looks
   like the last one sent**, send. "Looks like" means: recipients within ±10%,
   no column missing, people not reached up no more than 10 points, no empty
   shared data, every detail table matched someone, every message written.
   Anything else waits for review, and the notice says what changed.
4. Otherwise the run becomes **Waiting for approval**: notify the owner and
   editors with `send_broadcasts` (in-app notification, plus Slack/email DM
   to the owner), with a link to the review panel.
5. **Approving late** sends right away. If the data is older than a set age
   (default 6 h), the panel offers **Refresh and send** (rerun steps,
   re-check, send).
6. **Expiry:** a pending run expires at the next scheduled run or after 48 h
   (org setting), whichever comes first. Stale data is never sent. The next
   run starts fresh; no stacking of pending runs.
7. **Three expired runs in a row** pause the broadcast and notify the
   owner, so nothing keeps running unattended.

Run statuses add `waiting_approval`, `expired`, `partially_sent`.

## 9. Permissions and org guardrails

| Permission (new "Broadcasts" category) | Allows |
|---|---|
| `create_broadcasts` | Create/edit own broadcasts, samples, test to self |
| `send_broadcasts` | Approve real sends, turn on auto-send |
| `manage_broadcasts` | See/pause/edit all; second approver |

All off by default (admin adds to roles).

Org settings (Settings → Broadcasts): enable (on), max recipients per
broadcast / per day (200 / 2,000), second approver above N (100), allowed
channels, external recipients + domains (off), auto-send (off), AI modes and
model, monthly LLM budget, attachments (on, 10 MB), send window, replies to
agent, retention (180 days), same-message check that recipients can access
the source agents (warn / block).

Always on: first-send approval, no send without recipients, unsubscribe link
on external email. Full audit to `ee/audit`.

## 10. Backend

| Piece | Notes |
|---|---|
| `broadcast` | report_id, owner_id, name, audience (group_ids) **or** recipients step + key, shared step ids, details specs, message (json), channels, model_id, auto_send, status |
| `broadcast_run` | broadcast_id, definition version, trigger (manual / scheduled task id), status `sampled → waiting_approval → approved → writing x/N → sending x/N → sent / partially_sent / expired`, counts, approved_by/at, expires_at |
| `broadcast_share` | broadcast_id, user_id / group_id, role `edit` / `view` |
| `broadcast_delivery` | run_id, recipient key, user_id?, match rule, channel, facts (json), draft, final, edited lock, checks, file ids, status, external message id, sent_at, error. Audit record and reply anchor |
| Agent tools | `create_broadcast`, `edit_broadcast`, `run_broadcast` (never sends unapproved) |
| Run job | rerun steps → filter `send` → map users/channels → generate per row (row events over SSE) → files → checks → wait/approve → send |
| Delivery | existing `platform_adapters`: `send_dm`, `send_file_in_dm`, email `send_new_message`; rate limits, retries, fallback to email |
| Scheduling | `ScheduledPrompt` target field; APScheduler job unchanged |
| Replies | `broadcast_delivery_report` (delivery_id, report_id) association; in-app notification → `/reports/new?broadcast=`; PromptBoxV2 broadcast chip; first prompt attaches the delivery; inbound Slack/email matched to a delivery before existing lookups; `broadcast_section` context |
| API | `/api/broadcasts` CRUD, `/{id}/sample`, `/{id}/test`, `/runs/{id}/approve`, `/runs/{id}/deliveries`, `PATCH /deliveries/{id}`, `/deliveries/{id}/regenerate`, SSE `/runs/{id}/events` |

## 11. Cost

Per recipient ≈ 1,000 input + 250 output tokens; checks are code. Prices from
`backend/app/models/llm_model.py`:

| Model | 128 recipients | 500 | 128 weekly, 1 year |
|---|---|---|---|
| Claude 4.5 Haiku ($1 / $5 per M) | ~$0.29 | ~$1.15 | ~$15 |
| Claude Haiku 5.5 ($0.10 / $0.50) | ~$0.03 | ~$0.12 | ~$1.50 |

Same-message broadcasts: one call. Unchanged rows hit the cache. The agent
analysis before the broadcast usually costs more than the messages.

## 12. Phases

| Phase | Scope |
|---|---|
| **v1** | Entity + 3 tools, inline review card, recipients/shared/details inputs, attribute + email mapping, template + AI slot, samples, edit/remake, test send, approve, background generation + send progress, checks, **in-app + email + Slack**, per-person xlsx, **replies (in-app chip, Slack thread, email)**, scheduled task target, /automations tab, collaborators + transfer, permissions, org settings |
| **v2** | Teams + Google Chat (send + replies), run as each recipient (RLS), rerun-the-agent mode |
| **v3** | WhatsApp (approved templates), dashboard PDF per person |

## 13. Open questions

1. Seats: can app users (no workspace access) chat about a broadcast?
2. Default model: org small default vs a per-broadcast choice.
3. Do repeated weekly hand edits suggest a prompt change?
4. Unsubscribe/opt-out for internal recipients too?
5. Does a step's saved code rerun alone, or must the chain rerun?
