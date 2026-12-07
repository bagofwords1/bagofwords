# Feedback Loop — "can we transfer ownership of agent to other person?"

The request: a person who owns an agent (a data source) should be able to hand
it to someone else in the organization, and an admin should be able to do it
when the owner is gone. The claim validated here is that **there was no way to
do it**. `data_sources.owner_user_id` was written once at creation and never
again, and an agent whose owner left the organization could not be repaired
from the product.

## Root cause (validated)

Ownership is more than a label, and nothing could change it:

- **Written only at creation.** `owner_user_id` is set by
  `backend/app/services/data_source_service.py:944`,
  `data_source_service.py:7352`, `demo_data_source_service.py:196` and
  `agent_clone_service.py:302`, all on create or clone. At the base commit, a
  grep for any other assignment in `app/routes`, `app/services` and `app/ee`
  finds none. `DataSourceUpdate` carries no owner field, so `PUT
  /data_sources/{id}` cannot change it.
- **It grants rights on its own.** The resolver gives the owner `manage` with
  no grant behind it (`backend/app/core/permission_resolver.py:999`, loading
  `_owned_data_source_ids` at `:1105`). Owning any agent makes a member a
  Builder for seat counting (`backend/app/core/seats.py:251`).
- **A departed owner blocks the agent.** Turning on an agent folder's
  "limited access" needs an active owner: `backend/app/routes/folders.py:639`
  raises `409 "An active agent owner is required"`. With no transfer, that 409
  could never be cleared.
- **The UI assumed it.** The base `frontend/components/AgentSettingsPanel.vue:529-531`
  comment said "owner_user_id is never reassigned afterwards".

Observed at the base commit (Loop A below): `POST
/api/data_sources/{id}/transfer` → `404 {"detail":"Not Found"}`. The live
recovery case reproduces the 409 directly.

## Design decisions (what the fix guarantees)

- **Who may transfer:** the owner, or a full admin (`FULL_ADMIN`), so an agent
  whose owner left can be recovered. Another manager may not. Ownership is
  the one thing a `manage` grant does not include.
- **Who may receive:** an active person with a live membership in this
  organization (`principal_can_act_in_org`). Not a service account, and not
  someone who left or belongs to another organization.
- **Immediate, no acceptance step.** An agent does not run as its owner (an
  automation does, which is why `automation_transfer_service` asks the
  recipient first). The new owner is told in their inbox.
- **Nobody loses access through the transfer itself.** The new owner gets a
  `manage` grant (and the legacy membership row), as creation does. The
  previous owner keeps `manage` through an ordinary grant that the new owner
  can then change or remove. A previous owner who already left gets nothing.
- **Connection access is out of scope.** If the creator built the agent on a
  new connection, `grant_connection_owner` gave them `manage_data_sources` on
  that connection, and through it `manage` on agents fully backed by it. The
  transfer leaves connection grants alone, and the dialog says so: "Access
  through folders and connections doesn't change." See
  `test_connection_access_is_not_part_of_the_transfer`.
- **All or nothing.** The owner change, grants and audit row commit together.
  A Builder seat cap that the new owner would exceed is refused by the seat
  guard at commit (`402 license.builder_seat_limit`), and nothing is kept.

## Loop A — deterministic reproduction (no external services)

`backend/tests/e2e/rbac/test_agent_ownership_transfer.py` (21 tests, through
`test_client`, seeded through the API) asserts the invariants above for both
roles that may transfer (owner and admin) and for those that may not (manager,
query member, member without access, previous owner).

```bash
cd backend && mkdir -p db && export BOW_DATABASE_URL="sqlite:///db/app.db"
TESTING=true uv run pytest tests/e2e/rbac/test_agent_ownership_transfer.py -m e2e --db=sqlite -q
```

**Before**: the base commit with only the test file copied in.

