"""OracleBIClient against a fake BI Presentation Services SOAP endpoint.

Only the HTTP boundary is replaced: `FakeBIServer` answers the web-service
operations the way Oracle documents them (sessions, QueryResults pages with
`finished` / `queryID`, a rowset whose inline schema carries the headings),
so the tests state what the connector promises rather than which requests it
happens to send.
"""

import re
from unittest.mock import MagicMock
from xml.sax.saxutils import escape, unescape

import pandas as pd
import pytest

from app.ai.context.sections.tables_schema_section import TablesSchemaContext
from app.data_sources.clients.oracle_bi_client import (
    OracleBIClient,
    quote_identifier,
    split_identifier,
)
from app.schemas.data_source_schema import DataSourceSummarySchema
from app.schemas.data_sources.configs import OracleBIConfig

ENV = "http://schemas.xmlsoap.org/soap/envelope/"
ROWSET_NS = "urn:schemas-microsoft-com:xml-analysis:rowset"


def column(name, caption=None, dtype="VARCHAR", aggr=None, description=None):
    return {"name": name, "caption": caption or name, "dtype": dtype, "aggr": aggr, "description": description}


def subject_area(name, tables, caption=None, description="", fails=None):
    """`tables`: {table name: (caption or None, [columns])}."""
    return {"name": name, "caption": caption or name, "tables": tables,
            "description": description, "fails": fails}


SAMPLE_SALES = subject_area("A - Sample Sales", {
    "Products": (None, [column("Product"), column("Category")]),
    "Base Facts": (None, [
        column("Revenue", dtype="DOUBLE", aggr="Sum"),
        column("Avg Price", dtype="DOUBLE", aggr="Avg"),
        column("Order Note", aggr="None"),
    ]),
}, description="Sample sales subject area")


