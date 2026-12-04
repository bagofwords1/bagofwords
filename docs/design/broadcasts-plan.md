# Broadcasts: personalized messages to many recipients — plan

Status: brainstorm → plan. Nothing here is built yet.

## 1. Problem

Data teams keep asking to send one message to a group where **each person gets
their own data**: "Once a week, send every sales rep their quota attainment and
how they compare to the team, with their open deals attached."

Today this needs NPrinting-style report bursting (fixed documents per
recipient) or an AI SDR tool (personal text, but not grounded in governed data).
Neither does both, and neither lets the recipient reply and ask a follow-up.

**Goal:** from one chat request, produce a reviewable draft per recipient
(numbers from SQL, text from a template and/or an LLM, a file per recipient),
send it over email / Slack / Teams / WhatsApp / Google Chat, on a schedule, and
route replies back to the agent with that recipient's context.

**Scale target:** dozens to a few hundred recipients per run (v1 cap: 500).

## 2. Principles

1. **Numbers come from SQL, never from the LLM.** The LLM only writes text
   around a per-recipient fact sheet, and every number in its output is
   checked against that fact sheet.
2. **The data decides who gets what.** One `create_data` result with one row
   per recipient and a key column (`rep_email`). A BOW group is an optional
   filter and sanity check, not the source of truth.
3. **Sample first, then fan out.** The chat turn only generates 3–5
   representative drafts. The full run is a background job.
4. **Everything is reviewable and editable before sending.** The first send
   always needs approval.
5. **AI is optional.** A template with no AI slots is a valid broadcast.

## 3. User flow

```
CHAT (seconds)                                    BACKGROUND JOB (minutes)
1. create_data: facts + contact column, SQL only
2. create_broadcast: audience key, channels,
   template / message prompt, attachment, schedule
3. Samples: top · median · bottom · edge case,
   streamed into email/Slack cards
4. Edit prompt → regenerate samples only
5. "Send test to me" (real render, [TEST] prefix)
6. Approve ───────────────────────────────────►   7. Generate remaining rows (row events)
                                                  8. Render attachments per row
                                                  9. Checks: numbers, leakage, length
                                                 10. Clean + auto-send → send
                                                     Flagged → notify author → review
Weekly schedule ─────────────────────────────►   repeat 1 + 7–10 as a new run
Recipient replies (Slack/Teams/WA/email) ────►   agent conversation with the
                                                  delivery's context, as the recipient
```

Statuses: `draft → sampled → approved → generating (x/N) → ready | flagged →
sending → sent` (per run).

## 4. Building blocks

### 4.1 Data (`create_data`, existing)

- One row per recipient. Required: a key column. Benchmarks are computed in
  SQL with window functions (`PERCENT_RANK`, `MEDIAN … OVER ()`), so one query
  over everyone, one consistent snapshot.
- Unchanged tool; the planner learns that a broadcast needs a key column and
  aggregate-only benchmark columns.

### 4.2 Audience resolution

For each row, `key` → BOW user (by email) → channel identity:

| Recipient | Channels | Extras |
|---|---|---|
| BOW user | Slack/Teams/Google Chat via `ExternalUserMapping`, email, in-app | Link to own filtered view, replies to agent |
| Not a BOW user | Email only, approved domains only | Replies forwarded to author |

- Optional `group` filter: send to `group ∩ df`; preview reports group members
  with no row and rows with no user.
- Channel preference list per broadcast (`["slack","email"]`), optional
  per-row `channel` column override.

### 4.3 Message definition

A message is a list of fields; an AI slot is one kind of field:

- `fixed("Hi {{first_name}},")` — merge fields, filled without the LLM
- `variant(rule, {...})` — conditional text (ahead / on track / behind)
- `ai("one or two sentences on …", columns=[…])` — LLM over that row only

Output per row is structured: `{subject, headline, body, short_body,
facts_used}`. Modes: **template only**, **template + AI slot** (default),
**fully AI**.

### 4.4 Generation (reuses PR #1950 machinery)

