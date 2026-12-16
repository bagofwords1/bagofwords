# Feedback Loop — "raw JSON should support swagger / openapi.json"

The Custom API connector's tools were authored one by one in the visual builder
or as the connector's own endpoint array in "Advanced (raw JSON)". Pasting an
OpenAPI document there failed with "Must be a JSON array"
(`frontend/components/CustomAPIConnectionForm.vue`, `endpointsError`), and the
backend had no OpenAPI code at all. This loop builds and verifies **Import
OpenAPI**: load a spec (paste / file / URL), pick operations, and they land in
the builder as editable tools, with the spec's base URL, auth type and extra
headers offered as hints.

The live check imports **BOW's own FastAPI spec** (`/openapi.json`, turned on with
`swagger.enabled: true` in bow-config) and has **Claude Haiku 5.5** answer a
question that only the imported tools can answer.

## Design (validated)

| Piece | Where |
|---|---|
| Spec → candidate endpoints (JSON/YAML, OpenAPI 3.x + Swagger 2.0, internal `$ref`, `allOf`, `Optional[X]`, body flattening, names, base URL / auth hints) | `backend/app/services/openapi_import.py` |
| `POST /api/connections/custom-api/openapi-import` `{spec}` or `{url}` (read-only; same permission as `test-tool`) | `backend/app/routes/connection.py` |
| URL fetch: `pinned_async_client(Policy.ADMIN)`, 10 MB cap, redirects re-checked | `fetch_spec_text` |
| Typed errors `connection.openapi_invalid / _fetch_failed / _too_large` | `backend/app/errors/codes.py`, all 10 `locales/*.json` |
| Two-step panel (load → pick) | `frontend/components/OpenAPIImportPanel.vue` |
| Entry points + apply (append to builder, base URL / auth / headers) | `frontend/components/CustomAPIConnectionForm.vue` (`applyOpenAPIImport`) |

Conversion rules: an operation the client can't call correctly comes back
`supported=false` with a reason (non-JSON body, array root body, required
cookie, form-data) and is greyed out in the picker, never mangled. A JSON
object body becomes one `in: "body"` parameter per property, which matches how
`CustomApiClient._prepare_request` rebuilds the body. Body-field `required`
comes from the schema even when `requestBody.required` is unset, because the
client always sends a JSON object. FastAPI's generated ids
(`get_report_api_reports__report_id__get`) shorten to `get_report`. Write
methods keep `confirm` unset, so the connector's default (writes ask) still
applies. Secrets never come from a spec: only the auth *type*, the OAuth
endpoints and the header *names* carry over.

## Loop A — deterministic (no network, no LLM)

```bash
cd backend
BOW_DATABASE_URL=sqlite:///db/test.db TESTING=true uv run pytest \
  tests/unit/test_openapi_import.py tests/e2e/test_custom_api_openapi_import.py \
  tests/unit/test_custom_api_client.py tests/e2e/test_custom_api_tools.py --db=sqlite -q
```

- `tests/unit/test_openapi_import.py`: the contract is that every supported
  operation becomes a tool that `CustomApiClient.list_tools` lists and
  `call_tool` sends to the right place (path / query / JSON body). It also
  covers `$ref` and recursion, Swagger 2, names, auth hints, YAML ≡ JSON, and
  the guards for non-specs, YAML aliases and oversize input.
- `tests/e2e/test_custom_api_openapi_import.py`: the route for admins (JSON and
  YAML), and the import → save → refresh-tools round trip. A member without
  connection rights gets 403. Bad input gets a typed 400, including a
  cloud-metadata URL refused by egress.

Observed while building: the round-trip e2e **failed**
(`create["input_schema"].get("required") == None`). A body whose
`requestBody.required` was unset lost its schema-required fields, so the model
would have been allowed to omit `sku`. Fixed in `_body_params`; the test now
passes. Final run: **85 passed** (40 new + the existing Custom API client and tools suites).

## Loop B — live: BOW imports itself, Haiku 5.5 uses it

```bash
# config: a copy of bow-config.yaml with swagger.enabled: true
BOW_CONFIG_PATH=/abs/path/bow-config.swagger.yaml tools/agent/boot_stack.sh --dev
cd backend && uv run python ../tools/agent/seed_org.py
ANTHROPIC_API_KEY=… HAIKU_MODEL_ID=claude-haiku-5-5 uv run python ../tools/agent/setup_haiku_llm.py
# a BOW API key for the connection's bearer token (POST /api/api_keys), then:
BOW_SELF_API_KEY=… BOW_ORG_ID=… node ../tools/agent/openapi_import_ui.cjs <out>     # UI: import + save
uv run python ../tools/agent/openapi_import_live.py                               # LLM check
node ../tools/agent/openapi_import_ui_edge.cjs <out> [report_id]                   # edge cases + he
```

Secrets are passed through env vars only. The Anthropic key and the BOW API key
never reach the repo or the logs.

**UI (`openapi_import_ui.cjs`)**: loading `http://localhost:8000/openapi.json`
gives *BOW v0.0.642 · OpenAPI 3.1.0 · 897 operations (882 importable, 15
unsupported) · 68 tags · server http://localhost:8000 · Bearer token +
X-Organization-ID*. Four GETs are picked (`get_reports`, `get_report`,
`get_data_sources`, `get_user_profile`). The base URL, bearer auth and
`X-Organization-ID` header are applied, the token and org id filled in, and the
connection saves ("Connection created").

**LLM (`openapi_import_live.py`)**: it seeds two reports with a random marker,
creates an agent on the connection, and asks for the user's email and the
titles of the reports that contain the marker. **9/9 checks pass on 3 of 3
runs.** Run 2:

```
PASS tools discovered from imported endpoints — ['get_data_sources', 'get_report', 'get_reports', 'get_user_profile']
PASS run finished — HTTP 200 in 4.3s
PASS model is Claude Haiku 5.5 — claude-haiku-5-5
PASS agent called the imported get_user_profile tool
PASS agent called the imported get_reports tool      (arguments: {"search": "41bacc", "filter": "my"})
PASS no failed tool calls
PASS answer has the email (from /api/users/whoami)
PASS answer has both seeded report titles (from /api/reports)
```

**Edge cases (`openapi_import_ui_edge.cjs`)**: 10/10 checks pass.
- A non-spec shows the localized error.
- A pasted YAML Swagger 2.0 spec loads: its summary shows the
  `legacy.example/api` server, and the form-data operation is disabled.
- "All importable" picks only the importable operations.
- The `host+basePath` base URL, the API-key auth and the `X-Api-Key` header
  name are applied.
- On re-import, operations already in the builder show "Already added" and
  can't be picked twice.
- Hebrew renders RTL.

The first Hebrew shot showed paths reversed by bidi (`api/reports/`). Paths,
names, URLs and the paste box are now `dir="ltr"`, and the re-shot reads
`/api/reports`.

Evidence: `media/pr/compassionate-bell-zfvh3k/`, with `before-form.png`,
`after-2-loaded.png`, `after-4-picked.png`, `after-5-populated.png`,
`chat-haiku.png`, the `edge-*.png` set and `edge-4-picker-he.png`.

## Regression notes / limits

- External `$ref`s (other files or URLs) are not fetched. They become
  `{type: object}`, and a warning appears in the summary's "Notes from the spec".
- One parameter schema larger than 8 KB is reduced to its bare type, with a
  per-operation note.
- `yarn build` could not run beside the dev server in this sandbox ("Another
  Nuxt dev is already running"). The new component was compiled and exercised
  by the dev server in every UI step above.
