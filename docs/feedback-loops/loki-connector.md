# Feedback Loop — Grafana Loki connector

Adds a `loki` data source: a `DataSourceClient` that reads logs with **LogQL**
over the Loki HTTP API, using plain `requests`. The closest reference is
`prometheus_client.py` (same auth variants, tenant header and result shapes).

## Design decisions

- **Log source = table.** Each value of one label is a table whose columns are
  the labels its streams carry, plus `timestamp` and `line`. The label is
  `service_name` when Loki has it, otherwise the first of `service`, `app`,
  `job`, … that exists. **Stream Label** on the connection overrides it.
- **Long text is cut in the client, not by the prompt.** Lines over 2,000
  characters end with `[truncated, N chars]`. Labels are cut too, because
  `| json` turns every field of a line into a label: without that, a stack trace
  comes back in full next to its shortened line. `max_text_chars` raises the cap
  per query.
- **Rows are bounded and say so.** 100 lines by default, 5,000 at most (Loki's
  own default `max_entries_limit_per_query`). `df.attrs["truncated"]` is True
  when a log query filled its limit.
- **Parsed fields cannot replace the result columns.** A JSON field called
  `line` or `timestamp` becomes `label_line` / `label_timestamp`.
- **Read-only.** Every request is a GET, and queries go to
  `/loki/api/v1/query_range` and `/loki/api/v1/query` only.
- **Errors keep Loki's text**, so the agent can correct its LogQL.

## Loop A — unit tests

```bash
cd backend && export BOW_DATABASE_URL="sqlite:///db/app.db" ENVIRONMENT=development TESTING=true
uv run --extra dev pytest tests/unit/test_loki_client.py -q
#  -> 33 passed
uv run --extra dev pytest tests/e2e/test_data_source.py tests/e2e/test_connection.py --db=sqlite -q
#  -> 46 passed
```

## Loop B — a real Loki in a container

`tests/integrations/ds_clients.py` starts `grafana/loki:3.5.0`, pushes two lines
and connects. It needs Docker and this `tests/integrations/integrations.json`;
without the file the test is skipped.

```bash
echo '{"data_sources":{"loki":{"enabled":true,"container":true}}}' > tests/integrations/integrations.json
uv run --extra dev pytest tests/integrations/ds_clients.py -k loki -v
#  -> 1 passed
```

Also driven by hand against Loki 3.5.0 with made-up logs: newest-first and
oldest-first reads, `| json` and `| logfmt`, structured metadata, a service name
that contains quotes, range and instant metric queries, an empty result, and
three rejected queries (syntax error, empty selector, range over the limit).

## Loop C — live UI

`tools/agent/connector_ui_flow.mjs` against the same Loki. Screenshots are in
`media/pr/loki-connector/`: the catalog tile, the connect form, 2 discovered
tables, table selection, and the error for a stream label Loki does not have.

## Not verified

- An agent conversation with a real LLM on this connector.
- Grafana Cloud, a multi-tenant Loki, or a Loki behind an auth proxy. The
  headers for these are covered by unit tests only.
- Discovery on a Loki with hundreds of sources: it makes one labels request per
  source, and indexes the first 1,000 sources.
