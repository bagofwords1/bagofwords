# Feedback Loop — organization branding in dashboards

**Status: IMPLEMENTED and VERIFIED (2026-12-19).** Loop A is deterministic
(pytest + a real-Chromium runtime test). Loop B asked the real agent
(Claude Haiku 5.5) for eleven dashboards through the UI, under two brands, in
English and Hebrew, and read the result back from the stored code and from
inside the rendered frame. Loop C covers the dashboards that must not change.

The claim validated here: once an admin turns on **Use this branding in
dashboards**, every *new* dashboard carries the organization's accent,
appearance, page colour, corners, fonts and logo — in the app, on a shared
link, in the thumbnail, the PDF and the HTML export — while dashboards that
already exist, and every dashboard of an organization that leaves the switch
off, render exactly as before. Design: "Dashboards" in
`docs/design/org-branding.md`. Follows `2026-12-18-org-branding.md`.

The demo brand is made up — "Goji Holdings". No image is committed; the
logos used below were drawn at run time.

## The change

| Piece | Where |
|---|---|
| `apply_to_artifacts` on the theme (default off) | `backend/app/schemas/org_theme_schema.py`, `backend/app/services/org_theme_service.py` |
| The brand line: what it holds, where it goes, what a rebuild keeps; the planner/tool note | `backend/app/services/artifact_brand.py` |
| Stamping new pages; the note to the model | `backend/app/ai/tools/implementations/create_artifact.py`, `backend/app/ai/tools/mcp/create_artifact.py`, `backend/app/ai/agent_v2.py`, `backend/app/ai/agents/planner/prompt_builder_v3.py` |
| Public logo route; the logo as a data URI for offline hosts | `backend/app/routes/branding.py`, `backend/app/services/artifact_payload.py`, `backend/app/services/thumbnail_service.py` |
| `setBrand`, `OrgLogo`, fixed light appearance, brand fonts | `frontend/public/libs/artifact-globals.js`, `artifact-ui-v1.js`, `frontend/utils/artifactIframe.ts`, `frontend/public/mcp-artifact-app.html`, `scripts/download-vendor-libs.sh` |
| The switch on Settings → Branding, 10 locales | `frontend/pages/settings/branding.vue`, `locales/*.json` |

## Loop A — deterministic

```bash
cd backend && export TESTING=true ENVIRONMENT=production
uv run pytest tests/unit/test_artifact_brand.py tests/unit/test_org_theme.py \
  tests/e2e/test_organization_theme.py -m "e2e or not e2e" --db=sqlite -q
cd ../frontend && bash ../scripts/download-vendor-libs.sh public/libs   # once
node tests/unit/artifactBrand.mjs && node --test tests/unit/brandTheme.mjs
```

Observed: backend `106 passed`; `artifactBrand: OK (14 groups)`;
`brandTheme` `18 pass`.

What they pin down:

- **Backend** — no brand unless the switch is on; the line is one statement
  of sorted JSON that cannot close its `<script>`; it goes inside the page's
  babel script and nowhere else; a page that already calls `setBrand`
  (including `setBrand(null)`) is left as written; a new page gets today's
  brand, a rebuild keeps the line of the page it replaces or the lack of
  one, whatever today's brand is; the model is told what the brand decides
  and how to turn it down; the logo route serves the current logo to any
  origin and answers 404 for anything else (no logo, unknown or malformed
  id).
- **Runtime, in Chromium** — a page with no brand line is unchanged; the
  brand decides accent, page, corners and both font faces; `setBrand` and
  `setTheme` give the same page in either order; the chart palette leads
  with the accent and keeps eight distinct colours, none of which reads as
  the accent again; an author's `setTheme` override wins; `setBrand(null)`
  declines; an older-runtime page ignores the call; a fixed light brand
  stays light under a dark host; six accents × light and dark all reach 3:1
  against page and card; each of the six fonts loads for Hebrew and Latin
  text; the logo gets a contrasting plate exactly when it would vanish
  (light on light, dark on dark) and not otherwise; exactly one logo is
  drawn, an author-placed one replaces the automatic one, and a broken image
  shows nothing.

Mutation checks, each caught by a failing test: a rebuild taking today's
brand; stamping over a page that declined; applying the brand to
older-runtime pages; applying it after the author's overrides.

## Loop B — the real agent, through the UI

Stack: `tools/agent/boot_stack.sh`, an Anthropic provider with **Claude
Haiku 5.5** as the default model, the demo music-store data source.

