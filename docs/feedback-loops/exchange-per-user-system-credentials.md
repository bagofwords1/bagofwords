# Feedback Loop — "it shows user / email / pw in the main connection form, even if per user auth"

An admin adding an **Exchange Server (on-prem)** connection turns on *Require
user authentication*: each member then reads mail with their own Windows
account. The connect form still asks for a domain username and password, and
the connection cannot be saved without them, because Test connection signs in
to EWS with that account. Claim validated: under per-user authentication the
form can drop the shared account entirely, and the connection is still
tested, saved and used correctly.

## Root cause (validated)

- The form always shows the system-credentials block:
  `showSystemCredentialFields` was `!!props.forceShowSystemCredentials`
  (`frontend/components/datasources/ConnectForm.vue`), and every caller
  passes `true`. The per-user toggle hid nothing.
- Exchange's NTLM variant is scoped `["system", "user"]`
  (`backend/app/schemas/data_source_registry.py`, `exchange_onprem`), with
  `username`/`password` required (`ExchangeOnpremNtlmCredentials`).
- A test without an account could not pass:
  `WindowsAuthSessions` raises `NTLM requires a domain username and password.`
  (`backend/app/data_sources/clients/_windows_auth_session.py:41`), and the
  agent-wizard test route validates `credentials` against that schema first
  (`DataSourceCreate.validate_credentials`,
  `backend/app/schemas/data_source_schema.py`), returning 422.
- A saved per-user connection with no account resolves credentials for system
  paths (tests, indexing) through `resolve_credentials(current_user=None)`,
  which raised `CredentialsRequiredError` (`backend/app/services/connection_service.py`).

Observed before the fix (backend from `a308c2f`):

```text
ExchangeOnpremClient(ews_url='https://mail.example.com')
  -> ValueError: NTLM requires a domain username and password.
POST /api/data_sources/test_connection  {"credentials": {}}
  -> 422 credentials.username / credentials.password: Field required
```

## Loop A — deterministic reproduction (no external services)

```bash
cd backend
export BOW_DATABASE_URL="sqlite:///db/app.db" TESTING=true
uv run pytest tests/unit/test_exchange_onprem_client.py -k "identity or no_shared"
env -u REQUESTS_CA_BUNDLE uv run pytest tests/e2e/test_exchange_onprem.py -m e2e --db=sqlite
```

The EWS server is the existing `FakeExchange` fixture; the anonymous probe is
stubbed at `requests.Session.get` with a `401 WWW-Authenticate: Negotiate, NTLM`
answer. `test_per_user_connection_needs_no_shared_account` covers: the fields
flag, `/connections/test-params` and `/data_sources/test_connection` with
`credentials: {}`, creating a `user_required` connection with no account, the
saved-connection test, a member saving their own NTLM login, and the refusal
of a `system_only` connection with no account. It asserts that nothing is
POSTed to EWS without an identity.

## Loop B — live UI (sandbox stack, local EWS stub)

Full stack booted as in the skill. A throwaway test license was issued in the
launcher, because the Exchange tile is Enterprise. A 20-line HTTP stub on
`127.0.0.1:8089` answers every request with
`401 WWW-Authenticate: Negotiate / NTLM`. Playwright, `/agents/new` →
*Create new connection* → Exchange Server:

| Step | Observed |
|---|---|
| Shared (toggle off) | `#username` and `#password` rendered (1 / 1) |
| Toggle *Require user authentication* on | credentials, auth selector and "System Credentials" heading gone; hint shown |
| Connect | `POST /api/data_sources/test_connection` `{"credentials":{}}` → 200 `connectivity: true`; stub log `GET /EWS/Exchange.asmx anon` → 401; `POST /api/connections` `auth_policy: user_required, credentials: {}` → 200 |
| DB | `connections.credentials` is `NULL` for the saved row |
| Manage connection → Test connection | `POST /api/connections/{id}/test` → `success: true`; panel shows "Last connection test passed" |
| `POST /api/connections` `system_only`, no account | 400, nothing saved |

The first UI run found the 422 from the agent-wizard test route, which the
e2e test had not covered (it used `/connections/test-params`). The second
found the status panel reading "Connection failed" for a healthy per-user
connection. Both are fixed below and both are now in the e2e test.

## The fix

- Registry: `user_auth_without_system_credentials=True` on `exchange_onprem`,
  plus a helper of the same name. It is surfaced in `GET /data_sources/{type}/fields`.
- Form: with the flag and the toggle on, the system-credentials block, auth
  selector and heading are hidden. A hint is shown instead, and the method
  switches to a member-capable one. No credentials are sent, and none on edit.
  A reachable "asks for sign-in" test result counts as a success.
- Client: built without an identity, every EWS call is refused before it is
  sent. `test_connection` makes one anonymous GET and reports
  `connectivity: true` only on an NTLM / Negotiate challenge. Wrong URLs,
  redirects, TLS and network errors are reported as before.
- `DataSourceCreate` accepts empty credentials for flagged types.
  `resolve_credentials` returns `{}` for them on system paths, and the
  saved-connection health check counts "reachable, asks for sign-in" as
  healthy on `user_required` connections.

After: unit 168 passed (the three Exchange suites); e2e 43 passed (Exchange, SharePoint
on-prem, member identity / credentials suites).

## What this proves / regression notes

- A per-user Exchange connection needs no shared account, and no request is
  sent to Exchange as anyone but the member.
- A shared (`system_only`) Exchange connection still needs its account. The
  create path's own connection test refuses it, since nothing can sign in.
- Not covered: with the search index on, a per-user connection with no
  account has no identity to index with, so the index stays empty, as it
  would for any identity that cannot open the mailboxes. The field's help
  text already ties the index to a service account.
- Pre-existing, unrelated (reproduce with the change stashed):
  `tests/unit/test_obo_stored_login_recovery.py` (28 failures), and
  `tests/e2e/test_sharepoint_onprem.py` when the container's
  `REQUESTS_CA_BUNDLE` is set (passes with it unset).
