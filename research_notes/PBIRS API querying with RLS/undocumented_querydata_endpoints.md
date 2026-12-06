# Undocumented / internal PBIRS "explore" endpoints (modelsAndExploration, conceptualschema, querydata)

State as of December 2026. Labels used on every claim: **[documented]** = Microsoft docs or Microsoft-published source code; **[community-observed]** = forum posts, third-party code, security advisories; **[inferred]** = my reasoning from the above.

Access caveat for the report writer: community.fabric.microsoft.com returned HTTP 403 to direct fetches, so every Fabric-community item below is known only from search-result excerpts, not from reading the full thread. Those are marked "(search excerpt only)". The Microsoft load-test repo and the two decoder repos were cloned and read directly.

## 1. What are the internal endpoints (paths, methods, sequence)?

### Takeaway
The best primary source is Microsoft's own open-source load-test harness, which replays exactly three calls against `http://<server>/powerbi/api/explore/reports/{reportId}/...`: GET `modelsAndExploration`, POST `conceptualSchema`, POST `querydata`. The confirmed base path is root-level `/powerbi/...`, not `/reports/powerbi/...`; no source confirmed an export or session endpoint.

### Cited Findings
- **[documented - Microsoft source code]** Microsoft's Reporting-Services-LoadTest defines the three endpoint suffixes `"/{0}/modelsAndExploration"`, `"/{0}/conceptualSchema"`, `"/{0}/querydata"` where `{0}` is `report.Id` (the catalog item GUID of the PowerBIReport), appended to a configured `PowerBIUrl`. — [PowerBIClient.cs](https://github.com/microsoft/Reporting-Services-LoadTest/blob/master/src/RSLoad/Client/PowerBIClient.cs)
- **[documented - Microsoft source code]** The configured base is `http://localhost/powerbi/api/explore/reports` (sample config) alongside a separate `ReportPortalUrl` of `http://localhost/reports`; the constant is `PbiEndpoint = "powerbi/api/explore/reports"`. So the explore API sits under a root-level `/powerbi` virtual directory, a sibling of `/reports`, not beneath it. — [RSTest.Common.ReportServer.dll.Config](https://github.com/microsoft/Reporting-Services-LoadTest/blob/master/src/RSLoad/RSTest.Common.ReportServer.dll.Config); [SharedConstants.cs](https://github.com/microsoft/Reporting-Services-LoadTest/blob/master/src/RSLoad/ContentManager/Config/SharedConstants.cs)
- **[documented - Microsoft source code]** Call sequence and methods in that harness: (1) `GET .../{id}/modelsAndExploration` and read `json["models"][0]["id"]` as the model id; (2) `POST .../{id}/conceptualSchema` with `Content-Type: application/json` and body `{ modelIds: [ <modelId> ] }`; (3) for each captured payload, `POST .../{id}/querydata` with `Content-Type: application/json`, after overwriting the payload's `modelId` with the freshly obtained one. — [PowerBIClient.cs](https://github.com/microsoft/Reporting-Services-LoadTest/blob/master/src/RSLoad/Client/PowerBIClient.cs)
- **[documented - Microsoft source code]** The report GUID is obtained through the documented portal OData API (`CatalogItemByPath(report)` cast to `PowerBIReport`), i.e. the documented REST API gives the id that the undocumented API needs. — [PowerBIActions.cs](https://github.com/microsoft/Reporting-Services-LoadTest/blob/master/src/RSLoad/Actions/PowerBI/PowerBIActions.cs)
- **[documented - Microsoft source code]** Microsoft's onboarding doc tells testers to capture the portal's `querydata` request bodies with Fiddler and save them as JSON to replay, which confirms the browser issues these same requests. — [docs/OnboardPbi.md](https://github.com/microsoft/Reporting-Services-LoadTest/blob/master/docs/OnboardPbi.md)
- **[community-observed]** (search excerpt only) A PBIRS admin traced slow report loads to the portal call `/powerbi/api/explore/reports/{report id}/querydata` (about 40 s before interaction); the cause was a Windows-auth error for the service account in the RSPortal log. Thread dated late 2022. — [Fabric community: Slow On-Premise Report Server Performance](https://community.fabric.microsoft.com/t5/Report-Server/Slow-On-Premise-Report-Server-Performance-powerbi-api-explore/m-p/2945147)
- **[community-observed]** (search excerpt only) A user found, via browser F12 tools on Report Server, the path `/powerbi/api/explore/reports/{report id}/modelsAndExploration` with a `preferReadOnlySession` query parameter, and wanted to use it to read model metadata. Thread dated 2022. — [Fabric community: API exploration - How to get model metadata](https://community.fabric.microsoft.com/t5/Report-Server/API-exploration-How-to-get-model-metadata/m-p/2445842)
- **[community-observed]** A 2021 security advisory against PBIRS 15.0.1107.146 shows two more URL families: `/powerbi/api/explore/resourcePackageItem/{id}/RegisteredResources/<file>` (serves resources packaged in the .pbix) and `/Reports/api/v2.0/PowerBIReports(Path=...)/Model.Upload` (portal upload). Captured requests carried headers `ActivityId`, `RequestId`, `X-PowerBI-ResourceKey`, `X-SSRS-ClientSessionId`. — [Compass Security CSNC-2022-007](https://compass-security.com/fileadmin/Research/Advisories/2022_10_CSNC-2022-007-PowerBI_CSRF_XSS.txt)
- **[community-observed]** (search excerpt only) A 2019 forum post said the modelsAndExploration path used by the load-test project failed on the poster's on-premises server and they could not find an equivalent returning the model id. This conflicts with the repo code and the 2022 F12 observation; the excerpt suggests the poster may have tried it under the `/reports/api/v2.0` base. Unresolved. — [Fabric community: Reporting Services LoadTest project for PBIRS](https://community.fabric.microsoft.com/t5/Report-Server/Reporting-Services-LoadTest-project-for-PBIRS/td-p/781631)
- **[community-observed, Power BI Service, shared naming only]** The publish-to-web equivalents are `GET {cluster}/public/reports/{resourceKey}/modelsAndExploration?preferReadOnlySession=true`, `POST {cluster}/public/reports/conceptualschema` (body `{"modelIds":[<id>]}`), `POST {cluster}/public/reports/querydata?synchronous=true`. Same three operation names and same `modelIds` body as PBIRS. — [grav3m1nd-byte/powerbi_public_extract](https://github.com/grav3m1nd-byte/powerbi_public_extract)

### Inferences
- **[inferred]** Exact PBIRS paths: `GET /powerbi/api/explore/reports/{reportGuid}/modelsAndExploration?preferReadOnlySession=true`, `POST /powerbi/api/explore/reports/{reportGuid}/conceptualschema`, `POST /powerbi/api/explore/reports/{reportGuid}/querydata`. The load-test code spells it `conceptualSchema`; the service spells it lowercase; ASP.NET routing is normally case-insensitive, so both likely work.
- **[inferred]** The candidate `/reports/powerbi/api/explore/...` is probably wrong: `/reports/powerbi/<path>` is the browser-facing viewer page URL, while API calls go to the separately reserved `/powerbi` application. Servers with a customised virtual directory or reverse proxy must expose `/powerbi` too.
- **[inferred]** `modelsAndExploration` returns both the model list (id) and the report "exploration" (pages, visual containers, each visual's stored query), as it does in the service per the powerbi_public_extract docstring. For PBIRS only `models[0].id` is confirmed by code.

### Gaps
- No HAR capture, nginx/WAF rule, JMeter or k6 script with PBIRS explore paths was found. GitHub code search (`gh search code`) for `"api/explore/reports" querydata` and `powerbi/api/explore/reports conceptualschema` returned zero hits (search may have been unauthenticated/limited).
- No source showed per-version path differences. All path evidence spans roughly 2017 (repo) to 2022 (forum, advisory). Nothing found for the January 2025 or January 2026 builds; needs a live HAR capture to confirm.
- No evidence found for `/reports/api/v2.0/PowerBIReports(...)/...` session endpoints used for querying, nor for any `exportdata` endpoint.
- Query-string parameters on `querydata` for PBIRS (the service uses `?synchronous=true`) are unconfirmed.

## 2. querydata request body and DSR response format; public decoders

### Takeaway
PBIRS `querydata` takes the same `SemanticQueryDataShapeCommand` JSON as the Power BI Service, confirmed by 35 real PBIRS request bodies shipped in Microsoft's load-test repo. The response format (DSR) is undocumented by Microsoft; its encoding is known only from publish-to-web scrapers, and that it is identical on PBIRS is an inference.

### Cited Findings
- **[documented - Microsoft source code, PBIRS]** A real PBIRS request body: `{"queries":[{"Query":{"Commands":[{"SemanticQueryDataShapeCommand":{"Query":{"Version":2,"From":[{"Name":"s","Entity":"Sales Territory"}],"Select":[{"Column":{"Expression":{"SourceRef":{"Source":"s"}},"Property":"Sales Territory Country"},"Name":"Sales Territory.Sales Territory Country"}, ...]},"Binding":{"Primary":{"Groupings":[{"Projections":[0]}]},"DataReduction":{"DataVolume":4,"Primary":{"Top":{}}},"Version":1}}}]}}], "modelId":"970245720"}`. — [query_1.json](https://github.com/microsoft/Reporting-Services-LoadTest/blob/master/src/RSLoad/ContentManager/RuntimeResources/PowerBI/Queries/AdventureWorks_Sales/query_1.json)
- **[documented - Microsoft source code, PBIRS]** Some of those captured bodies also carry a duplicate legacy top-level array `semanticQueryDataShapeCommands` next to `queries` (8 of 35 files), which shows the envelope changed over time and old clients sent both. Keys observed across the 35 payloads: `Version, From, Select, OrderBy, Binding, Primary, Secondary, Groupings, Projections, Subtotal, DataReduction, DataVolume, Top, Bottom, Sample, Window, Count, Column, Measure, Aggregation, Function, Hierarchy, HierarchyLevel, Level, PropertyVariationSource, IncludeEmptyGroups, modelId`. None of them contain `Where`, `ApplicationContext` or `cancelQueries` (the captures are old and unfiltered). — [Queries folder](https://github.com/microsoft/Reporting-Services-LoadTest/tree/master/src/RSLoad/ContentManager/RuntimeResources/PowerBI/Queries)
- **[documented - Microsoft source code, PBIRS]** `modelId` in the body must match the id returned by `modelsAndExploration` for that report at that time; the harness rewrites it on every run. — [PowerBIClient.cs](https://github.com/microsoft/Reporting-Services-LoadTest/blob/master/src/RSLoad/Client/PowerBIClient.cs)
- **[community-observed, Service]** Modern service envelope: `{"queries":[{"Query":<query>,"ApplicationContext":{...}}],"cancelQueries":[],"modelId":<modelId>}`, with the query at `queries[0].Query.Commands[0].SemanticQueryDataShapeCommand` holding `Query` (`Version`, `From`, `Select`, `Where`) plus `Binding`. — [powerbi_public_extract](https://github.com/grav3m1nd-byte/powerbi_public_extract); [powerbi-extract README](https://github.com/cameronaaron/powerbi-extract)
- **[community-observed, Service]** DSR row encoding: rows are at `results[0].result.data.dsr.DS[0].PH[0].DM0`; column names come from `results[0].result.data.descriptor.Select`; each row is encoded against the current schema `S`; values not covered by bitmasks arrive in order in `C`; bit i of `R` means "repeat field i from the previous row"; bit i of `Ø` means field i is null; integer values of dictionary-encoded fields (schema entry has `DN`) index into `DS[0].ValueDicts`. — [powerbi-extract dsr_parser.py](https://github.com/cameronaaron/powerbi-extract); [svavassori gist](https://gist.github.com/svavassori/3319ff9d7e16a8788665ca59a5a04889)
- **[community-observed, Service]** The format has edge cases: mid-stream schema changes, subtotal-only null slots in `descriptor.Select`, restart tokens for paging through windowed results, and detail data sometimes in `DM1` rather than `DM0`. One decoder rejects any `dsr` version other than 2. — [powerbi-extract](https://github.com/cameronaaron/powerbi-extract); [svavassori gist comments](https://gist.github.com/svavassori/3319ff9d7e16a8788665ca59a5a04889); [timgentry gist](https://gist.github.com/timgentry/580288e3b9050b548917e937da78b3ff)
- **[community-observed]** The format has no published name or schema; a gist author asked "Is there a name for this schema?" and the reply was that none is known. — [timgentry gist](https://gist.github.com/timgentry/580288e3b9050b548917e937da78b3ff)

Decoder / scraper projects (all target the Power BI Service publish-to-web endpoint, none target PBIRS):
- Python, full client + DSR parser, AGPL-3.0-or-later (licence matters if code is reused in a network service) — [cameronaaron/powerbi-extract](https://github.com/cameronaaron/powerbi-extract)
- Python single-file tool: schema, visuals, query builder, pagination, HAR replay — [grav3m1nd-byte/powerbi_public_extract](https://github.com/grav3m1nd-byte/powerbi_public_extract)
- Python gist, querydata JSON to CSV (handles `R`, `Ø`, `DN`/`ValueDicts`; DM0 only; no licence stated) — [svavassori gist](https://gist.github.com/svavassori/3319ff9d7e16a8788665ca59a5a04889)
- Ruby gist, querydata JSON to CSV — [timgentry gist](https://gist.github.com/timgentry/580288e3b9050b548917e937da78b3ff)
- JavaScript gist, parse querydata responses — [derhuerst gist](https://gist.github.com/derhuerst/776d3943a600d6f6c30f6bf2440a025c)
- Python gist — [dankkom gist](https://gist.github.com/dankkom/23de99951539a52192afce8109a4045a)
- Fiddler extension that decodes Power BI traffic (older tile/DataShapes payload shape, not the compact DSR) — [jongio/PowerBIFiddler](https://awesome.ecosyste.ms/projects/github.com%2Fjongio%2Fpowerbifiddler)

### Inferences
- **[inferred]** The PBIRS response is the same DSR family, because the PBIRS viewer is the same Power BI web client and the request format is demonstrably identical. But PBIRS ships a client several months behind the service, and old PBIRS builds may return an older response shape (the PowerBIFiddler `DataShapes`/`PrimaryHierarchy` form). A decoder must be validated against the target PBIRS build.
- **[inferred]** `DataReduction` (`Top`, `Window{Count}`, `Sample`, `Bottom`) caps rows per response; fetching everything requires the restart-token paging loop the scrapers implement.

### Gaps
- No captured PBIRS `querydata` response was found anywhere; Microsoft's harness discards the response body. DSR on PBIRS is unverified.
- No Microsoft specification of the semantic query language or DSR exists publicly as far as searches showed.
- Whether current PBIRS requires `ApplicationContext` (dataset/report ids) or accepts the minimal 2017-style body is unknown.

## 3. Can querydata take raw DAX? Is there any internal DAX endpoint?

### Takeaway
No evidence was found that any PBIRS HTTP endpoint accepts a raw DAX query; all observed traffic is the semantic (data-shape) query, which the server translates to DAX.

### Cited Findings
- **[documented - Microsoft source code]** Every one of the 35 PBIRS payloads Microsoft captured is a `SemanticQueryDataShapeCommand`; there is no DAX text in any of them and the harness has no other query endpoint. — [Queries folder](https://github.com/microsoft/Reporting-Services-LoadTest/tree/master/src/RSLoad/ContentManager/RuntimeResources/PowerBI/Queries)
- **[documented, Service only]** DAX-over-REST exists only in the cloud: `Datasets - Execute Queries` and `Execute DAX Queries`. These are Power BI Service APIs, not PBIRS. — [Execute Queries](https://learn.microsoft.com/en-us/rest/api/power-bi/datasets/execute-queries); [Execute DAX Queries In Group](https://learn.microsoft.com/en-us/rest/api/power-bi/datasets/execute-dax-queries-in-group)
- **[community-observed]** (search excerpt only) The published PBIRS REST API (Swagger) has no method returning model metadata, let alone query execution. — [Fabric community: API exploration](https://community.fabric.microsoft.com/t5/Report-Server/API-exploration-How-to-get-model-metadata/m-p/2445842)

### Inferences
- **[inferred]** An NL-to-query agent would have to emit semantic-query JSON (entities, columns, measures, aggregations, filters), not DAX. That limits it to what a visual can express: group-by, aggregations, filters, top-N, sort.
- **[inferred, unverified recollection]** The Power BI client is known to send report-level ("extension") measures inside the semantic query as DAX expression strings (an `Extension` block with `Entities`/`Measures`/`Expression`). If PBIRS honours that block it would be a back door to arbitrary DAX scalar expressions. A targeted search found no public source documenting this, so treat it as a hypothesis to test in a HAR capture of a live-connection report with a report-level measure.

### Gaps
- No source confirms or rules out the `Extension` measure mechanism on PBIRS.
- No evidence about whether the embedded Analysis Services instance behind PBIRS is reachable over XMLA for imported models (out of scope here; no source found).

## 4. Does conceptualschema return the full model schema, and does it reflect RLS/OLS?

### Takeaway
`conceptualschema` returns the model's entities and properties (the field list the viewer needs), but no source describes its PBIRS response in detail, and nothing was found on whether it is trimmed by RLS/OLS.

### Cited Findings
- **[documented - Microsoft source code]** PBIRS request: `POST /powerbi/api/explore/reports/{id}/conceptualSchema`, JSON body `{ modelIds: [ <modelId> ] }`. The harness ignores the response. — [PowerBIClient.cs](https://github.com/microsoft/Reporting-Services-LoadTest/blob/master/src/RSLoad/Client/PowerBIClient.cs)
- **[community-observed, Service]** In the service, schema comes back either inline in `modelsAndExploration` (`tables`/`columns` form) or from `conceptualschema` (`entities`/`properties` form); the scraper author notes "the response shape drifts across versions" and that visuals alone reveal only the columns they use, whereas conceptualschema gives "the full table/column list". — [powerbi_public_extract](https://github.com/grav3m1nd-byte/powerbi_public_extract)
- **[documented]** RLS on PBIRS filters rows only: "If a user has access to a particular row of data, they can see all the columns of data for that row." So RLS by design does not alter schema. — [Microsoft Learn: RLS in Power BI Report Server](https://learn.microsoft.com/en-us/power-bi/report-server/row-level-security-report-server)
- **[community-observed]** (search excerpt only) A user wanted `modelsAndExploration` for measures/model documentation; responders pointed out it is internal and undocumented. — [Fabric community: API exploration](https://community.fabric.microsoft.com/t5/Report-Server/API-exploration-How-to-get-model-metadata/m-p/2445842)

### Inferences
- **[inferred]** The schema response should be the same for all users of an imported model with RLS, since RLS is row-only. For live connections to SSAS with object-level security the schema is presumably built under the viewer's identity and so would be trimmed, but no source confirms this.
- **[inferred]** Hidden flags, measures, data types and relationships are likely present (the viewer needs them for field lists and query generation), but only table and column names are confirmed by third-party code.

### Gaps
- No public sample of a PBIRS conceptualschema response. Presence of measures, hidden flags, relationships, DAX expressions: unverified.
- OLS behaviour on PBIRS: no source found.

## 5. Authentication, XSRF, headers, and whether a backend caller gets the user's RLS

### Takeaway
Microsoft's own harness calls all three explore endpoints with nothing but Windows credentials (NTLM/Negotiate) and `Content-Type: application/json`: no cookies, no XSRF header, no session headers. RLS is evaluated on the authenticated caller's identity, so a backend authenticating as (or delegating for) a user should get that user's rows, though no source states this explicitly for the explore API.

### Cited Findings
- **[documented - Microsoft source code]** Explore calls are made with `req.Credentials = credentials` and `AuthenticationLevel.MutualAuthRequested`, with no cookie container and no extra headers; POSTs set only `ContentType = "application/json"`. — [PowerBIClient.cs](https://github.com/microsoft/Reporting-Services-LoadTest/blob/master/src/RSLoad/Client/PowerBIClient.cs)
- **[documented - Microsoft source code]** By contrast, the same repo's portal REST client does implement XSRF: it GETs `{portalUrl}/me` to obtain an `XSRF-TOKEN` cookie, URL-decodes it and sends it as header `X-XSRF-Token` on portal API writes. So XSRF belonged to `/reports/api/...`, not to the `/powerbi/api/explore` calls in this harness. — [ContextFactory.cs](https://github.com/microsoft/Reporting-Services-LoadTest/blob/master/src/RSAccessor/ContextFactory.cs)
- **[community-observed]** (search excerpt only) Forum reports say the `XSRF-TOKEN` cookie held the literal value `deprecated` in a 2019 thread and a 2021 release, and was absent/empty in the May 2022 build. — [Fabric community: Get SQL Server Data from PBIRS REST API](https://community.fabric.microsoft.com/t5/Report-Server/Get-SQL-Server-Data-from-Power-BI-Report-Server-s-Rest-API/m-p/4404490); [Fabric community: May 2022 version PBIRS changing datasource issue](https://community.fabric.microsoft.com/t5/Report-Server/May-2022-version-PBIRS-changing-datasource-issue/td-p/2561895)
- **[community-observed]** PBIRS 15.0.1107.146 did not validate anti-CSRF tokens on `/Reports/api/v2.0/PowerBIReports(...)/Model.Upload` (CVE-2021-41372); fixed in 15.0.1107.165 (KB5007903). Browser requests in the advisory carried `ActivityId`, `RequestId`, `X-PowerBI-ResourceKey`, `X-SSRS-ClientSessionId`, none identified as a security token. — [Compass Security CSNC-2022-007](https://compass-security.com/fileadmin/Research/Advisories/2022_10_CSNC-2022-007-PowerBI_CSRF_XSS.txt)
- **[community-observed]** (search excerpt only) "The on-prem report server does not require or support the use of tokens for authentication. They use NTLM/Kerberos auth by default." Python users reach PBIRS with `requests_ntlm` / `HttpNtlmAuth`. — [Fabric community: API exploration](https://community.fabric.microsoft.com/t5/Report-Server/API-exploration-How-to-get-model-metadata/m-p/2445842)
- **[documented]** In PBIRS, `username()` and `userprincipalname()` both return the viewer's UPN (or the custom-auth username format). Imported and stored-credential DirectQuery models apply RLS roles managed on the server; "RLS isn't respected if your DirectQuery connection uses integrated authentication for report readers"; live connections to Analysis Services are secured in the SSAS model. — [Microsoft Learn: RLS in Power BI Report Server](https://learn.microsoft.com/en-us/power-bi/report-server/row-level-security-report-server)
- **[documented]** "Role assignments through group memberships are only supported when the Power BI Report Server is configured to run with NTLM or Kerberos authentication"; and "Report authors don't have access to view the report data in Power BI Report Server until they've assigned themselves roles". — [Microsoft Learn: RLS in Power BI Report Server](https://learn.microsoft.com/en-us/power-bi/report-server/row-level-security-report-server)
- **[community-observed]** (search excerpt only) On the January 2026 build (15.0.1120.x) a user with no RLS role gets a 401-driven reload loop in the viewer instead of an error; Microsoft's changelog lists a fix for RLS reports "stuck spinning", which some users say did not resolve it. A backend caller should expect 401/403 from the explore API for users with no role. — [Fabric community: Power BI RS January 2026 Reports Using RLS Enter Infinite Reload](https://community.fabric.microsoft.com/t5/Report-Server/Power-BI-RS-January-2026-Reports-Using-RLS-Enter-Infinite-Reload/td-p/5127150); [PBIRS changelog](https://learn.microsoft.com/en-us/power-bi/report-server/changelog)
- **[community-observed]** (search excerpt only) For live SSAS connections, RLS needs the data source set to "As the user viewing the report" plus working Kerberos (SPNs, constrained delegation); mismatched EffectiveUserName is a common failure. — [Fabric community: Row Level Security SSAS Report Server](https://community.fabric.microsoft.com/t5/Report-Server/Row-Level-Security-SSAS-Report-Server/m-p/4836192)

### Inferences
- **[inferred]** Identity for RLS = whoever authenticates the HTTP request. A backend that authenticates with a user's own credentials, or with a Kerberos ticket obtained through constrained delegation / S4U2Proxy for that user to the PBIRS HTTP SPN, should receive that user's RLS-filtered data, exactly as the browser does. A backend using a single service account gets the service account's rows only; there is no evidence of an impersonation parameter on the explore API.
- **[inferred]** For live-connection reports a backend-delegated call adds a hop (backend to PBIRS to SSAS), so delegation must be allowed along the whole chain.
- **[inferred]** XSRF is probably not required on explore POSTs in old builds (Microsoft's harness omits it), but that code is from about 2017 and the CSRF hardening after CVE-2021-41372 may have changed things. A replay client should mirror the browser: keep a cookie jar, hit the portal first, echo any `XSRF-TOKEN` cookie as `X-XSRF-TOKEN`, and send `ActivityId`/`RequestId` GUIDs.

### Gaps
- No source states outright that explore-API calls evaluate RLS under the HTTP caller; it follows from the documented RLS model and from the viewer being a plain same-origin client.
- Whether current builds (2025, 2026) enforce XSRF or session headers on `/powerbi/api/explore` is unverified; needs a HAR capture.
- Behaviour under PBIRS custom (forms) authentication or behind Entra Application Proxy: not researched.

## 6. Export data / Show data on PBIRS: endpoint, limits, callability

### Takeaway
PBIRS visual export is CSV only and capped at 30,000 rows per community reports citing the product group; no distinct export endpoint was found, and one trace suggests export is driven by further `querydata` calls with the file assembled in the browser.

### Cited Findings
- **[community-observed]** (search excerpt only) PBIRS export from a visual is limited to 30,000 rows and to .csv, versus 150,000 in the service; forum staff attribute this to confirmation from the product group. — [Fabric community: What is the Export data row count limit for PBIRS](https://community.fabric.microsoft.com/t5/Report-Server/What-is-the-Export-data-row-count-limit-for-Power-BI-Report/m-p/397259)
- **[community-observed]** (search excerpt only) A user states PBIRS does not support exporting "Underlying data"; publishing a report set to allow summarized and underlying export caused errors on Report Server. — [Fabric community: Export data](https://community.fabric.microsoft.com/t5/Desktop/Export-data/m-p/923205)
- **[community-observed]** (search excerpt only) Clicking Export Data on a grid in PBIRS produced several successful `querydata` calls followed by a failing request; in another thread the failure was the browser fetching `filesaver.min.js`, i.e. the CSV is saved client-side. — [Fabric community: Export data to Excel not working in Report Server](https://community.fabric.microsoft.com/t5/Report-Server/Export-data-to-Excel-not-working-in-Report-Server/m-p/399135)
- **[documented, Service]** The service-side limits (150,000 rows to .xlsx, 30,000 to .csv) are documented for the Power BI Service. — [Microsoft Learn: Export data from a visual](https://learn.microsoft.com/en-us/power-bi/consumer/end-user-export)

### Inferences
- **[inferred]** On PBIRS "export" is most likely just `querydata` with a larger `DataReduction` window, converted to CSV in the browser, so a backend client can obtain the same rows by calling `querydata` and decoding DSR; there is probably no separate callable export endpoint.
- **[inferred]** "Show data" / "Show as a table" are also client features over `querydata`.

### Gaps
- No Microsoft documentation page stating PBIRS-specific export limits was retrieved. The 30k figure is forum-sourced and several years old; current builds unverified.
- No direct evidence of an `exportdata`-style URL on PBIRS in any version.

## 7. Stability and supportability

### Takeaway
Microsoft has said in writing that these APIs are not meant for general consumption and can change between releases; the public changelog never mentions them, so changes would arrive silently.

### Cited Findings
- **[documented]** Load-test repo README: "There is an extensive use of APIs in this project, which is not designed for typical user comsumption and can change in future ve[rsions]" of SSRS / Power BI Report Server. — [Reporting-Services-LoadTest README](https://github.com/microsoft/Reporting-Services-LoadTest)
- **[documented]** The repo's last commit is dated 2022-09-03 (a policy-bot merge); the PBI client code is from the original 2017-era drop. It targets "SQL Server Reporting Services 2016, 2017 and Power BI Report Server". — [Reporting-Services-LoadTest](https://github.com/microsoft/Reporting-Services-LoadTest)
- **[documented]** The supported programmatic surface is the REST API v2.0 for catalog objects (folders, reports, data sources, subscriptions, RLS role assignment), with no query execution. — [Microsoft Learn: PBIRS REST API](https://learn.microsoft.com/en-us/power-bi/report-server/rest-api)
- **[documented]** Changelog entries for 2023 to 2025 are mostly generic "bug fixes"; a search found no entry naming `api/explore`, `querydata`, XSRF or antiforgery. — [PBIRS changelog](https://learn.microsoft.com/en-us/power-bi/report-server/changelog)
- **[community-observed]** Observable drift over time: the request envelope went from a top-level `semanticQueryDataShapeCommands` array to `queries[].Query.Commands[]` (both present in old captures); the XSRF cookie went from live to `deprecated` to absent; the January 2026 build changed how RLS denial surfaces (401 loop). — [Queries folder](https://github.com/microsoft/Reporting-Services-LoadTest/tree/master/src/RSLoad/ContentManager/RuntimeResources/PowerBI/Queries); [Fabric community: May 2022 XSRF](https://community.fabric.microsoft.com/t5/Report-Server/May-2022-version-PBIRS-changing-datasource-issue/td-p/2561895); [Fabric community: January 2026 RLS reload](https://community.fabric.microsoft.com/t5/Report-Server/Power-BI-RS-January-2026-Reports-Using-RLS-Enter-Infinite-Reload/td-p/5127150)
- **[community-observed]** (search excerpt only) Forum responders call `modelsAndExploration` "an internal, undocumented endpoint". — [Fabric community: API exploration](https://community.fabric.microsoft.com/t5/Report-Server/API-exploration-How-to-get-model-metadata/m-p/2445842)

### Inferences
- **[inferred]** The three operation names and the `/powerbi/api/explore/reports/{id}/` prefix have been stable from 2017 to at least 2022, and the service uses the same names today, so the path is low-risk; the payload envelope, required headers and response encoding are the parts that move, tied to whichever Power BI client build each PBIRS release ships (releases are roughly every four months).
- **[inferred]** A product built on this needs a per-PBIRS-version compatibility test and should expect no Microsoft support.

### Gaps
- No Microsoft statement specifically about third parties calling `querydata` on PBIRS.
- No verification on January 2025 / May 2025 / September 2025 / January 2026 builds.

## 8. Evidence of vendors or tools calling these PBIRS endpoints

### Takeaway
Apart from Microsoft's own load-test harness, no vendor, catalog tool, MCP server or open-source project was found calling the PBIRS explore endpoints; all public scrapers target the Power BI Service publish-to-web endpoint.

### Cited Findings
- **[documented - Microsoft source code]** The only programmatic PBIRS caller found is Microsoft's Visual Studio load-test project (`SimulatePowerBIReportUsage`). — [PowerBIClient.cs](https://github.com/microsoft/Reporting-Services-LoadTest/blob/master/src/RSLoad/Client/PowerBIClient.cs)
- **[community-observed]** (search excerpt only) Performance testers using JMeter/LoadRunner against PBIRS do capture and replay `querydata` responses, but struggle to map them to visuals, and some report recorders failing to capture the in-page calls; a Microsoft responder pointed to Performance Analyzer instead. — [Fabric community: Using Web Request Query for Power BI Report Performance](https://community.fabric.microsoft.com/t5/Report-Server/Using-Web-Request-Query-for-Power-BI-Report-Performance/m-p/4398151); [Fabric community: Power BI Report Perf testing using JMeter](https://community.fabric.microsoft.com/t5/Report-Server/Power-BI-Report-Perf-testing-using-JMeter/td-p/873351)
- **[community-observed]** (search excerpt only) Individuals have explored `modelsAndExploration` on PBIRS for model documentation. — [Fabric community: API exploration](https://community.fabric.microsoft.com/t5/Report-Server/API-exploration-How-to-get-model-metadata/m-p/2445842)
- **[community-observed, Service]** Several maintained scrapers replay `querydata` for publish-to-web reports (listed in section 2). — [cameronaaron/powerbi-extract](https://github.com/cameronaaron/powerbi-extract); [grav3m1nd-byte/powerbi_public_extract](https://github.com/grav3m1nd-byte/powerbi_public_extract)

### Inferences
- **[inferred]** Replaying explore calls against PBIRS is technically proven (Microsoft does it) but commercially unprecedented in public sources; a product doing so would be first-of-kind and carries the support risk alone.
- **[inferred]** The service scrapers' query builders and DSR parsers are reusable starting points; only the base URL, auth (Windows instead of `X-PowerBI-ResourceKey`) and the per-report path differ.

### Gaps
- GitHub code search returned nothing for PBIRS explore paths; closed-source vendors (data catalogs, test-automation tools) may do this without public trace.
- No MCP server or AI analytics tool targeting PBIRS query endpoints was found.
