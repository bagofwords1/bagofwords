"""Optional Analytics (ADQL) for the AppDynamics client.

ADQL runs against the Events Service: a different origin, a different
account name and a different secret from the Controller. The contract:

- off by default: an existing connection makes no Events traffic at all and
  an explicit ADQL query says how to turn it on;
- on: one read-only query is one POST to the configured origin, with no APM
  lookup first, and each host only ever sees its own credentials;
- the response's ordered fields and rows become a DataFrame as they are
  (aliases, zero, null, empty-with-columns); an error or a malformed reply is
  an error, never an empty success;
- work is bounded and failures are named by category without echoing the
  upstream body or any secret;
- only the approved event types are reachable, whatever the query text says.

Everything is synthetic: see `appdynamics_synthetic.py`.
"""
from __future__ import annotations

import json

import pytest
import requests

from app.data_sources.clients.appdynamics_client import AppDynamicsClient
from tests.unit.appdynamics_synthetic import (  # noqa: F401  (fixtures)
    APPS_URL, CONTROLLER, EVENTS, EVENTS_QUERY_URL, HOUR_END_MS, HOUR_START_MS, TOKEN_URL,
    Response, clock, greenhouse, install_controller, transport,
)

CONTROLLER_SECRETS = ("controller-pw", "controller-oauth-secret", "tok-1")
ANALYTICS_KEY = "analytics-key-AAAA"
MOBILE_QUERY = "SELECT mobileappname, mobileappversion, count(*) FROM mobile_snapshots"
BROWSER_QUERY = "SELECT appkey, count(*) FROM browser_records"


def _client(**kw):
    defaults = dict(controller_url=CONTROLLER, account_name="greenhouse",
                    username="reader", password="controller-pw")
    defaults.update(kw)
    return AppDynamicsClient(**defaults)


def _analytics_client(**kw):
    defaults = dict(analytics_enabled=True, events_service_url=EVENTS,
                    analytics_account_name="greenhouse-global_a1b2", analytics_api_key=ANALYTICS_KEY)
    defaults.update(kw)
    return _client(**defaults)


def _envelope(fields, results, **extra):
    return [{"label": "0", "fields": [f if isinstance(f, dict) else {"label": f, "field": f, "type": "string"}
                                      for f in fields],
             "results": results, "moreData": False, "schema": "mobile_snapshots", **extra}]


VERSIONS = _envelope(["mobileappname", "mobileappversion",
                      {"label": "count(*)", "field": "*", "type": "integer", "aggregation": "count"}],
                     [["org.example.sprout", "3.0", 32], ["org.example.sprout", "3.1", 18]])


def _adql(query=MOBILE_QUERY, **kw):
    return {"table": "adql", "query": query, "start_time": HOUR_START_MS, "end_time": HOUR_END_MS,
            "limit": 100, **kw}


# ── off by default ───────────────────────────────────────────────────────────

def test_a_connection_without_analytics_makes_no_events_traffic(transport, clock):
    install_controller(transport, greenhouse())
    c = _client()
    assert len(c.execute_query({"table": "applications"})) == 2
    assert c.test_connection()["success"] is True
    names = {t.name for t in c.get_schemas()}
    assert not ({"adql", "browser_records", "mobile_snapshots"} & names)
    assert not transport.to(EVENTS)


def test_explicit_adql_without_analytics_explains_the_setup(transport, clock):
    install_controller(transport, greenhouse())
    with pytest.raises(ValueError) as exc:
        _client().execute_query(_adql())
    message = str(exc.value)
    assert "Analytics" in message and "Events Service URL" in message
    assert not transport.calls


@pytest.mark.parametrize("missing", ["events_service_url", "analytics_account_name", "analytics_api_key"])
def test_incomplete_settings_are_named_and_send_nothing(transport, clock, missing):
    install_controller(transport, greenhouse())
    c = _analytics_client(**{missing: None})
    with pytest.raises(ValueError) as exc:
        c.execute_query(_adql())
    labels = {"events_service_url": "Events Service URL", "analytics_account_name": "Global Account Name",
              "analytics_api_key": "Analytics API Key"}
    assert labels[missing] in str(exc.value)
    assert not transport.to(EVENTS)
    result = c.test_connection()
    assert labels[missing] in result["message"]
    assert result["capabilities"]["controller"]["status"] == "ok"
    if missing == "analytics_api_key":
        # A credential, not configuration: on a per-user connection a member
        # without a key is still connected. The service decides whether the
        # shared credentials may go without one (see the e2e test).
        assert result["capabilities"]["analytics"]["status"] == "no_key"
    else:
        assert result["capabilities"]["analytics"]["status"] == "incomplete"
    # The Controller answered: this client is healthy for Controller queries.
    # Refusing to SAVE such settings is the service's rule (see the e2e test).
    assert result["success"] is True
    assert not transport.to(EVENTS)


