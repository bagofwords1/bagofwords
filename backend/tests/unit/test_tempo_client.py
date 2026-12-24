"""Contract of TempoClient, with the HTTP session faked at the requests boundary.

Response shapes were recorded from Tempo 2.10.3; the live check against a real
server is the "tempo" entry of tests/integrations/ds_clients.py.
"""
from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from app.data_sources.clients import tempo_client
from app.data_sources.clients.tempo_client import MAX_LIMIT, MAX_SPANS_PER_TRACE, TempoClient

BASE = "http://tempo.test:3200"
T0 = 1_760_000_000_123_456_789
TRACE = "0" * 7 + "1993059f0f2eb1fef51f0bf37"


class _Response:
    def __init__(self, payload=None, status_code=200, text=""):
        self._payload = payload
        self.status_code = status_code
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class _Session:
    """Answers GET only: any other verb is an AttributeError."""

    def __init__(self, answer):
        self._answer = answer
        self.headers = {}
        self.auth = None
        self.verify = None
        self.closed = False
        self.calls = []

    def get(self, url, params=None, timeout=None):
        assert url.startswith(BASE)
        path = url[len(BASE):]
        self.calls.append((path, params))
        return self._answer(path, params)

    def close(self):
        self.closed = True


@pytest.fixture
def tempo(monkeypatch):
    def build(answer, **kwargs):
        session = _Session(answer if callable(answer) else lambda path, params: answer)
        monkeypatch.setattr(tempo_client, "pinned_session", lambda: session)
        return TempoClient(BASE, **kwargs), session
    return build


def _attrs(**values):
    kinds = {str: "stringValue", bool: "boolValue", float: "doubleValue"}
    return [
        {"key": k.replace("__", "."), "value": {"intValue": str(v)} if type(v) is int else {kinds[type(v)]: v}}
        for k, v in values.items()
    ]


def _found(*spans, trace_id=TRACE, matched=None, **trace):
    span_set = {"spans": list(spans), "matched": matched or len(spans)}
    return {"traceID": trace_id, "rootServiceName": "shop", "rootTraceName": "GET /", "durationMs": 9,
            "spanSet": span_set, "spanSets": [span_set], **trace}


def _span(span_id="ab", **attributes):
    return {"spanID": span_id, "startTimeUnixNano": str(T0), "durationNanos": "1500000",
            "attributes": _attrs(**attributes)}


def _search(*traces):
    return _Response({"traces": list(traces)})


def _b64(hex_id):
    return base64.b64encode(bytes.fromhex(hex_id)).decode()


# ── Connection ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kwargs,header,auth", [
    ({}, None, None),
    ({"username": "u", "password": "p"}, None, ("u", "p")),
    ({"token": "t"}, "Bearer t", None),
    ({"token": "t", "username": "u", "password": "p"}, "Bearer t", None),
])
def test_credentials_reach_tempo_one_way_only(tempo, kwargs, header, auth):
    client, session = tempo(_search(), **kwargs)
    client.execute_query("{}")
    assert session.headers.get("Authorization") == header
    assert session.auth == auth
    assert session.closed


def test_tenant_and_tls_settings_reach_the_session(tempo):
    client, session = tempo(_search(), org_id="team-a", verify_ssl=False)
    client.execute_query("{}")
    assert session.headers["X-Scope-OrgID"] == "team-a"
    assert session.verify is False


def test_blank_optional_form_fields_mean_the_defaults():
    blank = TempoClient(BASE, discovery_lookback_hours="", timeout="", org_id="")
    default = TempoClient(BASE)
    assert (blank.discovery_lookback, blank.timeout) == (default.discovery_lookback, default.timeout)


def test_connection_test_reports_the_version_and_survives_a_gateway_without_buildinfo(tempo):
    def answer(path, params, buildinfo=_Response({"version": "v2.10.3"})):
        return buildinfo if path.endswith("buildinfo") else _Response({"tagValues": []})

    client, _ = tempo(answer)
    assert client.test_connection() == {"success": True, "message": "Successfully connected to Tempo v2.10.3"}
    client, _ = tempo(lambda p, q: answer(p, q, _Response(status_code=404, text="not found")))
    assert client.test_connection()["success"] is True


def test_connection_test_fails_with_tempos_reason_and_names_the_missing_tenant(tempo):
    client, _ = tempo(_Response(status_code=401, text="no org id"))
    result = client.test_connection()
    assert result["success"] is False
    assert "no org id" in result["message"] and "Tenant / Org ID" in result["message"]