class FakeBIServer:
    """The SOAP endpoint, as far as the connector uses it."""

    def __init__(self, areas=(), version="v12", result_columns=None, result_rows=None,
                 empty_pages_before=None, error_text=None):
        self.areas = {a["name"]: a for a in areas}
        self.ns = f"urn://oracle.bi.webservices/{version}"
        self.open_sessions = set()
        self.logons = 0
        self.requests = []          # (service, operation)
        self.request_namespaces = set()
        self.queries = {}           # query id -> remaining rows
        self.cancelled = []
        self.sent_sql = []
        self.page_sizes = []
        self.result_columns = result_columns or []
        self.result_rows = result_rows or []
        # {page number (1-based, fetchNext pages): empty answers given first}
        self.empty_pages_before = dict(empty_pages_before or {})
        self.error_text = error_text
        self.http = MagicMock()
        self.http.post.side_effect = self._post

    # -- plumbing -------------------------------------------------------

    def attach(self, client: OracleBIClient) -> OracleBIClient:
        client._http = self.http
        client._sleep = lambda _seconds: None
        return client

    def _response(self, body: str, status: int = 200):
        payload = (
            f'<?xml version="1.0" encoding="UTF-8"?><soap:Envelope xmlns:soap="{ENV}" '
            f'xmlns:sawsoap="{self.ns}"><soap:Body>{body}</soap:Body></soap:Envelope>'
        ).encode()
        resp = MagicMock()
        resp.status_code = status
        resp.content = payload
        resp.text = payload.decode()
        return resp

    def _fault(self, message: str, code: str = "ERR"):
        return self._response(
            f"<soap:Fault><faultcode>soap:Server</faultcode><faultstring>{escape(message)}</faultstring>"
            '<detail><e:Error xmlns:e="com.siebel.analytics.web/soap/error/v1">'
            f"<e:Code>{code}</e:Code></e:Error></detail></soap:Fault>"
        )

    @staticmethod
    def _field(text: str, name: str) -> str:
        m = re.search(rf"<\w+:{name}>(.*?)</\w+:{name}>", text, re.S)
        return unescape(m.group(1)) if m else ""

    def _post(self, url, data=None, **_kwargs):
        text = data.decode()
        service = url.split("SoapImpl=", 1)[1]
        operation = re.search(r"<soapenv:Body><\w+:(\w+)", text).group(1)
        self.requests.append((service, operation))
        self.request_namespaces.add(re.search(r'xmlns:v="([^"]+)"', text).group(1))
        if operation == "logon":
            if self._field(text, "password") != "secret":
                return self._fault("Invalid login credentials", "AUTH01")
            self.logons += 1
            sid = f"session-{self.logons}"
            self.open_sessions.add(sid)
            return self._response(f"<sawsoap:logonResult><sawsoap:sessionID>{sid}</sawsoap:sessionID></sawsoap:logonResult>")
        sid = self._field(text, "sessionID")
        if sid not in self.open_sessions:
            return self._fault("Invalid session ID or session expired", "SESSION")
        return getattr(self, f"_{operation}")(text, sid)

    # -- session / metadata ---------------------------------------------

    def _logoff(self, _text, sid):
        self.open_sessions.discard(sid)
        return self._response("<sawsoap:logoffResult/>")

    def _getSubjectAreas(self, _text, _sid):
        items = "".join(
            f"<sawsoap:subjectArea><sawsoap:name>{escape(quote_identifier(a['name']))}</sawsoap:name>"
            f"<sawsoap:displayName>{escape(a['caption'])}</sawsoap:displayName></sawsoap:subjectArea>"
            for a in self.areas.values()
        )
        return self._response(f"<sawsoap:getSubjectAreasResult>{items}</sawsoap:getSubjectAreasResult>")

    def _describeSubjectArea(self, text, _sid):
        asked = self._field(text, "subjectAreaName")
        plain = split_identifier(asked)[0]
        area = self.areas.get(plain)
        if area is None:
            # The BI Server echoes an unknown name back, empty.
            return self._response(
                "<sawsoap:describeSubjectAreaResult><sawsoap:subjectArea>"
                f"<sawsoap:name>{escape(asked)}</sawsoap:name><sawsoap:businessModel></sawsoap:businessModel>"
                "</sawsoap:subjectArea></sawsoap:describeSubjectAreaResult>"
            )
        if area["fails"]:
            return self._fault(area["fails"])
        sa_q = quote_identifier(area["name"])
        tables = ""
        for table, (caption, columns) in area["tables"].items():
            t_q = f"{sa_q}.{quote_identifier(table)}"
            cols = "".join(
                f"<sawsoap:columns><sawsoap:name>{escape(t_q + '.' + quote_identifier(c['name']))}</sawsoap:name>"
                f"<sawsoap:displayName>{escape(c['caption'])}</sawsoap:displayName>"
                + (f"<sawsoap:description>{escape(c['description'])}</sawsoap:description>" if c["description"] else "")
                + f"<sawsoap:dataType>{c['dtype']}</sawsoap:dataType>"
                + f"<sawsoap:aggregateable>{'true' if c['aggr'] else 'false'}</sawsoap:aggregateable>"
                + (f"<sawsoap:aggrRule>{c['aggr']}</sawsoap:aggrRule>" if c["aggr"] else "")
                + "</sawsoap:columns>"
                for c in columns
            )
            tables += (
                f"<sawsoap:tables><sawsoap:name>{escape(t_q)}</sawsoap:name>"
                f"<sawsoap:displayName>{escape(caption or table)}</sawsoap:displayName>{cols}</sawsoap:tables>"
            )
        return self._response(
            "<sawsoap:describeSubjectAreaResult><sawsoap:subjectArea>"
            f"<sawsoap:name>{escape(sa_q)}</sawsoap:name>"
            f"<sawsoap:displayName>{escape(area['caption'])}</sawsoap:displayName>"
            f"<sawsoap:description>{escape(area['description'])}</sawsoap:description>"
            f"<sawsoap:businessModel>BM</sawsoap:businessModel>{tables}"
            "</sawsoap:subjectArea></sawsoap:describeSubjectAreaResult>"
        )

    # -- queries ----------------------------------------------------------

    def _rowset(self, rows, with_schema: bool) -> str:
        schema = ""
        if with_schema:
            elements = "".join(
                f'<xsd:element name="Column{i}" type="xsd:{c["type"]}" '
                + (f'saw-sql:columnHeading="{escape(c["heading"])}" ' if c.get("heading") else "")
                + (f'saw-sql:tableHeading="{escape(c["table"])}" ' if c.get("table") else "")
                + "/>"
                for i, c in enumerate(self.result_columns)
            )
            schema = (
                '<xsd:schema xmlns:saw-sql="urn:saw-sql"><xsd:element name="Row"><xsd:complexType>'
                f"<xsd:sequence>{elements}</xsd:sequence></xsd:complexType></xsd:element></xsd:schema>"
            )
        body = "".join(
            "<Row>" + "".join(
                f"<Column{i}>{escape(str(v))}</Column{i}>" for i, v in enumerate(row) if v is not None
            ) + "</Row>"
            for row in rows
        )
        return f'<rowset xmlns="{ROWSET_NS}" xmlns:xsd="http://www.w3.org/2001/XMLSchema">{schema}{body}</rowset>'

    def _page(self, query_id: str, with_schema: bool, tag: str):
        state = self.queries[query_id]
        page_no = state["page"]
        if self.empty_pages_before.get(page_no, 0) > 0:
            self.empty_pages_before[page_no] -= 1
            rows = []
        else:
            rows, state["rows"] = state["rows"][:state["size"]], state["rows"][state["size"]:]
            state["page"] += 1
        # Finished once nothing is left to hand out (an empty answer given
        # while rows remain is the "not available yet" page).
        finished = not state["rows"]
        if finished:
            del self.queries[query_id]
        return self._response(
            f"<sawsoap:{tag}><sawsoap:return><sawsoap:rowset>{escape(self._rowset(rows, with_schema))}</sawsoap:rowset>"
            f"<sawsoap:queryID>{query_id}</sawsoap:queryID>"
            f"<sawsoap:finished>{'true' if finished else 'false'}</sawsoap:finished>"
            f"</sawsoap:return></sawsoap:{tag}>"
        )

    def _executeXMLQuery(self, text, _sid):
        report = re.search(r"<!\[CDATA\[(.*?)\]\]>", text, re.S).group(1)
        self.sent_sql.append(unescape(re.search(r"<logicalSQL>(.*?)</logicalSQL>", report, re.S).group(1)))
        size = int(self._field(text, "maxRowsPerPage"))
        self.page_sizes.append(size)
        if self.error_text:
            return self._response(
                "<sawsoap:executeXMLQueryResult><sawsoap:return><sawsoap:rowset>"
                + escape(f'<rowset xmlns="{ROWSET_NS}">{self.error_text}</rowset>')
                + "</sawsoap:rowset></sawsoap:return></sawsoap:executeXMLQueryResult>"
            )
        query_id = f"Q{len(self.sent_sql)}"
        self.queries[query_id] = {"rows": list(self.result_rows), "size": size, "page": 0}
        return self._page(query_id, True, "executeXMLQueryResult")

    def _fetchNext(self, text, _sid):
        return self._page(self._field(text, "queryID"), False, "fetchNextResult")

    def _cancelQuery(self, text, _sid):
        query_id = self._field(text, "queryID")
        self.cancelled.append(query_id)
        self.queries.pop(query_id, None)
        return self._response("<sawsoap:cancelQueryResult/>")


