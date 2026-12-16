# Feedback Loop — "the log file isn't broken, the agent just can't read .evtx"

A user put a server's Windows event logs (`System.evtx`, `Application.evtx`) on
a network-directory connection and asked what happened at 14:56. The agent
could not answer: it explained that it had no tool for the `.evtx` format and
had only pulled printable strings (provider, pool and server names) out of the
binary. Without each record's time, Event ID and message it could not isolate
the minute in question, so it asked the user to re-export the logs as CSV or XML.

Claim validated: a network-directory connection should decode `.evtx` logs into
SQL the agent can filter by time, the way it already decodes pcap/pcapng and QVD.

## Root cause (validated)

- `backend/app/data_sources/clients/_network_dir_tables.py:27`: only
  `{"pcap", "pcapng", "qvd"}` become SQL relations. Any other binary is just a
  catalog entry; `read_file` hands it back as raw bytes
  (`network_dir_client.py` `read_file`, "Unknown type" branch).
- No event-log parser existed in the backend.
- The readable message is not stored in an `.evtx` log at all: Event Viewer
  builds it from templates in the provider's Windows binaries. When a log is
  saved *with display information*, Windows writes the messages next to it in
  `LocaleMetaData/<name>_<LCID>.MTA`. Without that file, no Linux tool can
  produce the message text; the Event ID, provider and EventData are what remain.

## Loop A — deterministic reproduction (no external services)

Real logs and the real parser (fixtures: `backend/tests/fixtures/evtx`, copied
from the pyevtx-rs 0.18.0 sdist, MIT/Apache-2.0).

```bash
cd backend
uv sync --frozen --extra dev
export TESTING=true BOW_DATABASE_URL="sqlite:///db/app.db"
uv run pytest tests/unit/test_network_dir_event_log_index.py -p no:cacheprovider
uv run pytest tests/e2e/test_network_dir_event_log_e2e.py -m e2e --db=sqlite -p no:cacheprovider
```

Before the change (FAIL, all 5 original unit tests):

```
>       assert "events" in catalog
E       assert 'events' in {'Application.evtx': Table(... description="File 'Application.evtx' (type: evtx). ...
E           PermissionError: Select an indexed table for this agent before querying
```

The e2e test then failed a second way once the converter existed: the API
catalog listed `events`, but a new agent did not switch it on, so the agent's
context had no `events` table (`KeyError: 'events'`, fixed in
`data_source_service.py`, see below).

## Loop B — live confirmation (real model)

Backend from `tools/agent/boot_stack.sh`, seeded with `tools/agent/seed_org.py`,
Claude Haiku 5.5 (`claude-haiku-5-5`) as the default model via
`tools/agent/setup_haiku_llm.py` (key in `ANTHROPIC_API_KEY`, env only). The
share is `/mnt/winlogs/srv-web01` holding the fixtures plus a ticket note:

```bash
mkdir -p /mnt/winlogs/srv-web01/LocaleMetaData
cp backend/tests/fixtures/evtx/system-sample.evtx /mnt/winlogs/srv-web01/System.evtx
cp backend/tests/fixtures/evtx/classic.evtx /mnt/winlogs/srv-web01/Application.evtx
cp backend/tests/fixtures/evtx/LocaleMetaData/classic_1033.MTA /mnt/winlogs/srv-web01/LocaleMetaData/Application_1033.MTA
cd backend && uv run python ../tools/agent/evtx_live.py --root /mnt/winlogs/srv-web01
```

Observed after the change:

```
indexing: completed
agent tables: [('events', True), ('indexed_files', True)]
completion took 20s
PASS  queried events
PASS  named a System provider
PASS  quoted the rendered warning
PASS  quoted the rendered error
```

The agent wrote time-window SQL itself:

```sql
SELECT provider, event_id, COUNT(*) FROM events
WHERE channel = 'System'
  AND time_created >= TIMESTAMP WITH TIME ZONE '2017-07-12 17:17:00 UTC'
  AND time_created <  TIMESTAMP WITH TIME ZONE '2017-07-12 17:18:00 UTC' ...
```

It reported 12 System events in that minute and read them as a restart sequence
(User32 1074, EventLog 6006, Kernel-Power 109, then DHCP and Setup). It quoted
the Application warning and error with Windows' own rendered messages. The 12
events and their provider/Event ID pairs were checked against the parser output
directly: exact match.

## The fix

- `backend/app/data_sources/clients/_evtx_worker.py` (new): parses one log in an
  isolated `python -I` subprocess. It imports the parser, then applies CPU,
  address-space, core and file-descriptor limits, drops root to `nobody`,
  blocks sockets (seccomp), grants no filesystem path at all (Landlock) and
  forbids process creation. Only then does it read the log, from stdin. The
  `.MTA` arrives as an inherited memfd. Records leave as JSON lines with an
  end-of-stream trailer, so a killed parse cannot pass as a complete one.
  Damaged records are skipped (`skip_errors`), so a log copied while Windows was
  writing it keeps the records it holds.
- `backend/app/data_sources/clients/_evtx_parquet.py` (new): the fixed
  `EVENT_SCHEMA`, row mapping (Event Record ID from `System.EventRecordID`,
  `time_created` UTC to the microsecond, `event_id` with or without
  Qualifiers, `level_name`, `provider`, `channel`, `computer`, `user_sid`,
  `message` from `RenderingInfo`, `event_data` as a JSON string), the wall-clock
  watchdog and failure classification. The output is encrypted Parquet, like
  captures.
- `_network_dir_tables.py`: `evtx` joins `EXTENSIONS`. All logs union into one
  `events` relation, like `packets` (`UNION_TABLES`). The `.MTA` beside a log is
  found under the connection's own scope and size checks, and is part of the
  cache key, so adding display information later re-decodes the log.
- `_tshark_worker.py`: `deny_sockets`, `drop_root` and `sandbox_modules` split
  out of `linux_sandbox` unchanged, and reused by the event-log worker.
- `data_source_service.py`: a new agent on a network-dir connection switches
  `events` on, as it already did `packets` and `indexed_files`.
- Agent- and admin-facing text: connection description, `indexed_files` and
  `events` table descriptions, the Indexing field description (`configs.py`,
  every `locales/*.json`).
- Dependency: `evtx>=0.18.0,<0.19` (pyevtx-rs). Wheels cover Linux x86_64 and
  aarch64 (glibc and musl), macOS and Windows; no Dockerfile change.

After: `7 passed` (unit), `2 passed` (e2e, alongside the existing packet e2e).

## What this proves / regression notes

- Every record of every `.evtx` in scope is queryable by time, ID and provider.
  Messages exist exactly when Windows saved display information.
- A damaged log is `failed` with a reason and is not decoded again until it
  changes. A truncated log is `ready` with the records it holds. The connection
  scope (`include_globs`) limits which logs reach `events`.
- `test_the_decoder_runs_without_files_network_or_processes` shows the worker,
  once confined, cannot read a world-readable file, open a socket or fork. The
  same probe without `confine()` can do all three.
- Limits: the sandbox is Linux-only (other hosts report the log as
  `failed`, "decoder sandbox is unavailable", and retry). Skipped damaged records
  are logged but not shown in `indexed_files`.
- Pre-existing, unrelated:
  `test_network_dir_packet_index.py::test_host_side_decoder_failures_are_retried[unlaunchable]`
  fails about 3 runs in 4 under `-n 4` on the base commit as well (exit race in
  `_pcap_parquet.convert_capture`). `test_fabric_pool_identity.py` and
  `test_legit_query_corpus.py` fail to collect in this sandbox (missing
  `libodbc`) with or without the change.
