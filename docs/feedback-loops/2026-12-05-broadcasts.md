# Broadcasts: author, approver and receiver, end to end

On 2026-12-05 we ran broadcasts (docs/design/broadcasts-plan.md) through the
real UI and API. The stack was the sandbox stack, with a real Claude Haiku 5.5
provider and a local SMTP sink. Every step was checked in the browser, over
HTTP, in the database and in the delivered email.

## Results

| Loop | What was driven | Result |
|---|---|---|
| A: author (Playwright, admin) | Chat: "send each active rep their quota attainment and open deals". The broadcast card shows samples. *Request changes* ("also mention how far each rep is from quota in dollars") gives a revised card. Then *Approve & send*, live progress, and the Broadcast panel tab. | Passed |
| B: receiver (Playwright, rep1) | Bell, then the broadcast notification, then `/reports/new?broadcast=` with the message chip. Then a follow-up question and its answer. | Passed |
| C: group (API) | Same-text message to the group "Sales team", in-app and email. | Passed: 3 sent, 0 failed |
| Isolation (API, live) | rep1, rep2 and manager read rep1's delivery, the broadcast and the run. | Only rep1 reads their delivery. Everyone else gets 404 on it, and non-owners get 403 on the broadcast and run. |
| RBAC (UI) | A member without broadcast permissions opens `/automations`. | No Broadcasts tab |
| Tests | `tests/unit/test_broadcast_engine.py`, `tests/e2e/rbac/test_broadcasts.py` | 76 passed |

Loop A in detail (run `5857b0e3`, 4 rows):

- Two people were sent the message: Rina (rep1) and Omer (rep2).
- Two were held back:
  - Maya was *skipped* because she has no access to the agent the data comes from.
  - Carol was *unreachable*: she is not a member, and external recipients are off.
- Both held-back rows show in the card's "2 not sent" list, with their reasons.
- The revision changed the instructions (v2). Omer's email says *"You have $38,750 left to reach quota"*, and Rina's says she has no remaining gap.
- Each email has `open_deals.xlsx` with **only that rep's three deals**. We checked this with openpyxl on the received `.eml`.
- Each email carries a `Message-ID <bcast-…@bagofwords.local>` and a follow-up link.
- Facts and bodies are encrypted at rest in `broadcast_deliveries`.

Loop B: the answer used only rep1's own figures ($138,500 closed against a
$120,000 quota) and their three open deals. `broadcast_delivery_reports` links
the delivery to the new report (channel `in_app`).

## Bugs found and fixed by this loop

1. **RLS row leak**: running as the recipient fell back to *all* rows when the
   recipient matched none. The e2e test `leaky=True` reproduced this; it is fixed
   in `broadcast_service` (no fallback).
2. **Audience under RLS**: with run-as-recipient and a group audience, people
   were mapped from the author's rows instead of the audience.
3. **Key column check** failed when the author's own result was empty under RLS.
4. **Edited draft status**: an edited flagged draft stayed flagged after it
   passed its checks.
5. **% matching**: a percentage written from a fraction (1.154 written as "115%")
   was compared with the wrong tolerance.
6. **Broadcast tab**: the report's auto-open overrode `?broadcast=`. A reloaded
   card lost its "not sent" list.
7. **Inbox preview**: it showed the salutation ("Hi rep1,"), not the message.
   This is fixed with `broadcast_engine.preview_line`. Broadcast rows now get a
   megaphone icon instead of the generic bell.

## Follow-up: a sample the model could not write

A reviewer saw a card with an empty sample, "passed" checks and Approve
enabled. The model call had failed. The failure path left the subject and body
empty, and `checks_ok([])` was True, so the card counted the sample as passed.

What changed:

- Empty messages fail a new `content` check.
- No checks no longer counts as passing.
- A failed or empty sample blocks approval, on the card and in the panel, and on
  the server (400).
- The card and panel show a short reason ("The model is not available (it may
  have been retired). Pick another model.") with *Try again*. The full provider
  error goes to the log, and so does an unusable reply (a snippet).
- If every sample fails, the tool tells the agent instead of showing a blank
  card.
- The Broadcast panel has a model picker, the same one the prompt box uses.
  A broadcast is written by the conversation's chat model by default. The admin
  "Broadcast model" setting is now only the fallback. The card shows
  "Written by <model>".

Live loop (Playwright, real model):

1. Chat makes a broadcast. The card shows *Written by Claude Haiku 5.5*.
2. In the panel, pick a model id that the provider rejects (404). Both samples
   fail on the panel and on the waiting card, with the reason, and Approve is
   disabled. *Try again* on the card fails again with the same reason.
3. Pick Claude Haiku 5.5 in the panel. The new samples pass, the card updates,
   and *Approve* on the card sends: "Sent to 2 people".