def make_client(server: FakeBIServer, **kwargs) -> OracleBIClient:
    kwargs.setdefault("password", "secret")
    return server.attach(OracleBIClient(host="https://bi.example.com", username="analyst", **kwargs))


SQL = 'SELECT "Products"."Product", "Base Facts"."Revenue" FROM "A - Sample Sales"'
TWO_COLUMNS = [
    {"type": "string", "heading": "Product", "table": "Products"},
    {"type": "double", "heading": "Revenue", "table": "Base Facts"},
]


def numbered_rows(n):
    return [(f"item-{i}", float(i)) for i in range(n)]


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------

class TestSessions:
    @pytest.mark.parametrize("operation", [
        lambda c: c.test_connection(),
        lambda c: c.get_schemas(),
        lambda c: c.execute_query(SQL),
    ], ids=["test_connection", "get_schemas", "execute_query"])
    def test_an_operation_leaves_no_session_open_on_the_server(self, operation):
        server = FakeBIServer([SAMPLE_SALES], result_columns=TWO_COLUMNS, result_rows=numbered_rows(3))
        operation(make_client(server))
        assert server.logons == 1
        assert server.open_sessions == set()

    def test_a_failed_query_still_ends_its_session(self):
        server = FakeBIServer(error_text="Bad column. Error Codes: ACIOA5LN")
        with pytest.raises(RuntimeError):
            make_client(server).execute_query(SQL)
        assert server.open_sessions == set()

    def test_a_held_session_is_reused_until_closed(self):
        server = FakeBIServer([SAMPLE_SALES], result_columns=TWO_COLUMNS, result_rows=numbered_rows(2))
        client = make_client(server)
        client.connect()
        client.connect()
        client.execute_query(SQL)
        client.get_schemas()
        assert server.logons == 1
        assert len(server.open_sessions) == 1
        client.close()
        assert server.open_sessions == set()

    def test_an_operation_without_a_held_session_uses_and_closes_its_own_http_session(self, monkeypatch):
        """Logon sets a session cookie: operations must not share a cookie jar."""
        server = FakeBIServer([SAMPLE_SALES], result_columns=TWO_COLUMNS, result_rows=numbered_rows(2))
        opened = []

        def new_http():
            http = MagicMock()
            http.post.side_effect = server._post
            opened.append(http)
            return http

        monkeypatch.setattr("app.data_sources.clients.oracle_bi_client.pinned_session", new_http)
        client = OracleBIClient(host="https://bi.example.com", username="analyst", password="secret")
        client.execute_query(SQL)
        client.get_schemas()
        assert len(opened) == 2
        assert all(http.close.called for http in opened)
        assert server.open_sessions == set()

    def test_rejected_credentials_fail_the_connection_test_with_the_servers_reason(self):
        server = FakeBIServer([SAMPLE_SALES])
        result = make_client(server, password="wrong").test_connection()
        assert result["success"] is False
        assert "Invalid login credentials" in result["message"]

    @pytest.mark.parametrize("kwargs", [{"host": ""}, {"username": None}, {"password": None}])
    def test_missing_host_or_credentials_fail_before_any_request(self, kwargs):
        args = {"host": "https://bi.example.com", "username": "u", "password": "p", **kwargs}
        server = FakeBIServer()
        client = server.attach(OracleBIClient(**args))
        with pytest.raises(RuntimeError):
            client.connect()
        assert server.requests == []

    def test_an_http_error_is_reported_with_its_status(self):
        server = FakeBIServer()
        client = make_client(server)
        server.http.post.side_effect = lambda *a, **k: server._response("", status=503)
        with pytest.raises(RuntimeError, match="503"):
            client.connect()

    def test_a_login_page_in_place_of_soap_is_named_as_such(self):
        """/analytics-ws behind single sign-on answers 200 with HTML."""
        server = FakeBIServer()
        client = make_client(server)
        page = MagicMock(status_code=200, content=b"<!DOCTYPE html><html><body>Sign in<br></body></html>")
        server.http.post.side_effect = lambda *a, **k: page
        result = client.test_connection()
        assert result["success"] is False
        assert "single sign-on" in result["message"]