# ── one query, one POST, separate credentials ────────────────────────────────

def test_one_query_is_one_post_with_no_apm_lookup(transport, clock):
    transport.post(EVENTS_QUERY_URL, VERSIONS)
    df = _analytics_client().execute_query(_adql())

    assert len(transport.calls) == 1, "no application lookup before an ADQL query"
    call = transport.calls[0]
    assert (call.method, call.url) == ("POST", EVENTS_QUERY_URL)
    assert call.params == {"start": HOUR_START_MS, "end": HOUR_END_MS, "limit": 100} or call.params == {
        "start": str(HOUR_START_MS), "end": str(HOUR_END_MS), "limit": "100"}
    assert call.body == MOBILE_QUERY
    headers = {k.lower(): v for k, v in call.headers.items()}
    assert headers["x-events-api-accountname"] == "greenhouse-global_a1b2"
    assert headers["x-events-api-key"] == ANALYTICS_KEY
    assert headers["content-type"] == "application/vnd.appd.events+text;v=2"
    assert headers["accept"] == "application/vnd.appd.events+json;v=2"
    assert call.kwargs.get("allow_redirects") is False

    assert list(df.columns) == ["mobileappname", "mobileappversion", "count(*)"]
    assert len(df) == 2
    assert int(df["count(*)"].sum()) == 50
    assert dict(zip(df["mobileappversion"], df["count(*)"])) == {"3.0": 32, "3.1": 18}


def test_default_window_is_the_last_hour_of_the_clock(transport, clock):
    transport.post(EVENTS_QUERY_URL, VERSIONS)
    _analytics_client().execute_query({"table": "adql", "query": MOBILE_QUERY})
    params = transport.calls[0].params
    assert (int(params["start"]), int(params["end"])) == (HOUR_START_MS, HOUR_END_MS)


@pytest.mark.parametrize("controller_auth", ["basic", "oauth"])
def test_each_host_only_sees_its_own_credentials(transport, clock, controller_auth):
    install_controller(transport, greenhouse())
    transport.post(TOKEN_URL, {"access_token": "tok-1", "expires_in": 300})
    transport.post(EVENTS_QUERY_URL, VERSIONS)
    kw = {} if controller_auth == "basic" else dict(
        username=None, password=None, client_name="bow_api", client_secret="controller-oauth-secret")
    c = _analytics_client(**kw)
    c.execute_query({"table": "tiers"})
    c.execute_query({"table": "eum_applications"})
    c.execute_query(_adql())
    c.test_connection()

    events_calls, controller_calls = transport.to(EVENTS), transport.to(CONTROLLER)
    assert events_calls and controller_calls
    assert len(events_calls) + len(controller_calls) == len(transport.calls)
    for call in events_calls:
        wire = call.everything()
        assert call.auth is None and "Authorization" not in call.headers and "Cookie" not in call.headers
        assert not any(secret in wire for secret in CONTROLLER_SECRETS)
        # The Controller account is a different identifier from the Analytics one.
        assert call.headers["X-Events-API-AccountName"] == "greenhouse-global_a1b2"
    for call in controller_calls:
        wire = call.everything()
        assert ANALYTICS_KEY not in wire and "greenhouse-global_a1b2" not in wire
        assert not any(k.lower().startswith("x-events-api") for k in call.headers)
    # Separate sessions: no shared cookie jar or connection state.
    assert {c.session for c in events_calls}.isdisjoint({c.session for c in controller_calls})


def test_two_principals_use_their_own_keys(transport, clock):
    seen = []

    def per_key(call):
        seen.append(call.headers["X-Events-API-Key"])
        count = 7 if call.headers["X-Events-API-Key"] == "key-ada" else 3
        return _envelope([{"label": "n", "field": "*", "type": "integer"}], [[count]])

    transport.post(EVENTS_QUERY_URL, per_key)
    ada = _analytics_client(analytics_api_key="key-ada").execute_query(_adql("SELECT count(*) AS n FROM browser_records"))
    bo = _analytics_client(analytics_api_key="key-bo").execute_query(_adql("SELECT count(*) AS n FROM browser_records"))
    assert (int(ada["n"].iloc[0]), int(bo["n"].iloc[0])) == (7, 3)
    assert seen == ["key-ada", "key-bo"]