# ── Discovery ────────────────────────────────────────────────────────────────


def _server(tags_by_service, recent=lambda service: True):
    """A Tempo that holds {service: {scope: [tags]}}."""
    def answer(path, params):
        if path == "/api/v2/search/tag/resource.service.name/values":
            return _Response({"tagValues": [{"type": "string", "value": s} for s in tags_by_service]})
        assert path == "/api/v2/search/tags"
        service = next(s for s in tags_by_service if params["q"] == "{resource.service.name=" + json.dumps(s) + "}")
        scopes = [{"name": "intrinsic", "tags": ["duration", "span:id"]}]
        if recent(service) or params["end"] - params["start"] > 2 * 3600:
            scopes += [{"name": n, "tags": t} for n, t in tags_by_service[service].items()]
        return _Response({"scopes": scopes})
    return answer


def _attribute_names(table):
    return [c.name for c in table.columns if c.dtype == "attribute"]


def test_each_service_is_a_table_of_the_attributes_traceql_can_filter_on(tempo):
    client, _ = tempo(_server({
        "shop": {"span": ["http.route"], "resource": ["service.name"]},
        'a "b" \\c': {"event": ["exception.type"]},
    }))
    tables = {t.name: t for t in client.get_schemas()}
    assert {n: _attribute_names(t) for n, t in tables.items()} == {
        "shop": ["resource.service.name", "span.http.route"],
        'a "b" \\c': ["event.exception.type"],
    }
    assert {"name", "duration", "status", "kind"} <= {c.name for c in tables["shop"].columns}


def test_a_service_idle_in_the_last_hour_still_gets_its_attributes(tempo):
    client, _ = tempo(_server({"nightly": {"span": ["job"]}}, recent=lambda s: False))
    (table,) = client.get_schemas()
    assert _attribute_names(table) == ["span.job"]


def test_a_tempo_without_traces_has_no_tables(tempo):
    client, _ = tempo(_Response({"metrics": {}}))
    assert client.get_schemas() == []


def test_a_service_whose_attributes_cannot_be_read_marks_discovery_incomplete(tempo):
    good = _server({"ok": {"span": ["a"]}, "broken": {"span": ["a"]}})

    def answer(path, params):
        if "broken" in params.get("q", ""):
            return _Response(status_code=500, text="querier down")
        return good(path, params)

    client, _ = tempo(answer)
    assert [t.name for t in client.get_tables()] == ["ok"]
    (failure,) = client._discovery_failures
    assert "broken" in failure and "querier down" in failure


# ── Which endpoint a query goes to ───────────────────────────────────────────


@pytest.mark.parametrize("query,path", [
    ("{ duration > 5s }", "/api/search"),
    ("{} | select(name)", "/api/search"),
    ("{} | count() > 3", "/api/search"),
    ('{name="x | rate()"}', "/api/search"),
    ('{name="a\\" | rate()"}', "/api/search"),
    ("{name=`x | rate()`}", "/api/search"),
    ("{} | rate()", "/api/metrics/query_range"),
    ("{}|rate() by(name)", "/api/metrics/query_range"),
    ("{} | quantile_over_time(duration, .95) by(name) | topk(5)", "/api/metrics/query_range"),
    ("{} | compare({status=error})", "/api/metrics/query_range"),
    (TRACE, f"/api/v2/traces/{TRACE}"),
    (f" {TRACE.lstrip('0')} ", f"/api/v2/traces/{TRACE.lstrip('0')}"),
])
def test_the_query_decides_the_endpoint(tempo, query, path):
    client, session = tempo(_Response({}))
    client.execute_query(query)
    assert [p for p, _ in session.calls] == [path]


def test_an_instant_metrics_query_has_its_own_endpoint_and_a_search_has_none(tempo):
    client, session = tempo(_Response({}))
    client.execute_query("{} | rate()", instant=True, step="1m")
    ((path, params),) = session.calls
    assert path == "/api/metrics/query" and "step" not in params
    with pytest.raises(ValueError, match="metrics query"):
        client.execute_query("{}", instant=True)


# ── Search ───────────────────────────────────────────────────────────────────


def test_each_matched_span_is_a_row_with_its_trace(tempo):
    client, _ = tempo(_search(_found(_span("ab", http__route="/a"), _span("cd", retries=2))))
    df = client.execute_query("{}")
    assert len(df) == 2
    first = df.iloc[0]
    assert first["start_time"].value == T0
    assert (first["duration_ms"], first["http.route"], first["root_service"], first["trace_duration_ms"]) == \
        (1.5, "/a", "shop", 9)
    assert df.attrs["truncated"] is False


