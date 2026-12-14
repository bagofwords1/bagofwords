"""AppDynamics: looking inside a snapshot, discovering Analytics fields, and
the Mobile crash and health views.

Everything runs against the strict synthetic transport: a request the test
did not script fails it. The call-graph replies follow the shape the open
AppDynamics tooling reads (`getCallGraphRoot`); no live Controller is used.
"""
from __future__ import annotations

import pytest

from app.data_sources.clients.appdynamics_client import AppDynamicsClient
from tests.unit.appdynamics_synthetic import (  # noqa: F401  (fixtures)
    APPS_URL, CONTROLLER, EVENTS, EVENTS_QUERY_URL, HOUR_END_MS, HOUR_START_MS, Response,
    clock, greenhouse, install_controller, transport,
)

ANALYTICS_KEY = "analytics-key-do-not-leak"
SNAPSHOTS_URL = f"{APPS_URL}/7101/request-snapshots"
GRAPH_URL = f"{CONTROLLER}/controller/restui/snapshot/getCallGraphRoot"
WINDOW = {"start_time": HOUR_START_MS, "end_time": HOUR_END_MS}
START = HOUR_START_MS + 60_000


def _client(**kw):
    defaults = dict(controller_url=CONTROLLER, account_name="greenhouse",
                    username="reader", password="controller-pw")
    defaults.update(kw)
    return AppDynamicsClient(**defaults)


def _analytics_client(**kw):
    return _client(analytics_enabled=True, events_service_url=EVENTS,
                   analytics_account_name="greenhouse-global_a1b2", analytics_api_key=ANALYTICS_KEY, **kw)


def _segment(segment_id, guid="guid-1", took=900, deep=True, **extra):
    return {"id": segment_id, "requestGUID": guid, "timeTakenInMilliSecs": took,
            "hasDeepDiveData": deep, "serverStartTime": START, "userExperience": "SLOW", **extra}


def _node(method, ms, children=(), cls="org.example.Relay", line=10, exits=()):
    return {"type": "JAVA", "className": cls, "methodName": method, "lineNumber": line,
            "timeSpentInMilliSec": ms, "children": list(children), "exitCalls": list(exits)}


SQL = "SELECT * FROM readings WHERE sensor = ?"
GRAPH = [_node("handle", 900, children=[
    _node("validate", 100, line=20),
    _node("load", 700, line=30, children=[
        _node("executeQuery", 600, cls="org.example.Dao", line=40,
              exits=[{"timeTakenInMillis": 580, "type": "JDBC", "detailString": SQL}]),
    ]),
])]


# ── snapshots: segments and exit calls (documented API) ──────────────────────

def test_listing_snapshots_is_unchanged_and_one_guid_returns_every_segment(transport, clock):
    install_controller(transport, greenhouse())
    transport.get(SNAPSHOTS_URL, [_segment(1), _segment(2)])
    c = _client()

    c.execute_query({"table": "snapshots", "application": "Sensor Relay", **WINDOW})
    listing = transport.to(SNAPSHOTS_URL)[-1].params
    assert listing["first-in-chain"] == "true" and "guids" not in listing

    df = c.execute_query({"table": "snapshots", "application": "Sensor Relay",
                          "request_guid": "guid-1", **WINDOW})
    one = transport.to(SNAPSHOTS_URL)[-1].params
    assert one["guids"] == "guid-1" and "first-in-chain" not in one
    assert list(df["id"]) == [1, 2]


@pytest.mark.parametrize("key", ["exitCalls", "snapshotExitCalls"])
def test_exit_calls_are_one_row_each_with_the_statement_and_its_time(transport, clock, key):
    install_controller(transport, greenhouse())
    transport.get(SNAPSHOTS_URL, [
        _segment(1, **{key: [
            {"exitPointName": "JDBC", "detailString": SQL, "timeTakenInMillis": 580, "count": 3,
             "errorCount": 0, "callingMethod": "Dao.executeQuery", "toComponentId": "{[UNRESOLVED][12]}"},
            {"exitPointName": "HTTP", "detailString": "https://vent.invalid/api", "timeTakenInMillis": 40},
        ]}),
        _segment(2),                       # a segment with no exit calls adds no row
    ])
    df = _client().execute_query({"table": "snapshot_exit_calls", "application": "Sensor Relay", **WINDOW})

    assert transport.to(SNAPSHOTS_URL)[-1].params["need-exit-calls"] == "true"
    assert list(df["exit_type"]) == ["JDBC", "HTTP"]
    assert list(df["detail"]) == [SQL, "https://vent.invalid/api"]
    assert list(df["time_ms"]) == [580, 40]
    assert set(df["segment_id"]) == {1} and set(df["application_name"]) == {"Sensor Relay"}
    assert not transport.to(GRAPH_URL), "exit calls never use the UI route"