def test_events_url_forms_resolve_to_one_origin(transport, clock):
    transport.post(EVENTS_QUERY_URL, VERSIONS)
    for url in (EVENTS, EVENTS + "/", EVENTS + "/events", EVENTS + "/events/query", "events.invalid"):
        _analytics_client(events_service_url=url).execute_query(_adql())
    assert {c.url for c in transport.calls} == {EVENTS_QUERY_URL}


@pytest.mark.parametrize("url", ["ftp://events.invalid", "https://user:pw@events.invalid",
                                 "https://events.invalid/events?x=1", "https://", "javascript:alert(1)"])
def test_unusable_events_urls_are_rejected_before_any_request(transport, clock, url):
    with pytest.raises(ValueError, match="Events Service URL"):
        _analytics_client(events_service_url=url).execute_query(_adql())
    assert not transport.calls


# ── response decoding ────────────────────────────────────────────────────────

def test_aliases_order_zero_and_null_survive(transport, clock):
    transport.post(EVENTS_QUERY_URL, _envelope(
        [{"label": "app", "field": "appkey", "type": "string"},
         {"label": "hits", "field": "*", "type": "integer", "aggregation": "count"},
         {"label": "p95", "field": "metrics.x", "type": "float"},
         {"label": "at", "field": "eventTimestamp", "type": "date"}],
        [["EUM-B", 0, None, "2030-01-01T00:10:00.000Z"], ["EUM-A", 4, 1.5, "2030-01-01T00:05:00.000Z"]]))
    df = _analytics_client().execute_query(_adql(BROWSER_QUERY))
    assert list(df.columns) == ["app", "hits", "p95", "at"]
    assert list(df["app"]) == ["EUM-B", "EUM-A"], "row order is the service's order"
    assert df["hits"].iloc[0] == 0
    assert df["p95"].isna().tolist() == [True, False]
    assert df["at"].iloc[1] == "2030-01-01T00:05:00.000Z"


def test_empty_result_keeps_its_columns(transport, clock):
    transport.post(EVENTS_QUERY_URL, _envelope(["appkey", {"label": "count(*)", "field": "*", "type": "integer"}], []))
    df = _analytics_client().execute_query(_adql(BROWSER_QUERY))
    assert len(df) == 0 and list(df.columns) == ["appkey", "count(*)"]


def test_rows_are_counted_inside_the_result_group(transport, clock):
    # One envelope holding three rows is three rows, not one.
    transport.post(EVENTS_QUERY_URL, _envelope(["appkey"], [["a"], ["b"], ["c"]]))
    assert len(_analytics_client().execute_query(_adql(BROWSER_QUERY))) == 3


def test_nested_field_groups_are_flattened_in_field_order(transport, clock):
    fields = [{"label": "mobileappname", "field": "mobileappname", "type": "string", "fields": [
        {"label": "mobileappversion", "field": "mobileappversion", "type": "string"},
        {"label": "count(*)", "field": "*", "type": "integer", "aggregation": "count"}]}]
    results = [["org.example.sprout", [["3.0", 32], ["3.1", 18]]], ["org.example.vent", [["1.0", 0]]]]
    transport.post(EVENTS_QUERY_URL, _envelope(fields, results))
    df = _analytics_client().execute_query(_adql())
    assert list(df.columns) == ["mobileappname", "mobileappversion", "count(*)"]
    assert df.values.tolist() == [["org.example.sprout", "3.0", 32], ["org.example.sprout", "3.1", 18],
                                  ["org.example.vent", "1.0", 0]]


def test_browser_grouping_omits_the_inactive_app_and_says_nothing_about_inventory(transport, clock):
    install_controller(transport, greenhouse())
    transport.post(EVENTS_QUERY_URL, _envelope(
        ["appkey", {"label": "count(*)", "field": "*", "type": "integer"}], [["EUM-CANOPY", 600]]))
    c = _analytics_client()
    events = c.execute_query(_adql(BROWSER_QUERY))
    inventory = c.execute_query({"table": "eum_applications"})
    assert len(events) == 1
    assert len(inventory[inventory["kind"] == "browser"]) == 2


