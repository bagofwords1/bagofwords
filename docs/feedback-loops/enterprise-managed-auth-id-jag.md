# Enterprise-managed authorization (Claude auto-connect) for the BOW MCP server

## Problem

Claude's connector directory told a customer that "BagOfWords doesn't seem to
support auto-connect yet." Auto-connect is MCP *Enterprise-Managed
Authorization*: instead of every person clicking through an OAuth consent
screen, an issuer the organization trusts signs a short-lived **ID-JAG**
(`typ: oauth-id-jag+jwt`, draft-ietf-oauth-identity-assertion-authz-grant) and
the MCP client redeems it at the server's token endpoint with
`grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer`.

BOW's authorization server knew `authorization_code`, `refresh_token` and the
Entra token exchange only, so both kinds of ID-JAG were refused:

```
okta-issued ID-JAG   -> 400 {"error": "unsupported_grant_type"}
claude-issued ID-JAG -> 400 {"error": "unsupported_grant_type"}
```

The customer in question uses Claude and signs in to BOW with Okta. Whether
their Claude organization also signs in through Okta decides who signs the
assertion, so both cases are supported:

| Case | Who signs the ID-JAG | How BOW finds the person |
|---|---|---|
| Claude signs in through Okta | the customer's Okta (Cross App Access) | the Okta user id from BOW's own Okta SSO binding (`oauth_accounts`), optional email fallback for listed domains |
| Claude does not use Okta | the customer's Claude organization (`https://identity.anthropic.com/issuers/<id>`) | email, only for the domains the admin lists |

## What changed

- `backend/app/services/id_jag_grant.py` (new): settings validation, assertion
  validation and the grant. Checks, in order: `typ`, `alg` ∈ {RS256, ES256},
  the exact issuer is trusted by *this* application, signature against keys
  from the configured issuer's own discovery document (never a URL from the
  token), required claims (`iss sub aud client_id jti exp iat`), `aud` ==
  BOW's issuer exactly (string or one-element array), `client_id` == the
  authenticated client, `iat` not in the future, `resource` (claim and
  parameter) == the published MCP resource, single use of `(iss, jti)`, then
  the person must already be an active member of the application's
  organization. 60 s clock skew. The token: `scope=mcp`, one hour, no refresh
  token. Errors: `invalid_client` (401), `unauthorized_client`,
  `invalid_target`, `invalid_grant`, `access_denied`,
  `temporarily_unavailable` (503 when keys can't be fetched).
- `application_oauth_config.id_jag` (JSON) holds the trusted issuers per OAuth
  application; `oauth_id_jag_replay` keeps spent assertions (hashed `iss`+`jti`)
  until they expire. Migration `idjag01`, additive.
- `/api/oauth/token` routes the grant; `/.well-known/oauth-authorization-server`
  adds the grant and `authorization_grant_profiles_supported: [id-jag]`.
- `GET /api/oauth/id-jag-providers` (manage_settings) lists the SSO providers an
  application can trust and the Claude issuer prefix. `POST/PATCH
  /api/oauth/clients` accept `id_jag`; an application with it needs the `mcp`
  scope and may have no redirect URIs.
- Token validation re-checks an ID-JAG token against the application's *live*
  setting on every MCP request: removing the issuer, disabling the SSO
  provider, changing its issuer or editing the setting ends the token
  immediately (editing also revokes the rows, like the Entra exchange).
- Settings UI (`OAuthClientsModal.vue`): an "Enterprise-managed access
  (auto-connect)" section with one checkbox per SSO provider (plus optional
  email domains), a Claude organization issuer with required email domains,
  and copyable values for the assistant's connector settings (client id,
  audience, resource, token endpoint). The app list shows an "Auto-connect"
  badge. Strings in en/es/he.

## Simulating the customer's environment

`tools/agent/mock_ema_issuers.py` runs both issuers on one port with real
keys:

- `/okta`: an OIDC provider BOW signs in with for real (authorize auto-approves,
  token returns a signed ID token), plus Cross App Access: an RFC 8693 token
  exchange at the same token endpoint that turns Claude's Okta ID token into an
  ID-JAG for BOW.
- `/issuers/<id>`: a Claude organization issuer (ES256) with
  `.well-known/openid-configuration` and keys; `POST /sim/claude/sign` mints
  what Claude would sign.

Sandbox: BOW booted with an `oidc_providers` entry `okta` at
`http://localhost:9100/okta` and `BOW_ID_JAG_CLAUDE_ISSUER_PREFIX=http://localhost:9100/issuers/`
(that variable exists for local simulations only; production trusts
`https://identity.anthropic.com/issuers/`). A "Claude" simulator script reads
BOW's metadata, gets the assertion (from mock Okta's token exchange or the
mock Claude issuer), redeems it at `http://localhost:3000/api/oauth/token` and
calls MCP `initialize` + `tools/list` with the result.

The Okta binding was made the real way: `analyst@acme.example.com` signed in to
BOW through the mock Okta in a browser (Playwright), which wrote
`oauth_accounts(okta, 00u…)`.

## Verification

**Repro → fix (same two requests, same app, configured through the UI):**