class TestWebServicesVersion:
    @pytest.mark.parametrize("version", ["v7", "v12", "v13"])
    def test_requests_and_answers_follow_the_configured_version(self, version):
        server = FakeBIServer([SAMPLE_SALES], version=version, result_columns=TWO_COLUMNS,
                              result_rows=numbered_rows(2))
        client = make_client(server, api_version=version)
        assert [t.name for t in client.get_schemas()] == ["A - Sample Sales/Products", "A - Sample Sales/Base Facts"]
        assert len(client.execute_query(SQL)) == 2
        assert server.request_namespaces == {f"urn://oracle.bi.webservices/{version}"}

    def test_the_default_version_is_v12(self):
        server = FakeBIServer([SAMPLE_SALES])
        make_client(server).test_connection()
        assert server.request_namespaces == {"urn://oracle.bi.webservices/v12"}

    @pytest.mark.parametrize("bad", ["12", "v12/../x", "latest", 'v1"'])
    def test_a_version_that_is_not_a_wsdl_version_is_refused(self, bad):
        with pytest.raises(ValueError):
            OracleBIClient(host="https://bi.example.com", username="u", password="p", api_version=bad)
        with pytest.raises(ValueError):
            OracleBIConfig(host="https://bi.example.com", api_version=bad)


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------

