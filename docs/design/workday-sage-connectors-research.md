# Workday & Sage connectors — research

Status: research of 2026-12-16. The `workday` and `sage_intacct` connectors were
built from it — see `docs/feedback-loops/workday-sage-intacct-connectors.md` for
what shipped and what still needs a live tenant. Items marked
**[unverified]** came from third-party pages or search snippets, not a primary
doc we could open, and must be confirmed against a live tenant before coding.

## TL;DR

| | Recommended native path | Auth (system scope) | Vendor MCP | Ship order |
|---|---|---|---|---|
| **Workday** | WQL (ad-hoc SQL-like) + RaaS (customer reports) | OAuth refresh token (API Client for Integrations) bound to an ISU; Basic ISU for RaaS only | `https://{region}.agent.workday.com/mcp` — Extend Professional only | Native connector first; MCP preset cheap add-on |
| **Sage Intacct** | REST `services/core/query` + `services/core/model` | OAuth (refresh token; client_credentials+username [unverified]); XML sender-ID fallback | `https://mcp.intacct.com/mcp` — read-only, 4 tools | Native connector + MCP preset |
| Sage X3 / 200 / 50 / Accounting | X3 & 50: DB/ODBC; 200 & Accounting: per-user OAuth REST | mostly per-user | none official | Later / on demand |

Both vendors' MCP servers are **remote, pre-registered OAuth client (no DCR),
or bearer** — they fit our existing `McpPreset(auth="oauth_app")` shape with no
new runtime work. They are a fast "connector" story but not a replacement for a
catalog-indexed data source (no table catalog, generic tools, licence gating).

---

## 1. How this maps onto BOW

No Workday or Sage code exists today (`grep -ri workday|intacct|sage_` → nothing).

Connector shape is registry-driven — see `.agents/skills/add-connection-type/SKILL.md`.
Closest references:

- **NetSuite** (`backend/app/data_sources/clients/netsuite_client.py`) — SaaS query
  language over REST, limit/offset loop, catalog from metadata tables. WQL and
  Intacct `core/query` map onto this almost 1:1.
- **ServiceNow** (`servicenow_client.py`) — JSON query spec, mapped HTTP errors
  (401/403/429), `infer_schema_from_data`, per-instance delegated OAuth wired in
  `backend/app/services/connection_oauth_service.py:307`. Workday/Intacct
  per-user sign-in would be added the same way.
- **Salesforce** — several auth variants on one type (JWT / client_credentials / userpass).
- **MCP presets** — `MCP_PRESETS` in `backend/app/schemas/data_source_registry.py:3442`
  (monday, Notion, HubSpot, X…). `oauth_app` mode with editable `oauth_defaults`.