```
before: okta   -> 400 unsupported_grant_type
before: claude -> 400 unsupported_grant_type
after:  okta   -> 200 mcp 3600s, MCP initialize 200, tools/list 200 (17 tools)
after:  claude -> 200 mcp 3600s, MCP initialize 200, tools/list 200 (17 tools)
```

**Live matrix (17 cases through the frontend origin):** both issuers reach MCP;
a second member reaches MCP via Claude by email; refused correctly: a member
who never signed in via Okta (no domains listed) → `access_denied`; a domain
not listed → `access_denied`; a listed domain but not a member →
`access_denied`; replay → `invalid_grant`; wrong/no client secret → 401
`invalid_client`; wrong `aud`, other `client_id`, expired, untrusted Claude
org, other `resource` claim → `invalid_grant`; other `resource` parameter →
`invalid_target`; an application without the setting → `unauthorized_client`;
garbage → `invalid_grant`.

**Lifecycle (live):** editing the trust setting turns live ID-JAG tokens into
401 at MCP and refuses the removed issuer; listing domains on the Okta issuer
lets an unbound member in by email; invalid settings (foreign Claude prefix,
no Claude domains, unknown provider, duplicates, empty) → 400; removing a
member → their token 401 and new grants `access_denied`.

**DB layer:** each issued `oauth_mcp_access_tokens` row has the right user and
organization, `scope=mcp`, a one-hour lifetime, no refresh hash and
`exchange_context.id_jag` naming the issuer; `oauth_id_jag_replay` holds only
unexpired assertions.

**UI:** Save stays disabled with no issuer and with a Claude issuer but no
domains; the saved setting round-trips into the form; no console errors or
missing translations; Hebrew renders RTL with URLs left-to-right. Screenshots
in `media/pr/ai-vigilant-davinci-p06u69/`.

**Tests:** `backend/tests/e2e/test_id_jag_grant.py`, 37 cases (both issuers,
binding vs email matching, single use, 20 invalid-assertion cases across both
issuers, forged key / wrong `typ` / HS256 / garbage, client auth and resource,
trust changes, provider disable, membership loss, settings validation,
non-admin 403). Mutation-checked: removing the `aud`, replay, domain, `typ`,
`client_id` or live-trust check each turns at least one test red. Related
suites (connected applications, Entra exchange, OAuth app/MCP/multi-org,
schema drift, embed identity) pass; the migration-history harness replays
`idjag01` after `connapps01` (`tests/fixtures/dashboard_corpus/alembic_at.py`).

## Review follow-ups

| Finding | Fix | Proof |
|---|---|---|
| Okta/OIDC matching used `sub`, sign-in stores `uid_claim` (e.g. `oid`) | `_provider_subject` matches on the provider's `uid_claim`. An assertion without that claim is not matched on `sub` in its place: only the email fallback can apply. | `test_idp_issuer_matches_on_the_claim_sso_sign_in_stores` (distinct `oid`/`sub`, no email fallback); fails on the previous code |
| A trust edit revoked both Entra and ID-JAG tokens | Revocation filters on `exchange_context`: an ID-JAG edit revokes ID-JAG tokens only, an Entra edit everything else it did before | `test_editing_one_trust_setting_keeps_the_other_grants_tokens`, both directions; fails on the previous code |
| The modal kept only the first Claude issuer and re-sent the list on every save | One row per Claude organization (add/remove); all round-trip | `test_several_claude_organizations_round_trip_and_survive_unrelated_edits` (API); live Playwright: added a 2nd org, saved, made an unrelated edit, both stored |
| Sign-out warning hidden when turning access off | Warning moved outside the enabled block, with its own wording for turning off | Live Playwright: visible on disable, gone on re-enable (`media/pr/ai-vigilant-davinci-p06u69/review_disable_warning.png`) |
| `OAuthIdJagReplay` not in the org-scope inventory | Classified `GLOBAL` (spent assertion-id hashes, read by no API) | `tests/unit/test_org_scope_inventory.py` |

## Not covered / open

- **Postgres** was not run here (no Docker); CI runs it.
- **Real Okta and real Claude** were not available. Two facts come from
  documentation, not observation: that Okta's ID-JAG `sub` equals the Okta
  user id BOW stores at SSO sign-in (BOW matches on the provider's
  `uid_claim`, as sign-in does; the email-domain fallback covers a mismatch), and that Claude's issuer publishes its keys through
  `<issuer>/.well-known/openid-configuration` (Claude's connector docs say so).
- **Okta registration:** for Okta to issue ID-JAGs for BOW, BOW must be a
  Cross App Access resource app in Okta (via the Okta Integration Network, or a
  custom app per customer).
- **Express setup** (`PUT /ema/trusted-issuer` with the `ema_issuer:manage`
  scope, so a Claude admin can register their issuer from Claude) and Claude's
  Client ID Metadata Document client ids are not implemented; the admin pastes
  the issuer and uses a BOW-registered client id + secret.
- `tests/unit/test_connected_application_upgrade.py` fails on the base branch
  too (unrelated); the locale catalogs have pre-existing `queries.*` /
  `onboarding.llm.vertex*` drift (unrelated).