class TestDiscovery:
    def test_one_table_per_presentation_table_with_its_columns(self):
        tables = make_client(FakeBIServer([SAMPLE_SALES])).get_schemas()
        by_name = {t.name: t for t in tables}
        assert set(by_name) == {"A - Sample Sales/Products", "A - Sample Sales/Base Facts"}
        assert [c.name for c in by_name["A - Sample Sales/Products"].columns] == ["Product", "Category"]
        assert by_name["A - Sample Sales/Base Facts"].columns[0].dtype == "DOUBLE"
        meta = by_name["A - Sample Sales/Products"].metadata_json["oracle_bi"]
        assert meta["subjectArea"] == '"A - Sample Sales"'
        assert meta["tableName"] == '"A - Sample Sales"."Products"'

    def test_tables_and_columns_carry_the_names_a_query_takes_not_the_captions(self):
        """A caption is a label (often localized); Logical SQL takes the name."""
        area = subject_area("Ventas", {
            "Fact Orders": ("Pedidos", [column("Net Amount", caption="Importe neto", description="After discounts")]),
        }, caption="Ventas (ES)")
        table = make_client(FakeBIServer([area])).get_schemas()[0]
        assert table.name == "Ventas/Fact Orders"
        col = table.columns[0]
        assert col.name == "Net Amount"
        assert "Importe neto" in col.description and "After discounts" in col.description
        meta = table.metadata_json["oracle_bi"]
        assert meta["caption"] == "Pedidos"
        assert meta["subjectAreaCaption"] == "Ventas (ES)"

    def test_a_caption_equal_to_the_name_adds_nothing(self):
        table = make_client(FakeBIServer([SAMPLE_SALES])).get_schemas()[0]
        meta = table.metadata_json["oracle_bi"]
        assert "caption" not in meta and "subjectAreaCaption" not in meta
        assert table.columns[0].description is None

    @pytest.mark.parametrize("name", ['Say "Hi"', "Dotted.Name", "Plain"])
    def test_names_with_quotes_or_dots_survive_the_round_trip(self, name):
        area = subject_area("Area", {name: (None, [column(name)])})
        table = make_client(FakeBIServer([area])).get_schemas()[0]
        assert table.name == f"Area/{name}"
        assert table.columns[0].name == name

    def test_a_column_the_model_aggregates_is_marked_as_a_measure_with_its_rule(self):
        tables = make_client(FakeBIServer([SAMPLE_SALES])).get_schemas()
        facts = {c.name: c for t in tables if t.name.endswith("Base Facts") for c in t.columns}
        assert facts["Revenue"].metadata == {"role": "measure", "summarize_by": "Sum"}
        assert facts["Avg Price"].metadata["summarize_by"] == "Avg"
        assert facts["Order Note"].metadata is None
        attributes = [c for t in tables if t.name.endswith("Products") for c in t.columns]
        assert all(c.metadata is None for c in attributes)

    def test_an_unknown_subject_area_echoed_back_empty_yields_no_tables(self):
        assert make_client(FakeBIServer())._describe_subject_area('"Missing"') == {}

    @pytest.mark.parametrize("flt, expected", [
        ("Finance", {"Finance"}),
        ("finance , A - Sample Sales", {"Finance", "A - Sample Sales"}),
        ('"Finance"', {"Finance"}),
        ("Finanzas", {"Finance"}),           # by caption
        (None, {"Finance", "A - Sample Sales", "HR"}),
        ("", {"Finance", "A - Sample Sales", "HR"}),
    ])
    def test_the_subject_area_filter_narrows_the_catalog(self, flt, expected):
        areas = [
            SAMPLE_SALES,
            subject_area("Finance", {"GL": (None, [column("Account")])}, caption="Finanzas"),
            subject_area("HR", {"People": (None, [column("Name")])}),
        ]
        tables = make_client(FakeBIServer(areas), subject_areas=flt).get_schemas()
        assert {t.name.split("/")[0] for t in tables} == expected

    def test_a_subject_area_that_cannot_be_described_is_skipped_and_reported(self):
        areas = [
            SAMPLE_SALES,
            subject_area("Broken", {}, fails="Access denied for user"),
            subject_area("HR", {"People": (None, [column("Name")])}),
        ]
        client = make_client(FakeBIServer(areas))
        tables = client.get_schemas()
        assert {t.name.split("/")[0] for t in tables} == {"A - Sample Sales", "HR"}
        assert client.unindexed_table_prefixes() == ["Broken"]
        stats = client.index_stats()
        assert stats["unreadable_subject_area_count"] == 1
        assert stats["unreadable_subject_areas"][0]["subjectArea"] == "Broken"
        assert "Access denied" in stats["unreadable_subject_areas"][0]["reason"]

    def test_a_clean_crawl_reports_nothing_unread(self):
        client = make_client(FakeBIServer([SAMPLE_SALES]))
        client.get_schemas()
        assert client.unindexed_table_prefixes() == []
        assert client.index_stats() == {}

    def test_a_crawl_that_reads_no_subject_area_at_all_fails(self):
        areas = [subject_area(n, {}, fails="Access denied") for n in ("A", "B")]
        server = FakeBIServer(areas)
        with pytest.raises(RuntimeError, match="Access denied"):
            make_client(server).get_schemas()
        assert server.open_sessions == set()

    def test_get_schema_resolves_a_full_name_and_refuses_an_ambiguous_bare_one(self):
        areas = [
            SAMPLE_SALES,
            subject_area("Returns", {"Products": (None, [column("Product")]), "Reasons": (None, [column("Reason")])}),
        ]
        client = make_client(FakeBIServer(areas))
        assert client.get_schema("Returns/Products").name == "Returns/Products"
        assert client.get_schema("Reasons").name == "Returns/Reasons"
        with pytest.raises(ValueError):
            client.get_schema("Products")
        with pytest.raises(RuntimeError):
            client.get_schema("Nowhere")

    def test_connection_test_counts_what_the_filter_keeps(self):
        server = FakeBIServer([SAMPLE_SALES, subject_area("HR", {})])
        assert make_client(server).test_connection()["subject_areas"] == 2
        assert make_client(server, subject_areas="HR").test_connection()["subject_areas"] == 1
        empty = make_client(FakeBIServer()).test_connection()
        assert empty["success"] is True and empty["subject_areas"] == 0


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------