# ── call graph (the Controller UI's route) ───────────────────────────────────

def test_a_call_graph_is_rows_in_call_order_with_own_time(transport, clock):
    install_controller(transport, greenhouse())
    transport.get(SNAPSHOTS_URL, [_segment(41), _segment(42, deep=False)])
    transport.get(GRAPH_URL, GRAPH)
    df = _client().execute_query({"table": "snapshot_call_graph", "application": "Sensor Relay",
                                  "request_guid": "guid-1", **WINDOW})

    (call,) = transport.to(GRAPH_URL)      # only the segment that has a call graph is opened
    assert call.params["rsdId"] in (41, "41")
    half = 30 * 60_000
    assert call.params["timeRange"] == f"Custom_Time_Range.BETWEEN_TIMES.{START + half}.{START - half}.60"

    assert list(df["method_name"]) == ["handle", "validate", "load", "executeQuery"]
    assert list(df["depth"]) == [0, 1, 1, 2]
    assert list(df["parent"].astype("Int64").fillna(-1)) == [-1, 0, 0, 2]
    assert list(df["total_ms"]) == [900, 100, 700, 600]
    assert list(df["self_ms"]) == [100, 100, 100, 600]
    assert df.iloc[3]["exit_detail"] == SQL and df.iloc[3]["exit_ms"] == 580
    assert df.attrs["segments"] == 2 and df.attrs["segments_with_call_graph"] == 1


def test_a_snapshot_without_a_captured_call_graph_is_empty_and_says_so(transport, clock):
    install_controller(transport, greenhouse())
    transport.get(SNAPSHOTS_URL, [_segment(41, deep=False)])
    df = _client().execute_query({"table": "snapshot_call_graph", "application": "Sensor Relay",
                                  "request_guid": "guid-1", **WINDOW})
    assert df.empty and "no call graph" in df.attrs["note"]
    assert not transport.to(GRAPH_URL)


@pytest.mark.parametrize("reply, reason", [
    (Response({"message": "no"}, status=403), "denied"),
    (Response(None, status=404), "unsupported"),
    (Response(text="<html>Sign in</html>"), "malformed"),
    (Response({"unexpected": True}), "malformed"),
    (Response(None, status=503), "unavailable"),
])
def test_a_refused_call_graph_is_an_error_not_an_empty_graph(transport, clock, reply, reason):
    install_controller(transport, greenhouse())
    transport.get(SNAPSHOTS_URL, [_segment(41)])
    transport.get(GRAPH_URL, reply)
    with pytest.raises(RuntimeError) as raised:
        _client().execute_query({"table": "snapshot_call_graph", "application": "Sensor Relay",
                                 "request_guid": "guid-1", **WINDOW})
    message = str(raised.value)
    assert reason in message and "not 'no call graph'" in message
    assert "snapshot_exit_calls" in message, "the error names what still works"


@pytest.mark.parametrize("spec, match", [
    ({"application": "Sensor Relay"}, "request_guid"),
    ({"request_guid": "guid-1"}, "one application"),
])
def test_a_call_graph_needs_one_application_and_one_snapshot(transport, clock, spec, match):
    install_controller(transport, greenhouse())
    with pytest.raises(ValueError, match=match):
        _client().execute_query({"table": "snapshot_call_graph", **spec, **WINDOW})
    assert not transport.to(GRAPH_URL)


def test_a_snapshot_outside_the_window_is_not_found_rather_than_empty(transport, clock):
    install_controller(transport, greenhouse())
    transport.get(SNAPSHOTS_URL, [])
    with pytest.raises(ValueError, match="time range"):
        _client().execute_query({"table": "snapshot_call_graph", "application": "Sensor Relay",
                                 "request_guid": "guid-9", **WINDOW})


