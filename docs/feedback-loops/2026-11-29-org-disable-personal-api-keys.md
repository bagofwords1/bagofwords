# Feedback Loop — "Add option to disable API token creation for users, as an org setting"

Admins wanted a switch that stops members from minting personal API keys.
Decisions taken with the requester:

1. Turning it off also **stops existing personal keys from working** (no
   revocation: turning it back on restores them).
2. **No exemptions** — admins are refused like members.
3. It covers personal `bow_` keys only. **MCP sign-in with OAuth** is a
   different path, governed by the existing `mcp_enabled` setting, and keeps
   working. **Service-account keys** are not personal keys and keep working.
4. The personal MCP views must not offer a token that would be refused: they
   explain that tokens are off and fall back to the OAuth (URL-only) setup.

## What changed

| Layer | Where | What |
|---|---|---|
| Setting | `backend/app/schemas/organization_settings_schema.py` (`allow_user_api_keys`) | `FeatureConfig`, default **on**; stored in the settings JSON, no migration |
| Policy | `backend/app/services/api_keys_policy.py` | `user_api_keys_allowed` / `assert_user_api_keys_allowed` (mirrors `public_sharing_policy.py`) |
| Create | `backend/app/routes/api_key.py` `create_api_key` | 403 `api_key.disabled_by_org` when off |
| Use | `backend/app/services/api_key_service.py` `_resolve_api_key` + `get_organization_by_api_key` | a personal key of an org with the setting off resolves to nothing → 401 on REST (`core/auth.py`) and MCP (`routes/mcp.py`) |
| Policy read | `GET /api/api_keys/policy` | `{personal_keys_allowed, mcp_enabled}` for any member, so the UI can explain instead of failing |
| Admin UI | `frontend/pages/settings/ai_settings.vue` | toggle under **Workspace**, next to "Allow access requests" |
| Member UI | `UserProfileModal.vue` (API Keys + MCP tabs), `McpModal.vue`, new `McpKeysDisabledPanel.vue`, `composables/useApiKeyPolicy.ts` | notice, Generate disabled, keys marked **Inactive** (still deletable); MCP shows server URL + URL-only config for OAuth clients |
| Strings | `locales/{en,es,he}.json` | setting name/description, error, notices (no new key drift between the three) |

## Loop A — backend contract (deterministic, no external services)

```bash
cd backend
export BOW_DATABASE_URL="sqlite:///db/app.db" TESTING=true
uv run pytest tests/e2e/test_api_keys_org_policy.py tests/e2e/test_api_key.py -m e2e --db=sqlite -q
```

`tests/e2e/test_api_keys_org_policy.py` asserts the invariants, for both an
admin and a plain member:

- default on: `/policy` says allowed, a created key authenticates;
- off: creating is 403 `api_key.disabled_by_org` for **every** role;
- off: existing personal keys get 401 on `/api/users/whoami` **and** on
  `/api/mcp`; on again: the same keys work;
- off: members can still list and revoke their keys;
- off: a service-account key is created and authenticates.

**With the backend change stashed** (`git stash push -- backend/app`), the
three behavior tests fail for the right reasons:

```
FAILED test_personal_keys_are_allowed_by_default        # /api/api_keys/policy missing
FAILED test_turning_off_refuses_creation_for_every_role # 200 with a new key, expected 403
FAILED test_existing_personal_keys_stop_working_and_come_back  # key still authenticates
3 failed, 2 passed
```

The two that pass without the fix (revoke while off, service-account keys)
guard against over-blocking. **With the change:** `10 passed`
(5 new + the 5 existing `test_api_key.py`).

## Loop B — live, as real users (UI + HTTP)

Stack and data:

```bash
tools/agent/boot_stack.sh --dev
cd backend && uv run python ../tools/agent/seed_org.py --demo --invite member@example.com
```

DevBox: skip both lines (`bow-stack` runs the stack; the admin is seeded — invite
a member with `seed_org.py --invite member@example.com` after
`source tools/agent/devbox_env.sh`).

Then, from `frontend/`:

```bash
node ../docs/feedback-loops/2026-11-29-org-disable-personal-api-keys.verify.mjs <outDir>
# cloud sandboxes where the frontend's pinned Playwright has no browser:
BOW_CHROMIUM=/opt/pw-browsers/chromium node ../docs/feedback-loops/2026-11-29-org-disable-personal-api-keys.verify.mjs <outDir>
```

The script signs in through the real sign-in page, as the member and the
admin. The member generates a key in **Account Settings → API Keys**. The admin
switches the toggle in **Settings → AI settings → Workspace**. After each
switch, the member's key is used the way a client would use it:
`GET /api/users/whoami` with `X-API-Key`, and MCP `tools/list` with a Bearer key.

Observed (2026-11-29):

```
PASS  member: no "turned off" notice by default
PASS  member: Generate enabled by default
PASS  member: key created through the UI
PASS  member key works (REST + MCP) while on  {"rest":200,"mcp":200}
PASS  admin PUT allow_user_api_keys=false  status 200
PASS  member key refused (REST 401, MCP 401) while off  {"rest":401,"mcp":401}
PASS  member: "turned off" notice shown
PASS  member: Generate disabled
PASS  member: existing key marked Inactive
PASS  direct POST /api/api_keys refused  403 api_key.disabled_by_org
PASS  member MCP tab: OAuth-only panel shown
PASS  member MCP tab: no Generate Token button
PASS  member MCP tab: config has URL and no Authorization header
PASS  admin MCP Server modal: OAuth-only panel shown
PASS  admin PUT allow_user_api_keys=true  status 200
PASS  member key works again after turning back on  {"rest":200,"mcp":200}
PASS  member: notice gone after turning back on
PASS  member: Generate enabled again
19/19 checks passed
```

The script first sets the toggle to on, so a crashed earlier run can't leave
it off. When it is already on, that first PUT is skipped, and the run reports
18 checks.

Screenshots are in `media/pr/org-disable-personal-api-keys/`:

| State | File |
|---|---|
| Member, setting on (same as today's UI) | `1-member-api-keys-on.png` |
| Admin toggle on / off | `2-admin-setting-on.png`, `3-admin-setting-off.png` |
| Member API Keys, off | `4-member-api-keys-off.png` |
| Member MCP tab, off | `5-member-mcp-off.png` |
| Admin MCP Server modal, off | `6-admin-mcp-modal-off.png` |
| Hebrew (RTL), off | `he-api-keys-off.png`, `he-mcp-off.png` |

The first Hebrew capture showed the MCP JSON right-aligned. The panel now
forces left-to-right for the URL and the config, with the copy button's
padding on the page-direction side, as the second capture shows.

## What this proves / regression notes

- The setting stops personal keys at every point where they authenticate. All
  of them go through `ApiKeyService._resolve_api_key` /
  `get_organization_by_api_key`: `core/auth.py` (X-API-Key and Bearer),
  `dependencies.py` (org resolution) and `routes/mcp.py`.
- Members always learn the state from the server (`/api/api_keys/policy`),
  fetched each time a key view opens. The cached org settings are not used,
  so an admin's change shows up without a reload.
- Already failing, not related to this change: in
  `tests/e2e/test_connection_oauth_flow.py::TestUserOverlaySync` and
  `tests/e2e/test_oauth_connection_recovery.py`, 8 tests fail the same way
  with the change stashed (data-connection OAuth; `libodbc` missing in the
  sandbox).
- Already in the code, not changed here: in the profile modal, the close (×)
  button sits over the corner of the API Keys tab's "Generate new key" button
  (see `4-member-api-keys-off.png`).