def test_ids_from_a_search_equal_the_ids_of_the_fetched_trace(tempo):
    """Tempo's search drops the leading zeros of an ID; its trace endpoint sends base64."""
    def answer(path, params):
        if path == "/api/search":
            return _search(_found(_span("ab"), trace_id=TRACE.lstrip("0")))
        return _Response({"trace": {"resourceSpans": [{"scopeSpans": [{"spans": [
            {"traceId": _b64(TRACE), "spanId": _b64("ab".zfill(16)), "startTimeUnixNano": str(T0)}]}]}]}})

    client, _ = tempo(answer)
    found, whole = client.execute_query("{}"), client.execute_query(TRACE)
    assert found["trace_id"].iloc[0] == whole["trace_id"].iloc[0] == TRACE
    assert found["span_id"].iloc[0] == whole["span_id"].iloc[0]


def test_attributes_named_like_the_result_columns_do_not_replace_them(tempo):
    client, _ = tempo(_search(_found({**_span("ab", name="inner", duration_ms="inner"), "name": "GET /"})))
    row = client.execute_query("{}").iloc[0]
    assert (row["name"], row["attr_name"], row["duration_ms"], row["attr_duration_ms"]) == ("GET /", "inner", 1.5, "inner")


def test_a_whole_number_attribute_that_some_spans_lack_stays_exact(tempo):
    big = 2**53 + 1
    client, _ = tempo(_search(_found(_span("ab", account=big), _span("cd", other="x"))))
    values = client.execute_query("{}")["account"]
    assert int(values.iloc[0]) == big and pd.isna(values.iloc[1])


def test_long_text_is_cut_and_says_so(tempo):
    client, _ = tempo(_search(_found(_span("ab", db__statement="s" * 9_000))))
    cut = client.execute_query("{}")["db.statement"].iloc[0]
    assert len(cut) < 2_100 and cut.endswith("[truncated, 9000 chars]")
    assert client.execute_query("{}", max_text_chars=10_000)["db.statement"].iloc[0] == "s" * 9_000


def test_a_result_that_may_be_partial_is_reported(tempo):
    client, _ = tempo(_search(_found(_span("ab"))))
    assert client.execute_query("{}", limit=1).attrs["truncated"] is True
    assert client.execute_query("{}", limit=2).attrs["truncated"] is False
    client, _ = tempo(_search(_found(_span("ab"), matched=7)))
    df = client.execute_query("{}")
    assert df.attrs["truncated"] is True and df["matched_spans"].iloc[0] == 7


def test_limits_stay_in_the_range_tempo_accepts(tempo):
    client, session = tempo(_search())
    client.execute_query("{}", limit=10**9, spans_per_trace=10**9)
    client.execute_query("{}", limit=0, spans_per_trace=0)
    assert [(p["limit"], p["spss"]) for _, p in session.calls] == [(MAX_LIMIT, MAX_SPANS_PER_TRACE), (1, 1)]


# ── One trace ────────────────────────────────────────────────────────────────


def _trace_response(**extra):
    parent, child = "0" * 14 + "01", "0" * 14 + "02"
    return _Response({"trace": {"resourceSpans": [
        {"resource": {"attributes": _attrs(service__name="db")}, "scopeSpans": [{"spans": [
            {"traceId": _b64(TRACE), "spanId": _b64(child), "parentSpanId": _b64(parent), "name": "SELECT",
             "kind": "SPAN_KIND_CLIENT", "startTimeUnixNano": str(T0 + 5), "endTimeUnixNano": str(T0 + 2_000_005),
             "attributes": _attrs(db__statement="s" * 9_000)}]}]},
        {"resource": {"attributes": _attrs(service__name="shop")}, "scopeSpans": [{"spans": [
            {"traceId": _b64(TRACE), "spanId": _b64(parent), "name": "GET /", "kind": "SPAN_KIND_SERVER",
             "startTimeUnixNano": str(T0), "endTimeUnixNano": str(T0 + 3_000_000),
             "status": {"code": "STATUS_CODE_ERROR", "message": "boom"},
             "events": [{"name": "exception", "attributes": _attrs(exception__type="Timeout")}]}]}]},
    ]}, **extra})


