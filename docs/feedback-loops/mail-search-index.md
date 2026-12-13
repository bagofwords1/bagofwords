# Feedback Loop — a search index for shared mailboxes (Outlook and Exchange)

A customer wants to ask BOW questions over a shared mailbox the way they ask
over SharePoint: "what notice period is in the agreement someone emailed
us?". Before this change the mail connectors searched the mail server live on
every call, by keyword, and never looked inside an attachment, so an answer
that lives in an attached PDF or spreadsheet could not be found.

What was built and validated here:

- A per-connection **Search index** setting with three choices: **None**
  (live only, the default), **Emails**, **Emails and attachments**. Plus how
  far back to index (days) and, optionally, which folders.
- `search_email` takes `source`: `auto` (index, topped up live with mail newer
  than the last index run), `index`, or `live`.
- `read_email` lists a message's attachments with ids, and an attachment is
  read by its id (`<message id>#att:<n>:<name>`).
- Both mail connectors: Outlook / Microsoft 365 (Graph) and Exchange Server
  on-prem (EWS).

## How it works

| Piece | Where |
|---|---|
| Index entry of one message (sections `name` / `body` / `attachment`, meta, version, crawl loop, query translation) | `backend/app/data_sources/clients/mail_index.py` |
| Outlook crawl, shared-mailbox root, attachment listing, raw message bytes | `backend/app/data_sources/clients/graph_mail_client.py` |
| Exchange crawl, mailbox access check, MIME fetch | `backend/app/data_sources/clients/exchange_onprem_client.py`, `_exchange_ews.py` |
| Settings and their validation | `backend/app/schemas/data_sources/configs.py` (`OutlookMailConfig`, `ExchangeOnpremConfig`) |
| Which identity builds the index, and when nothing may be pruned | `backend/app/services/connection_service.py` (`_mark_index_identity`, `_mail_index_stand_in`) |
| Search over the index, live top-up, fallback | `backend/app/ai/tools/implementations/email_tools.py` (`SearchEmailsTool`) |
| Date-bounded index search | `file_index_files.doc_date` (migration `fileindex02`), `file_index_store.SearchFilter` |
| Outlook form fields, Search index tab | `frontend/components/IntegrationConnectionForm.vue`, `ConnectionDetailModal.vue` |

The index reuses the full-text tier that SharePoint and file shares use
(`file_index_files` / `file_index_sections`): one row per message, one section
per message part, with each attachment's text located by page, sheet or offset.

Rules that decide what is indexed:

- **A person's own mailbox is never indexed.** The index is shared by everyone
  on the connection. Outlook indexes only a named shared mailbox; Exchange
  indexes the listed shared mailboxes, and the account's own mailbox only when
  the connection signs in with one service account.
- Deleted Items, Junk, Drafts and Outbox are never indexed.
- A search over the index returns only messages the asking identity can open
  right now. Exchange and Microsoft 365 grant access folder by folder, and the
  index may have been built by an identity that sees more of a mailbox than
  the caller, so every hit is asked for on the mail server under the caller's
  own identity before anything about it is returned. When the server cannot
  say, the search is answered live instead.
- The index answers plain words and quoted phrases. A query with operators it
  cannot enforce (`from:`, `subject:`, `is:`, `AND`, `OR`, `NOT`, `-word`)
  goes to the mail server in the default mode and is refused with
  `source="index"`.
- Mailboxes the index does not hold (a person's own mailbox next to indexed
  shared ones) are searched live over the whole range asked for and merged
  with the index hits.
- A partial view never removes anything: a run that could not see every folder
  does not prune.

Outlook identity: the index is built with the connection's own identity when
the app has the Application permission `Mail.Read` for that mailbox. Without
it, the run uses the saved sign-in of the manager who last pressed Reindex. If
neither can open the mailbox the run says so in its log and leaves the index
as it is.

## Loop A — deterministic (no external services)

```bash
cd backend
TESTING=true ENVIRONMENT=production uv run pytest \
  tests/unit/test_outlook_mail_index.py \
  tests/e2e/test_mail_search_index.py -m "e2e or not e2e" --db=sqlite -q
```

- `tests/unit/test_outlook_mail_index.py` (33 tests): Graph replaced at the
  HTTP boundary. Settings validation, shared-mailbox root, crawl, attachment
  sections, folders never indexed, identity probe, partial view marks the walk
  truncated, OAuth scopes for a shared mailbox.
