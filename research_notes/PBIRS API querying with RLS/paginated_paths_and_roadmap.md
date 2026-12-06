# PBIRS non-.pbix server-side data paths (paginated, shared datasets, URL/SOAP/OData) and Microsoft's roadmap / position on programmatic data access

State as of 2026-12-06. Scope: on-premises Power BI Report Server (PBIRS). Microsoft Learn pages cited below were fetched on 2026-12-06; most PBIRS pages carry `updated_at: 2026-11-23`, SSRS pages `2026-08-24` to `2026-10-19`. The REST facts come from the official OpenAPI document (SwaggerHub `microsoft-rs/PBIRS/2.0`), downloaded and inspected directly. "Supported" below means documented by Microsoft; "community-reported" means forum evidence only.

---

## A1. Rendering paginated (RDL) reports to data formats via URL access, SOAP and REST; identity and credential modes; User!UserID

### Takeaway
Paginated reports are the one PBIRS item type with a fully documented, server-side, caller-identity execution path that returns data: URL access (`rs:Format=CSV|XML|EXCELOPENXML|...`) and SOAP `ReportExecution2005.Render`. REST v2.0 has **no** render/export action for paginated reports. Per-user filtering works either through `User!UserID` in the report, or through Windows integrated security to the source (needs Kerberos delegation for a remote source); stored credentials give every caller the same source identity.

