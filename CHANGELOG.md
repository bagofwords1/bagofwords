# Release Notes

## Version 0.0.672 (January 1, 2027)
- Added a step-by-step wizard for creating an agent, with a step for each connection, tool set and file upload picked (#2416)
- Added sharing an agent with people, groups or everyone while creating it (#2416)
- Added an About screen before a connection's form: what it provides, its tools, how people sign in and what to have ready (#2425)
- Added a setup screen after connecting that lists what was found, with "Create an agent" as the next step (#2425)
- Added running a folder's evals as a suite from the page, the tree and chat (#2421)
- Added the name, files and mode to the eval editor (#2421)
- Added a run's folder, focus and used agents to the trace (#2422)
- Added "Trust Server Certificate" for SQL Server (#2422) — off by default
- Added a confirmation before giving a role to several members (#2422)
- Added a choice when someone else changed the instruction you are editing (#2422)
- Changed a new agent to stay a draft until "Create agent" (#2416) — closing the wizard asks, then discards it
- Changed AI instructions in the new-agent wizard to run only from "Learn with AI" (#2416)
- Added waiting for sub-agent turns to the completions API — `?wait=sub_agents` on `POST /reports/{id}/completions`
- Changed the connection form to one column, with short help under each field and optional settings folded (#2425)
- Changed eval runs to run on the server and finish when the page is reloaded or closed (#2421)
- Changed an eval without checks to show "No checks" and not count as passed (#2421)
- Fixed a saved query showing a reader's earlier rows after their row access changed
- Fixed runs started through the API or MCP ending before their sub-agents had answered
- Fixed an eval without checks counted as passed by API clients — results carry `unchecked`
- Fixed moving a folder's eval through the API answering as if it had moved
- Fixed two parameters of one name accepted on a global saved query
- Fixed creating an agent in training losing its result when a connection's tools could not be read
- Fixed refreshing the tools of a server that is down answering with a server error
- Fixed a Custom API tool path without a leading slash
- Fixed the Custom API tool editor and MCP identity mappings on phone screens
- Fixed correct answers sometimes judged as failed in evals (#2421)
- Fixed editing an eval dropping its files and mode (#2421)
- Fixed eval results changing after Stop (#2421)
- Fixed one eval that cannot run blocking the rest of its suite (#2421)
- Fixed the "Add instructions" step being skipped in onboarding (#2416)
- Fixed tool calls rejected when a smaller model sent a list as text or a prefixed tool name (#2423)
- Fixed instructions saved at the same moment undoing each other (#2422)
- Fixed an edited saved query returning its old rows (#2422)
- Fixed mentions so they follow each person's own access (#2422)
- Fixed a picked agent being dropped when it needs sign-in first (#2422)
- Fixed sub-agents missing the rules of their folder (#2422)
- Fixed the Monitoring agent filter changing the agents of the next chat (#2422)
- Fixed a description being lost when creating an agent (#2422)
- Fixed straight quotes turning curly in answers (#2422)
- Fixed "Tables reloaded" shown when the reload failed (#2422)
- Fixed the count in "All instructions" (#2422)
- Fixed deleting a folder over the API without saying what it holds (#2422) — send `mode=keep` or `mode=contents`

## Version 0.0.671 (January 1, 2027)
- Fixed the tool approval card disappearing after a page refresh (#2417)
- Fixed agents disappearing from the list when only tool connections were left on them (#2418)
- Fixed agent tool settings that looked saved when the change was refused (#2418) — the control goes back and says why
- Fixed tools that could be switched on for an agent while off on the connection (#2418) — they are marked, with a link to change it
- Fixed a renamed custom API tool losing its rules (#2418)
- Fixed the add, edit and delete buttons for tools in the new-agent wizard and setup pages (#2418)
- Fixed "Tools refreshed" shown for a server that could not be reached (#2418)
- Fixed a test of unsaved connection settings marking the live connection as down (#2418)
- Fixed testing a saved MCP connection without entering its token again (#2418)
- Fixed the tools list being cut off on narrow screens (#2418)
- Added Settings and Tools tabs when editing an MCP server or custom API (#2418)

## Version 0.0.670 (January 1, 2027)
- Added watches: a query checked daily or every few minutes, with an alert or a prompt run when its result matches a rule (#2387) — Automations → Watches, "Create watch" on any result, or ask in chat
- Added running a watch's prompt in the conversation it was made in, with its checks in the conversation's summary (#2387) — or choose a new session each time
- Added sharing a watch with people, groups or everyone (#2387) — each person's checks use their own access, and each chooses whether the prompt runs by itself
- Added limits for watches in AI Settings (#2387) — on by default, at most every minute, every hour when shared, and 10 automatic prompt runs a day
- Added a check of every answer that names the problem, with a quote, the cause and a suggested fix (#2414) — replaces the 1-5 judge scores; scores no judge gave are cleared
- Added your own yes/no questions for the judge, per organization and per harness (#2414) — up to 10 each
- Added Freshdesk as a data source, with tools that act on tickets with each person's own key (#2411) — changes are off by default and ask first
- Added SOLIDWORKS PDM Professional as a read-only data source (#2412)
- Added reading SOLIDWORKS and STEP files in every file source, with a 3D view for STEP (#2412)
- Added XPLG (XpoLog) as a read-only data source for logs, monitors, saved searches and dashboards (#2410) — beta
- Added SolarWinds Platform (Orion) as a read-only data source for nodes, alerts, events, metrics and changes (#2410) — beta
- Added the tables, files and agents each dashboard reads, and who opens it, to Monitoring → Dashboards (#2402)
- Added copying an agent's evals when cloning it (#2395) — on by default; pick "None" to leave them out
- Added promoting draft evals from the editor and several at once (#2397)
- Added showing and citing browser screenshots in answers (#2396)
- Added the side panel to a new conversation before the first question (#2394)
- Added the selected agents to the top of the agent picker, with one click to remove (#2413)
- Added "Save Query" to citation previews (#2387)
- Added replacing the encryption key without re-entering credentials (#2390)
- Changed stored secrets to AES-256-GCM (#2390) — set `encryption_at_rest_format: fernet` to keep new ones readable by older releases
- Changed deleting a report to also stop its conversation link, scheduled tasks and webhooks (#2409) — published dashboards stay live
- Changed conversations shared by link to open from the link only, not from others' lists (#2409)
- Changed HTML in chat answers to formatting only (#2400)
- Changed the Knowledge card to start collapsed when nothing changed (#2404)
- Fixed folder conversations failing after the first question (#2391)
- Fixed a cloned or new agent opening read-only until the page reloads (#2393)
- Fixed evals counting a model or judge error as a pass or a failure (#2406)
- Fixed eval runs staying "in progress" after a refusal or a server stop (#2406)
- Fixed an LLM provider being saved without its models when one of them is invalid (#2406)
- Fixed connection tests waiting forever on a database that never replies (#2408)
- Fixed server errors on taken names, out-of-range values and schedules that can never run (#2405, #2408, #2409)
- Fixed sign-ups that failed halfway leaving an account with no organization (#2405)
- Fixed an empty page when a session ends, which now leads to sign-in and back (#2405)
- Fixed settings pages showing defaults as saved values, and several pages cut off on phones (#2407)
- Fixed runs ending in an error when a model without vision takes a browser screenshot (#2399)
- Fixed the browser refusing an allowed site typed without a trailing slash, and not naming a blocked redirect host (#2398)
- Fixed long files being read only in part (#2401)
- Fixed long Bedrock replies stopping at 8K tokens, and cut-off SageMaker replies looking complete (#2392)
- Fixed missing translations in eight languages (#2403)
- Fixed security vulnerabilities in dependencies: `pyarrow` (CVE-2026-111497), `serialize-javascript`, `tar` and `ws` (#2388, #2389)

## Version 0.0.669 (December 30, 2026)
- Added SAP Business One as a read-only data source, with a shared account or each member's own sign-in (#2375)
- Added secrets: passwords and API keys the agent can use in the browser, web requests, connector tools and code without seeing the value (#2386) — Profile → Secrets for your own
- Added organization secrets, shared with people, groups, roles or everyone (#2386) — Admin → Secrets; new "Create secrets" and "Manage secrets" permissions, off by default
- Added replacing an agent's file: uploading the same name asks to replace or keep both, and queries, broadcasts and dashboards follow the new content (#2367)
- Added "Restore previous version" for a replaced agent file (#2367)
- Added copying an agent's saved queries when cloning it (#2372) — on by default; pick "None" to leave them out
- Added instruction changes waiting for approval to a cloned agent, still waiting (#2371) — with "Copy"
- Added "Send scheduled runs without approval" to the Broadcast panel (#2368) — off by default; shown when the organization setting allows it
- Added zoom buttons to PDF previews in chat, and fitted pages to the screen on iPhone (#2379)
- Added output tokens per second for each step of a run's trace (#2374)
- Added worker memory to the backend log, with a warning naming what ran each time a worker grows by 500 MB (#2384) — `BOW_MEMORY_LOG_INTERVAL_S` (default 300, 0 = off)
- Added optional replacement of a worker after a number of requests (#2384) — `UVICORN_MAX_REQUESTS` (off by default, needs 2 or more workers)
- Changed `load_entity("<name>")` to read only saved queries of the agents the code runs with (#2370) — a dashboard that reads another agent's query by name now fails; use the query's id
- Changed broadcasts written by the agent to be refused when the message has an unknown field or no `{{ai}}` for the AI text (#2378)
- Fixed "Shared with me" missing dashboards whose link opens, and links closing after the publisher stopped managing an agent (#2381)
- Fixed Edit doing nothing for a dashboard's author who no longer manages one of its agents (#2363)
- Fixed "Share" being refused when cloning an agent whose pending instruction changes were all decided (#2373)
- Fixed running a folder's evals from a conversation (#2364)
- Fixed evals hanging when a stage is delegated to one of the eval's agents (#2366)
- Fixed sub-agents being unable to read or search skills and instructions (#2365)
- Fixed Monitoring not naming the agent an MCP call went through when several agents share the connection, failed calls included (#2385)
- Fixed a wrong table name being reported as a table an admin has to enable (#2380)
- Fixed Hebrew and Arabic WhatsApp chat replies showing lists left to right (#2382)
- Fixed the result of "Send me a test" being hidden below the Broadcast panel's buttons (#2369)
- Fixed one source of app memory growing with every new question and every new combination of agents asked (#2384)
- Fixed long text without spaces stretching the conversation sideways (#2377)

## Version 0.0.668 (December 28, 2026)
- Added thumbs up / down on answers in an app's own chat, embedded apps included (#2358)
- Added Security settings: how long web sessions, linked chat identities, personal API keys and MCP / OAuth connections last (#2357) — Admin → Security; defaults keep the current behavior
- Added Sign in and Sign out to KMS Lighthouse secret-key connections, and setup by an admin with no KMS user (#2344)
- Added a Harness row and fly-out submenus to the prompt box's compact "+" menu (#2355)
- Changed a linked chat identity (WhatsApp, Slack, Teams, Google Chat, email) to stop answering once its account is no longer active (#2357)
- Changed the broadcast approval card to stay open until someone answers it; the agent's run ends when the samples are ready (#2351)
- Fixed a run waiting for approval looking like it was still running, in the trace and on the broadcast card (#2350)
- Fixed revising a broadcast through the agent removing its recipients and resetting its channels (#2348)
- Fixed raw rows being added under an AI-written broadcast message (#2349)
- Fixed the minus of negative numbers showing on the right in Hebrew and Arabic broadcast messages (#2352)
- Fixed the Broadcast panel not refreshing when the agent revises the broadcast (#2351)
- Fixed reruns and scheduled runs of a query reading the wrong attached file (#2353)
- Fixed custom API connections turning "Not connected" when the base URL answers 401 or 404 (#2356)
- Fixed "Test connection" on a saved custom API not using the saved credentials (#2356)
- Fixed deleting a custom API or MCP connection after a member set their own policy on one of its tools (#2354)
- Fixed the trash button on a connection in an agent's Tools panel doing nothing (#2354)
- Fixed eval runs showing "—" for deleted tests, and added the error reason to each test's row (#2347)
- Fixed "Agent failed: greenlet_spawn…" when asking the agent to move a folder's evals to another suite (#2346)

## Version 0.0.667 (December 27, 2026)
- Added fine-tuning open-source models and training decision models on your agents' data, from a Training-mode chat (#2326) — enterprise preview, off by default: AI settings → Model training
- Added Models to Agents: status, test scores, comparison with the current model, and the training data behind each model (#2326)
- Added assigning a trained model to an agent or a folder of agents, with automatic routing to it (#2326)
- Added "Test in chat" for trained models, and "Try it" for decision models (#2326)
- Added the "Train models" and "Manage models" permissions for agents and folders (#2326)
- Added the "Prepare training data" skill (#2326)

## Version 0.0.666 (December 27, 2026)
- Added private conversations in Monitoring: a run that uses a personal connector (a mailbox, chat, drive or app each person signs in to) shows who, when, tools and cost, but not what was asked or answered, to admins too (#2339) — on for personal connectors, including existing ones and their past runs
- Added a Monitoring level per connection, "Full" or "Metadata only" (#2339) — Manage connection → Monitoring; full admins only
- Added enforcing private Monitoring for every personal connector (#2339) — AI settings, "Keep personal connectors private in Monitoring"
- Added an audited reveal of one private conversation for full admins (#2339) — AI settings, "Full admins can view private content" (off by default)
- Added approved email domains for the agent's notifications: people outside the organization on a domain an admin approves get the email (#2338) — Settings → SMTP, "Email people outside the organization" (off by default)
- Changed one notification to reach up to 50 people, from 20 (#2338)
- Added Allow / Deny for tools that ask before they run to an app's own chat (#2336) — embedded apps: per connected application, off by default
- Added each run's folder and the agents it tried to the Monitoring run list, and a folder filter (#2333)
- Added `folder:` to the Monitoring search and to chat questions about runs; `agent:` also finds runs with a call on that agent (#2330, #2337)
- Added signing each member in to KMS Lighthouse by email with one secret key (#2335, #2341) — "Send token as": Authorization header or URL parameter
- Fixed chat questions about a folder's failed MCP calls returning nothing (#2330)

## Version 0.0.665 (December 27, 2026)
- Added running IBM Cognos Analytics reports and model queries on servers without REST report execution, such as 11.x and 12.0.x, through the Mashup Service (#2329) — Advanced → Mashup Service path

## Version 0.0.664 (December 27, 2026)
- Added sharing a dashboard of an agent's usage with people who don't manage the agent; prompts, answers and code stay with its managers (#2324) — publish older dashboards again first

## Version 0.0.663 (December 26, 2026)
- Added a Dashboards tab to Monitoring: dashboards created, shared and public, with views and last viewed (#2321) — full admins only
- Added "Who viewed it" to a dashboard's Analytics, with viewers' names (#2321) — full admins only
- Added answers about the organization's dashboards in Training-mode chat and over MCP (#2321) — full admins only
- Added choosing the harness an app's chat runs with (#2318) — app Settings → Viewers → Harness
- Added "Clean context" to custom decisions: your own rule for what leaves the agent's context (#2320)
- Added "Use model", "Add agent" and "Start fresh" to custom decisions, and a Decisions tab in the prompt box's harness window (#2305)
- Added encrypted gateway headers to KMS Lighthouse connections behind an API gateway (#2312) — Advanced → Gateway headers
- Added a Kind to each model of an LLM provider, so decision models can be tested and saved (#2316)
- Added API key, session token and role sign-in for AWS Bedrock to onboarding (#2316)
- Added the model that answered each check to the run trace (#2316)
- Changed "Clean context" to cover every tool's results and instructions that do not apply, not only tables (#2318)
- Changed decision steps in a conversation to hide scores and model names; people who manage settings or harnesses still see them (#2305)
- Changed onboarding to require a passing model test and at least one chat model (#2316)
- Fixed an agent's harness, with its checks and limits, not applying to chats sent from the web app (#2322)
- Fixed long results staying in the agent's context during a run after it had read them, or when asked not to keep them (#2317, #2319)
- Fixed the default decision model not being clearable (#2317)
- Fixed "New harness" missing from the prompt box when no harness exists (#2314)
- Fixed adding an LLM provider again after deleting it (#2316)

## Version 0.0.662 (December 25, 2026)
- Added Grafana Loki as a data source: search and count logs with LogQL (#2289)
- Added Grafana Tempo as a data source: search traces and measure latency with TraceQL (#2290)
- Added 30 MCP servers to the connector catalog (#2302)
- Added API key sign-in to the Linear connector, next to per-user sign-in (#2294)
- Added Linear as a source for triggers and report webhooks: start an agent run from a ticket event, verified with Linear's own signing key (#2291) — Automations → Triggers, "Source"
- Added custom decisions: your own yes/no checks on a run that tell the agent, block the run or only record it (#2305) — Admin → Harnesses
- Added answers about BOW itself in chat, from its own docs with a link (#2306) — AI Settings, "BOW Help" (on by default)
- Added a role permission for sharing dashboards with the whole organization or by public link (#2300) — on for every existing role
- Added who holds each role to the Roles page, and one panel for a group's members, roles and details (#2303)
- Added spend per user and per group to Monitoring → Cost, with a trend line per top row, search and paging (#2308)
- Added MCP tools to find saved queries and artifacts, publish and share them inside the organization, list eval suites and upload files; documents can be written over MCP (#2311)
- Added your own roles and groups to Account Settings (#2292)
- Added Account Settings to the app launcher, so app users can edit their name and photo (#2299)
- Added emails to approvers when a broadcast run waits for them, and to the owner when a broadcast is paused (#2285) — on by default, switch per broadcast
- Added several dates in the month to a broadcast schedule (#2283)
- Added accepting or dismissing an instruction rejected as overfit, from its card in chat (#2277)
- Added an API call that stops a report's running agent turn by report id (#2295)
- Added New suite and New test buttons to a folder's Evals row in the Agents tree, with suites opening to their tests (#2301)
- Changed step outcomes for the last 7 days to be filled in on server start, without a script (#2287)
- Changed the model picker to show the default model's name instead of "Auto" when auto-routing is off (#2309)
- Changed requested PDFs and images to show below the completed answer (#2307)
- Changed PDF upload previews to be skipped for files over 10 MB (#2279)
- Changed Google MCP connections to ask for consent at each sign-in, so the sign-in lasts (#2302)
- Removed the "weekdays" option from broadcast schedules; pick "week" and the days instead (#2284)
- Fixed Hebrew and Arabic broadcasts on WhatsApp laid out left to right (#2282)
- Fixed Run now in a scheduled task's summary removing the task's agents (#2296)
- Fixed the organization's language not reaching existing members after a change (#2297)
- Fixed blank errors when an MCP connection fails (#2298)
- Fixed Fabric access rules refusing views, and keys of different integer or text types (#2288)
- Fixed run lookups by the user message's id, tool output search and unknown agent names in the chat's BOW source (#2286)
- Fixed an access-rule refusal on a saved query run not being shown to the reader (#2280)
- Fixed connections without access rules being unreachable next to one that has them (#2281)
- Fixed a PDF memory-exhaustion denial-of-service in upload previews by parsing them in a memory-capped process (#2293)

## Version 0.0.661 (December 22, 2026)
- Added an org chart view to the Agents page: folders and agents as cards, with search, zoom and a details panel (#2266)
- Added who has access to each folder and agent in the org chart: everyone, a group or only you; names show only to managers (#2266)
- Added one Share window for folders and agents, with roles, an "Everyone" switch and where inherited access comes from (#2266)
- Added creating an agent or folder inside a folder, from the + on its card in the org chart (#2266)

## Version 0.0.660 (December 22, 2026)
- Added WhatsApp voice messages: transcribed with OpenAI or Azure Speech and answered like a typed question (#2264) — WhatsApp settings, "Voice messages" (Automatic by default; a model or Off)
- Added automatic activation of new tables for an agent, per connection, with include and exclude patterns (#2258) — Tables page, cog next to Reload (off by default)
- Added a schedule builder for broadcasts in place of raw cron, with the next send shown in the organization timezone (#2267)
- Added a details window in Automations → Broadcasts, with every run and its recipients (#2268)
- Added broadcast scheduling from chat: the agent saves the schedule on the broadcast, not as a scheduled task (#2269)
- Added a Broadcasts section to a conversation's Summary (#2265)
- Added the saved queries a result read to its card and to the query editor: name, the values it ran with, the date of its rows and the row count (#2246)
- Added Claude Sonnet 5.6 to the Anthropic models (#2271)
- Added importing a `.md` file as an instruction into an agent or folder, from the arrow on the Add button (#2273)
- Added saved query search for the agent, by title, description or former name, shown as a card in chat (#2261)
- Added "Include code and data" to sharing a conversation: the owner chooses whether the link carries each step's code and rows (#2275) — off for public links and for links shared before this release
- Added a warning when Email is chosen for a broadcast and no SMTP server is configured; people only email could reach count as unreachable (#2265)
- Changed WhatsApp answers with several items to one item per line, with a 👀 reaction when the agent starts on real work (#2260)
- Changed a broadcast's "Send me a test" to report each channel's outcome instead of failing with "Something went wrong" (#2265)
- Changed the share dialogs for conversations, dashboards and folders to always show the link, with Copy link beside it; when the browser blocks copying, the link is selected (#2274)
- Changed clarifying questions in chat to stay open after they are answered or skipped (#2272)
- Fixed an agent step spinning forever at "Planning (action)": a step that never returns is stopped, shown as failed with the reason, and the run continues (#2262)
- Fixed the agent having no broadcast tool in training mode, and failing to create a broadcast when it passed a wrong table id (#2265)
- Fixed broadcast merge fields with Hebrew or other non-Latin names staying unfilled (#2265)
- Fixed the WhatsApp broadcast test failing for a person linked from two numbers; the most recently used number gets it (#2265)
- Fixed a weekly broadcast schedule showing its next send a day late and in the server's timezone (#2267)
- Fixed collaborators on a broadcast getting an access error when opening it from Automations → Broadcasts (#2268)
- Fixed answers built on a saved query with parameters filtering an old stored result; the agent runs the query with the values asked for (#2244)
- Fixed the agent not finding saved queries for questions in Hebrew, Arabic and other non-Latin scripts: matches are shown in full and every other saved query is listed by title (#2261)
- Fixed Run in the query editor failing with "was not pre-loaded" for code that reads a saved query (#2246)
- Fixed the conversation jumping to the bottom when a block is opened or closed (#2246)
- Fixed Claude Sonnet 5.5 cached reads being costed at twice the published rate; existing usage records are not recalculated (#2271)
- Fixed shared conversations in Hebrew and Arabic opening left to right (#2275)
- Fixed tool rows in chat showing an expand arrow that opened an empty space (#2272)
- Fixed dashboard charts with a filter value failing in background runs on PostgreSQL (#2256)
- Fixed a PDF memory-exhaustion denial-of-service by updating `pypdf` to 7.4.2 (#2259)

## Version 0.0.659 (December 21, 2026)
- Added IBM Cognos Analytics as a data source: query data modules and packages, run saved reports with prompt values, with reports and dashboards indexed (#2247)
- Added User Headers to Custom API connections: each call carries the signed-in user's email, name, id, role or a directory attribute as HTTP headers (#2240)
- Added Claude Opus 5.6 to the Anthropic models; Claude Opus 5.5 is off by default (#2249) — Opus 5.6 requires 30-day data retention
- Added WhatsApp, Google Chat and Excel to the instruction channel picker, down to one WhatsApp number when several are connected (#2250)
- Added questions about photos on WhatsApp: photos sent together become one question with one answer, and voice notes or videos get a reply saying they can't be read (#2253)
- Added chart colours on request, in reports and in chart images (#2254)
- Changed chart images sent to WhatsApp and Slack to be drawn like the figures in a report, with number formats, column titles and right-to-left (#2254)
- Changed WhatsApp replies to drop the automatic 👀 and ✅ reactions; the agent can react to a message itself, such as 👍 to a thanks (#2255)
- Changed the agent-trace button on a report to show for everyone who can open the trace, including the author of a folder conversation (#2241)
- Changed durations, file sizes, relative times, numbers and dates to one format on every screen, with dates in the organization timezone (#2232)
- Changed 184 backend `print` messages to INFO log lines with timestamp, level and logger name (#2232)
- Fixed multi-select dashboard filters failing with "Refused by access rules" on connections with access rules (#2243)
- Fixed instructions set for MCP not loading in MCP clients, and web-app instructions loading there (#2250)
- Fixed chat tables in Hebrew and Arabic answers aligning text to the left, and the expanded table ignoring the answer's direction (#2248)
- Fixed files the agent makes not arriving on WhatsApp; a file WhatsApp refuses is followed by a notice with a link to the report (#2252)
- Fixed report figures showing percentages of 1 or less 100 times too high (#2254)
- Fixed answers under 10 characters not being sent to Slack, Teams, WhatsApp and Google Chat (#2255)
- Fixed the account verification page showing Slack and "Unknown error" for WhatsApp and Teams links (#2239)
- Fixed the Knowledge screen writing an access-denied audit entry for members who can't manage instructions (#2239)
- Fixed a request denial-of-service by updating `starlette` to 1.11.2 (#2238)

## Version 0.0.658 (December 20, 2026)
- Added harnesses: named changes to the AI settings for all conversations or for specific agents, with their own permissions and locked settings, picked in the prompt box (#2225) — Admin → Harnesses
- Added decisions: a decision model makes the agent's opening choices in one fast call, and optionally before each step (#2225) — AI settings, "Default decision model"
- Added WhatsApp as a broadcast channel: sent inside the 24-hour window, otherwise when the person next writes, then by the next channel (#2233) — AI settings → Broadcasts, "WhatsApp wait (days)" (default 7)
- Added warnings before removing or deleting a connection that published dashboards use, and a notice to each dashboard's owner with Fix with the agent (#2234)
- Added custom table refresh on weekdays, chosen days, monthly or every N hours, and a load-once option (#2235) — Cache tab, "Refresh automatically"
- Added an outcome for each step and run in monitoring data: a call that returned an error or no rows is no longer counted as a success, and shows as failed in the trace (#2237) — query keys `outcome`, `tool.outcome`
- Added changing the organization's branding from chat, confirmed on a card that lists every change (#2231) — admins only
- Changed Link connection on an agent to a picker inside the same dialog, with search and multi-select (#2230)
- Fixed the "Thinking…" label in reports and shared links being smaller than the text around it and never translated (#2230)

## Version 0.0.657 (December 19, 2026)
- Added Settings → Branding: an organization's own colours, fonts, corners, tagline and home page picture and greeting, with starter themes (#2224)
- Added branding for new dashboards: the organization's colours, fonts, corners and logo (#2229) — Settings → Branding, "Use this branding in dashboards" (off by default)
- Added Tableau sign-in with a connected app (Direct Trust), as a service account or as each member, and a limit on which Tableau projects a connection reaches (#2218)
- Added a browser identity per browser connection (user agent, locale, time zone, window size) and an opt-in stealth mode (#2223)
- Added warnings before changing or deleting a saved query that published dashboards read, and a notice to each dashboard's owner with Fix with the agent (#2210)
- Added a per-organization Landlock setting for running generated code (#2215) — AI settings → Sandbox, "Landlock" (Default / Yes / No)
- Changed the Invite Member dialog to say why an address can't be invited (#2220)
- Changed per-user Exchange connections to require each member's own sign-in, with a way to replace a saved Windows login (#2213)
- Removed the legacy `/old_agents` pages and the v2 planner (#2194) — `BOW_PLANNER=v2` now runs v3
- Fixed Power BI Reindex failing for users with more than 60 item-shared models (#2221)
- Fixed Edit on a result card in a run's trace doing nothing; it opens a run-only editor, or Edit a copy (#2212)
- Fixed a wide table in the dashboard chat pushing the whole answer sideways; the table scrolls inside its bubble (#2219)
- Fixed charts in an answer waiting about 12 seconds to draw on PostgreSQL deployments (#2228)
- Fixed images not rendering in shared and exported documents (#2194)
- Fixed server errors on report summary, saving column-level security and running a protected saved query with edits (#2194)
- Fixed indexing failing when a data source returned names or values with a NUL byte or a broken character (#2216)
- Fixed large cache refreshes failing with a DuckDB internal error when the table changed shape mid-load (#2217)
- Fixed QVD refreshes running out of memory on wide files (#2211)
- Fixed a multipart upload denial-of-service and an upload path traversal by updating `starlette` and `python-multipart` (#2226)

## Version 0.0.656 (December 16, 2026)
- Added `llm` functions in generated code that classify, filter, score, extract or rewrite a whole column (#1950) — AI settings, "LLM functions in code" (off by default)
- Added `llm.decide` for asking several questions about every row in one request, with saved answers, resume after a stop, and live progress (#2137) — AI settings, "Default decision model" and "Keep LLM answers (days)" (default 90)
- Added background tool runs: a slow step can keep running while the conversation goes on, with Run in background and Stop (#2138) — lab setting "Background tool runs" (off by default)
- Added running a full agent turn over MCP, with progress, tasks, cancel and a run viewer (#2196) — `run_completion`
- Added the running Bag of Words version and its release notes over MCP (#2148) — `get_server_info`
- Added BOW skills over MCP for clients that support the Skills extension, and training mode in `run_completion` (#2206) — `mode: "training"`
- Added listing eval suites and moving eval cases between suites, creating a suite if asked, from a training chat (#2205)
- Added Workday and Sage Intacct as data sources (#2207)
- Added hiding the shared username and password on per-user Exchange Server connections (#2192)
- Added a "List values per person" row mode to connection access rules, so a rule names which people or groups see which values, with no entitlement table (#2197)
- Added running indexed SQL Server stored procedures from the agent, with every result set returned (#2199) — connection setting "Allow the agent to run indexed procedures" (off by default)
- Added a refresh timeout per cache, with an organization default (#2200) — AI settings, "Cache refresh timeout (minutes)"
- Renamed Custom tables to Cache and turned it on by default (#2200)
- Changed new reports to open on Auto in the model picker instead of pinning today's default model; existing reports keep their model (#2201)
- Changed the agent evals panel to open on Tests, with an "Open test case" link from each run result (#2203)
- Changed the MCP server's reported name to `bow`, titled "Bag of Words" (#2196) — existing client configs keep working
- Fixed Snowflake semantic view comments, synonyms and verified queries not reaching the agent (#2193)
- Fixed Publish failing with "Something went wrong" on dashboards over a personal OAuth connection whose token refresh is refused (#2149)
- Fixed Publish failing when a dashboard's thumbnail could not be copied; other publish failures now name the step they stopped at (#2149)
- Fixed per-user Jira Data Center and Teamcenter connections having no tables after a member saved their own token, until Re-index (#2195)
- Fixed documents the agent read not opening on mobile; they now open full screen (#2191)
- Fixed the page shown in an answer for a document the agent read rendering at half width on desktop (#2191)
- Fixed large cache refreshes running the server out of memory; loads now commit in chunks and stay all or nothing (#2204)
- Fixed agent import turning every instruction Inactive; instructions and saved queries keep their exported status (#2202) — the "Publish imported instructions" toggle is removed
- Fixed MCP artifact edits from an older version dropping later edits (#2196)
- Fixed a training chat being able to file an eval case into a project folder's suite (#2205)
- Fixed the MCP artifact viewer showing "Artifact runtime could not load" in external MCP clients (#2196)

## Version 0.0.655 (December 16, 2026)
- Added API, OAuth and MCP access for app users, while the browser still shows them only their apps (#2189) — role permission "Use BOW through the API" (on by default for app users)
- Added inbox and email alerts to connection admins when a shared connection's indexing fails, and when it recovers (#2187)
- Fixed Push to Git failing on an instruction left with no agent or folder (#2177) — such instructions are now listed as "No agent or folder" in All instructions for managers to re-attach or delete

## Version 0.0.654 (December 14, 2026)
- Added querying Windows event logs (`.evtx`) on network-directory connections, by time, Event ID and provider (#2130)
- Added AppDynamics tables for where a slow request spent its time, which Analytics fields exist, and Mobile crash groups and crash rates (#2131)
- Added ADQL queries over any AppDynamics event type, not only Browser and Mobile (#2124)
- Added creating skills, setting a skill's description, and telling skills from rules over MCP (#2116) — `kind` and `description` on the instruction tools
- Added designing the welcome email in HTML, with upload and a live preview (#2126) — Settings → SMTP, Format: HTML
- Added editing the built-in app_user role's permissions (#2127)
- Added a setting for how many characters of one cell the agent reads (#2128) — `llm_preview_max_cell_chars`, AI Settings → Limits (default 10,000)
- Added a "First sign-in" tag and an "auth · first login" filter to Audit Logs (#2122)
- Added per-user prompt rate limits per minute, hour and day, and a per-hour webhook limit (#2135) — AI settings, Rate limits and Workspace (off by default)
- Added a Refresh artifact button that loads a dashboard's newest version, or reloads the open one, without rerunning its queries (#2120)
- Added opening and downloading files from an agent's Files tab and the Files page (#2121)
- Fixed MCP clients on older protocol versions failing to connect (#2125)
- Fixed copy buttons copying nothing on installs served over plain http (#2133)
- Fixed Manage model access showing no users, groups or roles the first time it opens (#2134)
- Fixed Log out staying in the app when the session had already been ended in another tab or device (#2136)
- Fixed packet captures marked permanently failed when the decoder sandbox was briefly unavailable (#2129)
- Fixed unlinking a connection from an agent failing with only "Internal server error"; the error now says why (#2123)
- Fixed downloads of files with a non-Latin name and no extension failing (#2121)
- Fixed SQL Server queries with `(NOLOCK)` or `WITH (NOLOCK)` before a table alias being refused as unverifiable (#2119)
- Fixed ordinary T-SQL (`N'...'` text, sized casts, `CONVERT`, `ISNULL`, `TRY_CAST`, date and string functions) being refused on Fabric and SQL Server connections with access rules (#2140)
- Fixed the wide default scrollbar on the sidebar's project and report lists (#2117)
- Fixed high-severity vulnerabilities in the libraries behind the MongoDB, PDF and Salesforce integrations (#2114)

## Version 0.0.653 (December 14, 2026)
- Added context profiles (Auto, Slim, Compact, Regular) that fit the agent's prompt and tools to each model (#2103) — on the model card, or org-wide in AI settings, Tools & MCP (default Auto)
- Added a per-tool Default / Always on / Off override in AI settings, Tools & MCP (#2103)
- Added a "Defer rarely used tools" AI setting that loads rarely used tools only when needed (#2103) — off by default; AI settings, Tools & MCP
- Fixed the agent repeating the same tool call or answering with code on models that reason out loud, such as gpt-oss (#2103)
- Fixed empty dashboard cards when a panel was given data but no chart inside it (#2103)

## Version 0.0.652 (December 13, 2026)
- Added a refresh button and Last 15 minutes / hour / 4 hours ranges to Diagnosis, with a time of day in the custom range and minute bars in the chart (#2106)
- Added auto-connect of organization members to the BOW MCP server from Claude, through the organization's identity provider or Claude organization (#2112) — OAuth app → Enterprise-managed access
- Added automatic discovery of AppDynamics Browser and Mobile apps, and optional read-only Analytics (ADQL) queries over their events (#2111)
- Added opt-in indexing of Athena's information_schema (#2104) — Index information schema on the connection; not available with unified tables
- Added a search index for shared mailboxes on Outlook and Exchange Server, for emails only or emails and the text of their attachments (#2113) — Search index, in the connection's settings (off by default)
- Added reading an email's attachments by id from `read_email`, and a `source` choice (index, live or both) on `search_email` (#2113)
- Fixed Diagnosis filter value search finding only values that start with the typed text (#2105)
- Fixed slow Monitoring pages in organizations with many agent-folder conversations (#2109)
- Fixed suite runs failing on eval folders that hold only drafts: the run button is hidden and the error names the drafts (#2107)
- Fixed builds failing on self-hosted models that reject a required tool call, such as gpt-oss on vLLM (#2108)

## Version 0.0.651 (December 13, 2026)
- Added Starburst and Trino to the connectors whose custom tables can be cached, with a cost estimate before the query runs and Stop cancelling it on the cluster (#2099)
- Added calendar tools to Outlook and Exchange Server: list and read events, find meeting times, and on Outlook create, change, answer and cancel events (#2102) — off until an admin turns them on in the connection's Tools tab
- Added per-user database sign-ins to the home page's sign-in strip, ranked by how many agents each sign-in unlocks (#2100)
- Fixed the sign-in strip's list on phones opening upward under the prompt box (#2100)

## Version 0.0.650 (December 12, 2026)
- Added dashboard components on by default for new dashboards, with saved data bindings kept through edits and previews (#2095)
- Added GPT-6.3 Astra to the OpenAI models, replacing GPT-6.2 Astra (#2098)
- Changed Claude Haiku 5.5 to be the default small Anthropic model, and turned off GPT-6.1 and older OpenAI models and superseded Claude models by default (#2098)
- Added a native GitLab connector with per-user OAuth sign-in and merge request review tools (#2094)
- Added Stop to the query editor, table preview, custom table preview and widget re-runs, cancelling the query at the source (#2087)
- Added background refresh jobs for cached tables: stoppable, with a step-by-step log, failure reason and automatic retries (#2086)
- Added choosing which agents a new cached table is added to (#2086)
- Added updating an existing saved query from the Save Query dialog instead of always creating a new one (#2037)
- Added number formats for tables on request, such as thousands separators, no decimals, currency or percent (#2084)
- Added a query cost check that judges generated SQL before it runs on the source (#2058) — `enable_query_cost_check`, Settings → AI → Limits (off by default)
- Added inviting several members at once from the Invite Member modal (#2076)
- Added a Max Rows per File setting for QVD connections to load only the first N rows of oversized files (#2077, #2079)
- Added indexing of Oracle materialized view comments as table descriptions (#2075)
- Added a Max images per request setting on the model card, for self-hosted vision models with an image limit (#2096)
- Added a strip under the home prompt box showing connectors waiting for sign-in (#2092)
- Fixed tool calls, streaming and dashboards on open-weight models (#2096)
- Fixed Max-effort Claude turns stalling on the output limit; a cut-off or classifier-refused step retries one effort level lower (#2093)
- Fixed idle database connections piling up until PostgreSQL refused new ones: pooled connections now close after 5 idle minutes (#2090) — `BOW_DB_POOL_IDLE_TTL_S`, `0` to turn off
- Fixed Oracle BI answers with wrong totals or missing rows, names that did not work in queries, and server sessions left open (#2097)
- Fixed AppDynamics queries for Browser (EUM) and Mobile apps by numeric application ID (#2088)
- Fixed the prompt box's connectors popover listing no connectors and hiding their Sign in button (#2092)
- Fixed BOW usage questions failing in folders with a company-filtered data source (#2083)
- Fixed "Back to Evals" on an eval run page returning to an empty agents screen (#2081)
- Fixed the Docker image under OpenShift's arbitrary UID and without internet access (#2082)
- Fixed broadcast attachment downloads reading files outside the uploads folder (#2074)
- Fixed a glibc vulnerability in the Docker image (#2080)

## Version 0.0.649 (December 8, 2026)
- Added an artifact_settings tool so the agent can publish, share, schedule and email the link to a dashboard it built (#2068)
- Added transferring an agent's ownership to another member, including agents whose owner left (#2064) — Agent settings → Transfer ownership
- Added saving files a web page downloads in the browser tool as conversation files the agent can read and attach (#2069)
- Added a Verify SSL switch to GitHub, GitLab and Bitbucket code connections and to instruction-sync Git repositories (#2067)
- Added access-rule exceptions: named members, groups or roles read every row of row-filtered tables (#2070)
- Added "View full run" for sub-agents, showing the child's full transcript in the side pane, and nested sub-agents in the console trace (#2071)
- Added automatic retries for failed scheduled refreshes of published dashboards, a data-freshness note on the published page, and Retry now / Retry refresh buttons for the owner (#2073)
- Added "+" on a folder's Instructions and Files rows in the agent tree (#2060)
- Fixed removed members signing in again through SSO: the domain sign-up policy re-admits them, otherwise they are told the account is disabled (#2062)
- Fixed app users being unable to sign in through OAuth clients (#2066)
- Fixed access rules for quoted PostgreSQL table names containing percent signs (#2063)
- Fixed a denial-of-service vulnerability in the API web framework (SNYK-PYTHON-FASTAPI-23787148) (#2057, #2065)

## Version 0.0.648 (December 7, 2026)
- Fixed access rules for tables whose names have hyphens, spaces, leading digits or non-Latin letters, up to 256 characters (#2061)

## Version 0.0.647 (December 6, 2026)
- Added reading Qlik (.qvf) and Tableau (.tds, .tdsx, .twb, .twbx) files as text outlines the agent can use (#2052)
- Added resuming interrupted QVD conversions from saved parts, still producing one Parquet file (#2055)
- Added preparing a per-reader dashboard for the people it was just shared with (#2044)
- Added monthly cost and tokens per model to the cost API (#2041)
- Fixed duplicate QVD conversions when several workers warm up at once: one converter runs per host (#2054)
- Fixed Docker images shipping a stub instead of the real QVD converter (#2049)
- Fixed viewer filters being lost during a scheduled dashboard refresh (#2038)
- Fixed refresh for a conversation's dashboard (#2042)
- Fixed "refresh when opened" on per-reader dashboards and on the open dashboard (#2047, #2051)
- Fixed the owner's Run missing from Settings → Refreshes (#2050)
- Fixed slow queueing of a reader's charts on open (#2048)
- Fixed indexing large PostgreSQL and SQL Server catalogs: read one schema at a time (#2045)
- Fixed agent schemas for catalogs past the SQL bind limit (#2046)
- Fixed dashboard PDF export to match the on-screen design (#2040)
- Removed the duplicate refresh icon next to Reindex (#2053)

## Version 0.0.646 (December 4, 2026)
- Added an Indexing tab to Manage connection: every indexing run with what started it, who, how long, how it ended, and its log to copy or download (#2029)
- Added dashboard folders: nest dashboards in folders and share a folder once with people, groups or the whole organization (#2015)
- Added public folders for agents: a folder manager can open a folder and what it holds to everyone in the organization (#2022)
- Added shared scheduled tasks: people an admin shares a task with turn it on for themselves and it runs as them, with their own access (#2019)
- Added sharing triggers with people, and handing a trigger to a new owner who accepts it first (#2026)
- Added broadcasts: send one message to many people, each with their own numbers from a conversation's table, by in-app, email or Slack, with review before the first send, and each person's detail rows matched to them by exact key so no one gets another's data (#2036) — Settings → AI settings → Broadcasts
- Added notices naming the published dashboards a schema change breaks, sent to their owners with a Fix with the agent button (#2009) — optional email in Settings → SMTP → Alert emails
- Added a custom welcome email for new members, with preview and test send (#2008) — Settings → SMTP
- Added Builder and Regular seat limits to licenses, with a Seat column on Members and usage on Settings → License (#2025)
- Added indexing of Oracle stored procedures, functions and packages (#2005) — "Index stored procedures & functions" on the connection
- Added per-chart dashboard loading: each chart shows its last values and updates on its own, with Stop and a run history (#2031)
- Added preparing each recent reader's charts on a dashboard schedule when readers sign in with their own account, such as Power BI with row-level security (#2032)
- Added live saved queries: a query marked Live runs each time its rows are read, with an optional "Reuse results for" age (#2033)
- Added a Verify SSL switch to Custom API and MCP connections (#2023)
- Added a Verify SSL switch to Exchange Server and SharePoint Server (on-prem) connections (#2021)
- Added reading one completion by id to poll a background run (#2020) — `GET /api/reports/{report_id}/completions/{completion_id}`
- Changed agent search to list matching agents without their schemas, so folder chats load each agent's schema only once (#2024)
- Changed a document the agent writes in your chat to open in the side pane, like a new dashboard (#2027)
- Changed links and the default sender address from bagofwords.com to bow.ai (#1949)
- Changed Trino and Starburst indexing to read one schema at a time with retries; a schema that cannot be read is skipped and keeps its earlier tables instead of failing the run (#2029)
- Renamed "Refresh shared schema" to "Reindex" (#2029)
- Fixed removing a folder in the agent picker leaving the agents inside it selected (#2018)
- Fixed long tool results filling the eval run timeline; they collapse to one line and open on click (#2017)
- Fixed a scheduled task's prompt showing raw markdown in its details view; it now renders as formatted text (#2035)

## Version 0.0.645 (December 3, 2026)
- Added restoring deleted saved queries; deleting a query or its agent no longer removes it for good (#2010) — API only: `GET /entities/deleted`, `POST /entities/{id}/restore`
- Added cited sources to the completions API: assistant completions list what their answer cites (#2013) — `citations` field and `completion.citations` stream event; send `prompt.citations: false` for plain prose
- Added a connections overview on the Agents page: "View all" shows each connection's agents, catalog size, last sync and health, with search, filters and sorting (#2014)
- Fixed an agent's published saved queries being hidden from the people who can query that agent (#2010)
- Fixed your own conversations disappearing from the sidebar and Monitoring after someone else's later activity or after you lost the folder; they stay readable (#2010)
- Fixed a saved query set to Published in the editor staying invisible to others (#2010)
- Fixed running a saved query that reads run history failing with a bare error; it now says why it was refused (#2010)
- Fixed full admins getting "Report not found" on a folder conversation after one of its agents was deleted (#2007)

## Version 0.0.644 (December 1, 2026)
- Added LiteLLM as an LLM provider: pick from the models your proxy serves, each with its context window, price and reasoning effort (#1979)
- Added automatic sync for LiteLLM providers (#1979) — "Sync automatically" on the provider, with optional adding of new models and removing of models that left the proxy
- Added Teams meeting transcripts: the agent finds your meetings and reads their transcripts with your own access (#1984) — off until an admin turns it on in the Teams connection's Tools tab
- Added a Stop button for schema indexing; it works from any server and for each user's own catalog sync (#1987)
- Added file citations: answers can cite a file the agent read, down to the page a finding is on, with a chip that previews and opens that page (#1992)
- Added access rules for DuckDB and QVD connections: live per-member row and column rules, as on SQL Server, PostgreSQL, Oracle and SQLite (#1998)
- Added Azure OpenAI through an API gateway such as Azure API Management, and query strings such as `?api-version=` in a custom provider's base URL (#2001)
- Changed schema indexing to keep what an interrupted or stopped run already read, so the next reindex continues from there (#1987)
- Fixed the effort picker offering levels on a Custom (OpenAI-compatible) provider for models that never received them (#1979)
- Fixed Vertica queries that match no rows being retried until the agent gave up; they return an empty table with its columns (#1991)
- Fixed one refused table ending the whole agent run; the agent now gets an error it can explain (#1991)
- Fixed queries that were never sent to a busy connection counting toward your query quota (#1991)
- Fixed SQLite queries refused for how their text is spelled, such as a stray carriage return; SQLite already refuses every write (#1991)
- Fixed tables in chat answers showing empty cells until scrolled, with rows hundreds of pixels tall (#1993)
- Fixed Test connection, schema refresh and the background status check failing on connections with published access rules, which marked them inactive (#1997)
- Fixed report pages scrolling the whole window when a top banner is shown, pushing the composer partly out of view (#1999)
- Fixed changing which agents an instruction applies to failing on the tables it already references, and a rejected save still changing the instruction (#2000)

## Version 0.0.643 (November 30, 2026)
- Added OpenAPI / Swagger import to the Custom API connector: paste, upload or link a spec and pick the operations to add as tools (#1988)
- Changed the IBM Db2 and IBM i connectors to Enterprise-only (#1985)
- Changed agent sandboxes to always use the `latest` sandbox images, so a BoW upgrade no longer needs new image tags (#1983)
- Fixed access rules refusing ordinary analytics SQL such as ROUND, CASE, LIKE, date grouping and window functions, with an exact reason for every refusal (#1986)
- Fixed access rules returning no rows for members whose email has capital letters (#1986)
- Fixed members seeing tables and columns hidden by access rules in the catalog (#1986)
- Fixed sharing of conversations over access-ruled data exposing the author's rows; such shares are now refused (#1986)

## Version 0.0.642 (November 30, 2026)
- Fixed every saved report returning "Stored report unavailable" after access rules were published on any connection; access rules now apply to new runs, and affected workspaces open again on update (#1980)
- Changed the connection Access rules tab so rules publish only after a review, can be turned off or removed, and preview per member (#1982)
- Changed the chat composer on phones and beside the right pane to fold its rarely used controls into a "+" menu (#1975)
- Changed "Add files" on phones to open the full attach picker, with your files, connected drives and project files (#1977)
- Updated asyncssh to 2.24.2 for the sandbox SSH driver, fixing four high-severity vulnerabilities (#1976)

## Version 0.0.641 (November 29, 2026)
- Added agent sandboxes: containers on your own Linux servers where a report's agent runs code and saves the files it writes to the report (#1968) — off until an admin turns it on in Settings → Sandbox
- Added a Siemens Teamcenter connector for parts, BOMs, where-used, engineering changes and attached documents, with Teamcenter SSO sign-in (#1933) — Enterprise
- Added an "Allow personal API keys" organization setting; off blocks members from creating keys and stops their existing ones on the API and MCP (#1964) — Settings → AI settings → Workspace, on by default
- Added folder scope for sub-agents: a delegated sub-agent can be limited to a folder's agents and its folder knowledge (#1973)
- Changed saved queries to one Run button; only agent managers and admins update the result everyone sees, other runs are your own (#1966)
- Changed a running saved query to show a spinner on Run and dim the previous result under a "Running…" badge (#1967)
- Changed sub-agent cards in chat to always show their status line, stay open while running and collapse to a summary when done (#1969)
- Changed sub-agents so both Investigate and Validate runs can save tracked queries, write CSVs and submit list rows; the separate setting is removed (#1971)
- Fixed sub-agents limited to specific agents still seeing and querying every other agent in the chat; on Auto reports they got every agent you can access (#1973)
- Fixed the agent stopping with "No query results were returned" when its data inspection printed rows without returning a table (#1974)
- Fixed the chat composer offering "Service account" on connections where every user must sign in, such as OneDrive or a mailbox (#1970)
- Fixed readers getting a permission error when running a saved query with its parameter fields empty (#1966)
- Fixed chats on an agent folder having no Agent List tools, so the agent could not save rows to those agents' lists (#1972)
- Fixed date range query parameters showing `[object Object]`; they now have from and to date inputs (#1963)

## Version 0.0.640 (November 29, 2026)
- Added Kerberos sign-in for Starburst and Trino connections: typed login, keytab, or per-user delegation (#1956)
- Fixed tool approval prompts stuck without Allow/Deny buttons when the approval event was missed (#1955)

## Version 0.0.639 (November 28, 2026)
- Added report and dashboard retention: reports and dashboards nobody used for N days are deleted for good every night, with their runs, queries and files (#1943) — Enterprise; Settings → AI settings → Data retention, off by default
- Added a preview of the reader chat bubble on a draft dashboard when "Allow chat" is on (#1935)
- Added Enterprise row and column access rules on live Fabric, PostgreSQL, SQL Server, Oracle and SQLite connections and on accelerated custom queries, with a per-member preview (#1948) — activation is off until the `features.fabric_company_rls_activation` setting is on
- Added Claude Fable 5.2, GPT Image 2.6, Gemini 4 Neon, Carbon and Hydrogen, and Gemini 3.8 Flash models (#1946)
- Changed `/apps` to "Shared with you", listing every dashboard and doc shared with you, with All / Apps / Dashboards / Docs filters (#1937)
- Changed a dashboard's back arrow to return to where you opened it from, the launcher or the dashboards list (#1937)
- Changed Fix Error on a dashboard to send the fix request at once and show it in chat as a card (#1936)
- Fixed charts that can't draw passing the agent's render check; they are now render errors the agent repairs (#1938)
- Fixed Confluence and Jira Data Center connections ignoring the deployment's outbound proxy (#1952) — and added a Verify SSL switch to both; ServiceNow's switch now takes effect where `REQUESTS_CA_BUNDLE` is set
- Fixed members who can create agents on only some connections being refused when creating an agent with no connection, in the app and through the assistant (#1951)
- Fixed deleting a file agent (OneDrive, SharePoint, Drive, S3) taking minutes (#1940)
- Fixed in-app dashboards holding extra copies of their rows and reloading the frame on refresh (#1942)
- Fixed Sonnet 5, Haiku 5.5 and Gemini 3.1 Pro pricing, including the long-prompt tiers (#1946)
- Fixed deleted files' bytes staying in storage when removing them failed once; they are now retried every night (#1943)

## Version 0.0.638 (November 25, 2026)
- Added a Microsoft Learn connector for searching and reading Microsoft and Azure documentation, with no sign-in needed (#1929)
- Added Rewind to report chat: remove a prompt and everything after it from the chat and the agent's context, then edit and resend it (#1913)
- Added sending a document the agent writes on WhatsApp to the user as a PDF (#1925)
- Added a setup guide to the HubSpot connect form, with the redirect URL to copy (#1922)
- Added unified Athena tables: same-named tables across tenant Glue databases become one table with a `tenant_db` column (#1921, #1931) — the "Unify tables across databases" connection setting, fixed once the connection is created
- Changed agent-built dashboards to open with the answer (KPIs or a lead chart) and to build the page or document asked for instead of replying in chat (#1744)
- Changed agent-written documents to take totals from exact column sums instead of adding rows by hand (#1886)
- Fixed deleted custom tables coming back on every agent after a connection schema reload (#1928)
- Fixed a custom role set as the sign-up default not being given to users who join through their domain or SSO (#1924)
- Fixed people joining through SSO, SCIM, LDAP, CSV import or domain signup not getting the org's default member role (#1932)
- Fixed the in-app dashboard sending its data again when it opens, which crashed the tab on large dashboards (#1927)
- Fixed slow dashboard opening in the app, caused by background requests loading every step's data (#1916)
- Fixed charts and tables on your own data: the right currency, fewer series per chart, rankings that show every name, and right-to-left tables on Hebrew pages (#1733)
- Fixed dashboard charts showing a `needs viz` developer message instead of drawing from their own rows (#1768, #1769)
- Fixed redundant `[1]` citation footnotes in WhatsApp and Slack answers next to the chart they cite (#1926)
- Fixed edited-dashboard tool headers in chat showing a "Diff" label (#1923)

## Version 0.0.637 (November 25, 2026)
- Added Slack as a data source, read live with each user's own access and limited per agent to chosen channels (#1920)
- Added more PII identifiers: 45 Presidio types, 7 built-in rules for secrets and network IDs, and custom rules with exact terms, checksums and context words (#1919) — off until a policy turns them on

## Version 0.0.636 (November 24, 2026)
- Added PII policies per agent; an agent's policy merges with the provider's and the strictest rule wins (#1911) — set in Settings → PII or the agent's settings
- Added a SharePoint Server lists connector for on-prem SharePoint 2013+ over NTLM or Kerberos (#1910)
- Added a Fathom connector for meetings, summaries and transcripts, with each user signing in to their own account (#1905)
- Added sending requested files back to the user over WhatsApp (#1903)
- Added removing a report from a project on the project page (#1902)
- Added a per-user on/off toggle for personal connectors in the chat composer, remembered across chats (#1901)
- Added app users: members who can use the apps (embedded artifacts) shared with them but not the workspace — set "New people join as" on a host application; give the workspace later by changing their role or through a group (#1914)
- Added an app launcher at `/apps` listing the apps shared with you, with "Request full access" for app users (#1914)
- Added "Use the workspace" to the role editor, on for every existing role (#1914)
- Changed the command palette's All tab to show only reports and dashboards (#1900)
- Changed a shared folder's instruction list in the Knowledge Explorer to show status, Pending review, category and load mode, like an agent's list (#1908)
- Fixed result cards in chat opening collapsed, and a pending wait's Cancel button scrolling out of view (#1897)
- Fixed Power BI schema refresh failing when one semantic model has no readable tables; that model is now skipped with a warning (#1907)
- Fixed the Outlook Mail connect form missing its setup steps; it now lists the Entra app steps, permissions and the redirect URI to copy (#1912)
- Fixed slow opening of shared dashboards with large results, which also blocked other requests while loading (#1909)
- Fixed sign-up inside an embedded app's sign-in window not returning to the app (#1914)

## Version 0.0.635 (November 23, 2026)
- Added agents with no data connection, built from instructions, files and a description only (#1895)
- Added daily caps on LLM tokens, LLM spend, data queries and data scanned to usage policies, alongside monthly caps (#1896) — the day resets at midnight in the org's timezone
- Added the agents a run drew on to the trace modal's turn strip (#1892)
- Changed deleting a connection to keep the agents that used it, unlinked, instead of deleting them; the delete dialog always lists the agents affected (#1895)
- Fixed users being signed out when the session check failed during a deploy, restart or network blip (#1894)

## Version 0.0.634 (November 22, 2026)
- Added a PostgreSQL (multi-database) connector: one server with a database per tenant, queried across tenants (#1879, originally #1808 by @roytev)
- Added WhatsApp "typing…" while the agent works on a question; the user's message now shows as read when the run starts (#1880)
- Added a tappable dashboard link in WhatsApp when the agent builds a dashboard (#1881)
- Added the owning agent's icon on tool group headers in reports and shared conversations (#1884)
- Added LLM provider managers, who run one provider's key, models and settings, and group managers choosing their group's default models (#1885)
- Added `result_format=raw` for Elasticsearch and OpenSearch searches, returning the engine response in a single cell (#1882)
- Fixed chart images missing from chat channel replies on SQLite installs (#1881)
- Fixed Slack, Teams, Google Chat and WhatsApp re-sending the previous chart after a dashboard or generated image (#1881)
- Fixed Elasticsearch and OpenSearch searches dropping filters, count-only searches showing zero matches, and nested aggregation metrics missing from results; saved queries using unsupported options such as `highlight`, `script_fields` or `explain` now return an error and must be revised (#1882)
- Fixed row-by-row reads of large Elasticsearch and OpenSearch results taking tens of seconds, and empty aggregation groups dropping their expected columns and nullable integers turning into floats (#1882)
- Fixed the Auto router's decision model reading requests from users who aren't allowed to use it; they now start on the small model (#1885)

## Version 0.0.633 (November 22, 2026)
- Added in-report search to ⌘K: find any message in the open report, including unloaded pages, and jump to it (#1863)
- Added category tabs to ⌘K: All, Reports, Agents, Instructions, Dashboards (#1864)
- Added per-step input/output tokens and the run's model to the trace modal, and a diagnosis filter on LLM runs (#1869)
- Added column meanings from the catalog to cached tables, flagging columns that must not be summed (#1868)
- Added column search to table descriptions, and a cap on wide tables' columns in the agent's context, ranked by usage (#1876)
- Changed Priority ERP cached tables to load forms in verified pages instead of one capped request (#1867)
- Fixed an open report's dashboard refreshing more than once per new version (#1866)
- Fixed SQLite connections hiding tables whose names have spaces, dashes or non-ASCII characters (#1877)
- Fixed a Git instruction sync failing entirely when a synced file was removed from the repo (#1872)
- Fixed WhatsApp replies being dropped when an organization has more than one WhatsApp number (#1874)
- Fixed self-built Docker images including `backend/.env`, uploads and test files (#1877)

## Version 0.0.632 (November 22, 2026)
- Added "Save as cached table" beside Save Query on a result, opening the custom-table dialog pre-filled with the agent's query, and a progress bar on a table's first load (#1859)
- Added custom tables on SAP BusinessObjects, and paged DAX custom tables on Analysis Services (#1857)
- Added per-organization custom-table limits for rows, size, scanned data and requests (#1857) — under Settings → AI → Custom tables
- Added group managers: admins delegated to manage one group, with an Admin entry that opens on their group (#1849)
- Changed the Ask / Auto / Allow all chip in the prompt box to show only when the session has connection tools that can write (#1855)
- Changed Power BI agents to do two-step aggregations in one DAX query instead of downloading detail rows (#1856)
- Fixed a chart's refinement holding up the agent's next step; it now finishes in the background (#1858)
- Fixed the first request after a restart taking seconds to reach some pages (#1845)
- Fixed the Exchange Server (on-prem) connection form showing no fields (#1862)
- Fixed exported HTML dashboards missing the `X-Content-Type-Options: nosniff` header (#1861)

## Version 0.0.631 (November 21, 2026)
- Added inline figures in answers: charts and tables placed in the text, with highlighted categories and a ••• menu to add to a dashboard, save as a query, download or copy (#1844)
- Added read-only Confluence and Jira Data Center (on-prem) connectors (#1842)
- Added Outlook and Teams write actions (flag, move, draft and send email; post to channels and chats), off by default and managed in a new Tools tab on the connection (#1847)
- Added a Connect button in chat when a question needs an agent or connector the user hasn't signed in to yet (#1846, #1852)
- Added a note in the answer when an agent can't be reached, and since when, instead of "no agent has that data" (#1852, #1853)
- Added a "Refresh to vN" prompt on an open dashboard when a newer version is saved elsewhere (#1841)
- Added an Ask / Auto / Allow all permission mode for connection tools on each report, and "Allow for this report" on the approval card (#1786) — defaults and the Allow all switch under Settings → AI
- Added a built-in safety blocklist that refuses catastrophic connection-tool calls such as disk wipes, `rm -rf /`, `DROP DATABASE` and `DELETE` without `WHERE`, whatever the mode or tool setting (#1786)
- Added arrow-key and Enter navigation to the agent and model pickers in the prompt box (#1854)
- Added a live timer next to the run-activity dot, and a "· N failed" count on tool groups that recovered from a failed call (#1854)
- Changed a connection tool call to follow the rule of the agent it goes through (#1847)
- Changed System logs to be off by default (#1843) — turn on with `system_logs.enabled` / `BOW_SYSTEM_LOGS_ENABLED=true`
- Fixed a large log backlog wiping older System logs (#1843)
- Fixed running eval and sub-agent cards, and their Stop button, folding out of view (#1840)
- Fixed the run-activity dot disappearing, resizing and jumping during a live run (#1839)
- Fixed the answer header flashing "BoW" before the model name, and showing the starting model after the Auto router switched (#1854)
- Fixed missing spaces in "Inspecting" and "Searched" tool labels (#1854)
- Fixed sending a prompt snapping the view instead of scrolling smoothly (#1854)
- Fixed answered clarify questions showing as raw "Q: … A: …" text instead of a question and answer (#1850)
- Fixed scheduled tasks growing their prompt, and cost, with every run by replaying earlier runs' full tool results (#1851)
- Fixed a folder conversation failing outright when all its agents need the user's sign-in; it now asks for it (#1852)

## Version 0.0.630 (November 20, 2026)
- Added resizable, movable data-grid columns that keep their layout, and a single value-list filter per column (#1828)
- Added content-sized columns to dashboard tables, resizable and movable by drag (#1834)
- Added the refresh history, with the failure shown, behind a dashboard's "Refresh failing" badge (#1832)
- Changed instruction diffs to render as markdown, right-to-left per block in RTL languages (#1826)
- Changed remote SSH/SMB file reads in the report chat to show the file and server instead of the raw tool name (#1827)
- Changed instruction and dashboard tool cards in the report chat to open by default (#1831)
- Fixed dark-mode contrast gaps: white cards, unreadable labels and chips, and the LLM usage chart tooltip (#1830, #1837)
- Fixed sidebar menus swallowing the next click (#1835)
- Fixed the Reports group/sort button sitting out of line with the row star column (#1833)
- Fixed a saved query's table missing under the answer when a run folds (#1829)
- Fixed tool-card header labels running together (#1831)

## Version 0.0.629 (November 18, 2026)
- Added Clone agent in the agent menu: copies tables, tools, prompts and files, with instructions copied, shared or left out (#1807)
- Added Import agent under Agents → New: rebuilds an agent from its export zip, with instructions imported as drafts (#1810)
- Added Monitoring access to Auto runs for agent managers when the run could only reach agents they manage (#1811)
- Added what changed, who handled it and a link to where it is fixed in review notifications, and a training-mode conversation prefilled from the item (#1809)
- Added automatic saving of each Settings → General field, without a Save button; removing a framing site asks first (#1796)
- Added project agents pre-selected on a new report opened from a project (#1806)
- Added the full report or project name on hover in the sidebar when it is cut off, and a Reports icon in the collapsed sidebar (#1814)
- Added Qlik Cloud app filtering, up to four apps indexed at once, and master items, variables, sheets and charts in Qlik Cloud schemas (#1818)
- Added multiple organizations on one deployment as a supported mode: instance administrators create organizations from the top-left menu — `BOW_SUPERUSER_EMAILS`, `features.allow_multiple_organizations`, Enterprise license
- Added mapping from identity-provider groups to organizations and roles at sign-in — `oidc_providers[].org_mapping`
- Added folders reserved for one organization's file connections — `security.organization_file_roots`
- Added a numbered citation on the answer's claims that previews, and opens, the result behind it; chat channels get the same as `[1]` footnotes (#1770)
- Added GPT-6.2 Sol and Astra to the OpenAI models; Sol is the new managed OpenAI default — $2/$10 per million tokens, up from Terra's $1/$5 (#1820)
- Added named PII protection policies assigned per LLM provider, with an Exempt option, under Settings → PII Protection (#1821) — Enterprise
- Added a PostgreSQL (multi-database) connection: one connection over many single-tenant databases on the same server, queried as unified tables with a `tenant_db` column; database names, globs and !-exclusions pick the tenants (#1808)
- Changed a steered prompt to appear above the step that picked it up, on the report page, after a reload and on shared links (#1802)
- Changed, on multi-organization deployments only: creating an organization needs an instance administrator, a personal API key works only in its own organization, an existing account joins another organization by invite, a sign-up domain is assigned by an instance administrator, and a first sign-in links to an existing account by email only from a trusted provider — `trust_email_for_linking`
- Changed `security.block_private_outbound` to also cover Cosmos DB, Couchbase, Iceberg, Azure Blob and Kubernetes endpoints and SQL Server failover hosts
- Changed a run's steps, charts included, to sit behind one row above the answer, live while it works and settled once it ends (#1770)
- Changed PII protection to redact only the user's prompt and the data; instructions, schemas and other agent context reach the model as written, image-generation prompts are now redacted, and a blocked request ends the turn without retrying (#1821)
- Fixed every chat failing on Azure OpenAI with the default content filter; content-filter blocks now show a named error (#1803)
- Fixed MCP and custom API agents losing their tools when a SQL or file agent shares the report (#1815)
- Fixed Qlik Cloud tables showing no columns after indexing (#1818)
- Fixed shared conversations not using the organization's language and direction (#1800)
- Fixed the agent trace modal sliding off-screen when scrolling (#1812)
- Fixed a schema change being silent for 7 days after an earlier one was handled (#1809)
- Fixed sandbox step runs being slower from a repeated import (#1805)
- Fixed file-based connections (DuckDB, CSV, QVD, PBIX, SQLite) being able to read or write files outside their own data — `security.unsafe_allow_unrestricted_file_connectors` restores the old behaviour
- Fixed database connection options being injectable through the database name; options written after the name such as `mydb?sslmode=require` still apply, except ones that read local files or redirect the connection
- Fixed Git repository indexing following symlinks out of the repository; symlinked files are no longer indexed
- Fixed linked local files being pulled into document previews — `security.office_convert_confinement`
- Fixed records from another organization being reachable by id through mentions, instruction references, entities, eval runs, report sharing, LLM model settings and the agent's metadata search
- Fixed "public" agents being usable by people outside the organization that owns them
- Fixed Slack, Teams and WhatsApp messages reaching the wrong organization when two organizations share a workspace, tenant or number; connecting one to a second organization is refused
- Fixed SCIM in one organization changing or deactivating an account that also belongs to another
- Fixed users being able to change their own sign-in email
- Fixed notifications from one organization showing in another
- Fixed a removed member keeping roles, access grants and API keys after being invited again
- Fixed saved queries and dashboards failing with a missing-key error after an agent or connection is renamed (#1822)
- Fixed agent queries reaching tables outside the agent's selection through a LATERAL or APPLY table function (#1808)

## Version 0.0.628 (November 18, 2026)
- Added Admin → System logs: read, search, filter and delete the server's own logs in the app (#1697) — kept 7 days, up to 1 GB; `BOW_SYSTEM_LOGS_DIR`, `BOW_SYSTEM_LOGS_RETENTION_DAYS`, `BOW_SYSTEM_LOGS_MAX_SIZE_MB`

## Version 0.0.627 (November 18, 2026)
- Added keyless BigQuery connections that use the server's Google identity instead of a service-account key (#1794) — enable with `BOW_ALLOW_GOOGLE_DEFAULT_CREDENTIALS=true`

## Version 0.0.626 (November 18, 2026)
- Added Slack as a data source: each user signs in with their own Slack account, and each agent reads only the channels picked for it (#1785)
- Fixed "Save and Run" on an eval test case failing silently and creating duplicate test cases on retry (#1787)

## Version 0.0.625 (November 17, 2026)
- Added Rerun on a chat message: sends the same prompt again with its mentions, attached images, mode and model (#1771)
- Added `/clear` in the report prompt box: starts a fresh agent context while earlier turns stay visible (#1767)
- Added `missing_folder_rules` to the MCP `create_report` and `get_context` responses, and `applies_in` to `create_instruction` and `edit_instruction` (#1762)
- Added inherited folder and connection access to the agent access panel (#1780)
- Fixed the Approve/Deny card disappearing after a page reload or in a second tab (#1766)
- Fixed an agent losing all its MCP tools when one of its connections fails, and agents created mid-run not getting theirs (#1763)
- Fixed Qlik Sense on-prem metric choices not applying through nested variables (#1783)
- Fixed the agents page listing folders you have no grant on unless Show all is on (#1781)

## Version 0.0.624 (November 16, 2026)
- Added the full dashboard name on hover when it is cut off, in the dashboards grid and list, the dashboard header and the "open a dashboard" list (#1730)
- Fixed dashboards rendering blank or failing to save when the model names its root component something other than `App`, wraps its export, or imports `createRoot` (#1735)
- Fixed tool calls from self-hosted Gemma 4 on vLLM failing or losing arguments when the model quotes a string without its delimiter (#1750)

## Version 0.0.623 (November 16, 2026)
- Added a Queries tab in Manage connection: running and past queries with their SQL, who sent them, wait and run time, and a Kill button (#1753)
- Added a "Waiting for a free slot" status on chats whose query is queued behind a connection's concurrency limit (#1753) — `BOW_QUERY_SLOT_WAIT_SECONDS` (default 60)
- Added allowing your own sites to show BOW in an iframe (#1755) — Settings → General → "Sites that can show BOW"
- Added Qlik Sense on-prem sheet and chart catalog: the agent reads a chart's own data, reuses its expressions, and looks up field values (#1752)
- Added attaching recent uploads and Google Drive / OneDrive files from the prompt box, without re-uploading (#1728)
- Changed a connection's concurrent-query limit to hold across all workers and replicas, not per process (#1753)
- Changed the default concurrent queries per connection from 4 to 12; organizations still on the old default of 4 move to 12 (#1753)
- Removed the Folder activity card from Monitoring and Diagnosis; pick a folder in the agent selector instead (#1758)
- Fixed Qlik Sense on-prem queries with a misspelled field returning zeros instead of an error (#1752)
- Fixed a private Qlik sheet's title showing on every table of its app (#1752)
- Fixed viewers of a shared dashboard whose agent they can't use getting a failed run instead of "ask an admin for access" (#1751)
- Fixed every request about a report loading the report's whole history (#1751)

## Version 0.0.622 (November 15, 2026)
- Added MCP tools to browse agent folders, scope a report to folders or agents, and share one instruction across several folders (#1742)
- Added an optional dashboard description, set in Settings → General and shown on hover in the dashboard list (#1732)
- Added querying packet captures (PCAP/PCAPNG) and QVD files in network directory connections, as a packets table and a table per QVD (#1746)
- Added a "Not render-checked" note on dashboards saved when the server cannot render them (#1745)
- Added an isolation level choice for SQL Server connections (#1739) — "Isolation Level" (default: READ COMMITTED; snapshot, read uncommitted)
- Changed the agent to stop after four failed dashboard builds in a row and say so (#1745)
- Changed SQL Server queries to stop waiting on a row another session has locked after 15 seconds, and to be the side SQL Server gives up in a deadlock (#1739) — "Lock Timeout (seconds)" and "Yield in Deadlocks" on the connection (defaults: 15, on; 0 = no limit)
- Fixed dashboards built by smaller models failing on imports, exports, or helpers taken from `bow` or `React` (#1745)
- Fixed scheduled tasks' reports all being named "Scheduled task"; a report now takes its task's name and follows renames (#1736)
- Fixed reports becoming "not found" after a folder instruction they used was detached, turned off or deleted (#1742)
- Fixed authors being unable to publish instructions while another curator's suggestion awaited review (#1742)
- Fixed folder-scoped instructions listed under "Global instructions" in Pending changes (#1737)
- Fixed agent-authored instructions in a folder-scoped report being pinned to the folder's agents instead of the folder (#1738)
- Fixed the agent scope picker always showing a folder icon, even for a single agent or all agents (#1731)
- Fixed SQL Server timeouts BOW could not stop being reported only in logs; the error and the connection test name the missing permission (#1739)
- Fixed unreadable packet captures being decoded again on every refresh; a failed file now shows a specific reason in `indexed_files` and is retried only when it changes or the host is fixed (#1747)

## Version 0.0.621 (November 15, 2026)
- Fixed dashboards, documents and query reads failing when the agent miscopies a chart id; an unknown id now names itself and the charts that can be used (#1729)

## Version 0.0.620 (November 15, 2026)
- Added World view in Agents (#1726)

## Version 0.0.619 (November 14, 2026)
- Added agent folders: organize agents and knowledge in nested folders, share a folder with users and groups, and start a report or routing eval from it (#1723)
- Added decision models as a new model kind, and an option for the Auto router to pick a request's starting model upfront with one (#1721) — Auto router → "Decision model" (default: Small model)
- Added inviting a member with several roles and groups in one step (#1718)
- Fixed image-generation models appearing in chat model pickers; a saved pick falls back to the next default (#1722)
- Fixed invites with a custom role leaving the new member with no role, and group assignment failing for existing accounts (#1718)
- Fixed Hebrew and Arabic chat replies flipping partly or fully left-to-right after a tool call or table; questions in those languages are answered in them (#1724)
- Fixed agent-built pages saving with a "File not found" image or PDF when the agent forgot to attach it (#1720)
- Added detaching a file from an agent-built page, so a replaced logo stops being readable by its viewers (#1720)

## Version 0.0.618 (November 13, 2026)
- Added an admin console: Admin swaps the sidebar for the admin menu, and every settings page shares one layout (#1710)
- Added requesting view access to a dashboard you can't open; editors approve or deny from the share settings (#1706) — "Allow access requests" in AI settings (default: on)
- Added a per-dashboard option to let its page open links in a new tab (#1705) — Embed → Permissions (default: off)
- Added deleting files and a nightly file cleanup (#1646) — "File retention (days)" in AI settings (default: 0, keep forever)
- Added multiple Glue databases per AWS Athena connection — list, glob or `!`-exclude them in Database; tables are named `database.table` (#1713)
- Added MCP Apps: an MCP server's interactive tool UI shows in report chat, in a sandboxed frame (#1714) — "MCP Apps" in AI settings (default: on)
- Added MCP protocol 2026-07-28, with fallback for older MCP servers (#1714)
- Added TrendChart and RankChart for trends and rankings in agent-built pages (#1704)
- Changed the role editor to one dialog with Permissions and Access tabs and a single Save (#1711)
- Changed agent-built pages to use the standard table, search box and dropdown controls (#1667)
- Changed the agent to ask clarifying questions before it starts building a dashboard, not midway (#1709)
- Fixed forks, "Run on my behalf" and stored results of chat-created reports showing the owner's rows over per-user or row-filtered sources (#1680)
- Fixed string parameters containing a quote breaking queries on BigQuery, Databricks and Spark (#1680)
- Fixed agent edits that add an uploaded image, such as a new logo, showing "File not found" (#1649)
- Fixed saved document and dashboard charts losing their units; money with no stated currency shows in USD (#1707)
- Fixed scheduled reports listing every past tool-output file in the prompt; the Files page now shows only your own files (#1646)
- Fixed tables in agent-built pages adding thousands separators to years and IDs, and added keyboard row navigation (#1708)

## Version 0.0.617 (November 12, 2026)
- Added a Full text indexing mode for network drive and S3 connections: the agent finds exact words, IDs and phrases anywhere in a file, with the page or sheet (#1683) — "Indexing → Full text" in the connection settings (default for new connections; existing ones keep their mode)
- Added Google Cloud Storage and Azure Blob Storage as read-only file sources (#1698)
- Added DynamoDB, Azure Cosmos DB, Couchbase and Cassandra as read-only data sources (#1698)
- Added Apache Iceberg (REST, AWS Glue, Amazon S3 Tables), Dremio and Hive / Impala / Spark as read-only data sources (#1698)
- Changed the add-connection search to also match aliases such as "nosql" or "bucket"; Amazon S3 is now listed under Files & object store (#1698)
- Fixed network drive connections taking over a minute to create or list on large shares (#1683)
- Fixed file reindexing failing with "connection is closed" on Postgres when a crawl ran longer than five minutes (#1683)
- Fixed S3 keyword indexing downloading every object on every refresh; unchanged objects are now skipped (#1683)

## Version 0.0.616 (November 11, 2026)
- Added incremental refresh for custom tables: the first load runs in resumable chunks, then each refresh reads only new or changed rows (#1692) — "What each refresh fetches → Only what is new" in the custom table's settings (default: Everything, every time)
- Added a run history to custom tables: each refresh's mode, window, rows read/inserted/updated and errors (#1692)
- Added custom tables on every connector that can run a query, including request-based ones such as Aria Operations (#1692)
- Added IBM Db2 (LUW, z/OS) and IBM i as read-only data sources (#1690)
- Added agent run history and eval tools (search, create, edit, run, results) to MCP clients, for org admins and agent managers (#1696)
- Added per-channel agent routing for Microsoft Teams, in the Teams integration settings (#1689)
- Added a per-dashboard "Show details on widgets" setting for the ⓘ that opens a widget's data, code and calculation — Dashboard settings → Viewers (default: off, including on existing dashboards) (#1684)
- Fixed public agents hiding their member list and Add member; access is now Can query / Can manage / Custom, with granular permissions under Advanced (#1694)
- Fixed custom-table refreshes failing or rounding decimals when a later batch held larger values or the first was all NULL (#1685)
- Fixed custom tables keeping only one of two same-named columns (`a.id, b.id`); both are now stored, as `id` and `id_1` (#1685, #1692)
- Fixed failed connection tests and schema refreshes showing "Internal server error" or a bare id; the status panel now shows the phase and the error, with passwords and tokens masked (#1688)
- Fixed agent table sync failing when a connection holds two catalog tables with the same name (#1688)
- Fixed dashboard runs for a viewer loading the whole report to read or save that viewer's result (#1686, #1687)

## Version 0.0.615 (November 10, 2026)
- Added Microsoft Teams as a live knowledge source: answers from your own chats and channels, with a link to the thread, read with your own Microsoft sign-in (#1631)
- Added a Connectors menu to the prompt box for your own accounts (Teams, mail, personal Drive, MCP), separate from the agent picker; your connectors join every run, even with an agent pinned (#1631)
- Fixed KMS Lighthouse saving a wrong member password or API token as "Connected"; Save now checks the login with KMS and the page names the KMS account (#1665)

## Version 0.0.614 (November 10, 2026)
- Added per-channel agent routing for Slack: map each channel to its own agents, with channels listed automatically once the bot is used there (#1670)
- Added a default role for new members, set once in Settings → Members (#1669)
- Added editing the built-in member role's permissions per organization, for enterprise admins (#1673)
- Added agents per scheduled task: each task runs on the agents it shows, and picking them no longer changes the report's agents (#1647)
- Added a `/health/ready` readiness endpoint that checks the database and scheduler; `/health` now also returns version and uptime (#1663)
- Fixed removing a group or role from an agent's members, which said "Member removed" but kept their access (#1672)
- Fixed agent managers being able to create global instructions; only org admins can now (#1671)
- Fixed SharePoint refreshes dropping a library's files when a scoped folder's name contains "404" (#1664)
- Fixed in-app prompts queued behind an MCP turn not starting when it finished, and MCP logs recording request contents (#1666)
- Fixed custom API tool calls failing with "tool/plan_type mismatch" or "Input should be a valid dictionary"; an unknown tool now gets a list of the tools the agent can call (#1645)
- Added a Skills category to the @ mention menu; Instructions now lists only instructions (#1676)
- Renamed "Bag of Words" to "BOW" in the app, emails, connector help and docs (#1382)
- Added joining tables across several databases in one Snowflake connection (#1678) — list them comma-separated in the Database field
- Added Cisco ACI (APIC) as a read-only data source: fabric nodes, faults, events, audit log, interfaces, vPC, BGP/IS-IS/OSPF, endpoints, tenants, EPGs, contracts, firmware and health — certificate or username/password (#1679)
- Added `/compact [focus | keep N]` to the prompt box, and the agent now keeps long conversations within the model's context before each request, without losing earlier summaries (#1677)

## Version 0.0.613 (November 9, 2026)
- Added multiple WhatsApp numbers per org, each limited to the agents you pick (#1654)
- Added KMS Lighthouse as a read-only data source (#1618)
- Added a Group and sort menu to the sidebar's Reports list: group by date or status, sort by updated, created or name (#1653)
- Added drag-to-resize for the left sidebar, from 200 to 400 px (#1655)
- Changed table preview to query the source only when you press Run (#1652)
- Changed connection-alert emails to off by default (#1651) — turn them on in Settings → Email
- Fixed new charts trying to print every date label on the axis (#1648)
- Fixed agent-built pages treating a row-limited query result as the full dataset (#1644)
- Fixed Reload failing for non-admin owners of agents that mix login-free and password connections (#1639)
- Fixed agent edits such as Polish looping on dashboard sections added with Add to Dashboard (#1392)
- Fixed "refresh and try again" when accepting a second instruction review card after the first (#1484)
- Fixed slow SAP Datasphere queries, and catalog refreshes failing when one model can't be read (#1659)
- Fixed SAP Datasphere treating annotated dimensions such as Year as measures (#1659)
- Changed SAP Datasphere queries without a row limit to return at most 10,000 rows (#1659)
- Added an opt-in to index Postgres system schemas (`pg_catalog`, `information_schema`) per connection (#1660) — `include_system_schemas` connection setting (default off)

## Version 0.0.612 (November 8, 2026)
- Added F5 BIG-IP as a data source: virtual servers, pools, pool members and stats, nodes, iRules, SSL certificates, HA failover and sync state (#1634)
- Added Check Point Management as a data source: hosts, networks, groups, services, access and NAT rulebases, gateways, sessions, traffic and audit logs — API key or username/password (#1634)
- Added Dell OpenManage Enterprise as a data source: devices, inventory, alerts, warranties, firmware baselines and compliance, jobs, groups and audit logs (#1634)
- Added HPE OneView as a data source: server hardware, profiles, enclosures, interconnects, networks, alerts, events, tasks and firmware baselines (#1634)
- Fixed the agent calling a row-limited or rewritten query result complete (#1627)
- Fixed slide-deck cards on the Dashboards page showing a blank icon instead of the first slide (#1628)
- Fixed the edit-dashboard step in chat showing two labels run together (#1629)
- Fixed the share dialog listing a report's agents in a random order (#1626)
- Changed per-user password connections so data source owners connect their own login; only admins and manage_connections holders use the shared one (#1622)

## Version 0.0.611 (November 6, 2026)
- Added a Dashboards page that finds any dashboard: created/edited dates, filters by agent, date, owner and status, sort, list view, stars and a Shared-with-me tab (#1608)
- Added data preview to the agent's table selector: sample 50 rows, edit the query, and save it as a cached custom table (#1609)
- Added in-app and email alerts to admins when a shared connection goes down or recovers (#1602) — email on/off in the SMTP settings, with a per-connection toggle
- Added VMware vCenter / ESXi as a data source: VMs, hosts, clusters, datastores, performance metrics, events, tasks and alarms (#1610)
- Added S3 and Azure Blob storage for uploaded files (#1607) — `storage.backend` (`local` default, `s3`, `azure`) in bow-config or `BOW_STORAGE_BACKEND`
- Added a training skill that learns instructions from labelled examples (#1613)
- Added a search box to Settings → AI Settings (#1604)
- Added paging to `read_report` so the agent can read long conversations in full (#1612)
- Added a prompt rail beside the report transcript: hover a tick to preview a prompt, click to jump to it (#1620)
- Fixed agent downloads missing drafts, archived instructions, folders and saved queries (#1600)
- Fixed agents losing their selected tables when a scheduled catalog refresh fails partway (#1599)
- Fixed clearing a model's price override having no effect (#1603)
- Fixed MCP `get_visualization` and `get_artifact_data` returning the owner's rows and code instead of the reader's (#1605)
- Fixed document headings disappearing in dark mode, and new line charts smoothing over the data (#1606)
- Fixed letter-spaced Hebrew labels and untranslated viewer strings in agent-built apps (#1606)
- Fixed a stopped SSH command showing as "Approval expired"; shell commands now show as expandable terminal rows (#1619)

## Version 0.0.610 (November 5, 2026)
- Fixed answers ending in a cut-off error when a query hit a table the agent can't use; the agent now explains and continues (#1592)
- Changed the floating embedded chat to open at 600 × 720 px, matching BOW's preview (#1594) — `width` / `height` options in `BOWEmbed.mount`
- Added chart images to WhatsApp replies, with brief plain-text answers and a report link for large tables instead of a CSV file (#1589)
- Added pinning a private CA so the agent can open app previews on self-hosted installs (#1581) — `BOW_ARTIFACT_PREVIEW_CERT_SPKI`
- Added Starburst Galaxy and Enterprise as a data source, with HTTPS, roles, token login and multiple catalogs per connection (#1596)
- Changed Trino table names to include the schema (`schema.table`) after the next reindex (#1596)
- Fixed Teradata connections allowing write statements such as `CT`, `MODIFY USER` and `GIVE` (#1598)
- Fixed timed-out Teradata queries still running on the warehouse; they're now cancelled on the server (#1598)
- Fixed Teradata views showing no column types, and tables the user can't read appearing in the catalog (#1598)
- Added TLS mode, CA certificate and data encryption settings to Teradata connections (#1598) — data encryption is now on by default
- Added audit events for password sign-in, failed sign-in, sign-out, password change and reset (#1595)
- Added outcome, event time, request id and session id to every audit event and to streamed/exported envelopes (#1595)
- Added audit events for report views, public report views, query runs and schema reads (#1595)
- Fixed streamed audit events showing a renamed or deleted user as "system" or under their new email (#1595)
- Fixed agent audit events dropping queries past the tenth and cutting each at 500 characters (#1595)
- Fixed permission-denied audit events missing the client address, user agent and attempted resource (#1595)
- Fixed the client address being taken from X-Forwarded-For sent by any client — `security.trusted_proxies` / `BOW_TRUSTED_PROXIES` (#1595)
- Added a platform audit stream for failed sign-ins by unknown accounts — `audit.platform_stream` in bow-config (#1595)
- Added an audit health endpoint, heartbeat events and a "degraded" alert when a stream keeps failing (#1595)
- Added audit retention with legal hold — `BOW_AUDIT_RETENTION_DAYS`, `BOW_AUDIT_LEGAL_HOLD` (#1595)

## Version 0.0.609 (November 4, 2026)
- Added Neo4j as a read-only graph data source (#1579)
- Changed connection lists and table selectors to use each connector's own noun, e.g. "forms", "lists", "messages", instead of "tables" or "files" (#1579)
- Added SSH and SMB remote-server connectors for reading logs and running approved shell commands, with saved per-user command rules (#1585)
- Added "Read more" to very long prompts on the report page so they no longer push the answer off-screen (#1584)
- Fixed the agent reading a restricted check's withheld evidence through `read_artifact_activity` (#1558)
- Changed agent guidance so app records get a stable id instead of an uploaded file's name, which made re-uploads collide (#1582)

## Version 0.0.608 (November 3, 2026)
- Fixed embedded apps spinning forever when the frame can't load; the host now gets an `unavailable` event (#1555)
- Fixed signing out of the host app leaving the embedded BOW session valid for up to an hour (#1555)
- Fixed data tables in apps showing English labels to Hebrew and Spanish viewers (#1555)
- Fixed apps with an `import` line in their code crashing with "require is not defined" (#1561)
- Fixed the app chat telling non-members that conversations "aren't turned on" (#1562)
- Fixed searching the agents page not finding agents shown through "Show all agents" (#1559)
- Changed the agents list to sort A–Z (#1559)
- Fixed members invited by email who also sign in with SSO showing twice and seeing "no available models" (#1560)
- Fixed automatic follow-ups switching Hebrew and Arabic conversations to English (#1568)
- Fixed searching large files on network-directory and S3 connections skipping them as too large (#1569)
- Fixed valid SQLite `IS` / `IS NOT` comparisons being blocked as a security violation (#1570)

## Version 0.0.607 (November 2, 2026)
- Updated chat typography, message spacing, tool cards and right-to-left layouts (#1557)

## Version 0.0.606 (November 2, 2026)
- Fixed Hebrew questions and answers showing left-to-right in reports and shared links, including lists, tables, headings and notes (#1554)
- Fixed Hebrew answers jumping from left-to-right to right-to-left while they stream (#1554)
- Fixed Hebrew dashboards laying out left-to-right and signed values like +12% showing as 12%+ (#1554)
- Fixed Hebrew values aligning left in data tables (#1554)

## Version 0.0.605 (November 1, 2026)
- Added a Responses API option for custom OpenAI-compatible LLM providers, for servers like gpt-oss on vLLM or NVIDIA NIM (#1551) — Settings → LLMs → "Use Responses API"

## Version 0.0.604 (November 1, 2026)
- Fixed upgrades failing on duplicate or empty dashboard data-source links (#1549)

## Version 0.0.603 (October 31, 2026)
- Added scoping instructions to a connected application, so a rule applies only in conversations started from that app (#1542) — instruction editor → Channels
- Added GitLab and Bitbucket as MCP connections, with sign-in per user for GitLab and email + API token for Bitbucket (#1541)
- Added GitHub, GitLab and Bitbucket repositories as read-only Code connections the agent can list, read and search (#1541)
- Added a sign-in screen with the app's title for chat apps opened by signed-out viewers (#1540)
- Changed embedded chat to show tool activity beside the text it belongs to, with readable labels and error detail (#1540)
- Changed the published app menu to a single compact menu, hidden when the app is embedded (#1540)
- Fixed chat apps losing their tools when the agent resumes after a wait (#1540)
- Fixed channel-scoped instructions loading on the wrong channel when the same question was asked on two channels within a few minutes (#1542)
- Fixed Jira / Confluence MCP connections failing after Atlassian retired its old endpoint; existing connections move automatically (#1541)
- Fixed Git connections storing access tokens in the cloned repository's config and skipping SSH host-key checks (#1541)
- Fixed embedded chat waiting on chart libraries it doesn't use (#1540)

## Version 0.0.602 (October 31, 2026)
- Added CrowdStrike Falcon as a read-only data source: hosts, alerts, incidents, vulnerabilities and IOCs (#1527)
- Added Microsoft Intune as a read-only data source: devices, compliance, configuration profiles, apps and Autopilot (#1528)
- Added Microsoft Configuration Manager (SCCM / MECM) as a read-only data source through the AdminService API (#1529)
- Added Azure Cost Management as a data source, with spend by service, resource group and tag, and forecasts (#1531)
- Added Connected applications: one registration per outside app for embedding and OAuth/MCP access, with a per-app agent limit (#1532) — Settings → Integrations
- Added embedded agent chat with ready-made chat components and answers that include tables and charts (#1523)
- Added Inspect in the app editor, showing each request, response and stream an app makes (#1532)
- Added the model's thinking to embedded chat, hidden by default (#1532) — `showThinking={true}`
- Added an automatic check that loads each app the agent creates or edits and reports problems back to it (#1523)
- Added chatbot authoring, browse-web and scrape-with-code skills to the skill catalog (#1525, #1526)
- Fixed stored result rows reaching the model in conversation history when "Allow LLM to see data" is off (#1523)
- Fixed publishing failing when a query's required input has no stored value; each viewer's run fills it in (#1523)
- Fixed uploaded images attaching to a later request instead of the one they were sent with (#1524)
- Fixed published slide previews to serve only the release's own slide images (#1530)

## Version 0.0.601 (October 30, 2026)
- Added embedding artifacts in host applications, with silent sign-in through a signed assertion, identity provider or Active Directory (#1514) — Settings → Integrations → Host applications, then the artifact's Embed tab
- Added `bow.conversations`, so an embedded artifact lists and opens the viewer's own conversations (#1514)
- Added an app activity log, so the agent sees editor and preview events from an artifact (#1514)
- Added the source app to conversations and runs from embedded apps or MCP clients, shown on /reports and in Monitoring (#1514)
- Added turning off the "Made with BOW" badge per dashboard (#1514) — dashboard Settings → Viewers
- Added Sandbox settings for web fetch, a headless browser and Agent List writes from generated code (#1520) — AI settings → Sandbox, all off by default
- Added routing bulk scraping to one generated-code run instead of page-by-page browser calls (#1520)
- Added indexing of stored procedures and functions for Postgres, MySQL, MariaDB and SQL Server (#1506) — "Index stored procedures & functions" on the connection, off by default
- Added the browser tools to sub-agents, each with its own browser session (#1521)
- Added saving a long page's full text from `browser_extract`, so the agent can read past the inline limit (#1519)
- Added Download as PNG for Mermaid diagrams in docs and chat (#1518)
- Added every sheet name of an Excel workbook to file connector reads, and reading a named sheet (#1517)
- Added the created step's code to `bow.tool_calls` (#1510)
- Added compact counts (1.2K) on Monitoring KPI cards (#1511)
- Changed artifact modals, drawers and tabs to animate smoothly, and charts to stop redrawing on every render (#1513)
- Fixed an agent querying tables outside its table selection; the selection is now enforced at query time (#1512)
- Fixed earlier images being re-sent on later turns of a conversation (#1515)
- Fixed table cells in Hebrew and Arabic answers aligning left (#1516)
- Fixed orphaned DuckDB files left behind after custom table refreshes (#1505)
- Fixed transient Qlik failures disconnecting the agent and resetting its table selection (#1508)
- Fixed chevrons and arrows pointing the wrong way in RTL (#1507)
- Fixed stage and service-account badges in the agent selector not aligning to the right (#1509)

## Version 0.0.600 (October 28, 2026)
- Added Amazon CloudWatch Logs as an audit log stream destination (#1499)
- Added encryption at rest for conversation text, agent context, dashboard content, run parameters and entity SQL under the `data_encryption` setting (#1501)
- Added voice input to the chat prompt box, transcribed in the browser (#1503) — off by default; turn on with the Voice input setting under AI settings
- Added search to the agent picker in the prompt box (#1496)
- Added the line range, grep matches and outline of a `read_instruction` read to its row in chat (#1497)
- Changed the Helm chart to ship PostgreSQL on the official postgres image instead of the Bitnami subchart (#1500)
- Fixed renaming a dashboard also renaming its conversation, and dashboards listing under their conversation's name (#1502)
- Fixed Priority connections reporting every HTTP 501 as missing `$apply` instead of the server's own reason (#1498)
- Fixed the agent picker's hover card jumping to the window edge instead of staying beside the hovered row (#1495)

## Version 0.0.599 (October 28, 2026)
- Added Publish for dashboards: viewers see the published version until the next Publish succeeds (#1455)
- Added a link, people, schedule, refresh-on-open, chat and Data tab for each dashboard, instead of one per conversation (#1455)
- Added Can view / Can edit sharing for dashboards, with a Google Docs–style Share dialog (#1459)
- Added editing a dashboard together: each editor works in their own conversation and every query runs again as them (#1459)
- Added one version list with the Live version marked, Publish vN and Restore of the last 5 releases (#1459)
- Added a Settings window for dashboards: name, link, refresh, viewers, access, data, notes and history (#1459)
- Added live presence on dashboards, showing who else is editing and which chart another editor's agent is changing (#1459)
- Added a warning before publishing over a newer live version, naming both versions and who published (#1459)
- Added an organization setting to turn off public link sharing (#1491)
- Changed the dashboard API to /api/artifacts/…; rollback is now restore (#1459)
- Changed dashboard wording to "document" or "presentation" for docs and slides (#1459)
- Fixed a published dashboard disappearing when its conversation is deleted (#1455)
- Fixed a dashboard brought into a conversation showing no data until a reload; it now shows its queries running as you, then fills in (#1455)
- Fixed currency amounts like "$2,329 … $5.65" rendering as math in chat (#1461)
- Fixed the shared dashboard page's top bar, banner and badge staying in English (#1463)

## Version 0.0.598 (October 27, 2026)
- Added GPT-6.1 Terra to the OpenAI catalog and made it the provider default in place of GPT-5.6 Terra (#1476)
- Added saved queries to the BOW MCP server, so external clients run the organization's definitions instead of inventing their own (#1478)
- Added a shared service-account option for Google Drive, so members read the shared files without connecting their own Google account (#1483) — Service Account (shared) on the Drive connection
- Added Push to Git to the Agents page, pushing an instruction build as a branch and a pull request (#1473)
- Added a Copy button on finished AI replies in chat, copying the answer as markdown (#1469)
- Added an estimated token count under the instruction editor while editing (#1471)
- Added a live progress bubble while the agent works in 1:1 Teams chats (#1465)
- Added worker memory to indexing run events, and cut memory use while saving the catalog, so a run killed for memory can be diagnosed from its log (#1485)
- Added line-range and grep reads to `read_instruction`, so a long instruction is reachable past the first page (#1481)
- Fixed chat on a shared dashboard answering from the creator's rows instead of the viewer's (#1477)
- Fixed an agent's library files never reaching Auto chats, or chats where the file was uploaded afterwards (#1481)
- Fixed `grep_files` describing itself as connector-only, so the agent would not search a conversation's files (#1481)
- Fixed file tools missing in Auto chats, so the agent could not read files without a pinned agent (#1480)
- Fixed page images from `read_file` never reaching Bedrock and Gemini models (#1480)
- Fixed the agent asking for dashboard code it had already read, on large dashboards (#1470)
- Fixed `/swagger` showing a blank page on air-gapped installs, and enabled it in the air-gap bundle (#1472)
- Fixed the @mention menu finding no results when a mention is typed mid-sentence (#1475)
- Fixed an @instruction mention in chat showing a table icon instead of an instruction (#1474)
- Fixed indexing progress entries dropping out of a run's event log (#1485)
- Fixed an agent linked to a connection during its first indexing run being left with no tables (#1485)

## Version 0.0.597 (October 26, 2026)
- Added per-group default models, usable by the group even when restricted (#1466) — Settings → LLM → Group default models
- Changed the organization default model so it can be restricted; members without access get their group's default (#1466)

## Version 0.0.596 (October 23, 2026)
- Added a clear-all button to the Diagnosis query bar (#1452)
- Changed dashboards on /r and /reports to load faster (#1449)
- Fixed dashboards crashing when their code uses aliased imports such as `useState as useLocal` (#1450)
- Fixed dashboards opening on the wrong slice instead of the default (#1450)

## Version 0.0.595 (October 21, 2026)
- Added a "Create connections" role permission: members create connections and manage only their own, plus the agents on them (#1447) — `create_connections`
- Added deleting list rows from chat, after confirming the rows on a card (#1443)
- Changed sub-agents to run on the main conversation's model by default instead of the small model (#1444) — set `sub_agent_model` to `small` to keep the old behavior
- Fixed result filters not applying to the table in the side pane (#1446)
- Fixed trigger-spawned sessions titled with raw event data instead of a readable name (#1445)
- Fixed sub-agents refused a model the user can use when several providers offer it (#1444)
- Fixed the dashboard ⓘ icon showing as an empty box under some dashboard styles, and covering short labels (#1442)

## Version 0.0.594 (October 20, 2026)
- Added scheduling dashboard refreshes at any minute, not only on the hour (#1436)
- Fixed dashboard refreshes running on the server clock instead of the organization's timezone (#1437) — existing schedules move to the org timezone on upgrade

## Version 0.0.593 (October 19, 2026)
- Added instruction and table-selection tools to the BOW MCP server for agent managers (#1427) — `read_instruction`, `edit_instruction`, `describe_tables`, `edit_schema`
- Added a cap on MCP tools offered to the agent, with tool search for the rest (#1426) — `tools_max` in AI Settings → Tools & MCP (default 50)
- Added Priority form and column titles to the agent's context and to result headers (#1396)
- Changed agent replies to arrive faster: shared LLM and MCP connections, fewer context rebuilds, and earlier non-streaming API responses (#1426)
- Changed MCP tools to follow the agents a run uses, in Auto and pinned agents (#1426)
- Fixed MCP instruction tools ignoring agent permissions: members could attach rules to agents they can't see, and owners couldn't delete them (#1427)
- Fixed users without a grant getting a restricted model when the org has no default model (#1430)
- Fixed a failed Test connection on a per-user agent turning the agent off for the whole org (#1425)
- Fixed chat streams stalling behind buffering proxies (#1424)
- Fixed overflow recovery not running when OpenAI reports a context overflow mid-stream (#1416)
- Fixed Priority subform reads hanging on large companies (#1417)
- Fixed slow Priority queries when a line column only breaks ties (#1418)
- Fixed the training Summary showing the wrong review state for instructions (#1419)
- Fixed the trigger modal disappearing when switching to Edit (#1423)
- Fixed browser-tool pages failing to embed public iframes such as reCAPTCHA (#1428)

## Version 0.0.592 (October 17, 2026)
- Added paging through long files with `offset`/`length` on every file connection and on chat uploads (#1401)
- Added reading and searching .eml and Outlook .msg emails, including their attachments, on every file connection (#1402)
- Added sub-agents saving rows into the parent conversation's lists (#1394)
- Added messages between agents and their sub-agents, with send receipts and questions that pause the sub-agent until answered (#1406)
- Added listing every folder of a file connection in one call (#1410) — `group_by="folder"` on `list_files`
- Added saving a whole file or folder listing as a CSV the agent can query, so large libraries need one call instead of hundreds (#1415) — `persist=true` on `list_files`
- Added a compact card in chat for Polish requests from the dashboard element picker, instead of the raw prompt (#1413)
- Fixed long runs over scanned PDFs stopping with "Conversation too long for this model" (#1414)
- Fixed the agent failing to read files uploaded to a conversation (#1403)
- Fixed paged reads of text files on Files & Directories and S3 skipping text between pages (#1405)
- Fixed SharePoint 2010 file search running slow live crawls instead of answering from the index (#1409)
- Fixed agents being unable to read back the lists they fill (#1408)
- Fixed list saves rejecting partial updates and flat records (#1407)
- Fixed SharePoint Server deep search missing matches inside file contents (#1387)
- Fixed org admins being denied private or selectively shared reports on the share page (#1400)
- Fixed SharePoint Server file reads giving one error for both a missing and an ambiguous path (#1399)
- Fixed the dashboard breaking when the ⓘ icon is clicked in Polish mode (#1393)
- Fixed agents looping on empty saves while filling a list (#1398)
- Fixed Priority subforms failing when queried as tables (#1391)
- Changed the chat submit arrow to point up (#1412)

## Version 0.0.591 (October 15, 2026)
- Added keyword search and full-library browsing with paging, sorting and date filters for SharePoint Server connections (#1387) — `content` indexing option
- Added opening a saved list beside the chat, with rows updating live as the agent saves them (#1388)
- Added per-conversation API settings on reports (#1378) — `follow_ups`, `suggest_instructions`, `tools` on `POST`/`PUT /api/reports`
- Added list creation and editing by the agent in training mode, approved on a review card (#1390)
- Fixed one-time scheduled tasks running more than once or at the wrong time (#1386)
- Fixed removed table references reappearing on instructions (#1379)
- Fixed Git repository connections failing for SSH-style repo URLs with an access token (#1385)
- Fixed slow SharePoint file listing on large libraries (#1384)

## Version 0.0.590 (October 14, 2026)
- Bug fixes and security hardening (#1304)

## Version 0.0.589 (October 14, 2026)
- Fixed missing custom document libraries in on-prem SharePoint connections (#1380)

## Version 0.0.588 (October 13, 2026)
- Added read-only SharePoint 2010 connections (#1368)
- Added Elasticsearch query guardrails and per-connection query limits (#1372)
- Added a token cap for sub-agents (#1374) — `sub_agent_max_tokens` org setting (default 400,000)
- Added AI suggestions that turn an instruction on or off (#1375)
- Added `agent.name` as an LLM identity header, for per-agent usage in gateways such as LiteLLM (#1366)
- Added completions API opt-outs for follow-ups and instruction suggestions (#1365) — `follow_ups: false`, `suggest_instructions: false`
- Added an "Open report" link to Diagnosis runs for full admins (#1369)
- Fixed sub-agents reporting internal stop messages as findings, writing duplicate notes, and showing on shared pages (#1374)
- Fixed LLM calls failing on non-ASCII identity header values (#1366)
- Fixed "New report" from an agent page falling back to Auto (#1371)
- Fixed chart previews flickering while a report runs (#1373)
- Fixed Aria Operations alert definitions failing with 403 (#1367)
- Fixed Mermaid syntax errors leaving error graphics on the page (#1364)
- Fixed agent search freezing the server on certain queries (#1323)

## Version 0.0.587 (October 13, 2026)
- Added sub-agents: the agent delegates independent sub-questions (one hypothesis each in a root-cause analysis) to bounded background runs that report back in one fan-in turn (#1362) — controlled by the `enable_sub_agents` org setting and its `sub_agent_*` limits
- Added delegate cards with live progress, a background-tasks indicator with per-run stop, a Sub-agents section in the report Summary, and a Checkout Ops demo dataset for root-cause analysis (#1362)
- Added dynamic params for MCP connections (#1359) — values sent per question in `prompt.metadata`, limited to an admin allow-list
- Added admin-set member attributes in Settings → Members (#1361) — key/value pairs set on invite, edit or members import (`attr.<key>` columns)
- Added per-member identity for Qlik on-prem connections with per-user auth, taken from admin-set member attributes (#1363)
- Fixed adding a filter to a chart failing when the agent passed the chart's id (#1347)
- Added a chat card for added filters, showing the filter, query and errors (#1348)
- Fixed Run evals including draft and archived cases and following the Tests search (#1352)
- Fixed untranslated Accept/Reject buttons and statuses on training-mode review cards (#1346)
- Fixed Reload not refreshing the schema of shared connections (#1358)

## Version 0.0.586 (October 10, 2026)
- Bug fixes and UI improvements (#1291)

## Version 0.0.585 (October 10, 2026)
- Added the source code archive to air-gap releases

## Version 0.0.584 (October 8, 2026)
- Fixed directory profile sync with separate Entra SSO and Fabric apps — requires `offline_access` for SSO

## Version 0.0.583 (October 8, 2026)
- Added demo dataset generation for training mode (#1278)
- Added forking data apps with their resource definitions, without records (#1274)
- Added per-agent column visibility (#1275)

## Version 0.0.582 (October 7, 2026)
- Added Claude Haiku 5.5 as a preset Anthropic model, with adaptive reasoning effort (low to max) and its $0.10 / $0.50 per million token pricing

## Version 0.0.581 (October 7, 2026)
- Fixed recovery of missing Fabric and Power BI access for signed-in Entra users (#1271)

## Version 0.0.580 (October 6, 2026)
- Fixed agents saving to an Agent List over and over instead of finishing after the first save (#1268)

## Version 0.0.579 (October 6, 2026)
- Added prompt caching for Claude models behind an OpenAI-compatible gateway such as LiteLLM or OpenRouter (#1266)
- Fixed SSO users' disconnected on-behalf-of connections not reconnecting on their next login (#1261)
- Fixed SSO login failing on Postgres when recording the last login time (#1262)
- Fixed PDF export of docs failing behind a proxy with an internal certificate authority (#1264)
- Fixed Priority queries failing with a bare "400 Bad Request" instead of the server's error message (#1265)

## Version 0.0.578 (October 5, 2026)
- Fixed high-severity dependency vulnerabilities flagged by Snyk: upgraded the backend `mcp` client to 1.30.0 and the frontend `seroval` transitive to 1.6.8

## Version 0.0.577 (October 4, 2026)
- Added ION service-account authentication for Infor EPM connections

## Version 0.0.576 (October 4, 2026)
- Added SCIM group provisioning from Microsoft Entra ID, Okta and other identity providers (#1236) — synced groups are managed by the IdP and their members can't be edited in Settings
- Fixed Prometheus indexing failing on VictoriaMetrics servers that cap matched series, and labels missing for some metrics on large servers (#1237)
- Fixed scheduled agents sending the same email twice to one recipient in a single run (#1239)
- Fixed eight high-severity PDF parsing vulnerabilities by upgrading pypdf to 6.19.0 (#1238)

## Version 0.0.575 (October 3, 2026)
- Added artifact resources: persistent records, files and AI streaming (#1220) — default off in organization settings
- Added audit log streams to Datadog, Splunk, Microsoft Sentinel, Amazon S3, Google Cloud Storage, HTTPS webhooks and syslog (#1232) — Settings → Audit Logs → Streams
- Added an event details drawer, user, resource and time filters, and JSON/CSV export to the audit log
- Fixed audit log rows overlapping on actions with more than two parts
- Fixed AI tool audit events being dropped under load or when the database was briefly unavailable
- Made six connectors available without an enterprise license and unified license checks (#1225)
- Fixed report scrolling, dashboard refresh, reasoning settings and access checks; updated the not-found page (#1227, #1228, #1230, #1231)

## Version 0.0.574 (October 3, 2026)
- Added SAML single sign-on with any SAML 2.0 identity provider (#1219) — configured under `saml_providers` in `bow-config.yaml`
- Replaced the reasoning effort buttons with a Faster ↔ Smarter slider in the model picker (#1223)
- Fixed the fastest effort still running OpenAI models at medium reasoning (#1223)

## Version 0.0.573 (September 29, 2026)
- Added Claude Sonnet 5.5 (`claude-sonnet-5-5`) as an Anthropic preset — the new Anthropic default for new providers
- Added GPT-6.1 Sol (`gpt-6.1-sol`) as an OpenAI preset
- Replaced GPT Image 1 with GPT Image 2.5 Sunburst and Flare for image generation — GPT Image 1 shuts down December 1, 2026
- Fixed new image models reaching existing organizations unusable by image generation and listed in the chat model picker
- Fixed cached-token cost for GPT-6 Sol and GPT-6.1 Sol being overstated

## Version 0.0.572 (September 29, 2026)
- Removed the "User overnight learning" setting — overnight memory upkeep now follows the User memory setting
- Agent check-ins are now on by default — turn off with the `enable_agent_checkins` org setting

## Version 0.0.571 (September 28, 2026)
- Added agent check-ins: the agent schedules its own follow-up and notifies you only when something changed (#1200) — `enable_agent_checkins` org setting (default off)
- Added per-user memory: the agent saves, edits and searches personal facts, managed from a new Memory tab in your profile (#1201) — `enable_user_memory` org setting (default on)
- Added Agent Lists: typed tables an agent fills in from documents, emails or query results, with evidence, row history and CSV export (#1203)
- Added overnight learning: agents merge repeated suggestions into one nightly suggestion, and each user's memory and follow-up check-ins are kept current overnight (#1205) — `enable_agent_dreaming` and `enable_user_dreaming` org settings (default on)
- Added an expiry for unreviewed instruction suggestions (#1205) — `ai_suggestion_expiry_days` org setting (default 30, `0` = never)
- Added reasoning effort (Default, Low, Medium, High, Max) and search to the model picker, saved per conversation, scheduled task, trigger, prompt and eval case (#1206)
- Fixed Bedrock Sonnet 5 rejecting thinking requests, Azure GPT-6 failing tool calls on Chat Completions, and Gemini ignoring the reasoning level (#1206)
- Fixed connector-backed agents showing a generic icon in the agent header and settings instead of their brand logo (#1204)
- Fixed BOW monitoring queries and dashboards failing with "BOW history is still indexing" (#1202)
- Fixed a hardcoded SSL verification bypass in the OpenAI Responses client flagged by Snyk (#1199)

## Version 0.0.570 (September 24, 2026)
- Added a member's own usage quota under their name in the sidebar, with the full breakdown in the account menu (#1196)
- Added Infor EPM (Application Engine) connector (#1178)
- Added default model setting for dashboard chat (#1180)
- Fixed connection timestamps shown in the wrong timezone (#1179)
- Fixed transcript rendering, artifact caching, default reasoning effort, and "Thought for" showing tool run time instead of reasoning time (#1181)
- Fixed parallel data steps failing with "greenlet_spawn" errors (#1182)
- Fixed revoked columns and unchecked @table mentions reaching the agent prompt (#1183)
- Faster agent runs: lighter step saves, context refreshes, and token streaming (#1184, #1185, #1186, #1187)
- Fixed deleting an agent linked to a project wiping its content before failing (#1193)
- Fixed generated code hidden in monitoring traces for users with code access (#1194)
- Fixed unlinking a connection from an agent failing on PostgreSQL (#1195)
- Fixed a reached org usage quota being reported as a provider failure (#1197)

## Version 0.0.569 (September 22, 2026)
- Added GPT-6 Sol and GPT-6 Luna as OpenAI presets — GPT-6 Luna is the new small default

## Version 0.0.568 (September 22, 2026)
- Added Claude Opus 5.5 (`claude-opus-5-5`) as an Anthropic preset: 1M context, 128K max output, $4/$20 per million tokens
- Fixed Claude Opus 5 failing at low, medium or high effort — it was sent a fixed thinking budget the model rejects

## Version 0.0.567 (September 20, 2026)
- Fixed report titles never being generated on PostgreSQL deployments — every report stayed "untitled report". Generating the title at prompt time (#1160) made it the first LLM call of a run, and that call's quota pre-check, which runs in a worker thread, was executing on an event loop of its own; the first check of a run reads the database, and asyncpg refuses a connection borrowed across loops. The agent now binds the usage context to the run's loop before any threaded call, so the check comes back to the right loop (SQLite deployments were unaffected — its driver tolerated the cross-loop access, which is why this slipped through)

## Version 0.0.566 (September 20, 2026)
- Reports are named the moment you hit send, instead of after the run: the title is generated from the prompt itself and streamed to every open client, so the sidebar entry, the report header and the browser tab stop reading "untitled report" seconds into a run rather than minutes. The header types the new title in and the sidebar row reveals it (both respect reduced-motion), and a title you set by hand is never overwritten — including when you rename the report while generation is still in flight (#1160)
- Renaming a report from its header updates the sidebar immediately and saves once; pressing Enter used to leave the sidebar stale and fire two saves with two confirmations (#1160)

## Version 0.0.565 (September 19, 2026)
- Fixed cache-read costs being overstated 4x for Claude Fable 5.1 and Mythos 5.1, which bill a cache hit at 0.025x input where the rest of the Claude family pays 0.1x (#1158)

## Version 0.0.564 (September 19, 2026)
- Agent-loop prompt caching now actually holds across a run: the static context stopped changing shape mid-run, the one-shot prompts (code generation, visualization, follow-ups) send a cacheable system half, and the cache entry lives an hour instead of five minutes — measured 12–37% off a run's LLM cost with the same analyses produced — set `BOW_PROMPT_CACHE_TTL=5m` to go back to the short TTL (#1159)
- Prompt caching on Amazon Bedrock for Claude and Nova models, off via `BOW_BEDROCK_PROMPT_CACHE=0` (#1159)
- Cached tokens are priced by model family and cache TTL rather than by provider account: Claude on Vertex no longer bills cached tokens at $0, Claude on Azure no longer has an OpenAI-shaped discount subtracted from a cost that never included those tokens, and a 1-hour cache write bills at 2x instead of 1.25x. The Cost page gains a cache hit rate per provider, shown as "not reported" where the provider sends no cache telemetry rather than as 0% (#1159)
- Models absent from the preset catalog no longer record $0 spend when an admin supplied their cost rates (#1159)
- Claude Fable 5.1 (`claude-fable-5-1`) is a selectable Anthropic preset: 1M context, 128K max output, $10/$50 per million tokens. Not a default — at 2x Opus 5 and ~3.3x the Sonnet 5 default, moving an organization onto it is an admin's cost decision; Claude Fable 5 stays available (#1158)

## Version 0.0.563 (September 17, 2026)
- Custom queries are now called custom tables everywhere (settings, the agent tables page, the authoring modal, agent context, every locale), and Power BI joins the sources they can be built on. A Power BI custom table is a DAX query (one EVALUATE) that BOW materializes on a schedule; the semantic model is detected from the tables the DAX references or pinned from a new "Semantic model" picker. Designed against a live tenant: executeQueries truncates at 100,000 rows or 1,000,000 values with no error, so results are counted with COUNTROWS, fetched in value windows over a numeric or date column when they exceed one response, and refused if any row is missing. Agents then query the cached copy with plain SQL instead of writing DAX against the rate-limited API
- Artifacts get a parent identity with per-artifact version chains; every write site shares one version factory and the migration backfills existing rows without guessing lineage (#1079)
- The agent Files tab is a file browser with folder tree, search and in-place previews for connected file sources, sharing read_file's scope checks and audit trail (#1139)
- RTL: chevrons and arrows relying on the directional auto-flip now actually flip (#1147)
- The agent Files tree and the Uploaded panel stay in sync on upload and delete (#1148)
- Indexing runs no longer stay "running" forever: heartbeat, stale-run reaping, idle-based stage timeouts and a last-activity indicator (#1150)
- Clicking an agent's Instructions row on the agents page opens its instruction list in the right pane, with a search that matches instruction bodies (server-side, scoped to that agent) and a clear button; the "Search everything" box gets a clear button too (#1155)
- "All time" on the monitoring Explore, Cost and Diagnosis pages now covers the organization's whole history instead of the last 30 days; Diagnosis gains an "All time" preset with monthly buckets for old orgs, and the KPI cards drop the made-up trend for all time (#1156)
- Security: `@nuxtjs/mdc` bumped from 0.17 to 0.22 to clear a high-severity Snyk finding (SNYK-JS-NUXTJSMDC-19883915); the markdown render API is unchanged (#1157)
- Docker deployments no longer need `BOW_ENCRYPTION_KEY` set by hand: `start.sh` resolves it from the env var, then a keyfile (`BOW_ENCRYPTION_KEY_FILE`, default on a new `app_data` volume, also usable with Docker secrets), otherwise generating one and persisting it before the workers fork so every worker shares it. An unwritable keyfile still falls back to a temporary key, now with a loud warning instead of silent per-restart credential loss (#1002)

## Version 0.0.562 (September 16, 2026)
- Shorter generated code with stdout carried into retries, and a bounded Power BI DAX guide (#1145)

## Version 0.0.561 (September 15, 2026)
- Power BI forking and sharing fixes (#1141, #1142, #1143)

## Version 0.0.560 (September 14, 2026)
- The agent can now check that an interactive data app actually works before handing it over: with the new organization setting "Verify data apps" switched on, it opens the saved page, exercises representative filters and controls, compares what the page shows against what the backend returned, and repairs and rechecks the app when something is off. The checks and their screenshots collapse into one expandable group in the transcript with the supporting query and runtime evidence. The setting is off by default and also requires data visibility (`allow_llm_see_data`) to be on; access is re-checked before every browser step, so revoking either one stops an in-flight session from reading further. Static dashboards with nothing to interact with finish without an interactive check instead of being told to browse (#1133)
- Added a `run_query` tool, so the agent can answer "what about a different month/region?" by re-running a saved query with new parameter values instead of writing a new one. The run happens in viewer mode: it never creates a step or touches the query's saved snapshot or a shared dashboard, results are cached per viewer and value set, and a run that fails reports the failure rather than falling back to the stored results. Required values the caller did not supply come back as a structured prompt so the agent asks instead of guessing, unknown or identity-locked parameters are rejected, and the queries context now advertises which saved queries take parameters (#1135)

## Version 0.0.559 (September 13, 2026)
- Connection setup and management are now one flow with an explicit account scope: connecting, signing in and managing a connection share a single screen, cards are compact, organization vs. personal accounts and per-user sign-in state are spelled out, failures are styled as failures rather than empty states, and schema discovery reports bounded progress across connectors. The agent landing page shows which connections it can reach, and an agent's description gets its own full-width block (#1119)
- Fixed delegated (user_required) connections: the paginated schema read now warms a user's catalog overlay like its non-paginated twin, so an agent's Select Tables step no longer renders "No tables found" against a fully indexed connection; a failed post-login overlay sync no longer discards the OBO credentials it was provisioned with; and the OAuth redirect_uri honors X-Forwarded-Host, so sign-in works behind a proxy that rewrites Host (#1119)
- Added HubSpot's hosted CRM MCP server as a one-click catalog preset, connected through an admin-registered HubSpot app (client id/secret) with read-only CRM scopes by default; tools are discovered per connection rather than declared up front (#1120)
- Added a NetApp ONTAP connector, shipping as beta: inventory, topology, performance, events and other diagnostics from an on-premises cluster are cataloged as 466 selectable tables against the ONTAP 9.14.1 REST contract, queried read-only with verified TLS, explicit scoping and time/row/response budgets, and returned with missing values, source identity and query provenance preserved. Verified against a simulator, not yet against a customer appliance (#1122)
- Dark mode now covers the report view, the AgGrid tables and the query panel: grid cells, headers and borders inherit the app's theme tokens instead of balham's palette, and rendered markdown, badges and the instructions popover get dark variants (#1123)
- Roles can now withhold the agent's generated code. Two new org permissions appear in the role editor: "View generated code" and "Edit and run custom code" (the latter implies the former). Both are granted to every existing role and to new roles by default, so nothing changes until an admin unchecks them. Without `view_code` the code is stripped from the API payload itself — step code, tool results and arguments, per-query timing telemetry, and the live agent stream — not merely hidden in the UI, and the Code tab and Edit buttons disappear; the answer, chart and data are unaffected. Without `run_custom_code`, submitting code to `POST /api/queries/{id}/run` (builder mode), `/preview` and `/api/entities/preview` now returns 403; viewer-mode runs of an existing query stay open to everyone. The organization-level "Allow users to edit and execute the LLM generated code" setting is removed — it only ever hid two buttons and the API accepted caller-supplied code regardless, so an organization that had it switched off was never actually protected and will now see those buttons again until the permission is withheld on the role. Role create/update also reject unknown permission strings instead of silently storing them. When code is withheld, the planner is also told to answer in plain business language with no code, SQL or technical jargon — this reduces code the model volunteers, but it is a prompt constraint rather than a control: on a small model a user who asks for the query outright may still get it in prose, while the payload itself stays redacted (#1125)
- Added a Brocade Fabric OS connector, shipping as beta: port health, counters, optics, congestion, zoning and retained events from a SAN switch are cataloged as 12 primary diagnostic tables (156 more available opt-in), queried read-only over an allowlisted, bounded REST path with switch/FID identity and observation timestamps preserved on every row. Verified against a simulator on a 9.1.0b schema baseline, not yet against real hardware (#1126)
- Fixed background judge scoring running on the organization's regular default model: both scoring paths built the Judge with the run's own model while the feature gate checks the small-default model, so every completion was billed to the big model the gate exists to protect — and the judge's model drifted with Auto-router escalation and LLM fallback mid-run. Scoring now runs on the small default, as documented (#1127)

## Version 0.0.558 (September 12, 2026)
- Training mode can also edit what it produces: edit_doc, edit_artifact, read_artifact, read_query and add_parameter are available there, not just create_doc and create_artifact (#1104)
- The Power BI connection test walks further past unqueryable models, falls back to the known catalog for delegated access, and names the models that answered 404 instead of failing generically (#1105)
- send_email, notify and the MCP send_email tool now share one set of body formatting rules, so the agent stops emitting markdown that arrives as literal punctuation (#1108)
- Instructions no longer lose tables, links, images, rules and h4-h6 when rendered or re-saved; the read-only renderer and the editor are driven from one stylesheet and the rendered HTML is sanitized (#1109)
- All system email (invites, shares, welcome, password reset, verification) now goes through the organization's SMTP resolver instead of the global relay, with no silent fallback, and "Test connection" sends a real message to the caller and names the stage that failed (#1110)
- The tables selector scopes per-user access per connection rather than per data source, so an agent with a delegated connection shows every connection's tables and no longer leaks another user's delegated models (#1111)
- Fixed the agent losing context sections (saved queries, schemas) to a concurrent-session race after each step commit, and let the DB connection pool drain: BOW_DB_POOL_SIZE, BOW_DB_MAX_OVERFLOW and opt-in BOW_DB_IDLE_SESSION_TIMEOUT_MS (#1112)
- Added Google Cloud Vertex AI as an LLM provider, covering Claude, Gemini and third-party MaaS models on one configuration, with ADC or service-account auth, regional/global endpoint derivation and custom model IDs (#1113)

## Version 0.0.557 (September 8, 2026)
- Added an OpenText Documentum file connector, shipping as beta: browse, search and read documents from a repository over Documentum REST Services, scoped to a root folder, with repository username/password, an OTDS client, per-user OTDS impersonation, or OTDS sign-in (#1097)
- Saved queries can be authored by hand from an agent's Queries panel with a "New query" button: a workbench layout with the code editor, a parameters sidebar and a results preview (Cmd/Ctrl+Enter to run), previewed through the new stateless `POST /api/entities/preview` endpoint before anything is saved. Entity managers publish directly; other members create a suggestion pending review, mirroring the report's Save Query tiers. The slug is derived from the title and parameter declarations are validated strictly on save (#1098, includes #1088)
- The Diagnosis page under Monitoring is rebuilt as a log explorer: one KQL-shaped query bar (`status:error`, `user:(dana OR omer)`, `cost:>$0.50`, `duration:>30s`, `created:-7d`, `tool:create_data tool.status:error`, and more) replaces the issue tabs, dropdowns, KPI cards and search box, and lives in the URL. Rows are agent runs that expand to their tool calls, with a filter builder, quick-filter chips, a per-tool strip and a histogram all writing into the same query. Runs now carry rollup columns (cost, tokens, model, judge scores, feedback, tool counts) refreshed at run end and backfilled by `scripts/backfill_agent_execution_rollups.py`; per-run cost attribution is recorded on usage records, and older runs show an approximate `~$` cost. The `diagnosis/users`, `diagnosis/timeseries` and `issues/compact` console endpoints are removed. Training mode gains a built-in BOW source: agent managers can ask for saved tables of runs and tool calls from agent history (scoped to the agents they manage, with the same query grammar), chart and refresh them, and the results carry their access policy wherever they are reused; this replaces the list_agent_executions tool (#1099)
- Expanding an agent in the knowledge explorer no longer auto-opens its Instructions group; it opens only on click, via `openAgentSection`, or right after creating the agent (#1100)
- Training mode can now produce documents and dashboards: the create_doc and create_artifact tools are available there as well as in chat, while the training prompt keeps instructions as the primary goal (#1102)
- The home prompt box's Chat/Training picker now carries into the new report, so a conversation started in Training opens in training mode; creation enforces the same gate as switching an existing report (the organization's `enable_training_mode` flag and manage-instructions access on every attached agent), and a denied request leaves no half-created report behind (#1103)

## Version 0.0.556 (September 8, 2026)
- Added a read-only Kubernetes connector (infra, enterprise): workloads, nodes, events, networking, storage, discovered CRDs, metrics-server usage and pod logs are cataloged as tables, authenticated with a service-account bearer token and a cluster-wide read-only RBAC manifest. The connect form can now render a numbered setup guide with copy buttons above the fields, and hides the "Require user authentication" toggle for connectors without a per-user auth variant (#1087)
- Postgres data sources gain an `sslmode` setting, so providers that reject unencrypted logins (such as AWS RDS with IAM auth) can be connected with `require` or stricter; the default `prefer` leaves existing connections unchanged (#1089)
- Dashboards can be renamed from the dashboard pane by the report owner, and the toolbar is decluttered: Data, Schedule, Export, Full screen, Open in new tab and Rename move into a `⋯` menu while Refresh, Download, View as and Share stay visible (#1085)
- Fixed the single-provider SSO auto-start firing on every sign-in visit, which made sign-out on an `sso_only` instance land straight back in the app. It now runs only for the embedded `/authorize` flow or when a `login_hint` is present (#1091)

## Version 0.0.555 (September 5, 2026)
- Document artifacts can now be exported as PDF, rendered through the real document viewer in headless Chromium instead of the browser print dialog (#1060)
- Queries moved from their own page into the agents knowledge tree: each agent has a Queries row that opens its saved queries in the side panel, and unpublished queries are no longer served to members who don't own or manage them (#1061)
- Hardened SQL Server Kerberos delegation: connection handshakes serialize around the process-global credential cache and each worker gets a private ccache, so concurrent service-account and per-user connections can no longer pick up the wrong identity (#1062)
- Session tokens are now revocable: logging out, changing or resetting a password, and the new admin force-signout all invalidate every session token already issued to that user. **Upgrading signs every user out once** (#1063)
- SSO sign-in no longer returns the session token in the redirect URL; the callback redirects with a single-use 60s code the app trades for the token over POST (#1063)
- Sign-in auto-starts the SSO round trip when there is exactly one provider in `sso_only` mode, and `login_hint` is carried through to the provider so an embedding app opens BOW without a chooser (#1064)
- Prometheus connector is out of `dev_only` and ships as beta, with histogram/summary metrics typed from their base metric, schema discovery bounded to a recent window, and a configurable request timeout and discovery lookback (#1065)
- Added an AWS CloudWatch connector, shipping as beta: log groups (via Logs Insights) and metrics are cataloged as tables on one connection, with static keys, assume-role, or the default credential chain (instance profile / EKS IRSA) (#1066)
- OpenAI catalog adds GPT-6 Astra as a selectable model: GPT-6 requests omit temperature and route tool calls through the Responses API, including on gateways with a custom base URL. GPT-5.6 Terra remains the default and Luna the small-model default, so no organization changes model or cost on upgrade (#1068)
- SQL data sources now introspect foreign keys (Postgres, SQL Server, MySQL/MariaDB, Oracle, Snowflake), so the agent sees table relationships without manual configuration; relationships pointing outside the selected tables are pruned from context, and the table picker shows a related-tables badge (#1069)
- Added a catalog of 12 pre-built skills (train an agent, audit the instruction set, migrate a BI dashboard, create eval cases, complex parameterized dashboards, Mermaid ERD, company dashboard and deck themes, scikit-learn modeling, infrastructure RCA, evidence research, usage review), browsable from Skills in the knowledge explorer and enabled per organization by an admin. Skills no longer appear under Global instructions and an enabled skill opens in the normal instruction editor; skills scoped to specific agent modes are no longer advertised outside them, and instruction lists now carry a skill's one-line description instead of a prefix of its body. The read_instruction tool card reads "Read skill" when the instruction is a skill (#1070)
- Added a SharePoint Server (on-premises) file connector for self-hosted farms, reading document libraries over SharePoint's own REST API rather than the Graph API — no Entra app registration needed. Authenticates with Windows credentials (NTLM, per-connection or per-user) or a Kerberos service account (#1071)
- Table selection gains a Visual view beside the List view: an ERD canvas laying out relationships across a connection's tables, with selection, focus/expand and custom-query selection shared between the two, table metadata and metrics on the cards, agent-scoped recent prompts in a table's details, and a column browser that scrolls into view with its search focused (#1072)
- The onboarding connector step now leads with the connectors new workspaces most often start with, browsable by category chip (defaulting to Popular), plus a search box that always queries the full catalogue — matching title, type, description, category and common aliases like "postgres" or "excel" (#1073)
- Removing a member now deactivates their account when it was their last organization, so they can no longer sign in and their personal API keys stop working immediately — their reports, queries and history are kept, and re-inviting them restores access. Applies to single-organization installs (`allow_multiple_organizations` off). Signing in to a disabled account now says so, disclosed only after the password is verified, and a mistyped password reports "Invalid credentials" instead of the raw `LOGIN_BAD_CREDENTIALS` code (#1074)
- The sign-in and sign-up pages share one provider-button component and a cleaner monochrome layout: each identity provider is shown by its real name and logo (Microsoft, Google, or a generic mark for a custom OIDC issuer), derived from the issuer URL rather than the provider's config key (#1075)
- LDAP / Active Directory sign-in now fails closed: TLS is verified before either bind and certificate checking cannot be disabled (point `config.ldap.caCertsFile` at a private CA bundle), a service-account `bindDn` is required, and sign-in is admitted only for members of an explicit `admissionGroupDn` inside one `organizationId`. An LDAP login can no longer take over an existing local account that happens to share its email, and there is no local-password fallback while the directory is unreachable — `allowLocalSuperuserLogin` is the one explicit recovery path. **Upgrading breaks any deployment that relied on anonymous bind, or on local-password fallback during a directory outage** (#1067)
- Directory group sync is scoped to a single organization and can no longer touch memberships it does not own: an empty or partial directory result no longer deletes invited members, and a failed reconciliation rolls back instead of applying halfway (#1067)
- Kerberos delegation to SQL Server now takes the impersonated principal only from a verified directory identity — provider, SID and subject must all match — instead of falling back to the signed-in user's email address or a saved form value, and `kerberosRealm` sets the AD realm independently of users' email/UPN suffixes. **Members whose delegated identity was previously inferred from their email need a linked directory identity, or their per-user connections will stop authenticating** (#1067)

## Version 0.0.554 (September 3, 2026)
- Added a side panel view for query results with a full-width preview (#1054)
- Added scikit-learn support with ML training constraints (#1055)
- Added VMware Aria Operations connector for infrastructure RCA (#1056)
- ServiceNow connector can now fetch record attachments as files (#1057)
- Dashboard queries can now be managed from the artifact panel's Data modal (#1052)
- Files are now found by their containing folder, and the read_file PDF card is calmer and more compact (#1059)

## Version 0.0.553 (September 2, 2026)
- Saved queries can be loaded with parameter values without LLM code generation: run API, entity page, and the agent's describe_entity
- Entity save/edit form now says "Agents" instead of "Data Sources"
- Fixed the planner never seeing saved queries or @mentions on the default prompt path; saved queries are now discovered on the agents a chat runs against, including new chats

## Version 0.0.552 (September 2, 2026)
- Files produced by tools (MCP responses, write_csv output) no longer appear as pending attachment chips in the report prompt box

## Version 0.0.551 (September 1, 2026)
- MCP tool results now reach the agent whole when they fit the inline budget, instead of being reduced to the first detected record list; deep envelopes are also detected (#1041)

## Version 0.0.550 (August 28, 2026)
- Viewers can now chat with a shared dashboard on /r/{id}, with owner-controlled scope and per-viewer isolated threads (#1034)
- Made the artifact sandbox and AgGrid tables dark-mode friendly (#1033)
- Splunk and Elasticsearch/Kibana connectors now catalog dashboards and saved searches, and can run them for RCA workflows (#1032)
- Added a per-platform toggle to disable the new-conversation-report announcement on Slack, Teams, Google Chat, and email (#1031)
- Overhauled artifact iteration: planner-authored artifacts with mechanical edit tools, id-keyed viz bindings, edit-first routing, and dashboard filters with parameters by default (#1030)
- Query results are now encrypted at rest (enterprise data_encryption): Step/Entity data, tool results, and context summaries stored as Fernet envelopes under BOW_ENCRYPTION_KEY, with plaintext rows still readable (#1019)

## Version 0.0.549 (August 25, 2026)
- Added native Azure AI Foundry endpoint support to the Azure connector, with editable model ids and fast-failing model-not-found errors (#1020)
- Rejecting all hunks of a suggested new instruction now retires its orphaned draft, so it no longer resurfaces in search or counts (#1021)
- Renamed the 'intelligent' instruction load mode to 'Smart' across the UI, with localized labels (#1022)
- Fixed unreadable instruction body and mention chips in dark mode (#1023)
- LLM providers can now attach custom HTTP headers and forward user identity to gateways, and Azure gains Entra ID auth (#1025)

## Version 0.0.548 (August 24, 2026)
- Custom LLM models (Azure deployments, Bedrock, OpenAI-compatible endpoints, fine-tuned ids) can now be given an editable display name, distinct from the model id (#1018)
- Localized the reports UI and AI settings across all supported languages, with right-to-left layout fixes (#1018)

## Version 0.0.547 (August 24, 2026)
- Fixed agent follow-ups losing tool results across completions, compaction, and process interruptions (#1016)

## Version 0.0.546 (August 23, 2026)
- Added HTML export to artifacts — download a dashboard as one standalone, fully offline HTML file (no login, no network)

## Version 0.0.545 (August 22, 2026)
- Introduced parameterized queries and personalized artifacts — dashboards take typed viewer inputs and identity-scoped parameters, with per-viewer results and refresh on open

## Version 0.0.544 (August 20, 2026)
- Report owners can hide the Data tab from viewers of a shared report — an "Include Data Tab" checkbox in the share dialog controls whether /r/{id} shows the queries behind the report

## Version 0.0.543 (August 17, 2026)
- Added AppDynamics (Cisco / Splunk AppDynamics) APM connector — topology, service map, business transactions, metrics, events, health-rule violations and snapshots via the Controller REST API (beta)

## Version 0.0.542 (August 17, 2026)
- Added physical tables and semantic metadata for SQL Server Analysis Services Tabular models

## Version 0.0.541 (August 16, 2026)
- Added per-agent export — download an agent's instructions, config, and evals as a zip bundle
- Fixed entity creation permissions so agent managers and owners can save queries

## Version 0.0.540 (August 15, 2026)
- Added OAuth access to the full BOW API for custom data apps

## Version 0.0.539 (August 14, 2026)
- Context budget now trims geometrically with conservative token estimates instead of overrunning the model's window
- Fixed python-pptx slide previews rendering as raw text when a preview image is missing
- Added file-based Power BI (.pbix) connector
- Added monday.com as a queryable data source (GraphQL API)
- Added SharePoint Lists connector
- Added DataTable component for artifacts with sorting, pagination, and CSV export
- Dashboard filters now match against exactly what the grid shows, via one shared evaluator
- Idle SQL source sessions are closed instead of being held open indefinitely
- Fixed hunk key collisions when accepting repeated identical instruction edits
- Fixed terminal agent outcomes being skipped in concurrent tool dispatch

## Version 0.0.538 (August 12, 2026)
- Fixed reading a file whose name is stored in a legacy codepage (Hebrew shares, Windows-written directories) — the read failed and ended the rest of the agent's turn with it
- Fixed garbled filenames in file listings when a folder and the file inside it use different legacy codepages

## Version 0.0.537 (August 12, 2026)
- **Reports with long histories open in about a second instead of tens of seconds** — the timeline ships bounded previews and hydrates full results only where they're shown; result cards, exports, version history and "Added to Dashboard" state behave exactly as before

## Version 0.0.536 (August 11, 2026)
- Improved agent prompt efficiency
- Added support for Qlik Sense on-prem

## Version 0.0.535 (August 11, 2026)
- **Elasticsearch connections now work with index-scoped API keys** — a key without the cluster `monitor` privilege could not be saved at all; connections need only `read` + `view_index_metadata` on the indices they expose, and one unreadable index pattern no longer empties the whole catalog

## Version 0.0.534 (August 10, 2026)
- **An agent built on a very large connection no longer comes up with zero tables** — past ~32,700 tables the catalog copy failed outright and "Reload tables" could not recover it; opening such a connection is also far faster

## Version 0.0.533 (August 10, 2026)
- **New Salesforce auth method** — Connected App via OAuth Client Credentials (Consumer Key + Secret, no username)

## Version 0.0.532 (August 10, 2026)
- **A shared conversation now reads like the conversation it came from** — the link showed a column of empty bubbles wherever a silent session event sat, paged in almost nothing on a busy report, dropped diagrams and formulas to raw source, and reduced eval runs, clarifying questions and the knowledge harness to grey debug lines

## Version 0.0.531 (August 8, 2026)
- **Evals you run from an instruction change now report back in the conversation** — the result used to live only in the tab that started it

## Version 0.0.530 (August 8, 2026)
- **Green CI** — fixed two Postgres-only e2e test failures caused by a timezone-aware datetime and a test seeding a dangling foreign key

## Version 0.0.529 (August 7, 2026)
- **SSO groups no longer show up as raw UUIDs** — an Entra group the directory lookup couldn't name landed in Settings → Groups as a bare `85f43b45-99ae-…` beside properly named ones; those ids now resolve where they can (directory roles and administrative units included) and read as unresolved where they can't, existing rows are relabelled on upgrade, and two directory groups sharing a display name no longer cost a user their group memberships at sign-in

## Version 0.0.528 (August 7, 2026)
- **Permissions, reliability and workflow improvements across agents, instructions and evals**

## Version 0.0.527 (August 7, 2026)
- **An agent you can't manage now lists only the tables it actually uses** — its Tables panel showed the whole connection catalog, deselected tables included, so a read-only viewer read "2/12 active" next to ten table names the agent never touches. Managers still see everything they choose from
- **Deep Analytics mode has been removed** — the mode picker on the prompt box now offers Chat and Training only, and disappears entirely for users without training access rather than showing a single-item menu. Existing Deep Analytics conversations, scheduled prompts and triggers are migrated to Chat and keep working; reports that still carry the old mode read back as Chat instead of erroring. Instruction scoping loses its Deep option and becomes a single choice — All modes, Chat only, or Training only — with instructions previously scoped to Deep alone now scoped to Chat.

## Version 0.0.526 (August 6, 2026)
- **Reliability fixes** — more resilient tool-call parsing and `write_csv` (including Hebrew content), an agent loop that no longer reports empty/stalled turns as success, steadier artifact creation and editing, and more accurate error reporting on `create_data` failures

## Version 0.0.525 (August 5, 2026)
- **A new report in a project now shows the project's agent instead of "Auto"** — the report already carried it, but because a fresh report holds exactly the project's defaults, the prompt box collapsed that into a generic "Auto" chip and the agent picker highlighted nothing, so there was no way to tell which agent was answering. The chip now names it, and a single selected agent is named everywhere rather than shown as a bare icon
- **Starting that report from the sidebar or the command palette keeps it in the project** — the project page promises its agents are "copied onto every new report created in this project", but that only held for the New report button on the page itself; the other two entry points created a workspace-level report attached to every agent in the org

## Version 0.0.524 (August 5, 2026)
- **Enhanced Custom API connector** — redesigned tool editor with per-tool live tests and approval policies, Basic Auth, CSRF token flow for SAP-style APIs, and pinned parameters

## Version 0.0.523 (August 4, 2026)
- **Redesigned LLM settings** — provider chips, and a per-model card for editing details
- **Cleaner eval runs page** — compact list, expand a case to read it like a report
- **Splunk works on restricted deployments** that block wildcard index searches

## Version 0.0.522 (August 4, 2026)
- **Reading large scanned documents no longer fails** — a scanned page was sent to the model as an oversized image the provider rejected ("image exceeds 5 MB maximum"), erroring the turn and every one after it; pages and uploaded pictures are now sized for the model automatically

## Version 0.0.521 (August 4, 2026)
- **Attaching an image no longer breaks or blinds the AI mid-analysis** — on Anthropic and Bedrock, any conversation carrying an image (an uploaded screenshot, or a scanned page the AI read from a file) failed with a provider error on the AI's first tool call; on OpenAI, Azure and OpenAI-compatible endpoints such as LiteLLM, the model silently lost sight of the image as soon as it started using tools and told you it "couldn't see the attachment". Images now stay visible to every provider for the whole conversation

## Version 0.0.520 (August 3, 2026)
- **Instruction reviews now show exactly what changed** — a suggested edit no longer re-displays text that's already live (or duplicates it when you accept), Accept/Reject on a chat card acts only on that suggestion instead of everything pending, the AI edits surgically with anchored changes rather than rewriting the whole instruction, it's told whether you accepted or rejected each suggestion so it stops re-proposing rejected ones, and report pages stop double-fetching on load so they settle without flickering
- **Gemini works again** — every Google model on offer had been retired by Google, so each question came back with "this model is no longer available" and switching models just produced the same error on the next one; the list is now Gemini 3.6 Flash, Gemini 3.1 Pro and Gemini 3.5 Flash-Lite, and existing workspaces are moved off the dead models automatically
- **Claude Opus 5 is available**, replacing Claude 4.6 Sonnet in the model list

## Version 0.0.519 (August 3, 2026)
- **The AI remembers what it already did** — every tool result is now part of the conversation the model actually sees, so it stops re-reading files it just opened and re-running work it just finished; a file it pulls from a connection stays usable for the whole report instead of going stale after one step, and those background fetches no longer show up as attachments in your message box

## Version 0.0.516 (August 2, 2026)
- **Emailed and exported PDFs no longer lose content** — a dashboard sent as a PDF kept only what happened to be visible on screen: the right-hand columns of a wide table, the rows below a scrolling panel and the right edge of a chart were silently dropped. Reports are now rendered for paper — scrolling panels are opened up, the page is laid out at the printable width on a landscape sheet, and charts are re-drawn to fit. A dashboard that can be scaled onto one page arrives as one page; a longer one paginates without splitting cards or charts and repeats table headers
- **Presentations export as the actual deck** — a slides report emailed as a PDF arrived as pages of raw generation code; it now converts the PowerPoint file itself
- **Images embedded in a dashboard now appear in its PDF** instead of a placeholder

## Version 0.0.515 (August 2, 2026)
- **Pick your agents from a blank report** — an empty report lists your agents, most-recently-used first and searchable; select one or several and the starter questions below follow

## Version 0.0.514 (August 2, 2026)
- **Custom queries now work on PostHog connections** — materialize a HogQL query on a schedule and agents answer from it 5-600x faster than through the API, with no rate limit and past PostHog's 50,000-row-per-query ceiling

## Version 0.0.513 (August 2, 2026)
- **Learnings captured after an analysis no longer overwrite each other** — when the AI refines the same instruction several times in one session the changes now build on each other instead of only the last one surviving, and it won't suggest something that is already waiting for your review

## Version 0.0.512 (August 2, 2026)
- **One header on an instruction under review** — opening a pending instruction in the knowledge explorer no longer stacks two "Pending review" bars; the change count and Accept all / Reject all moved into the instruction's own header, next to Edit
- **The review bar is now translated** — its labels were English-only regardless of the selected language

## Version 0.0.511 (August 2, 2026)
- **Agent overview counts are now clickable** — the tables, tools, files and instructions counts on an agent's overview jump straight to that section, just like clicking the matching row in the knowledge explorer tree

## Version 0.0.510 (August 1, 2026)
- **Organize an agent's instructions into folders** — group instructions into nested folders per agent, drag them between folders, and rename or delete folders freely; the folder path is passed to the agent as a light hint but never changes which instructions apply, and deleting a folder just moves its instructions back out

## Version 0.0.509 (August 1, 2026)
- **Better slide decks** — the agent now works from a storyline with takeaway titles and one idea per slide, holds a single visual system across the deck, and follows the same rules when you ask it to edit one
- **Images in decks and documents** — generated or uploaded images can be placed on slides and embedded in documents with `{{file:<id>}}`
- **Editing a deck now rebuilds it** — an edited presentation regenerates its PowerPoint file and preview images instead of leaving the previous version's

## Version 0.0.508 (August 1, 2026)
- **More reliable slide decks** — a deck no longer fails when a chart has no data or its preview can't render, chart labels stay readable on dark backgrounds, content stays inside the slide, and title-only decks are allowed

## Version 0.0.507 (August 1, 2026)
- Added **Browser** — attach a Browser connection scoped to a URL allowlist and the agent can open pages, read and interact with them, download files, and capture screenshots

## Version 0.0.506 (August 1, 2026)
- Added **OneNote** — connect Microsoft OneNote and the agent can search, grep and read your notebook pages, including the images embedded in them

## Version 0.0.505 (August 1, 2026)
- **Live report status everywhere** — the sidebar, reports list, project pages and home cards now show each report's state at a glance: a spinner while it runs, a pulsing amber dot when it's waiting for your input (clarifying question or tool approval), an amber dot when a run failed since you last looked, and a blue dot for unseen activity
- **Lists re-sort in real time** — a report jumps to the top of the sidebar and lists the moment new activity lands, without refreshing the page
- **Scheduled tasks now have titles** — shown in the tasks list, run notifications, and spawned run-reports; the agent names tasks it creates, and titles are editable in the schedule modal
- **Scheduled tasks and Triggers pages get All | Active | Paused filters, search, and a per-row pause/resume toggle**, with the trigger name as the card headline

## Version 0.0.503 (July 31, 2026)
- **Improved system prompts** — smaller, faster, less narration, and answers end with actual findings
- **Automatic agent context** — the AI searches your agents and sets the report's context itself; no need to pick one before asking
- **Improved UI for agent selection and tool activity** — research steps collapse into one live status line, expandable to the full chain

## Version 0.0.502 (July 30, 2026)
- **Custom queries now work on Microsoft SQL Server connections** — the acceleration feature was fully built for SQL Server but hidden by a type-casing mismatch, so the "Add Custom" option never appeared

## Version 0.0.501 (July 30, 2026)
- **Sign in with Google now works on BigQuery** — enabling per-user authentication with an OAuth client configured turns it on automatically, and a scope error that broke Google's consent screen is fixed

## Version 0.0.500 (July 30, 2026)
- Added **Sign in with Snowflake** — per-user OAuth for Snowflake connections, so each person queries with their own Snowflake account, role and permissions

## Unreleased
- **Rejecting suggested instruction changes now clears the "Pending review" badges immediately and durably** — a suggestion whose change was already contained in the live text could previously keep an instruction flagged as pending forever (rejecting did nothing and refreshing brought the badge back), and the "N pending" count now drops without a page refresh

## Version 0.0.499 (July 30, 2026)
- MCP tool approvals now resolve reliably, show who allowed or denied each call, and a one-time deny no longer blocks the tool forever

## Version 0.0.498 (July 29, 2026)
- Shared dashboards can now run under each viewer's own data access, so every person sees only their own rows

## Version 0.0.497 (July 29, 2026)
- Custom query **speedup** is now available on **Snowflake**, **BigQuery** and **Microsoft Fabric**

## Version 0.0.496 (July 29, 2026)
- Added **custom queries (beta)** — an admin with connection-manage rights writes SQL on a connection, and BOW re-runs it on a schedule into an encrypted local copy that agents query instead of the source. A legacy Oracle or SQL Server box stops seeing an agent's exploratory bursts entirely: the same six-query workload went from 24 statements against the source to none. Agents get a real SQL engine over the cached result — joins, CTEs and window functions work regardless of what the source supports — and are told how fresh the data is so they can say so. Activation is per agent (off by default for new ones), and the cached copy is encrypted at rest, so it stays readable only through BOW even on shared storage. Available for PostgreSQL, MySQL/MariaDB, SQLite, SQL Server and Oracle; off by default under **Custom queries** in AI settings
- Added **row-level security** on custom queries — a cached copy holds every row the connection's credential could see, so a policy can filter it per person against their synced profile attributes (department, office), their groups, or their roles, with per-group and per-role grants and a "sees everything" escape hatch. Enforcement is structural rather than a filter bolted onto generated SQL: each request gets a private catalog containing only the rows that person may read, so there is no unfiltered copy for a query to reach. An unresolved identity sees nothing rather than everything, and **Preview as** shows exactly what a chosen member would get — before the policy is saved. Policy changes are recorded in the audit log with both the old and new rule

## Version 0.0.495 (July 28, 2026)
- **The Agents page is up to 99% faster** — instruction counts, an agent's instruction list and the agent picker no longer slow down as a workspace accumulates instructions, unreviewed suggestions and agents, and the "All instructions" count no longer over-reports

## Version 0.0.494 (July 28, 2026)
- **Results from MCP and custom-API tools now reliably reach the tools that analyze them** — every call saves its result to a file exactly as the server sent it and hands the next tool that file, so a result the table detector didn't recognize, a plain-text result, or a response too large to parse no longer ends a turn with no data (#812)

## Version 0.0.493 (July 27, 2026)
- Added **Projects** — private, shareable folders for reports and dashboards, with default agents, files and instructions (#803)

## Unreleased
- The **All instructions** filters are now proper in-app controls instead of native dropdowns: agents and people are multi-select with search, "Made by" is an always-visible chip row, and what's currently filtered shows as removable chips. Translated into all ten languages

## Unreleased
- Added **All instructions** on the Agents page — one place to see every instruction across all agents, filter by state, and read a **changelog** of every change to them. Each changelog entry shows who made it (a person, a Git sync, or the agent itself), what it touched, and its net effect, so a change that stopped instructions reaching the agent reads as a single `−251` row. Filterable by agent, person and source, and linkable via `/agents?instructions=all`
- Instructions the live build isn't carrying are now visible and countable (`Not live`) instead of being unreachable through the API — previously the instruction list could only ever return what the live build contained, so a set of instructions could silently stop being used with no view able to show it
- Fixed instruction lists silently showing only part of an agent's instructions — every list, tree and picker asked for one capped page and rendered it as if it were the whole set, so past 200 instructions the oldest ones simply weren't there. Rows now load through a light projection (`GET /instructions?view=light`) that drops the instruction body, and the surfaces page through all of them
- Fixed "select all" bulk update/delete of instructions silently affecting nothing (the request exceeded the endpoint's page limit and failed)

## Version 0.0.492 (July 27, 2026)
- Added **Refresh when opened** to a report's schedule settings — the schedule modal now asks one question ("Refresh data": Off / Recurring / When opened), and a report set to "When opened" reruns the queries behind its dashboard when someone opens its shared page, so a link that gets visited rarely is never showing week-old numbers. Traffic does not become query volume: a report reruns at most once every 5 minutes no matter how many people open it or how often they reload, simultaneous viewers collapse to a single rerun, and a viewer who arrives inside that window simply gets the data already on the page. The refresh runs with the report owner's data-source access (viewers may be anonymous) and only for people who can already view the report

## Version 0.0.491 (July 27, 2026)
- Added a **Verify SSL** toggle to the ServiceNow connector, matching the other HTTP-based connectors — needed when the instance is reached through a TLS-inspecting proxy or sits behind an internal CA the backend does not trust
- Added **Infer Schema From Data** to the ServiceNow connector — derives table schemas by sampling rows instead of reading `sys_dictionary` and `sys_db_object`, so an integration user granted read on specific business tables (e.g. `em_event`, `em_alert`) can index them without a metadata-read grant; tables that return 403 are skipped rather than failing the whole index

## Version 0.0.490 (July 26, 2026)
- **Testing a SharePoint connection and signing in to OneDrive no longer wait on a full drive walk** — neither delay was the connection check itself. The pre-save "Test" ran a *count* of the source by enumerating it (`list_files`), and the OneDrive OAuth callback built the signing-in user's catalog **inline on the redirect**, so the browser sat on the callback URL for the length of a recursive walk of their whole drive (OneDrive walks recursively by default). Both walks were serial — one Graph `children` round-trip per folder — over a connection rebuilt (TCP + TLS handshake) for every single request, and the sign-in walk was wrapped in a best-effort `try/except`, so a Graph throttle midway meant minutes of waiting followed by an empty catalog and a log line. Now: the connection test is **bounded** (token → site/drive/root → one 5-item page of the scoped root) and reports per-step timings so a slow test says *which* step is slow; the pre-save file count stops at 200 and is shown as "200+"; the post-sign-in catalog build runs as a **tracked background job** so sign-in returns immediately, with live progress ("listing folders 34/120") on the connection card and in the tables step, which reloads itself when the build lands. The walk itself is also much faster: one pooled HTTP client per connection (keep-alive instead of a handshake per folder) and sibling folders enumerated concurrently. SharePoint and OneDrive also gained the `Indexing` (`none` / `metadata`) and `Max Files` settings the Files-and-S3 connectors already had, so a huge library can skip cataloging entirely and read live instead. The bounds hold for the new all-libraries (`*`) SharePoint mode too: the fan-out stops at the file cap instead of walking every library, and the connection test still probes one.

## Version 0.0.489 (July 26, 2026)
- Fixed "Failed to load instructions" — an org that ended up with two builds marked as the live main build could no longer read any of its instructions (list, counts, and the agent's own instruction context all failed); duplicates are now repaired on upgrade, prevented by a database constraint, and tolerated by every reader
- Added a Priority ERP connector (#783)

## Version 0.0.488 (July 25, 2026)
- Added Slack Socket Mode as the default connection for new Slack setups — no public URL or signing secret needed (#773)
- Added the Slack Agent experience: suggested prompts, native "is thinking…" status, and threaded agent conversations (#773)
- Fixed chat replies being dropped and the ✅ reaction landing before the answer on Slack, Teams, WhatsApp, and Google Chat (#773)


## Version 0.0.487 (July 25, 2026)
- Added Google Chat as a new chat channel (#771)

## Version 0.0.486 (July 24, 2026)
- **Tableau reloads now reuse the indexed catalog instead of re-reading every datasource** — the Tableau connector's schema discovery made two metadata calls (VizQL read-metadata + Metadata GraphQL) for **every** published datasource on **every** refresh, so sites with hundreds of datasources paid a long crawl on each interactive "Reload tables". Tableau now supports the same incremental-discovery contract shipped for Power BI in 0.0.485: the datasource listing (cheap, identity-scoped) decides what the caller can see, datasources already in the indexed catalog are rebuilt from their stored definitions — with names, projects, and paths refreshed from the listing so renames and moves propagate — and only **new** datasources pay the per-datasource metadata calls. Vanished datasources drop out as before, previously-unreadable ones are retried live, and creation-time, scheduled, and background reindexing keep full introspection so field-level drift in known datasources is still detected.

## Version 0.0.485 (July 24, 2026)
- **Power BI "Reload tables" and OBO sign-in drop from minutes to seconds on large tenants** — on a delegated (Entra/OBO) Power BI connection, every Reload crawled the whole tenant **twice** (once to refresh the shared catalog, then the identical crawl again for the caller's per-user overlay), and each crawl re-introspected **every** semantic model with a per-dataset `COLUMNSTATISTICS()` query — a path rate-limited to ~120 executeQueries/user/min, so a 350-model tenant paid several minutes per click, twice over. The overlay sync now reuses the catalog the shared refresh just fetched with the same user's token (identity-matched, never borrowed across users), and discovery is **incremental**: the identity-scoped dataset listing (~3s even at 500 models) decides what the caller can see, known datasets are rebuilt from the indexed catalog, and only *new* datasets pay the introspection cost — with dataset renames propagated from the listing, vanished datasets dropped, and previously-unreadable models retried live. Creation-time, scheduled, and background reindexing keep full introspection so column-level drift in known models is still detected. Measured live against a real Entra tenant with 500 programmatically created semantic models: one Reload click went from **8m50s (1,010 executeQueries) → 4.9s (4 executeQueries)**; adding a single new model costs 6.3s with exactly that model introspected. The same reuse path speeds up the post-sign-in overlay sync, and the plumbing (`prior_tables`) is generic so other catalog-crawling connectors (e.g. Tableau) can opt in.
- **Power BI schemas no longer leak the internal `RowNumber-<GUID>` column** — `COLUMNSTATISTICS()` returns the hidden Vertipaq row-number column for every table; it was indexed as a real column, rendered into the agent's schema context, and referenced in generated DAX, which the engine rejects ("cannot be found or may not be used in this expression" — seen in production against the built-in Usage Metrics Report model). The column is now filtered at discovery time (both the COLUMNSTATISTICS fallback and the admin-scan parser), and the DAX guide warns the agent never to reference `RowNumber-*` columns (covering schemas indexed before this fix) and to wrap bare column references in an aggregation inside `SUMMARIZECOLUMNS`/`ADDCOLUMNS`/`ROW` expression slots — the two exact failures observed.

## Version 0.0.484 (July 24, 2026)
- **Agent step and code-retry limits are now org settings** — the agent's planner loop cap was hardcoded at 100 steps, and the "Limit code retries" setting shown in AI Settings was a read-only label the real agent path ignored (the v2 `create_data`/`inspect_data` tools pinned 2 codegen attempts in code). Both are now genuinely configurable on the AI Settings page: **Max agent steps** (default 100, clamped 1–500) bounds how many planner decisions/tool calls one request may take in both regular and training mode, and **Limit code retries** (default 2, clamped 1–10) is editable and actually drives every codegen path — the streaming executor resolves it whenever a request doesn't pin an explicit attempt count, with deliberate pins (like `write_csv`'s single attempt) still winning. Alongside this, settings sync got an overdue fix: each org snapshots the full settings catalog at creation, and only brand-new keys were ever synced afterward, so renames, description fixes, and editable/lab flips in code never reached existing orgs, and deleted settings kept rendering forever. The sync now refreshes code-owned metadata on existing entries (org-chosen values and states stay untouched) and prunes settings whose backing field was removed — retiring the dead "Limit analysis steps" leftover from agent v1 everywhere.

## Version 0.0.483 (July 24, 2026)
- **SharePoint, OneDrive and Google Drive can now read Word, PowerPoint and PDF files** — `read_file` on the Microsoft Graph and Google Drive connectors returned raw bytes for pdf/docx/pptx, so the agent saw only "binary, N bytes" and had to tell the user to convert the document by hand, while Files & Directories and S3 already extracted text from the same formats. Rich-document extraction is now a single shared layer used by every file connector: the in-memory bytes adapter moved out of the S3 client into the common `_document_text` module, and both drive clients run pdf/docx/pptx downloads through it with the same contract as the other sources — extracted plain text, with a raw-bytes fallback for scanned/image-based files so the read-as-images vision path still applies. Both drive clients also gained `read_raw_bytes`, so `attach_file` persists the original file rather than a reparsed copy and the PDF page-image fallback works on those sources too (the Graph variant enforces the connection's include-glob scope on raw reads; Google-native Docs/Slides export to PDF since they have no binary original). Verified live against a real SharePoint site: Hebrew Word documents and PDFs that previously dead-ended as "binary" now read as full text.

## Version 0.0.482 (July 22, 2026)
- **Many-file agents no longer flood the context window** — the `<files>` section used to inline every attached file's full preview (sample rows, PDF text) into the planner prompt on every reasoning step, and the code-generation prompt carried the same previews twice; an agent whose file library holds dozens of files made every new chat pay ~7k tokens per wide spreadsheet with no cap and no trimming. Files now render at two tiers: files the user @-mentioned or attached with the current message keep their **full preview**, while files snapshotted from an agent's library render as a **one-line index** (type, row/column counts, sheet names, column headers) that the agent expands on demand with `read_file` / `inspect_data` — access is unchanged, only the eager prompt cost is gone. Remaining user uploads stay rich newest-first within a shared token budget (small chats with up to 3 files are untouched), the coder's `<excel_files>` block is now a stable index→file mapping instead of a second full copy, the Context Browser finally shows a `files` line item in the section-size breakdown, and the context trimmer can cut the files section as a backstop before it would ever touch conversation history or schemas. In a live test, a chat with six wide CSVs dropped from ~41k to ~1.6k tokens of file context with the model still answering file questions correctly from the index.

## Version 0.0.481 (July 22, 2026)
- **SAP BusinessObjects and SAP BW connectors (on-prem BI)** — two new data sources bring the on-prem SAP semantic layer into agents. **SAP BusinessObjects** connects over the `/biprws` RESTful Web Service SDK: it auto-discovers universes and their dimensions and measures, runs universe queries, and authenticates each end user by username/password (secEnterprise / LDAP / Active Directory / SAP) or by **trusted authentication** — a shared secret that logs a named user on **without their password**, the SSO-agnostic way to keep universe row/object security per user. **SAP BW / BW4HANA** connects over the XMLA web service (`/sap/bw/xml/soap/xmla`) and reuses the existing XMLA engine: it discovers InfoProviders and BEx queries as cubes (characteristics and key figures) and executes MDX — no proprietary RFC SDK and no OData "one structure" limit — with per-user Basic auth so BW analysis authorizations apply. Both index and query like any other source and reuse the platform's per-user credential storage; both show under **BI & analytics** with the SAP icon. Complements the existing SAP HANA (SQL) and SAP Datasphere (OData) connectors.

## Version 0.0.480 (July 21, 2026)
- **Forward per-user identity to MCP servers (#750)** — MCP connections can now map each signed-in user's identity and membership attributes into every tool call, both as outbound **HTTP headers** and as a **metadata object** merged into the tool arguments (`custom_metadata` by default), configured per-field in the connection's Advanced panel. Fields marked **locked** are injected server-side, always win over model-supplied values, and are stripped from the model-facing tool schema — so sensitive identity (e.g. `user_email`) can never be invented or overridden by the model; fields marked **ai** surface as defaults the model may fill. Also fixes a routing bug where an external MCP tool whose name collided with a BOW built-in (`create_report`, `get_context`, …) was silently intercepted and run in-process: a configured MCP/custom-API connection is now always called over its own wire, with genuine loopback self-calls detected and handled without deadlocking. MCP tool failures now render amber instead of red, and call durations round to whole seconds.

## Version 0.0.479 (July 21, 2026)
- **Word documents with tables no longer extract as raw XML** — the DOCX text scraper's regex matched `<w:tbl>`/`<w:tr>`/`<w:tc>` as text openers, so any docx containing a table (statements, invoices, most business docs) came back with WordprocessingML markup interleaved into its text everywhere extraction is used: `read_file`, keyword indexing, and content search. The tag match is now anchored, works with any XML namespace prefix (non-Microsoft generators emit e.g. `<ns0:t>`), and single-file **flat OPC / "Word 2003 XML"** documents saved with a `.docx` name — previously an unreadable dead end because they aren't zip archives — now extract their text too.

## Version 0.0.478 (July 21, 2026)
- **Garbled PDFs are now read as images instead of glyph soup** — PDFs with a broken/missing font-to-Unicode map (common in bank statements and other legacy-system exports) render perfectly on screen but extract as unreadable symbol salad, and `read_file` was returning that garbage as a successful text read. A new shape check (`doc_text_looks_garbled`) catches these extractions — letter-sparse, word-free text that no real document produces — and automatically re-reads the pages as images for a vision model, the same fallback scanned PDFs already use; prose in any script and numeric tables pass through untouched. The agent also gets an explicit `as_images` option on `read_file` so it can force an image read whenever text comes back mojibake'd (with the tool description now telling it to do exactly that instead of trusting the soup), and on non-vision models the garbled text is kept but flagged with a warning rather than presented as faithful. Garbled extractions no longer poison the keyword index or content search on Files & Directories and S3 sources — such files are indexed by name only — and the read cache is versioned so stale pre-fix text entries can't be served back.

## Version 0.0.477 (July 21, 2026)
- **Salesforce JWT Bearer OAuth + full object discovery (#751)** — the Salesforce connector authenticates a Connected App via the OAuth 2.0 JWT Bearer flow (consumer key + certificate private key + username, no stored password or interactive login), and indexes every queryable standard and custom (`__c`) object instead of a fixed five. Sandbox and My-Domain logins now route correctly (`sandbox` → `test.salesforce.com`), reference fields become foreign keys in the schema, and SOQL results are capped at 10,000 rows.

## Version 0.0.476 (July 20, 2026)
- **Sync job info from Microsoft Entra ID into user context** — a new **Entra ID Profile Sync** section on Settings → Identity Providers lets an admin pull each signed-in user's Microsoft Graph `/me` profile (job title, department, company, office, and more) into their per-org context on login. The admin picks exactly which attributes are included via checkboxes that show **live sample values from their own profile**, and can add or remove attributes freely. Synced attributes are rendered to the agent inside the existing `<user_profile>` context block (treated as context, not instructions) and shown read-only under **Directory profile** in Account Settings. It's per-org and opt-in (stored in org settings, no bow-config change), and uses only the default-granted delegated **`User.Read`** scope — no admin consent required; the one lifecycle field that needs elevated access (`employeeLeaveDateTime`) is excluded from the allowlist. The SCIM and LDAP sections on the same page are now collapsible (collapsed by default).

## Version 0.0.475 (July 20, 2026)
- **SAP Datasphere connector (semantic layer)** — a new **SAP Datasphere** data source queries the Datasphere semantic layer over the OData Consumption API. It auto-discovers every consumption-exposed analytic model the caller can access via the catalog API, reads each model's `$metadata` to split columns into measures and dimensions, and runs server-side-aggregated analytical queries (measures aggregate over the dimensions the agent selects — no SQL, DAX, or MDX). Auth is dual-mode: a **Technical User** OAuth client (client credentials) drives discovery, indexing, and shared queries, while an optional per-user **Interactive** sign-in (authorization code) lets each user query as themselves so Datasphere's Data Access Controls (row-level security) apply — a DAC-protected model returns no rows to the technical user but full rows to an authorized user's own token. This is distinct from, and complementary to, the existing **SAP HANA** connector, which reaches Datasphere's raw SQL/Open-SQL views (flat tables) over the HANA SQL port rather than the governed analytic models.

## Version 0.0.474 (July 20, 2026)
- **PII is now masked in the live chat, not only after a refresh** — when PII protection is on, the message you just typed was rendered optimistically with its raw text and only flipped to `[REDACTED_…]` once the page was reloaded (the streaming path bypasses the display serializers that mask persisted rows). The completion stream's first event (`completion.started`) now carries the display-redacted prompt, and the report view patches the optimistic bubble in place the instant it arrives — so the masked value shows live, mid-stream, with no reload and no change to the send/stream flow. Enterprise-gated like the rest of PII protection; a no-op when the feature is off.

## Version 0.0.473 (July 20, 2026)
- **Image generation (OpenAI `gpt-image-1`)** — the agent can now generate images from a prompt via a new `generate_image` tool, backed by the OpenAI Images API. The result is stored as a file and can be embedded in dashboards. Image-generation is a new model capability (`supports_image_generation`) with `gpt-image-1` added to the preset catalog; admins can also mark any model as an image model via a new **Image gen** toggle in Settings → LLM (persisted across catalog re-syncs). Image models are excluded from the chat/agent model pickers and can never be set as the org's default or small-default model.
- **Embed images and PDFs in artifacts** — `create_artifact` / `edit_artifact` accept file ids (generated images, or uploaded images/PDFs) and render them on the dashboard canvas via a new `<BowFile>` component: images show inline, PDFs render inline in an in-sandbox pdf.js viewer (falling back to an "Open PDF" card where the viewer can't load), and annotations can be overlaid on either.
- **Generated images appear inline in the conversation** — the `generate_image` tool renders a spinner while running and the finished image inline in the chat. The image is associated with the report (so the agent can reference it on later turns via `<files>`, read it with `read_file`, and embed it with `create_artifact`/`edit_artifact`), but tagged to the completion so it stays out of the user's composer attachment tray. A context digest keeps its `file_id` visible in conversation history so "now put that image in a dashboard" works across turns.
- **Signed, revocable file serving for embeds** — embedded files are served via short-lived, file-scoped capability tokens (`/files/{id}/embed?token=…`) minted fresh at render time, instead of inlining bytes or exposing the session endpoint. This also makes embedded images/PDFs render on **published/shared reports** (`/r/{id}`) for non-authenticated viewers, scoped to files actually embedded in that report's artifacts.

## Version 0.0.472 (July 20, 2026)
- **Auto model router is now Enterprise-only** — the org router (Settings → LLM) is gated by a new `model_routing` license feature. On community/unlicensed builds the toggle stays visible but shows a locked **ENTERPRISE** badge and is disabled, enabling it via the API returns 402, and setting per-model routing guidance is rejected. Enforcement is layered: the completion resolver only routes when the license is active (fails closed, so a config left over from an active license can't keep routing), while turning the toggle **off** is always allowed so a lapsed license can't strand an org with routing stuck on. Community behavior is unchanged — the resolved default model always runs.
- **The answer's model badge reflects the model that actually ran** — a routed request starts on the small model, so its completion was stamped (and badged in the report view) with the small model even after the planner escalated and the stronger model did the work. The escalated model is now persisted onto the completion, so the icon, tooltip and provider glyph show the model that produced the answer.

## Version 0.0.471 (July 20, 2026)
- **PII protection for prompts sent to the LLM (Enterprise)** — a new Settings → PII Protection page lets admins redact personal data before it ever reaches a model. Prebuilt detectors (email, credit card, US SSN, phone, IPv4, IBAN, AWS key) ship out of the box, each holding multiple regex patterns under one switch; admins can add custom rules, edit replacement tokens, and set each rule to **Replace** (swap with a token) or **Block** (refuse the request). Redaction runs at the single LLM chokepoint, so it covers the whole assembled prompt — the user's message, instructions, schema samples, data previews and uploaded file text — across every agent. A live "test your rules" box previews redaction on sample text. Enterprise-gated: the feature is hidden and inert on community builds.
- **PII masked in the rendered UI, not just the model** — when protection is on, matched values are also redacted in what the app shows: the chat message/prompt and the table/widget cells render `[REDACTED_…]`, while the **stored** data stays real so analysis, step reuse and exports keep working on the true values. Masking happens only at the serialization boundary, so every surface (chat, inline previews, full tables, queries, report summary) is covered.
- **Fix Postgres CI: per-user connection credentials no longer reject timezone-aware timestamps** — `user_connection_credentials.last_used_at` / `expires_at` are naive columns; a timezone-aware datetime was accepted by SQLite but rejected by asyncpg on Postgres ("can't subtract offset-naive and offset-aware datetimes"), failing the Power BI overlay repro tests. The model now normalizes any aware datetime to naive UTC, so every caller is safe regardless of Postgres or SQLite.

## Version 0.0.470 (July 19, 2026)
- **Report diagrams no longer fail to render over unquoted labels** — a `mermaid` flowchart whose node label contained punctuation (e.g. `E[revenue SUM(Invoice.Total)]`) aborted the whole parse and showed the "DIAGRAM FAILED TO RENDER" source box. Doc diagrams now auto-repair on a render failure: unquoted flowchart node labels are quoted and the diagram is retried once before falling back to source, so existing reports render without re-generation. The planner is also instructed to quote such labels going forward. Edge labels and non-flowchart diagrams are left untouched, and the repair is display-only (the stored source is unchanged).
- **Instructions render Mermaid diagrams** — a ```mermaid block written in an instruction previously showed as a raw code block. It now renders as a diagram in the instruction view (everywhere `InstructionText` displays markdown — knowledge explorer, report side panels, agent flyouts), reusing the same renderer as reports so the unquoted-label auto-repair applies there too. Other fenced code (```sql, ```python, …) still shows as code.

## Version 0.0.469 (July 18, 2026)
- **Saving an LLM provider no longer 500s** — adding or updating a provider in Settings → LLM failed with a server error whenever the organization already had more than one model flagged as the default (or small default): the existence check used a query that raised on multiple rows. It now tolerates duplicates, and the same guard was applied to the default-model lookup on the completion path.
- **Context-window inputs accept real token counts** — the per-model context-window field snapped to 1,000-token steps, so the catalog's own defaults (1,000,000, 200,000, 1,047,576, …) were flagged "not a valid value." The field now accepts any whole number.

## Version 0.0.468 (July 18, 2026)
- **OneDrive, SharePoint & Outlook Mail connectors fixed end to end (#710)** — "Test credentials" for the Microsoft Graph file connectors no longer fails with a spurious "No access_token…" (the pre-save test was dropping the credentials for these clients); Outlook Mail's "Sign in with Microsoft" works (its per-user OAuth was unsupported and missing the `Mail.Read` scope); and a file tool addressed by a source's **name** instead of its internal id now resolves to that connection instead of the agent reporting the source as "disconnected" — a wrong identifier reads as an invalid selection, and reconnecting is only suggested after an actual token check.
- **Mail-native agent tools for Outlook (#710)** — a mailbox now exposes `list_emails` / `read_email` / `search_email` instead of the file tools, so the planner stops treating a mailbox as "files" and reliably opens a message after searching. Drive/SharePoint agents keep the file tools; a mixed agent gets both, each scoped to its own connection.
- **Provider icons and tidier tool rows (#710)** — file, email and MCP tool-call rows in the conversation now show the source's brand icon (OneDrive, SharePoint, Gmail, Notion, …) via a shared resolver, and the "Parameters" block moved inside each file tool row's collapsible section, so a collapsed row is just its header line and expanding reveals the results and parameters together.

## Version 0.0.467 (July 18, 2026)
- **Session events in the conversation** — out-of-band actions taken on a report now leave a trace the agent can see and (for some) a subtle gray strip in the timeline. Thumbs up/down, uploading or removing a file, switching the model, changing the agent's data-source scope, and sharing the conversation or an artifact are recorded as lightweight events, interleaved chronologically. The agent reads them on its next turn — so it stops rebuilding a stale picture of the world (e.g. re-suggesting a rejected instruction, or not knowing why the last answer was thumbed down). Events never start an agent run; they're a passive ledger. Feedback and instruction rejections survive context compaction (aggregated into the rolling summary) while transient events fall away, and a burst of events can't push real conversation turns out of the agent's window.

## Version 0.0.466 (July 18, 2026)
- **Auto model router** — a new org setting (Settings → LLM, off by default) that routes each request to the cheapest capable model. When a user picks no model, the run starts on the small model and the agent escalates to a stronger one only when the task needs it, via a `route_model` tool whose choices are the models you give routing guidance to; the escalation propagates to code generation too. Explicit per-message picks and report-pinned models always bypass routing. In a 10-question analytics benchmark on the demo dataset (65 model calls, small=GPT-4o mini vs default=GPT-4o), the router handled every question on the small model at held quality (LLM-judge 4/5 across the board) for a measured **~95% lower LLM cost** ($0.09 vs $2.04); real-world savings scale with your traffic mix and how often escalation is actually needed.
- **Realized routing savings on the cost console** — completions made under the router are credited against the model that would otherwise have run, so the LLM Usage Cost card and `/monitoring/cost` show a "Saved by auto-routing" KPI (dollars saved, share of calls routed) over any date range.
- **Edit per-model pricing** — admins can set a model's input/output price per million tokens inline in Settings → LLM (Cost column). Corrects preset rates or prices a self-hosted model, and feeds both the cost console and the router savings math.

## Version 0.0.465 (July 18, 2026)
- **Per-user agent memory (#703)** — the agent can now remember durable facts about you across sessions (preferences, writing style, analyses you liked) via a new `update_user_memory` tool, injected into each conversation as `<user_memory>` and subordinate to org instructions. It's scoped per user and organization, bounded and always-injected, available in chat/deep only, and viewable/editable in the profile's "Instructions & Memory" tab.

## Version 0.0.464 (July 17, 2026)
- **Rolling context compaction for Agent v2 (#689)** — long conversations no longer hit the context ceiling: the agent compacts older turns into a rolling summary automatically when the window fills (and on demand), keeps answering past the watermark, and the report chat shows a subtle "compacted" divider where the fold happened. Compaction is visible live via a `context.compacted` SSE and the context-usage estimate refreshes immediately.
- **Queue and steer prompts during a run (#690)** — typing while the agent is working no longer means waiting: **Queue** holds the prompt (shown as removable chips under the thinking indicator) and runs it when the current completion finishes, while **Steer** injects it into the running completion at the next observation point — hard-interrupting in-flight planning — with a visible acknowledgment on the message once the agent picks it up. Queued prompts stay out of the model's conversation window until they actually run.
- **Multi-pick clarifying questions (#693)** — the clarify tool supports select-all-that-apply: the agent can ask one question with multiple selectable options, the answer card renders checkboxes with a single confirm, and the selections rehydrate correctly on page refresh.
- **Conversation cost and tokens in the trace view (#694)** — TraceModal's header now shows the conversation's total LLM tokens and cost, and each turn's summary strip shows per-turn planner tokens — with full token and cost breakdowns sourced from usage events when licensed.
- **Fix empty review for NEW instructions pending approval (#695)** — reviewing a newly suggested instruction no longer opens an empty diff: the review payload for instructions that never had a published version now carries the proposed content instead of nothing.
- **Anti-overfit guard for learned instructions (#696)** — `create_instruction`/`edit_instruction` pass through a generality gate that rejects one-off, prompt-parroting rules before they pollute the instruction base, backed by an objective bait/control overfitting benchmark with a deterministic DB-based scorer (provider errors count as failed trials, not behavioral outcomes).
- **Smarter instruction loading with an on-demand catalog (#697)** — intelligent instructions are matched by coverage-based scoring (light stemming, title/label/table-name boosts) instead of brittle exact-word overlap, zero-score instructions fill remaining capacity instead of silently vanishing, and over-capacity ones become a compact catalog the planner can pull from via a new `read_instruction` tool (scoped to the report's data sources and the user's table access); `search_instructions` gains a compact chat mode.
- **Collapsible table-search results in chat** — the "Searched …" table results in the conversation now collapse to a single line by default, with each found table shown in the header with its data source icon (deduped, "+N more" past six); clicking the line expands the detailed per-table list as before.

## Version 0.0.463 (July 17, 2026)
- **Guided agent creation in training mode** — asking for an agent without saying what it should cover now starts a short, friendly interview: the assistant inspects the connection, then asks with clickable choices (schema or name-prefix groups with table counts, tool verb groups for MCP connections, plus "Everything") before creating anything. `create_agent` enforces it: on a large catalog with no selection it returns a `needs_selection` menu instead of silently creating a near-empty agent; an explicit `use_defaults` input covers the "everything" choice.

## Version 0.0.462 (July 17, 2026)
- **Per-model context window override (#680)** — admins can set a model's real context-window size in Settings → LLM and it now survives catalog re-syncs. Deployments that serve a model with a smaller window (e.g. AWS Bedrock capped at 100k) no longer fail mid-analysis with "context length exceeded", and the context-usage meter reflects the true limit. Clearing the override restores the catalog default.
- **Eval runs finalize server-side (#681, #682)** — a background eval run now evaluates its assertions and leaves `in_progress` on its own, per case, instead of waiting for someone to open the run page to drive the evaluation; the aggregate is idempotent and records the authoritative pass/fail/error status even under concurrent finalizers.
- **Eval agent loop (#682)** — the chat-driven cycle create → run (background) → wake-up → read → edit → rerun → compare now closes end to end without blocking the agent: `run_eval` is background-by-default, a run-finished wake-up posts results back into the conversation, and new `get_eval_run` / `get_eval_runs` / `stop_eval_run` / `edit_eval` / `cancel_wait` / `search_evals` tools plus a run-comparison view (fixed/regressed flips) support the loop. Includes an org concurrency cap and identical-run dedupe.
- **Thinking indicator above the prompt box (#684)** — while a completion is submitting or in progress, the prompt box shows a spinner, a shimmering "Thinking" label, and a live elapsed-time counter that also resumes after a mid-run page refresh and fades out when the run finishes or is stopped.
- **Cleaner shared conversations on mobile (#685)** — user and assistant avatars are hidden below the md breakpoint on the shared `/c/[token]` page, dropping the content indent to reclaim horizontal space and matching the report chat page.
- **Training mode builds agents** — three training-only tools let one prompt go from connection to ready agent: `list_connections` shows the connections you hold create-agent access on, `get_connection` browses a connection's tables-by-schema, MCP tools, or file scope (glob filter + pagination) before any agent exists, and `create_agent` creates the agent on existing connections with inline `schemas`/`tables`/`tools` glob selection, attaches it to the training session, and reports any unmatched selector. No credentials pass through the model — connections stay admin-created.
- **Agent card in the training chat** — a created agent renders as a card with status, description, and Tables/Tools/Files tabs (active/enabled counts live from the agent), plus an Open-agent link for refining the selection on the agent page.

## Version 0.0.461 (July 16, 2026)
- **DOS-Hebrew and any-encoding filenames now work end to end** — the legacy filename recovery gains cp862 (DOS-Hebrew) and ISO-8859-8, picks the best-quality decode instead of the first that succeeds (so Western `café.pdf` shares can't be misread as Hebrew), and adds an encoding-agnostic fallback that resolves a listed file by display-name match even when the encoding is unknown — a listed file can always be read/grepped, worst case with imperfect glyphs. Unrecoverable names log their raw bytes so the right charset can be identified from server logs without host access.
- **Repeating an identical tool call no longer ends the run** — the first repeat now injects a corrective note and lets the agent continue with the result it already has; only a further identical repeat stops the turn (previously the second call ended the run immediately, cutting off recoverable plans mid-flight).

## Version 0.0.460 (July 15, 2026)
- **File listings reach the agent, not just the UI** — list_files and search_files results (names, paths, sizes, ids) are now visible to the model itself, ending the blind re-list loop where the agent called the same listing repeatedly and the run ended with a false "Task completed successfully" message; that circuit-breaker message now tells the model to use the result it already has instead of claiming success.
- **Hebrew/legacy filenames recover instead of becoming `?????`** — directories with names stored in a legacy codepage (cp1255/cp1252 — Windows shares, zips extracted without a codepage) now show their real names in listings and answers, and reading/grepping those files round-trips to the on-disk bytes. Previously every non-ASCII character degraded to `?` (and before 0.0.458, permanently crashed the report).

## Version 0.0.459 (July 15, 2026)
- **SAP HANA / SAP Datasphere connections** — connect to SAP HANA, HANA Cloud, or an SAP Datasphere space (Open SQL schema) with a database user and query it in plain SQL via SAP's official `hdbcli` driver. Schema discovery covers tables **and views** (Datasphere exposes data as "Expose for Consumption" views) with comments and primary keys, system schemas are filtered out by default, and optional schema scoping accepts a comma-separated list — for Datasphere, the space schema. TLS on port 443 is the default (HANA Cloud/Datasphere); on-premise systems can set a custom port and disable encryption. Includes a reproducible HANA Express environment under `tools/hana/` for local verification.
- **read_file and grep_files work on conversation attachments** — uploaded files (JSON, text, logs, PDFs, images) are now readable by the same read_file/grep_files tools that serve file connections: leave connection_id empty and pass the file's id from the conversation. Windowed reads, PDF `page_range`, and line-level grep all work over attachments, and the tools appear in the agent's catalog whenever the conversation has files — no file connector required.
- **The agent can look at images — including ones from earlier turns** — read_file on an attached image shows it to a vision-capable model, so "what's in the screenshot I sent earlier?" now works (previously only images attached to the current message were visible, once). Scanned/image-only PDF pages render to vision per requested `page_range` instead of always the first 8 pages.
- **Attachments are decidable before reading** — the agent's file index now includes a content taste for every type: a 500-char head for JSON/text/logs, dimensions for images, and "N of M pages previewed — use page_range" for long PDFs (previously these rendered as "unsupported"). Conversation history records which files arrived with which message and what was read or viewed (`pages 2-2 of 38`, "viewed by vision"), so later turns can resolve "that file from earlier" by id.

## Version 0.0.458 (July 14, 2026)
- **Fix agents re-reading files in a loop** — read_file results (whole-file text/JSON/CSV head, windowed reads, and PDF page reads) now deliver a bounded content excerpt to the model instead of a bare summary line, with an honest trailer naming the session file and how to page the rest; superseded reads compact to a length marker so long file sessions don't bloat context. Verified live: the agent pages forward with offset/length instead of re-issuing identical reads.
- **PDF page-range reads** — read_file gains `page_range` (e.g. '2' or '10-15') for PDFs on Files & Directories and S3 connections: extracts only the requested pages and reports `pages_total`, so large documents are pageable like large text files instead of all-or-nothing.
- **Fix permanent 500 on reports after reading certain PDFs** — PDFs with broken ToUnicode CMaps make pypdf emit lone UTF-16 surrogates, which persisted with the completion and crashed every later load of the report (`UnicodeEncodeError: surrogates not allowed`). Extracted document text is now sanitized at the source, tool payloads are sanitized before persistence, and previously poisoned rows are scrubbed at read time so affected reports load again.
- **SharePoint/OneDrive search results show clean paths** — file paths in search_files results are now root-relative (`Contracts/acme.pdf`) instead of the raw Graph parentReference (`/drives/b!…/root:/…`), matching listings; file rows in the report view also show the path inline, and read_file headers show the file name instead of a truncated opaque id.

## Version 0.0.457 (July 14, 2026)
- **Bedrock API key authentication (#657)** — the AWS Bedrock provider gains an API Key auth mode alongside IAM and Access Keys: paste a Bedrock API key (the credential the AWS console now generates by default) and connect — no IAM roles or access-key pairs required. The key is injected as a per-provider Bearer token (never a process-global env var, so multiple orgs' keys stay isolated), and the UI notes that short-term keys expire within 12 hours.

## Version 0.0.456 (July 13, 2026)
- **Line-level grep over file sources (#649)** — a new `grep_files` agent tool runs deterministic regex over raw file bytes on Files & Directories and Amazon S3 connections, returning matching lines with line numbers and before/after context plus a total match count, per-file/total match caps, skipped-file reasons (binary, too large, off-scope), and a resumable cursor — so the agent extracts error lines from large log corpora at the source instead of paging whole files through context. Any text file greps regardless of extension (`.log`, `.ndjson`, extensionless); `include_globs` scoping is enforced and off-scope reads are audited.
- **Tool parameters visible on expand (#649)** — `list_files`, `search_files`, `read_file`, and `grep_files` calls in the report view show the exact arguments the agent passed (pattern, scope, paging cursor) behind a collapsed "Parameters" toggle, and windowed `read_file` calls show a byte-range progress badge.
- **Fix truncated `read_file` results being served from cache (#649)** — a large file's first read cached its clipped render and every later read (even with a higher `max_chars`) got the same fraction of the file back, including the session file handed to downstream analysis; truncated renders are no longer cached and stale clipped entries are read live.

## Version 0.0.455 (July 13, 2026)
- **Fix Slack/Teams channel settings crashing when connected** — a bare `@` in the "Usage notes" locale strings broke vue-i18n message parsing, blanking the panel in every language; the `@` is now escaped so connected Slack/Teams panels render again.

## Version 0.0.454 (July 13, 2026)
- **Configurable Teams/WhatsApp session staleness (#646)** — how long Teams 1:1 and WhatsApp chats keep continuing in the same conversation report is set per org in hours from Settings → Channels (`teams_session_max_age_hours`, default 120; `whatsapp_session_max_age_hours`, default 24; range 1–720).

## Version 0.0.453 (July 13, 2026)
- **Infor OLAP XMLA connections** — connect to Infor d/EPM through the OLAP Service Manager or ION API Gateway, with database-worker routing, application credentials, and actionable XMLA faults.

## Version 0.0.452 (July 12, 2026)
- **Files knowledge category with enforced glob scope (#630)** — file connectors (`network_dir`, Amazon S3) become their own Files category instead of masquerading as tables: the agent reads only files matching the connection's `include_globs`, off-scope reads are denied and audited (a `file.access_denied` entry in Settings → Audit Logs), large files page cursor-by-cursor via windowed reads, and a new `index_mode` tier (`none` / `metadata` / `content`) selects live listing, a cached file list, or a keyword index.
- **Agent notes (#631)** — the agent keeps a per-report markdown scratchpad it writes and reads while answering — plans as `- [ ]` checklists, findings, and progress — surfaced read-only in the report and injected back into the planner each iteration; gated by the `enable_agent_notes` org setting.
- **Per-model vision toggle (#632)** — admins can manually turn a model's image (vision) support on or off, and the choice persists even for preset models whose flags otherwise re-sync from the catalog; the toggle controls what the app sends (not the model's real capability), gated on `manage_llm` with a `llm_model.vision_toggled` audit entry.
- **Per-user MCP tool policies with in-run approval (#633)** — every MCP / custom-API tool now carries an `allow` / `ask` / `deny` / `auto` policy resolved per user (personal preference → agent overlay → connection default, with admin `deny` absolute). `ask` pauses the report run with an approval card (Allow once / Always allow / Deny / Always deny — "always" is remembered for future runs), `deny` hides the tool from the agent entirely, and `auto` lets the org's small default model review each call and approve or decline it with a visible reason. Enabling/disabling tools and setting default policies stays admin-only; members see the tools read-only and control only their own preference. Also hardens tool re-discovery: an empty provider response no longer wipes existing tools (or the overlays and preferences attached to them).

## Version 0.0.451 (July 12, 2026)
- **Doc "Save as PDF" exports the full document** — the print stylesheet isolated the document with `position: fixed`, which clips output to a single viewport box and cut the PDF off after a couple of pages; it now uses `position: absolute` with a content-driven height so tall docs (and their charts) paginate across the whole export in both the viewer and the editor.
- **Tighter default doc typography** — document body text is now 13px with a tighter 1.65 line-height (down from 15px / 1.75), and headings are scaled down a notch to match (h1 28→24px, h2 20→18px, h3 17→16px, h4 15→14px), for a compact, document-scale feel in both the viewer and editor.

## Version 0.0.450 (July 12, 2026)
- **Jaeger connector (#624)** — query distributed traces over the Jaeger Query HTTP API; each backend exposes `services`, `operations`, `spans`, and `dependencies` tables, and span search filters by service, operation, tags, latency, and errors.

## Version 0.0.449 (July 12, 2026)
- **`load_step` reuse is now opt-in (#620)** — the coder/planner feature that reuses a prior step's results via `load_step` is gated behind a new org setting `enable_load_step` (default **off**). Only steps built within a recent window (a fixed 300s) are advertised as reusable; re-running saved code that references older steps is unaffected. `load_entity` (published catalog entities) is independent and unchanged.
- **`new`/`חדש` starts a fresh report on Teams and WhatsApp (#619)** — sending a message that is exactly `new` or `חדש` on Teams 1:1 or WhatsApp forces a brand-new conversation report instead of reusing the recent one, so users can explicitly start over mid-conversation.
- **Power BI connector: workspace scoping and reliable connection test (#617)** — a new optional `workspaces` filter scopes discovery/indexing to named workspaces; the connection test now probes multiple datasets and classifies failures by layer (an engine-level error on an empty model passes with a warning), and listing/query calls gain Retry-After-aware backoff on 429/5xx.
- **Dependency security fixes (#618)** — resolved Snyk-reported Critical/High/Medium vulnerabilities in frontend (esbuild, tar, dompurify, markdown-it, and other transitives) and backend (pillow, pypdf, httplib2, pydantic-settings, setuptools) dependencies; zero Critical/High findings remain.

## Version 0.0.448 (July 11, 2026)
- **Document creation (#613)** — the analyst can now write findings as markdown documents, a new artifact type alongside dashboards and slides. Docs carry live charts, mermaid diagrams, tables, and per-claim citations (built for root-cause analyses, deep-dive reports, and memos), render in the report panel and on shared links, export to Markdown/PDF, and are editable in place by the report owner — with full RTL (Hebrew/Arabic) support.

## Version 0.0.447 (July 11, 2026)
- **Reliable completion streaming (#612)** — SSE now survives page refreshes, network drops, and backgrounded mobile tabs: the client reconnects and resumes live (running tool cards and the stop button included) instead of degrading to polling or showing a false error.

## Version 0.0.446 (July 11, 2026)
- **OpenAI model presets** — add GPT-5.6 Sol, Terra, and Luna; keep GPT-5.5 available, make Terra the default model, and retire older GPT-5.4/5.2 presets.

## Version 0.0.445 (July 11, 2026)
- **MCP connectors** — cleaner connect experience: pre-filled provider auth, tool previews, and one-click public agents.
- **Custom agent icons** — pin an emoji or connection icon per agent.

## Version 0.0.444 (July 11, 2026)
- **Elasticsearch connector** — query logs and metrics across indices, patterns, and data streams via the DSL (plus SQL/ES|QL); the index mapping is the schema, and rolling daily indices collapse into a single `<name>-*` pattern table.
- **Splunk connector (enterprise)** — investigate events across indexes and sourcetypes with SPL; the `index::sourcetype` catalog is enumerated cheaply and fields are sampled for the highest-volume sourcetypes, with the rest discovered on demand.
- **Thin-table field discovery** — `describe_tables` now samples a schema-on-read table's fields on inspection (so the agent stops treating "0 columns" as empty) and matches pattern/namespaced names (`security` → `security-*`, `web` → `web::access_combined`).

## Version 0.0.443 (July 10, 2026)
- **Prometheus connector (#595)** — query metrics with PromQL over the Prometheus HTTP API; each metric becomes a table.
- **Concurrent multi-tool execution (#598)** — one planner decision can run its tool calls in parallel (e.g. `create_data` across several sources), controlled by the `ai_tool_concurrency` org setting (defaults to 4; set to 1 for serial).
- **Per-connection request rate limit (#592)** — enterprise admins can cap requests per minute/hour/day on a connection, enforced as a hard block with audit logging.
- **Model-authored tool-call titles (#593)** — connection/external tool calls show a short human-readable label (e.g. "Searching Notion for churned customers") that streams live.
- **WhatsApp outbound images (#590)** — charts and image files are now sent to WhatsApp as native images with captions.
- **RTL email auto-detection (#597)** — free-form emails with Hebrew/Arabic content are automatically rendered right-to-left.
- **LLM selector shows the model's provider icon (#596)** — the prompt-box model button reflects the selected model's provider instead of a generic icon.
- **Zabbix connector (enterprise) (#591)** — query hosts, metrics, triggers, active problems, events, and metric history via the JSON-RPC API.
- **Fix iOS focus-zoom on the report prompt box (#600)** — the mobile prompt field is pinned to 16px so tapping it no longer zooms the viewport.

## Version 0.0.442 (July 9, 2026)
- **Fix SSO login for invited users with mismatched email casing** — invite emails are now matched case-insensitively so members can sign in via Entra/OIDC regardless of the casing the identity provider returns, and the provider's actual error is surfaced on the sign-in page.

## Version 0.0.441 (July 8, 2026)
- **AI-suggestion evidence in the Knowledge Explorer (#573)** — AI-proposed instruction changes now carry a brief evidence line (why the change was suggested), shown in review hover cards and the instruction detail.
- **Fix blank instruction editor in dev (#575)** — dedupe `prosemirror-state` so the tiptap editor mounts instead of rendering an empty body; falls back to a raw-markdown textarea if initialization ever fails.
- **Fix profile Usage tab never updating (#576)** — usage counters now record without a hard cap configured, and the tab refreshes the session on open instead of showing stale zeros.
- **Sandbox-violation feedback loop for codegen (#577)** — `unsafe_python` violations consume a retry instead of ending the run, and the failed code + error are fed back into the next generation attempt so it can self-correct.

## Version 0.0.440 (July 8, 2026)
- **Oracle thick-mode support for legacy servers (#548)** — Oracle connections to servers or accounts that python-oracledb thin mode can't handle (pre-12.1 versions, 10G-only password verifiers producing DPY-3015, Native Network Encryption) failed at connect time. The Docker image now bundles Oracle Instant Client 19c (amd64/arm64) and the backend switches the driver to thick mode at startup whenever the libraries are present — thick is a superset of thin, so existing connections are unaffected; hosts without the libraries (dev, airgapped) keep thin mode. Set `ORACLE_THICK_MODE=0` to force thin mode.
- **Oracle TCPS (TLS) connections (#548)** — the Oracle connector gains a "Use TCPS (TLS)" toggle for listeners that only accept TLS-encrypted SQL*Net (plain-TCP clients get their connection reset), plus a "Verify SSL" option that can be disabled for internal-CA certificates (thin mode only — thick mode's TLS trust requires an Oracle wallet).

## Version 0.0.439 (July 7, 2026)
- **ServiceNow connector (beta) (#563)** — new `servicenow` data source: query ITSM data (incidents, changes, problems, requests, CMDB, users) through the REST Table API with encoded queries. Bulk schema discovery from `sys_db_object`/`sys_dictionary` resolves inherited fields (incident ⊂ task) and turns reference fields into foreign keys; curated default table set with `tables` override and a `discover_all` mode for custom `u_*`/`x_*` tables; human-readable display values by default; actionable error when the instance user lacks metadata read access (a failure ServiceNow reports as HTTP 200 + empty result). Also fixes connection creation ignoring a registry entry's explicit `client_path`.

## Version 0.0.438 (July 7, 2026)
- **Triggers (#562)** — user-owned webhooks that spawn agent sessions, plus report-per-run routing for scheduled tasks, under a new Automations page.
- **QVD indexing progress (#564)** — real per-file indexing progress with stop, file size, and duration.
- **WhatsApp fixes (#565)** — agent replies (text + data) are now delivered back to WhatsApp, and the account-verification page shows WhatsApp branding instead of Slack.

## Version 0.0.437 (July 7, 2026)
- **OpenSearch data source connector (#560)** — indices, aliases and data streams become queryable with the query DSL, aggregations, or SQL.

## Version 0.0.436 (July 6, 2026)
- **Excel (.xlsx) export for CreateData + Hebrew CSV fix (#559)** — the CreateData result download becomes a CSV / Excel dropdown, with `.xlsx` generated server-side via `GET /steps/{id}/export?format=xlsx`. Every CSV export path (server, email attachment, client-side) now emits a UTF-8 BOM so non-ASCII (e.g. Hebrew) headers and values render correctly in Excel instead of ANSI mojibake, and a Unicode widget title no longer crashes the download (RFC 6266 `filename*`).
- **Fix agent-name chips and unreachable suggestion popover in instruction review (#558)** — the instruction editor's agents chip now shows the real agent name instead of its raw UUID even for deactivated or hidden agents (and lets you remove them), and the pending-review Accept/Reject popover is a single JS-positioned floating card anchored under the pointer — fixing it rendering far from the change and vanishing en route in RTL.

## Version 0.0.435 (July 6, 2026)
- **X (Twitter) MCP connector (#553)** — X's first-party MCP server (`https://api.x.com/mcp`) added to the connector catalog as a one-click tile with bearer-token (app-only) auth.
- **`wait` tool for Agent V2 (#554)** — the agent can pause the current turn and auto-resume after a one-shot delay (data refresh still running, rate limit, "try again in 30 minutes"), with a live countdown pill and cancel; not a scheduled task (ephemeral, sub-hour, self-deleting).
- **Scope agent-prompt visibility to membership (#555)** — prompt read visibility now mirrors the /agents list: admins see agent-scoped prompts only for agents they explicitly belong to (owner always sees their own); write/manage authority is unchanged.
- **Fix report rerun for artifact dashboards (#556)** — `POST /reports/{id}/rerun` now re-executes the artifact's query default steps (previously a silent no-op for artifact reports), the refresh reports its true outcome, and the retention purge skips reports shared in any mode so dashboards no longer go blank.


## Version 0.0.434 (July 5, 2026)
- **`network_dir` file connector (#519)** — new data source pointing at a directory (local folder or mounted SMB/NFS share) with `list_files` / `search_files` / `read_file` plus the first *write* capability for file sources (`write_file` agent tool). Path traversal and writes to read-only connections fail closed at a single chokepoint. No migration.
- **Seat cap enforced on all auto-provisioning paths (#540)** — the license `max_users` cap now applies to domain-signup invites, chat auto-provision, LDAP group sync, SCIM provisioning, and OIDC group sync (previously only admin invite / CSV import). New `app/core/seats.py` is the single source of truth; existing members are never blocked — only creation beyond the cap is refused.
- **Reliably responsive `create_artifact` dashboards (#545)** — the page/dashboard code-generation prompt now carries a concrete required responsive-layout section (fluid container, mobile-first grids, wrap/overflow rules), so generated dashboards reflow from the ~360px chat side-panel to full-screen.
- **Structured report schedule builder (#549)** — the report-refresh Schedule modal replaces the fixed dropdown with the structured recurring builder (every N minutes/hours, time of day, weekday chips, day of month), sharing one composable with the schedule-task modal.
- **Honor org row limit on refresh (#550)** — `limit_row_count` now applies to all data re-generation paths (report rerun, query run/preview, entity refresh/preview), not just initial creation; setting the limit to 0 correctly means "no limit" instead of returning 0 rows.


## Version 0.0.433 (July 4, 2026)
- **Claude Fable 5 support** — Claude Fable 5 (`claude-fable-5`) is now a selectable Anthropic preset model.
- **Mobile web UI pass (#534)** — responsive fixes across the main mobile screens. The public artifact top bar is now icon-only on mobile (no more overlapping Back/tabs/Refreshed/Edit/✕), and the artifact/report browser tab (and "Add to Home screen" shortcut) shows the report title instead of the report UUID. Inputs are forced to 16px on small screens to stop iOS focus-zoom, full-height shells use `h-dvh`, and a mobile navigation drawer (hamburger + slide-in sidebar) makes Home/Reports/Dashboards/Settings reachable on a phone. The "Configure your LLM" banner is desktop-only, the report chat prompt box is full-width and aligned with the message/tool content, and the CreateData tool's children are mobile-friendly (data-table columns fill the width with no stray pagination footer; chart x-axis labels no longer overlap). Desktop layout is unchanged.
- **Fix /agents connections footer overflow** — the connections pane's "View all" footer no longer spills outside the pane.
- **MCP tool rows show the connector's icon** — `execute_mcp` rows in the report chat now render the catalog connector's brand icon (Monday, Jira, …) or the MCP logo for custom servers, instead of a generic glyph.


## Version 0.0.432 (July 3, 2026)
- Fix role-management RBAC ↔ legacy-role divergence and sso_only login lockout; adds backfill migration `rbacbf01` (#529)
- Fix extreme slowness on report/artifact pages with large data (#531)
- Fix missing numbers & empty charts in emailed/exported dashboard PDFs (#527)
- Fix pending-changes badge counting rows the pending view can't show (#528)
- Training-mode-for-agent-admins verification plan (#530)


## Version 0.0.431 (July 3, 2026)
- CSV data source connector (#522)
- Claude Sonnet 5 / Opus 4.8 support (#523)
- Enforce prompt write policy at the route layer (#524)
- Localized, direction-aware follow-up suggestions (#521)
- Fix single-value cards rendering the wrong cell as the metric (#520)


## Version 0.0.430 (July 2, 2026)
- Faster instruction loading
- Instructions view in reportagent vs knowledge view
- Prompt to support week day start


## Version 0.0.429 (July 2, 2026)
- **Faster page navigation (#513)** — batched whoami's per-org RBAC resolution, fixed the monitoring/reports N+1s, added hot-path indexes, and share one DB connection per request; pages load noticeably faster and no longer stall under load.

## Version 0.0.428 (June 29, 2026)
- **File references + MCP file materialization (#497)** — adds a `file_reference` model/route/service and materializes files surfaced by connector tools (MCP resources, Graph mail attachments) so they can be referenced as first-class files. Wires file materialization into `execute_mcp` / `read_mcp_resource` / the MCP client and adds a Graph mail client path. Backed by two migrations (`filesrc01` adds a file source-kind, `fileref01` adds the file-references table), chaining off the service-accounts head. Adds unit tests for the reference service and MCP file materialization.
- **/agents tree — lazy-load instructions + server-side search (#494)** — the Agents tree no longer loads **all** instructions on mount (`GET /instructions?limit=200`) and derives everything client-side. It now draws from cheap aggregate **counts** and loads rows **lazily on expand**. New backend endpoints: `GET /instructions/counts` (badge aggregates with no row hydration, same visibility filter as the list), `GET /knowledge/search?q=` (cross-entity grouped search over agents + instructions), and an `?global_only=true` list filter. The frontend mounts with counts + agents only, lazy-loads rows per group/agent on expand (with per-node spinners), turns "search everything" into a grouped server-side results view, and keeps a deduped lazy row cache. Validated with `tests/e2e/test_instruction.py` (17 passed).
- **Prompts tools in Training mode (#495)** — the training-mode agent can now curate reusable **Prompts** the same way it curates Instructions, via three new agent tools (`create_prompt`, `edit_prompt`, `search_prompts`, all `allowed_modes=["training"]`) surfaced as rich, localized tool cards. Unlike instructions, prompts go **live immediately** (no draft/approval build) by writing the `Prompt` row directly via `PromptService`, and authoring is governed by the agent-manager (`manage`) tier from #489 — `create`/`update` already require `manage` on each target agent (or org admin for `scope="global"`), so the tools inherit that gate with no new permission. New tool-card components mirror the instruction cards (scope/starter/param badges, `{{param}}` chips, Live state, "Open in Prompts"); localized across all 10 locales.
- **Service accounts for API use (#493)** — adds **service accounts**: non-human, org-managed API principals for automation/integrations, with their own RBAC role and API keys, owned at the org level (survive offboarding) and not tied to a person. A core (non-EE) capability gated by a new `manage_service_accounts` permission (covered by `full_admin_access`). Implemented as a `ServiceAccount` row backed by a hidden `users` row (`is_service_account=True`, `is_active=False`), so existing `users.id` FKs / ownership / RBAC work with no attribution migration; org binding lives on a dedicated `service_accounts` table so an SA consumes no license seat and never leaks into member lists. Login (JWT/SSO) is blocked while API keys keep working; a `forbid_service_account_principal` guard prevents a leaked SA key from minting keys, creating accounts, or assigning roles, and role assignment is capped to the creator's own permissions. New Service Accounts sub-tab under Settings → Members. Alembic migration `c2d3e4f5a6b7`.
- **Agent-manager RBAC tier (#489)** — a per-agent `manage` grant is now the "agent-manager" tier: a non-admin who owns or is granted `manage` on an agent can fully manage **that** agent — its tables, instructions, entities, evals and members — while staying scoped to their own agents. `manage` now implies `manage_instructions` / `create_entities` / `manage_evals` / `manage_members` (+ `view`/`view_schema`) on the **same** data source (not org-wide), the three table-mutation endpoints move from the read-tier `view_schema` to `manage`, and global instruction/entity creation stays gated on org-level `manage_instructions` / `create_entities`. Mirrored in the frontend (`usePermissions`, table/tools editing UI, and an agent settings panel that highlights the current user's effective role). Also adds **per-connection RBAC grants** (`manage_connection` / create / manage-agents) so a connection owner or grantee can manage that connection's config and build agents on it — surfaced in the role editor and the create-agent connection dropdown, with backend resolver support and e2e coverage.
- **Agent admins publish their own agents' instructions live + pending changes visible in the tree (#489/#494 follow-up)** — instruction publish was gated only on org-level `manage_instructions`, so an agent admin's create/edit on their own agent was staged as a pending non-admin proposal and never reached the main build, leaving it invisible in the lazy `/agents` tree (and spamming admins with review notifications). The auto-publish decision is now data-source-scoped: an agent admin (per-agent `manage`) auto-approves + promotes builds scoped entirely to their own agents (org admins still publish anything; authoring an org-wide global instruction stays an org-level capability). Separately, the tree's lazy list and counts now surface instructions that are still awaiting approval (e.g. AI/training suggestions) — rendered with an amber "Pending review" dot + chip and a "not live yet, waiting for approval" tooltip — instead of hiding them. The agent's runtime instruction set is unaffected (it reads the main build directly).
- **External MCP tool gateway (#487)** — BoW's external MCP server (`/api/mcp`) can now act as a gateway in front of each agent's connected **MCP servers** and **custom APIs**, letting an external MCP client discover and trigger those tools through BoW alongside the existing `create_data` / `inspect_data` surface. New `ConnectionToolGateway` service resolves an agent's tools and computes effective enable/policy from the per-agent overlay (allow-only over the gateway); new `list_agent_tools` (discovery with full input schemas) and `execute_mcp` (invocation) MCP tools; `get_context` now advertises each agent's tools plus a `tools_hint`.
- **Gate low-confidence notifications (#486)** — the `low_confidence` review producer fired on every answer scored below 3/5, which felt like it triggered on nearly all prompts. A `low_confidence` notification is now only surfaced once an agent accumulates **5 answers scored below 3/5 within a rolling 7-day window**; below the floor the low score is tracked silently via the completions ledger. Per-agent dedup and dismissal/resurface behavior are unchanged.
- **Release DB connection before serialization on hot reads (#485)** — every authenticated request held one pooled DB connection for its entire lifetime (across response serialization too), so a burst on the `/agents` page could exhaust the pool and stall every endpoint at a uniform ~10s. Adds `release_request_db(db)` and calls it at the end of the hot read handlers (`/reports`, `/instructions`, `/instructions/pending-changes`, `/data_sources/active`, `/data_sources/{id}/full_schema`) so the connection returns to the pool before serialization — mirroring the proven SSE early-release pattern.
- **Connectors without agents (#467)** — tool providers (e.g. Notion) are now usable standalone without wrapping them in a full analytical agent, including Notion dynamic client registration (DCR) OAuth and connector-aware UI in the Knowledge Explorer (`connector_key`, `is_connector`, a "Connector" badge). Localized across all 10 locales.
- **Quota policies — monthly spend cap in USD (#488)** — usage policies can now cap monthly LLM **dollar spend** (`monthly_spend_limit_usd`) in addition to tokens, queries, and data volume. Spend is tracked in micro-USD on a new `llm_cost_micro_usd` usage counter, computed per LLM call from the same per-model token rates the Cost console uses, and buffered on the per-agent `UsageLimitContext` then flushed at end-of-run (mirroring the token path). The pre-call quota check now also stops a user once their buffered+recorded spend reaches the cap (a 429 with metric `llm_cost_micro_usd`). The Create/Edit Quota modal gains a **Monthly spend limit (USD)** field and a per-policy **Spend** badge; the whoami usage-quota summary exposes a `spend` metric in USD. Localized (en/he/es).
- **Localize the monitoring Cost tab + RTL (#492)** — the `/monitoring` Cost tab used `monitoring.cost.*` keys that existed only in `en.json`, so every other locale silently fell back to English. Adds the full `monitoring.cost` block (33 keys) plus the `tabCost` label to all 9 non-English locales, localizes the echarts trend tooltip/series name, and makes the metric toggle RTL-ready (physical `border-l` → logical `border-s`, `space-x-2` → `gap-2`).
- **Fix — `[object Object]` in Custom API headers/endpoints (#491)** — in the Custom API "Edit connection" form, the **Custom Headers** (`dict`) and **Endpoints** (`list`, `ui:type: "json"`) fields fell through to a plain-text input bound to an object/array and rendered as `[object Object]`. Tags `headers` with `ui:type: "keyvalue"` to use the key/value row editor, and adds a `json` field type to `ConnectForm.vue` (monospace textarea with parse/serialize sync, inline "Invalid JSON" error, and a proper array/object default).

## Version 0.0.427 (June 28, 2026)
- **Reports sidebar sorts by last activity (#479)** — the report list (sidebar and `/reports`) now orders by real conversation activity (`is_starred DESC, last_activity_at DESC`) instead of creation date, so an active chat moves to the top. Backed by a new denormalized, indexed `reports.last_activity_at` column bumped at two coarse choke points (new user message, agent turn finalize) and backfilled from `MAX(completions.created_at)`, keeping the list read cheap (no join to the high-volume completions table). The sidebar "REPORTS" header now links to `/reports`.
- **Run scheduled prompts on demand (#474)** — a new **Run now** button in the scheduled-prompt modal triggers a scheduled prompt immediately without waiting for its cron, via a new `…/scheduled-prompts/{id}/trigger` endpoint. Manual runs use `force=True` to bypass the cross-worker claim and the `is_active` pause check, are restricted to the prompt owner (404 for missing, 403 for unauthorized), persist any unsaved edits first, and navigate to the report to watch execution. Localized across all 10 locales.
- **Global Evals in the /agents tree (#478)** — a new **Global Evals** entry below **Skills** in the Knowledge Explorer surfaces org-wide test cases (those scoped to all agents) in one place rather than only inside each agent's Evals panel. Admin-gated by `manage_evals`, with per-agent-only controls (reliability badge, Self Learning, "Run evals now") hidden in global mode. Client-side filter only — no backend changes.
- **Audit coverage for prompts, RBAC, webhooks, OAuth & more (#466)** — closes the high-priority gap where ~75 state-changing endpoints emitted no audit trail. Adds best-effort, route-level `audit_service.log(...)` calls (capturing IP / user-agent, wrapped so an audit failure never breaks the request) for prompts, scheduled prompts, RBAC (roles, groups, memberships, role assignments, resource grants), webhooks, OAuth clients, usage policies, and external user mappings. Action types are discovered dynamically by the audit UI, so no registry change is needed. Adds `docs/design/audit-trail-coverage.md` documenting the full inventory and deferred follow-ups.
- **Fix — report title sometimes never set on Postgres (#475)** — the auto-generated report title was written by a fire-and-forget `asyncio.create_task` that got garbage-collected before its LLM call returned (worst on Postgres, where the pooled connection recycles the instant the response completes), leaving reports stuck on `untitled report`. Title generation now runs inline so the DB session stays alive, and is gated on the title value (empty/placeholder) rather than "first completion" — making it self-healing across turns. The sidebar also live-updates the title in place (with a fade-in) via a `report:updated` event instead of waiting for the next navigation.
- **Fix — notification inbox order + never blank on a bad row (#477)** — the inbox could show a non-zero unread badge over an empty "all caught up" panel when the list endpoint 500'd on a single malformed row, and (when items showed) sorted severity-first so stale high-severity rows outranked fresh ones. The list now sorts newest-first (severity only as a tiebreaker), swallows unrepresentable timestamps, falls back to DB ordering on any sort error, and serializes each row independently so one poison row degrades to a placeholder instead of blanking the list. The frontend now shows a "Couldn't load / Try again" state instead of masquerading a failed fetch as an empty inbox.
- **Fix — slow /agents instructions load (#476)** — the Instructions tree-pane could take a minute+ on large orgs because `get_pending_change_instruction_ids` ran an N+1 (`review_hunks()` once per pending instruction org-wide, ~8 SQL statements each). Replaced with a fixed set of bulk queries plus an in-memory diff pass — byte-for-byte identical results with the same per-hunk rules. Measured on a 600-instruction seed: 4801 → **4** SQL statements and 5.41s → **0.28s** service time.
- **Fix — TraceModal outer scrollbar clipped summary badges (#473)** — incomplete cancellation of the UCard body padding pushed the trace modal past its fixed height, adding an outer scrollbar that overlaid the summary strip and clipped the right-aligned LLM-judge score badge (`Resp x/5`). Removes the card body padding (matching `BuildExplorerModal`) so the modal no longer overflows. Template-only.
- **OpenShift (OCP) deployment fixes (#468)** — removes the redundant file-based log handler (`RotatingFileHandler` → `logs/app.log`), which broke under OCP's read-only root filesystem; logs now go to stdout/stderr only (12-factor). Also disables asyncpg SSL auto-detection for unconfigured connections (`ssl_mode` unset → `ssl=False`), preventing the `~/.postgresql/` client-cert lookup that failed with "Permission denied" under OCP's arbitrary-UID pods. No breaking change: `ssl_mode: require` / `verify-full` behave as before.

## Version 0.0.426 (June 27, 2026)
- Add **Prompts** - save and reuse prompts. Including running for usrers
- Added **Notifications** - sharing/alerts from agents will be shown here
- Redesigned main nav menu to include inline reports, prompts, and clean ups

## Version 0.0.425 (June 25, 2026)
- **Channels (integrations) settings — full localization + RTL fixes (#452)** — the six **Settings → Channels** panels (Slack, Microsoft Teams, WhatsApp, AI Mailbox, Excel Add-in, OAuth Clients) were hardcoded in English; every user-facing string is now wired through i18n with a new `settings.integrations.channels.*` key set translated into all 10 locales (code literals like `users:read.email`, `manifest.xml`, and `X-Hub-Signature-256` kept literal via slots). Also fills previously-untranslated integration keys that silently fell back to English, and fixes RTL in `OAuthClientsModal` (physical `ml-`/`mr-`/`right-` → logical `ms-`/`me-`/`end-`), keeping list rows icon-left / status-right under RTL.
- **Personal API keys in the User Profile + MCP modal fix (#451)** — the user profile modal gains an **API Keys** tab (list, one-time-reveal generate, delete) for the `bow_…` tokens used by the MCP server / programmatic access, reusing the per-user `/api/api_keys` endpoints. Also fixes a bug where the MCP modal always showed **"0 API tokens"** when opened from the sidebar: its key-list `watch` wasn't `{ immediate: true }`, so on the already-open (`v-if`) mount the loader never ran. New `profile.apiKeys.*` strings across all 10 locales.
- **Per-model LLM access control (RBAC, enterprise) (#449)** — admins can restrict individual LLM models to specific users, groups, or roles. Models are **open by default**; restriction is opt-in per model (`is_restricted`) and reuses the existing `ResourceGrant` permission machinery. When a model is restricted, only principals with an explicit grant can see and use it; **full admins bypass** restrictions and **members without a grant get 403**. An **always-available guard** prevents restricting the org default / small-default models (400) so an org can't lock itself out, and enforcement is **fail-open** when the `llm_access_control` license feature is inactive (no regression for non-EE installs). Enforced in both `get_models` (list/picker) and `get_model_by_id` (the real completion-selection boundary), with audited `…/models/{id}/access` and `…/models/{id}/restricted` routes. Surfaced as a new **Access** column + grant modal in the models settings table and in the role editor.
- **Apache Druid — API token (bearer) authentication** — the Druid connector now offers an **API Token** auth method alongside Username / Password, for endpoints that authenticate with a bearer token (e.g. Imply Polaris API tokens). The token is sent as `Authorization: Bearer <token>` via the driver's `jwt` path and is mutually exclusive with Basic auth (a token suppresses any user/password). Pick it from the connection's auth-method selector; the token is encrypted at rest like any other credential.

## Version 0.0.424 (June 25, 2026)
- **Fix — single-value cards show the asked-for value over melted KPI tables (#446)** — when `create_data` produces a melted/long KPI result (`Metric | Value | Format`, one row per metric), a single-value `count` / `metric_card` no longer renders the wrong row (the date, or the sum of every metric). The row-selecting default filter is now carried through `create_data` and `agent_v2` (previously dropped), derived deterministically when the viz model omits it (`derive_kpi_row_filter`), and applied in `ToolWidgetPreview` via the view's own `defaultFilters`.
- **Monitoring — surface origin platform in diagnosis/trace (#447)** — the monitoring diagnosis table and trace modal now show where each agent run originated (Slack / Teams / WhatsApp / MCP / Email vs. the web UI). An origin platform icon sits next to each run's message and an origin badge in the trace header (web-UI runs show none); `external_platform` is plumbed through `AgentExecutionSummaryItem`, `ConversationTraceResponse`, and `console_service`. The diagnosis **User** column moved next to the prompt, and **Date** now shows date and time in the org timezone.

## Version 0.0.423 (June 25, 2026)
- **Cost console — LLM spend by user / agent / group over time (#440)** — a new **Cost** tab under `/monitoring` for admins, breaking LLM token and dollar spend down by user, agent (data source), group, model, provider, or feature (scope) over a date range, with KPI totals, a daily cost/tokens trend chart, and a per-dimension breakdown table. Backed by new attribution columns (`organization_id` / `user_id` / `report_id` / `data_source_id`) on `llm_usage_records` — all nullable, so pre-existing rows stay org-scoped and the rest surface as an **"Unattributed"** bucket. Attribution is stamped once per agent run via an ambient context var and snapshotted at record-schedule time, so it survives the background recorder and the worker-thread judge (tool sub-calls included).
- **Follow-up question suggestions (#441)** — after each answer in the web app, the agent proposes a few natural next questions, rendered as minimalist chips below the feedback bar. Gated to web sessions only (Slack/Teams/Email/Excel/scheduled runs are excluded) and to the org setting **`enable_follow_ups`** (on by default, surfaced in AI settings). Suggestions are generated inline at the tail of the agent run on the small/default model, persisted on the completion (`follow_ups` column) and pushed over SSE for instant render, and rehydrated on reload.
- **Report avatar branding + per-model provider logo (#442)** — the assistant avatar in a report now renders the **organization's uploaded brand image** (falling back to the BoW logo), height-bound and aspect-ratio-safe, with a small overlay badge for the **LLM brand** that produced each completion and a `Generated with …` tooltip. Brand resolution is name-first (`claude → anthropic`, `gpt/o1/o3 → openai`, `gemini → google`), falling back to the hosting provider type, so a Claude/GPT model served via Bedrock or a custom OpenAI-compatible endpoint still shows its true model brand. The shipped Anthropic provider icon is replaced with the orange **Claude** mark (square burst for compact slots, burst + wordmark for the provider picker).

## Version 0.0.422 (June 24, 2026)
- **Dark mode** — comprehensive dark theme across the app using Tailwind's `dark:` variant strategy driven by `@nuxtjs/color-mode` (default preference `system`, so the OS setting is respected on first load). Form inputs get explicit dark backgrounds, light PNG illustrations are hidden in favor of icon placeholders, and ECharts render with a dark theme. Choose Light / Dark / System per user from the new profile modal's **Appearance** tab.
- **User profile modal** — a new modal opened from the sidebar user menu (**Profile**), with four sections: **General** (avatar upload/remove, editable full name, email, and a summary of linked external platforms), **Custom Instructions** (a personal note about yourself surfaced to the AI when it works on your behalf — stored as your per-org membership note), **Usage** (per-user tokens/queries/data for the current window, with a clear notice when usage tracking isn't enabled), and **Appearance** (theme + language). Avatars are stored on the user (`users.image_url`, migration `usravatar01`) and now also render in the sidebar and on your messages in reports.
- **Per-user language override** — each user can pick their own interface language from **Appearance**, overriding the organization default for their account only (persisted per browser). The profile modal is fully localized across all supported languages.

## Version 0.0.421 (June 24, 2026)
- **Auto-reindex schedule — interval _or_ fixed time** — a connection's scheduled schema reindex (including QVD sources) can now run **either** on a recurring interval (every N minutes/hours, 10-minute minimum) **or** at a fixed daily time, chosen per connection in the connection detail panel. Fixed times are interpreted in the organization timezone. (Enterprise `scheduled_reindex`.)
- **Organization timezone** — a new **Settings → General** option that sets the org's IANA timezone. Timestamps across the app (reports, monitoring, audit, instructions, integrations, etc.) now render in it, scheduled jobs (reindex times and scheduled reports) fire in it, and the planner is told the current time in it. Storage stays UTC — the timezone only governs schedule interpretation and display; leaving it unset keeps the prior browser-local behavior.

## Version 0.0.420 (June 23, 2026)
- **Fix — BigQuery queries failed with "Please install the 'db-dtypes' package"** — added the `db-dtypes` runtime dependency so BigQuery results convert to dataframes correctly.

## Version 0.0.419 (June 23, 2026)
- **Instructions — scope by run-mode and delivery channel** — instructions can now be restricted to specific agent run-modes (Chat, Deep analytics, Training) and delivery channels (Web app, Slack, Teams, AI mailbox, MCP). The selectors live in a new collapsible **Advanced** section of the instruction editor (empty = applies everywhere). The scoping is honored at prompt-build time so an instruction only loads in the modes/channels it targets, and the fields are versioned (snapshotted into instruction versions and carried through build promotion/diffing).
- **Fix — instruction "Pending review" status was inconsistent across views** — the same instruction could read **Active** in the agent instruction view but **Pending review** in the report agent panel. The list and single-instruction endpoints now derive the pending signal from the same authoritative per-hunk review rule as `/instructions/pending-changes`, so a leftover/already-applied (covered) build no longer over-reports as pending. The status dropdown in the report agent editor also stops showing a value ("Pending review") that wasn't one of its options.
- **Fix — "+" to add an instruction was hidden behind the Review panel** — clicking the **+** on Instructions while the Review feed was open now closes Review and opens the new-instruction editor instead of doing nothing.

## Version 0.0.418 (June 23, 2026)
- **Microsoft Analysis Services (SSAS) data source** — a new enterprise connector for SQL Server Analysis Services over XMLA, supporting both Multidimensional (MDX) and Tabular (DAX/MDX) models.

## Version 0.0.417 (June 21, 2026)
- **Infor OLAP (Infor d/EPM) data source (#425)** — a new enterprise connector for the Infor d/EPM OLAP semantic layer (formerly Infor BI / MIS Alea OLAP), the supported path into on-premise **Infor OLAP 25.x** where native connections are gone and **XMLA is mandatory**. It speaks the standard **XMLA SOAP** contract over HTTP with Basic auth: schema discovery via `Discover` (catalogs, cubes, dimension hierarchies, and measures — each cube surfaced as a `Catalog/Cube` table whose columns carry their MDX `unique_name`), and query execution via `Execute` (Tabular) that runs **MDX** and flattens the rowset into a DataFrame (decoding XMLA `_xHHHH_` escapes). SOAP faults and inline XMLA errors surface as clear errors. Configurable endpoint URL, optional catalog scope, SSL verification, and timeout.
- **Agents — connections footer fixes** — the bottom-left **Connections** footer is no longer pushed off-screen (requiring a scroll) when a top banner is shown: the Knowledge Explorer now sizes itself to the viewport minus the banner height. It also shows an explicit **"Add connection"** CTA in the empty state, and **childless connections** — created but not yet linked to any agent — now appear in the list instead of being hidden until an agent exists.
- **Fix — Tables selector "Save" button hidden until scroll** — the Save bar in the tables selector is now pinned (sticky) to the bottom of its scroll container, so it stays visible without scrolling to the end of long table lists (agent Tables panel, schema wizard, onboarding, etc.).
- **Fix — report tool card flicker** — the `edit_instruction` tool card no longer rapidly flickers between its rendered document and its `v1 → v2` version-diff view during/after an edit stream. The card is keyed on the stable block id so streaming/poll updates no longer remount it.
- **Fix — Microsoft Fabric "Login timeout expired" on cold-start endpoints** — Fabric Warehouse/Lakehouse SQL endpoints are serverless and can be slow to respond on the first connection after the capacity has been idle, routinely exceeding the ODBC driver's short default login timeout (~15s) and surfacing as `HYT00 … Login timeout expired (SQLDriverConnect)`. The Fabric client now sets a generous 60s login timeout (`Connect Timeout` + `pyodbc` `timeout`), adds driver-level `ConnectRetryCount`, and retries transient connection-timeout SQLSTATEs (`HYT00`/`HYT01`/`08001`/`08S01`) a few times with backoff so a cold endpoint gets a chance to wake up. This affects both service-principal and per-user (OBO/Entra) auth.

## Version 0.0.416 (June 21, 2026)
- **Backend dependency management moved from pip to uv (#408)** — `requirements_versioned.txt` is replaced by a PEP 621 `pyproject.toml` + `uv.lock`, the Docker build and CI now use `uv sync --frozen`, and contributors install with `uv sync --extra dev` (see `DEV.md`). uv is from the same Astral toolchain as ruff and is significantly faster than pip/Poetry.
- **Security — resolved all High/Critical dependency vulnerabilities** flagged by Snyk in both the backend (uv) and frontend (yarn) dependency trees.
  - Backend: `cryptography` 46.0.7 → 49.0.0 (out-of-bounds read) and `starlette` 0.50.0 → 1.3.1 (SSRF, resource exhaustion, unsafe reflection, request smuggling, incorrectly-resolved name). Resolving Starlette required matching bumps to `fastapi` (→ 0.138.0), `fastapi-mail` (→ 1.6.5), and `aiosmtplib` (→ 5.1.2), which previously capped it. Backend scan now reports **0 issues**.
  - Frontend: `nuxt` → ^3.21.7 (open redirect), `vite` resolution corrected to `>=7.3.5 <8` (directory traversal — the prior resolution pinned the vulnerable 7.3.3), and a new `ws` resolution `>=8.21.0` (asymmetric resource consumption). Frontend now has **0 High/Critical** issues.
- **Docs** — added `docs/snyk-dependency-scanning.md` (skill-format guide) covering how to scan the uv backend and yarn frontend with the Snyk CLI and apply fixes.

## Version 0.0.415 (June 20, 2026)
- **Knowledge Explorer** — a new three-pane workspace (at `/instructions`) for browsing and managing everything an agent knows: global instructions, skills, per-agent resources, pending reviews, and each agent's tables and tools. Tree navigation with search and filtering (by status, load mode, source, category), inline editing of titles/descriptions/conversation starters, file upload and preview, and a version-history pane with diff view.
- **Agent management** — a guided **New Agent wizard**, a dedicated **Agent Settings** panel, and per-agent **automation settings**, plus a clearer public/private agent distinction surfaced across the UI.
- **Continual & self-learning** — agents can automatically run evals and a retrain/reliability loop (e.g. on instruction or table changes), surfaced in a new **Agent Evals** panel, so higher-autonomy agents keep improving on their own.
- **Skills with smart loading** — instructions can now be authored as **skills** that load on demand: the prompt carries a lightweight skills catalog and the agent reads a skill's full body only when it needs it (`read_skill`), keeping context lean.
- **Suggestions & review workflow** — a **pending-review feed** with **per-hunk tracked changes** (accept or reject individual edits), diff visualization, and an approval flow for instruction suggestions.
- **Better instruction management** — instruction **descriptions**, table-scoped instructions with name-based datasource fallback, and improved reference resolution (connection-table IDs, bare and schema-prefixed table names).

## Version 0.0.414 (June 18, 2026)
- **Fix — long instructions hid the Edit button in the instruction modal** — in the global create/edit instruction modal, a long instruction body made the content area un-scrollable and pushed the action footer (Edit in view mode; Update/Cancel in edit mode) off the bottom of the modal, so the instruction couldn't be edited. The modal now keeps a properly bounded flex layout so the content scrolls internally and the footer stays visible.

## Version 0.0.413 (June 18, 2026)
- feat(mcp): let the agent read MCP server resources (list_mcp_resources + read_mcp_resource)
- fix: prevent 'Cannot use import statement outside a module' in artifact iframe 

## Version 0.0.412 (June 16, 2026)
- **Apache Druid data source** — connect to Apache Druid and query it as a new data source.
- **Trino data source** — connect to the Trino distributed SQL engine and query it as a new data source.
- Agents page redesign - easier navigation around instructions, tools, tables, tc
- **Continual Learning** - trigger evals -> retrain loop on table change or instruction change for high autonomy

## Version 0.0.411 (June 15, 2026)
- **⌘K command palette** — a global **⌘K / Ctrl+K** palette for quick navigation and creation, opened from anywhere in the app. One input searches across **recent reports**, **agents**, and **instructions** (server-side search for reports/instructions, client-side filtering for agents; recents shown by default), with pinned, query-echoing create actions: `New report "…"` (creates and navigates) and a permission-aware `New instruction "…"` / `Suggest instruction "…"` that opens the instruction modal pre-filled with the typed text. No-match queries still surface the create actions.
- **Publishing lifecycle for agents (`publish_status`)** — a manager-set publishing state, distinct from the system-managed connection-health flag: **published** (visible to everyone with access), **draft** (visible only to builders who can `manage` the agent), and **disabled** (hidden everywhere and excluded from AI context). Viewer-aware filtering applies across the data-source/agent selector, schema context, and public (Slack) listing; consumers see only published agents while managers also see drafts. Existing agents are backfilled to *published*.
- **Agent research tools (`search_reports` / `read_report`)** — two read-only planner tools that let the agent discover and read **the current user's own reports**: `search_reports` lists/substring-searches the caller's reports by title with status/mode filters, and `read_report` returns one of the caller's reports (metadata, data sources, artifact summary, conversation). Both are strictly scoped to the caller — any other report, including ones merely shared with the user, returns *not found* (no leak) — and each has its own tool card in the report view.
- **Settings → Channels** — the settings **Integrations** tab is renamed **Channels** across all locales, with a redesigned page (and a new empty state). The **SMTP Server** configuration moves from a modal into its own dedicated settings page.
- **Test Connection for existing LLM providers** — the **Test Connection** button is now available when editing an existing LLM provider, not just when adding a new one. Blank credential fields fall back to the stored (encrypted) values, so you can re-test a saved provider without re-entering secrets.
- **Instruction modal redesign** — the create/edit instruction modal gains a wider split layout with a dedicated, slide-in **analysis panel** (related instructions, impacted prompts, and impact score) and a cleaner global-vs-private form structure.
- **Scheduled tasks** — clicking a scheduled task card now opens its edit modal directly (clicking the report name still navigates to the report), and the modal shows a link back to the report when editing a task tied to one.
- **Fix — second admin sees empty tables on shared OBO/Fabric agents** — on a shared-catalog `user_required` (Fabric/PowerBI/OBO) data source, a second admin with a valid delegated token saw zero tables and *Reload tables* didn't help, because the reload refreshed only the canonical catalog and never the caller's per-user overlay. The shared-catalog reload now also refreshes the caller's overlay so their tables appear immediately, without leaking the canonical catalog to disconnected callers.
- **Fix — race when deleting a data source during background indexing** — deleting a data source while a background connection indexer was re-syncing schema tables could reintroduce `datasource_tables` rows and trigger a foreign-key violation. The delete now re-clears the schema tables and retries until the indexer stops producing rows.
- **Fix — RTL alignment** in the Clarify tool.

## Version 0.0.410 (June 13, 2026)
- **Email the AI analyst (AI Mailbox)** — a new **Email** channel (alongside Slack/Teams/WhatsApp) lets people email the analyst and get answers back. It's IMAP/SMTP under the hood (provider-agnostic: Microsoft 365, Google Workspace, or any self-hosted server) with three auth modes — password/app-password, **Microsoft 365 app-only OAuth** (XOAUTH2), and **Google Workspace** (service account + domain-wide delegation). Inbound mail flows into a report, the agent replies in-thread (with a deep link back to the report), and **attachments are ingested as report files** (size-limited). Configure it from **Settings → Integrations**, with an inline **Test connection** before saving. IMAP is the optional upgrade that turns a send-only mailbox into a two-way channel.
- **Verify-first inbound identity** — by default a new sender must prove they control both the mailbox *and* a BOW account: first contact gets a **verification link** that, clicked while signed in, creates a trusted `email → user` binding (subsequent mail is trusted, like Slack/Teams). A spoofable `From` alone never grants data access. A pre-filter (DMARC/DKIM where available + domain allowlist + loop/auto-reply suppression) drops spoofers and noise first; registered-but-unlinked users, open invites, and signup-admitted domains each get the appropriate link rung, and everything else is **ignored + audited**. Auto-linking without verification is now an explicit, clearly-labeled opt-in.
- **Org SMTP transport** — a dedicated **SMTP Server** setting (separate from the AI Mailbox) becomes the org's transport for *system* mail — share notifications, scheduled-report/prompt results, verification links — overriding the global `bow-config` SMTP. The password is Fernet-encrypted at rest, no-auth/anonymous relays and a `validate_certs` toggle are supported, and there's a pre-save Test connection. Analyst mail always uses the mailbox; system mail never does — the two transports are kept strictly separate.
- **Scheduled schema auto-reindex** — connections can now periodically re-index themselves so tables stay fresh, with a per-connection toggle and a configurable interval (every N hours) in the connection detail modal; the last reindex error is surfaced inline. Scheduled reindexing is an enterprise feature.
- **Per-org license quotas** — licenses can now cap `max_users` and `max_agents` per organization (claims read from the license JWT; missing/negative means unlimited), enforced on user and agent creation.
- **Guaranteed data access on every dashboard** — building on 0.0.409's component ⓘ popover, an always-on, LLM-independent **DataInspector** (a floating "Data" button auto-mounted into the dashboard iframe) lists every visualization with the same **Data**/**Code** tabs, so even fully custom dashboards that never use the prebuilt cards still expose their backing data and query. A bare `<EChart>` outside a SectionCard now also carries the ⓘ popover. Suppressed in headless thumbnail/preview renders.
- **Instruction pill fix** — the report completion pill now includes **system-category** instructions (previously hidden), and partial/pill accepts are reflected correctly in the knowledge group.

## Version 0.0.409 (June 11, 2026)
- **Built-in info popover on dashboard components** — the prebuilt KPICard and SectionCard now carry a small ⓘ popover that surfaces a component's backing data. It opens on a **Data** tab (the actual visualization rows in a compact scrollable table) with a **Code** tab for the generating query, plus metadata above (source, type, row/column counts, active filters) and the viz id in a persistent footer. Both producers wire it automatically: deterministic "Add to Dashboard" codegen emits `viz={viz[N]}`, and the `create_artifact` / `edit_artifact` prompts instruct the model to do the same. The popover is **filter-aware** — when a component renders filtered rows it shows exactly what's on screen ("X of Y rows (filtered)") and only attributes filters that map onto the viz's columns, falling back to the full dataset otherwise.
- **Spark Connect data source** — new connector for querying Spark via the Spark Connect protocol, with partition metadata in the schema, a pre-flight `EXPLAIN` gate (partition-filter + scan-size guard), and a Spark icon in the data-source picker.
- **Scheduled tasks on specific days of the week** — recurring scheduled prompts can now target specific weekdays (e.g. Mon/Wed/Fri) instead of only daily/interval cadences, with localized day labels (including conventional Arabic/Hebrew day-of-week abbreviations).
- **Copy invite link always returns a usable link** — copying a pending member's link now rotates the token and resets the 14-day window if the invite has expired (or had no token), clearing the **Expired** badge; a still-valid link is returned unchanged so an already-emailed link isn't invalidated. No email is sent (that's **Resend**).

## Version 0.0.408 (June 10, 2026)
- **Roles, groups & quotas for not-yet-registered members** — admins can now assign RBAC roles, add to groups, and set a usage-policy (quota) on a *pending* invite (a user who hasn't signed up yet). These are stored against the invite and automatically materialized onto the user when they register, so access is correct on their very first request. Invites can also be pre-assigned at invite time (role/group/quota fields in the Invite modal), and removing a pending member cleans up its role/group/quota assignments.
- **Token-gated invites with expiry + resend** — invite links now carry a single-use token and expire after 14 days. On local/password sign-up the token is required: an invalid, expired, or missing token (for an invited email under closed signups) blocks account creation entirely. SSO/OIDC sign-up is unchanged (the IdP verifies identity, no token needed). A per-row **Resend** action (Members tab, requires `manage_members`) rotates the token, resets the 14-day window, and re-sends — the old link stops working immediately. Admins can also fetch a pending invite's link via an admin-only endpoint (handy when SMTP is off). Pending rows show an **Expired** status when the window lapses.
- **Reliable, human invite & welcome emails** — the invite email is now sent synchronously with retries + a per-attempt timeout (no more silent fire-and-forget), and the outcome (`sent` / `failed` / `skipped_no_smtp`) is surfaced to the admin. New users get a plain-text **welcome email** summarizing the agents (data sources) they can access with a link in. Copy is plain-text and human (no buttons), signed "BOW".
- **Members tab overhaul** — compact, cleaner table; checkbox selection with **bulk actions** (add role, add to group, remove); client-side **pagination**; row **Resend**; the **Actions column is frozen** to the right while the wide table scrolls; borderless inline Role/Quota selects; consistent role-name casing; collapsed group chips ("+N"); wider Note column with tooltip. The **Groups** and **Quotas** tabs now share the same compact styling.
- **Private data sources by default (#364)** — newly created data sources / agents are now private by default (`is_public = false`); only explicitly-added members (and admins) can see them unless opted public. Adding a member to a data source now sends a **delayed "you've been added" email** (5-minute delay, re-validated at send time so an undone add never mails, claimed so exactly one worker sends).
- **MCP search (#366)** — `search_mcps` supports wildcard queries (list everything) and ships a clearer tool description.

## Version 0.0.407 (June 9, 2026)
- Fix "Shared with me" reports linking to the owner's `/reports/:id` page (which renders blank for non-owners) — they now open the read-only shared conversation view at `/c/:token`. Shared reports without a share token are no longer clickable.

## Version 0.0.406 (June 9, 2026)
- SQL Server connections can now pass extra ODBC keywords (e.g. `ApplicationIntent=ReadOnly` to route to a read-only Always On replica) via a new optional **Additional Connection Parameters** key-value editor in the connect form. Security-sensitive keys (Encrypt, credentials, driver, server, database) cannot be overridden, and existing connections are unchanged.

## Version 0.0.405 (June 9, 2026)
- QVD date/timestamp/time fields now load as real DATE/TIMESTAMP/TIME columns instead of raw Excel-style serial numbers, so they filter, sort, and group as dates

## Version 0.0.404 (June 8, 2026)
- Fix duplicate scheduled emails/reports under multi-worker/replica deployments — each cron fire is now claimed once via a DB-backed lock so exactly one worker runs it (also covers cache warmups, payload purge, and LDAP sync)
- License expiry now takes effect without a restart, plus a global expiry-countdown banner and a redesigned license settings page (tier/expiry details, expiring-soon and expired states, renew CTA)
- Small (<10 row) create_data results are no longer sent to Slack/Teams and are auto-collapsed in the report UI, since the agent's text already states the values
- Manage an agent's primary instruction from the agent page: edit, replace with an existing instruction, or start a training session
- Many-series (>8) line/bar/area charts now use a scrollable vertical legend docked on the right instead of an overflowing horizontal one
- Data-source and agent pickers grow to fit long names instead of truncating
- Fix report auto-title silently not saving (mostly on Postgres) when the background task outlived its DB session

## Version 0.0.403 (June 8, 2026)
- **Teams** — a reused Teams 1:1 conversation report (up to 5 days old) now re-syncs its data sources to the user's current access on each message, so grants appear and revocations disappear without waiting out the window.
- **UI** — the data-source members panel relabels the management column to "Management role" and the empty state to "Query only" (was "None"), and clarifies that everyone listed can query the agent and that Remove is what revokes access.

## Version 0.0.402 (June 8, 2026)
- Admin query-identity toggle for delegated (Entra ID / Microsoft Fabric OBO) connections — admins/owners can now choose, per connection, to run queries as the **service account** (the connection's principal) or as **themselves** (their own delegated/OBO token), from the connection detail modal. Default is "Me": the service principal is never used silently for an admin's interactive queries — if they have no personal token yet, the query is blocked and the UI prompts them to Connect. The selection is persisted per (user, connection) and applied consistently across the tables selector (overlay vs shared catalog), the agent's schema context, and query execution (inspect/create data).

## Version 0.0.401 (June 7, 2026)
- Agent run activity chart in /monitoring diagnosis — daily agent executions bucketed by status (success/error) with click-to-filter by day, backed by a new diagnosis timeseries endpoint
- Add a `bagofwords` MCP skill template documenting the core analysis workflow (create report, run tracked queries, build dashboards) for use with the BOW MCP connector
- MCP error handling: tool-level MCP failures (`isError`) now surface the server's real error message instead of `None`, so the agent can correct course instead of retrying blindly — and failed MCP calls no longer show a misleading green ✓ in the trace
- MCP planner context: the `execute_mcp` digest now echoes which underlying tool was called and with what arguments (plus the real error on failure), so the planner stops looping through call variants
- MCP tool UI: the tool card now shows the actual command/input invoked (tool + arguments for `execute_mcp`, query for `search_mcps`, code for `write_csv`), not just the result

## Version 0.0.400 (June 7, 2026)
- Teradata Vantage data source integration — connect Teradata as a data source, with sample queries included in the client description
- Generated-code reuse via `load_step`/`load_entity` — the planner and coder now prefer loading a prior step's results over rebuilding from scratch, reducing redundant code generation
- Fix LLM token-usage undercount in /monitoring (no added latency)

## Version 0.0.399 (June 7, 2026)
- Fix MCP tool results aborting the agent run: materializing a large/tabular MCP result to a file linked it to the report before the file's id was assigned, causing a foreign-key violation that poisoned the shared transaction (surfaced as "transaction is aborted" / agent execution errors). File linking now happens after the id is set and inside a savepoint, so a materialization failure degrades gracefully instead of failing the whole run. Also restores CSV preview generation, which was silently broken.

## Version 0.0.398 (June 6, 2026)
- Inbound webhooks for reports — connect GitHub, Jira, or any other service (Generic catch-all) so external events flow into a report's chat. Configure them from the report Summary tab; each report's webhook count shows in the reports list.
  - Per-webhook signing key with three verification modes: token header (default — a shared secret, works with Jira Cloud and most legacy systems), HMAC signatures (GitHub-native or BOW's own scheme), and URL token (for senders that can only POST). Per-org delivery dedup and rate limiting, plus a one-time URL + key reveal on create/rotate.
  - Optional small-model AI classifier decides whether an event warrants a response — guided by an optional per-webhook prompt plus your org instructions and the report's conversation — and, when it acts, authors the task the agent runs. The event entry shows a live 👀 (working) → ✅ (done) status; declined events are marked "no action needed".
  - Gated org-wide by the new "Report Webhooks" setting (on by default), with org limits for max webhooks and delivery rate.

## Version 0.0.396 (June 6, 2026)
- Star (favorite) reports — starred reports are pinned to the top of /reports. Starring is per-user, so each person keeps their own favorites, and you can star reports shared with you read-only

## Version 0.0.395 (June 6, 2026)
- Native web search for OpenAI and Azure OpenAI (provider-executed, via the Responses API) — opt-in per provider and gated by the org Web Fetch setting, with a live "Searching the web" step (rendered as a tool with the query + cited sources) and source citations

## Version 0.0.394 (June 6, 2026)
- Fix scheduled tasks running one weekday late (cron day-of-week off-by-one vs the scheduler), and the schedule editor showing the wrong day
- Conversation history now records scheduled-task and email actions (so the assistant can dedupe schedules, cancel the right task, and recall what it emailed)

## Version 0.0.393 (June 6, 2026)
- Scheduled tasks: ask the agent to run something on a recurring schedule (e.g. "email me once a week about ...") — new create/cancel scheduled-task tools, reusing the existing scheduled-prompt UI

## Version 0.0.392 (June 5, 2026)
- Major performance & concurrency-reliability improvements (faster completions, fewer stalls under load)

## Version 0.0.391 (June 3, 2026)
- Email sending tool in reports when SMTP is enabled
- Postgres support for materialized views
- Enhance tableau system prompt

## Version 0.0.390 (June 3, 2026)
- Improve tests reliabilty

## Version 0.0.389 (June 2, 2026)
- Security patches/dependecy updates
- OneDrive indexing fixes
- Athena connector: support boto3 default auth and optional S3 output location

## Version 0.0.388 (May 25, 2026)
- Hide intercom for mobile
- Sharepoint/onedrive/Google drive integrations
- Quick integration of agents

## Version 0.0.387 (May 25, 2026)
- Performance improvements

## Version 0.0.386 (May 25, 2026)
- UI improvement for knowledge group
- auto-link teams/slack members

## Version 0.0.384 (May 24, 2026)
- Improve instructions mgmt and creation
- Add web/http tools to code gen

## Version 0.0.383 (May 21, 2026)
- Improve ds selector to support 'auto' mode
- Performance & reliability fixes
- Clarify tool enhancement
- Added new tool: list agent execution in training mode
- Add MCP to multiple agents

## Version 0.0.382 (May 20, 2026)
- speed improvements
- web fetch tool v2

## Version 0.0.381 (May 18, 2026)
- web fetch tool
- custom system prompt for each platform
- add timestamps for completions

## Version 0.0.380 (May 17, 2026)
- Tableau performance and reliability improvements

## Version 0.0.379 (May 16, 2026)
- fix background completion API
- security patches and fixes

## Version 0.0.378 (May 13, 2026)
- Per-member admin-managed `note` (per-org) injected into the planner prompt as `<user_profile>` context
- Bulk import members from Excel/CSV with dry-run preview; idempotent — never touches roles or group memberships
- Local password sign-in now works for admins as a break-glass when `auth.mode = sso_only`
- Cleaner sign-up disabled error message

## Version 0.0.377 (May 13, 2026)
- Allow SMTP without credentials (use_credentials: false) for anonymous/open relays

## Version 0.0.376 (May 11, 2026)
- Fix connection-indexing crashes ("attached to a different loop" / "unknown protocol state 3") on long Postgres-backed indexing runs by giving the background runner its own NullPool engine

## Version 0.0.375 (May 10, 2026)
- Fix MSSQL "0 tables" on case-sensitive / binary collations (e.g. Hebrew_BIN)
- Surface MSSQL schema introspection errors instead of silently returning empty

## Version 0.0.374 (May 10, 2026)
- Enrich instructions mgmt and diff
- Fix filter bug in widget preview

## Version 0.0.373 (May 8, 2026)
- Query timeout settings
- remove answer tool

## Version 0.0.372 (May 7, 2026)
- Fix clarify tool not verbose enough

## Version 0.0.371 (May 7, 2026)
- Agent db writes - performance/reliability
- better signal in create data tool
- instructions ui fixes

## Version 0.0.370 (May 6, 2026)
- Performance/reliability improvements

## Version 0.0.369 (May 3, 2026)
- add usage / quota limits policies organization wide

## Version 0.0.368 (May 2, 2026)
- add locale for additional languages
- improve UI for agent mgmt and data soures
- allow upload files (csv/xls/pdf) to agents

## Version 0.0.367 (May 1, 2026)
- add a new reindexing connection button
- enable mcp tools by default in org settings
- strengthen clarify tool

## Version 0.0.366 (April 27, 2026)
- 70% speed improvements
- better caching for tokens

## Version 0.0.365 (April 26, 2026)
- Performance improvements
- Change to a faster token counter approach
- Planner v3 (native Anthropic tool_use) is now the default; set `BOW_PLANNER=v2` to fall back to the legacy JSON-envelope planner
- Anthropic prompt caching on planner system prompt + tool catalog; `cached_tokens` instrumentation for OpenAI/Azure
- Async DB writes for `finish_tool_execution` + `upsert_block_for_tool` (next planner call no longer blocks on the prior turn's persistence)
- Measured impact (3/3 trial pass rate, identical plans/SQL): per-trial cost -69% on both Haiku 4.5 and Sonnet 4.6; wall-clock -29% on Sonnet, -5% on Haiku; input tokens -73%

## Version 0.0.364 (April 25, 2026)
- feat: evals tools for training mode
- loading mode to when adding new connectins with a large amount of objects
- auto draft new evals when (admin) user thumbs up
- fix bug when submitting a new prompt when completion ends but in agent knowledge harness mode 
- added native support to GPT-5.5


## Version 0.0.363 (April 22, 2026)
- Improve prompting for Azure default guardrails
- Put oauth in the admin settings
- Improve infer widget visualizations to include filter and agg

## Version 0.0.362 (April 20, 2026)
- PBI on-prem server improvements

## Version 0.0.361 (April 20, 2026)
- Remove nuxt from prod deployment and serve static files via FastAPI
- feat: add Power BI reporting server (on-prem)
- feat: add Oracle BI integration

## Version 0.0.360 (April 19, 2026)
- Fix QVD type parsing
- Improving qvd -> duckdb reliability and performance

## Version 0.0.359 (April 19, 2026)
- Enhance Sybase client for better code/timout/error handling
- Add instruction button in Agent panel
- Improve Dockerfile

## Version 0.0.358 (April 18, 2026)
- SSO + OBO for data connections: OIDC login now extracts email from the id_token, syncs groups, and propagates user identity through to the warehouse
- Entra ID native support for the On-Behalf-Of flow, including `offline_access` and hardened OAuth connection handling
- Permission overlay revokes stale rows when a user loses upstream access; data sources returning 403 are skipped instead of failing the run
- SIEM integration with end-to-end test coverage
- Dashboards and Scheduled Tasks promoted to first-class items in the main navigation
- Per-domain signup controls for opening up self-serve access
- New Excel-specific tools for spreadsheet artifacts
- `exportCSV()` available as a sandbox global so artifacts can produce CSV downloads
- Improved dashboard-generation system prompt for more reliable multi-widget layouts
- Evals harness (dogfooding): YAML suites under `tests/evals`, pytest runner, LLM matrix from `LLM_MODEL_DETAILS`, JudgeRule with execution metadata (tokens, iterations, per-tool durations), tag-based filtering, multi-turn support, SSE streaming, and per-turn completions/reasoning in failure reports

## Version 0.0.356 (April 13, 2026)
- Share dashboards / conversations with specific users or globally

## Version 0.0.356 (April 11, 2026)
- BOW for Excel - you can now have BOW inside your excel!
- PowerBI enhancements

## Version 0.0.355 (April 10, 2026)
- Show instruction usage and attribution per turn
- New sidebar in report page to show summary, dashboard and current agent
- New knowledge harness for agentic instruction suggestions
- Faster instructions management
- UI improvements across report and dashboard views
- RBAC: groups, roles, policies, per-data-source permissions, and connection/MCP tools authorization
- LDAP integration for enterprise authentication
- WhatsApp Cloud API integration
- Spider text-to-SQL benchmark eval driver
- Fix: make SMTP password optional in settings
- Added support for a .bowignore file when integrating a git account

## Version 0.0.354 (April 5, 2026)
- New Scheduled Tasks: set up recurring or scheduled tasks within reports
- New "Add to Dashboard" button to instantly add widgets to an artifact
- New "Polish" action for quick dashboard refinements
- Show recent queries and artifact shortcuts above the prompt box
- Improved dashboard generation speed and performance
- Improved agent filtering by prioritizing master tables for more reliable results
- Added sandbox support for better agentic code development
- Display abort status during tool execution

## Version 0.0.353 (March 30, 2026)
- feat: new a2a integration for timbr
- increase timeout in agent harness

## Version 0.0.351 (March 29, 2026)
- WAL mode for SQLite deployments and timeout settings for PostgreSQL
- Performance improvement for the main completion flow
- Add timing metrics across code gen / execution for agent execution traces 

## Version 0.0.350 (March 29, 2026)
- Add ability to integrate custom MCPs
- Add NetSuite native integration

## Version 0.0.349 (March 28, 2026)
- Performance improvements
- additional logging

## Version 0.0.348 (March 26, 2026)
- Improve Sybase integration and SQL Anywhere to use tds config

## Version 0.0.347 (March 25, 2026)
- Improve context compaction to include inspect_data and set a budget of 200k (overriden by known models if exist)
- Add agent indicator/icon to agent trace
- Add download as png button for charts
- Add more filters to reports page and advanced search

## Version 0.0.346 (March 24, 2026)
- Fix bug that images are sent in future completions
- Allow support for secret/access key in Bedrock LLM service

## Version 0.0.345 (March 24, 2026)
- Make test_connection and other data client utils async calls

## Version 0.0.344 (March 23, 2026)
- Fix artifact sandbox: download React development builds in vendor script
- Remove CDN fallbacks for airgapped deployments — missing vendored libs now fail loudly

## Version 0.0.343 (March 22, 2026)
- Set headers/handling for streaming in HTTP calls from front-end
- Improve context mgmt budgeting 
- Fork previous created reports

## Version 0.0.342 (March 22, 2026)
- Fix context bloat when designing dashboards
- Add full SCIM support
- Enhanced audit trail with more activities
- Expose OpenAPI swagger docs
- Improve animation and frontend look and feel when streaming messages
- Send PDF attachment when publishing a dashboard
- Add read_query tool
- Improve dashboard generation and editing
- BOW for Excel initial set up
- New: GPT-5.4 and GPT-5.4-mini native integration

## Version 0.0.341 (March 18, 2026)
- add opentelemetry

## Version 0.0.340 (March 18, 2026)
- create/edit artifact tool improvements

## Version 0.0.339 (March 17, 2026)
- Sybase connector to support owner schema
- Keep alive for long running MCP queries

## Version 0.0.338 (March 16, 2026)
- minor fixes and changes

## Version 0.0.337 (March 15, 2026)
- added support for MSSQL 2008 (ODBC 17)
- improve artifact generation (speed and reliability)
- added support for Sisense BI

## Version 0.0.336 (March 12, 2026)
- feat: notification service for sending emails — supports dashboard sharing, conversation sharing, and scheduled report delivery with optional PDF attachment

## Version 0.0.335 (March 9, 2026)
- fix: improve timbr semantic layer integration
- fix: llm usage chart to show both input and output

## Version 0.0.334 (March 8, 2026)
- feat: add support for snowflake semantic views
- fix: improve mssql integration to support schema
- fix: mcp improvements
- Add support for databricks multi-catalog discovery

## Version 0.0.332 (March 7, 2026)
- Improved MCP-Apps stability and compatibility with Claude
- Enhanced Databricks SQL connector reliability
- Increased OAuth token storage limits
- Added logging to LLM integrations
- Fix connectivity issues via MCP servers

## Version 0.0.330 (March 5, 2026)
- Pre-cache tiktoken encodings in Docker build for airgapped environments
- Added more logging

## Version 0.0.328 (March 5, 2026)
- fix: when gpt-5 is in model_id string, don't add temprature

## Version 0.0.327 (March 4, 2026)
- Allow skip verify_ssl for custom LLM endpoints
- Intrdouce native Bedrock integration, with IAM/API Key auth methods
- Support MCP-Apps! Now using the MCP in MCP-Apps compatible clients will render visualizations and dashboards
- Introducing Timbr AI beta integration

## Version 0.0.325 (March 3, 2026)
- Fix Alembic migration SSL error when using Aurora PostgreSQL with IAM authentication

# Version 0.0.324 (March 2, 2026)
- Default SMTP config
- Improve k8s helm to support custom certs when using Aurora DB as backend

### Version 0.0.322 (March 1, 2026)
- Support long oauth string columns for Entra
- Allow AWS Aurora PG with IAM as backend DB

## Version 0.0.320 (February 24, 2026)
- Improve table lookup
- Improve OAuth MCP integration

## Version 0.0.320 (February 22, 2026)
- Support deployment in airgapped systems
- Improve PowerBI integration
- Improve Thumbnail generatio for Artifacts


## Version 0.0.319 (February 22, 2026)
- Fixed edit connection "Test Connection" to validate new credentials instead of using saved ones
- Credentials in edit mode are now locked by default with a "Change" button to explicitly unlock
- Renamed "Domains" to "Data Agents" in connection detail modal

## Version 0.0.318 (February 22, 2026)
- Added Sybase SQL Anywhere data source connector (enterprise license required)
- Uses FreeTDS ODBC driver for TDS protocol connectivity on port 2638

## Version 0.0.316 (February 21, 2026)
- Added filters for low score agent executions in monitoring/diagnosis
- Enhanced file upload and completion context handling, and special support for images
- Pass images and screenshots to create_artifact tool

## Version 0.0.315 (February 19, 2026)
- Improved organization logo upload
- Power BI: one table per internal table, relationship support, cleaner SharePoint names
## Version 0.0.314 (February 18, 2026)
- Added Microsoft Fabric data source integration (Warehouse and Lakehouse SQL endpoints)
- Azure AD Service Principal authentication support for Fabric
- Added `read_artifact` tool and improved context engineering for designing dashboards

## Version 0.0.313 (February 16, 2026)
- Update license env variable and secret configuration in k8s and docker-compose

## Version 0.0.312 (February 14, 2026)
- Refactor sidebar to use nav config and proper active states
- Improved slides artifact generation 

## Version 0.0.311 (February 13, 2026)
- Multi-connection support: data sources can now have multiple connections
- Added PowerBI and Qlik (QVD) data source integrations (Enterprise)
- Configurable step retention per organization (Enterprise)
- Exclude shared conversations and published reports from step cleanup
- Connection icons shown when describing/inspecting tables
- Schema enrichment with metadata and column comments
- Data agents and example agent templates
- Delete connections support
- Artifact thumbnails
- Added filtering for reports by schedule to easily view reports based on their schedule settings
- Added domain filtering for monitoring diagnosis to filter by specific domains
- Added report thumbnail generation and preview cards on home page for quick visual reference
- Added support for Claude Opus 4.6 model

## Version 0.0.309 (February 4, 2026)
- Create artifact (dashboard/slides) tool is now available via MCP 
- Added support for Databricks SQL
- Add enterprise license management and audit log

## Version 0.0.308 (January 31, 2026)
- Instruction @mentions now only show published instructions from the main build
- Referenced instructions are automatically loaded into AI context when a parent instruction mentions them
- Schema index and full schema now display instruction count per table, guiding the planner to use `describe_tables` for business rules
- Updated MCP `get_context` tool to expose instruction count per table
- **Microsoft Teams Integration**: Full bot support for Teams channels and 1:1 chats
  - Send questions via @mention in channels or direct message the bot
  - Thread-based conversations with report reuse across replies
  - User verification flow with Adaptive Cards
  - Markdown tables, count results, and report links rendered natively in Teams
  - JWT signature verification for inbound webhooks
  - Teams setup UI in Settings > Integrations

## Version 0.0.307 (January 28, 2026)
- Separated code and queries for better UX
- Added created/approved by metadata for instructions

## Version 0.0.306 (January 26, 2026)
- **New Interactive Dashboards**: Dashboards are now generated as executable React/HTML code, enabling rich interactivity, custom styling, and dynamic visualizations
- **Visual Feedback**: Upload screenshots or images with your prompts to show the AI exactly what you want—perfect for requesting design tweaks or pointing out issues
- Dashboard validation now includes automatic screenshot capture, allowing the AI to visually verify the output before finalizing
- Added vision model support for OpenAI, Anthropic, and Google Gemini LLM providers

## Version 0.0.305 (January 24, 2026)
- **Rebuilt Dashboards**: Now fully AI-generated as executable code (React/HTML) with iterative refinement based on conversation history
- Fixed @ mention detection in prompt input (no longer triggers inside existing mentions)

## Version 0.0.304 (January 22, 2026)
- SQLite data source now available in production (previously dev-only)
- Security updates and dependency patches

## Version 0.0.303 (January 22, 2026)
- AI-suggested instructions now show persistent "Published" status with timestamp
- Added checkbox selection when publishing AI suggestions 
- Fixed AI builds not being linked to agent executions

## Version 0.0.302 (January 20, 2026)
- Rename Catalog to Queries
- Show chart and visualization in query page

## Version 0.0.301 (January 20, 2026)
- Support for local DuckDB databases via file:// or absolute path i.e /data/myduck.db
- Set global git repo management

## Version 0.0.300 (January 19, 2026)
- **Slack Integration Enhancements**
  - Thread-based responses: replies now appear in threads instead of separate messages
  - Each thread corresponds to a single report for better conversation continuity
  - Added support for @mentions in channels (in addition to DMs)
  - Visual feedback via emoji reactions: 👀 when processing, ✅ when complete
  - Data source access control: channel mentions query only public data sources, while DMs include private data sources the user has access to

## Version 0.0.298 (January 18, 2026)
- Added guardrails around code execution
- Removed code validation flag, as it's now deterministic and built-in 

# Version 0.0.297 (January 18, 2026)
- Introducing: Training Mode
  - A dedicated mode for documenting and managing your data domain knowledge
  - Explore schemas, inspect data, and create instructions to guide AI behavior
  - New tools: `create_instruction` and `edit_instruction` for real-time instruction management
  - Instructions are versioned and tracked in draft builds until finalized
- Improve DuckDB system prormpt
- HBD!

## Version 0.0.296 (January 12, 2026)
- Added PostHog integration for analytics
- Fix Dockerfile

## Version 0.0.294 (January 12, 2026)
- improve streaming performance
- support heatmap charts
- block sending prompts if no llm or data source/file were set
- improve conversation layout for mobile presentation
- add delete connection

## Version 0.0.293 (January 10, 2026)
- Fix tables page not showing all tables when navigating between pages

## Version 0.0.292 (January 9, 2026)
- Fix demo data sources not loading in Docker container

## Version 0.0.291 (January 6, 2026)
- Improve streaming for final_message
- Fix multi bar chart rendering bug 

## Version 0.0.290 (January 1, 2026)
- Happy new year!
- Connections and data sources are now decoupled. You can attach multiple data sources to a single connection, each with its own tables, instructions, and evals. This brings much greater flexibility, reliability, and organization to your workspace.
- New: Context Selector – easily control which data sources are currently active throughout the application.
- Added ability to share report conversations with others
- Clarify tool and prompt optimizations

## Version 0.0.288 (December 26, 2025)
- UI improvements: eval, build ID
- Added modal to manage test suites
- Added new MCP tools: list, create, and delete instructions

## Version 0.0.286 (December 25, 2025)
- Auto suggest instructions if user provided negative feedback to an answer
- Improve auto-detect uvicorn workers

## Version 0.0.284 (December 23, 2025)
- Git providers: Now support Personal Access Token (PAT) authentication for seamless integration.
- You can now create pull requests and branches for build (instruction versions) directly from the interface.
- Each build now includes integration tests and eval runs to ensure greater reliability and code quality.
- Simplified instruction status life cycle and integrating to buid statuses
- UI/UX upgrades: Enhanced workflows for adding instructions and reviewing builds, making navigation and use smoother.
- Code clean ups and tests

## Version 0.0.282 (December 22, 2025)
- Launched instruction build/versioning system: every instruction update creates a new version, with point-in-time builds (snapshots), approval workflow, diff, and rollback.
- All instructions now tied to builds; `is_main` build sets active instruction set for org, with full history & audit.
- Added `/builds` API: get builds, build diffs, rollback, and detailed version/content lineage for every instruction.
- Test/Eval runs can select which build to use.
- Exposed top-k instructions retrieval API.
- Extensive automated E2E test coverage for build/version/rollback/git flows.

## Version 0.0.280 (December 19, 2025)
- Context and instructions are now unified
- Instructions now show detailed usage statistics
- New rules for instruction application: always apply, or smart based on relevance/search
- Instructions table redesigned—now with filters, git-sourced instructions, and other enhancements
- Improved create/edit instruction workflow with a refreshed design
- Expanded and updated automated end-to-end tests

## Version 0.0.279 (December 17, 2025)
- Added **MCP Server** for integration with Claude, Cursor, and other MCP clients
- Available tools: `create_report`, `get_context`, `inspect_data`, `create_data`
- MCP sessions are fully tracked in reports with tool executions and visualizations
- Added per-user API keys for MCP and external integrations

## Version 0.0.278 (December 15, 2025)
- Enhancing MongoDB integration to support Atlas/SRV connections
- Add more triggers for autogenerate suggestions 
- UI improvements/fixes

## Version 0.0.277 (December 14, 2025)
- Frontend tests (playwright) and CI/CD improvements

## Version 0.0.274 (December 12, 2025)
- Added support for GPT-5.2 model
- Enhanced the describe entity tool for better usability and accuracy
- Fixed a user authentication bug affecting specific environments

## Version 0.0.271 (December 10, 2025)
- Describe entity from catalog - new tool!
- Remove forgot password/etc when SMTP is not available

## Version 0.0.270 (December 10, 2025)

- bug fixes, performance and reliability

## Version 0.0.269 (December 10, 2025)
- Performance and speed

## Version 0.0.268 (December 9, 2025)
- Speed and readme

## Version 0.0.266 (December 8, 2025)
- Added a new **Inspect Data** tool for quickly examining the structure and sample content of a dataset and preview data before generating insights or diagnosing issues
- Docker Compose now bundled for both development and production environments
- Added sample databases to assist onboarding and demos
- Enhanced overall system reliability and robustness

## Version 0.0.265 (December 7, 2025)
- Bug fixes

## Version 0.0.264 (December 6, 2025)
- Enhanced file management and analysis capabilities (supports xls, csv, and pdf files)
- Improved MariaDB improvements
- Add support for loading up to 60K tables when connecting data sources
- Added automated tests for postgres database

## Version 0.0.263 (December 4, 2025)
- System prompt improvements and a new section for analytical standards
- Improvements to custom LLM integration (set default/small default models)
- Data source onboarding improvement

## Version 0.0.262 (December 2, 2025)
- Added data source integration to MongoDB
- Added native support for Custom LLM endpoints (openai compatible)
- Added support for Claude Opus 4.5

## Version 0.0.261 (December 2, 2025)
- Bias partitions in bigquery

## Version 0.0.260 (December 2, 2025)
- Dependencies updates
- Improve instructions list modal 

## Version 0.0.259 (December 1, 2025)
- Introducing Filters in dashboards
- Performance improvements, page loads, indices, reliability, and more
- Improved resources selector in context page (toggle between chunks/files, index status info, and more)
- UI enhancements


## Version 0.0.258 (December 1, 2025)
- Increase anthropic max tokens to 32k
- Impove behavior of reindexing (do not auto-add)

## Version 0.0.257 (November 30, 2025)
- Added Azure Data Explorer data source (thanks @licanhua)
- Improved BigQuery system prompt to consider special syntax guidelines when generating code

## Version 0.0.256 (November 29, 2025)
- Improved visualization features
- Enhanced dashboard creation workflow
- Suggestions now cover more user actions, such as corrections, querying the same tables, and sharing code
- Expanded instruction categories for system, dashboard, and visualizations
- UI improvements for agent trace, observations, and reduced visualization flicker
- Improved data source onboarding and test connections
- Added integration tests for LLMs and popular data sources

## Version 0.0.255 (November 27, 2025)
- Extended user token validity to one week, reducing the need for frequent logins
- Improved evaluation (Evals) features for more robust and insightful testing
- Added support for anonymous MySQL connections


## Version 0.0.254 (Noveber 25, 2025)
- Fix azure llm integration
- Improve mysql authentication 

## Version 0.0.253 (November 24, 2025)
- Gemini 3 Pro Preview added!

## Version 0.0.252 (November 22, 2025)
- Implemented tracking of LLM usage and associated costs in the console dashboard
- Enhanced metadata resource handling:
  - Remove objects no longer found during reindexing
  - Newly discovered objects are no longer auto-activated by default
- Introduced SQLite integration (for testing and development), and expanded test coverage for git repositories, metadata resources, and more
- Improved the process for deleting data sources
- Added bulk archive functionality for reports and revamped the main reports index page

## Version 0.0.251 (November 20, 2025)
- Data sources deletion

## Version 0.0.250 (November 19, 2025)
- Add context estimator when writing prompts

## Version 0.0.249 (November 19, 2025)
- Pinot get tables to use user:pass when creating the HTTP request

## Version 0.0.248 (November 18, 2025)
- Resolve flickering in the Reasoning section and enhance the reliability of data source deletion and modal overlays
- Improve stability and robustness of table auto-activation and deactivation

## Version 0.0.247 (November 17, 2025)
- Instruction labels added for more effective categorization and management
- Instructions can now be auto-enhanced with AI suggestions
- Message display now clearly distinguishes between user and agent responses
- Trace modal correctly navigates to the selected completion ID within the reports page

## Version 0.0.246 (November 16, 2025)
- Snowflake keypair auth
- Repair migrations

## Version 0.0.245 (November 16, 2025)
- Repair migrations

## Version 0.0.244 (November 15, 2025)
- Updating dependencies

## Version 0.0.243 (November 15, 2025)
- Fixing a couple of bugs and renaming release notes to CHANGELOG

## Version 0.0.242 (November 14, 2025)
- Enhanced markdown parser for better handling of complex formatting and edge cases
- Added support for Dataform projects and introduced SQLX file parsing, enriching contextual metadata for queries and models
- Integrated GPT-5.1 as an available LLM by default
- Improved metadata indexing service with additional guardrails for git repository management and error management
- Upgraded user interface for reports and tables

## Version 0.0.241 (November 14, 2025)
- Optimize datbase migrations to include report_type
- Wrap maintenance job with guardrails

## Version 0.0.240 (November 13, 2025)
- Introducing Evals! You can now create and run custom sets of tests on demand to assess system performance. Define your own test cases and assertions, such as:
  - User prompts triggering create_data on table1 and table2
  - Validating that specific data columns (e.g., a, b, c) are present
  - Using custom LLM Judge prompts to automatically determine pass/fail outcomes
- Added the ability to adjust the sample k size for schema tables and metadata resources
- Improved the data source pages for a faster, smoother experience, including enhanced loading indicators and improved item removal
- Unused steps are now auto-deleted after 14 days. You can restore them anytime by rerunning the code.

## Version 0.0.236 (November 13, 2025)
- Added sorting and filtering capabilities to the table selector
- Reduced logging verbosity in production environments
- Enforced strict limits on context section sizes

## Version 0.0.235 (November 12, 2025)
- Added ability to select and deselect items in table and metadata resource selectors
- Enhanced BigQuery integration to allow connections to multiple datasets
- Enforced organization-level uniqueness for data source and LLM provider names
- Allow service json for BigQuery required user auth mode

## Version 0.0.233 (November 11, 2025)
- Improved instructions visibility in prompts' context
- Introduced an "Analysis Panel" for admins when creating or approving instructions:
  - Impact Score Estimation: Evaluate how the new instruction relates to existing prompts and user questions
  - Related Instructions: Identify potential redundancy or conflicts with other instructions
  - Related Metadata Resources: Review if the instruction overlaps or conflicts with current enriched context (such as dbt, markdown, etc.)

## Version 0.0.232 (November 10, 2025)
- Introduced default small models: you can now designate a default "small" model for back-office operations such as evals, judge tasks, instruction generation, and more
- User feedback (thumbs up/down) is now attributed at the table level

## Version 0.0.231 (November 8, 2025)
- Enhanced the UI for agentic retrieval and search for greater clarity and usability
- Refined the agent head prompt to more effectively leverage and guide the use of search tools
- Improved the agent trace user interface for better readability and interaction

## Version 0.0.230 (November 6, 2025)
- Introduced a new create_data tool that is more robust, reliable and accurate data generation
- Enhanced code generation for more accurate and robust SQL and Python outputs
- Improved chart visualizations for clearer and more informative data presentation
- Added new data source integration support: Apache Pinot and Oracle DB
- Table browsing now displays detailed statistics, including usage frequency, scoring, and feedback metrics
- Launched the new `read_resources` tool for intelligent, on-demand searching across all metadata resources
- Added successful executed queries in the same tables for when agent is generating code


## Version 0.0.220 (November 4, 2025)
- Added BigQuery support for `maximum_bytes_billed` for cost guardrails and support for `use_query_cache`
- Improved main AI loop with additional observations from sub-agent create data (code, errors, etc)
- Improved UI for list of instrusctions modal - pagination, visibility, etc

## Version 0.0.219 (November 3, 2025)
- Improved table discovery and retrieval in main agent loop
- Introduced describe_tables tool for better data modeling, with light UI signaling
- Reduced the main agent's context footprint by 5x, significantly faster and leaner
- The create data sub-agent now receives a provided list of tables instead of inferring the data model itself

## Version 0.0.218 (November 1, 2025)
- Fixed issue where the data source form was not fully rendered in the onboarding screen
- Fixed issue where Claude outputs a Python code fence before the actual code

## Version 0.0.217 (November 1, 2025)
- Basic telemetry (configurable in bow-config)

## Version 0.0.215 (October 31, 2025)
- Support multi schema for Postgres client

## Version 0.0.214 (October 30, 2025)
- Support multi-db connection for ClickHouse

## Version 0.0.213 (October 28, 2025)
- Clickhouse fix
- Better rendering of booleans in connection form

## Version 0.0.212 (October 20, 2025)
- Integrate Mentions component and enhance prompt capabilities
- Implement mentions context integration in tools and agents
- Released: Catalog feature for efficient management and discovery of models, metrics, visualizations, and queries. Enables reusable components and enhances AI analyst intelligence
- Fix yarn cache issue in docker image

## Version 0.0.206 (October 19, 2025)
- Bug fix reloading tables in schema

## Version 0.0.205 (October 17, 2025)
- Added support for multiple schemas in Snowflake
- Added `MSSQL` driver into Dockerfile 

## Version 0.0.204 (October 16, 2025)
- Fixed permission issue in Docker when uploading files
- Fixed instructions not showing creator in instruction list

## Version 0.0.203 (October 12, 2025)
- Enhanced the chat interaction and conversation flow with the AI agent
  - Improved prompt capabilities by auto setting thinking levels
  - Enhanced message context with processed data and answer metadata for better LLM interactions
- Optimized CI/CD workflows by integrating GitHub Release automation

## Version 0.0.202 (October 8th, 2025)
- Added DuckDB support for object store files (aws, gcs, azure)
- Added Claude Sonnet 4.5 support

## Version 0.0.200 (September 27, 2025)
- Enhanced data source setup experience for new users
- Redesigned user interface for data source management
- Introduced "require user authentication" option for data sources
- Sample questions for data sources is now customizable
- Added to organizations ability to set judge, autogen instructions and code editing as enabled/disabled
- Added a bunch of AGENTS.md files throughout the repo for faster and better coding

## Version 0.0.199 (September 20, 2025)
- Redesigned application onboarding experience
- Implemented automatic instruction suggestions throughout the onboarding process
- Added support to Tableau as a data source
- Some general updates, bug fixes and new tests and sentry removal

## Version 0.0.198 (September 17, 2025)
- Adding login with OpenID Connect (Okta, etc)
- Updating Helm to allow oidc params and auth mode (hybrid, local or sso)
- Touch up to signin/signup screens
- Fix docker image to include client for openssh

## Version 0.0.197 (September 15, 2025)
- Introduced Tableau data source integration: TDS files can now be imported to enhance contextual information for data sources
- Deprecated AI Rules feature at the data source level, consolidating rule management into the centralized instruction system
- Added support for Google Gemini LLM
- Added verbosity to git integration
- Squashed bugs and improved overall usability


## Version 0.0.196 (September 14, 2025)
- Added inline code editor for queries with full execution capabilities: users can now edit query code, preview data results, visualize outputs, and save changes directly within the interface
- Added widget customization controls for labels, titles, and styling
- Rebuilt query/visualization engine for improved scalability
- Improved dashboard layout, reactivness and synchronization to other visualizations
- Enhanced backend architecture and data modeling to support query versioning and multi-visualization relations
- Added ability to test LLM connection before saving as a new provider

## Version 0.0.195 (September 10, 2025)
- Introducing Deep Analysis: Users can now change from Chat mode to Deep Analytics for doing a more comprehensive open ended analytics research to identify root cause, anomalies, opportunities, and more!
- New Prompt box for both home/report page, including customizing LLM per prompt
- Roles with console/monitoring access can now view the full agent loop trace inside the report chat

## Version 0.0.194 (September 9, 2025)
- **Enhanced Dashboards**
  - Improved dashboard creation, allowing more control on styles and the new dashboards look amazing!
  - User can now select themes (default, retro, hacker, or research)
- Added the answer question tool, allowing agent to search across schema, resources, and other pieces context to come up with the answer
- Improvements to Slack bot integration
- Enhancements around: cron visibility, excel files, and sharing

## Version 0.0.193 (September 6, 2025)
- Introduced automatic instruction suggestion system to enhance AI decision-making and performance. The system generates suggestions triggered by:
  - User clarifications regarding terms, facts, or metrics
  - AI successfully resolving data generation code after encountering multiple failures
- All generated suggestions are stored globally and require administrative review and approval before implementation
- Improved main AI agent planner prompt
- Redesigned and expanded the navigation menu, elevating monitoring and instructions to prominent first-class menu items
- Bug fixes and enhancements

## Version 0.0.192
- Fixed file upload functionality within Docker container environment
- Resolved issues with report rerunning capabilities
- Reduced database logging output to only display warnings and errors

## Version 0.0.190 (August 31, 2025)
- Launched Agent 2.0, a comprehensive redesign of the backend agentic architecture
  - Implements ReAct methodology with single-tool execution per planning cycle
  - Enhanced tool registry featuring comprehensive tracking and governance capabilities
  - Added clarify tool for detecting user queries with undefined metrics/measures or ambiguous requirements
  - Improved error handling, tool schema validation, and enhanced reliability throughout agent execution
  - Comprehensive tracking system for agent executions, tool usage, and AI decision-making processes
- Released Context Management 1.0, providing robust and reliable context tracking for both warm and cold AI interactions
  - Complete monitoring of context utilization patterns
  - Streamlined interface for context construction and management during agent operations
- Enhanced compatibility with LLMs that generate prefix/postfix formatting symbols such as json/``` markers
- Redesigned streaming architecture with server-sent events (SSE) implementation for real-time user prompt processing
- Enhanced admin interface for monitoring agent execution flows and tracking user request patterns
- Introduced new analytics visualization in console dashboard displaying metrics for data request creation (user-initiated), AI clarification requests, and additional operational insights
- Added automated testing for the system
- As this change was signifcant, old reports (in version prior 0.0.190) will be set as read-only.
- Introduced customizable branding and AI identity features, allowing organizations to upload their own logos, remove Bow attribution, and personalize their AI assistant's identity


## Version 0.0.189 (August 25, 2025)
- Enhanced table usage analytics with comprehensive success/failure tracking, performance scoring, and intelligent usage pattern recognition
- Implemented automated TableStats model to capture query performance metrics, execution outcomes, and user satisfaction data in real-time
- Advanced code generation now leverages historical success patterns and proven code snippets, significantly improving accuracy and reliability
- Upgraded AI planner with feedback-driven decision algorithms that incorporate table performance scores and usage data for continuous self-improvement
- Added weighted performance/feedback scoring based on user role (admin vs. rest)
- Added tests covering llm providers, azure backend, and console metrics

## Version 0.0.188 (August 23, 2025)
- Enhanced streaming reliability for data models and query results in chat interface
- Strengthened completion termination handling with comprehensive SIGKILL support across all agent lifecycle stages
- Introduced custom base URL configuration for OpenAI provider deployments
- Resolved console metrics and usage data functionality issues
- Corrected admin permissions to allow deletion (not just archival/rejection) of suggested instructions


## Version 0.0.186 (August 19, 2025)
- Enhanced instructions functionality with support for referencing dbt models, tables and other metadata resources
- Updated data source section with improved views of dbt and other metadata resources
- Fixed various bugs and enhanced overall usability

## Version 0.0.181 (August 10, 2025)
- Added data source visibility controls - admins can now set data sources as public or private within organizations and manage granular access permissions through user memberships
- Improved interface and user experience with differentiated views and controls for administrators versus regular users in the data source management area
- Integrated OpenAI's latest GPT-5 language model into the platform
- Updated Docker image to use Ubuntu base with latest security patches
- Updated Python package dependencies to latest stable versions
- Implemented container vulnerability scanning using Trivy in CI/CD pipeline

## Version 0.0.180 (August 6, 2025)
- Enhanced security by updating Dockerfile with latest vulnerability patches
- Integrated Claude 4 Sonnet and Opus language models
- Implemented full support for Vertica database connectivity and querying
- Added capability to incorporate markdown files from git repositories to enhance data sources with contextual information
- Added support for Azure OpenAI and custom model endpoints
- Added support for AWS Redshift database connectivity

## Version 0.0.177 (July 30, 2025)
- Added comprehensive admin console with three main sections: Explore, Diagnose, and Instructions management
- **Explore**: Organization analytics dashboard with real-time metrics, activity charts, performance tracking, table usage analysis, table joins heatmap, failed queries overview, recent instructions, top users, and prompt type analytics
- **Diagnose**: Advanced troubleshooting interface featuring failed query tracking, negative feedback analysis, instructions effectiveness scoring, detailed trace debugging, and issue categorization with actionable insights
- **Instructions**: Centralized instruction management system with search and filtering capabilities, add/edit functionality, data source associations, and user permission controls
- Added LLM Judge system for automated quality assessment - scores instruction effectiveness and context relevance on a 1-5 scale, evaluates AI response quality against user intent, and provides detailed reasoning for continuous system improvement

## Version 0.0.176 (July 26, 2025)
- Added ability to provide detailed feedback messages when submitting negative feedback on AI completions
- Improved reports main page UI

## Version 0.0.175 (July 26, 2025)
- Added ability for users to suggest new instructions and view published instructions
- Added workflow for admins and privileged users to review, approve, or reject suggested instructions
- Enhanced instruction management with data source associations - instructions can now be set globally or scoped to specific data sources
- Added visibility controls allowing admins to hide certain instructions from unprivileged users

## Version 0.0.174 (July 23rd, 2025)
- Filters and pagination for reports
- Reports are now invisible for other users when not published

## Version 0.0.172 (July 17th, 2025)
- Slack integration! Now admins can integrate their Slack organization account and have users converse with bow via slack. Includes user-level authorization, formatting, charts, and tables
- LookML support for git integration indexing
- Download steps data as CSV is now available in UI
- Added *Instructions*: add custom rules and instructions for LLM calls

## Version 0.0.166 (July 13th, 2025)
- Resolved membership invitation handling for closed deployments with OAuth authentication
- Corrected query count calculation in admin dashboard metrics

## Version 0.0.165 (July 7th, 2025)
- Added admin dashboard with usage analytics, query history tracking, and LLM feedback collection
- Implemented secure password recovery workflow with email verification
- Enhanced Kubernetes deployment configuration with expanded Helm chart coverage and options

## Version 0.0.164 (April 24th, 2025)

- Refactored dashboard visualization capabilities:
  - Improved chart rendering performance and responsiveness
  - Enhanced data handling for large datasets
  - Added better error handling and validation
  - Streamlined chart configuration options
- Fixed candlestick chart bug where single stock data was not properly displayed when no ticker field was present
- Added "File" top level navigation item. You can now see all files uploaded in the org
- You can now mention files outside of the report
- Support older version of Excel (97-03)

## Version 0.0.163 (April 21, 2025)

- Added new charts: area, map, treemap, heatmap, candletick, and more
- Better experience for charts to handle zoom, resize and overall better rendering

## Version 0.0.162 (April 16, 2025)

- Added ability to stop AI generation mid-completion with a graceful shutdown option
- Enhanced application startup reliability with automatic database connection retries
- Moved configuration management to server-side, enabling centralized client configuration
- Introduced support for deploying the application on Kubernetes clusters using Helm charts

## Version 0.0.161 (April 14, 2025)

- Added support to OpenAI GPT-4.1 model series

## Version 0.0.160 (April 12, 2025)

- Enhanced AI reasoning with ReAct framework and advanced planning capabilities
- Added upvote/downvote system for users to provide feedback on AI responses
- Added detailed reasoning explanations for AI responses in both UI and backend
- Improved Completion API to support synchronous jobs and return multiple completions
- Added OpenAPI support for global authentication and organization ID handling
- Enhanced organization settings and key management system
- Added visual source tracing in data modeling interface


## Version 0.0.155 (March 30, 2025)

- Added code validation for generated code
- Added safeguards for planner and coder agents
- Enabled code review for user's own code
- Fixed memory bug
- Added reasoning for planner agent
- Added data preview for LLM to achieve ReAct like flow with code generation
- Added organization settings to control AI features (specific agent skills) and additional settings (LLM viewing data, etc)
- Added df summary for tables
- Refactored code execution to be more robust and handle edge cases better

## Version 0.0.154 (March 24, 2025)

- Added advanced logging infrastructure
- Added e2e tests infrastructure and created first e2e test for user onboarding
- Improved ci/cd to run tests before building image

## Version 0.0.153 (March 22, 2025)

- Added support with dbt (via git repo) models and metrics
- Added context building for dbt models
- Added token usage to plan
- Added x-ray view for completions for admin roles

## Version 0.0.152 (March 16, 2025)

- Added AWS Athena integration
- Fixed bug when generating data source items
- Fixed bug when deleting data sources

## Version 0.0.151 (February 25, 2025)

- Added Claude 3.7 Sonnet to LLM models
- Added sync provider with latest models

## Version 0.0.15 (February 24, 2025)

- Added active toggle to data source tables to hide from context
- Fixed bug when generating data source items
- Add top bar to index page when no LLMs are available

## Version 0.0.14 (January 3, 2025)

- Added basic self-hosting support
- Added printing in code gen for better healing
- Improve answering agent and planner agent
- Replaced highcharts with ECharts
- Added intercom
- Various fixes and improvements

## Version 0.0.13 (December 26, 2024)

- Added prompt guidelines 
- Fixed modify, creation of widgets
- Fix proxy in nuxt/fastapi 
- Improved agents: dashboard, data model, chart, and prompt
- Added email validation for signups
- Dockerized the application
- Kubernetesized the application

## Version 0.0.12 (December 13, 2024)

- Added functionality to rerun dashboard steps, including cron support with configurable intervals
- Enabled automated LLM-generated summaries, starters, and reports for connected data sources
- Integrated Google Sign-In for seamless user authentication
- Added support for nginx reverse proxy
- Redesigned the home page for improved usability
- Added `bow-llm`, an abstracted LLM provider to set as the default
- Enhanced error handling with interactive toasts for better feedback
- Improved agent capabilities for code generation with better data source context and refined JSON parsing
- Enabled dynamic modifications to agent plans
- Resolved the "thinking bug"
- Made LLM provider presets uneditable
- Fixed WebSocket functionality in production
- Completed end-to-end tests for completions and data sources

## Version 0.0.11 (December 5, 2024)

- Completed integrations for Presto, Salesforce, and Google Analytics
- Added support to CRUD model providers and LLM models
- Added Claude AI model support
- Implemented data source credential security
- Enhanced agent capabilities:
  - Added clarification questions feature
  - Fixed dashboard layout generation
  - Fixed chart parameter rendering
  - Improved data model modifications
- UI Improvements:
  - Fixed report title updates
  - Resolved copy-paste styling issues in prompt box
  - Completed memberships interface
  - Enhanced mention component
- Infrastructure updates:
  - Added configuration file support
  - Removed Excel special routes
  - Cleaned up Nuxt from git repository
  - Fixed default menu data source association
  - Removed unique organization name requirement

## Version 0.0.10 (November 28, 2024)

- Edge left menu is now scrollable.  
- Fixed logo scaling issue in Edge browser.  
- Added schema browser for data sources.  
- Enabled manual test connection for data sources.  
- Converted data source list in prompts to a dictionary for better position handling.  
- Added Markdown support for completions in both agent and UI.  
- MySQL, BigQuery, Snowflake, MariaDB, and ClickHouse integrations are complete.  
- Initial scaffold for service type data sources
- Fixed `_build_schemas_context` to run only once during agent initialization.  
- Improved data source error messages.  
- Only active data sources are now displayed.  
- Data sources failing test connection are automatically set to inactive.  
- Introduced a service-type architecture for data source handling in code generation.  
- Permissions module completed.  
- Public dashboard completed.
