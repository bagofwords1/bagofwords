"""Contract of LokiClient, with the HTTP session faked at the requests boundary.

Response shapes were recorded from Loki 3.5.0; the live check against a real
server is the "loki" entry of tests/integrations/ds_clients.py.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from app.data_sources.clients import loki_client
from app.data_sources.clients.loki_client import MAX_LIMIT, LokiClient

BASE = "http://loki.test:3100"
T0 = 1_760_000_000_123_456_789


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
def loki(monkeypatch):
    def build(answer, **kwargs):
        session = _Session(answer if callable(answer) else lambda path, params: answer)
        monkeypatch.setattr(loki_client, "pinned_session", lambda: session)
        return LokiClient(BASE, **kwargs), session
    return build


def _result(kind, result):
    return _Response({"status": "success", "data": {"resultType": kind, "result": result}})


def _streams(*streams):
    return _result("streams", [{"stream": s, "values": v} for s, v in streams])


def _server(streams_by_value, label="service_name"):
    """A Loki whose streams are {label value: [label names]}."""
    def answer(path, params):
        if path == "/loki/api/v1/labels":
            selector = params.get("query")
            if selector is None:
                return _Response({"data": sorted({n for names in streams_by_value.values() for n in names})})
            for value, names in streams_by_value.items():
                if selector == f"{{{label}={json.dumps(value)}}}":
                    return _Response({"data": names})
            return _Response(status_code=400, text=f"unexpected selector {selector}")
        if path == f"/loki/api/v1/label/{label}/values":
            return _Response({"data": list(streams_by_value)})
        raise AssertionError(path)
    return answer


# ── Connection ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kwargs,header,auth", [
    ({}, None, None),
    ({"username": "u", "password": "p"}, None, ("u", "p")),
    ({"token": "t"}, "Bearer t", None),
    ({"token": "t", "username": "u", "password": "p"}, "Bearer t", None),
])
def test_credentials_reach_loki_one_way_only(loki, kwargs, header, auth):
    client, session = loki(_streams(), **kwargs)
    client.execute_query('{a="b"}')
    assert session.headers.get("Authorization") == header
    assert session.auth == auth
    assert session.closed


def test_tenant_and_tls_settings_reach_the_session(loki):
    client, session = loki(_streams(), org_id="team-a", verify_ssl=False)
    client.execute_query('{a="b"}')
    assert session.headers["X-Scope-OrgID"] == "team-a"
    assert session.verify is False


def test_blank_optional_form_fields_mean_the_defaults():
    blank = LokiClient(BASE, stream_label="", discovery_lookback_hours="", timeout="", org_id="")
    default = LokiClient(BASE)
    assert (blank.stream_label, blank.discovery_lookback, blank.timeout) == \
        (default.stream_label, default.discovery_lookback, default.timeout)


def test_connection_test_reports_the_version_and_survives_a_gateway_without_buildinfo(loki):
    def answer(path, params, buildinfo=_Response({"version": "3.5.0"})):
        return buildinfo if path.endswith("buildinfo") else _Response({"data": []})

    client, _ = loki(answer)
    assert client.test_connection() == {"success": True, "message": "Successfully connected to Loki 3.5.0"}
    client, _ = loki(lambda p, q: answer(p, q, _Response(status_code=404, text="not found")))
    assert client.test_connection()["success"] is True


def test_connection_test_fails_with_lokis_reason_and_names_the_missing_tenant(loki):
    client, _ = loki(_Response(status_code=401, text="no org id\n"))
    result = client.test_connection()
    assert result["success"] is False
    assert "no org id" in result["message"] and "Tenant / Org ID" in result["message"]


# ── Discovery ────────────────────────────────────────────────────────────────


def test_each_stream_label_value_is_a_table_of_its_own_labels(loki):
    client, _ = loki(_server({"checkout": ["env", "service_name"], 'a "b" \\c': ["pod", "service_name"]}))
    tables = {t.name: [c.name for c in t.columns] for t in client.get_schemas()}
    assert tables == {
        "checkout": ["env", "service_name", "timestamp", "line"],
        'a "b" \\c': ["pod", "service_name", "timestamp", "line"],
    }


def test_the_stream_label_falls_back_and_can_be_configured(loki):
    client, _ = loki(_server({"web": ["app", "zone"]}, label="app"))
    assert [t.name for t in client.get_schemas()] == ["web"]
    client, _ = loki(_server({"eu-1": ["app", "zone"]}, label="zone"), stream_label="zone")
    assert [t.name for t in client.get_schemas()] == ["eu-1"]


def test_a_configured_label_loki_does_not_have_is_an_error_that_lists_the_labels(loki):
    client, _ = loki(_server({"web": ["app"]}, label="app"), stream_label="nope")
    with pytest.raises(RuntimeError, match="nope.*app"):
        client.get_schemas()


def test_an_empty_loki_has_no_tables(loki):
    client, _ = loki(_Response({"status": "success"}))
    assert client.get_schemas() == []


def test_a_source_whose_labels_cannot_be_read_marks_discovery_incomplete(loki):
    good = _server({"ok": ["service_name"], "broken": ["service_name"]})

    def answer(path, params):
        if "broken" in (params.get("query") or ""):
            return _Response(status_code=500, text="ingester down")
        return good(path, params)

    client, _ = loki(answer)
    assert [t.name for t in client.get_tables()] == ["ok"]
    (failure,) = client._discovery_failures
    assert "broken" in failure and "ingester down" in failure


# ── Queries ──────────────────────────────────────────────────────────────────


def test_lines_of_all_streams_are_merged_in_time_order_with_exact_nanoseconds(loki):
    streams = _streams(({"pod": "a"}, [[str(T0 + 2), "third"], [str(T0), "first"]]),
                       ({"pod": "b"}, [[str(T0 + 1), "second"]]))
    client, _ = loki(streams)
    newest_first = client.execute_query('{a="b"}')
    assert list(newest_first["line"]) == ["third", "second", "first"]
    assert list(newest_first["pod"]) == ["a", "b", "a"]
    assert [ts.value for ts in newest_first["timestamp"]] == [T0 + 2, T0 + 1, T0]
    assert list(client.execute_query('{a="b"}', direction="forward")["line"]) == ["first", "second", "third"]


def test_structured_metadata_entries_are_read(loki):
    client, _ = loki(_streams(({"pod": "a"}, [[str(T0), "x", {"structuredMetadata": {"trace_id": "t"}}]])))
    assert list(client.execute_query('{a="b"}')["line"]) == ["x"]


def test_parsed_fields_named_like_the_result_columns_do_not_replace_them(loki):
    client, _ = loki(_streams(({"line": "inner", "timestamp": "inner", "value": "v"}, [[str(T0), "outer"]])))
    row = client.execute_query('{a="b"} | json').iloc[0]
    assert (row["line"], row["label_line"], row["label_timestamp"], row["value"]) == ("outer", "inner", "inner", "v")
    assert row["timestamp"].value == T0


def test_long_text_is_cut_in_the_line_and_in_labels_and_says_so(loki):
    client, _ = loki(_streams(({"stack": "s" * 9_000, "pod": "a"}, [[str(T0), "l" * 50_000]])))
    row = client.execute_query('{a="b"} | json').iloc[0]
    for column, length in (("line", 50_000), ("stack", 9_000)):
        assert len(row[column]) < 2_100
        assert row[column].endswith(f"[truncated, {length} chars]")
    assert row["pod"] == "a"
    assert client.execute_query('{a="b"}', max_text_chars=60_000).iloc[0]["line"] == "l" * 50_000


def test_a_filled_limit_is_reported_and_a_limit_stays_in_range(loki):
    client, session = loki(_streams(({}, [[str(T0), "a"], [str(T0 + 1), "b"]])))
    assert client.execute_query('{a="b"}', limit=2).attrs["truncated"] is True
    assert client.execute_query('{a="b"}', limit=3).attrs["truncated"] is False
    client.execute_query('{a="b"}', limit=10**9)
    client.execute_query('{a="b"}', limit=0)
    assert [params["limit"] for _, params in session.calls] == [2, 3, MAX_LIMIT, 1]


def test_range_and_instant_metric_results_are_numeric_samples(loki):
    client, session = loki(_result("matrix", [{"metric": {"level": "ERROR"}, "values": [[1760000000, "3"], [1760000060, "NaN"]]}]))
    df = client.execute_query("rate(...)", step="1m")
    assert list(df.columns) == ["level", "timestamp", "value"]
    assert df["value"].iloc[0] == 3 and pd.isna(df["value"].iloc[1])
    assert df["timestamp"].iloc[0] == pd.Timestamp(1760000000, unit="s")
    assert df.attrs["truncated"] is False
    assert session.calls[0][0] == "/loki/api/v1/query_range" and session.calls[0][1]["step"] == "1m"

    client, session = loki(_result("vector", [{"metric": {"app": "a"}, "value": [1760000000.5, "7"]}]))
    df = client.execute_query("count_over_time(...)", instant=True, end=1760000000)
    assert (df["app"].iloc[0], df["value"].iloc[0]) == ("a", 7)
    assert session.calls == [("/loki/api/v1/query", {
        "query": "count_over_time(...)", "limit": 100, "direction": "backward", "time": "1760000000000000000"})]


@pytest.mark.parametrize("kind,columns", [
    ("streams", ["timestamp", "line"]), ("matrix", ["timestamp", "value"]), ("vector", ["timestamp", "value"]),
])
def test_no_result_is_an_empty_frame_with_its_columns(loki, kind, columns):
    client, _ = loki(_result(kind, []))
    df = client.execute_query('{a="b"}')
    assert df.empty and list(df.columns) == columns


@pytest.mark.parametrize("moment", [
    datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
    datetime(2026, 1, 2, 3, 4, 5),
    datetime(2026, 1, 2, 5, 4, 5, tzinfo=timezone(timedelta(hours=2))),
    "2026-01-02T03:04:05Z", "2026-01-02T05:04:05+02:00", 1767323045, "1767323045",
])
def test_every_accepted_time_form_is_the_same_instant(loki, moment):
    client, session = loki(_streams())
    client.execute_query('{a="b"}', end=moment)
    params = session.calls[0][1]
    assert params["end"] == "1767323045000000000"
    assert int(params["end"]) - int(params["start"]) == 3600 * 10**9


def test_an_invalid_request_is_refused_before_loki_is_called(loki):
    client, session = loki(_streams())
    with pytest.raises(ValueError, match="before end"):
        client.execute_query('{a="b"}', start=200, end=100)
    with pytest.raises(ValueError, match="direction"):
        client.execute_query('{a="b"}', direction="up")
    assert session.calls == []


def test_a_logql_error_carries_lokis_text(loki):
    client, _ = loki(_Response(status_code=400, text="parse error at line 1, col 15: syntax error"))
    with pytest.raises(RuntimeError, match=r"400.*parse error at line 1, col 15"):
        client.execute_query("{a=")


def test_a_login_page_is_not_read_as_a_result(loki):
    client, _ = loki(_Response(text="<html>Sign in</html>"))
    with pytest.raises(RuntimeError, match="Non-JSON.*Sign in"):
        client.execute_query('{a="b"}')


def test_the_registry_builds_this_client():
    from app.schemas.data_source_registry import resolve_client_class
    assert resolve_client_class("loki") is LokiClient
