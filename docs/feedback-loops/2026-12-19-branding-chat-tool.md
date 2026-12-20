# Feedback Loop — changing the branding from a conversation

**Status: IMPLEMENTED; verified locally (2026-12-19).** Loop A is
deterministic. Loop B asked the real agent (Claude Haiku 5.5) through the UI,
as an admin and as a member, in English and Hebrew, with the tool loaded
directly and with it deferred behind search.

The claim validated here: an organization admin can ask in chat for a change
to the branding and get it — after seeing exactly what will change and
pressing Apply — and nobody else, and no unattended run, can. Design: "From
a conversation" in `docs/design/org-branding.md`. Follows
`2026-12-18-org-branding.md` and `2026-12-19-dashboard-branding.md`.

The demo brand is made up ("Goji Holdings"). No image is committed.

## The change

| Piece | Where |
|---|---|
| The tool: gates, plan, card payload, save | `backend/app/ai/tools/implementations/update_branding.py`, `backend/app/ai/tools/schemas/update_branding.py` |
| Deferred / extended / blocked for sub-agents / hidden on machine turns | `backend/app/ai/tools/deferred_tools.py`, `backend/app/ai/context_profiles.py`, `backend/app/ai/sub_agent_profiles.py`, `backend/app/ai/agent_v2.py` |
| The planner line that separates the workspace's look from a dashboard's | `backend/app/services/artifact_brand.py` (`workspace_branding_note`), `backend/app/ai/agent_v2.py` (`_planner_brand_note`) |
| The card | `frontend/components/tools/UpdateBrandingTool.vue`, registered in `frontend/utils/toolComponentRegistry.ts`, `frontend/pages/c/[token]/index.vue`, `frontend/composables/useRunActivity.ts` |
| A search-called built-in shows its own card | `frontend/utils/toolConfirmation.ts`, `frontend/pages/reports/[id]/index.vue` |
| Strings, 10 locales | `locales/*.json` (`tools.updateBranding.*`) |

## Loop A — deterministic

```bash
cd backend && export TESTING=true ENVIRONMENT=production
uv run pytest tests/e2e/rbac/test_update_branding_tool.py tests/unit/test_artifact_brand.py \
  -m "e2e or not e2e" --db=sqlite -q
cd ../frontend && node --test tests/unit/toolConfirmation.mjs
```

Observed: `28 passed` (tool) and `21 passed` (brand module); `4 pass` (frontend).

What they pin down: offered in chat and training, deferred, blocked for
sub-agents; a member without `manage_settings` (including one who manages
an agent) is refused before any card; a turn nobody started is refused;
ten kinds of input the Branding page would refuse show no card; the card
lists exactly what changes; approval saves and every member reads it; a
decline saves nothing and returns the note; only named fields change;
`null` is not a request to clear; `"default"` clears; leaving dark drops
the dark page colour; home texts merge by language; asking for what is
already there shows no card; an edit saved on the page while the card was
open survives; reset needs confirmation too; the change is in the audit log.

Mutation checks, each caught: no permission check; no person gate; saving
over the theme as it was when the card was drawn; `null` clearing a value.

## Loop B — the real agent, through the UI

```bash
node tools/agent/branding_chat_live.mjs <out-dir> --name teal \
  --prompt "Change our workspace's accent colour to teal #0f766e and switch the text font to Rubik." \
  [--answer approve|cancel] [--email member@example.com] [--locale he]
```

It types the prompt, waits for the card or the end of the run, records what
the card showed and that nothing was stored while it waited, answers it,
and reads the outcome from the card, from the page's own colours (the
workspace must repaint without a reload) and from the API.

| # | Who / mode | Asked | Result |
|---|---|---|---|
| 1 | admin | teal accent + Rubik | card: 2 rows; Apply → stored, page repainted (accent and font) with no reload |
| 2 | admin | "switch the whole workspace to light mode" → Cancel | card: mode, and the dark page colour going with it; nothing stored |
| 3 | admin, Hebrew | gold accent + Heebo | Hebrew card; Apply → stored |
| 4 | admin, Hebrew | light mode → Cancel | nothing stored |
| 5 | admin | dark with page colour `#f5f5f5` | tool called, refused as too light, no card; the model explains and offers a darker colour |
| 6 | admin | "remove all our custom branding" | red Reset card listing all 16 values; Apply → stock look |
| 7 | **member** | hot pink accent | no tool, no card, nothing stored; offered a dashboard in that colour instead |
| 8 | admin, **deferred** | sharp corners + tagline | found with search, card, Apply → stored |
| 9 | admin, deferred, Hebrew | sharp corners + Hebrew home subtitle → Cancel | card: 2 rows; nothing stored |
| 10 | admin, deferred | "make the whole app light mode for everyone" → Cancel | card; nothing stored |
| 11 | admin | "make the app look more like our brand, deep purple, rounded corners" | a clarifying question (the stored accent is gold), no card |

### Defects the loop found, and their fixes

- **The model talked itself out of using the tool.** It did not know the
  user was an admin, and read "applies to every member" as a reason to send
  them to the settings page. The description now opens by saying the
  permission is already verified and the card is the confirmation.
- **"Admins only" in the one-line summary** (all a deferred tool shows) made
  the model tell an admin to go and find an admin.
- **A search-called tool showed the wrong prompt.** Reached through
  `call_tool`, the block drew the generic "Allow once / Always allow" card
  with no list of changes, and the request then timed out unanswered. A
  block asked to confirm a built-in now becomes that tool
  (`adoptBuiltinToolName`). This applies to every deferred tool with a card
  of its own, not just this one.
- **Workspace or dashboard?** With dashboard branding on, "light mode for
  everyone" was read as a dashboard request. One planner line for admins
  draws the distinction.

## Not covered

- Run 7 was not repeated after the last prompt change: the member's sign-in
  timed out while the test suite had the sandbox busy. The gate itself is
  covered by Loop A.
- The whole backend unit suite was not completed locally after these
  changes; CI is the judge.
- One model. Run 11 shows that an under-specified request gets a question,
  not a card.
- Training mode is covered by the catalog test, not by a live run.