### Cited Findings
- URL access `rs:Format` accepts `HTML5, PPTX, ATOM, HTML4.0, MHTML, IMAGE, EXCEL, EXCELOPENXML, WORD, WORDOPENXML, CSV, PDF, XML`; the full list is the `<Render>` section of `rsreportserver.config`. `rs:Command=Render` renders; report parameters are passed as plain `Name=value` pairs (example: `...?/SampleReports/Product+Line+Sales&rs:Command=Render&StartDate=4/10/2008&EndDate=11/10/2008&rs:ParameterLanguage=de-DE`). Other commands: `GetChildren/ListChildren`, `GetSharedDatasetDefinition`, `GetDataSourceContents`, `GetResourceContents`, `GetComponentDefinition`; also `rs:Snapshot`, `rs:SessionID`, `rs:ClearSession`, `rs:PersistStreams`. Page monikers include SQL Server 2025 (`sql-server-ver17`). — [URL access parameter reference](https://learn.microsoft.com/en-us/sql/reporting-services/url-access-parameter-reference)
- Common `rs:Format` values listed: HTML4.0, HTML5, MHTML, IMAGE, EXCELOPENXML, WORDOPENXML, CSV, PDF, XML, NULL. Example: `https://myrshost/ReportServer?/myreport&rs:Format=PDF`. "If a specified rendering extension isn't installed on the report server, an error displays." — [Export a report by using the rs:Format URL parameter](https://learn.microsoft.com/en-us/sql/reporting-services/export-a-report-using-url-access)
- SOAP: `public byte[] Render(string Format, string DeviceInfo, out string Extension, out string MimeType, out string Encoding, out Warning[] Warnings, out string[] StreamIds)`. Supported formats "include XML, NULL, CSV, IMAGE, PDF, HTML4.0, HTML3.2, MHTML, EXCEL, and Word"; `ListRenderingExtensions()` returns the real list. Documented sequence: `rs.Credentials = CredentialCache.DefaultCredentials` -> `LoadReport(path, historyID)` -> `SetExecutionParameters(parameters, "en-us")` -> `Render(...)`, endpoint `http://myserver/reportserver/ReportExecution2005.asmx`. Required permission: ReadProperties AND ExecuteAndView on the report and subreports. Limitation: "the output cannot be streamed, so the entire file must be in-memory." If the report is cached/snapshot, Render "may use an existing snapshot". — [ReportExecutionService.Render](https://learn.microsoft.com/en-us/dotnet/api/reportexecution2005.reportexecutionservice.render) (this reference page is versioned `sqlserver-2016`, last updated 2020-12-04)
- REST v2.0 `/Reports({Id})` sub-resources in the official spec are only: AllowedActions, CacheOptions, CacheRefreshPlans, Comments, Content/$value, DataSources, DependentItems, HistorySnapshots, HistorySnapshotOptions, Model.CheckDataSourceConnection, Model.Upload, Model.UpdateCacheSnapshot, Model.UpdateReportDataSets, ParameterDefinitions, Policies, Properties, SharedDataSets, Subscriptions. There is no Render/Export/ExportTo operation. — [PBIRS REST API OpenAPI spec (SwaggerHub)](https://api.swaggerhub.com/apis/microsoft-rs/PBIRS/2.0)
- Microsoft describes the REST API as catalog access: "programmatic access to the objects in a Power BI Report Server catalog ... folders, reports, KPIs, data sources, datasets, refresh plans, subscriptions"; "RESTful successor to the legacy SOAP API". — [Develop with the REST APIs for PBIRS](https://learn.microsoft.com/en-us/power-bi/report-server/rest-api), [REST API reference landing](https://learn.microsoft.com/en-us/rest/api/power-bi-report/)
- Credential modes for a paginated data source: prompt, stored, Windows integrated security, none. "When the report server sends a connection request over the network, it either impersonates a user account or the unattended execution account." — [Credentials and connections for report data sources](https://learn.microsoft.com/en-us/sql/reporting-services/report-data/specify-credential-and-connection-information-for-report-data-sources)
- Windows integrated security: "the report server passes the security token of the user accessing the report to the server hosting the external data source ... recommended if impersonation and delegation features are enabled. If these features aren't enabled, you should only use this approach if all the servers that you want to access are located on the same computer." Double hop: "If delegation and impersonation aren't enabled, Windows credentials can be passed across one computer connection before they expire." Table row: "Integrated security | Impersonate the current user | For all data source types, connect by using the current user account." — [same page](https://learn.microsoft.com/en-us/sql/reporting-services/report-data/specify-credential-and-connection-information-for-report-data-sources)
- Stored credentials: "every user who runs the report retrieves data under the same identity, so the report can't enforce per-user data access. To restrict the data that each user can see, use Windows integrated security and configure security at the data source. A report isn't a security boundary". Stored credentials "are required if you want to support subscriptions, or schedule report history generation or report snapshot refreshes". — [same page](https://learn.microsoft.com/en-us/sql/reporting-services/report-data/specify-credential-and-connection-information-for-report-data-sources)
- Impersonation with stored credentials: "You can also use credentials to impersonate the identity of another user. For SQL Server databases, impersonation options set the SETUSER function." Important: "Don't use impersonation for reports that support subscriptions or that use schedules to generate report history or refresh a report execution snapshot." — [same page](https://learn.microsoft.com/en-us/sql/reporting-services/report-data/specify-credential-and-connection-information-for-report-data-sources)
- Prompted credentials "can be used only on reports that run on demand". — [same page](https://learn.microsoft.com/en-us/sql/reporting-services/report-data/specify-credential-and-connection-information-for-report-data-sources)
- `User!UserID`: "The ID of the user running the report. If you're using Windows Authentication, this value is the domain account of the current user. The ... security extension determines the value, which can use Windows Authentication or custom authentication." "You can use this collection to filter the data that appears in a report. For example, you can show only the data of the current user". Caveat: "In some cases, reports that include the User!UserID variable fail to show report data that is specific to the current user" (snapshot/history reports). — [Built-in Globals and User references](https://learn.microsoft.com/en-us/sql/reporting-services/report-design/built-in-collections-built-in-globals-and-users-references-report-builder)
- The SOAP `Render` header table lists an inbound `TrustedUserHeaderValue` SOAP header. — [ReportExecutionService.Render](https://learn.microsoft.com/en-us/dotnet/api/reportexecution2005.reportexecutionservice.render)
- REST `POST /Session` exists: "A session for the user credentials was created and a forms authentication cookie was sent" (relevant for custom/forms authentication); the spec declares no OAuth/security definitions. — [PBIRS OpenAPI spec](https://api.swaggerhub.com/apis/microsoft-rs/PBIRS/2.0)

### Inferences
- A supported "bridge" pattern exists: an RDL report over the same source as the .pbix, called with the end user's Windows identity (NTLM/Kerberos to PBIRS) via URL access or SOAP, rendered as CSV or XML. Row filtering then comes from (a) a query parameter bound to `=User!UserID` with stored credentials (single hop, no Kerberos delegation), or (b) integrated security so the database's own RLS applies (needs Kerberos constrained delegation when the source is remote). This reproduces the *source's* or a hand-written security rule, not the .pbix model's DAX RLS roles or measures.
- Because `User!UserID` is the identity authenticated to PBIRS, a middle tier holding a service account gets the service account's rows. Per-user results require the middle tier to authenticate to PBIRS as the user (Kerberos delegation from the app, or a custom security extension). `TrustedUserHeaderValue` hints at a trusted-caller mechanism, but I did not find documentation of how to enable or use it on PBIRS, so treat it as unverified.
- `User!UserID` filtering is only trustworthy for live execution: cached, snapshot and subscription executions do not carry an interactive user (Microsoft explicitly warns on snapshot/history).
- Microsoft's own caution "A report isn't a security boundary" means the `User!UserID` approach is a convention inside the report, weaker than source-enforced security.

### Gaps
- I did not fetch the CSV/XML device-info pages, so encoding, field delimiter and `NoHeader` options are not cited here.
- No official statement found on row or size limits for URL-access CSV/XML rendering. The only cited limit is SOAP Render being fully in-memory.
- I found no current (2025-2026) PBIRS-specific page for ReportExecution2005; the reference is the 2016-versioned .NET API page. The PBIRS REST spec still calls SOAP "legacy". I found no announcement deprecating the SOAP endpoints, but I did not search exhaustively.
- `TrustedUserHeader` usage on PBIRS is undocumented in what I retrieved.

---

## A2. Shared datasets (.rsd) through REST: Model.GetData, /Data (OData), parameters, shape, identity, status

### Takeaway
The official PBIRS REST v2.0 spec does define data-returning endpoints for shared datasets: `GET /DataSets({Id})/Data` (OData feed) and `POST /DataSets({Id})/Model.GetData` (parameters and `MaxRows`), plus `Model.GetSchema` and `Model.GetAggregatedValue`. The OData route is documented on Learn as of November 2026; `Model.GetData` is in the spec but community reports of it working are mixed.

### Cited Findings
- `GET /DataSets({Id})/Data` (operationId `GetDataSetODataFeed`): "Gets the data for a given DataSet. With the exception of the ID property, columns that are defined in the DataSet will be returned as open or dynamic types in the result." Response: `{ "@odata.context": string, "value": [DataSetRow] }`. No parameter argument is defined on this operation. — [PBIRS OpenAPI spec](https://api.swaggerhub.com/apis/microsoft-rs/PBIRS/2.0)
- `POST /DataSets({Id})/Model.GetData` (operationId `GetDataSetData`): "Gets the query results for the specified DataSet." Query parameter `MaxRows` (Int32, optional, "maximum number of rows to return from the query"); body `{ "Parameters": [ { "Name": string, "Value": string } ] }`. Response `{ "Name": string, "Columns": [ { "Name", "Type" } ], "Rows": [[string]] }` (all cell values typed as strings). — [PBIRS OpenAPI spec](https://api.swaggerhub.com/apis/microsoft-rs/PBIRS/2.0)
- `GET /DataSets({Id})/Model.GetSchema` returns Name, Fields, Parameters. `POST /DataSets({Id})/Model.GetAggregatedValue` takes `ColumnName`, `Aggregation` (KpiSharedDataItemAggregation enum) and Parameters, returns an array of doubles. `GET/PATCH /DataSets({Id})/ParameterDefinitions`, `GET/PUT /DataSets({Id})/DataSources`, CacheOptions and CacheRefreshPlans also exist. Items are addressable by Id or by path (`PathOrId` parameter). Base path `/reports/api/v2.0`. — [PBIRS OpenAPI spec](https://api.swaggerhub.com/apis/microsoft-rs/PBIRS/2.0)
- Learn (updated 2026-11-23) documents "Use a shared dataset as an OData feed": copy the dataset's OData feed URL, use Get Data > OData Feed in Power BI Desktop, optionally enable "Open Type Columns". — [Paginated report data sources in PBIRS](https://learn.microsoft.com/en-us/power-bi/report-server/connect-data-sources)
- Microsoft names shared-dataset OData as the replacement for the deprecated Atom feed: "Atom Data Feed | oData feed support is available for shared datasets in SSRS and Power BI Report Server." — [Deprecated features in SSRS](https://learn.microsoft.com/en-us/sql/reporting-services/deprecated-features-in-sql-server-reporting-services-ssrs)
- Shared datasets use the same data source credential model as reports; `CredentialsSuppliedByUser` "Applies to DataSets, LinkedReports, and Reports. Ignored when used with PowerBIReports." — [PBIRS OpenAPI spec](https://api.swaggerhub.com/apis/microsoft-rs/PBIRS/2.0)
- Community-reported (unsupported evidence): several users could not get `/DataSets({Id})/Model.GetData` to work, others report `/api/v2.0/datasets(path)/data` failing and later "All is working now" without stating the fix. — [Fabric community: DataSets(Id)/Model.GetData](https://community.fabric.microsoft.com/t5/Report-Server/DataSets-Id-Model-GetData/td-p/428660), [PBIRS OData cannot pull data from shared datasets](https://community.fabric.microsoft.com/t5/Report-Server/PBIRS-Odata-cannot-pull-data-with-url-from-shared-datasets/m-p/1695817) (seen via search summaries only; pages not fetched)
- Mobile Reports and Mobile Report Publisher are listed as deprecated (SSRS 2019 list, applies to PBIRS); the changelog still shows KPI-related server properties being added in 2025 (`EnableCustomURLInKPI`). — [Deprecated features in SSRS](https://learn.microsoft.com/en-us/sql/reporting-services/deprecated-features-in-sql-server-reporting-services-ssrs), [PBIRS change log](https://learn.microsoft.com/en-us/power-bi/report-server/changelog)

### Inferences
- Execution identity follows the dataset's shared data source configuration, exactly as for a paginated report: integrated security means the caller's Windows identity (Kerberos double hop applies), stored credentials mean one identity for everyone. This is inferred from the common credential model; I found no sentence stating it specifically for `/Data` or `Model.GetData`.
- Whether `User!UserID` can be used inside a shared dataset query parameter default and resolves to the REST caller is not confirmed by any source I retrieved; needs a test.
- `Model.GetData` and `Model.GetAggregatedValue` look like the backing calls for KPIs and mobile reports. Their continued presence in the spec is not a support commitment; the OData `/Data` route is the one Microsoft documents and positions as a replacement feature.
- `/Data` has no documented way to pass dataset parameters, so parameterized datasets likely need defaults or `Model.GetData`.

### Gaps
- No official statement on row limits, paging or timeouts for either endpoint.
- The SwaggerHub spec's own additions list stops at the October 2020 release; I could not verify by test that the endpoints behave as specified on the September 2026 build.
- No Learn reference page per operation was retrieved (the Learn REST landing page is dated 2024-02-02 and is only an overview).

---

## A3. Can a paginated report on PBIRS use a PBIRS-hosted Power BI report's model? DAX against external SSAS Tabular under the user's identity?

### Takeaway
No documented way exists for a paginated report (or anything else) to query the model inside a .pbix hosted on PBIRS; Microsoft's comparison table marks "Host and connect to Power BI shared semantic models" as No. Paginated reports can query an external SSAS Tabular model (and cloud Power BI Premium datasets) through the Analysis Services extension, and with integrated security the query runs as the viewing user.

### Cited Findings
- "Host and connect to Power BI shared semantic models | Power BI Report Server: No | Power BI service: Yes". — [Compare PBIRS and the Power BI service](https://learn.microsoft.com/en-us/power-bi/report-server/compare-report-server-service) (updated 2026-11-23)
- Paginated data source types on PBIRS "match those in SQL Server Reporting Services"; the PBIRS page lists no Power BI semantic model option. — [Paginated report data sources in PBIRS](https://learn.microsoft.com/en-us/power-bi/report-server/connect-data-sources)
- SSRS/PBIRS data source table: "Analysis Services multidimensional or tabular database | Microsoft SQL Server Analysis Services | ... Uses ADOMD.NET | SQL Server 2012 Analysis Services and later"; "Power BI Premium dataset (Starting with Reporting Services 2019 and Power BI Report Server January 2020) | Microsoft SQL Server Analysis Services | Uses ADOMD.NET"; Azure Analysis Services from SSRS 2017. "This data provider uses the ADOMD.NET object model to create queries using XML for Analysis (XMLA) ... Results are returned as a flattened rowset." — [Data sources supported by Reporting Services](https://learn.microsoft.com/en-us/sql/reporting-services/report-data/data-sources-supported-by-reporting-services-ssrs)
- For cloud sources: "For Azure Analysis Services and Power BI Premium dataset data sources, you must have multi-factor authentication (MFA) disabled for the credentials being used"; "When using a Power BI Premium dataset as a data source, only Import mode and DirectQuery are supported." — [same page](https://learn.microsoft.com/en-us/sql/reporting-services/report-data/data-sources-supported-by-reporting-services-ssrs)
- Credential behavior for Analysis Services: integrated security "For all data source types, connect by using the current user account"; database credentials "For Analysis Services: The connection succeeds if you use the TCP/IP protocol, otherwise it fails"; none "For Analysis Services: Always fail the connection if no credentials are specified". — [Credentials and connections for report data sources](https://learn.microsoft.com/en-us/sql/reporting-services/report-data/specify-credential-and-connection-information-for-report-data-sources)
- PBIRS changelog confirms DAX queries are a used path on the server ("Fixed an issue with data-driven subscriptions failing when they used DAX queries"; May 2025 "Fixed issue with comments '--' in DAX queries"). — [PBIRS change log](https://learn.microsoft.com/en-us/power-bi/report-server/changelog)
- For Power BI reports with a live connection, RLS is "defined within the Analysis Services model on-premises". — [RLS in PBIRS](https://learn.microsoft.com/en-us/power-bi/report-server/row-level-security-report-server)
- Community-reported: a forum reply states Report Server "does not currently support the ability to connect other reports or reporting tools to the 'data set' inside another pbix file". — [Fabric community thread](https://community.fabric.microsoft.com/t5/Report-Server/DataSets-Id-Model-GetData/td-p/428660) (search summary; page not fetched, author role unknown)

### Inferences
- The strongest supported architecture for "DAX with RLS under the user's identity" on-premises is to move the model out of the .pbix into SSAS Tabular. Then (a) the Power BI report live-connects to it, and (b) the same model is queryable by a paginated report or shared dataset with integrated security (user identity, Kerberos), or directly over XMLA/ADOMD by any client, with RLS enforced by SSAS roles.
- The "impersonate the authenticated user after connection" option is documented only as SETUSER for SQL Server. I found no Microsoft text in the retrieved pages confirming it maps to `EffectiveUserName` for Analysis Services in SSRS/PBIRS. This is commonly claimed but stays unverified here.
- The PBIRS-hosted model runs in an internal Analysis Services instance that is not exposed as an endpoint; this is consistent with the "No" row above but I did not retrieve an explicit Microsoft sentence saying the internal engine is unreachable/unsupported for external connections.

### Gaps
- No explicit Microsoft doc sentence "paginated reports on PBIRS cannot use a PBIRS-hosted Power BI report as a data source" was found; the conclusion rests on the comparison row plus absence from the data source list.
- EffectiveUserName behavior for SSAS data sources in PBIRS: not sourced.

---

## A4. OData and ATOM feeds

### Takeaway
PBIRS exposes OData for two things: the catalog itself (REST v2.0 is OData-shaped) and shared dataset rows (`/DataSets({Id})/Data`). It does not expose Power BI report (.pbix) model data as OData. ATOM data feeds from paginated reports (`rs:Format=ATOM`) still appear in the format list but are deprecated.

### Cited Findings
- `rs:Format` list includes `ATOM`. — [URL access parameter reference](https://learn.microsoft.com/en-us/sql/reporting-services/url-access-parameter-reference)
- Deprecated (SSRS 2019 list, applies to PBIRS): "Atom Data Feed | oData feed support is available for shared datasets in SSRS and Power BI Report Server." Deprecated means "maintenance mode only ... We strive not to remove a deprecated feature ... in rare situations, we may choose to permanently remove". Also deprecated: XLS and DOC render formats, Pin to Power BI, Mobile Reports, Report Part Gallery. — [Deprecated features in SSRS](https://learn.microsoft.com/en-us/sql/reporting-services/deprecated-features-in-sql-server-reporting-services-ssrs)
- The "Export a report" page's list of common formats no longer lists ATOM. — [Export a report by using the rs:Format URL parameter](https://learn.microsoft.com/en-us/sql/reporting-services/export-a-report-using-url-access)
- PBIRS-specific REST additions for Power BI reports are limited to `DataModelParameters` (GET/POST, October 2020) and `DataModelRoles` / `DataModelRoleAssignments` (January 2019). `/PowerBIReports({Id})` sub-resources: AllowedActions, CacheRefreshPlans, Comments, Content/$value, DataSources, DataModelParameters, DataModelRoles, DataModelRoleAssignments, Model.CheckDataSourceConnection, Model.Upload, Policies, Properties. No data, query, export or render operation. — [PBIRS OpenAPI spec](https://api.swaggerhub.com/apis/microsoft-rs/PBIRS/2.0)
- Changelog history: "Public REST API" and "Shared Dataset support in Power BI Desktop (via oData)" shipped in early releases. — [PBIRS change log](https://learn.microsoft.com/en-us/power-bi/report-server/changelog)

### Inferences
- "Power BI report as OData source" does not exist on PBIRS. The OData direction is the reverse: a Power BI report *consumes* a shared dataset as OData.
- New work should not build on `rs:Format=ATOM`.

### Gaps
- Whether ATOM rendering is still enabled by default in the September 2026 `rsreportserver.config` was not verified.

---

## A5. Excel workbooks on PBIRS with Office Online Server

### Takeaway
There is no data API for Excel workbooks, and the feature itself is gone: OOS support was removed in the January 2026 release.

### Cited Findings
- January 2026 (build 15.0.1120.113, 2026-01-21): "Removed support for Office Online Server (OOS) which allowed web viewing of XLSX workbooks which has been deprecated." — [PBIRS change log](https://learn.microsoft.com/en-us/power-bi/report-server/changelog)
- REST `/ExcelWorkbooks({Id})` offers only catalog operations (AllowedActions, Comments, Content/$value, Model.Upload, Policies, Properties). — [PBIRS OpenAPI spec](https://api.swaggerhub.com/apis/microsoft-rs/PBIRS/2.0)
- "You can define RLS only on datasets created with Power BI Desktop. To enable RLS for datasets created with Excel, you must convert your files into Power BI Desktop (PBIX) files first." — [RLS in PBIRS](https://learn.microsoft.com/en-us/power-bi/report-server/row-level-security-report-server)
- "Analyze in Excel | PBIRS: No". — [Compare PBIRS and the Power BI service](https://learn.microsoft.com/en-us/power-bi/report-server/compare-report-server-service)

### Inferences
- Excel on PBIRS is now file storage only (download via `Content/$value`). Not a bridge.

### Gaps
- None material.

---

## A6. Subscriptions and data-driven subscriptions; Power BI reports and export automation

### Takeaway
Subscriptions (including data-driven) are a paginated-report feature and can be created and executed via REST, but they run without a user context under stored credentials, so `User!UserID`/integrated security do not apply; per-recipient filtering must be done with parameters. Power BI reports on PBIRS have no email subscriptions and no export API; the only server-side scheduling for them is data refresh.

### Cited Findings
- "Email subscriptions for Power BI reports | PBIRS: No | Service: Yes"; "Email subscriptions for paginated reports | Yes | Yes". — [Compare PBIRS and the Power BI service](https://learn.microsoft.com/en-us/power-bi/report-server/compare-report-server-service)
- "Stored credentials are required if you want to support subscriptions ... When a report runs as a background process, the report server is the agent that executes the report. Because there's no user context in place, the report server must get credential information from the report server database". — [Credentials and connections for report data sources](https://learn.microsoft.com/en-us/sql/reporting-services/report-data/specify-credential-and-connection-information-for-report-data-sources)
- REST: `GET/POST /Subscriptions`, `GET/PUT/PATCH/DELETE /Subscriptions({Id})`, `POST /Subscriptions({Id})/Model.Execute|Enable|Disable`, `GET /Reports({Id})/Subscriptions`; Subscription has `IsDataDriven`; `POST /DataSources/Model.GetQueryFields` "Retrieves ... the fields retrieved by the delivery query for a data-driven subscription." No `/PowerBIReports({Id})/Subscriptions`. — [PBIRS OpenAPI spec](https://api.swaggerhub.com/apis/microsoft-rs/PBIRS/2.0)
- For Power BI reports the spec offers `GET /PowerBIReports({Id})/CacheRefreshPlans` and `POST /CacheRefreshPlans({Id})/Model.Execute` (refresh only). — [PBIRS OpenAPI spec](https://api.swaggerhub.com/apis/microsoft-rs/PBIRS/2.0)
- Export from Power BI reports is interactive and limited: "Export to Power Point (PPTX): No ... Export data for visuals to CSV or Excel options are available in Report Server"; "Power BI Report Server only supports the Summarized data option" (no "Data with current layout"). — [Compare PBIRS and the Power BI service](https://learn.microsoft.com/en-us/power-bi/report-server/compare-report-server-service)
- Data-driven subscriptions are actively maintained (January 2025: "Fixed issue with performance of data driven email subscriptions"; January 2024: fix for NULL CC field). — [PBIRS change log](https://learn.microsoft.com/en-us/power-bi/report-server/changelog)

### Inferences
- A data-driven subscription can deliver per-user slices (file share or email, CSV/XML/Excel) by feeding a user key as a report parameter from the delivery query. That is push delivery with author-defined filtering, not on-demand identity-aware querying.

### Gaps
- Did not fetch the data-driven subscription page itself; edition requirements under SQL Server 2025 Standard licensing of PBIRS are not confirmed.

---

## B1. PBIRS release history 2023 to latest

### Takeaway
PBIRS ships three times a year (January, May, September). From 2023 through September 2026 the releases are almost entirely visual/reporting rollups from Power BI Desktop plus server hardening. Not one release added a data query API, XMLA, export API, Entra/OAuth sign-in or service principals; the direction on authentication and adjacent features is removal (mobile OAuth via AD FS, OOS, comments, Access engine, Report Builder connected mode).

### Cited Findings
- Cadence: "Three times a year (January, May, September) ... A rollup of features from Power BI Desktop releases for the service comes to Power BI Report Server in each release; most other features are only meant for the Power BI service." — [Compare PBIRS and the Power BI service](https://learn.microsoft.com/en-us/power-bi/report-server/compare-report-server-service)
- **September 2026** (1.27.9767.40555, build 15.0.1122.94, 2026-09-29; latest patch 15.0.1122.106 on 2026-11-19): `Encrypt=Strict` and `MultiSubnetFailover` for the catalog DB connection; "Setup no longer installs the Microsoft Access Database Engine"; bug fixes. — [PBIRS change log](https://learn.microsoft.com/en-us/power-bi/report-server/changelog), [Paginated report data sources in PBIRS](https://learn.microsoft.com/en-us/power-bi/report-server/connect-data-sources)
- **May 2026** (build 15.0.1121.109, 2026-05-21): button slicer, card visual small multiples, paste selections into slicers; scale-out refresh fixes. — [What's new in PBIRS](https://learn.microsoft.com/en-us/power-bi/report-server/whats-new), [change log](https://learn.microsoft.com/en-us/power-bi/report-server/changelog)
- **January 2026** (build 15.0.1120.113, 2026-01-21): SQL Server 2025 Enterprise Core product key support; new advanced property `DisableMSRBConnect` default True ("restricts 'Connected mode' requests from Microsoft Report Builder"); OOS support removed; SCOM management packs for SSRS/PBIRS/SSAS deprecated (unsupported after January 2027); card visual GA, button slicer GA, performance analyzer in web. March 2026 patch: "Fixed issue where Power BI reports with RLS get stuck spinning." — [change log](https://learn.microsoft.com/en-us/power-bi/report-server/changelog), [What's new](https://learn.microsoft.com/en-us/power-bi/report-server/whats-new)
- **September 2025** (build 15.0.1119.107, 2025-09-22): SSRS consolidation announcement; Desktop for RS 64-bit only; "Fixed issue where custom authentication didn't re-authenticate upon cookie expiration"; export-visual-to-Excel fix; security updates. 2025-12-01 patch added SQL Server 2025 product keys. — [change log](https://learn.microsoft.com/en-us/power-bi/report-server/changelog), [What's new](https://learn.microsoft.com/en-us/power-bi/report-server/whats-new)
- **May 2025** (build 15.0.1118.125, 2025-05-22): `EnableCommentsOnReports` default false, comments "deprecated and will be removed in 2026"; jQuery 3.7.1; x-forwarded-for logging; "Added support for migrating report server catalog from SSRS 2022 to Power BI Report Server". — [change log](https://learn.microsoft.com/en-us/power-bi/report-server/changelog)
- **January 2025**: dynamic format strings GA, INFO.VIEW DAX functions, Snowflake connector updates; "Power BI Mobile apps will no longer connect to Report Server using OAuth and AD FS 2016"; `EnableCustomURLInKPI` property. — [What's new](https://learn.microsoft.com/en-us/power-bi/report-server/whats-new), [change log](https://learn.microsoft.com/en-us/power-bi/report-server/changelog)
- **September 2024**: data limit, visual enhancements; modeling line reads "Download large semantic models, New INFO functions, DAX query view is available in live connect, Add or update multiple measures in DAX query view" (Desktop features). — [What's new](https://learn.microsoft.com/en-us/power-bi/report-server/whats-new)
- **May 2024**: Azure Maps shapefile, matrix data bars, 100% stacked area; a security change requiring `PBI_SQL_TRUSTED_SERVERS` for certain SQL connections. — [What's new](https://learn.microsoft.com/en-us/power-bi/report-server/whats-new), [change log](https://learn.microsoft.com/en-us/power-bi/report-server/changelog)
- **January 2024**: show visuals as tables, bar/column styling, data label customization. **September 2023**: full-screen view, responsive navigation, layout switcher. **May 2023**: accessibility properties. **January 2023**: accent color, "Publish .rdl and .pbix files to Power BI from Power BI Report Server". — [What's new](https://learn.microsoft.com/en-us/power-bi/report-server/whats-new)
- Older milestones relevant to this topic: RLS support and the `DataModelRoles` REST additions (January 2019); enhanced dataset metadata enabled then made the only option (2020-2021); SAP HANA SSO DirectQuery with Kerberos (2018); Azure AD Application Proxy support and export to Excel from Power BI reports (January 2020). — [change log](https://learn.microsoft.com/en-us/power-bi/report-server/changelog), [What's new](https://learn.microsoft.com/en-us/power-bi/report-server/whats-new), [PBIRS OpenAPI spec](https://api.swaggerhub.com/apis/microsoft-rs/PBIRS/2.0)
- Keyword scan of the full changelog (2018 to November 2026) found no entries for TMDL, PBIR, XMLA endpoint (only "SAP BW data source connections via XMLA"), executeQueries, service principal, or Entra/OAuth server sign-in (the only Entra entries are 2022 Desktop WebView2 authentication fixes for connecting to Entra resources). — [change log](https://learn.microsoft.com/en-us/power-bi/report-server/changelog)

### Inferences
- The absence of any API or authentication feature in eleven consecutive releases (2023-2026) is strong circumstantial evidence that programmatic data access is not on the PBIRS roadmap.
- The `DisableMSRBConnect` default and the removals show a hardening/attack-surface-reduction posture, not expansion.

### Gaps
- Conflict: the "What's new" page's top entry is May 2026 even though the changelog (and the data-sources page) document a September 2026 release. I treated the changelog as authoritative for September 2026; there is no feature summary for it on the What's new page.
- I did not open the individual Power BI blog feature summaries (September 2025, January 2026), which may contain additional forward-looking remarks.
- TMDL/PBIR format support in Power BI Desktop for RS: no statement found either way.

---

## B2. SQL Server 2025: SSRS discontinued, licensing, and what Microsoft says about future investment

### Takeaway
Microsoft's dated statements (June 2025 onward) are: no new SSRS version, PBIRS is the default on-premises reporting solution for SQL Server 2025 and is licensed with any paid SQL Server 2025 Enterprise or Standard license, SSRS 2022 supported to 2033-01-11. Microsoft frames PBIRS as "a bridge to the cloud" and has published no PBIRS feature roadmap that I could find.

### Cited Findings
- 2025-06-19, Debbi Lyons (Director, Product Marketing, Azure Data): "we will not be releasing a new version of SSRS for SQL Server 2025"; "Power BI Report Server will now be the default reporting solution for SQL Server 2025"; "any customer with a paid SQL Server license will have access to Power BI Report Server", "previously limited to Enterprise edition customers with Software Assurance"; PBIRS offers "built-in compatibility with Power BI, providing a seamless path to the cloud". The post does not mention Fabric. — [SQL Server blog, Enhancing reporting and analytics with SQL Server 2025](https://www.microsoft.com/en-us/sql-server/blog/2025/06/19/enhancing-reporting-and-analytics-with-sql-server-2025-tools-and-services/)
- Consolidation FAQ (updated 2026-10-19): "Starting with SQL Server 2025, Microsoft is consolidating all on-premises reporting services under Power BI Report Server (PBIRS). No new versions of SQL Server Reporting Services (SSRS) will be released." PBIRS "offers a bridge to the cloud ... and is governed by the Modern Lifecycle Policy". "SSRS represents a subset of PBIRS ... Adopting PBIRS enables customers to seamlessly move their reporting capabilities to the cloud when they're ready." — [Reporting Services consolidation FAQ](https://learn.microsoft.com/en-us/sql/reporting-services/reporting-services-consolidation-faq)
- Licensing: "Power BI Report Server is available for customers running SQL Server 2025 Enterprise and Standard editions. For ... SQL Server 2022 and earlier versions, Power BI Report Server usage rights apply only to Enterprise edition core licenses with active Software Assurance". "PBIRS installation requires keys from SQL Server 2025 and later versions." — [same FAQ](https://learn.microsoft.com/en-us/sql/reporting-services/reporting-services-consolidation-faq)
- Support: "SSRS 2022 will continue to receive security updates and support through January 11, 2033. However, no new versions will be released beyond SSRS 2022." — [same FAQ](https://learn.microsoft.com/en-us/sql/reporting-services/reporting-services-consolidation-faq)
- FAQ feature table (SSRS vs PBIRS) lists "Row-level security: Yes / Yes", "PBIX reports: No / Yes", "Lifecycle: Fixed / Modern". — [same FAQ](https://learn.microsoft.com/en-us/sql/reporting-services/reporting-services-consolidation-faq)
- The comparison page also lists the license as "Power BI Premium or SQL Server EE with Software Assurance (SA)". — [Compare PBIRS and the Power BI service](https://learn.microsoft.com/en-us/power-bi/report-server/compare-report-server-service)
- SQL Server 2025 itself still invests in on-premises SSAS (MDX performance, DirectQuery parallelism, Horizontal Fusion). — [SQL Server blog, 2025-06-19](https://www.microsoft.com/en-us/sql-server/blog/2025/06/19/enhancing-reporting-and-analytics-with-sql-server-2025-tools-and-services/)
- Third-party commentary (not Microsoft statements): Brent Ozar "SQL Server Reporting Services is Dead. Is SSIS Next?"; Directions on Microsoft, 2025-12-01, "Goodbye SQL Server Reporting Services and hello Power BI Report Server". — [brentozar.com](https://www.brentozar.com/?p=355628), [Directions on Microsoft](https://www.directionsonmicrosoft.com/reports/goodbye-sql-server-reporting-services-and-hello-power-bi-report-server/) (titles from search results; pages not fetched)

### Inferences
- PBIRS is not being retired: it just became the only on-premises reporting server, on a Modern Lifecycle with continuing releases. But Microsoft's language ("bridge to the cloud", "when they're ready") positions it as a transition product; new capability is expected to come from the Service/Fabric.
- On-premises SSAS is the component Microsoft still enhances for query workloads, which reinforces SSAS Tabular as the supported on-premises home for programmatic DAX with RLS.

### Gaps
- No Microsoft roadmap document, release plan entry or public statement naming future PBIRS features was found. Extended web search returned only third-party blogs for "PBIRS roadmap 2026".
- Exact Modern Lifecycle support window per PBIRS release (support timeline page) was not fetched.

---

## B3. Feature comparison: PBIRS vs Power BI service, relevant gaps

### Takeaway
The official comparison (updated 2026-11-23) confirms the gaps that matter here: no Analyze in Excel, no shared semantic models, no composite models, no email subscriptions for Power BI reports, no Q&A, no preview features. The page does not mention XMLA, REST executeQueries, embedding/effective identity, export-to-file API or service principals at all; those are absent from PBIRS by omission from its API, not by an explicit "No" row.

### Cited Findings
- Explicit "No" rows for PBIRS: Analyze in Excel; Bookmarks; Composite models; Create Power BI reports in the browser; Dashboards; Apps; Dynamic M query parameters; Export to PowerPoint; Host and connect to Power BI shared semantic models; Q&A; Quick insights; Personalize visuals; Real-time streaming; Automatic page refresh for DirectQuery; Email subscriptions for Power BI reports; Data alerts; Cross-report drillthrough; R and Python scripts/visuals; Preview features; Data privacy levels; Sensitivity labels; Template apps. — [Compare PBIRS and the Power BI service](https://learn.microsoft.com/en-us/power-bi/report-server/compare-report-server-service)
- "Yes" rows: Paginated reports; Row-level security ("Available in both DirectQuery (data source) & Import mode"); Email subscriptions for paginated reports; Power BI visuals; mobile apps; "Gateway required: No". — [same page](https://learn.microsoft.com/en-us/power-bi/report-server/compare-report-server-service)
- Limitations: no "Data with current layout" export ("Power BI Report Server only supports the Summarized data option"); no key influencers visual. — [same page](https://learn.microsoft.com/en-us/power-bi/report-server/compare-report-server-service)
- RLS specifics: "Only ... (ETL) and DirectQuery connections using stored credentials are supported. Live connections to Analysis Services and DirectQuery connections using integrated authentication are handled in the underlying data source." With integrated-security DirectQuery "RLS is disabled and all data is returned." `username()` and `userprincipalname()` both return the UPN on PBIRS (custom authentication returns the configured username format). Group-based role assignment only with NTLM or Kerberos; custom authentication or Windows Basic "need users explicitly assigned to roles". — [RLS in PBIRS](https://learn.microsoft.com/en-us/power-bi/report-server/row-level-security-report-server)
- REST coverage of RLS is administrative only: `GET /PowerBIReports({Id})/DataModelRoles`, `GET/PUT .../DataModelRoleAssignments` (`GroupUserName`, `DataModelRoles` UUID array). — [PBIRS OpenAPI spec](https://api.swaggerhub.com/apis/microsoft-rs/PBIRS/2.0)
- The spec declares no security definitions (no OAuth2/bearer scheme); `POST /Session` issues a forms-auth cookie. — [PBIRS OpenAPI spec](https://api.swaggerhub.com/apis/microsoft-rs/PBIRS/2.0)

### Inferences
- XMLA endpoint, executeQueries/DAX query REST, export-to-file API, embed tokens with effective identity, service principals and Entra ID sign-in are all Power BI service (Premium/Fabric capacity) features with no PBIRS counterpart in either the docs or the API spec. Microsoft has neither announced nor, in any text I found, explicitly "declined" them; the product simply has no surface for them, and the generic statement "most other features are only meant for the Power BI service" is the closest thing to an official position.
- PBIRS authentication remains Windows (NTLM/Kerberos), Basic, or a custom security extension. External access is via reverse proxy (Azure AD/Entra Application Proxy, added January 2020), which pre-authenticates but still needs Kerberos constrained delegation to the server.

### Gaps
- No Microsoft page explicitly states "PBIRS does not support the XMLA endpoint / executeQueries / service principals". Absence is inferred from the API spec, the comparison page and eight years of changelog.
- The authentication documentation page for PBIRS (supported authentication types, custom security extension) was not fetched in this pass.

---

## B4. Ideas / community requests for DAX query API, XMLA, REST data access or export API on PBIRS

### Takeaway
I could not retrieve any Fabric Ideas / Power BI Ideas item (with votes, status or Microsoft reply) requesting these features for PBIRS. The ideas portal is poorly indexed by search engines. Forum evidence shows the requests recur and are answered "not possible".

### Cited Findings
- The PBIRS docs route product feedback to the Fabric Ideas forum id `2d80fd4a-16cb-4189-896b-e0dac5e08b41` (`feedback_product_url` in page metadata). — [PBIRS change log (page metadata)](https://learn.microsoft.com/en-us/power-bi/report-server/changelog)
- Community threads asking for model data over REST on PBIRS (`/DataSets({Id})/Model.GetData`, aggregated values, dataset lists) receive answers that connecting to the dataset inside a .pbix is not possible on Report Server. — [Fabric community: DataSets(Id)/Model.GetData](https://community.fabric.microsoft.com/t5/Report-Server/DataSets-Id-Model-GetData/td-p/428660), [How to get aggregated values using PBIRS REST](https://community.fabric.microsoft.com/t5/Report-Server/How-to-get-aggregated-values-using-Power-BI-report-server-rest/m-p/861766) (search summaries only)
- A Report Server forum thread about XMLA concerns connecting *from* PBIRS *to* a cloud Premium dataset's XMLA endpoint, not an XMLA endpoint on PBIRS. — [Fabric community: Connect to Power BI Dataset using XMLA endpoint](https://community.fabric.microsoft.com/t5/Report-Server/Connect-to-Power-BI-Dataset-using-XMLA-EndPoint-Authentication/m-p/2240572) (search summary only)

### Inferences
- None beyond the above.

### Gaps
- Vote counts, statuses and Microsoft replies on Ideas items: **not found**. A direct manual search of ideas.fabric.microsoft.com (Report Server forum) is needed.
- Reddit r/PowerBI and MVP blogs were not searched in this pass.

---

## B5. Embedding PBIRS reports and a headless-browser extraction path

### Takeaway
The only documented embedding for PBIRS is an iframe with `?rs:embed=true`. The Power BI JavaScript client (powerbi-client, `report.getPages()`, `visual.exportData`) is, per community answers, service-only and does not drive PBIRS reports. A headless browser authenticated as the user is therefore UI automation of the "Export data" menu, limited to summarized data, and not a supported API.

### Cited Findings
- "For any Power BI Report Server report URL, add the following query string parameter to embed your report in a SharePoint iFrame: `?rs:embed=true`", example `<iframe ... src="https://myserver/reports/powerbi/Sales?rs:embed=true">`. "In SharePoint Online, the Power BI Web part that works with the Power BI service won't work with Power BI Report Server." The page documents no JavaScript API, token or effective-identity mechanism. — [Embed a PBIRS report using an iFrame](https://learn.microsoft.com/en-us/power-bi/report-server/quickstart-embed) (updated 2026-11-23)
- Community-reported: asked whether `report.getPages()` etc. can be used with a report embedded via `rs:embed=true`, the accepted answer was that the Power BI JS client works only with the cloud service, not on-premises Report Server (thread dated around September 2023). — [Fabric community: PBI JavaScript Client and Report Server](https://community.fabric.microsoft.com/t5/Report-Server/PBI-JavaScript-Client-and-Report-Server/td-p/3426940) (search summary; direct fetch returned HTTP 403, so author roles and exact wording are unverified)
- Interactive export from PBIRS Power BI visuals exists (CSV/Excel) but only "Summarized data"; it is controlled by a server property (`EnablePowerBIReportExportData`, per forum) and has had bugs fixed as recently as September 2025 ("Fixed issue with exporting Power BI visual to excel caused an error"). — [Compare PBIRS and the Power BI service](https://learn.microsoft.com/en-us/power-bi/report-server/compare-report-server-service), [PBIRS change log](https://learn.microsoft.com/en-us/power-bi/report-server/changelog), [Fabric community: Export data to Excel not working in Report Server](https://community.fabric.microsoft.com/t5/Report-Server/Export-data-to-Excel-not-working-in-Report-Server/m-p/255852) (forum via search summary)
- September 2024 "Data limit" reporting feature is listed for PBIRS (a per-visual data limit setting from Desktop). — [What's new in PBIRS](https://learn.microsoft.com/en-us/power-bi/report-server/whats-new)

### Inferences
- A headless browser logged in as the user (Kerberos/NTLM) would see RLS-filtered visuals because the server evaluates the model under that user. But extraction would rely on clicking export in the UI or intercepting the portal's undocumented internal query calls. Both are unsupported, liable to break on any of the three yearly releases, limited to what a visual shows (summarized data, visual row caps), and cannot run arbitrary DAX.
- Embedding with an application-supplied effective identity (the Service's embed-token model) has no PBIRS equivalent. An iframe authenticates the actual browser user with Windows or custom authentication.

### Gaps
- No Microsoft-authored statement that powerbi-client is unsupported for PBIRS was retrieved (forum only).
- Row limits for PBIRS visual export (the Service's 30,000 CSV / 150,000 XLSX limits) were not verified for PBIRS.
- The portal's internal endpoints used to render .pbix visuals were not investigated; they are undocumented.