def test_a_very_deep_call_graph_is_walked_without_recursion(transport, clock):
    install_controller(transport, greenhouse())
    deep = _node("leaf", 1)
    for level in range(3_000):
        deep = _node(f"m{level}", 1, children=[deep])
    transport.get(SNAPSHOTS_URL, [_segment(41)])
    transport.get(GRAPH_URL, [deep])
    df = _client().execute_query({"table": "snapshot_call_graph", "application": "Sensor Relay",
                                  "request_guid": "guid-1", "limit": 50_000, **WINDOW})
    assert len(df) == 3_001 and df["depth"].max() == 3_000


# ── hotspots ─────────────────────────────────────────────────────────────────

def test_hotspots_rank_own_time_across_the_slowest_snapshots(transport, clock):
    install_controller(transport, greenhouse())
    transport.get(SNAPSHOTS_URL, [
        _segment(1, guid="a", took=900), _segment(2, guid="b", took=800),
        _segment(3, guid="c", took=50),                 # not among the two slowest
        _segment(4, guid="d", took=5_000, deep=False),  # slow, but nothing was captured
    ])
    transport.get(GRAPH_URL, GRAPH)
    df = _client().execute_query({"table": "snapshot_hotspots", "application": "Sensor Relay",
                                  "max_snapshots": 2, **WINDOW})

    assert sorted(c.params["rsdId"] for c in transport.to(GRAPH_URL)) in ([1, 2], ["1", "2"])
    assert transport.to(SNAPSHOTS_URL)[-1].params.get("first-in-chain") is None
    top = df.iloc[0]
    assert (top["kind"], top["name"], top["self_ms"], top["snapshots"]) == ("exit_call", SQL, 1160, 2)
    methods = df[df["kind"] == "method"].set_index("name")["self_ms"].to_dict()
    # A caller is charged for its own time only, and a method that wraps an
    # exit call is charged for what is left after the call.
    assert methods == {
        "org.example.Relay.handle:10": 200, "org.example.Relay.validate:20": 200,
        "org.example.Relay.load:30": 200, "org.example.Dao.executeQuery:40": 40,
    }
    assert df.attrs["segments_examined"] == 2 and df.attrs["segments_with_call_graph"] == 3


def test_hotspots_fail_loudly_when_call_graphs_are_refused(transport, clock):
    install_controller(transport, greenhouse())
    transport.get(SNAPSHOTS_URL, [_segment(1)])
    transport.get(GRAPH_URL, Response({"message": "no"}, status=403))
    with pytest.raises(RuntimeError, match="denied"):
        _client().execute_query({"table": "snapshot_hotspots", "application": "Sensor Relay", **WINDOW})


# ── Analytics: event types and fields ────────────────────────────────────────

def _envelope(fields, results, **extra):
    return [{"label": "0", "fields": [f if isinstance(f, dict) else {"label": f, "field": f, "type": "string"}
                                      for f in fields],
             "results": results, "moreData": False, **extra}]


def _count(label="count(*)"):
    return {"label": label, "field": "*", "type": "integer", "aggregation": "count"}


def _by_query(replies: dict):
    def answer(call):
        assert call.body in replies, f"unscripted ADQL: {call.body}"
        return replies[call.body]
    return answer


def test_the_event_type_list_uses_documented_names_and_makes_no_request(transport, clock):
    df = _analytics_client().execute_query({"table": "analytics_event_types"})
    names = set(df["event_type"])
    assert {"transactions", "logs", "browser_records", "session_records", "mobile_snapshots",
            "mobile_session_records", "mobile_crash_reports", "synth_session_records"} <= names
    assert not ({"mobile_crashes", "mobile_sessions", "browser_sessions"} & names)
    assert not transport.calls


