# Feedback Loop — "we have citation for viz id; we should have a similar thing for files (file id:123, page:23)"

Answers could cite `create_data` results (`{{cite:<viz id>}}`) and show them
(`{{show:<viz id>}}`), but a number taken from a PDF the agent read pointed at
nothing. The claim validated here: the same grammar now cites **files** — a file
the agent read, or a file a sandbox run saved — with the **page** the finding is
on, and the reader can open that page (hover, side panel, inline figure) on the
web report, the shared link and chat channels.

## Root cause (validated)
- Citation sources were data results only: `isDataResultCall` in
  `frontend/composables/useCitations.ts` and the visualization lookup in
  `backend/app/ai/citations.py` (`report_citation_sources`). A `read_file` or
  `run_in_sandbox` call was never a source, so a file marker was dropped.
- The model could not know a page: whole-PDF text (`_pdf`) and page-range text
  (`extract_pdf_pages_text`, `backend/app/data_sources/clients/_document_text.py`)
  were joined with bare newlines.
- `read_file` already returned what a viewer needs (`preview.file_id`,
  `target_page`, `pages_total`, `read_file.py:_build_preview`) and the file panel
  already opened a PDF at a page (`FilePreview.vue`, `#page=N`): reused as is.

## The change
- **Grammar** (`useCitations.ts`, mirrored in `citations.py`): both markers take
  `page="N"`. A source is also each successful `read_file` call (named by the id
  read, its session copy or its viewer file) and each file a `run_in_sandbox`
  run saved. One file read several times is one source. A page beyond
  `pages_total`, or on a non-file source, or on a sandbox file nothing read, is
  dropped — the citation stays.
- **Chip**: `1 · p. 12`; hover previews the page (`CitationPreview` reuses
  `FilePreview`); click opens the file panel at that page (`openFilePreview`).
  Files with nothing to open (text/table reads) pin a preview with the cited
  page's text instead.
- **Figure**: `{{show:<file id> page="N"}}` → `<bow-file-figure>`
  (`components/markdown/ChatFileFigure.vue`), whole page fitted
  (`FilePreview wholePage`), paper caption "Figure 1. report.pdf, page 2.". The
  shared link (no session to load files) shows a name card instead of a frame.
- **Pages for the model**: agent reads mark each PDF page `[page N]`
  (`page_marks=True` from `network_dir_client.read_file`; always in
  `extract_pdf_pages_text`). Search/indexing extraction is unchanged; the
  usability and garble checks ignore the marks.
- **Telling the model where it reads the result**: `read_file` and
  `run_in_sandbox` summaries name the exact marker to use, *in the final chat
  answer only*; the planner rule (`prompt_builder_v3.py`) gives the file form,
  "chip shows the page — don't repeat it", "marker after the sentence it backs".
- **Docs**: `create_doc` / `edit_doc` strip chat markers before saving (a doc
  embeds with `{{viz:…}}` / `{{file:…}}`).
- **Chat channels**: footnote `[1] board-report-q3.pdf, p. 2, 3, 6`; repeated
  `[1] [1]` collapse.

## Loop A — deterministic
```bash
cd frontend && node tests/unit/useCitations.mjs      # files, pages, merge, sandbox, figures, streaming
cd ../backend
uv run pytest tests/unit/test_citations.py tests/unit/test_pdf_reading_order.py \
  tests/unit/test_read_file_*.py tests/e2e/sandbox/test_sandbox_tools.py \
  tests/e2e/test_doc_artifacts.py --db=sqlite        # 326 passed
```

## Loop B — live, real model (Claude Haiku 5.5)
```bash
BOW_ENCRYPTION_KEY=<stable key> BOW_AGENT_SANDBOXES_FAKE_DRIVER=1 tools/agent/boot_stack.sh --dev
cd backend && uv run python ../tools/agent/seed_org.py --demo
ANTHROPIC_API_KEY=… HAIKU_MODEL_ID=claude-haiku-5-5 uv run python ../tools/agent/setup_haiku_llm.py
uv run python ../tools/agent/sandbox_fake_setup.py          # after every backend restart
cd ../frontend
HEADED=1 xvfb-run -a node ../tools/agent/file_citations_ui_flow.mjs <out>          # uploaded PDF
PROMPT='Use the sandbox to write … outputs/sales-summary.pdf … outputs/monthly-sales.png …' \
  HEADED=1 xvfb-run -a node ../tools/agent/file_citations_ui_flow.mjs <out>        # sandbox files
REPORT=<id> node ../tools/agent/file_citations_share_flow.mjs <out>               # signed-out /c/<token>
```
The flow builds a 6-page PDF with one fact per page and **no printed page
numbers**, attaches it, asks, then audits chips/pages/figures/raw markers (whole
page, doc panel included) and captures hover, panel, figure, sources row, dark,
Hebrew. `HEADED=1` because the headless shell has no PDF viewer (frames
screenshot blank).

| Run | Result |
|---|---|
| Board report: revenue, NRR, churn, guidance, "show the revenue page" | 4 chips `1 · p. 2/3/3/6` — all correct; page 2 inline; preview "Page 2 of 6"; panel `#page=2`; 0 raw markers; 0 new console errors |
| Sandbox: write a 3-page PDF + PNG, cite and show them | 2 chips (`sales-summary.pdf`, `monthly-sales.png`), PDF and picture inline, panel opens the PDF; no page (never read) |
| Shared link, signed out | chips with pages; name card instead of frame; pinned preview = page 2 text only; 0 errors |
| Teams/Google Chat footnote (`channel_text` on the live report) | `[1] board-report-q3.pdf, p. 2, 3, 6` |

Issues the live loop found and fixed:
1. `page_range` reads had no page marks → Haiku put revenue on "page 1"
   (hidden at first by the test PDF printing "Page N of 6": removed).
2. The model said it "can't show the page" / gathered chips in a closing
   "Sources:" line → the read and sandbox results now name the marker; rule
   sharpened.
3. Sandbox hint leaked `{{cite:…}}` raw into a doc the agent wrote
   (`14-before-fix-doc-leaked-markers.png`) → hints scoped to the chat answer,
   doc tools strip markers.
4. Inline frame fitted to width showed a title page's blank top → whole page.
5. Pinned preview showed the document from the cited page to the end → that
   page only.

## Evidence
`docs/feedback-loops/file-citations/`: `01`–`07` uploaded PDF (answer, hover,
panel at page, inline page, sources row, dark, Hebrew), `08`–`09` shared link,
`10`–`13` sandbox files, `14` the doc leak before fix 3.

## Regression notes
- Unrelated, seen during the runs: `GET /api/users/whoami` 401 on the sign-in
  page; artifact 404s on a report whose run wrote a doc; a backend restart
  without a pinned `BOW_ENCRYPTION_KEY` makes stored LLM keys undecryptable; the
  fake compute forgets its bootstrap on restart and, having no filesystem
  isolation, collects only files written under its own workspace (absolute
  `/workspace/...` paths land on the host).
- A Playwright element screenshot taller than the viewport resets the embedded
  PDF viewer to page 1 — a capture artefact, not app behaviour (the flow no
  longer takes it).
- `vue-tsc` errors in touched files predate this change (same lines on base).
