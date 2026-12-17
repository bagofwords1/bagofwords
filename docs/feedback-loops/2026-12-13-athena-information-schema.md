# Athena: opt-in indexing of `information_schema`

## Problem

Postgres connections can opt in to indexing their system catalog
(`include_system_schemas`), so an agent can answer questions about the database
itself. Athena had no equivalent: its catalog comes from the Glue API, which
does not list `information_schema`, and every query mode refused it (the agent
table scope in single mode, `_check_multi_table_refs` in multi mode, the union
rewrite in unified mode).

## Change

- **Config** (`AWSAthenaConfig`): `include_information_schema`, default off.
  Rejected together with `unify_tables`: the views name every tenant database,
  and a unified connection only shows tenants through `tenant_db`.
- **Indexing** (`aws_athena_client.py`): opted in, `get_tables` / `count_tables`
  add `information_schema.schemata`, `.tables` and `.columns` from a fixed shape
  (the views and columns the Athena user guide documents). No Athena query runs
  during indexing; `table_exclude_pattern` does not apply to them.
- **Query guard**: multi mode lets `information_schema` through the
  database-spec check only when opted in. The per-agent table selection still
  decides: an indexed view is inactive until an admin enables it.
- **Prompt**: the client description tells the coder to always filter on
  `table_schema` (AWS: large catalogs make unfiltered reads slow or fail).
- **Known and accepted**: the views list every database the AWS role can see,
  not only those in the `database` setting. The form says so.

## Verification

Sandbox: real backend + frontend (`tools/agent/boot_stack.sh --dev`), AWS
replaced at the network boundary by `tools/agent/fake_aws_athena.py` (moto for
Glue/S3/STS, DuckDB executing each `StartQueryExecution`), backend started with
`AWS_ENDPOINT_URL=http://127.0.0.1:5055`. boto3 and awswrangler run unchanged.
LLM: an OpenAI-compatible endpoint via `tools/agent/setup_custom_llm.py`.

Seed: `acme_db.{assets,users}`, `globex_db.{assets,alerts}`, `billing_db.costs`.
Connection made in the UI: databases `acme_db, globex_db`, access keys + role.

| Step | Layer | Observed |
|---|---|---|
| Athena form shows the toggle with its description | UI | yes |
| Unify + information schema both on, Connect | HTTP | `POST /api/data_sources/test_connection` 400 `connection.config_invalid`, message shown in the form |
| Same with unify off | HTTP | 200 "Connected successfully. Found 7 tables." then `POST /api/connections` 200 |
| Index | DB | `connection_tables`: 4 Glue tables + `information_schema.{columns,schemata,tables}` |
| Agent wizard, Select Tables | UI | the 3 views listed, inactive by default; "Select all" enables 7/7 |
| Chat: "Using information_schema, list every table in acme_db with its columns" | UI + fake AWS log | answer lists assets/users columns; Athena received a join of `information_schema.tables` and `.columns` filtered on `table_schema = 'acme_db'` |
| `PUT /api/connections/{id}` with `unify_tables: true` on the opted-in connection | HTTP | 400, same message |
| Toggle off + refresh | DB | the 3 views pruned, the 4 Glue tables kept |
| Chat asks for `SELECT ... FROM information_schema.tables` with the toggle off | UI + fake AWS log | agent reports the view is not enabled; no query reached Athena |

## Not verified

- A real Athena account. The fake's `information_schema` is DuckDB's: same view
  names and key columns, but it proves the BOW path, not Athena's exact column
  set, its behaviour with no default database, or Lake Formation filtering.
- Single-database mode and non-Glue data sources in the live sandbox (unit
  tests only).
- The Hebrew/RTL rendering of the new strings in a browser (the keys exist in
  all ten catalogs).

## Rerun

```bash
uv venv /tmp/fake-aws && uv pip install --python /tmp/fake-aws/bin/python 'moto[server,glue,athena,s3,sts]' duckdb boto3
/tmp/fake-aws/bin/python tools/agent/fake_aws_athena.py --port 5055 &
AWS_ENDPOINT_URL=http://127.0.0.1:5055 tools/agent/boot_stack.sh --dev
cd backend && uv run pytest tests/unit/test_aws_athena_information_schema.py
```