def test_truncation_is_reported(transport, clock):
    transport.post(EVENTS_QUERY_URL, _envelope(["appkey"], [["a"], ["b"]], moreData=True, total=9))
    df = _analytics_client().execute_query(_adql(BROWSER_QUERY, limit=2))
    assert df.attrs["truncated"] is True
    transport.post(EVENTS_QUERY_URL, _envelope(["appkey"], [["a"]]))
    assert _analytics_client().execute_query(_adql(BROWSER_QUERY)).attrs["truncated"] is False


BAD_BODIES = {
    "row_too_wide": _envelope(["a", "b"], [["x", 1, "extra"]]),
    "row_too_narrow": _envelope(["a", "b"], [["x"]]),
    "row_not_a_list": _envelope(["a"], ["x"]),
    "no_fields": [{"results": [["x"]]}],
    "no_results": [{"fields": [{"label": "a"}]}],
    "error_envelope": [{"error": "Query failed", "message": "boom SECRET-ROW-VALUE"}],
    "error_object": {"statusCode": 500, "code": "Internal", "message": "boom SECRET-ROW-VALUE"},
    "two_results": _envelope(["a"], [["x"]]) + _envelope(["a"], [["y"]]),
    "empty_list": [],
    "html": Response(None, text="<html>SECRET-ROW-VALUE</html>"),
    "not_json": Response(None, text="SECRET-ROW-VALUE"),
}


@pytest.mark.parametrize("name", sorted(BAD_BODIES))
def test_a_bad_reply_is_an_error_never_an_empty_success(transport, clock, name):
    transport.post(EVENTS_QUERY_URL, BAD_BODIES[name])
    with pytest.raises(RuntimeError) as exc:
        _analytics_client().execute_query(_adql(BROWSER_QUERY))
    assert "SECRET-ROW-VALUE" not in str(exc.value)
    assert ANALYTICS_KEY not in str(exc.value)


# ── limits and errors ────────────────────────────────────────────────────────

STATUS_CATEGORIES = {401: "authentication", 403: "authorization", 429: "rate limit",
                     500: "unavailable", 503: "unavailable", 400: "rejected"}


@pytest.mark.parametrize("status", sorted(STATUS_CATEGORIES))
def test_http_failures_are_categorised_sanitised_and_not_replayed(transport, clock, status):
    body = {"statusCode": status, "message": f"detail with {ANALYTICS_KEY} and <b>markup</b>",
            "sample": "SECRET-ROW-VALUE"}
    transport.post(EVENTS_QUERY_URL, Response(body, status=status))
    with pytest.raises(RuntimeError) as exc:
        _analytics_client().execute_query(_adql(BROWSER_QUERY))
    message = str(exc.value)
    assert STATUS_CATEGORIES[status] in message.lower()
    assert ANALYTICS_KEY not in message and "SECRET-ROW-VALUE" not in message
    assert transport.count(EVENTS_QUERY_URL) == 1, "a failed query is not replayed"


@pytest.mark.parametrize("error", [requests.exceptions.Timeout("slow"),
                                   requests.exceptions.ConnectionError(f"refused {ANALYTICS_KEY}")])
def test_transport_failures_are_unavailable_and_not_replayed(transport, clock, error):
    transport.post(EVENTS_QUERY_URL, error)
    with pytest.raises(RuntimeError) as exc:
        _analytics_client().execute_query(_adql(BROWSER_QUERY))
    assert "unavailable" in str(exc.value).lower() and ANALYTICS_KEY not in str(exc.value)
    assert transport.count(EVENTS_QUERY_URL) == 1


def test_redirects_are_refused_not_followed(transport, clock):
    transport.post(EVENTS_QUERY_URL, Response(None, status=307, text="",
                                              headers={"Location": "https://elsewhere.invalid/events/query"}))
    with pytest.raises(RuntimeError, match="(?i)redirect"):
        _analytics_client().execute_query(_adql(BROWSER_QUERY))
    assert len(transport.calls) == 1


def test_oversized_replies_are_refused(transport, clock, monkeypatch):
    monkeypatch.setattr("app.data_sources.clients.appdynamics_events.MAX_RESPONSE_BYTES", 2000)
    transport.post(EVENTS_QUERY_URL, _envelope(["a"], [["x" * 50] for _ in range(200)]))
    with pytest.raises(RuntimeError, match="(?i)too large"):
        _analytics_client().execute_query(_adql(BROWSER_QUERY))