```bash
node tools/agent/branding_dashboard_live.mjs <out-dir> --name gold-sales \
  --prompt "Build a dashboard of music sales: total revenue, monthly revenue trend, and revenue by genre."
```

The script signs in, types the prompt into the composer, waits for the run,
opens the dashboard and writes a screenshot of the page, a screenshot of the
dashboard, and a JSON file of facts read from inside the frame (brand,
theme, colours, fonts actually used, logo). `--report <id>` asks a follow-up
in an existing report, or with `--prompt -` only captures it.

| # | Brand in force | Asked for | Stored code starts with | Read from the rendered frame |
|---|---|---|---|---|
| 1 | Dark, gold `#c9a46b` on `#0b0b0d`, Heebo + Frank Ruhl Libre, round, light logo | KPIs, monthly trend, revenue by genre | `setBrand({…gold…})`, `setTheme("ledger")` | dark, page `#0b0b0d`, accent and lead series `#c9a46b`, both fonts loaded, logo shown, no plate |
| 2 | same | Hebrew: multi-series line by genre + top-artists table | same | Hebrew headings in Frank Ruhl Libre, body in Heebo, right-to-left, logo on the left |
| 3 | same | bars by country, donut by media type, customers table | `setBrand({…gold…})`, `setTheme("atelier")` | gold bars and donut lead, table follows the dark page |
| 4 | Light, teal `#0f766e`, Rubik, sharp, dark logo | KPIs, stacked bars by genre, area chart | `setBrand({…teal…})`, `setTheme("ledger")` | light, accent `#0f766e`, Rubik for body and headings, 8px corners, logo shown, no plate |
| 5 | same | Hebrew: bars by country + pie by media type | same | as 4, right-to-left |
| 6 | same | "Don't use our company branding … dark with a hot pink accent" | `setBrand(null)`, `setTheme("graphite", {mode:"dark", accent:"#ff1493", …})` | no brand, no logo, dark, pink |
| 7 | same | follow-up on 4: "Add a KPI for the average invoice value" | version 2 keeps the teal line | third KPI added, look unchanged |
| 8 | teal brand, **light** logo uploaded | capture 4 again | — | logo on a dark plate |
| 9 | teal brand, **dark** logo | capture 3 again (a gold, dark dashboard) | — | still gold — it keeps the brand it was built with — logo on a white plate |
| 10 | switch **off** | KPI + bars by genre | `setTheme("ledger")`, no brand line | no brand, stock fonts, no logo |
| 11 | switch on | outside agent, MCP `create_artifact` with its own code, new report | `setBrand({…gold…})` | — |

Exports of 3 and 4: the standalone HTML file, opened with the network off,
loads the brand fonts and the logo from inside the file (no failed
requests); the PDF embeds the brand font and shows the logo.

Settings → Branding itself: `node tools/agent/branding_ui.mjs <out-dir>`
now also checks that the switch is off by default, turns on, and is saved
(139 checks, all pass).

### Defects the loop found, and their fixes

- **A dark logo on a dark page got a dark plate.** The plate was chosen
  against the page, not the logo. It now contrasts with the logo; the
  runtime test asserts the plate's colour.
- **Six series, two of them gold.** Dropping the theme colours that read as
  the accent left five; the sixth series wrapped round to the accent. The
  palette now keeps its length (run 2 was built before the fix).
- **Declining the brand took the model two builds** (run 6, first attempt):
  it built with the brand, then removed the line. It is now told that
  `setBrand(null)` is how to decline, and does it in one.
- **A coloured logo was treated as "dark"** and plated on a dark page where
  it was perfectly visible. The rule is now measured contrast against the
  page.

## Loop C — what must not change

- A dashboard seeded before this work (older runtime, Hebrew): captured with
  the switch on — no brand, theme `legacy`, white page, stock blue, no logo.
- The same dashboard **edited by the agent with the switch on** ("add a
  total revenue KPI"): version 2 has no brand line and renders as version 1
  did.
- The runtime test's first group renders a page with no brand line and
  compares it with the values the stock theme has always produced.
- A full run of `frontend/tests/unit/*.mjs` fails the same files on this
  branch as on its base in this sandbox (they need a hostname the sandbox
  cannot resolve); none is specific to this change.

## Not covered

- Slides and documents, and emails, do not follow the brand.
- The live runs used one model. The stamp is applied by the tool, not the
  model, so the brand line does not depend on it; how well a model *designs
  around* the brand (run 6) does.
- A new dashboard asked for inside a report that already has one is treated
  by the tool as a rebuild and follows that report's dashboard — by design,
  but worth knowing when testing in an old report.
