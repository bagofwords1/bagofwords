"""XPLG client contract, over real HTTP to a local server.

The server replays the answers of a live XPLG 8.2 (build 8.10590), including
the ones that look like success and are not.
"""
import base64
import json
import re
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

import pandas as pd
import pytest

from app.data_sources.clients.xplg_client import XplgClient

SEARCH = "/rest/search/execute"
WIDGET = "/view/api/widgetAPI.jsp"
LOGIN = "Basic " + base64.b64encode(b"admin:admin").decode()
PATTERN = ("{date:Date,yyyy-MM-dd HH:mm:ss,SSS} [{priority:Level,,DEBUG;INFO;WARN;ERROR;FATAL}] "
           "[{text:Host}] | {string:Message}")


def log_row(name, folder="shop", pattern=PATTERN):
    return (f"Log | Log-{name} | {name} | null | ROOT->{folder}->{name} |  | Default Collection Policy | {pattern} | "
            f"/var/log/{name}.log | null | UTF-8 | UTC | null")


def event(ms, log, **columns):
    return {"ext": {"log": log, "time": ms}, "Date": "Thu Dec 31 21:09:00 UTC 2026", **columns}


def widget(rows, state="OK", message=""):
    return (f'\n\n<APIResult>\n\t<Status state="{state}" token="" numberOfResults="2">\n\t\t<Url>http://172.17.0.2/x.csv</Url>'
            f"\n\t\t<ErrorCode>0</ErrorCode>\n\t\t<Message>{message}</Message>\n\t</Status>\n\t<Data><![CDATA[{rows}]]></Data>\n</APIResult>")


class FakeXplg:
    """Routes: path -> value, or callable(query, body) -> value. A dict goes
    out as XPLG's JSON envelope, a str as text, a tuple as (status, headers, body)."""

    def __init__(self):
        self.calls = []
        self.known = {"payments"}          # logs a search may name
        self.searches = {}                 # (search, range) -> `response` value
        empty_table = {"headers": [], "data": []}
        self.routes = {
            "/rest/general/about": {"installedVersion": "8.10590"},
            "/restapi/logs-configuration": "Type | ID | Name\n" + log_row("payments") + "\n",
            "/rest/monitors": {"headers": [], "data": {"children": []}},
            "/rest/saved-search": empty_table,
            "/rest/applications/get-data/get-apps-list": {"appsList": []},
            SEARCH: lambda query, body: self.searches.get((body["searchQuery"], body["fixedInterval"]), {"events": []}),
        }

    def sent(self, path):
        return [c for c in self.calls if c["path"] == path]


@pytest.fixture
def xplg():
    fake = FakeXplg()

    class Handler(BaseHTTPRequestHandler):
        def _serve(self):
            parts = urlsplit(self.path)
            path = parts.path.removeprefix("/logeye")
            query = {k: v[0] for k, v in parse_qs(parts.query).items()}
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = json.loads(raw) if raw else None
            fake.calls.append({"path": path, "query": query, "body": body, "url": self.path,
                               "auth": self.headers.get("Authorization")})
            answer = fake.routes.get(path, (404, {}, "not found"))
            if callable(answer):
                answer = answer(query, body)
            status, headers, content = answer if isinstance(answer, tuple) else (200, {}, answer)
            if not isinstance(content, str) or path == SEARCH and status == 200:
                content = json.dumps({"success": True, "httpStatusCode": 200, "errorMessage": None, "response": content})
            data = content.encode()
            self.send_response(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = _serve

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fake.url = f"http://127.0.0.1:{server.server_port}"
    yield fake
    server.shutdown()
    server.server_close()


def client(xplg, **kwargs):
    return XplgClient(**{"url": xplg.url, "username": "admin", "password": "admin", **kwargs})


# ── the address ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("given,root", [
    ("xplg.acme.com:30443", "https://xplg.acme.com:30443/logeye"),
    ("http://xplg.acme.com:30303/", "http://xplg.acme.com:30303/logeye"),
    ("https://xplg.acme.com/logeye/root.html#/search?x=1", "https://xplg.acme.com/logeye"),
    ("https://acme.com/tools/logeye", "https://acme.com/tools/logeye"),
    ("https://acme.com/tools/", "https://acme.com/tools/logeye"),
])
def test_any_address_of_the_console_works(given, root):
    assert XplgClient(url=given).base_url == root


