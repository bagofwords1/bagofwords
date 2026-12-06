# Prior art and tooling: programmatic integration with Power BI Report Server (PBIRS, on-premises)

State as of 2026-12-06. Technique codes used throughout:
(1) official REST API v2.0, metadata only; (2) download the .pbix and parse it offline; (3) internal portal endpoints (`modelsAndExploration` / `conceptualschema` / `querydata`); (4) Analysis Services engine via DAX/XMLA; (5) ReportServer SQL catalog database; (6) browser automation / rendering; (7) bypass PBIRS and query the upstream source.

Method notes for the report writer:
- GitHub star counts and last-push dates come from the GitHub search API on 2026-12-06. Per-repo API calls were blocked in this session, so repo internals (other than READMEs and raw files fetched) were not inspected.
- Several Fabric Community threads returned HTTP 403 to the fetch tool; where only a search snippet was seen, that is stated.
- Nothing found in any category provides "query a PBIRS-hosted Power BI model through an API as a specific user". That is the headline negative result.

## Open-source: clients, tools and connectors that talk to PBIRS

### Takeaway
Every open-source PBIRS integration found is technique (1): REST API v2.0 catalog metadata under one service account, with no data rows and no per-user identity. The only data-bearing open-source route is technique (2), parsing a downloaded .pbix (pbixray, pbix-mcp, DuckDB pbix extension), which returns unfiltered rows and treats RLS as metadata, or in pbix-mcp's case re-evaluates it in a non-Microsoft engine.

### Cited Findings

Landscape table (stars and last push from GitHub search, 2026-12-06):

