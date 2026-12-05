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
| Tests | `tests/unit/test_broadcast_engine.py` (51), `tests/e2e/rbac/test_broadcasts.py` (16) | 67 passed |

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