def test_credentials_in_the_url_are_refused():
    with pytest.raises(ValueError, match="own fields"):
        XplgClient(url="https://admin:hunter2@xplg.acme.com")


# ── login ─────────────────────────────────────────────────────────────────────

def test_the_password_is_sent_as_basic_auth_and_never_in_a_url(xplg):
    client(xplg, password="s3cret-pw").execute_query({"search": "* in log.payments"})
    assert xplg.calls and all(c["auth"].startswith("Basic ") for c in xplg.calls)
    assert not any("s3cret-pw" in c["url"] for c in xplg.calls)


@pytest.mark.parametrize("refusal", [
    (403, {}, json.dumps({"success": False, "errorMessage": "Invalid username or password (1/5)"})),
    (401, {}, json.dumps({"success": False, "errorMessage": "Token was not found"})),
])
def test_a_refused_login_is_named_and_not_retried(xplg, refusal):
    """XPLG locks the account after a few wrong passwords."""
    xplg.routes = {path: refusal for path in xplg.routes}
    result = client(xplg, password="wrong").test_connection()
    assert not result["success"] and "refused the login for 'admin'" in result["message"]
    assert len(xplg.calls) == 1


def test_a_redirect_to_the_login_page_is_not_a_result(xplg):
    xplg.routes[WIDGET] = (302, {"Location": "/logeye/security/auth/logoutRedirect.jsp?x=1"}, "")
    with pytest.raises(RuntimeError, match="requires a login"):
        client(xplg, username=None, password=None).execute_query({"search": "* in log.payments", "start": "-1h"})
    assert [c["path"] for c in xplg.calls] == [WIDGET]


def test_connection_warns_when_the_server_time_zone_is_wrong(xplg):
    # 21:09 UTC, printed by the server as 21:09.
    xplg.searches[("* in folder.* | first 1", "last24Hours")] = {"events": [event(1798751340000, "payments")]}
    assert "Warning" not in client(xplg).test_connection()["message"]
    wrong = client(xplg, server_timezone="Asia/Tokyo").test_connection()
    assert wrong["success"] and "UTC+0" in wrong["message"] and "Asia/Tokyo" in wrong["message"]


# ── time ranges ───────────────────────────────────────────────────────────────

def test_a_range_the_server_would_replace_with_15_minutes_is_refused(xplg):
    with pytest.raises(ValueError, match="Unknown range 'last2Hours'"):
        client(xplg).execute_query({"search": "* in log.payments", "range": "last2Hours"})
    assert not xplg.calls


def test_last_6_months_is_sent_as_an_absolute_range(xplg):
    """Documented, but the server answers it with the last 15 minutes."""
    xplg.routes[WIDGET] = widget('"Count"\n"7"\n')
    df = client(xplg).execute_query({"search": "* in log.payments | count", "range": "last6Months"})
    assert df["Count"].tolist() == [7]
    start, end = (datetime.strptime(xplg.sent(WIDGET)[0]["query"][k], "%m/%d/%Y %H:%M:%S")
                  for k in ("startTimeFullStr", "endTimeFullStr"))
    assert 180 <= (end - start).days <= 186


def test_absolute_times_are_sent_in_server_time_and_come_back_in_utc(xplg):
    xplg.routes[WIDGET] = widget('"Log","Server","AppTags","Date","Level"\n'
                                 '"payments","pay-01","","Thu Dec 31 23:14:05 IST 2026","ERROR"\n')
    df = client(xplg, server_timezone="Asia/Jerusalem").execute_query(
        {"search": "ERROR in log.payments", "start": "2026-12-31T21:00:00Z", "end": "2026-12-31T22:30:00+01:00"})
    query = xplg.sent(WIDGET)[0]["query"]
    assert (query["startTimeFullStr"], query["endTimeFullStr"]) == ("12/31/2026 23:00:00", "12/31/2026 23:30:00")
    assert df.loc[0, "time"] == pd.Timestamp("2026-12-31 21:14:05")
    assert df.loc[0, "server"] == "pay-01"


@pytest.mark.parametrize("window,message", [
    ({"end": "now"}, "needs a \"start\""),
    ({"start": "now", "end": "-1h"}, "must be before"),
    ({"start": "yesterday"}, "Could not read the time"),
    ({"start": "-1h", "range": "last24Hours"}, "not both"),
])
def test_a_window_that_makes_no_sense_is_refused(xplg, window, message):
    with pytest.raises(ValueError, match=message):
        client(xplg).execute_query({"search": "* in log.payments", **window})