Step 3 found a bug that was already there: the agent's long-lived session held
the broadcast at version 1. Approving a run remade in the panel (version 3)
from the card was refused with "The broadcast changed after these samples".
`approve` now refreshes the broadcast and the run first. The regression test
`test_a_waiting_card_can_approve_samples_remade_in_the_panel` fails without
this fix.

Screenshots: `card_written_by.png`, `panel_model_picker.png`,
`panel_sample_failed.png`, `card_sample_failed.png`, `card_recovered.png`.

## Follow-up: reviewing every message in a large run

Asked for: the panel on a white card like the other right-side views, the
setup folded behind a one-line summary, and a way to see every recipient's
message, even 1,000 or more. After a first pass with a list beside the
preview, the ask changed to one message at a time with a menu to pick the
person, plus a way to leave one person out.

Seeded run: 1,250 rows at an allowed external domain, one model-written
broadcast and one template broadcast, both by email. Seeding showed that the
run payload (`GET /broadcasts/{id}`) returned every not-sent row: about 700 KB
when all 1,250 were held. It now returns the first 50 and `not_sent_total`;
the full list is paged by the new endpoint.

What the loop checked in the browser (1440 and 1000 wide):
- The summary reads "To 1,250 people · Field reps · Email" and
  "Written by … · Data as of …"; "Edit setup" opens Who, Message,
  Where & when and Sharing.
- `GET /broadcasts/runs/{run}/deliveries` pages 100 rows in about 50 ms
  (54 KB). The menu holds them in a virtual list: scrolling to the end reaches
  row 1,250. Search, filter chips with counts, ↑/↓ and Enter work in the menu.
- ‹ › and j/k step through the menu's order ("48 of 1,250"); opening a message
  that is not written yet writes it (`POST /deliveries/{id}/write`), and the
  next two are written ahead.
- "Write all 1,234 previews · ≈ $0.19" estimates from what this run's messages
  cost so far. The template broadcast wrote all 1,250 previews on open.
- "Leave out" sets the new `left_out` status: the approve button and the run
  summary drop by one, a "Left out" filter lists the person, "Put back" returns
  the written message as it was. Left-out people stay out when the samples are
  remade or the data is refreshed at approval; a later scheduled run includes
  them again.

Test: `test_a_reviewer_can_leave_one_person_out_and_put_them_back` (recipient
refused, filter and counts, put back, kept across new samples, not sent,
refused on a sent run). 78 broadcast tests pass.

Screenshots: `review_one_person.png`, `review_person_menu.png`,
`review_left_out.png`, `review_narrow.png`, `review_template_all_written.png`.

## Flags removed; no one to send to; guarded auto-send

Flags (numbers and leakage checks) were removed. The numbers check was noisy on
template and AI messages alike. Detail rows are matched to a person by exact
key, so one person's rows cannot reach another's message, and the leakage check
guarded against something that cannot happen. Real failures still block
approval: an empty message, a failed attachment, or no channel.

A run with no one to send to (empty table, empty audience, nobody reachable)
cannot be approved; the footer says why and approve is disabled. A scheduled run
that finds no one fails and notifies the owner. A broadcast without data still
sends.

Auto-send needs the run to look like the last sent run: recipients within 10%,
no missing columns, people not reached up by no more than 10 points, no empty
shared data, every detail table matched someone, and every message written.
Otherwise the run waits for review and the notice says why. Manual runs show the
same differences as warnings above the messages.

Tests:
- unit: message checks, run warnings for each code, empty shared data and
  unmatched detail tables;
- e2e: an emptied message fails and blocks approval;
  `test_a_run_with_no_one_to_send_to_cannot_be_approved`;
  `test_a_scheduled_run_auto_sends_only_when_it_looks_like_the_last_send`
  (same data sends, a dropped column waits with a notice, empty data fails).

Browser: no flag text anywhere in the panel or the chat card; warnings in
English and Hebrew; the blocked footer. The warnings screenshot used a stand-in
previous sent run inserted into the sandbox database (1,000 recipients, with a
`manager` column).

Screenshots: `review_no_flags.png`, `run_warnings.png`, `no_recipients.png`,
`run_warnings_he.png`, `card_ready.png`.

## Re-running

Boot as in the sandbox-feedback-loop skill, with `BOW_ENCRYPTION_KEY` pinned
and the provider key in an environment variable only. Then:

```bash
cd backend && TESTING=true ENVIRONMENT=production uv run pytest tests/unit/test_broadcast_engine.py tests/e2e/rbac/test_broadcasts.py --db=sqlite
```

The Playwright scripts (author, receiver, group) were scratch files and are not
committed. They used `[data-testid=broadcast-card]`, `broadcast-panel-tab`,
`notifications-button`, `notification-row-broadcast_message` and
`broadcast-chip`.

Limits:
- Slack delivery was not exercised: there is no Slack workspace in the sandbox,
  and no test covers it.
- Scheduled and "send later" runs were not exercised beyond the send-window unit
  test. The schedule presets render in the panel, but no run was left to fire
  on the clock.

Screenshots are in `media/pr/broadcasts/`.
