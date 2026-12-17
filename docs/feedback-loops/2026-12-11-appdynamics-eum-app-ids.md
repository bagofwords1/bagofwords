# Feedback Loop — "AppDynamics application '<id>' not found" for Browser (EUM) and Mobile apps

Date: 2026-12-11 · Branch: `claude/funny-allen-d5bdd1`
Evidence: `media/pr/appdynamics-eum-app-ids/`

Reported behavior: with the AppDynamics connector, every `metric_data` or
`metric_browse` query against a Browser (EUM) or Mobile app fails with
`AppDynamics application '<id>' not found. Visible: <APM apps…>`. This happens
for every way of naming the app. A direct Controller call with the same account,
`GET /controller/rest/applications/<id>/metric-data?...`, returns data, so the
claim being checked is that the connector blocks the call before it reaches the
Controller.

## Root cause (validated)

- `backend/app/data_sources/clients/appdynamics_client.py:478`: every table
  except `applications` resolves `spec["application"]` through `_resolve_apps`
  before any request is made.
- `_resolve_apps` (main: `appdynamics_client.py:588-601`) matches the value
  against `GET /controller/rest/applications` and raises `ValueError("... not
  found")` when nothing matches.
- `/rest/applications` lists **APM business applications only**. Browser and
  Mobile apps are separate Controller applications that never appear in that
  list, but their numeric IDs are valid on `/rest/applications/{id}/metric-data`
  and `/rest/applications/{id}/metrics`. So the guard rejects IDs the Controller
  would accept. Validated in Loops A–C: on main, the Controller only ever sees
  the list call and never the metric call.
- Secondary: `_get` (main: `:343-347`) rewrote every 404 into a generic message
  and dropped the Controller's response body, so the Controller's own reason
  never reached the caller.

Why some deployments appear to work (hypothesis, not validated here): where
EUM data is configured inside an APM business application, the
`End User Experience` branch sits under that APM app's metric tree. Its *name*
passes the list check. Standalone Browser and Mobile apps have no such path.

## Loop A — deterministic reproduction (no external services)

`backend/tests/unit/test_appdynamics_client.py`, section "applications the list
endpoint does not return". `requests` is mocked, and app `301` is a controller
app missing from the list.

```bash
cd backend && BOW_DATABASE_URL=sqlite:///db/app.db TESTING=true \
  uv run --extra dev pytest tests/unit/test_appdynamics_client.py -q
```

Before the fix (main client), 9 failed / 27 passed, for the reported reason:

```
E       ValueError: AppDynamics application '301' not found. Visible: retail-banking, mobile-banking
E       ValueError: AppDynamics application ' 301 ' not found. Visible: retail-banking, mobile-banking
E       ValueError: AppDynamics application '99999' not found. Visible: retail-banking, mobile-banking
```

Invariants the tests assert, rather than one scenario:
- An unlisted numeric ID (int, digit string, padded string) reaches
  `/rest/applications/<id>/metric-data` and `/metrics`, and the rows carry
  `application_id`.
- Listed apps still resolve through the list, including an APM app whose
  *name* is all digits (name wins over the numeric fallback).
- The Controller's own error body is surfaced, for example a 404 for an ID it
  doesn't know.
- Non-IDs (`"no-such-app"`, `"301abc"`, `True`, `"-3"`) are still rejected
  locally, with no Controller call and a hint to use the numeric ID.

## Loop B — real HTTP against the mock Controller

`tools/appdynamics/mock_controller.py` now also serves a Browser app (`301`) and
a Mobile app (`302`). Like a real Controller, `/rest/applications` doesn't list
them, but the metric endpoints accept their numeric IDs. An unknown ID gets a
404 with `{"error": "Invalid application id <id> is specified"}`.

```bash
cd tools/appdynamics && uv run --project ../../backend uvicorn mock_controller:app --port 8090 &
cd backend && BOW_DATABASE_URL=sqlite:///db/app.db TESTING=true \
  uv run python ../docs/feedback-loops/2026-12-11-appdynamics-eum-app-ids.verify.py
```

| Check | main | fix |
|---|---|---|
| Browser app by numeric ID: `metric_data` rollup | FAIL `'301' not found` | PASS (rows=1) |
| Browser app by ID string: `metric_browse` | FAIL `'301' not found` | PASS (rows=2) |
| Mobile app by numeric ID: wildcard `metric_data` | FAIL `'302' not found` | PASS (rows=60) |
| APM app by name (unchanged) | PASS | PASS |
| APM estate span, no `application` (unchanged) | PASS | PASS |
| Unknown ID surfaces the Controller's error | FAIL (local `not found`) | PASS (`... Controller response: {"error":"Invalid application id 999999 is specified"}`) |
| Unlisted name gets the numeric-ID hint | FAIL | PASS |
| **Total** | **2/7** | **7/7** |