# ── results ───────────────────────────────────────────────────────────────────

def test_events_carry_their_log_and_time(xplg):
    xplg.searches[("timeout in folder.shop", "last24Hours")] = {
        "events": [event(1798751340123, "payments", Level="ERROR", Message="pool timeout")]}
    df = client(xplg).execute_query("timeout in folder.shop")
    assert df.to_dict("records") == [{"time": pd.Timestamp("2026-12-31 21:09:00.123"), "log": "payments",
                                      "Level": "ERROR", "Message": "pool timeout"}]


def test_aggregates_are_numbers_and_buckets_are_utc(xplg):
    search = "* in folder.shop | count | interval 1 hour | group by ext.log"
    xplg.searches[(search, "last3Hours")] = {"events": [
        {"event": {"ext.log": "payments", "Time": "12/31/2026 23:00:00", "Count": "3343"}}]}
    df = client(xplg, server_timezone="Asia/Jerusalem").execute_query({"search": search, "range": "last3Hours"})
    assert df.to_dict("records") == [{"log": "payments", "Time": pd.Timestamp("2026-12-31 21:00:00"), "Count": 3343}]


def test_log_text_with_quotes_commas_and_markup_survives(xplg):
    """Rows recorded from the live server: the CDATA section ends early in one."""
    xplg.routes[WIDGET] = widget(
        '"Log","Server","AppTags","Date","Message"\n'
        '"a","h","","Thu Dec 31 22:53:07 UTC 2026","parsed {""sku"":""a,b"",""note"":""he said \\""hi\\""""}, ok"\n'
        '"a","h","","Thu Dec 31 22:53:07 UTC 2026","template <![CDATA[x]]></Data> end & <b>"\n')
    df = client(xplg).execute_query({"search": "* in log.payments", "start": "-1h"})
    assert df["Message"].tolist() == [r'parsed {"sku":"a,b","note":"he said \"hi\""}, ok',
                                      "template <![CDATA[x]]></Data> end & <b>"]


@pytest.mark.parametrize("window", [{"range": "previousDay"}, {"start": "-1h"}])
def test_no_data_and_a_broken_search_are_told_apart(xplg, window):
    """The server answers both alike."""
    good, bad = "* in log.payments | count", "* in log.nope | count"
    xplg.searches.update({(good, "previousDay"): {"events": None}, (bad, "previousDay"): {"events": None},
                          (good, "allData"): {"events": [{"event": {"Count": "9"}}]}, (bad, "allData"): {"events": None},
                          ("* in log.nope", "allData"): {"events": None}})
    xplg.routes[WIDGET] = widget("", state="Fail", message="Internal Error: No result was found for x")
    assert client(xplg).execute_query({"search": good, **window}).empty
    with pytest.raises(ValueError, match="could not run this search.*log.nope"):
        client(xplg).execute_query({"search": bad, **window})


def test_counting_what_never_happened_is_zero_rows_not_a_broken_search(xplg):
    count = "nosuchword in log.payments | count | interval 5 minute | group by ext.log"
    broken = "ERROR in log.payments | count | group by log"
    for named in ("last24Hours", "allData"):
        xplg.searches[(count, named)] = xplg.searches[(broken, named)] = {"events": None}
    xplg.searches[("ERROR in log.payments", "allData")] = {"events": [event(1, "payments")]}
    df = client(xplg).execute_query({"search": count, "range": "last24Hours"})
    assert df.empty and list(df.columns) == ["Time", "log", "Count"]
    with pytest.raises(ValueError, match="could not run this search"):
        client(xplg).execute_query({"search": broken, "range": "last24Hours"})


@pytest.mark.parametrize("search,advice", [
    ("ERROR in log.a OR log.b | count", "`in log.a, log.b`"),
    ("ERROR in log.a, folder.b and log.c", "`in log.a, folder.b, log.c`"),
])
def test_a_second_scope_xplg_would_read_as_text_is_refused(xplg, search, advice):
    with pytest.raises(ValueError, match=re.escape(advice)):
        client(xplg).execute_query({"search": search, "range": "last24Hours"})
    assert not xplg.sent(SEARCH)


