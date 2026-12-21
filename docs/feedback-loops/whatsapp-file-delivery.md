# Feedback Loop — "WhatsApp is not sending files, even if they are available via the UI"

A person asks for an Excel file on WhatsApp. The agent makes it in the sandbox,
attaches it (the web report shows it) and answers "I attached the file". On
WhatsApp only that sentence arrives. The claim checked here: a file the agent
attaches reaches the person, through the number they wrote to; if WhatsApp
refuses it, they are told and get a link.

## Root cause (validated)

Three separate defects, plus silence about all of them. Line numbers are those
before the fix.

1. **Office files were uploaded as an unknown type.** `whatsapp_adapter.py:398`
   and `:443` typed the file with `mimetypes.guess_type`. Python 3.12/3.13 has
   no built-in entry for `.xlsx`, `.docx` or `.pptx`; it reads them from
   `/etc/mime.types`. The production image has no such file: simulating the
   runtime stage's `apt-get install` list (272 packages) pulls in no
   `media-types`. So they were declared `application/octet-stream`, which is not
   on [Meta's list](https://developers.facebook.com/documentation/business-messaging/whatsapp/business-phone-numbers/media).
   A dev machine usually has the file, which hides this. `.csv`, `.json` and
   `.md` are typed correctly but are not on the list either.
2. **With several WhatsApp numbers nothing was sent.** `completion_block.py:213`,
   `:302` and `:379` looked up "the org's WhatsApp platform" with
   `scalar_one_or_none()`, which raises `MultipleResultsFound` for two. Text
   replies use `resolve_outbound_platform`; dashboard links, attached files and
   document PDFs did not.
3. **The model was not told that sandbox files stay in the report.** Only
   `attach_file` sends a file. The tool result said "the reader can open these
   files from your final chat answer", which is true on the web only.
4. **Failures were silent.** `send_file_in_thread` returns `False` on a refusal;
   the return value was ignored and the file marked as sent.

**Hypothesis, not validated:** that Meta answers an `application/octet-stream`
upload with an error. Meta documents the accepted types, not the refusal. The
simulator refuses anything off the list.

## Loop A — deterministic reproduction (no external services)

Everything is real except Meta (`tools/agent/whatsapp_simulator.py`) and the
model (`tools/agent/stub_llm_whatsapp_files.py`, which scripts
`run_in_sandbox` → `attach_file` → answer). `without_mime_types.py` gives the
backend the production image's type table.

```bash
cd backend
export BOW_DATABASE_URL=sqlite:///db/whatsapp_files.db WHATSAPP_GRAPH_BASE_URL=http://127.0.0.1:9320/graph
export BOW_AGENT_SANDBOXES_FAKE_DRIVER=1 BOW_ENCRYPTION_KEY="$(uv run python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
uv run alembic upgrade head
uv run python ../tools/agent/without_mime_types.py uvicorn main:app --port 8000   # background
uv run python ../tools/agent/whatsapp_simulator.py                                # background
uv run python ../tools/agent/stub_llm_whatsapp_files.py                           # background
uv run python ../tools/agent/seed_org.py --demo --db-path db/whatsapp_files.db
uv run python ../tools/agent/setup_stub_llm.py --stub-url http://127.0.0.1:9321/v1
uv run python ../tools/agent/sandbox_fake_setup.py
uv run python ../tools/agent/whatsapp_files_loop.py
```

Start from a new database (each run connects two numbers). The chat is at
<http://127.0.0.1:9320/>.

| Scenario | Before | After |
|---|---|---|
| Excel file | upload refused (`application/octet-stream`), only "I attached the file" | document arrives |
| Word file | same | document arrives |
| CSV file | upload refused (`text/csv`) | document arrives (`text/plain`, still named `.csv`) |
| WhatsApp refuses the upload | only "I attached the file" | notice with a link to the report |
| The same, asked in Hebrew | not run | notice in Hebrew |
| Two numbers, asked on the first | no upload, `MultipleResultsFound` in the log | document, through the first |
| Two numbers, asked on the second | same | document, through the second |

Before: 0 of 6. After: 7 of 7.

## Loop B — a real model

Loop A scripts the tool calls, so it says nothing about the new instructions.
With a hosted open-weight model in place of the stub (register it as
`setup_stub_llm.py` does), one request in English and one in Hebrew for an
Excel file each led to `run_in_sandbox`, `attach_file` and a delivered
`.xlsx`. Two runs only; not an evaluation. The fake compute has no absolute
`/workspace`, so the requests asked for the relative path `outputs/`.

## The fix

- `app/core/mime_types.py` registers the Office types for the whole process.
- `whatsapp_adapter._media_type` declares CSV, JSON, Markdown and similar as
  `text/plain`. Other types off the list (e.g. `.zip`) are still tried as they
  are, and end in the notice if refused.
- The three lookups use `resolve_outbound_platform`.
- `_tell_file_not_delivered` tells the person, in the language of their
  question, with a link to the report. The strings are in
  `app/services/channel_file_strings.py`.
- The WhatsApp instructions and the sandbox result say to call `attach_file`.

## What this proves / regression notes

- `tests/unit/test_whatsapp_file_delivery.py` keeps the invariants. On the old
  code 10 of its 13 cases fail; `.pdf`, `.txt` and the locale check pass.
- Not covered: a real WhatsApp account, and more than one app process (the
  "already sent" marks are kept per process, as before).
- The notice can arrive just before the agent's own "I attached the file".