class TestExecuteQuery:
    @pytest.mark.parametrize("total", [0, 1, 4999, 5000, 5001, 9999])
    def test_every_row_of_a_result_within_the_limit_is_returned(self, total):
        rows = numbered_rows(total)
        server = FakeBIServer(result_columns=TWO_COLUMNS, result_rows=rows)
        df = make_client(server).execute_query(SQL)
        assert len(df) == total
        assert list(df.columns) == ["Product", "Revenue"]
        if total:
            assert df["Product"].tolist() == [r[0] for r in rows]
            assert df["Revenue"].sum() == sum(r[1] for r in rows)
        assert "bow_notice" not in df.attrs
        assert server.queries == {} and server.cancelled == []

    @pytest.mark.parametrize("total, limit", [(12, 5), (10001, 10000), (30000, 7000), (6, 5)])
    def test_a_result_past_the_limit_is_cut_said_so_and_released(self, total, limit):
        server = FakeBIServer(result_columns=TWO_COLUMNS, result_rows=numbered_rows(total))
        df = make_client(server).execute_query(SQL, max_rows=limit)
        assert len(df) == limit
        assert str(limit) in df.attrs["bow_notice"]
        assert server.queries == {}, "the unread query was left open on the server"
        assert server.open_sessions == set()

    @pytest.mark.parametrize("limit", [5, 5000, 10000])
    def test_a_result_of_exactly_the_limit_is_not_reported_as_cut(self, limit):
        server = FakeBIServer(result_columns=TWO_COLUMNS, result_rows=numbered_rows(limit))
        df = make_client(server).execute_query(SQL, max_rows=limit)
        assert len(df) == limit
        assert "bow_notice" not in df.attrs

    @pytest.mark.parametrize("max_rows", [None, 0])
    def test_no_limit_given_means_the_default_limit(self, max_rows):
        server = FakeBIServer(result_columns=TWO_COLUMNS, result_rows=numbered_rows(40))
        assert len(make_client(server).execute_query(SQL, max_rows=max_rows)) == 40

    def test_a_page_is_never_larger_than_the_page_size(self):
        server = FakeBIServer(result_columns=TWO_COLUMNS, result_rows=numbered_rows(3))
        make_client(server).execute_query(SQL, max_rows=1_000_000)
        assert max(server.page_sizes) <= OracleBIClient.PAGE_ROWS

    def test_empty_pages_of_an_unfinished_query_are_waited_through(self):
        rows = numbered_rows(12000)
        server = FakeBIServer(result_columns=TWO_COLUMNS, result_rows=rows, empty_pages_before={1: 3})
        df = make_client(server).execute_query(SQL, max_rows=20000)
        assert len(df) == 12000

    def test_a_query_that_never_finishes_fails_and_is_released(self):
        server = FakeBIServer(result_columns=TWO_COLUMNS, result_rows=numbered_rows(12000),
                              empty_pages_before={1: 10_000})
        with pytest.raises(RuntimeError, match="did not finish"):
            make_client(server).execute_query(SQL, max_rows=20000)
        assert server.queries == {} and server.open_sessions == set()

    def test_values_are_typed_from_the_rowset_schema(self):
        columns = [
            {"type": "string", "heading": "Name"}, {"type": "int", "heading": "Units"},
            {"type": "double", "heading": "Price"}, {"type": "dateTime", "heading": "Sold"},
            {"type": "boolean", "heading": "Open"},
        ]
        rows = [("a", 3, 1.5, "2024-02-29T10:00:00", "true"), ("b", None, None, None, "false")]
        df = make_client(FakeBIServer(result_columns=columns, result_rows=rows)).execute_query(SQL)
        assert df["Units"].tolist()[0] == 3 and pd.isna(df["Units"][1])
        assert df["Price"].dtype.kind == "f"
        assert df["Sold"][0] == pd.Timestamp("2024-02-29 10:00:00")
        assert df["Open"].tolist() == [True, False]

    def test_a_column_null_in_every_row_is_still_a_column(self):
        columns = [{"type": "string", "heading": "Name"}, {"type": "string", "heading": "Note"}]
        df = make_client(FakeBIServer(result_columns=columns, result_rows=[("a", None), ("b", None)])).execute_query(SQL)
        assert list(df.columns) == ["Name", "Note"]
        assert df["Note"].isna().all()

    def test_columns_with_one_heading_stay_distinct(self):
        columns = [
            {"type": "string", "heading": "Name", "table": "Customers"},
            {"type": "string", "heading": "Name", "table": "Products"},
            {"type": "string", "heading": "Same"}, {"type": "string", "heading": "Same"},
        ]
        df = make_client(FakeBIServer(result_columns=columns, result_rows=[("c", "p", "x", "y")])).execute_query(SQL)
        assert len(set(df.columns)) == 4
        assert df.iloc[0].tolist() == ["c", "p", "x", "y"]
        assert "Customers.Name" in df.columns and "Products.Name" in df.columns

    def test_columns_without_headings_keep_their_rowset_names(self):
        columns = [{"type": "string"}, {"type": "double"}]
        df = make_client(FakeBIServer(result_columns=columns, result_rows=[("a", 1.0)])).execute_query(SQL)
        assert list(df.columns) == ["Column0", "Column1"]

    def test_an_error_inside_the_rowset_is_raised_with_oracles_code(self):
        server = FakeBIServer(error_text="Please have your administrator review. Error Codes: ACIOA5LN")
        with pytest.raises(RuntimeError, match="ACIOA5LN"):
            make_client(server).execute_query(SQL)

    @pytest.mark.parametrize("sql", [
        'SELECT "T"."A & B" FROM "S" WHERE "T"."N" < 5 AND "T"."M" > 2',
        "SELECT \"T\".\"C\" FROM \"S\" WHERE \"T\".\"C\" = 'x]]>y'",
        'SELECT "T"."Ünïcödé" FROM "S"',
    ])
    def test_the_statement_reaches_the_server_unchanged(self, sql):
        server = FakeBIServer(result_columns=TWO_COLUMNS, result_rows=[])
        make_client(server).execute_query(sql)
        assert server.sent_sql == [sql]

    @pytest.mark.parametrize("sql", ["", "   ", None])
    def test_an_empty_statement_is_refused_before_any_request(self, sql):
        server = FakeBIServer()
        with pytest.raises(ValueError):
            make_client(server).execute_query(sql)
        assert server.requests == []