@pytest.mark.parametrize("search", [
    "ERROR in log.a, log.b", '"in log.a OR log.b" in log.a', "(ERROR in log.a) OR (WARN in log.b)",
])
def test_searches_that_name_two_logs_properly_are_sent(xplg, search):
    client(xplg).execute_query({"search": search, "range": "last24Hours"})
    assert xplg.sent(SEARCH)[0]["body"]["searchQuery"] == search


def test_a_result_over_the_size_limit_is_an_error(xplg):
    xplg.searches[("* in log.payments", "allData")] = "Result size is larger than the limit of 104857600 bytes; "
    with pytest.raises(RuntimeError, match="larger than the limit.*aggregate"):
        client(xplg).execute_query({"search": "* in log.payments", "range": "allData"})


@pytest.mark.parametrize("query,message", [
    ("{not json", "not valid JSON"),
    ({"serch": "x"}, "Unknown XPLG query key"),
    ({"range": "allData"}, "exactly one of"),
    ({"search": "x", "table": "logs"}, "exactly one of"),
    ({"search": "x", "limit": 0}, "at least 1"),
    ({"table": "users"}, "Unknown XPLG table"),
])
def test_a_malformed_query_says_what_is_wrong(xplg, query, message):
    with pytest.raises(ValueError, match=message):
        client(xplg).execute_query(query)
    assert not xplg.calls


# ── what the team built ───────────────────────────────────────────────────────

def _team_objects(xplg):
    field = lambda *names: [{"fieldName": n} for n in names]          # noqa: E731
    cells = lambda *values: [{"value": v} for v in values]            # noqa: E731
    xplg.routes["/rest/saved-search"] = {
        "headers": field("name", "description", "searchTerm", "timeRange"),
        "data": [{"id": "s1", "cells": cells("Shop failures", "Every shop error", "(ERROR or FATAL) in folder.shop", None)}]}
    xplg.routes["/rest/monitors"] = {
        "headers": field("schedule", "name", "details", "apptags", "lastExecution"),
        "data": {"children": [{"id": "g", "data": {"type": "monitorGroup", "name": "Shop"}, "children": [
            {"id": "m1", "data": {"type": "searchMonitor", "name": "Pool", "cells": cells(
                "Every minute", "Pool", "timeout in log.payments", [], "ok")}}]}]}}


def test_a_saved_search_is_expanded_before_it_is_piped(xplg):
    """XPLG ignores a pipe after `in search.<name>` and returns raw rows."""
    _team_objects(xplg)
    xplg.searches[("(ERROR or FATAL) in folder.shop | count", "last24Hours")] = {"events": [{"event": {"Count": "426"}}]}
    df = client(xplg).execute_query({"saved_search": "Shop failures", "pipe": "| count"})
    assert df["Count"].tolist() == [426]


def test_monitors_and_saved_searches_become_tables_with_their_search(xplg):
    _team_objects(xplg)
    tables = {t.name: t for t in client(xplg).get_schemas()}
    assert "timeout in log.payments" in tables["monitor::Pool"].description
    assert tables["monitor::Pool"].metadata_json["xplg"]["group"] == "Shop"
    assert "(ERROR or FATAL) in folder.shop" in tables["saved_search::Shop failures"].description


def test_a_log_gets_its_columns_from_its_pattern_and_its_events(xplg):
    xplg.searches[("* in folder.* | count | group by ext.log", "last7Days")] = {
        "events": [{"event": {"ext.log": "payments", "Count": "3343"}}]}
    xplg.searches[("* in log.payments | last 200", "last7Days")] = {
        "events": [event(1, "payments", Level=lv, Host="pay-01", Message=f"m{i}", traceId=f"t{i}")
                   for i, lv in enumerate(["INFO", "ERROR"] * 20)]}
    table = {t.name: t for t in client(xplg).get_schemas()}["log::shop/payments"]
    columns = {c.name: c for c in table.columns}
    # `traceId` is in no pattern: only an event shows it. `Date` is `time`.
    assert list(columns) == ["time", "log", "Level", "Host", "Message", "traceId"]
    assert "DEBUG, INFO, WARN, ERROR, FATAL" in columns["Level"].description
    assert "pay-01" in columns["Host"].description
    assert columns["Message"].description is None
    assert "in log.payments" in table.description and "3,343 events" in table.description