```
FAILED ...::test_transfer_moves_ownership_and_keeps_previous_owner_a_manager[by-owner-new-to-agent]
FAILED ...::test_transfer_moves_ownership_and_keeps_previous_owner_a_manager[by-owner-already-a-member]
FAILED ...::test_transfer_moves_ownership_and_keeps_previous_owner_a_manager[by-admin-new-to-agent]
FAILED ...::test_transfer_moves_ownership_and_keeps_previous_owner_a_manager[by-admin-already-a-member]
FAILED ...::test_ownership_itself_moves_not_just_a_grant
FAILED ...::test_connection_access_is_not_part_of_the_transfer
FAILED ...::test_previous_owner_cannot_take_the_agent_back
FAILED ...::test_only_owner_or_admin_may_transfer[manager]
FAILED ...::test_only_owner_or_admin_may_transfer[query-member]
FAILED ...::test_transfer_to_current_owner_changes_nothing
FAILED ...::test_target_must_be_an_active_person_in_the_organization[unknown user]
FAILED ...::test_target_must_be_an_active_person_in_the_organization[member of another organization]
FAILED ...::test_target_must_be_an_active_person_in_the_organization[removed member]
FAILED ...::test_target_must_be_an_active_person_in_the_organization[service account]
FAILED ...::test_admin_recovers_agent_whose_owner_left
FAILED ...::test_transfer_refused_whole_when_builder_seats_are_full
FAILED ...::test_transfer_is_audited
FAILED ...::test_new_owner_is_notified[by-owner]
FAILED ...::test_new_owner_is_notified[by-admin]
19 failed, 2 passed in 66.78s

E   AssertionError: {"detail":"Not Found"}
E   assert 404 == 200
```

The two that pass at the base commit are guards: a member with no access to
the agent, and an agent from another organization, must never transfer. They
hold today too (404).

`test_admin_recovers_agent_whose_owner_left` first asserts the bug's premise
(`limit_access().status_code == 409` once the owner is removed). It passes
that line, then fails at the transfer call.

**After**: `21 passed`.

**Every test can fail** (mutation checks, each reverted after the run):

| Mutation in `agent_ownership_service.py` | Result |
|---|---|
| drop the owner-or-admin check | 2 failed: `test_only_owner_or_admin_may_transfer[manager]`, `test_previous_owner_cannot_take_the_agent_back` |
| only check that the target exists (`target is None`) | 3 failed: `test_target_must_be_an_active_person_in_the_organization[member of another organization / removed member / service account]` |
| skip the previous owner's `manage` grant | 1 failed: `test_ownership_itself_moves_not_just_a_grant` (line 136, "the previous owner kept manage as a grant") |

The last mutation fails only one test on purpose. In the usual case the
previous owner still holds the `manage` grant written at creation, so only
the test that removes that grant first can tell whether the transfer wrote one.

Related suites, unchanged and green with the fix:

```bash
TESTING=true uv run pytest tests/e2e/rbac/test_agent_ownership_transfer.py \
  tests/e2e/rbac/test_data_source_member_removal.py tests/e2e/rbac/test_rbac_agent_manager_stories.py \
  tests/e2e/rbac/test_seat_limits_enforced.py tests/e2e/rbac/test_agent_inherited_access.py \
  tests/e2e/rbac/test_rbac_data_sources.py -m e2e --db=sqlite -q -n 4
# 65 passed, 1 skipped   (the skip: test_seat_limits_enforced.py:337, needs PostgreSQL)
TESTING=true uv run pytest tests/unit/test_notification_catalog.py -q
# 14 passed              (the new `agent_ownership` inbox type has an icon and catalog entry)
```

## Loop B — live confirmation (full stack, no third parties)

No external service is involved. This loop drives the real UI and API to show
the product behaviour, the inbox and the database rows.

```bash
tools/agent/boot_stack.sh --dev
cd backend && uv run python ../tools/agent/seed_org.py --demo \
  --invite dana.cohen@example.com --invite sam.rivera@example.com
# display names: PATCH /api/users/me {"name": ...} as each person
# (Avery Admin, Dana Cohen, Sam Rivera)
cd .. && export BOW_PW=<the seeded password>
node docs/feedback-loops/2026-12-07-agent-ownership-transfer.live.cjs <demo agent id> media/pr/agent-ownership-transfer owner-chain
node docs/feedback-loops/2026-12-07-agent-ownership-transfer.live.cjs <demo agent id> media/pr/agent-ownership-transfer recovery
node docs/feedback-loops/2026-12-07-agent-ownership-transfer.live.cjs <demo agent id> media/pr/agent-ownership-transfer hebrew
node docs/feedback-loops/2026-12-07-agent-ownership-transfer.live.cjs <demo agent id> media/pr/agent-ownership-transfer stale
node docs/feedback-loops/2026-12-07-agent-ownership-transfer.live.cjs <demo agent id> media/pr/agent-ownership-transfer gif
```

Observed (Music Store demo agent, created by the admin):