Reuse from the `llm` column functions
([bagofwords1/bagofwords#1950](https://github.com/bagofwords1/bagofwords/pull/1950)):
model access rules, usage records, value cache keyed on
(org, model, prompt, row values), org enable switch.

Different from #1950:
- **One row per LLM call** (no 100-value batches): avoids one rep's numbers
  leaking into another's message, and enables streaming.
- Emits a row event `{row_key, status, draft, checks}` as each row finishes.
- Samples are the first rows of the run: the cache makes them free in the
  full run.
- Include a run-period column (`week`) in the cache key input when text should
  change even if the facts did not.

### 4.5 Attachments (file per recipient)

- **Per-row data file:** a second query/step filtered by the row key
  (e.g. open deals for `rep_email`) → `.xlsx` / `.csv`. Run as one query over
  everyone, split by key in the job (same reasoning as 4.1).
- **Per-row dashboard snapshot:** existing dashboard rendered to PDF/PNG with
  the row's filter applied (row-level security as the recipient where they are
  a BOW user).
- **Static file:** one uploaded file attached to everyone.
- Files are produced in the background job, stored per delivery, size-capped
  (e.g. 10 MB/recipient), and shown as a chip in each draft preview.
- Per-channel delivery: email attachment; Slack/Teams/Google Chat file upload
  in the DM (`send_file_in_dm`, existing adapters); WhatsApp document message
  (only inside the 24-hour window or with a template that allows a document).

### 4.6 Checks (per row, before send)

- **Numbers:** extract numbers/percentages/amounts from the text, match them to
  `facts_used`. Mismatch → flagged.
- **Leakage:** no other recipient's name or row values in the text or file.
- Length, required fields present, attachment generated, recipient reachable.
- Hand-edited rows re-run checks; mismatches warn but do not block.

### 4.7 Review and editing

- Review table: recipients (status: sample / ok / flagged / edited /
  generating / unreachable), preview pane rendered per channel, facts used,
  attachment chip, checks.
- Per row: edit text (row becomes **locked**: skipped by prompt regeneration),
  regenerate with an instruction ("shorter"), revert, send test to me.
- Global: edit prompt → regenerate unlocked rows (samples first); find and
  replace; approve all / all except flagged / per row.
- Streaming: token-level for samples and the open row; row-level (progress
  `x / N`) for the full run.

### 4.8 Delivery

- Generate once, render per channel: email (HTML, chart, attachment, link),
  Slack (Block Kit), Teams (Adaptive Card), Google Chat (card), WhatsApp
  (approved template with slots, see constraints).
- Uses existing `platform_adapters` (`send_dm`, `send_file_in_dm`, email
  `send_new_message`). Rate-limited per channel; retries; fallback channel on
  failure.

Channel constraints to design around:
- **Teams:** the bot can only DM users with a stored conversation reference →
  unreachable on Teams falls back to email; counts shown in preview.
- **WhatsApp:** business-initiated messages outside the 24-hour window must use
  a Meta-approved template; AI text only after the recipient replies. Ship
  WhatsApp last.

### 4.9 Replies

- Match an inbound message to a delivery: Slack `thread_ts`, Teams
  `replyToId`, email `In-Reply-To`, WhatsApp `context.message_id`, else the
  recipient's latest delivery within N days.
- Open (or continue) a report for the recipient, seeded with: the message as
  sent, the fact sheet, the source query/step, broadcast name and run date.
- The agent runs **as the recipient** (their data permissions), never as the
  author.
- Non-BOW recipients: reply forwarded to the author as a notification.
- Author sees reply counts and common questions per run.

### 4.10 Scheduling and runs

- Broadcast has an optional schedule (cron, org timezone). Each firing creates
  a run that re-executes the data step, generates, checks, then auto-sends
  only when `auto_send` is on and nothing is flagged; otherwise notifies the
  author.
- Optional send conditions on the df (`only rows where attainment < 0.5`,
  `only if changed since last run`).
- Fits the existing run-record pattern (`agent_automation_run`,
  `dashboard_refresh_run`).

## 5. Data model (sketch)

```
broadcast            id, org_id, report_id, owner_id, name, step_id (facts),
                     key_column, group_id?, channels[], template (json),
                     model_id?, attachments (json), schedule?, auto_send,
                     require_approval, status
broadcast_run        id, broadcast_id, status, data_snapshot_id, counts,
                     started_at, finished_at, approved_by, approved_at
broadcast_delivery   id, run_id, recipient_key, user_id?, channel,
                     facts (json), generated (json), final (json),
                     edited_by?, edited_at?, checks (json),
                     attachment_file_ids[], status, external_message_id,
                     sent_at, error
```

`broadcast_delivery` is the audit record and the anchor for replies.

## 6. Permissions and governance

### 6.1 Permissions (`core/permissions_registry.py`, new "Broadcasts" category)

| Permission | Allows | Default |
|---|---|---|
| `create_broadcasts` | Create and edit own broadcasts, make samples, send tests **to self** | Off (admin adds it to roles, like `use_agent_sandbox`) |
| `send_broadcasts` | Approve real sends and turn on auto-send for broadcasts they can edit | Off |
| `manage_broadcasts` | See, pause, edit and delete every broadcast in the org; approve as second approver | Off; full admins have it |

Editing a broadcast is owner-only (as reports are), plus `manage_broadcasts`.
The author also needs data access for the facts query, which runs as the
author.

### 6.2 Org settings guardrails (Settings → Broadcasts)

| Setting | Default |
|---|---|
| `enable_broadcasts` | Off |
| Max recipients per broadcast / per org per day | 200 / 2,000 |
| Second approver required above N recipients | 100 |
| Allowed channels | Email, Slack, Teams, Google Chat (WhatsApp off) |
| Recipients outside the org | Off; when on, allowed email domains list |
| Auto-send for scheduled runs (when nothing is flagged) | Off |
| AI mode allowed | Template + AI slots; "fully AI" off |
| Model for broadcasts | Org small default model |
| Monthly LLM budget for broadcasts | $25, then runs wait for approval |
| Attachments | On; max 10 MB per recipient; xlsx, csv, pdf |
| Send window (org timezone) | Weekdays 07:00–19:00 |
| Replies go to the agent | On (BOW users); forward to author otherwise |
| Retention of delivered text and files | 180 days |

Non-negotiable regardless of settings: number check, leakage check, first
send of every broadcast needs approval, unsubscribe link on external email.

### 6.3 Other rules

- Facts query runs as the author; drill-down links and replies run as the
  recipient. Benchmark columns must be aggregates; the leakage check enforces
  no other recipient's row values.
- Full audit (also to `ee/audit` streams): who created, approved, edited and
  sent; what each recipient received (text + file hash), via which channel,
  when.

## 6a. Mapping rows to users

The key column is matched to an org member in this order (first match wins;
the broadcast stores which rule matched for each row):

1. **Member attribute** — `membership.attr:<key>` (e.g.
   `salesforce_owner_id`), from `Membership.custom_attributes` (set by full
   admins, CSV import) or IdP-synced `profile_attributes`. Best for CRM ids.
   Safe because members cannot set their own attributes
   (`services/member_attributes.py`).
2. **Email** — case-insensitive match on `User.email` among the org's members.
3. **No match** — external email (only if allowed and the domain is on the
   list), else unreachable.

Then the channel identity: `ExternalUserMapping` (`platform_type`
slack/teams/google_chat/whatsapp, `app_user_id`, **only `is_verified`**).
No verified mapping → next channel in the preference list → email.

Recipients can be **app users** (the `app_user` role, no workspace access):
they receive messages and can open the views shared with them. Whether they
can reply to the agent in Slack/Teams is an open question (seat model).

The preview shows, before any send: matched by attribute / by email /
external / unreachable, per channel, and any group members with no row.

## 6b. Cost estimate

Per recipient (template + one AI slot):

| | Tokens | Notes |
|---|---|---|
| Input | ~1,000 | system + style rules + prompt ~850 (shared, cacheable) + one row ~150 |
| Output | ~250 | subject, body, short body, facts used |
| Checks | 0 | number and leakage checks are code, not LLM |

Prices from `backend/app/models/llm_model.py`:

| Model | $ / M in · out | Per recipient | 128 recipients | 500 recipients | 128 weekly, 1 year |
|---|---|---|---|---|---|
| Claude 4.5 Haiku (org small default) | 1 · 5 | ~$0.0023 | ~$0.29 | ~$1.15 | ~$15 |
| Claude Haiku 5.5 | 0.10 · 0.50 | ~$0.00023 | ~$0.03 | ~$0.12 | ~$1.50 |
| A $5 · $25 model | 5 · 25 | ~$0.011 | ~$1.44 | ~$5.60 | ~$75 |

- Remaking 4 samples ~10 times while editing the prompt: ~40 rows, cents.
- Caching the shared prefix cuts input cost further; rows whose facts did not
  change hit the value cache and cost nothing.
- The agent conversation that sets up the broadcast (planning, create_data)
  typically costs more than generating the messages.

## 7. API and tools (sketch)

- Agent tools: `create_broadcast`, `edit_broadcast`, `sample_broadcast`,
  `send_broadcast_test`. The agent never sends a real broadcast without the
  author's approval in the UI.
- REST: `GET/POST /api/broadcasts`, `POST /broadcasts/{id}/sample`,
  `POST /broadcasts/{id}/test`, `POST /broadcasts/{id}/approve`,
  `GET /broadcasts/{id}/runs/{run_id}/deliveries`,
  `PATCH /deliveries/{id}` (edit/lock/revert),
  `POST /deliveries/{id}/regenerate`, SSE `/runs/{run_id}/events`.

## 8. UI

- In the report: a `create_broadcast` tool card (recipients by channel,
  attachment, schedule) and a **Broadcast** tab in the right panel next to
  Summary and Dashboard: prompt/template editor, recipients list, per-channel
  preview, attachment chip, checks, actions.
- A Broadcasts list page (all broadcasts, last run status, next run) and a run
  detail page (deliveries, replies).
- Mock: see the "Broadcasts — report page mock" design canvas.

## 9. Phases

| Phase | Scope |
|---|---|
| **1. Email MVP** | create_data + create_broadcast, template + AI slot, samples, test send, review/edit, approve, background generation, number check, email delivery, per-row xlsx attachment, delivery records |
| **2. Chat channels + schedule** | Slack, Teams, Google Chat (DM + file), channel fallback, schedules, auto-send when clean, run notifications |
| **3. Replies** | inbound matching, seeded conversation as recipient, forward-to-author for non-users, reply stats |
| **4. Attachments+** | per-recipient dashboard PDF snapshots, static files |
| **5. WhatsApp** | approved templates, document messages, 24-hour window handling |

## 10. Open questions

1. Seats: do recipients need BOW accounts for chat channels and replies, or is
   there a "recipient" tier?
2. Default LLM for AI slots: org small model, or the chat model?
3. Should edits made each week feed back into a suggested prompt change?
4. Cap per run (500?) and per-org daily cap.
5. Unsubscribe / opt-out per recipient (needed for external email).
6. Retention for generated files and delivery text.
