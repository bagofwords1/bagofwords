# SOLIDWORKS PDM connector

`solidworks_pdm` connects a SOLIDWORKS PDM Professional vault, read-only and live,
through the **PDM Web API Server**. It never touches the vault's SQL database.
Every call runs as one vault user, so PDM's folder, state and file permissions apply.

| | |
|---|---|
| Client | `backend/app/data_sources/clients/solidworks_pdm_client.py` |
| Schemas | `SolidworksPdmConfig`, `SolidworksPdmCredentials` in `backend/app/schemas/data_sources/configs.py` |
| Registry | `"solidworks_pdm"` in `backend/app/schemas/data_source_registry.py` |
| Mock server | `tools/solidworks_pdm/mock_solidworks_pdm_server.py` (`<port> <extra files>`) |
| Tests | `backend/tests/unit/test_solidworks_pdm_client.py`, `backend/tests/e2e/test_solidworks_pdm.py` |

## Setting it up

1. The vault's IIS server needs the **PDM Web API Server**, part of PDM Professional
   2024 or later. It is separate from Web2. `https://<server>/api/version/webapi`
   shows its version.
2. **PDM Web API URL**: the server's address, with its port or site path.
3. **Vault name**, exactly as PDM shows it.
4. **Username and password** of a vault user. Use a dedicated user with read
   permission on the folders and states to share, or let each member sign in with
   their own.

PDM Standard has no Web API and cannot be connected.

## What the agent sees

Tables: `files`, `card_variables`, `bom`, `where_used`, `history`, `versions`,
`state_changes`, `workflow_states`. A query is a JSON spec; the agent aggregates in
pandas:

```json
{"table": "bom", "file": "FRAME-001.sldasm"}
{"table": "files", "filter": {"state": "Released"}, "card_columns": ["Material"]}
```

Files: `search_files`, `list_files` and `read_file` open the models, drawings and
documents in the vault. CAD files read as described below.

## Read-only

The Web API can also check in, change states and delete. `OPS` in the client is the
full list of requests it can send, and none of them changes the vault.

## Known limits

- Searches have no paging in the Web API. A broad search is one answer, capped at
  128 MB and at **Max rows per query**; the agent is told when more matched.
- The Web API's documentation does not describe the cells of a BOM line. The client
  recognizes them by shape, and falls back to the file's reference tree (without
  quantities, and says so) when it can't.
- A quantity that reads differently per number format ("1,000") is left empty with a
  notice, and its original text stays in the layout's own column.
- `card_columns` reads one data card per file, for up to 2,000 files a query. Filter
  first, or search by card value.

# CAD files

Every file source (network folders, S3, SharePoint, PDM, uploads and so on) reads
these:

| File | Text | Shown as |
|---|---|---|
| `.sldprt`, `.sldasm`, `.slddrw` | Properties, material, components with quantities, saved tables, feature dimensions | The picture saved in the file |
| `.step`, `.stp` | Part names, structure, overall size | A 3D model you can turn |

Sources that index file contents also get a `cad_files` SQL table with one row per file. Native
SOLIDWORKS files have no 3D view: their geometry format is not public. On Linux ARM the
STEP converter (`cascadio`) has no build, so STEP files read as text only.

The code is in `_cad_file.py` (readers), `_step_model.py` and `_step_worker.py` (3D, in
a separate process with time and memory limits) and `_cad_parquet.py` (the table), all
under `backend/app/data_sources/clients/`.
