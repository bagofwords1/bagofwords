# Starburst / Trino Kerberos — feedback loop

Kerberos sign-in for the `starburst` and `trino` connectors: a typed principal
and password (shared or per person), the app's keytab identity, and per-user
constrained delegation on the SQL Server ticket manager. Admin documentation:
[`docs/starburst-kerberos.md`](../starburst-kerberos.md).

The claim validated here: each method reaches the coordinator as the right
user, identities never cross under concurrency, tickets are renewed, a refused
password is not retried into a lockout, and the app's own paths (connect form,
per-user credentials, catalog, agent execution) use it.

## What is real and what is simulated — read this first

There was **no KDC and no Starburst Enterprise coordinator** for this work, and
the sandbox could not install MIT Kerberos (no package mirror; a source build
was not permitted). So:

| Layer | In these loops |
|---|---|
| `TrinoClient`, `app/data_sources/kerberos.py`, `clients/_trino_kerberos.py`, engine pool, query cancellation, credential resolution, routes, UI | **real** |
| `trino` driver, SQLAlchemy, `requests`, `requests-gssapi` (Loops A and B), HTTPS with a private CA | **real** |
| libkrb5 / the KDC | **simulated**: `tools/agent/fake_kerberos` stands in for the `gssapi` package |
| the coordinator | **simulated**: `tools/agent/fake_starburst_kerberos.py` |

The simulation enforces the rules a real realm and coordinator enforce (every
request needs a valid token for the coordinator's own principal; the session
user comes from the principal; lockout after three wrong passwords; delegation
only to allowed services; ticket lifetimes), so a wrong request gives a wrong
result. It cannot prove what only real Kerberos can — see
[Not verified here](#not-verified-here).

## What changed

- `backend/app/data_sources/kerberos.py` — `password_credentials()` (in-memory
  credential from a principal and password, cached until near expiry; KDC
  refusals remembered so they are not retried) and `initiator_credentials()`
  (a credential object for a client that authenticates per request: typed,
  keytab, or delegated from the same cache SQL Server uses). Nothing here
  touches `KRB5CCNAME`.
- `backend/app/data_sources/clients/_trino_kerberos.py` — the driver auth
  object: signs every request (statement, result polls, cancel) with a fresh
  SPNEGO token, looks the credential up again before it expires, and names its
  identity (no secret) for the engine pool.
- `backend/app/data_sources/clients/trino_client.py` — the three modes; HTTPS
  required; no session user is sent (the coordinator derives it); a preflight
  that reports a refused password or unknown service principal as itself; the
  delegated identity check (`SELECT current_user` against the ticket's own
  principal); and `_TrustPinnedSession`, so a pasted CA / Verify SSL off is
  honoured when `REQUESTS_CA_BUNDLE` is set.
- `backend/app/schemas/data_sources/configs.py`,
  `backend/app/schemas/data_source_registry.py` — three credential schemas, two
  config fields (service name, hostname override), methods marked exclusive so
  a switch drops the fields of the method left behind, a setup-guide step.
- `backend/app/services/connection_service.py` — per-user defaults: keytab →
  delegation plus a typed login; typed → typed.
- `backend/app/services/connection_identity.py::member_row_credentials`, used
  by every resolver — **a member's saved row contributes only the fields of the
  method they chose** (SQL Server, Neo4j, Trino, Starburst). Before this, an
  edit (`PATCH /data_sources/{id}/my-credentials`) could add
  `kerberos_impersonate` / `use_kerberos` to a row and the data-source resolver
  passed them to the client. A Kerberos SSO row is now never read back: the
  identity is derived and re-verified each time.
- `frontend/components/UserDataSourceCredentialsModal.vue` — offers the methods
  the connection allows. `frontend/components/AgentCardModal.vue` — the
  credentials dialog is nested in the card, so its fields take keyboard focus
  (they did not on the Agents page).

## Loop 0 — tests (CI)

```bash
cd backend
export TESTING=true BOW_DATABASE_URL=sqlite:///db/app.db
uv run pytest tests/unit/test_trino_kerberos.py tests/unit/test_trino_client.py \
  tests/unit/test_mssql_kerberos.py tests/unit/test_neo4j_auth.py \
  tests/unit/test_default_user_auth_modes.py -q
uv run pytest tests/e2e/test_member_credentials_identity_fields.py \
  tests/e2e/test_kerberos_sso_member_overlay.py -m e2e --db=sqlite -q
```

`test_trino_kerberos.py` serves the simulated coordinator in-process and runs
the real client and driver against it over HTTPS (47 tests, ~25 s, no sleeps).

Mutation checks, each caught by a test: pool not keyed by identity
(interleaved queries cross); refusals not remembered (six logons instead of
one); credential never looked up again (expired ticket presented); a leftover
`user` sent as the session user; the delegated identity check removed; the
environment CA bundle allowed to override the pasted CA.

`test_member_credentials_identity_fields.py` on the pre-change services: the
six SQL Server / Neo4j cases fail (the borrowed identity reaches the client),
and pass after.

## Loop A — the client against the coordinator

```bash
cd backend
uv pip install --target /tmp/bow-rg --no-deps requests-gssapi
PYTHONPATH=../tools/agent/fake_kerberos:/tmp/bow-rg TESTING=true \
  BOW_DATABASE_URL=sqlite:///db/app.db \
  uv run python ../docs/feedback-loops/starburst-kerberos.live.py
```

Observed 2026-11-29: `52 checks passed`. Among them:

- typed shared, typed per user, keytab and delegation each report the right
  `current_user`; per-user grants are enforced by the coordinator;
- 90 interleaved typed queries and 40 interleaved delegated ones from fresh
  client objects: none crossed; 4 pooled engines for 90+ client objects;
- 504 requests in that run, all signed, none answered 401; no `X-Trino-User`;
- six attempts with a wrong password → **one** failed logon; eight concurrent
  ones → one; the account stays unlocked (control: without the guard three
  attempts lock it);
- a ticket near expiry is replaced and the pooled client keeps working; after
  a password rotation the old password fails at renewal with one logon;
- delegation where sign-in name ≠ Kerberos principal; refused for an account
  that may not be delegated and for a service not in the allowed list;
- cancel reaches the coordinator signed as the same person;
- host that is not the principal's name → error names `HTTP/<host>`; hostname
  override and a non-`HTTP` service name work; user mapping with or without
  the realm needs no configuration.

## Loop B — the running app

```bash
STATE=/tmp/bow-fake-kdc
cd backend
uv run python ../tools/agent/fake_starburst_kerberos.py --state $STATE init
uv run python ../tools/agent/fake_starburst_kerberos.py --state $STATE serve --port 8443 &
cd ..
FAKE_KDC_DIR=$STATE BOW_KRB5_CCACHE_DIR=$STATE/ccache \
PYTHONPATH=$PWD/tools/agent/fake_kerberos:/tmp/bow-rg \
BOW_ENCRYPTION_KEY=<fernet key> BOW_CHROMIUM_EXECUTABLE=/opt/pw-browsers/chromium \
  tools/agent/boot_stack.sh --dev
cd backend && uv run python ../tools/agent/seed_org.py --db-path db/agent.db \
  --invite member1@example.com --invite member2@example.com
```

Connection settings: host `localhost`, port `8443`, `https`, catalog `lake`,
CA certificate = `$STATE/ca.pem`. Realm accounts are in
`fake_starburst_kerberos.py::default_realm` (`asmith`, `bob`, `svc-shared`;
keytab identity `svc-bow`).

Through the API as admin and two members (observed):

| Step | Result |
|---|---|
| `GET /api/data_sources/starburst/fields` | admin: `userpass`, `token`, `kerberos_password`, `kerberos`; member adds `kerberos_delegated` |
| `POST /api/connections/test-params`, typed | `Connected successfully. Found 2 tables.` |
| same, wrong password | `Kerberos refused the sign-in … the password is incorrect …` |
| same, keytab | `Found 3 tables` |
| same, host `127.0.0.1` | names `HTTP/127.0.0.1`; with hostname override: success |
| create typed + "Require user authentication" | `allowed_user_auth_modes = ["kerberos_password"]` |
| create keytab + "Require user authentication" | `["kerberos_delegated", "kerberos_password"]` |
| member saves `userpass` on the typed connection | 400 |
| members save their own principal and password | 200; status `effective_auth: user` |
| `POST /api/connections/{id}/my-schema/refresh` | member 1 (`asmith`): 3 tables; member 2 (`bob`): 2 |

The agent's execution path, with a scripted coder (the sandbox's LLM key had
no credit): `DataSourceService.construct_clients(db, agent, user)` →
`StreamingCodeExecutor`, as a report run does.

