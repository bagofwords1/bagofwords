# Feedback loop: Qlik and Tableau files as readable files

Request: BI app files should be readable like any other document, not imported
as instructions. That covers Qlik Sense apps (`.qvf`) and Tableau files (`.tds`,
`.tdsx`, `.twb`, `.twbx`). `read_file`, `grep_files` and `search_files` must
work on them wherever they live: chat uploads, network_dir, the object stores,
and the QVD connector. The QVD connector should also take `.qvf` paths next to
its `.qvd` tables.

**Status: implemented. Verified end to end through the real UI on all three paths.**

## What was wrong (before)

| Where | What the agent got |
|---|---|
| Chat upload of a `.qvf` / `.twbx` | `read_file` either fell back to image pages or returned binary noise. `grep_files` skipped the file as binary. |
| network_dir / S3 / GCS / Azure folder | The same: these extensions had no text extractor. |
| QVD connector | Only `.qvd` was accepted. The apps that define the measures over those tables were out of reach. |

## The fix (where to look)

- `backend/app/data_sources/clients/_bi_file_text.py:86`: `extract_bi_text`
  renders one BI file as a text outline.
  - **QVF** (`_qvf_text`, `:343`): the file is a header plus zlib blocks. The
    scan inflates each block within byte and time budgets.
  - **Tableau** (`_tableau_xml_text`, `:814`; packages via
    `_tableau_package_text`, `:670`): parsed with defusedxml. Username and
    password attributes are never emitted.
- The QVF outline lists script sources, data model, master measures and
  dimensions, variables, sheets, master visualizations and data connections.
  The full load script comes **last** (`:582`), so a script thousands of lines
  long cannot push the master items out of a `read_file` window.
- `_document_text.py:67`: `RENDERED_GREP_EXTS` makes `grep_files` search the
  outline, not the raw bytes. This applies on network_dir (`:801`), the object
  stores (`_object_store_common.py:461`) and session uploads (`grep_files.py`).
- `services/file_preview.py:503`: an upload gets a `bi_model` preview. The
  `<files>` index line reads, for example, "a BI model definition, no data rows
  (load script, measures: 4, dimensions: 9, variables: 20, sheets: 9)". Upload
  storage keys (`<uuid>_`) are stripped from the title (`_leaf`).
- QVD connector (`qvd_client.py`):
  - The paths may now match `.qvf`. `list_files` / `read_file` / `grep_files` /
    `search_files` serve the apps (`:246`–`:305`).
  - Listing is live (`cheap_live_listing`, `:149`): the cached catalog holds
    the QVD tables, not the apps.
  - With `.qvd`-only paths the connector keeps `{QUERY}` and offers no file tools.
- The planner learns the apps exist:
  - `schema_context_builder.py:1422` adds `qvd` to `_HYBRID_DOCUMENT_TYPES`
    when its paths can match `.qvf`.
  - `tables_schema_section.py:965` renders a `<connection kind="files">` with
    `<holds>` and `<usage>`. An agent with apps and no active table still renders.
- Connection test: an apps-only path list passes (`connection_service.py:3639`),
  and the success message names the apps (`status_notes`, `:379`; also used in
  `data_source_service.py:2905`).

## Loop A: unit tests

```bash
cd backend
BOW_DATABASE_URL='sqlite:///db/test_unit.db' TESTING=true \
  uv run pytest tests/unit/test_bi_file_text.py -q -p no:cacheprovider
# 41 passed
```

The fixtures are synthesized in the test (a QVF block builder, Tableau XML and
zip), so no third-party file is committed. Two mutation checks confirm the
tests can fail:

- Taking `BI_EXTS` out of `RENDERED_GREP_EXTS` fails 3 tests.
- Moving the load script back to the top fails the ordering test.

The full related unit sweep (183 files, 18,581 tests) shows no regressions.
Its only failures are environmental:

- `libodbc.so.2` is missing in this container, which breaks the sybase and
  ms_fabric imports.
- The agent proxy's `REQUESTS_CA_BUNDLE` changes `verify` in the sharepoint
  tests. Those tests pass with the CA variables unset.

## Loop B: the real stack, driven through the UI

The Anthropic key in this sandbox had no credit, so the planner is a scripted
OpenAI-compatible stub (`tools/agent/bi_files/stub_llm_bi.py`). It takes every
id from the planner prompt and issues real `read_file` / `list_files` /
`grep_files` calls, so the actual tool code, clients and context builders all
run. The answer only quotes what the tools returned.