@pytest.mark.parametrize("window", [
    {"start_time": HOUR_START_MS - 400 * 86_400_000, "end_time": HOUR_END_MS},
    {"start_time": HOUR_END_MS, "end_time": HOUR_START_MS},
    {"start_time": HOUR_START_MS, "end_time": None},
    {"start_time": None, "end_time": None, "duration_in_mins": 60 * 24 * 400},
    {"start_time": "yesterday", "end_time": "now"},
])
def test_unbounded_or_inverted_windows_send_nothing(transport, clock, window):
    with pytest.raises(ValueError):
        _analytics_client().execute_query({**_adql(BROWSER_QUERY), **window})
    assert not transport.calls


def test_no_more_than_a_single_query_allows_is_ever_requested(transport, clock):
    # 1,000 is the Events API's documented ceiling for a single query, written
    # out here so a change to the client's constant has to change this too.
    transport.post(EVENTS_QUERY_URL, _envelope(["a"], [[str(i)] for i in range(5)]))
    c = _analytics_client()
    for asked in (10**9, 10_000, 1_001):
        c.execute_query(_adql(BROWSER_QUERY, limit=asked))
        assert int(transport.calls[-1].params["limit"]) == 1000
    c.execute_query(_adql(BROWSER_QUERY, limit=250))
    assert int(transport.calls[-1].params["limit"]) == 250
    df = c.execute_query(_adql(BROWSER_QUERY, limit=2))
    assert len(df) == 2, "rows beyond the requested limit are dropped even if the service sends them"
    assert df.attrs["truncated"] is True


@pytest.mark.parametrize("returned,truncated", [(1000, True), (999, False)])
def test_a_page_the_service_capped_is_reported_as_cut_short(transport, clock, returned, truncated):
    # Asked for more than one query can return: the service answers with a
    # full page and no `moreData`. That is not known to be everything.
    transport.post(EVENTS_QUERY_URL, _envelope(["a"], [[str(i)] for i in range(returned)]))
    df = _analytics_client().execute_query(_adql(BROWSER_QUERY, limit=5000))
    assert len(df) == returned
    assert df.attrs["truncated"] is truncated


# ── scope ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("query", [
    "SELECT count(*) FROM transactions",
    "SELECT * FROM logs",
    "select * from  Transactions limit 5",
    "SELECT count(*) FROM session_records",
    "SELECT count(*) FROM mobile_crash_reports",
    "SELECT count(*) FROM mobile_session_records",
    "SELECT count(*) FROM synth_session_records",
    "SELECT 'FROM browser_records' FROM transactions",
    "SELECT `FROM browser_records` FROM custom_billing",
])
def test_any_event_type_is_sent_to_the_events_service_unchanged(transport, clock, query):
    transport.post(EVENTS_QUERY_URL, _envelope([{"label": "count(*)", "field": "*", "type": "integer"}], [[7]]))
    df = _analytics_client().execute_query(_adql(query))
    assert transport.calls[-1].body == query
    assert df.iloc[0, 0] == 7


@pytest.mark.parametrize("query", [
    "SELECT * FROM browser_records, transactions",
    "SELECT * FROM browser_records FROM transactions",
    "SELECT * FROM",
    "SELECT appkey",
])
def test_the_shape_of_the_from_clause_is_the_services_to_judge(transport, clock, query):
    transport.post(EVENTS_QUERY_URL, Response({"message": "bad query"}, status=400))
    with pytest.raises(Exception) as raised:
        _analytics_client().execute_query(_adql(query))
    assert [c.body for c in transport.to(EVENTS)] == [query]
    assert "AppDynamics Analytics" in str(raised.value)


def test_an_event_type_the_service_does_not_have_is_the_services_error(transport, clock):
    transport.post(EVENTS_QUERY_URL, Response({"message": "unknown event type no_such_type"}, status=400))
    with pytest.raises(Exception) as raised:
        _analytics_client().execute_query(_adql("SELECT count(*) FROM no_such_type"))
    assert len(transport.to(EVENTS)) == 1, "the service was asked; nothing was decided locally"
    assert "AppDynamics Analytics" in str(raised.value)
    assert "not available on this connection" not in str(raised.value)


@pytest.mark.parametrize("query", [
    "SELECT * FROM browser_records; SELECT * FROM transactions",
    "DELETE FROM browser_records",
    "FROM browser_records SELECT *",
    "SELECT * FROM browser_records WHERE x = 'unterminated",
    "",
    None,
    ["SELECT * FROM browser_records", "SELECT * FROM browser_records"],
])
def test_only_one_read_only_statement_is_sent(transport, clock, query):
    with pytest.raises(ValueError):
        _analytics_client().execute_query(_adql(query))
    assert not transport.calls