def test_fields_are_names_and_types_and_never_values(transport, clock):
    secret_value = "4111-1111-1111-1111"
    transport.post(EVENTS_QUERY_URL, _envelope(
        [{"label": "application", "field": "application", "type": "string"},
         {"label": "responseTime", "field": "responseTime", "type": "integer"},
         {"label": "segments.userData.card", "field": "segments.userData.card", "type": "string"}],
        [["Sensor Relay", 412, secret_value]]))
    df = _analytics_client().execute_query({"table": "analytics_fields", "event_type": "transactions", **WINDOW})

    (call,) = transport.to(EVENTS)
    assert call.body == "SELECT * FROM transactions" and str(call.params["limit"]) == "1"
    assert list(df.columns) == ["event_type", "field", "label", "type"]
    assert list(df["field"]) == ["application", "responseTime", "segments.userData.card"]
    assert list(df["type"]) == ["string", "integer", "string"]
    assert secret_value not in df.to_json() and "Sensor Relay" not in df.to_json()


@pytest.mark.parametrize("event_type", [None, "", "transactions; SELECT 1", "a b", "logs WHERE 1=1", 7])
def test_field_discovery_takes_one_plain_event_type_name(transport, clock, event_type):
    with pytest.raises(ValueError, match="event_type"):
        _analytics_client().execute_query({"table": "analytics_fields", "event_type": event_type, **WINDOW})
    assert not transport.calls


def test_these_tables_need_analytics_enabled(transport, clock):
    for table in ("analytics_event_types", "analytics_fields", "mobile_crash_groups"):
        with pytest.raises(Exception, match="(?i)analytics"):
            _client().execute_query({"table": table, "event_type": "logs", **WINDOW})
    assert not transport.calls


# ── Mobile crashes and scorecard ─────────────────────────────────────────────

def test_crash_groups_are_ranked_and_scoped_to_one_app(transport, clock):
    query = ("SELECT groupid, crashfunction, mobileappname, platform, count(*) "
             "FROM mobile_crash_reports WHERE appkey = 'AD-AAB-AAA'")
    transport.post(EVENTS_QUERY_URL, _by_query({query: _envelope(
        ["groupid", "crashfunction", "mobileappname", "platform", _count()],
        [["g1", "-[Sprout load]", "org.example.sprout", "iOS", 3],
         ["g2", "Sprout.save", "org.example.sprout", "Android", 11]])}))
    df = _analytics_client().execute_query({"table": "mobile_crash_groups", "app_key": "AD-AAB-AAA", **WINDOW})
    assert list(df["groupid"]) == ["g2", "g1"] and list(df["crashes"]) == [11, 3]


@pytest.mark.parametrize("value", ["x' OR '1'='1", 'a"b', "a;b", "a\\b", "a`b", 12])
def test_an_app_filter_cannot_change_the_query(transport, clock, value):
    with pytest.raises(ValueError, match="app_key"):
        _analytics_client().execute_query({"table": "mobile_crash_groups", "app_key": value, **WINDOW})
    assert not transport.calls


def test_a_crash_breakdown_adds_a_rate_where_sessions_can_be_counted(transport, clock):
    transport.post(EVENTS_QUERY_URL, _by_query({
        "SELECT mobileappversion, count(*) FROM mobile_crash_reports":
            _envelope(["mobileappversion", _count()], [["3.0", 4], ["3.1", 30]]),
        "SELECT mobileappversion, count(*) FROM mobile_session_records":
            _envelope(["mobileappversion", _count()], [["3.0", 400], ["3.1", 600]]),
    }))
    df = _analytics_client().execute_query({"table": "mobile_crash_breakdown", **WINDOW})
    assert list(df["value"]) == ["3.1", "3.0"]
    assert list(df["crashes_per_session"]) == [0.05, 0.01]


def test_a_breakdown_without_countable_sessions_has_an_unknown_rate_not_zero(transport, clock):
    # Platform is not a field of sessions: only crashes are asked for.
    transport.post(EVENTS_QUERY_URL, _by_query({
        "SELECT platform, count(*) FROM mobile_crash_reports":
            _envelope(["platform", _count()], [["iOS", 4]]),
    }))
    df = _analytics_client().execute_query({"table": "mobile_crash_breakdown", "by": "platform", **WINDOW})
    assert len(transport.to(EVENTS)) == 1
    assert df.iloc[0]["crashes"] == 4 and df["sessions"].isna().all() and df["crashes_per_session"].isna().all()

    # Sessions refused by the key: crashes still answer, the rate stays unknown.
    transport.calls.clear()
    transport.post(EVENTS_QUERY_URL, lambda call: (
        Response({"message": "no"}, status=403) if "mobile_session_records" in call.body
        else _envelope(["carrier", _count()], [["Fern Mobile", 9]])))
    df = _analytics_client().execute_query({"table": "mobile_crash_breakdown", "by": "carrier", **WINDOW})
    assert df.iloc[0]["crashes"] == 9 and df["crashes_per_session"].isna().all()
    assert df.attrs["sessions"] == "authorization"