## Loop C — the full agent pipeline (stack + stub LLM)

The real Anthropic key in this sandbox had no credit (`credit balance is too
low`), so the planner is the scripted `tools/agent/stub_llm_appdynamics_eum.py`.
Everything else is real: the stored AppDynamics connection, the planner,
`create_data`, codegen and sandboxed execution of the generated code, and the
mock Controller. The stub reads the agent ID from the planner prompt, and its
`/stats` endpoint confirms the codegen prompt carried the new Browser/Mobile
guidance (`codegen_saw_numeric_id_guidance: true`).

```bash
export BOW_ENCRYPTION_KEY=<a Fernet key>   # pin it: before/after legs restart the backend
tools/agent/boot_stack.sh --dev
cd backend && uv run python ../tools/agent/seed_org.py
uv run python ../tools/agent/stub_llm_appdynamics_eum.py &        # STUB_APP_ID / STUB_METRIC_PATH to vary
uv run python ../tools/agent/setup_stub_llm.py
uv run python ../docs/feedback-loops/2026-12-11-appdynamics-eum-app-ids.agent.py
```

Prompt: *"In AppDynamics, our browser (EUM) app has application ID 301. What was
its average End User Response Time (ms) over the last hour?"* The authority is
the mock Controller's access log for that run:

| | main client | fix |
|---|---|---|
| `create_data` | error: `AppDynamics application '301' not found. Visible: retail-banking, mobile-banking` | success, 1 row |
| Controller calls | `GET /rest/applications` 200 only | `GET /rest/applications` 200, `GET /rest/applications/301/metric-data` 200 |
| Answer | "The query failed: … not found" | "App 301: average End User Response Time (ms) over the last hour was 1809.3 (min 1416.2, max 2255.1)." |
| Result line | `RESULT: FAIL` | `RESULT: PASS` |

Same flow for the Mobile app (`STUB_APP_ID=302`,
`STUB_METRIC_PATH="Mobile|Apps|Android|com.example.wallet|Network Requests per Minute"`):
`RESULT: PASS`, with one `GET /rest/applications/302/metric-data` 200.

Screenshots: `before-agent-not-found.png` and `after-agent-eum-metric.png`.

## The fix

`backend/app/data_sources/clients/appdynamics_client.py`:
- `_resolve_apps`: listed ID or name → resolved through the APM list, as
  before. Otherwise a positive integer (int or digit string, whitespace
  trimmed, booleans excluded) → `{"id": <id>, "name": "<id>"}`, sent to the
  Controller as-is. Anything else → `ValueError` naming the visible APM apps
  (capped at `SUMMARY_APP_LIMIT`, with "+N more") and telling the caller to use
  the numeric ID for Browser/Mobile apps.
- `_get`: a 404 now includes the Controller's response body. Other non-200
  codes already did.
- `metric_data` and `metric_browse` rows carry `application_id`. For an
  unlisted app, `application_name` is only the bare ID. The catalog lists the
  column.
- `system_prompt`: `applications` covers APM only, so query Browser/Mobile apps
  by numeric ID, under the `End User Experience|…` / `Mobile|…` roots, and
  spanning all applications doesn't include them.

`backend/app/ai/code_execution/client_profiles.py`: the two `file:line`
citations for this client were moved to their new lines.

## What this proves / regression notes

- The guard, not the Controller or permissions, blocked these apps. With it
  relaxed for numeric IDs, both Browser and Mobile metrics flow end to end, and
  APM lookups by name and estate-wide queries behave exactly as before.
- Not covered: Browser/Mobile *names* and app keys still don't resolve. There's
  no supported public REST list of EUM apps; the UI's `restui` endpoints are
  deliberately avoided (module docstring). Spanning all apps likewise doesn't
  include them.
- Wider suites (`test_query_params`, `test_client_classification`,
  `test_connector_egress`, `test_sql_guard_dialects`, …): 170 pre-existing
  failures/errors in this sandbox (for example `libodbc.so.2` missing). The set
  is identical with the change stashed, and none mention AppDynamics.
- Ruff: no new findings. The remaining `UP045` hits are on pre-existing lines.
- Sandbox gotcha: without a pinned `BOW_ENCRYPTION_KEY`, the backend generates
  a random key per boot, so after a before/after restart every stored
  credential fails to decrypt (`Failed to decrypt credentials for provider`).