Touch points for a new native type: client, `configs.py` schemas, `REGISTRY`
entry with explicit `client_path`, read-only guard entry in
`backend/app/ai/code_execution/client_profiles.py` (WQL is not sqlglot-parseable
→ `nonparsing_sql` profile or a JSON-spec exemption like ServiceNow's), icon in
`frontend/components/DataSourceIcon.vue`, unit tests mocking HTTP.

**New pattern needed:** no current client stores a long-lived refresh token as a
*system* credential and exchanges it per connect. Workday refresh tokens can
**rotate** — we need a way
for a client to persist a rotated credential, or require "Non-Expiring Refresh
Tokens" on the Workday API client. Intacct REST refresh tokens also rotate.

---

## 2. Workday

### API surfaces

| Surface | Endpoint | Fit | Notes |
|---|---|---|---|
| **WQL** | `GET https://{host}/api/wql/v1/{tenant}/data?query=…&limit=&offset=` | **Best** | limit 0–10,000/page; GET ≤2,048-char query, POST ≤16,000; results cached ≤30 min, `offset=0` resets; >1M rows fails without `LIMIT`; 30-min timeout. Discovery: `/dataSources?search=`, `/dataSources/{id}/fields` [unverified]. Needs OAuth with **System** scope — Basic can't reach WQL. Some code uses `/ccx/api/wql/v1/…` [unverified which is canonical]. |
| **RaaS** | `https://{host}/ccx/service/customreport2/{tenant}/{owner}/{report}?format=json` | Good fallback | Customer builds an Advanced report, enables as web service, shares with ISU. Prompts = query params. Schema: `?xsds` → XSD. No pagination — whole report in one response; Workday sends nothing until built (use long read timeout + TCP keepalive). Rows under `Report_Entry`. |
| REST | `https://{host}/ccx/api/v1/{tenant}/workers` … | Weak | limit max 100 [unverified]; no calculated fields. |
| SOAP (WWS) | `https://{host}/ccx/service/{tenant}/{Service}/v45.0` | Skip | zeep; `Response_Filter.Page/Count`. |
| Prism Data Export | `https://{host}/api/prismAnalytics/v3/{tenant}/dataExport` | Skip | async CSV jobs, Prism licence. |

### Auth

- **ISU** (Integration System User) in an *Integration System Security Group
  (Unconstrained)*, domain Get permissions, *Activate Pending Security Policy
  Changes*. All data visibility = that ISU's security.
- **OAuth — Register API Client for Integrations**: scopes (functional areas;
  "System" for WQL), *Non-Expiring Refresh Tokens*, refresh token generated
  for the ISU. Token: `POST https://{host}/ccx/oauth2/{tenant}/token`,
  `grant_type=refresh_token`, client auth = HTTP Basic `client_id:secret`.
- **JWT bearer (ISU + x509)**: `grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer`,
  RS256 assertion `{"iss": client_id, "sub": isu, "aud": "wd", "exp": now+300}`
  — note `aud` is literally `"wd"` [unverified].
- **Basic** ISU user/pass — RaaS and SOAP only.
- **Per-user** (authorization code): authorize `https://{ui-host}/{tenant}/authorize`
  [unverified], same token URL.
- Host is a `*-services1.workday.com` API host (e.g. `wd2-impl-services1`), not
  the UI host. Customer copies it from *View API Clients*. Impl/sandbox tenants
  are separate tenants.
- Limits: 429 on guardrails; no published numeric rate limit (~10 req/s/tenant
  [unverified]).


Metabase, Steampipe, CloudQuery: no native connector — a native one is a
differentiator.

### MCP

- **Official Workday MCP** — `https://{us|eu|uk|ca|au|sg|in|jp}.agent.workday.com/mcp`
  (Cursor example includes `/{tenant}/mcp`). Authorization code with a
  pre-registered client: authorize `…/auth/authorize/<tenant>`, token
  `…/auth/oauth2/<tenant>/token`; Agent System User token; access 4 h, refresh
  30 d; no DCR. Wraps "Agent-Ready Tools" over REST/SOAP/WQL/RaaS (~275 read /
  54 write tools [unverified]). **Gated: "Extend Professionals only"**, EA → GA H2 2026.
  Docs: doc.workday.com …/external-agents/connect-an-external-agent-with-workday-mcp.html

### Proposed design (Workday)

- `type="workday"`, `category="services"`, `version="beta"`.
- Config: `host`, `tenant`, `raas_reports` (textarea, one URL per line),
  `wql_data_sources` (optional allow-list), `infer_schema_from_data`.
- Auth variants: `oauth_refresh` (client_id, client_secret, refresh_token —
  default, system), `jwt_bearer` (client_id, isu, private key PEM — system),
  `isu_basic` (RaaS only — system), later `oauth` per-user (scopes `user`).
- Catalog: WQL data sources + fields → tables; each RaaS report → a table
  (XSD, sample-row enrichment).
- `execute_query`: WQL text, or `{"report": "...", "prompts": {...}}` for RaaS.
  10k page loop with a row cap; POST when query > 2,048 chars.
- `system_prompt()` with WQL syntax notes (like NetSuite's SuiteQL block).
- MCP preset `workday` (oauth_app, per-region URL, editable tenant endpoints).

---

## 3. Sage

Sage is a family; only **Intacct** is a strong mid-market BI fit.

### Sage Intacct

| Surface | Details |
|---|---|
| **REST (preferred)** | Base `https://api.intacct.com/ia/api/v1`. Query `POST /services/core/query` `{object, fields, filters, filterExpression, orderBy, start (1-based), size ≤4000}`; stop when `ia::meta.next` null; count `ia::meta.totalCount`. Schema `GET /services/core/model?name=accounts-payable/bill`. Entity header `X-IA-API-Param-Entity`. Objects like `/objects/general-ledger/journal-entry`. |
| REST auth | `/oauth2/authorize` (code + PKCE, `offline_access`), `/oauth2/token` refresh (rotating). `client_credentials` + `username` appears in Sage's docs, but whether it reaches tenant data is [unverified]. Client created in Sage Developer Console. |
| **XML (fallback)** | `POST https://api.intacct.com/ia/xml/xmlgw.phtml`, dtd 3.0. `control{senderid,password}` + `login{userid,companyid,password[,locationid]}` → `getAPISession` → reuse `sessionid` at returned `endpoint`. `query` (filters, dotted relations, aggregates, orderby), pagesize ≤2000, `numremaining`; `lookup` / `inspect` for schema. Needs our **Web Services developer licence / sender ID** and each customer authorises it + creates a Web Services-only user. |
| Limits | Per-company concurrency (tier 1: 6/8 … tier 4: 15/20; overage billed); 15-min request timeout; keep pages ~1000. 429s and Cloudflare challenge pages seen in the wild. |
| Bulk | Data Delivery Service (`runDdsJob`) to S3/Drive — not for interactive use. |


MCP: **official Sage Intacct MCP** `https://mcp.intacct.com/mcp` (AI Gateway, GA
2026-05-28). OAuth with your own REST client id/secret (AI-enabled sender ID),
no DCR; bearer accepted; respects user role. **Read-only**, tools
`listAvailableModels`, `getModelDefinition`, `getModelHints`, `executeQuery`
[unverified names].

**Proposed:** `type="sage_intacct"`; config `company_id`, `entity` (optional),
`objects` allow-list; auth `oauth` (client id/secret + refresh token, system),
`xml_sender` (sender id/pw + company user/pw — needs our dev licence), per-user
`oauth` later. Catalog from `core/model`; `execute_query` takes a JSON spec
mirroring `core/query`; concurrency semaphore per company. Plus MCP preset
`sage_intacct` (oauth_app, `api.intacct.com/ia/api/v1/oauth2/*`).

### Other Sage products (later)

| Product | Access | Service account? | Note |
|---|---|---|---|
| X3 | GraphQL (Connected App client id/secret; on-prem `/xtrem/api` [unverified]), Syracuse REST, SOAP | partly | Mostly on-prem SQL Server/Oracle → our existing DB connectors are the practical path |
| 200 (UK) | REST `api.columbus.sage.com/uk/sage200…`, Sage ID OAuth (`id.sage.com`, audience `s200ukipd/sage200`), `X-Site`/`X-Company` + subscription key | no (per-user) | Professional on-prem → SQL Server |
| 50 | Local ODBC only | n/a | needs remote agent / on-prem worker |
| Accounting (Business Cloud) | REST v3.1, `X-Business` header; authorize `www.sageone.com/oauth2/auth/central?filter=apiv3.1`, token `oauth.accounting.sage.com/token` | no (per-user) | small business |

---

## 4. Open questions / risks

1. **Test tenants.** No container images. Need a Workday impl tenant (customer or
   partner) and a Sage Intacct sandbox + developer licence/sender ID. Unit tests
   can mock HTTP; integration tests need `integrations.json` credentials.
2. **Rotating refresh tokens** — needs a credential write-back path, or require
   non-expiring tokens (Workday option) and document it.
3. **PII / compensation.** Visibility = ISU / Intacct role. Form copy must push
   least-privilege domains; consider column masking defaults.
4. **Endpoint confirmations** — WQL `/dataSources` + `/ccx` prefix; Intacct
   client_credentials reachability; Workday per-user authorize URL; MCP tool lists.
5. **Which Sage customers ask for** — confirm Intacct is the real demand before
   any other Sage product.
