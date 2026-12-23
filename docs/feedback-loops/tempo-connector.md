# Feedback Loop — Grafana Tempo connector

Adds a `tempo` data source: a `DataSourceClient` that reads distributed traces
with **TraceQL** over the Tempo HTTP API, using plain `requests`.

## Design decisions

- **Service = table.** The columns are the fields and attributes TraceQL can
  filter on, written with their scope (`span.http.route`). Tempo reads the
  attribute names approximately, so a service can list one that belongs to a
  service it shares traces with.
- **One method, three kinds of query.** `execute_query` takes a TraceQL search
  (one row per matched span), a TraceQL metrics query (one row per sample), or a
  trace ID (one row per span of that trace).
- **The client picks the endpoint.** Tempo answers a metrics query sent to
  `/api/search` with status 200 and plain traces, so a wrong choice would give a
  wrong answer and no error. Text inside string literals is ignored.
- **Trace IDs are padded.** Tempo's search drops the leading zeros of an ID. The
  client restores them, so an ID from a search equals the ID in the trace.
- **Zero is filled in.** Tempo leaves the value out of a sample that is 0.
- **Results are bounded and say so.** 20 traces and 20 spans per trace by
  default. `df.attrs["truncated"]` is True when either limit was filled or Tempo
  returned a partial trace. Text over 2,000 characters is cut and marked.
- **Read-only.** Every request is a GET.
- **Errors keep Tempo's text**, so the agent can correct its TraceQL.

## Loop A — unit tests

```bash
cd backend && export BOW_DATABASE_URL="sqlite:///db/app.db" ENVIRONMENT=development TESTING=true
uv run --extra dev pytest tests/unit/test_tempo_client.py -q
#  -> 48 passed
uv run --extra dev pytest tests/e2e/test_data_source.py tests/e2e/test_connection.py --db=sqlite -q
#  -> 46 passed
```

## Loop B — a real Tempo in a container

`tests/integrations/ds_clients.py` starts `grafana/tempo:2.10.3`, sends one trace
over OTLP and connects. It needs Docker and this
`tests/integrations/integrations.json`; without the file the test is skipped.

```bash
echo '{"data_sources":{"tempo":{"enabled":true,"container":true}}}' > tests/integrations/integrations.json
uv run --extra dev pytest tests/integrations/ds_clients.py -k tempo -v
#  -> 1 passed
```

Also driven by hand against Tempo 2.10.3 with made-up traces: search with
`select`, aggregates, whole traces, IDs with a leading zero, range and instant
metrics, a service name that contains quotes, an unknown trace, and rejected
queries (syntax error, search over 7 days, metrics over 3 hours).

## Loop C — live UI

`tools/agent/connector_ui_flow.mjs` against the same Tempo. Screenshots are in
`media/pr/tempo-connector/`: the catalog tile, the connect form, 2 discovered
services, table selection, and the error for a wrong URL.

## Not verified

- An agent conversation with a real LLM on this connector.
- Tempo versions other than 2.10.3.
- Grafana Cloud, a multi-tenant Tempo, or a Tempo behind an auth proxy. The
  headers for these are covered by unit tests only.
- Discovery on a Tempo with hundreds of services: it makes one or two requests
  per service, and indexes the first 1,000.