# ---------------------------------------------------------------------------
# Names and the agent's context
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("parts", [
    ["A - Sample Sales"], ["A - Sample Sales", "Products", "Product"], ['Say "Hi"', "x.y"], ["a", "b"],
])
def test_a_quoted_name_path_splits_back_into_its_parts(parts):
    assert split_identifier(".".join(quote_identifier(p) for p in parts)) == parts


def test_a_bare_name_path_splits_on_dots():
    assert split_identifier("Sales.Products") == ["Sales", "Products"]
    assert split_identifier("") == []


def _context(tables):
    return TablesSchemaContext(data_sources=[TablesSchemaContext.DataSource(
        info=DataSourceSummarySchema(id="1", name="BI", type="oracle_bi"), tables=tables,
    )])


def test_a_caption_that_differs_from_the_name_reaches_the_agents_schema_context():
    area = subject_area("Ventas", {"Fact Orders": ("Pedidos", [column("Net Amount", dtype="DOUBLE", aggr="Sum")])})
    tables = make_client(FakeBIServer([area])).get_schemas()
    out = _context(tables).render_combined(top_k_per_ds=10, index_limit=200)
    assert 'caption="Pedidos"' in out
    assert 'role="measure"' in out and 'summarize_by="Sum"' in out


def test_tables_without_a_distinct_caption_render_no_oracle_bi_block():
    tables = make_client(FakeBIServer([SAMPLE_SALES])).get_schemas()
    out = _context(tables).render_combined(top_k_per_ds=10, index_limit=200)
    assert "<oracle_bi" not in out


def test_the_query_guide_is_part_of_the_client_description():
    client = OracleBIClient(host="https://bi.example.com", username="u", password="p")
    assert client.system_prompt().strip() in client.description