def test_a_trace_is_its_spans_in_start_order_with_their_parents(tempo):
    client, session = tempo(_trace_response())
    df = client.execute_query(TRACE)
    assert list(df["name"]) == ["GET /", "SELECT"]
    assert list(df["service.name"]) == ["shop", "db"]
    assert df["parent_span_id"].iloc[1] == df["span_id"].iloc[0] and pd.isna(df["parent_span_id"].iloc[0])
    assert list(df["duration_ms"]) == [3.0, 2.0]
    assert list(df["kind"]) == ["server", "client"] and list(df["status"]) == ["error", "unset"]
    assert df["status_message"].iloc[0] == "boom"
    assert json.loads(df["events"].iloc[0]) == [{"name": "exception", "exception.type": "Timeout"}]
    assert df["db.statement"].iloc[1].endswith("[truncated, 9000 chars]")
    assert df.attrs["truncated"] is False
    assert session.calls == [(f"/api/v2/traces/{TRACE}", {})]


def test_a_partial_trace_is_reported_and_an_unknown_one_is_empty(tempo):
    client, _ = tempo(_trace_response(status="PARTIAL", message="trace too large"))
    assert client.execute_query(TRACE).attrs["truncated"] is True
    client, _ = tempo(_Response({"trace": {}, "metrics": {}}))
    df = client.execute_query(TRACE)
    assert df.empty and "parent_span_id" in df.columns


# ── Metrics ──────────────────────────────────────────────────────────────────


def test_range_samples_are_rows_and_a_left_out_value_is_zero(tempo):
    client, session = tempo(_Response({"series": [{"labels": _attrs(name="GET /"), "samples": [
        {"timestampMs": "1760000000000"}, {"timestampMs": "1760000060000", "value": 0.5}]}]}))
    df = client.execute_query("{} | rate() by(name)", step="1m")
    assert list(df.columns) == ["name", "timestamp", "value"]
    assert list(df["value"]) == [0, 0.5]
    assert df["timestamp"].iloc[0] == pd.Timestamp(1760000000, unit="s")
    assert session.calls[0][1]["step"] == "1m"


def test_an_instant_result_is_one_row_per_series(tempo):
    client, _ = tempo(_Response({"series": [
        {"labels": _attrs(p=0.95), "value": 2.5}, {"labels": _attrs(p=0.5)}]}))
    df = client.execute_query("{} | quantile_over_time(duration, .5, .95)", instant=True)
    assert df.to_dict("records") == [{"p": 0.95, "value": 2.5}, {"p": 0.5, "value": 0.0}]


# ── Requests ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("moment", [
    datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
    datetime(2026, 1, 2, 3, 4, 5),
    datetime(2026, 1, 2, 5, 4, 5, tzinfo=timezone(timedelta(hours=2))),
    "2026-01-02T03:04:05Z", "2026-01-02T05:04:05+02:00", 1767323045, "1767323045",
])
def test_every_accepted_time_form_is_the_same_instant(tempo, moment):
    client, session = tempo(_search())
    client.execute_query("{}", end=moment)
    params = session.calls[0][1]
    assert (params["start"], params["end"]) == (1767323045 - 3600, 1767323045)


def test_a_part_of_a_second_is_kept_inside_the_window(tempo):
    client, session = tempo(_search())
    client.execute_query("{}", start=100.7, end=200.2)
    assert (session.calls[0][1]["start"], session.calls[0][1]["end"]) == (100, 201)


def test_an_invalid_request_is_refused_before_tempo_is_called(tempo):
    client, session = tempo(_search())
    with pytest.raises(ValueError, match="before end"):
        client.execute_query("{}", start=200, end=100)
    with pytest.raises(ValueError, match="required"):
        client.execute_query("  ")
    assert session.calls == []


def test_a_traceql_error_carries_tempos_text(tempo):
    client, _ = tempo(_Response(status_code=400, text="parse error at line 1, col 7: syntax error"))
    with pytest.raises(RuntimeError, match=r"400.*parse error at line 1, col 7"):
        client.execute_query("{name=")


def test_a_login_page_is_not_read_as_a_result(tempo):
    client, _ = tempo(_Response(text="<html>Sign in</html>"))
    with pytest.raises(RuntimeError, match="Non-JSON.*Sign in"):
        client.execute_query("{}")


def test_the_registry_builds_this_client():
    from app.schemas.data_source_registry import resolve_client_class
    assert resolve_client_class("tempo") is TempoClient