```bash
# stack (fresh sandbox; in a DevBox use bow-stack instead)
BOW_ENCRYPTION_KEY=<fernet> BOW_CHROMIUM_EXECUTABLE=/opt/pw-browsers/chromium tools/agent/boot_stack.sh --dev
cd backend && uv run python ../tools/agent/seed_org.py
STUB_PORT=9099 uv run python ../tools/agent/bi_files/stub_llm_bi.py &
uv run python ../tools/agent/setup_stub_llm.py

# sample files: Qlik apps from github.com/PacktPublishing/Hands-On-Business-Intelligence-with-Qlik-Sense,
# Tableau from github.com/tableau/server-client-python (test/assets) and github.com/tableau/VizAlerts
mkdir -p /data/qlik/qvd /data/qlik/apps /data/bi_share/tableau
cp tests/config/test_source.qvd /data/qlik/qvd/   # + *.qvf into /data/qlik/apps, BI files into /data/bi_share

# 1. chat upload (paperclip) of a .qvf + a .twbx
node ../tools/agent/bi_files/upload_chat.cjs /tmp/bi/upload "<path>/Hands on Tutorial - Ch06 - end.qvf" "<path>/SampleWB.twbx"
# 2 + 3. a network_dir agent and a QVD agent (.qvd + .qvf globs)
uv run python ../tools/agent/bi_files/setup_connections.py /tmp/bi/conns.json
node ../tools/agent/bi_files/connection_chat.cjs /tmp/bi/netdir /tmp/bi/upload/state.json <network_dir id> 'In this connection: how is Sales $ defined, and what does GDP per capita compute?'
node ../tools/agent/bi_files/connection_chat.cjs /tmp/bi/qvd /tmp/bi/upload/state.json <qvd id> 'In this connection: how is Sales $ defined in the Qlik apps?'
```

### Observed (after)

| Path | Tool calls (DB `tool_executions`, all `success=1`) | What came back |
|---|---|---|
| Chat upload | `read_file` ×2 → `grep_files` | Outlines of both files. `46 match(es) in 2/2 file(s)`, e.g. `Hands on Tutorial - Ch06 - end.qvf:26: measure "Sales $" = sum(SalesAmount)` |
| network_dir | `list_files` (5 files, live) → `read_file` ×4 (`.qvf`, `.twbx`, `.twb`, `.tds`) → `grep_files` | `53 match(es) in 4/5 file(s)`: `.twbx` 32, `.qvf` 14, `.tds` 6, and plain-text `notes.txt` 1. `VizAlertsConfig.twb` has no match. |
| QVD connector | `list_files` (2 apps, **live**) → `read_file` ×2 → `grep_files` | `/data/qlik/apps/Hands on Tutorial - Ch06 - end.qvf:…: measure "Sales $" = sum(SalesAmount)` |

The `<files>` index line the planner saw for the upload:

```
Hands on Tutorial - Ch06 - end.qvf — Qlik Sense app: Hands on Tutorial - Ch06 - end.qvf: a BI model definition,
no data rows (load script, measures: 4, dimensions: 9, variables: 20, sheets: 9). read_file shows its outline; grep_files searches it.
```

The QVD connection test (`POST /api/data_sources/test_connection`):

| `file_paths` | message |
|---|---|
| `*.qvd` + `apps/*.qvf` | Connected successfully. Found 1 table. Also found 2 Qlik app (.qvf) file(s), readable as app definitions with read_file and grep_files. |
| `apps/*.qvf` only | Connected successfully. Found 0 tables. Also found 2 Qlik app (.qvf) file(s), … *(was: "no tables found" failure)* |
| `*.qvd` only | Connected successfully. Found 1 table. *(unchanged)* |

![upload attached](01-upload-attached.png)
![upload answer](02-upload-answer.png)
![network_dir answer](03-network-dir-answer.png)
![QVD connector answer](04-qvd-connector-answer.png)

### Bugs this loop caught (fixed before commit)

1. **QVD apps invisible to the planner.** The QVD agent rendered `<agents></agents>`
   empty, because the connection had no active tables and no file descriptor.
   Fixed by the hybrid scope (`schema_context_builder.py:1422`).
2. **`list_files` on QVD served the table catalog.** It answered
   `Listed 1 file(s) (cache)`, which was the QVD table, not the apps. Fixed by
   `cheap_live_listing` (`qvd_client.py:149`).
3. **Upload titles showed the storage key** (`e1deb17b-…_Hands on Tutorial…`).
   Fixed in `_leaf`.
4. **The connection test hid the apps** behind "Found N tables", and a
   QVF-only path failed. Fixed by `notes` / `_ahybrid_has_files`.
5. **Load script first.** In the outline, master measures started at char
   8,713 of the Ch06 app; they now start at 3,006, and the script comes last.

## Bounded scope and caveats

- These are **definitions, not data**. A `.qvf` read never returns rows; the
  outline says so and points at the QVD tables.
- QVD access rules restrict **rows**. A `.qvf` on the same connection still
  shows table and field names and the load script to anyone who can use the
  connection. Admins scoping paths should treat apps like any other readable file.
- Packaged extracts (`.hyper` / `.tde` inside a `.twbx` / `.tdsx`) are listed as
  `packaged:` members, not read.
- QVF parsing is best-effort over an undocumented format. When metadata is
  damaged, the outline says so (`note: …`) rather than guessing.
