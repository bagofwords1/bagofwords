# AppDynamics: inside a snapshot, Analytics field discovery, Mobile crashes

Three additions to the AppDynamics connector, all read-only, all as new query
tables. No new connection settings.

## What was added

| Table | Source | Needs |
|---|---|---|
| `snapshot_exit_calls` | documented REST API (`request-snapshots`, `need-exit-calls=true`) | nothing new |
| `snapshot_call_graph` | Controller UI route `restui/snapshot/getCallGraphRoot` | a Controller and identity that allow the route |
| `snapshot_hotspots` | the same route, over the slowest snapshots | same |
| `analytics_event_types` | fixed list from the vendor's ADQL reference, no request | Analytics enabled |
| `analytics_fields` | one `SELECT * FROM <type>` with limit 1; only the reply's field list is kept | Analytics enabled |
| `mobile_crash_groups`, `mobile_crash_breakdown`, `mobile_app_scorecard` | ADQL over `mobile_crash_reports`, `mobile_session_records`, `mobile_snapshots` | Analytics enabled, key allowed to read Mobile data |

`snapshots` also accepts `"request_guid"` to list every segment of one snapshot.

## Behaviour worth knowing

- A call graph that the Controller refuses (403, 404, a sign-in page, an
  unexpected shape, no answer) is an error that names the reason and points at
  `snapshot_exit_calls`; it is never an empty graph. A snapshot for which
  AppDynamics captured no call graph (`hasDeepDiveData` false) is an empty
  result with a note.
- Call graphs are walked without recursion (3,000 levels in the test) and capped
  at 20,000 nodes per segment, 10 segments per snapshot, 20 snapshots per
  hotspot query.
- `self_ms` is a method's time minus its callees'; in hotspots a method that
  wraps an outbound call is charged only for what is left after the call.
- `analytics_fields` returns names and types, never values.
- App filters on the Mobile tables (`app_key`, `mobile_app_name`) are refused if
  they contain quotes, backslashes, backquotes or semicolons; every query this
  client writes still passes the same one-read-only-statement check as a
  caller's ADQL.
- A crash rate is empty (unknown) when sessions cannot be counted on the chosen
  dimension or the key may not read sessions; a scorecard part that cannot be
  read leaves its columns empty and marks the rows `partial`.

## Checks run

| Check | Result |
|---|---|
| `tests/unit/test_appdynamics_insights.py` (new) | 39 passed |
| The four AppDynamics unit files plus `test_renderer_completeness.py` and `test_client_classification.py` | 305 passed, 1 failed: the QVD citation test, which fails the same way on `main` |
| `tests/e2e/test_appdynamics_connection.py` | 13 passed |

## Not verified

- **No live Controller or Events Service.** Everything below is from
  documentation or from open-source AppDynamics tooling, exercised only against
  the synthetic transport.
- **Call graph route.** `getCallGraphRoot`, its `rsdId` and `timeRange`
  parameters and the node fields come from the vendor's open-source extractor
  (last updated 2021), not from documentation. Whether current Controllers
  serve it to Basic or API-client credentials without a UI session is unknown.
- **Exit call shape on the documented API.** The docs name `need-exit-calls`
  but show no example; the field names read here are the ones the UI route
  returns. Unknown names leave the column empty rather than failing.
- **Mobile field names** (`groupid`, `crashfunction`, `networkrequesttime`,
  `httpstatuscode`, ...) are the documented ones; whether a given account
  populates them, and whether `avg()` and `>=` behave as written on these
  fields, was not run.
- **Whether a field list comes back when the window holds no events** is
  unknown; the error then says to widen the window.