| Project | URL | Stars / last activity | Technique | Data rows? | Identity / RLS |
|---|---|---|---|---|---|
| microsoft/ReportingServicesTools (PowerShell) | https://github.com/microsoft/ReportingServicesTools | 515 / 2026-11-04 | (1) plus SSRS SOAP (see Gaps) | No | Caller's Windows credential |
| microsoft/Reporting-Services (samples) | https://github.com/microsoft/Reporting-Services | 487 / 2024-07-26 | Samples, (1) | No | n/a |
| microsoft/Reporting-Services-LoadTest | https://github.com/microsoft/Reporting-Services-LoadTest | 49 / 2022-09-03 | (3) replays portal calls | Yes (query results, discarded) | Windows credential of the calling test user |
| microsoft/RdlMigration | https://github.com/microsoft/RdlMigration | 134 / 2023-07-11 | (1), paginated only, migrates RDL to the Service | No | n/a |
| DataHub `powerbi-report-server` source | https://docs.datahub.com/docs/generated/ingestion/sources/powerbi-report-server | Beta; acryl-datahub 1.9.0.3 on PyPI 2026-12-03 | (1) | No | One Windows account |
| OpenMetadata / Collate PowerBI Report Server connector | https://docs.getcollate.io/connectors/dashboard/powerbireportserver.md | Beta | (1) (API not named on page) | No | One username/password |
| narumiruna/pbirs-ts (npm `pbirs`) | https://github.com/narumiruna/pbirs-ts , https://www.npmjs.com/package/pbirs | v0.2.0, npm modified 2026-11-30 | (1) | No (pbix byte download exists as an API call) | One NTLM account |
| `pbirs-client` (PyPI, author "narumi") | https://pypi.org/project/pbirs-client/ | v0.0.7, 2026-09-07 | (1) | No | One NTLM account |
| satishbabariya/powerbi-report-server-go | https://github.com/satishbabariya/powerbi-report-server-go | 0 / 2026-07-10 | (1) Go SDK | No | n/a |
| Vincent-Ye/PBIRS.PowerBIClient (C#) | https://github.com/Vincent-Ye/PBIRS.PowerBIClient | 2 / 2026-05-31 | (1) per description "C# Client For Power BI Report Server API" | Unknown | Unknown |
| Vincent-Ye/PBIRS.ProxyHost | https://github.com/Vincent-Ye/PBIRS.ProxyHost | 1 / 2026-05-31 | SSO proxy in front of PBIRS | n/a | Described as "PowerBI Report Server SSO Proxy" |
| leandrohmvieira/PowerBI-to-IGC | https://github.com/leandrohmvieira/PowerBI-to-IGC | 3 / 2019-01-11 | (1) metadata to IBM IGC | No | n/a |
| MostafaTabiefar/Report-Server-Monitoring | https://github.com/MostafaTabiefar/Report-Server-Monitoring | 6 / 2026-12-01 | (5) T-SQL on the catalog DB | Usage and access metadata only | n/a |
| secawful/PBIRSAlert | https://github.com/secawful/PBIRSAlert | 1 / 2025-05-09 | Refresh-failure alerting (technique not inspected) | No | n/a |
| jknix/sspyrs (PyPI `sspyrs` 0.3) | https://github.com/jknix/sspyrs | 7 / 2023-08-17; PyPI release 2017-10-26 | SSRS paginated report rendering to Python | Paginated report output only | Caller's credential |
| `mssql-ssrs` (npm) | https://www.npmjs.com/package/mssql-ssrs | v2.4.9, 2026-04-20 | SSRS API with NTLM/basic, paginated | Paginated report output | Caller's credential |
| Hugoberry/pbixray | https://github.com/Hugoberry/pbixray | 179 / 2026-08-27; PyPI 0.15.5 | (2) | Yes, all rows, unfiltered | RLS read as metadata only |
| DuckDB `pbix` community extension (Hugoberry) | https://duckdb.org/community_extensions/extensions/pbix | n/a | (2) | Yes | None |
| jonaolden/pbixray-mcp-server | https://github.com/jonaolden/pbixray-mcp-server | 45 / 2025-05-26 | (2) via MCP | Yes | None |
| d0nk3yhm/pbix-mcp (PyPI `pbix-mcp` 0.9.154) | https://github.com/d0nk3yhm/pbix-mcp | 27 / 2026-11-20 | (2) with its own DAX engine | Yes, plus DAX evaluation | Re-implements RLS evaluation |
| Jxck-S/dashcraft | https://github.com/Jxck-S/dashcraft | 52 / 2026-12-02 | (2) offline PBIX explorer/renderer in Rust | Presumably (not verified) | None |
| pbi-tools/pbi-tools | https://github.com/pbi-tools/pbi-tools | 457 / 2026-01-30 | (2) and (4) through a local Power BI Desktop install | Schema, not a query API | None |
| microsoft/powerbi-modeling-mcp | https://github.com/microsoft/powerbi-modeling-mcp | 1320 / 2026-12-05 | (4) against Desktop / Service models, not PBIRS | Yes for Desktop/Service | Not PBIRS |

Details:
- DataHub's source is marked Beta, maps Paginated, Power BI, Mobile and Linked reports all to `Dashboard`, and maps Dataset and Datasource to N/A. It states that, due to the REST API, tiles info, report datasource and report dataset cannot be ingested. Auth is a Windows account username/password plus workstation name. Capabilities listed are deletion detection and ownership extraction only. — [DataHub docs](https://docs.datahub.com/docs/generated/ingestion/sources/powerbi-report-server)
- Collate/OpenMetadata's PBIRS connector is labeled BETA, authenticates with username/password, host URI and the web portal virtual directory name, and lists dashboards, charts, data models, optional measures-as-metrics, usage, tags and lineage. The page does not name the API it uses. — [Collate docs](https://docs.getcollate.io/connectors/dashboard/powerbireportserver.md)
- The npm package `pbirs` describes itself as "a typed Node.js client for the Power BI Report Server (PBIRS) REST API v2.0, with an optional read-only pi extension", covering "18 resources and all 237 documented operations". Its README states that seven live metadata reads passed against PBIRS build 1.22.9153.7886 and that "Binary download returned HTTP 403 and remains unverified". Auth is `DOMAIN\username` plus password. Writes are disabled by default. — [npm registry: pbirs](https://www.npmjs.com/package/pbirs)
- `pbirs-client` on PyPI is "a typed Python client for the Power BI Report Server REST API, with NTLM authentication and resource-based API helpers", requires Python 3.14+, and disables write operations by default. — [PyPI: pbirs-client](https://pypi.org/project/pbirs-client/)
- No PyPI packages exist under the names `pbirs`, `powerbi-report-server`, `ssrs-api`, `python-pbirs`, `pypbirs`, `ssrs-py`, `powerbi-reportserver`, `ssrs-mcp`, `pbirs-mcp` or `mcp-ssrs` (checked against the PyPI JSON API on 2026-12-06). The PyPI package named `pbi-tools` (2.3.1, 2021-12-20) is an unrelated "Power BI REST API wrapper" for the Service. — [PyPI](https://pypi.org/project/pbi-tools/)
- pbixray reads `.pbix`, `.abf` and `.xlsx` (PowerPivot) offline with no Microsoft runtime. It exposes DAX measures, calculated columns/tables, calculation groups, M code and parameters, relationships, hierarchies, perspectives, RLS/OLS roles and role memberships, storage statistics, all 40 `TMSCHEMA_*` views including `tmschema_refresh_policies` (incremental refresh config), and row data through `get_table()` / `iter_table()`. An `on_disk=True` mode memory-maps decompressed data for large models. — [pbixray README](https://raw.githubusercontent.com/Hugoberry/pbixray/main/README.md)
- pbixray's stated scope limits: it does not evaluate DAX (expressions are returned as text), does not run a query engine, does not connect to Power BI Service, Analysis Services, gateways or workspaces, does not refresh, does not parse the report layer, and does not support `.pbit`/`.pbids`/`.pbip`. The format is reverse-engineered, so some models may parse incorrectly. — [pbixray README](https://raw.githubusercontent.com/Hugoberry/pbixray/main/README.md)
- The DuckDB pbix extension's `pbix_read()` decompresses the entire model in memory. — [DuckDB community extensions](https://duckdb.org/community_extensions/extensions/pbix)
- pbix-mcp claims a pure-Python DAX evaluator covering 435 functions, verified against Power BI Desktop with "534/534 comparable measures" matching, plus `pbix_get_rls_roles`, `pbix_set_rls_role` and `pbix_evaluate_rls`. It needs no Power BI Desktop or Analysis Services at runtime, warns on tables over 100K rows, returns errors for DirectQuery files because data lives in the remote source, and refuses unsupported expression shapes. License MIT. — [pbix-mcp README](https://raw.githubusercontent.com/d0nk3yhm/pbix-mcp/main/README.md)
- pbi-tools needs a 64-bit Power BI Desktop installation (installer build, or a custom path via `PBITOOLS_PbiInstallDir`), and its `extract` action works on an offline PBIX file or a running Desktop session. — [pbi-tools repo](https://github.com/pbi-tools/pbi-tools)
- A web search for an MCP server targeting PBIRS found none. The MCP servers found target Power BI Desktop, PBIP/TMDL files, the cloud Service REST API, or `.rdl` file editing (`pbirb-mcp`). — [microsoft/powerbi-modeling-mcp](https://github.com/microsoft/powerbi-modeling-mcp), [pbirb-mcp on PyPI](https://pypi.org/project/pbirb-mcp/), [sulaiman013/powerbi-mcp](https://github.com/sulaiman013/powerbi-mcp)

### Inferences
- The `pbirs` npm package's "read-only pi extension" is the closest thing found to an agent tool for PBIRS, and it is still catalog metadata only.
- DataHub and Collate disagree on what is reachable: DataHub says datasets and datasources cannot be ingested through the REST API, while Collate advertises data models and lineage. Collate's page does not say how, so it may download and inspect the .pbix or use endpoints DataHub does not. This was not resolved.
- All technique (2) tools read whatever snapshot of data is inside the .pbix at download time. They cannot serve DirectQuery or live-connection reports, and they ignore the role membership that PBIRS stores server-side rather than in the file.

### Gaps
- ReportingServicesTools internals were not inspected in this session. From prior knowledge (unverified here) it wraps the SSRS SOAP proxy and REST v2.0, and its `Out-RsRestCatalogItem` can download .pbix content; confirm before citing.
- No Airflow, Dagster, Meltano, Airbyte, Amundsen, Apache Atlas, LangChain or LlamaIndex integration specific to PBIRS was found. These were covered only through general GitHub/PyPI searches, not each project's connector index, so absence is probable but not proven.
- GitHub code search for Python or other code calling `api/v2.0/PowerBIReports` with `requests_ntlm` returned nothing, which more likely reflects code-search limits than true absence.

## Commercial data catalogs, lineage and governance tools

### Takeaway
Catalog vendors that support PBIRS do so through the REST API for catalog metadata, and several state outright that the PBIRS API is too thin for lineage or model detail; richer metadata requires the .pbix file itself. None reads data rows or deals with per-user RLS.

### Cited Findings
- Alation has an "enhanced" on-prem connector for self-managed Power BI Report Server, obtained through its Forward Deployed Engineering team. It reads through the PBIRS REST API with NTLM, Basic or Kerberos auth. It catalogs servers, folders, reports, PBIX reports, data sources and data sets. Dimensions, measures and expressions can be cataloged "only if access to the underlying PBIX files is available". Table-level lineage and SQL extraction are not supported for PBIX report types, DAX expressions are not available, column lineage is unsupported, and "security replication" is not available. Requires Power BI 2023+ and Alation 2023.1.0+. — [Alation docs](https://docs.alation.com/en/latest/fde/EnhancedConnectors/PBIOnPremOCFConnector/PBIOnPremOCFConnectorOverview.html)
- Collibra's Marketplace listing for PBRS and SSRS ingests assets "as SSRS assets" with Power BI reports added, says "PBRS and SSRS use the same APIs", and states "we do not support stitching and lineage information for PBRS reports" because "we can access less information from PBRS reports than from SSRS data". Published by Collibra Lineage; lineage harvester 2022.05 and newer; listing dated April 9, 2024. — [Collibra Marketplace](https://marketplace.collibra.com/listings/power-bi-report-server-and-sql-server-reporting-services/); an older Collibra page lists SSRS and Power BI Report Server among technical-lineage sources — [Collibra docs 2022.06](https://productresources.collibra.com/docs/collibra/2022.06/Content/CollibraDataLineage/TechnicalLineage/ref_technical-lineage-supported-data-sources.htm)
- Talend Data Catalog (Qlik) ships a "Microsoft Power BI Report Server (Repository)" import bridge from MIMB that "imports Business Intelligence (BI) reporting metadata from Microsoft Power BI Report Server using its REST API". The page calls the REST APIs "very limited", says only connection names are extracted, which "is often not enough to connect/stitch to the source data stores", and that "Lineage metadata is only available at the model level or connection level, not at the table or column level". It notes the REST APIs "allow the download of the PBIX files, but such files can be very large" and points to a separate Power BI Desktop file bridge. — [Talend Data Catalog docs](https://help.qlik.com/talend/en-US/talend-data-catalog/8.0/Content/MIRMicrosoftPowerBIReportServerImport.htm)
- Octopai (now under Cloudera) documents a "Power BI & Power BI Report Server" metadata source configured with Report Server URL, username, password and optional domain, and asks for "'Browse' and 'Content Manager' roles for reports". The page does not state the extraction technique. — [Cloudera Octopai docs](https://docs.cloudera.com/octopai/latest/metadata-sources/topics/oct-power-bi-power-bi-report-server.html)
- data.world has a Power BI Report Server (PBIRS) collector that can run on-premise or in cloud; the search snippet says it extracts lineage showing which datasets were used in a report. — [data.world docs](https://docs.data.world/en/234882-about-the-power-bi-report-server-collector.html)
- Dataedo lists Power BI connectors that import paginated reports, paginated report datasets and Power BI reports from Report Server (per search snippet; the page redirected and was not read in full). — [Dataedo docs](https://docs.dataedo.com/docs/documenting-technology/supported-databases/power-bi)
- Atlan documents an SSRS connector that catalogs folders, reports, datasets, data sources, models and attributes; no PBIRS-specific connector page was found. — [Atlan SSRS connector](https://docs.atlan.com/apps/connectors/business-intelligence/ssrs)
- Informatica's Power BI scanner page describes Power BI Service workspaces, reports and datasets and does not mention Report Server. — [Informatica Success](https://success.informatica.com/success-accelerators/advanced-scanner-for-power-bi.html)
- Microsoft Purview's Power BI integration scans Power BI Service assets through the read-only Admin APIs with a service principal. No Purview documentation mentioning PBIRS was found. — [Microsoft release plan](https://learn.microsoft.com/en-us/power-platform-release-plan/2021wave2/power-bi/power-bi-catalog-integration-azure-purview)

### Inferences
- The vendors that give detail (Alation, Talend/MIMB, Collibra) all hit the same wall: the official REST API exposes the catalog, not the model. Getting measures, tables or lineage means downloading and parsing the .pbix, which is technique (2).
- Atlan's SSRS connector listing "models" suggests it targets the shared SSRS/PBIRS REST surface, but PBIRS support is not stated.
- Catalogs built on the MIMB bridge library probably inherit the same PBIRS bridge as Talend. Which vendors embed MIMB was not verified.

### Gaps
- No PBIRS-specific documentation was found for Purview, Informatica, Manta, erwin, Castor/Coalesce, Select Star, Power BI Sentinel, Measure Killer, Tabular Editor or ALM Toolkit. For Measure Killer and Power BI Sentinel a targeted search returned nothing; this is "not found", not "confirmed unsupported".
- From prior knowledge (unverified here): Tabular Editor and ALM Toolkit connect over XMLA/TOM to an Analysis Services instance or a local .pbix/.bim, and PBIRS exposes no XMLA endpoint for embedded models, so they can only work on a downloaded file opened in Desktop. A search for a source confirming "no XMLA on PBIRS" returned only cloud XMLA material.
- The data.world and Dataedo pages were not read in full, so their technique is unconfirmed.

## Report distribution, bursting and automation vendors

### Takeaway
ChristianSteven PBRS explicitly supports PBIRS, but no documentation was found explaining how it, or anyone, produces per-recipient RLS-filtered output from PBIRS Power BI reports. PBIRS itself has no email subscriptions for Power BI reports.

### Cited Findings
- Microsoft's comparison table lists "Email subscriptions for Power BI reports" as No on Report Server and Yes for paginated reports. — [Microsoft Learn, updated 2026-11-23](https://learn.microsoft.com/en-us/power-bi/report-server/compare-report-server-service)
- ChristianSteven says PBRS runs in the customer's Windows environment across "Power BI Service, Power BI Report Server, Power BI Paginated Reports and Microsoft SSRS", and package schedules can combine reports from all four. — [ChristianSteven PBRS](https://go.christiansteven.com/power-bi-report-scheduler)
- A trade article quotes ChristianSteven: "There is no cloud-based processing"; processing happens on the customer's own server. — [SAPinsider](https://sapinsider.org/blogs/christiansteven-software-positions-pbrs-as-an-answer-to-power-bi-export-bottlenecks/)
- PowerBI Robots (DevScope) generates images and PDFs locally on the machine running its agent, using Power BI account credentials entered at agent setup; a playlist stores "PowerBI URL addresses and filters". — [PowerBI Robots security docs](https://docs.pbirobots.powerbitiles.com/technical/security/)
- No DevScope documentation stating PBIRS support for PowerBI Robots was found in two searches. — [PowerBI Robots product page](https://powerbitiles.com/PowerBIRobots/)
- In PBIRS, RLS roles are defined in Desktop and members are assigned on the server under the report's Manage > Row-level security page; `username()` and `userprincipalname()` both return the UPN; group-based role assignment works only under NTLM or Kerberos. — [Microsoft Learn](https://learn.microsoft.com/en-us/power-bi/report-server/row-level-security-report-server)
- Community guidance for the cloud Service says subscriptions run in the security context of the subscription creator, with the workaround of one subscription per RLS role. — [Fabric Community blog](https://community.fabric.microsoft.com/t5/Power-BI-Community-Blog/Power-BI-Report-subscriptions-does-not-respect-RLS/ba-p/4591686)

### Inferences
- PowerBI Robots' model (a local agent logs in with one account and screenshots report URLs with filters) is technique (6). Its per-recipient variation comes from URL filters chosen by the playlist author, not from RLS evaluated per recipient.
- The same is likely true of PBRS's "data-driven" schedules, but this was not confirmed from documentation.
- No distribution vendor was found to impersonate individual Windows users against PBIRS. With Windows auth, doing so would need each user's credentials or Kerberos constrained delegation.

### Gaps
- How PBRS authenticates to PBIRS and renders Power BI (not paginated) reports is undocumented in the sources found. The only user manual surfaced is dated 2021 and was not read.
- No "CloudBurst" or other PBIRS-specific bursting vendor was identified.

## AI / natural-language analytics and semantic-layer tools; Copilot and Q&A on PBIRS

### Takeaway
Q&A is officially unavailable on PBIRS and Copilot is documented only for Power BI Desktop and the Service. No third-party NL-query product with a PBIRS connector was found.

### Cited Findings
- Microsoft's comparison table (updated 2026-11-23) marks these as No on Report Server: Q&A, Analyze in Excel, Quick insights, composite models, "Host and connect to Power BI shared semantic models", dashboards, data alerts, preview features, and R/Python scripts and visuals. RLS is Yes. Export supports only "Summarized data". — [Microsoft Learn](https://learn.microsoft.com/en-us/power-bi/report-server/compare-report-server-service)
- Microsoft's Copilot overview states it applies to Power BI Desktop and the Power BI service. — [Microsoft Learn](https://learn.microsoft.com/en-us/power-bi/create-reports/copilot-introduction)
- PBIRS is licensed through Power BI Premium or SQL Server Enterprise Edition with Software Assurance, and releases three times a year (January, May, September). — [Microsoft Learn](https://learn.microsoft.com/en-us/power-bi/report-server/compare-report-server-service)
- A Microsoft Q&A thread dated 2026-11-24 asks for AI options on on-prem PBIRS. Its accepted answer is labeled "AI answer" (machine-generated, posted about 90 seconds after the question) and says Copilot and Fabric data agents "cannot be installed as PBIRS add-ins", recommending a separate Fabric/Azure layer. Treat it as low-reliability. — [Microsoft Q&A](https://learn.microsoft.com/en-us/answers/questions/6080888/enterprise-ai-advanced-analytics-solutions-integra)
- Third-party "chat" offerings found are custom visuals embedded inside a single report (for example chatPowerBI, SmartVisuals); a roundup blog claims one such visual works on PBIRS. — [chatPowerBI](https://chatpowerbi.ai/), [roundup blog](https://alphacraftai.com/power-bi-ai-agents/)
- The open-source `Jamaleise/powerbi-rls-chatbot` (0 stars, last push 2026-03-27) targets Power BI datasets with RLS; nothing indicates PBIRS support. — [GitHub](https://github.com/Jamaleise/powerbi-rls-chatbot)

### Inferences
- Because PBIRS cannot host shared semantic models and exposes no Analyze-in-Excel path, there is no supported client connection to an embedded model at all. This is why semantic-layer and NL tools that rely on XMLA (the cloud route) have nothing to attach to on PBIRS.
- A custom visual running inside a rendered report inherits the viewer's session and RLS, which makes it technique (6)-adjacent, but it only sees the data bound to that visual and is not an API.

### Gaps
- No documentation was found for ThoughtSpot, Zebra BI, Zenlytic, Wobby, Cube, AtScale, Kyvos, Dremio or Julius mentioning PBIRS. One search covered these; none surfaced.
- No official Microsoft statement saying "Copilot is not available on PBIRS" in those words was found; the evidence is the "applies to" scope plus the comparison table.

## Published code that replays `querydata`, or re-hosts a .pbix in Analysis Services; feasibility of SSAS re-hosting

### Takeaway
Microsoft's own load-test project is the one published implementation that replays PBIRS portal `querydata` calls, and it runs each call under the Windows credential passed in, which is the mechanism most relevant to "query as a specific user". Re-hosting a .pbix model in standalone SSAS is unsupported for data: schema can be moved, data generally needs a re-refresh, and impersonation there requires an SSAS administrator connection.

### Cited Findings
- microsoft/Reporting-Services-LoadTest (49 stars, last push 2022-09-03) contains `PowerBIClient.cs` with constants `"/{0}/modelsAndExploration"`, `"/{0}/conceptualSchema"` and `"/{0}/querydata"` appended to a base of `powerbi/api/explore/reports`. `SimulatePowerBIReportUsage(ICredentials credentials, ...)` calls `modelsAndExploration` to get a `modelId`, POSTs `{ modelIds: [id] }` to `conceptualSchema`, then POSTs each saved query payload to `querydata` after setting `query["modelId"]`. Every request sets `req.Credentials = credentials`. — [PowerBIClient.cs](https://github.com/microsoft/Reporting-Services-LoadTest/blob/master/src/RSLoad/Client/PowerBIClient.cs), [SharedConstants.cs](https://github.com/microsoft/Reporting-Services-LoadTest/blob/master/src/RSLoad/ContentManager/Config/SharedConstants.cs)
- The project's onboarding doc tells you to render the report on a working server with Fiddler running, find the `querydata` requests, and save each request body as a .json file under `RSLoad\ContentManager\RuntimeResources\PowerBI\Queries\<report name>`. It covers embedded models, DirectQuery and live Analysis Services reports. — [OnboardPbi.md](https://github.com/microsoft/Reporting-Services-LoadTest/blob/master/docs/OnboardPbi.md)
- GitHub code search for `"powerbi/api/explore/reports"` returned only that Microsoft repository; searches combining `conceptualschema querydata PBIRS` returned nothing. — [GitHub code search](https://github.com/search?q=%22powerbi%2Fapi%2Fexplore%2Freports%22&type=code)
- pbixray notes that an `.abf` (Analysis Services backup) holds the same data model as a .pbix without the zip envelope, and reads both. — [pbixray repo](https://github.com/Hugoberry/pbixray)
- A 2014 blog shows restoring a Power Pivot model into SSAS Tabular by treating the embedded model file as an `.abf`; a commenter notes it works only if the SSAS Tabular server has the right version and that it is not supported by Microsoft. — [Gerhard Brueckl blog](https://blog.gbrueckl.at/2014/05/restoring-a-ssas-tabular-model-to-power-pivot/)
- A Microsoft Q&A answer states there is no command that moves an embedded PBIX model into SSAS, and suggests rebuilding tables, relationships, measures and roles in a Tabular project. — [Microsoft Q&A](https://learn.microsoft.com/en-us/answers/questions/6042672/how-to-avoid-refreshing-full-data-everytime-on-ref)
- Opening a .pbix makes `PBIDesktop.exe` spawn a local SSAS Tabular instance (`msmdsrv.exe`) on a dynamic port that can be found and scripted against. — [SQLServerCentral](https://www.sqlservercentral.com/articles/automate-power-bi-desktop-data-model-with-a-powershell-script)
- A Fabric Community thread ("API rest on-premise power BI report pbix data model") includes a user reporting running `MSMDSRV.EXE` with the right config file and connecting to the resulting port over TOM (search snippet only; the thread returned 403). — [Fabric Community](https://community.fabric.microsoft.com/t5/Report-Server/API-rest-on-premise-power-BI-report-pbix-data-model/m-p/4335972)
- Tabular Editor can export a model to a `.bim` file for deployment elsewhere; that moves schema, not data. — [data-marc.com](https://data-marc.com/2020/06/16/migrate-analysis-services-models-to-power-bi-using-tabular-editor/)
- The Analysis Services `EffectiveUserName` connection-string property requires the caller to have administrative permissions in Analysis Services. — [Microsoft Learn](https://learn.microsoft.com/en-us/analysis-services/instances/connection-string-properties-analysis-services)
- The Power BI gateway uses exactly this pattern: it connects as a server admin and passes `EffectiveUserName`, and the impersonated name must match a UPN in Active Directory. — [Power BI blog](https://powerbi.microsoft.com/cs-cz/blog/analysis-services-connector-will-not-work-in-a-one-way-trust-possible-workaround)
- A thread titled "Exporting PBIX files from the catalog database for PowerBI" exists on the Fabric Community Report Server forum (technique 5); the content returned 403 and was not read. — [Fabric Community](https://community.fabric.microsoft.com/t5/Report-Server/Exporting-PBIX-files-from-the-catalog-database-for-PowerBI/td-p/3033807)

### Inferences
- The load-test code shows the portal endpoints accept ordinary Windows-authenticated HTTP requests with a captured semantic-query JSON body. Since PBIRS evaluates RLS for the authenticated caller, replaying `querydata` under a given user's credential is the only found mechanism that would return that user's RLS-filtered data from the embedded model. The repository does not discuss RLS, so this is an inference, not a documented guarantee.
- The catch is identity: the code passes real `ICredentials`. An agent serving many users would need each user's credentials, Kerberos constrained delegation, or a custom PBIRS security extension that lets a trusted proxy assert a user. Repos such as `Vincent-Ye/PBIRS.ProxyHost` and the CAS/OIDC security-extension projects (`alyiox/PowerBI.ReportingServices.Extensions`, `hoangvubrvt/powerbi-reporting-server-extensions`) show that pattern exists for SSO, though none was verified to be used for API impersonation.
- These endpoints are internal and undocumented, the repo has not been pushed since 2022, and payloads are captured rather than authored. Building a general query generator means producing the semantic-query JSON from the conceptual schema, with breakage risk at each of the three yearly PBIRS releases.
- SSAS re-hosting assessment: schema can move via .bim/TMDL. Data can move only through an unsupported ABF restore that depends on engine-version compatibility, or by re-refreshing from the original sources, which needs the source credentials and is effectively technique (7). Once in SSAS, `EffectiveUserName` plus roles gives clean per-user RLS over ADOMD, but the service account must be an SSAS admin, and role membership held in the PBIRS catalog must be re-created and kept in sync on the SSAS side. The result is a second copy of every model with its own refresh schedule, drifting from what PBIRS serves.
- Running a headless `msmdsrv.exe` from the Power BI Desktop RS install against a downloaded .pbix gives a real DAX engine without a separate SSAS license, but it is a per-file desktop process with no supported server use, and role membership is still absent from the file.

### Gaps
- Licensing for re-hosting was not sourced: SSAS edition limits (for example Standard edition Tabular memory caps), whether a PBIRS entitlement (SQL Server Enterprise with SA) covers an SSAS instance on other cores, and Power BI Desktop licence terms for unattended server use. A search for the Standard-edition limit returned nothing usable.
- No source confirmed whether current PBIRS/Desktop-RS model compatibility levels can be restored into SSAS 2022 or 2025. No published Docker image or script that loads a PBIRS .pbix into SSAS with data was found.
- Azure Analysis Services' former ".pbix import" in its web designer was not researched to a citable source.
- Whether `querydata` on PBIRS accepts raw DAX or only the semantic-query JSON was not established from the files read.

## How comparable BI platforms expose per-user querying (what "good" looks like)

### Takeaway
Qlik Sense on-prem and Tableau Server both give a trusted application a documented way to open a query session as a named user. PBIRS has no equivalent, and its official feature table rules out the usual client paths.

### Cited Findings
- Qlik Sense Enterprise on Windows: a Qlik engineer states that with a certificate connection "you can impersonate any user by setting the header 'X-Qlik-User'", and that such connections do not automatically get root access, so section access still applies to the impersonated user. — [enigma-go example README](https://github.com/DnlLrssn/enigma-go/blob/master/examples/authentication/sense-using-certificates/README.md), [Qlik Community thread](https://community.qlik.com/t5/Integration-Extension-APIs/Qlik-Engine-JSON-API-Access-Denied-Error-Qlik-Sense-Enterprise/m-p/1799590)
- Qlik recommends JWT authentication on a virtual proxy, with configurable JWT attributes for user ID and user directory, over header authentication, which is insecure without a restricting reverse proxy. — [Qlik Community KB](https://community.qlik.com/t5/Qlik-Support-Knowledge-Base/Qlik-Sense-How-to-set-up-JWT-authentication/ta-p/1716226), [Qlik developer help](https://help.qlik.com/en-US/sense-developer/May2026/Subsystems/Platform/Content/Sense_PlatformOverview/Examples/config-header-authentication.htm)
- A third-party report-distribution product documents setting up impersonation with Section Access for a Qlik Sense Server app data source, showing vendors do use this for per-user output. — [Mail & Deploy support](https://mailanddeploy.freshdesk.com/support/solutions/articles/77000564961-how-do-i-set-up-impersonation-section-access-for-a-qlik-sense-server-app-datasource-)
- Tableau VizQL Data Service "provides a programmatic way for you to access your published data outside of a Tableau visualization", with query and metadata methods, and requires Tableau Server 2025.1 or later. — [Tableau VDS docs](https://help.tableau.com/current/api/vizql-data-service/en-us/index.html)
- Tableau connected apps issue a JWT whose `sub` claim is the username of the Tableau Server user the session is generated for; the scope for VDS is `tableau:viz_data_service:read`; the user needs the "API Access" capability on the data source. — [Tableau connected apps scopes](https://help.tableau.com/current/server/en-us/connected_apps_scopes.htm), [Connected apps direct trust](https://help.tableau.com/current/server/en-us/connected_apps_direct.htm), [VDS setup](https://help.tableau.com/current/api/vizql-data-service/en-us/docs/vds_setup.html)
- SSAS: per-connection identity via `EffectiveUserName` for an administrator caller, used by the Power BI gateway and SharePoint services to avoid Kerberos delegation. — [Microsoft Learn](https://learn.microsoft.com/en-us/sharepoint/administration/use-analysis-services-effectiveusername-in-sharepoint-server)
- PBIRS by contrast: Analyze in Excel No, shared semantic models No, Q&A No. — [Microsoft Learn](https://learn.microsoft.com/en-us/power-bi/report-server/compare-report-server-service)

### Inferences
- The pattern that defines "good" is: (a) a documented query API over the governed model, and (b) a trust mechanism letting a registered application assert a user identity (Qlik certificate + `X-Qlik-User` or JWT virtual proxy; Tableau connected-app JWT `sub`; SSAS admin + `EffectiveUserName`), with the engine applying that user's row security.
- PBIRS lacks both (a) and (b). The nearest substitutes are the undocumented `querydata` endpoint for (a), and Kerberos delegation or a custom security extension for (b). When the report is a live connection to an external SSAS model, the SSAS pattern applies directly and PBIRS can be bypassed for querying, which is the one case with a clean answer.

### Gaps
- No Tableau source read here explicitly confirms that VDS queries apply the JWT user's row-level security or user filters; the docs pages fetched did not address it.
- MicroStrategy and Cognos were not researched.
- No official Qlik reference page for the `X-Qlik-User` header was retrieved; the evidence is a Qlik-authored example README and community answers. A 2023 Qlik security fix disallows header-auth header names containing "X-Qlik-User", which affects header authentication config rather than certificate connections. — [Qlik Community support article](https://community.qlik.com/t5/Official-Support-Articles/QS-Header-Authentication-Error-when-using-X-Qlik-User-hdr-quot/ta-p/2436941)