| Who | Agent | `current_user` seen by the coordinator |
|---|---|---|
| admin | shared typed | `svc-shared` |
| member 1 | per-user typed | `asmith` |
| member 2 | per-user typed | `bob` |

Member 1 can total `hr.salaries`; member 2 cannot. The coordinator's log for the
whole loop: every request 200, none naming a session user.

UI (Playwright), screenshots in `media/pr/ai-hopeful-newton-8sz73f/`:

1. Admin: Agents → Connections → New → Starburst. The setup guide shows the
   Kerberos step; choose *Kerberos (principal and password)*, fill
   `#kerberos_principal` / `#kerberos_password` → Connect → "Connection saved",
   "Discovered 2 tables".
2. Member on the keytab connection: Agents → *Sign in* on the agent → *Sign in*
   in the card. The dialog defaults to *Kerberos (principal and password)*
   (before: *Username / Password*, which that connection refuses). A wrong
   password shows the refusal; the right one → "Signed in", tables reloaded.

## Not verified here

- **Real Kerberos.** The GSSAPI calls (`acquire_cred_with_password`, loading a
  delegated credential from its cache with `store={"ccache": …}`, SPNEGO with
  those credentials) are written to the python-gssapi and MIT krb5 interfaces
  but have only run against the simulation. In particular, check on a real
  realm that a credential loaded from the delegated cache file performs
  S4U2Proxy the way the ODBC driver's implicit use of that cache does.
- **The KDC's error codes.** Refusals are classified by krb5 minor code
  (with a text fallback); the codes come from the krb5 error table, not from
  an observed KDC.
- **A real coordinator**: that it accepts the token as sent (SPNEGO mechanism,
  no mutual authentication, sent with the request), and that it derives the
  session user when no `X-Trino-User` is sent. Both follow the upstream driver
  and Trino's documented behaviour.
- **Delegation through the UI.** It needs LDAP sign-in; covered at the service
  layer (`test_member_credentials_identity_fields.py`) and in Loop A.
- The chat step with a live LLM.

First steps on a real environment, from the BOW container:
`kinit <user>@REALM`, `kvno HTTP/<coordinator-fqdn>`, then the connection's
Test button; for delegation, `kvno -U <user> -P HTTP/<coordinator-fqdn>` with
the service keytab. The SQL Server lab (`lab/sql-server-kerberos`) has a Samba
KDC that a Kerberos-enabled open-source Trino container could join.

## Found on the way (not fixed here)

- Signing in from the **connection detail** dialog (Connections → a connection
  → Sign in) fails with 403 for every database connector: the dialog is given
  the connection as if it were an agent and posts to
  `/data_sources/<connection id>/my-credentials`. Members can sign in from the
  agent card.