@pytest.mark.parametrize("query", [
    "SELECT * FROM browser_records SINCE 30 days",
    "SELECT * FROM browser_records WHERE a = 1 since 1 hour until 5 minutes",
])
def test_the_window_is_set_once_through_the_spec(transport, clock, query):
    with pytest.raises(ValueError, match="start_time"):
        _analytics_client().execute_query(_adql(query))
    assert not transport.calls


@pytest.mark.parametrize("query", [
    "SELECT appkey, count(*) FROM browser_records WHERE pagename = 'transactions FROM logs'",
    "select mobileappversion from MOBILE_SNAPSHOTS where note = 'since; yesterday'",
    "SELECT `from`, count(*) FROM browser_records",
])
def test_literals_do_not_confuse_the_scope_check(transport, clock, query):
    transport.post(EVENTS_QUERY_URL, _envelope(["a"], []))
    _analytics_client().execute_query(_adql(query))
    assert transport.calls[-1].body == query, "the query text is sent unchanged"


def test_controller_events_table_is_still_its_own_operation(transport, clock):
    install_controller(transport, greenhouse())
    transport.get(f"{APPS_URL}/7101/events", [{"id": 1, "type": "APPLICATION_ERROR", "severity": "ERROR"}])
    df = _analytics_client().execute_query({"table": "events", "application": "Sensor Relay"})
    assert list(df["type"]) == ["APPLICATION_ERROR"]
    assert not transport.to(EVENTS)


# ── catalog and connection test ──────────────────────────────────────────────

def test_catalog_describes_the_browser_and_mobile_event_types_when_enabled(transport, clock):
    install_controller(transport, greenhouse())
    transport.post(EVENTS_QUERY_URL, _envelope([{"label": "count(*)", "field": "*", "type": "integer"}], [[0]]))
    tables = {t.name: t for t in _analytics_client().get_schemas()}
    assert {"browser_records", "mobile_snapshots"} <= set(tables)
    assert not ({"transactions", "logs"} & set(tables))
    assert "suggest" in tables["browser_records"].description.lower()
    assert {"applications", "eum_applications"} <= set(tables)


def test_catalog_marks_an_inaccessible_event_type(transport, clock):
    install_controller(transport, greenhouse())

    def by_type(call):
        if "mobile_snapshots" in call.body:
            return Response({"message": "no"}, status=403)
        return _envelope([{"label": "count(*)", "field": "*", "type": "integer"}], [[0]])

    transport.post(EVENTS_QUERY_URL, by_type)
    tables = {t.name: t for t in _analytics_client().get_schemas()}
    assert "not accessible" in tables["mobile_snapshots"].description.lower()
    assert "not accessible" not in tables["browser_records"].description.lower()


def test_connection_test_reports_analytics_independently(transport, clock):
    install_controller(transport, greenhouse())
    transport.post(EVENTS_QUERY_URL, _envelope([{"label": "count(*)", "field": "*", "type": "integer"}], [[12]]))
    result = _analytics_client().test_connection()
    assert result["success"] is True
    assert result["capabilities"]["analytics"]["status"] == "ok"
    assert result["capabilities"]["browser_applications"]["count"] == 2
    # A probe counts; it never carries event rows back.
    assert all("SELECT count(*)" in c.body for c in transport.to(EVENTS))
    assert "12" not in json.dumps(result["capabilities"]["analytics"])


@pytest.mark.parametrize("status,category", [(401, "authentication"), (403, "authorization"), (503, "unavailable")])
def test_failed_analytics_is_reported_without_failing_the_controller(transport, clock, status, category):
    install_controller(transport, greenhouse())
    transport.post(EVENTS_QUERY_URL, Response({"message": f"nope {ANALYTICS_KEY}"}, status=status))
    c = _analytics_client()
    result = c.test_connection()
    # This result feeds the connection's health: an Events Service problem
    # must not read as "the connection is down".
    assert result["success"] is True and result["connectivity"] is True
    assert result["capabilities"]["controller"]["status"] == "ok"
    analytics = result["capabilities"]["analytics"]
    assert analytics["status"] == category
    assert analytics["detail"] and ANALYTICS_KEY not in json.dumps(result)
    assert "not working" in result["message"] and "Controller queries are unaffected" in result["message"]
    # Controller queries keep working on the very same client.
    assert len(c.execute_query({"table": "tiers"})) == 2
