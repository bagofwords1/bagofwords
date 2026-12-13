# Feedback Loop — "can we set this in AI settings?" (deferred built-in tools)

PR #2103 defers rarely used built-in tools behind `search_tools`, on for every org, with only
a server-wide env kill switch (`BOW_DEFERRED_TOOLS=0`). The ask: make it an organization AI
setting, **off by default**, and not a lab feature. This loop checks that the setting exists
with those defaults, that it decides what the planner is offered, and that the env switch
still wins for the whole server.

## Design (validated)

- **Setting** — `defer_builtin_tools` in `backend/app/schemas/organization_settings_schema.py`
  (`value=False`, `is_lab=False`, `editable=True`), shown in AI settings → *Tools & MCP*
  (`frontend/pages/settings/ai_settings.vue`, `SECTIONS.tools`), label and description in
  `locales/{en,es,he}.json`.
- **Resolver** — `builtin_deferral_enabled(organization_settings)` in
  `backend/app/ai/tools/deferred_tools.py`:
  1. `BOW_DEFERRED_TOOLS` set to `0/false/no/off` → off, `1/true/yes/on` → on, for every org;
  2. otherwise the org's `defer_builtin_tools`;
  3. otherwise (no settings, unreadable) → off.
- **Policy** — `deferred_tool_names(..., enabled=...)` / `conditional_tool_names(..., enabled=...)`
  return nothing when `enabled` is False. The lists themselves are unchanged.
- **Agent** — `AgentV2._deferral_scope` reads the setting **once per run** and keeps it
  (`_builtin_deferral_enabled`), so the tool list stays the same for every step of a run even
  if an admin flips the setting meanwhile (stable prompt-cache prefix).

## Loop A — deterministic (no LLM, stubbed provider)

```bash
cd backend
export BOW_DATABASE_URL="sqlite:///db/app.db" TESTING=true
uv run pytest -q tests/unit/test_deferred_builtin_tools.py
uv run pytest -q -m e2e tests/e2e/test_forced_build_turn.py tests/e2e/rbac/test_mcp_tools_cap.py \
  tests/e2e/rbac/test_mcp_tools_run_scope.py tests/e2e/test_conditional_tool_checks.py -n 4
```

The e2e test `test_a_page_ask_answered_in_text_gets_one_build_only_call_and_the_page_is_built`
is parametrized on the setting, saved through the real `PUT /api/organization/settings`:

| `defer_builtin_tools` | tools on the forced build call |
|---|---|
| `False` (default) | `clarify`, `create_artifact`, `edit_artifact` (as before #2103) |
| `True` | `clarify`, `create_artifact` (`edit_artifact` waits for a page) |

**Before** (PR head `fdaf73a2`, app code only, new tests kept):

```
FAILED tests/e2e/test_forced_build_turn.py::test_a_page_ask_answered_in_text_gets_one_build_only_call_and_the_page_is_built[False-build_tools0]
1 failed, 1 passed
tests/unit/test_deferred_builtin_tools.py: ImportError (builtin_deferral_enabled does not exist)
```

The saved setting was ignored: deferral was on for every org.

**After:**

```
tests/unit/test_deferred_builtin_tools.py   67 passed
e2e (4 files above)                          47 passed
```

New unit tests: default is off and not lab; the org setting decides when the env is unset;
the env switch overrides every org (both directions); an org with the setting off sends every
tool with no `<more_tools>` block; the setting is read once per run.

Environment note: on a fresh sandbox `tests/e2e/test_forced_build_turn.py` fails (pages are
not saved) until `scripts/download-vendor-libs.sh` has run; this is the same with and
without the change.

## Loop B — UI (real stack, no LLM needed)

```bash
tools/agent/boot_stack.sh --dev
(cd backend && uv run python ../tools/agent/seed_org.py)
cd frontend && node ../tools/agent/ai_setting_shot.cjs after.png toggle
```

- Before: the *Tools & MCP* section has no such row
  (`media/pr/sharp-fermi-d98iyp/before.png`).
- After: "Defer rarely used tools" sits under *Tools max*, **off**, with no lab icon
  (`after-off.png`). Switching it on sends `PUT` → 200 (`after-on.png`), and
  `GET /api/organization/settings` returns `defer_builtin_tools: {value: true, is_lab: false}`.

## What this proves / regression notes

- Deferral is now an org decision, off unless an admin turns it on; the measured gains in
  `2026-12-12-deferred-builtin-tools.md` apply to orgs that turn it on.
- Existing orgs get today's pre-#2103 tool list after upgrade (nothing deferred) until they
  opt in.
- Flipping the setting changes the tool list from the next run on; an open conversation's
  prompt cache is rebuilt once.
