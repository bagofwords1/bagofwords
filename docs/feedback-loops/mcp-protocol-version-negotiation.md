# Feedback Loop — "Unsupported protocol version from the server: 2025-11-25"

An MCP client built on an older MCP SDK connects to the BOW MCP server
(`/api/mcp`) and disconnects right after `initialize` with
`Unsupported protocol version from the server: 2025-11-25`. The claim being
validated: BOW ignores the version the client asks for and always answers
`2025-11-25`, so any client that doesn't know that version gives up, although
BOW could serve it on an older version.

## Root cause (validated)

- `backend/app/routes/mcp.py:38` (before the fix) hard-coded
  `MCP_PROTOCOL_VERSION = "2025-11-25"`, and the `initialize` handler
  (`backend/app/routes/mcp.py:354`, before the fix) returned it whatever the
  request's `params.protocolVersion` said.
- The MCP lifecycle spec requires the opposite: "If the server supports the
  requested protocol version, it **MUST** respond with the same version.
  Otherwise, the server **MUST** respond with another protocol version it
  supports." ([lifecycle, 2025-11-25](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle))
- The client side is the official MCP Python SDK's `ClientSession.initialize()`:
  `if result.protocol_version not in HANDSHAKE_PROTOCOL_VERSIONS: raise
  RuntimeError(f"Unsupported protocol version from the server: ...")`. Every
  client on an SDK older than `2025-11-25` support hits that line.

Versions BOW now accepts: every released version that uses the `initialize`
handshake, `2024-11-05` through `2025-11-25`. `2026-07-28` (the current spec)
is left out on purpose: it removes `initialize` and sessions in favour of
per-request metadata and `server/discover`, which is separate work. A
`2026-07-28` client falls back to `initialize` when the server doesn't
speak the new style, and then negotiates as below.

## Loop A — deterministic reproduction (no external services)

```bash
cd backend
pip install uv && uv sync --frozen --extra dev
export BOW_DATABASE_URL="sqlite:///db/app.db" TESTING=true && mkdir -p db
uv run pytest tests/e2e/test_mcp.py -m e2e --db=sqlite -q -k "initialize or server_info"
```

Before the fix (the route change stashed, the new tests kept):

```
E           AssertionError: assert '2025-11-25' == '2024-11-05'
FAILED tests/e2e/test_mcp.py::test_mcp_initialize_echoes_each_supported_version
1 failed, 7 passed, 24 deselected
```

The tests (`backend/tests/e2e/test_mcp.py`):

- `test_mcp_initialize_echoes_each_supported_version`: for each of the four
  handshake versions, `initialize` answers that version, in the body and in
  the `MCP-Protocol-Version` response header.
- `test_mcp_initialize_unknown_version_gets_latest_supported`: an unknown
  date, `2026-07-28`, a non-string, empty params and no params all get a 200
  with our newest version, never an error.

## Loop B — live confirmation with a real MCP SDK client

No third-party credentials are needed: the "older client" is the official MCP
Python SDK (installed in the backend venv) with its known versions narrowed,
which is what an older SDK build has.

```bash
# backend only, as tools/agent/boot_stack.sh starts it
cd backend && mkdir -p db uploads/files uploads/branding
export TESTING=true ENVIRONMENT=production TEST_DATABASE_URL=sqlite:///db/agent.db BOW_DATABASE_URL=sqlite:///db/agent.db
uv run alembic upgrade head && uv run python main.py &
uv run python ../tools/agent/seed_org.py > /tmp/seed.json
# then, with the admin token: PUT /api/organization/settings
#   {"config":{"mcp_enabled":{"value":true}}}  and  POST /api/api_keys {"name":"loop"}
uv run python old_client_loop.py http://localhost:8000 <api key>
```

`old_client_loop.py`:

```python
import asyncio, sys, httpx
import mcp.client.session as sdk_session
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

BASE, KEY = sys.argv[1], sys.argv[2]
CLIENTS = [
    ("client knowing up to 2024-11-05", ("2024-11-05",)),
    ("client knowing up to 2025-03-26", ("2024-11-05", "2025-03-26")),
    ("client knowing up to 2025-06-18", ("2024-11-05", "2025-03-26", "2025-06-18")),
    ("client knowing up to 2025-11-25", ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")),
]

async def connect(label, known):
    sdk_session.HANDSHAKE_PROTOCOL_VERSIONS = frozenset(known)
    sdk_session.LATEST_HANDSHAKE_VERSION = known[-1]
    async with httpx.AsyncClient(headers={"X-API-Key": KEY}, timeout=30) as http:
        try:
            async with streamable_http_client(f"{BASE}/api/mcp", http_client=http) as (r, w, *_):
                async with ClientSession(r, w) as s:
                    res = await s.initialize()
                    tools = await s.list_tools()
                    print(f"OK    {label}: negotiated {res.protocol_version}, tools/list -> {len(tools.tools)} tools")
        except BaseException as e:
            while isinstance(e, BaseExceptionGroup):
                e = e.exceptions[0]
            print(f"FAIL  {label}: {e}")

async def main():
    for label, known in CLIENTS:
        await connect(label, known)

asyncio.run(main())
```

Before the fix:

```
FAIL  client knowing up to 2024-11-05: Unsupported protocol version from the server: 2025-11-25
FAIL  client knowing up to 2025-03-26: Unsupported protocol version from the server: 2025-11-25
FAIL  client knowing up to 2025-06-18: Unsupported protocol version from the server: 2025-11-25
OK    client knowing up to 2025-11-25: negotiated 2025-11-25, tools/list -> 28 tools
```

## The fix

`backend/app/routes/mcp.py`:

- `SUPPORTED_PROTOCOL_VERSIONS` (line 40), newest first; `MCP_PROTOCOL_VERSION`
  stays as the newest of them.
- `negotiate_protocol_version()` (line 44): echoes a supported requested
  version, otherwise answers the newest.
- The `initialize` handler (line 370) answers the negotiated version, in the
  body and in the `MCP-Protocol-Version` header (`_mcp_response` takes it as
  a parameter, line 166). Other responses keep sending the newest version in
  that header, as before.

Loop A after the fix: the whole file, `32 passed`. Loop B after the fix:

```
OK    client knowing up to 2024-11-05: negotiated 2024-11-05, tools/list -> 28 tools
OK    client knowing up to 2025-03-26: negotiated 2025-03-26, tools/list -> 28 tools
OK    client knowing up to 2025-06-18: negotiated 2025-06-18, tools/list -> 28 tools
OK    client knowing up to 2025-11-25: negotiated 2025-11-25, tools/list -> 28 tools
```

## What this proves / regression notes

- A client that knows any handshake-era MCP version can connect and list
  tools; it no longer has to upgrade.
- Responses are not shaped per version: fields newer than the negotiated
  version (structured tool output, icons) are ones older clients ignore.
- Not covered: rejecting an unsupported `MCP-Protocol-Version` request header
  with 400 (2025-06-18 transport rule) and the `2026-07-28` stateless
  protocol. Both are possible follow-ups.
- Regression: all MCP e2e files
  (`tests/e2e/test_mcp_*.py tests/e2e/test_oauth_mcp*.py`): `129 passed, 3 skipped`.
