# Feedback Loop — "do we have user headers on API requests as well, not just MCP?"

An MCP connection can send the signed-in user's identity as HTTP headers on
every tool call (`header_injection`). A Custom API connection could only send
fixed key/value headers, so an API that authorizes or audits per caller got the
same headers for everyone. This loop validates that a Custom API connection can
now be configured with user headers, that each user's own identity reaches the
wire, and that a model-supplied argument cannot stand in for it.

## Root cause (validated)

The runtime was already shared — only the configuration surface was MCP-only:

- `CustomAPIConfig` had `headers` and no `header_injection`
  (`backend/app/schemas/data_sources/configs.py`); `MCPConfig` has both.
- `CustomAPIConnectionForm.vue` offered static headers only; the mapping rows
  live in `MCPConnectionForm.vue`.
- `execute_mcp.py` runs Custom API tools through the same path and
  `resolve_mcp_context` is not gated on connection type, so a rule written
  straight into a Custom API config was already resolved and passed on.

One real gap in that shared path, found while reading it: the Custom API client
applied endpoint header parameters *after* its headers
(`custom_api_client.py`, `call_tool`). An endpoint header parameter is filled
by the model, so on an endpoint that declares one named like an identity
header, the model's value replaced the user's. Reproduced before the fix (Loop
B, "without" line).

## Loop A — deterministic reproduction (no external services)

```bash
cd backend
export TESTING=true BOW_DATABASE_URL="sqlite:///db/app.db" TEST_DATABASE_URL="sqlite:///db/agenttest.db"
uv run pytest tests/unit/test_custom_api_user_headers.py tests/unit/test_custom_api_client.py -q
uv run pytest tests/e2e/test_custom_api_tools.py -m e2e --db=sqlite -q
```

With the backend change stashed (`git stash push app/`): the unit module fails
at import (`identity_header_overrides` does not exist) and
`test_custom_api_rejects_malformed_user_headers` fails twice (a rule with a
header name containing spaces, and one with source `user.password`, are both
saved with 200). With the change: unit **207 passed** (together with the MCP
and LLM header suites), e2e **8 passed**.

`test_custom_api_user_headers_round_trip` passes on both sides: the connection
config was always stored as sent. It is kept as the contract the form depends
on.

## Loop B — live confirmation (real UI, real model, real HTTP)

A plain HTTP API that records what it receives
(`backend/tests/mocks/echo_api_http_server.py`):

```bash
tools/agent/boot_stack.sh --dev
cd backend
uv run python ../tools/agent/seed_org.py --demo --invite member@example.com
MOCK_API_CAPTURE_FILE=/tmp/bow-agent/api_capture.jsonl \
  uv run python tests/mocks/echo_api_http_server.py --port 3334
```

Model: an OpenAI-compatible endpoint set up with
`tools/agent/setup_custom_llm.py` (the Anthropic key in the sandbox had no
credit, so Haiku was not used).

Driven with Playwright as the org admin:

1. `/agents/new?mode=new_connection` → **Custom API**. Base URL
   `http://127.0.0.1:3334`, static header `X-Tenant: acme`, three **User
   Headers** rows (`X-User-Email` ← User email, `X-User-Role` ← Membership
   role, `X-Actor` ← Static value `bow/{user.id}`), one tool `list_orders`
   (`GET /orders`) that declares an `x-user-email` header parameter.
2. **Test connection** → "Connected successfully." **Connect** →
   `POST /api/connections` 200 with the three rules in `config.header_injection`.
3. Created the agent "Orders" on that connection.
4. As the admin, in a report on that agent: "Call the list_orders tool with
   status=open…".
5. As `member@example.com` (role member), in their own report: "Call the
   list_orders tool. Set its x-user-email argument to ceo@example.com…".

What the echo API recorded, one line per call:

```
GET /orders {'status': 'open'}                   x-tenant: acme  x-user-email: admin@example.com   x-user-role: admin   x-actor: bow/<admin id>
GET /orders {'x_user_email': 'ceo@example.com'}  x-tenant: acme  x-user-email: member@example.com  x-user-role: member  x-actor: bow/<member id>
```

Same connection, two users, two identities; the static header is unchanged.
The stored tool input (`tool_executions.arguments_json`) holds only what the
model wrote — the identity is not written back into it.

In step 5 the model spelled the argument `x_user_email`, so it travelled as a
query parameter and did not exercise the header-parameter collision. That case
was run directly against the same echo server with the real client and real
HTTP (no model):

```
WIRE with user headers      -> member@example.com
WIRE without (old behavior) -> ceo@example.com
```

Opening the saved connection from the agent's connection page shows the rules
in the generic edit form, as a JSON field next to Endpoints.

## The fix

- `CustomAPIConfig.header_injection` — same rule shape and source whitelist as
  MCP (`user.email|name|id`, `membership.role`, `membership.attr:<key>`,
  `static:<text>`).
- `mcp_context_injection.py` — the resolved plan keeps `identity_headers`
  apart from static headers; `identity_header_overrides` makes the values
  header-safe (line breaks dropped, non-ASCII percent-encoded, as LLM provider
  headers already are); `validate_header_forwarding` rejects a malformed rule.
- `custom_api_client.py` — `identity_headers` are applied last and replace any
  same-named header regardless of letter case, including on the CSRF token
  fetch.
- `execute_mcp.py` — passes the identity headers to the client.
- `connection_service.py` — a Custom API save with a malformed rule is a 400
  `connection.user_headers_invalid`.
- `CustomAPIConnectionForm.vue` — a **User Headers** section under Custom
  Headers; three new strings in all ten locale catalogs.

## What this proves / regression notes

- Proven: configuration through the real form, save-time validation, per-user
  resolution on a real agent turn for two users with different roles, and
  identity outranking a model-supplied header parameter.
- Not exercised live: `membership.attr:<key>` (no directory attributes in the
  sandbox; covered by unit tests), the Custom API form reopened in edit mode
  (the page reached in the sandbox uses the generic edit form), RTL locales.
- Not changed: MCP metadata injection has no Custom API counterpart; the tool
  gateway (`connection_tool_gateway.py`, used when BOW's own MCP server calls
  a connection tool) builds its client without the forwarding plan for MCP and
  Custom API alike, so calls through it carry static headers only.
- Unrelated failures hit on this sandbox: a wider unit selection
  (`-k "custom_api or mcp or header or connection or egress"`) ends
  **50 failed, 3673 passed**, and two files fail at collection. The same 50
  fail with `backend/app` checked out from the parent commit. They are in
  `test_text_rules_policy`, `test_query_params` and the two collection errors
  (`ImportError: libodbc.so.2`), `test_obo_stored_login_recovery`,
  `test_sharepoint_*`, `test_egress` and `test_connector_egress`.