| Step | Observed |
|---|---|
| **Before**, admin opens the agent's settings | No transfer control anywhere (`transfer control present before change: false`) |
| Admin (owner) → Dana | Toast "Dana Cohen now owns this agent". Members: Dana **Owner**, Avery **Can manage**. The admin still sees the control (full admin). |
| Dana (owner, not an admin) → Sam | Dana sees the control while she owns it, and it is gone right after. Members: Sam **Owner**, Dana and Avery **Can manage**. |
| Sam's inbox | "Dana Cohen made you the owner of Music Store". API: `type agent_ownership`, `link /agents/<id>`, `subject.data_source_id`. |
| Sam removed from the org | `PUT /folders/agents/<id>/inheritance {limited_access:true}` → `409 An active agent owner is required`. The panel shows "Owner: a former member" and an amber warning, and the dialog omits the "keeps access" line. |
| Admin recovers to Dana | "Owner: Dana Cohen", warning gone. The same `PUT` → `200 {"limited_access":true}`. |
| Hebrew (`he`) | `<html dir="rtl">`. The transfer block, dialog, effects and the Owner/You badges are all translated and laid out right to left. |
| Stale dialog: Dana picks Avery, an admin moves the agent meanwhile, Dana confirms | Toast "Couldn't transfer the agent — Only the agent's owner or an organization admin can transfer it." The dialog closes, the control disappears, and the members list shows the new owner. |

API refusals (the UI hides the control from those who may not transfer, so
these are checked directly):

```
Dana (manager, not owner) takes it back  -> 403 data_source.transfer_forbidden
Admin -> Sam (removed from the org)      -> 400 data_source.transfer_invalid_target
Admin -> unknown user id                 -> 400 data_source.transfer_invalid_target
Admin -> Admin (already the owner)       -> 200 {"changed": false}
```

Database (`backend/db/agent.db`) after the first pass of the chain, recovery
and the GIF run (each later run adds its own audit rows):

```
owner: Avery Admin
user grants on agent:  Avery Admin ["manage"] | Dana Cohen ["manage"]
audit (data_source.ownership_transferred):
  by Avery Admin : Avery Admin -> Dana Cohen
  by Dana Cohen  : Dana Cohen  -> Sam Rivera
  by Avery Admin : Sam Rivera  -> Dana Cohen     (recovery; Sam had left, no grant kept for him)
  by Dana Cohen  : Dana Cohen  -> Avery Admin    (the GIF)
```

Evidence: `media/pr/agent-ownership-transfer/` holds `before-*.png`,
`after-1` … `after-15`, and `transfer-flow.gif`.

## The fix

- `POST /api/data_sources/{id}/transfer` `{user_id}` →
  `{data_source_id, owner_user_id, previous_owner_user_id, changed}`
  (`backend/app/routes/data_source.py:655`). It needs `manage` on the agent,
  then the service narrows that to the owner or a full admin.
- `backend/app/services/agent_ownership_service.py` holds the rules above:
  checks, `owner_user_id` change, `manage` grants (RBAC + legacy membership),
  audit `data_source.ownership_transferred` in the same transaction, and an
  inbox notice (`agent_ownership`) after commit.
- Typed errors `data_source.transfer_forbidden` (403) and
  `data_source.transfer_invalid_target` (400), in `app/errors/codes.py` and
  every locale's `errors`.
- `frontend/components/AgentSettingsPanel.vue`: a "Transfer ownership" block in
  the danger zone (owner or full admin only). It shows the current owner, or
  "a former member" with a warning when the owner left. The dialog has a person
  picker and a plain list of what changes. After a refusal the page refreshes,
  since it is usually out of date. The Owner/You badges and the "Danger zone"
  heading are now translated too.
- `frontend/utils/notifications.ts`: icon for `agent_ownership`.
- `locales/*.json` (all 10): `agentAccess.transfer.*`, badges, errors,
  `notifications.content.agent_ownership`. Each catalog gained the same 26 keys,
  so this change adds no drift.
- `docs/design/audit-trail-coverage.md`: the new audit action.

## What this proves / regression notes

- Ownership moves, rights follow it, nobody silently loses access, and the
  rules hold for each role. The recovery path clears the "limited access"
  409 that had no fix before.
- **Pre-existing, unrelated:**
  - `node --test tests/unit/*.mjs` in `frontend/`: 37 browser-based artifact
    tests fail in this sandbox with `Executable doesn't exist at
    /opt/pw-browsers/chromium_headless_shell-1194` (the installed browser
    build does not match). The other 196 pass, including
    `localeMessagesCompile.mjs` (every new string compiles) and
    `useErrorMessage.mjs`.
  - The i18n sync check in `docs/design/i18n.md` already fails at the base
    commit (es and he differ from en). The drift counts are the same before
    and after this change.
- **Follow-ups, not done here:**
  - Moving connection access along with the agent, if product wants that.
  - Offering a transfer when an admin removes a member who owns agents.