- `tests/e2e/test_mail_search_index.py` (14 tests): the app end to end over the
  in-memory Exchange provider. Create, reindex, search by index / live / auto,
  attachment hit read back by id, date bounds, access filter, mode changes,
  unchanged mail reused on the second run.

Mutation checks run by hand: removing the access filter, the own-mailbox rule,
the live top-up, the date filter or the folder skip each fails its test.

## Loop B — Outlook against a real Microsoft 365 tenant

Stack booted with `tools/agent/boot_stack.sh --dev`, real LLM calls on Claude
Haiku. A test tenant's mailbox stood in for the shared mailbox (its own
address entered as the shared mailbox), seeded with five synthetic messages: a
PDF agreement, an Excel rate card, two plain messages and a reply.

| Step | Layer | Result |
|---|---|---|
| Agents → Add connection → Outlook Mail: shared mailbox, Search index = Emails and attachments | UI, `POST /api/connections` | 200; config stored with `mailbox`, `mail_index: attachments`, `index_lookback_days` |
| Index chosen with no shared mailbox | UI | Inline message, Test and Save disabled |
| First run, nobody signed in | run log | Warning: mailbox could not be opened, index left as it is |
| Manager signs in, Search index tab → Reindex | UI, `connection_indexings`, `file_index_files` | 33 messages, 128 sections, 33 read |
| Reindex again | run stats | 0 read, 33 unchanged, 5 s |
| "Find the signed services agreement and tell me the termination notice period and contract reference" | UI, `tool_executions`, LLM calls | `search_email` answered from the index, `read_email` opened the PDF by attachment id; answer quotes the clause on page 2 |
| "What is the Obsidian tier price in the Q3 rate card, and what delivery window was agreed?" | UI, `tool_executions` | Price and pallets read from the Rates sheet of the attached workbook; the window from the reply thread |

Not covered live: a mailbox the signed-in user has only delegated access to
(`Mail.Read.Shared`), and an index refreshed with the Application permission.
Both paths are covered in Loop A.

## Loop C — Exchange Server against the mock EWS endpoint

`tools/agent/mock_exchange_server.py` (real NTLM handshake, channel binding)
with `tools/agent/exchange_onprem_sandbox.py` as the backend. The mock's
attachments now carry real file content (a PDF order form, a CSV export).

| Step | Layer | Result |
|---|---|---|
| Add connection → Exchange Server: two shared mailboxes, Search index = Emails and attachments | UI, `POST /api/connections` | 200; indexing starts on create |
| Index after create | `file_index_files`, run log | 8 messages, 19 sections across both mailboxes |
| Forced reindex | run stats | 0 read, 8 unchanged |
| "What purchase order number, unit price and payment terms are on the Globex order form? Which invoices show the wrong currency?" | UI, `tool_executions` | Order number, price and terms from the attached PDF; both invoice rows from the attached CSV |

## Screenshots

Attached to the pull request, not committed.

| What | File |
|---|---|
| Outlook form, the three index choices | `11-outlook-index-choices.png` |
| Index chosen without a shared mailbox | `12-outlook-index-needs-mailbox.png` |
| Outlook form configured (English / Hebrew) | `13-outlook-index-configured-placeholder.png`, `50-outlook-index-he.png` |
| Search index tab after Reindex, run log | `26-reindex-run-log.png` |
| Answer from the PDF attachment | `30-pdf-b-answer.png` |
| Answer from the Excel attachment | `31-xlsx-b-answer.png` |
| Exchange form with the index settings | `41-exchange-index-attachments.png` |
| Answer from Exchange attachments | `45-exchange-b-answer.png` |

## Known limits

- Search over the index is keyword ranking, not semantic search.
- Checking each hit costs one extra request per search on Exchange Server
  (one GetItem naming every hit) and one small request per hit on Microsoft
  365, at most four at a time.
- Mail older than the index window, in an indexed mailbox, is not added to a
  default search that already has index hits; `source="live"` reaches it.
- Outlook without the Application permission refreshes the index with one
  manager's sign-in; a scheduled refresh stops working when that sign-in
  expires, and the run log says so.
- A message that changes after it was indexed (a moved message is re-read; an
  edited draft is not indexed at all) is picked up by received time, size and
  folder, not by content hash.
- Scanned attachments are not OCR'd; they are findable by file name only.