def test_breakdown_dimensions_are_a_fixed_list(transport, clock):
    with pytest.raises(ValueError, match='"by"'):
        _analytics_client().execute_query({"table": "mobile_crash_breakdown", "by": "userdata.email", **WINDOW})
    assert not transport.calls


SCORE = {
    "SELECT mobileappname, platform, count(*), avg(networkrequesttime) FROM mobile_snapshots":
        _envelope(["mobileappname", "platform", _count(), "avg"],
                  [["org.example.sprout", "iOS", 200, 310.5], ["org.example.sprout", "Android", 100, 420.0]]),
    "SELECT mobileappname, platform, count(*) FROM mobile_snapshots WHERE httpstatuscode >= 400":
        _envelope(["mobileappname", "platform", _count()], [["org.example.sprout", "iOS", 10]]),
    "SELECT mobileappname, platform, count(*) FROM mobile_crash_reports":
        _envelope(["mobileappname", "platform", _count()], [["org.example.sprout", "Android", 7]]),
}


def test_the_scorecard_is_one_row_per_app_and_platform(transport, clock):
    transport.post(EVENTS_QUERY_URL, _by_query(SCORE))
    df = _analytics_client().execute_query({"table": "mobile_app_scorecard", **WINDOW})
    rows = {r["platform"]: r for r in df.to_dict("records")}
    assert rows["iOS"]["requests"] == 200 and rows["iOS"]["http_errors"] == 10
    assert rows["iOS"]["http_error_rate"] == 0.05 and rows["iOS"]["crashes"] == 0
    assert rows["Android"]["http_errors"] == 0 and rows["Android"]["crashes"] == 7
    assert rows["Android"]["avg_request_time_ms"] == 420.0
    assert set(df["coverage"]) == {"complete"}


def test_a_scorecard_part_that_cannot_be_read_is_empty_not_zero(transport, clock):
    def answer(call):
        if "mobile_crash_reports" in call.body:
            return Response({"message": "no"}, status=403)
        return SCORE[call.body]
    transport.post(EVENTS_QUERY_URL, answer)
    df = _analytics_client().execute_query({"table": "mobile_app_scorecard", **WINDOW})
    assert set(df["coverage"]) == {"partial"} and df["crashes"].isna().all()
    assert df.attrs["parts"] == {"requests": "ok", "http_errors": "ok", "crashes": "authorization"}
    assert df["requests"].notna().all()


def test_a_scorecard_with_nothing_readable_is_the_services_error(transport, clock):
    transport.post(EVENTS_QUERY_URL, Response({"message": "no"}, status=401))
    with pytest.raises(Exception, match="(?i)authentication"):
        _analytics_client().execute_query({"table": "mobile_app_scorecard", **WINDOW})


# ── catalog ──────────────────────────────────────────────────────────────────

def test_the_catalog_lists_snapshot_tables_always_and_analytics_views_only_when_enabled(transport, clock):
    install_controller(transport, greenhouse())
    snapshot_tables = {"snapshot_exit_calls", "snapshot_call_graph", "snapshot_hotspots"}
    views = {"analytics_event_types", "analytics_fields", "mobile_crash_groups",
             "mobile_crash_breakdown", "mobile_app_scorecard"}

    plain = {t.name for t in _client().get_schemas()}
    assert snapshot_tables <= plain and not (views & plain)

    transport.post(EVENTS_QUERY_URL, _envelope([_count()], [[0]]))
    enabled = {t.name: t for t in _analytics_client().get_schemas()}
    assert views | snapshot_tables <= set(enabled)
    assert not transport.to(GRAPH_URL), "indexing never opens a call graph"