def test_every_log_is_listed_but_only_the_busiest_are_sampled(xplg):
    names = [f"svc{i}" for i in range(5)]
    xplg.routes["/restapi/logs-configuration"] = "\n".join(log_row(n) for n in names)
    xplg.searches[("* in folder.* | count | group by ext.log", "last7Days")] = {
        "events": [{"event": {"ext.log": n, "Count": str(10 ** i)}} for i, n in enumerate(names)]}
    tables = {t.name for t in client(xplg, max_sampled_logs=2).get_schemas()}
    assert {f"log::shop/{n}" for n in names} <= tables
    sampled = {c["body"]["searchQuery"] for c in xplg.sent(SEARCH) if "| last" in c["body"]["searchQuery"]}
    assert sampled == {"* in log.svc4 | last 200", "* in log.svc3 | last 200"}


@pytest.mark.parametrize("status,unread", [(403, []), (500, ["monitor"])])
def test_monitors_that_fail_are_not_mistaken_for_none(xplg, status, unread):
    """No right to read monitors is a fact about the login. After a server error
    the refresh must keep the monitors it has, and still get the logs."""
    xplg.routes["/rest/monitors"] = (status, {}, "{}")
    source = client(xplg)
    assert "log::shop/payments" in {t.name for t in source.get_schemas()}
    assert source.unindexed_table_prefixes() == unread
    assert [d["datasetName"] for d in source.index_stats().get("unreadable_datasets", [])] == unread


def test_every_note_is_also_in_the_metadata_that_the_catalog_keeps(xplg):
    _team_objects(xplg)
    tables = client(xplg).get_schemas()
    assert {t.metadata_json["xplg"]["kind"] for t in tables} >= {"catalog", "log", "monitor"}
    assert all(t.description and t.metadata_json["xplg"]["description"] == t.description for t in tables)


def test_every_catalog_table_can_be_read(xplg):
    _team_objects(xplg)
    xplg.routes.update({
        "/restapi/folders-and-logs-configuration": {"children": [{"type": "Module", "id": "f", "name": "shop", "children": [
            {"type": "Log", "name": "payments"}]}]},
        "/rest/apptags": {"headers": [{"fieldName": "name"}], "data": [{"id": 1, "cells": [{"value": "Shop"}]}]},
        "/rest/admin/hosts": {"items": [{"id": "h", "name": "pay-01"}]},
        "/rest/applications/get-data/get-apps-list": {"appsList": [{"id": "a", "name": "Ops"}]},
        "/rest/applications/get-data/get-app-details": {"app": {"dashboards": [{"id": "d", "name": "Main", "title": "Main"}]}},
        "/rest/applications/get-data/get-dashboard-details": {"columns": [{"gadgets": [
            {"id": "g", "gadgetType": "chart", "header": {"xplg_title": "Errors"}, "data": {"searchQuery": "ERROR in log.payments"}}]}]},
        "/message/messageJsonApi.jsp": json.dumps({"data": {"collectionData": [
            {"Folders": "shop", "totalLogs": 2, "collectedLogs": 1, "unCollectedLogsData": [{"path": "shop,audit"}]}]}}),
        "/rest/admin/overview/systemhealth": {"statuses": [{"name": "Data", "severityDisplayName": "Good", "lut": "now"}]},
    })
    source = client(xplg)
    catalog = [t.name for t in source.get_schemas() if "::" not in t.name]
    rows = {name: source.execute_query({"table": name}) for name in catalog}
    assert len(catalog) == 11 and not [name for name, df in rows.items() if df.empty]
    assert rows["collection_status"].loc[0, "uncollected_logs"] == "shop/audit"
    assert rows["dashboard_widgets"].loc[0, "search"] == "ERROR in log.payments"
    # The pattern itself contains the separator of the line it is listed on.
    assert rows["logs"].loc[0, "pattern"] == PATTERN
    assert source.execute_query({"dashboard": "Ops/Main"})["widget"].tolist() == ["Errors"]


def test_relative_start_is_counted_from_now(xplg):
    xplg.routes[WIDGET] = widget('"Count"\n"1"\n')
    client(xplg).execute_query({"search": "* in log.payments | count", "start": "-90m"})
    sent = datetime.strptime(xplg.sent(WIDGET)[0]["query"]["startTimeFullStr"], "%m/%d/%Y %H:%M:%S")
    expected = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=90)
    assert abs((sent - expected).total_seconds()) < 60
