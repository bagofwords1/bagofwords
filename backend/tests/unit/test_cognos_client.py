"""Cognos Analytics connector contract against the in-process simulator.

The simulator (tools/cognos/mock_cognos_server.py) is the remote boundary: a
real HTTP server with a content store, per-user permissions, sessions with an
anti-forgery token, and a query engine that evaluates the report
specifications it is sent. Everything on our side (client, registry, schema
rendering) runs for real, and expected numbers are computed independently
from the simulator's raw rows.
"""
import base64
import importlib.util
import json
import sys
import threading
from collections import defaultdict
from pathlib import Path

import pandas as pd
import pytest
import requests

from app.core.egress import pinned_session
from app.data_sources.clients import _windows_auth_session
from app.data_sources.clients.cognos_client import (
    CognosClient,
    CognosError,
    parse_mashup_output,
    parse_report_output,
    parse_report_specification,
)

_MOCK_PATH = Path(__file__).resolve().parents[3] / "tools" / "cognos" / "mock_cognos_server.py"
SALES = "Samples/Models/Sales Analytics"
PACKAGE = "Samples/Models/GO Sales (query)"


def _load_mock():
    if "cognos_mock" in sys.modules:
        return sys.modules["cognos_mock"]
    spec = importlib.util.spec_from_file_location("cognos_mock", _MOCK_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules["cognos_mock"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def cognos_server():
    mock = _load_mock()
    server = mock.make_server(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield {"mock": mock, "url": f"http://127.0.0.1:{server.server_address[1]}"}
    server.shutdown()


@pytest.fixture
def cognos(cognos_server):
    cognos_server["mock"].reset()
    yield cognos_server
    cognos_server["mock"].reset()


def client(cognos, user="admin", **kwargs):
    mock = cognos["mock"]
    if not ({"api_key", "kerberos", "windows_auth"} & set(kwargs)):
        kwargs.setdefault("namespace", "CognosEx")
        kwargs.setdefault("username", user)
        kwargs.setdefault("password", mock.USERS[user]["password"] if user in mock.USERS else "wrong")
    return CognosClient(server_url=cognos["url"], **kwargs)


def by_name(tables):
    return {t.name: t for t in tables}


def meta(table):
    return table.metadata_json["cognos"]


def joined_rows(mock):
    """Order lines with their customer and product, straight from the raw data."""
    customers = {c["Customer_ID"]: c for c in mock.DATA["Customers"]}
    products = {p["Product_ID"]: p for p in mock.DATA["Products"]}
    return [{**o, **customers[o["Customer_ID"]], **products[o["Product_ID"]]} for o in mock.DATA["Orders"]]


def paths_called(mock, method=None):
    return [path for m, path, _ in mock.REQUEST_LOG if method is None or m == method]


# ── Registry ────────────────────────────────────────────────────────────────


# ── Sign-in ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kwargs", [
    {"namespace": "CognosEx", "username": "alice", "password": "nope"},
    {"api_key": "key-revoked"},
    {"namespace": "CognosEx", "username": "ghost", "password": "x"},
])
def test_bad_credentials_fail_the_connection_test(cognos, kwargs):
    result = CognosClient(server_url=cognos["url"], **kwargs).test_connection()
    assert result["success"] is False and result["message"]
    assert not cognos["mock"].SESSIONS


def test_unknown_namespace_error_names_the_namespaces_the_server_offers(cognos):
    result = client(cognos, namespace="Nope").test_connection()
    assert result["success"] is False
    assert all(ns in result["message"] for ns in cognos["mock"].NAMESPACES)


class _GatewayTicket(requests.auth.AuthBase):
    """What a Kerberos / NTLM library does at the HTTP layer: add a Negotiate token."""

    def __init__(self, principal):
        self.principal = principal

    def __call__(self, request):
        request.headers["Authorization"] = "Negotiate " + base64.b64encode(self.principal.encode()).decode()
        return request


@pytest.fixture
def gateway(monkeypatch):
    """Stand in for the Windows-auth helper: the ticket is the boundary."""
    built = []

    class FakeWindowsAuthSessions:
        def __init__(self, username=None, password=None, *, kerberos=False, principal=None, verify_ssl=True, **_):
            self.kwargs = {"username": username, "kerberos": kerberos, "principal": principal,
                           "verify_ssl": verify_ssl}
            built.append(self.kwargs)
            self._session = pinned_session()
            self._session.auth = _GatewayTicket(principal or f"{username}@EXAMPLE.COM")

        def get(self):
            return self._session

    monkeypatch.setattr(_windows_auth_session, "WindowsAuthSessions", FakeWindowsAuthSessions)
    return built


@pytest.mark.parametrize("kwargs,kerberos", [
    ({"kerberos": True, "principal": "alice@EXAMPLE.COM"}, True),
    ({"windows_auth": True, "username": "alice", "password": "pw"}, False),
])
def test_gateway_single_sign_on_opens_a_session_without_a_cognos_password(cognos, gateway, kwargs, kerberos):
    c = CognosClient(server_url=cognos["url"], **kwargs)
    names = [t.name for t in c.get_schemas()]
    assert f"{SALES}/Orders" in names
    assert not any(n.startswith("Restricted/") for n in names), "the SSO identity is alice, not an administrator"
    assert gateway[0]["kerberos"] is kerberos
    assert not any(m == "PUT" and p.endswith("/session") for m, p, _ in cognos["mock"].REQUEST_LOG)


def test_gateway_that_refuses_the_ticket_is_reported_as_a_sign_on_failure(cognos, gateway):
    cognos["mock"].SSO_ENABLED = False
    result = CognosClient(server_url=cognos["url"], kerberos=True, principal="alice@EXAMPLE.COM").test_connection()
    assert result["success"] is False and "single sign-on" in result["message"].lower()


def test_expired_session_is_renewed_transparently(cognos):
    c = client(cognos, "alice")
    first = c.execute_query(report="Samples/Reports/Revenue by Product Line")
    cognos["mock"].expire_sessions()
    second = c.execute_query(report="Samples/Reports/Revenue by Product Line")
    pd.testing.assert_frame_equal(first, second)


def test_url_forms_resolve_to_the_same_service(cognos):
    for url in (cognos["url"], cognos["url"] + "/", cognos["url"] + "/api/v1"):
        assert CognosClient(server_url=url, api_key="key-alice").test_connection()["success"] is True
    with pytest.raises(ValueError):
        CognosClient(server_url="  ", api_key="k")


# ── Discovery ───────────────────────────────────────────────────────────────


def test_package_with_readable_metadata_is_indexed_in_full(cognos):
    cognos["mock"].PACKAGE_METADATA = True
    tables = by_name(client(cognos).get_schemas())
    package = cognos["mock"].PACKAGE_MODEL
    for subject in package["querySubject"]:
        columns = {c.name for c in tables[f"{PACKAGE}/{subject['label']}"].columns}
        assert columns == {w["queryItem"]["label"] for w in subject["item"]}
    assert "recovered" not in meta(tables[f"{PACKAGE}/Retailers"])


def test_a_report_saved_inside_a_package_cannot_shadow_a_query_subject(cognos):
    mock = cognos["mock"]
    mock._add("iREPINPKG", "report", "Sales", "iPKGGOSALES",
              specification=mock.OBJECTS["iREPREVLINE"]["specification"])
    tables = client(cognos).get_schemas()
    names = [t.name for t in tables]
    assert len(names) == len(set(names))
    same_path = [t for t in tables if meta(t).get("path") == f"{PACKAGE}/Sales" or t.name == f"{PACKAGE}/Sales"]
    assert {meta(t)["kind"] for t in same_path} == {"table", "report"}
    assert meta(by_name(tables)[f"{PACKAGE}/Sales"])["kind"] == "table"


def test_folder_scope_limits_what_is_indexed(cognos):
    names = [t.name for t in client(cognos, content_paths="Samples/Reports").get_schemas()]
    assert names and all("Samples/Reports/" in n for n in names)
    both = [t.name for t in client(cognos, content_paths="samples/models/Store Targets\nRestricted").get_schemas()]
    assert "Samples/Models/Store Targets/Targets" in both and "Restricted/Executive Compensation/Compensation" in both
    assert f"{SALES}/Orders" not in both


def test_extra_fields_are_read_wherever_the_server_puts_them(cognos):
    nested = by_name(client(cognos).get_schemas())
    cognos["mock"].FLAT_FIELDS = True
    flat = by_name(client(cognos).get_schemas())
    assert set(nested) == set(flat)
    assert meta(flat[f"{SALES}/Orders"])["description"] == meta(nested[f"{SALES}/Orders"])["description"]
    assert meta(flat["Samples/Reports/Orders by Country"])["sourceModel"] == SALES


def test_report_with_unreadable_specification_is_still_indexed_and_runnable(cognos):
    cognos["mock"].SPECIFICATION_READABLE = False
    c = client(cognos)
    report = by_name(c.get_schemas())["Samples/Reports/Orders by Country"]
    assert report.columns == [] and meta(report)["note"]
    assert [p["name"] for p in meta(report)["prompts"]] == ["pCountry", "pYear"]
    assert len(c.execute_query(report=report.name, parameters={"pCountry": "Canada"})) > 0


def test_model_that_could_not_be_read_is_reported_as_unread_not_gone(cognos):
    cognos["mock"].FAIL_METADATA_IDS.add("iDSETTARGETS")
    c = client(cognos)
    names = [t.name for t in c.get_schemas()]
    assert "Samples/Models/Store Targets/Targets" not in names and f"{SALES}/Orders" in names
    assert c.unindexed_table_prefixes() == ["Samples/Models/Store Targets"]


# ── Model queries ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("target", [
    SALES, f"{SALES}/Orders", f"{SALES}/Calculations", "iMODSALES", "samples/models/sales analytics",
])
def test_a_model_can_be_named_by_path_table_or_id(cognos, target):
    frame = client(cognos, "alice").execute_query(model=target, measures=["Orders.Quantity"])
    assert int(frame.iloc[0, 0]) == sum(o["Quantity"] for o in cognos["mock"].DATA["Orders"])


def test_a_bare_model_name_shared_by_two_models_is_refused_as_ambiguous(cognos):
    with pytest.raises(ValueError) as exc:
        client(cognos).execute_query(model="Sales Analytics", measures=["Revenue"])
    assert SALES in str(exc.value) and "Samples/Archive/Sales Analytics" in str(exc.value)


FILTER_CASES = [
    ({"Customers.Country": "Canada"}, lambda r: r["Country"] == "Canada"),
    ({"Customers.Country": ["Canada", "Japan"]}, lambda r: r["Country"] in ("Canada", "Japan")),
    ({"Orders.Quantity": {"op": ">=", "value": 20}}, lambda r: r["Quantity"] >= 20),
    ({"Orders.Quantity": {"op": "<", "value": 3}}, lambda r: r["Quantity"] < 3),
    ({"Orders.Order date": {"between": ["2024-01-01", "2024-03-31"]}},
     lambda r: "2024-01-01" <= r["Order_date"] <= "2024-03-31"),
    ({"Customers.Customer name": {"like": "Retailer 1%"}}, lambda r: r["Customer_name"].startswith("Retailer 1")),
    ({"Customers.Segment": {"not_in": ["Golf Shop", "Sports Store"]}},
     lambda r: r["Segment"] not in ("Golf Shop", "Sports Store")),
    ({"Large orders": True}, lambda r: r["Quantity"] >= 10),
    ({"Customers.Country": "Japan", "Products.Product line": ["Golf Equipment"]},
     lambda r: r["Country"] == "Japan" and r["Product_line"] == "Golf Equipment"),
]


@pytest.mark.parametrize("filters,keep", FILTER_CASES)
def test_filters_select_exactly_the_matching_rows(cognos, filters, keep):
    frame = client(cognos, "alice").execute_query(
        model=SALES, measures=["Orders.Revenue", {"field": "Orders.Order ID", "aggregate": "count", "alias": "Lines"}],
        filters=filters)
    rows = [r for r in joined_rows(cognos["mock"]) if keep(r)]
    assert rows, "the case must select something, or it proves nothing"
    assert int(frame["Lines"].iloc[0]) == len(rows)
    assert frame["Revenue"].iloc[0] == pytest.approx(sum(r["Revenue"] for r in rows), abs=0.01)


def test_where_and_having_expressions(cognos):
    frame = client(cognos, "alice").execute_query(
        model=SALES, dimensions=["Customers.Customer name"], measures=["Orders.Revenue"],
        where=["[Orders].[Quantity] >= 10 or [Customers].[Segment] = 'Golf Shop'"],
        having=["[Revenue] > 20000"])
    expected = defaultdict(float)
    for r in joined_rows(cognos["mock"]):
        if r["Quantity"] >= 10 or r["Segment"] == "Golf Shop":
            expected[r["Customer_name"]] += r["Revenue"]
    expected = {k: v for k, v in expected.items() if v > 20000}
    assert expected and set(frame["Customer name"]) == set(expected)
    with pytest.raises(ValueError):
        client(cognos, "alice").execute_query(model=SALES, measures=["Orders.Revenue"],
                                              having=["[Orders].[Cost] > 1"])


def test_sort_with_a_row_limit_is_a_top_n(cognos):
    frame = client(cognos, "alice").execute_query(
        model=SALES, dimensions=["Customers.Customer name"], measures=["Orders.Revenue"],
        sort=["-Revenue"], max_rows=5)
    totals = defaultdict(float)
    for r in joined_rows(cognos["mock"]):
        totals[r["Customer_name"]] += r["Revenue"]
    top = sorted(totals.items(), key=lambda kv: -kv[1])[:5]
    assert list(frame["Customer name"]) == [name for name, _ in top]
    ascending = client(cognos, "alice").execute_query(
        model=SALES, dimensions=["Customers.Customer name"], measures=["Orders.Revenue"],
        sort=[{"field": "Revenue", "desc": False}], max_rows=3)
    assert list(ascending["Customer name"]) == [n for n, _ in sorted(totals.items(), key=lambda kv: kv[1])[:3]]


def test_expression_measures_aggregate_overrides_and_model_calculations(cognos):
    frame = client(cognos, "alice").execute_query(
        model=SALES, dimensions=["Customers.Segment"],
        measures=[
            {"field": "Orders.Revenue", "aggregate": "average", "alias": "Avg revenue"},
            {"field": "Customers.Customer name", "aggregate": "countdistinct", "alias": "Customers"},
            {"expr": "total([Orders].[Revenue]) / count(distinct [Orders].[Order ID])", "alias": "Per order"},
            "Gross profit", "Margin %",
        ])
    groups = defaultdict(list)
    for r in joined_rows(cognos["mock"]):
        groups[r["Segment"]].append(r)
    assert len(frame) == len(groups)
    for _, row in frame.iterrows():
        rows = groups[row["Segment"]]
        revenue = sum(r["Revenue"] for r in rows)
        profit = sum(r["Revenue"] - r["Cost"] for r in rows)
        assert row["Avg revenue"] == pytest.approx(revenue / len(rows), rel=1e-6)
        assert row["Customers"] == len({r["Customer_name"] for r in rows})
        assert row["Per order"] == pytest.approx(revenue / len({r["Order_ID"] for r in rows}), rel=1e-6)
        assert row["Gross profit"] == pytest.approx(profit, abs=0.01)
        assert row["Margin %"] == pytest.approx(profit / revenue, rel=1e-6)


def test_expression_dimension_and_detail_rows(cognos):
    by_year = client(cognos, "alice").execute_query(
        model=SALES, dimensions=[{"expr": "year([Orders].[Order date])", "alias": "Year"}],
        measures=["Orders.Revenue"], sort=["Year"])
    expected = defaultdict(float)
    for o in cognos["mock"].DATA["Orders"]:
        expected[int(o["Order_date"][:4])] += o["Revenue"]
    assert [int(y) for y in by_year["Year"]] == sorted(expected)
    detail = client(cognos, "alice").execute_query(
        model=SALES, dimensions=["Orders.Order ID", "Orders.Order date"],
        measures=[{"field": "Orders.Revenue", "aggregate": "none"}],
        filters={"Customers.Country": "Canada"}, summarize=False, max_rows=100000)
    assert len(detail) == sum(1 for r in joined_rows(cognos["mock"]) if r["Country"] == "Canada")
    import datetime
    assert all(type(v) is datetime.date for v in detail["Order date"]), "a calendar date is not a timestamp"


def test_default_row_limit_and_explicit_limit(cognos):
    c = client(cognos, "alice")
    assert len(c.execute_query(model=SALES, dimensions=["Orders.Order ID"], max_rows=7)) == 7
    assert len(c.execute_query(model=SALES, dimensions=["Orders.Order ID"])) == len(cognos["mock"].DATA["Orders"])
    for bad in (0, -1, "many"):
        with pytest.raises(ValueError):
            c.execute_query(model=SALES, dimensions=["Orders.Order ID"], max_rows=bad)


def test_positional_and_dict_call_forms(cognos):
    c = client(cognos, "alice")
    total = sum(o["Revenue"] for o in cognos["mock"].DATA["Orders"])
    listed = c.execute_query("Products.Product line, Orders.Revenue", SALES)
    assert list(listed.columns) == ["Product line", "Revenue"] and listed["Revenue"].sum() == pytest.approx(total, abs=0.05)
    as_dict = c.execute_query({"model": SALES, "dimensions": ["Products.Product line"], "measures": ["Orders.Revenue"]})
    pd.testing.assert_frame_equal(listed.sort_values("Product line", ignore_index=True),
                                  as_dict.sort_values("Product line", ignore_index=True))
    as_json = c.query(json.dumps({"model": SALES, "measures": ["Orders.Revenue"]}))
    assert as_json.iloc[0, 0] == pytest.approx(total, abs=0.05)
    with pytest.raises(ValueError):
        c.execute_query({"model": SALES, "measures": ["Orders.Revenue"], "limit": 5})


def test_unknown_and_ambiguous_fields_are_refused_with_guidance(cognos):
    c = client(cognos, "alice")
    with pytest.raises(ValueError) as unknown:
        c.execute_query(model=SALES, measures=["Orders.Revenu"])
    assert "Orders.Revenue" in str(unknown.value)
    with pytest.raises(ValueError) as ambiguous:
        c.execute_query(model=SALES, dimensions=["Customer ID"])
    assert "Orders.Customer ID" in str(ambiguous.value) and "Customers.Customer ID" in str(ambiguous.value)
    with pytest.raises(ValueError):
        c.execute_query(model=SALES, measures=["Orders.Revenue"], where=["[Orders].[Nope] = 1"])
    with pytest.raises(ValueError):
        c.execute_query(model=SALES)
    with pytest.raises(ValueError):
        c.execute_query(model="No/Such/Model", measures=["x"])
    with pytest.raises(ValueError):
        c.execute_query(model=SALES, dimensions=["Customers.Country", "Customers.Country"])


def test_a_query_error_from_the_server_is_raised_with_its_message(cognos):
    with pytest.raises(CognosError) as exc:
        client(cognos, "alice").execute_query(
            model=SALES, measures=[{"expr": "nosuchfunction([Orders].[Revenue])", "alias": "x"}])
    assert "nosuchfunction" in str(exc.value)


def test_package_query_uses_recovered_references_and_passes_unknown_ones_through(cognos):
    c = client(cognos, "alice")
    ns = cognos["mock"].PACKAGE_NAMESPACE
    frame = c.execute_query(
        model=PACKAGE, dimensions=["Products.Product line", f"[{ns}].[Retailers].[Retailer country]"],
        measures=["Sales.Revenue"])
    expected = defaultdict(float)
    for r in joined_rows(cognos["mock"]):
        expected[(r["Product_line"], r["Country"])] += r["Revenue"]
    assert len(frame) == len(expected)
    assert frame["Revenue"].sum() == pytest.approx(sum(expected.values()), abs=0.05)


def test_account_that_cannot_save_gets_an_actionable_error_and_reports_still_run(cognos):
    cognos["mock"].ALLOW_CONTENT_CREATE = False
    c = client(cognos, "alice")
    with pytest.raises(CognosError) as exc:
        c.execute_query(model=SALES, measures=["Orders.Revenue"])
    assert "My content" in str(exc.value)
    assert len(c.execute_query(report="Samples/Reports/Revenue by Product Line")) > 0


def test_model_queries_can_be_turned_off_per_connection(cognos):
    c = client(cognos, "alice", adhoc_queries=False)
    with pytest.raises(CognosError):
        c.execute_query(model=SALES, measures=["Orders.Revenue"])
    assert not any(p.endswith("/items") for p in paths_called(cognos["mock"], "POST")), "nothing was saved"
    assert len(c.execute_query(report="Samples/Reports/Revenue by Product Line")) > 0


# ── Saved reports ───────────────────────────────────────────────────────────

def test_report_run_applies_prompt_values(cognos):
    c = client(cognos, "alice")
    frame = c.execute_query(report="Samples/Reports/Orders by Country",
                            parameters={"pCountry": ["Canada", "Japan"], "pYear": 2024})
    rows = [r for r in joined_rows(cognos["mock"])
            if r["Country"] in ("Canada", "Japan") and r["Order_date"].startswith("2024")]
    assert set(frame["Country"]) == {"Canada", "Japan"}
    assert frame["Revenue"].sum() == pytest.approx(sum(r["Revenue"] for r in rows), abs=0.05)
    without_year = c.execute_query("Samples/Reports/Orders by Country", parameters={"pCountry": "Canada"})
    assert without_year["Revenue"].sum() == pytest.approx(
        sum(r["Revenue"] for r in joined_rows(cognos["mock"]) if r["Country"] == "Canada"), abs=0.05)


@pytest.mark.parametrize("target", [
    "Samples/Reports/Revenue by Product Line", "Samples/Reports/Revenue by Product Line",
    "Revenue by Product Line", "iREPREVLINE",
])
def test_a_report_can_be_named_by_table_name_path_title_or_id(cognos, target):
    frame = client(cognos, "alice").execute_query(report=target)
    assert frame["Revenue"].sum() == pytest.approx(sum(o["Revenue"] for o in cognos["mock"].DATA["Orders"]), abs=0.05)
    assert frame["Revenue"].is_monotonic_decreasing, "the report's own sort order is kept"


def test_missing_and_unknown_prompts_are_refused_before_the_report_runs(cognos):
    c = client(cognos, "alice")
    c.get_schemas()
    cognos["mock"].REQUEST_LOG.clear()
    with pytest.raises(ValueError) as missing:
        c.execute_query(report="Samples/Reports/Orders by Country")
    assert "pCountry" in str(missing.value)
    with pytest.raises(ValueError) as unknown:
        c.execute_query(report="Samples/Reports/Orders by Country",
                        parameters={"pCountry": "Canada", "pRegion": "x"})
    assert "pRegion" in str(unknown.value)
    assert not any("/execute" in p for p in paths_called(cognos["mock"]))


def test_long_report_falls_back_to_a_background_run_and_polls_it(cognos, monkeypatch):
    monkeypatch.setattr("app.data_sources.clients.cognos_client.time.sleep", lambda _s: None)
    frame = client(cognos, "alice").execute_query(report="Samples/Reports/Yearly Rollup")
    assert [int(y) for y in frame["Year"]] == [2023, 2024]
    called = paths_called(cognos["mock"])
    assert sum("/executions/events/" in p for p in called) >= 2, "the run was polled until it finished"
    assert any("/reports/outputs/" in p for p in called)


def test_background_run_that_never_finishes_times_out_with_a_clear_error(cognos, monkeypatch):
    monkeypatch.setattr("app.data_sources.clients.cognos_client.time.sleep", lambda _s: None)
    mock = cognos["mock"]
    c = client(cognos, "alice", query_timeout_sec=1)
    real = mock.Handler._execute

    def stuck(self, user, report_id, query):
        real(self, user, report_id, query)
        for run in mock.EXECUTIONS.values():
            run["polls_left"] = 10 ** 6

    monkeypatch.setattr(mock.Handler, "_execute", stuck)
    with pytest.raises(CognosError) as exc:
        c.execute_query(report="Samples/Reports/Yearly Rollup")
    assert "still running" in str(exc.value)


def test_output_wrapped_in_a_json_envelope_is_read_the_same(cognos):
    c = client(cognos, "alice")
    plain = c.execute_query(report="Samples/Reports/Revenue by Product Line")
    cognos["mock"].SYNC_ENVELOPE = True
    wrapped = c.execute_query(report="Samples/Reports/Revenue by Product Line")
    pd.testing.assert_frame_equal(plain, wrapped)


def _same_data(expected: pd.DataFrame, actual: pd.DataFrame):
    """Same columns, order and values; the DataSet format is untyped, so dtypes may differ."""
    assert list(actual.columns) == list(expected.columns)
    assert len(actual) == len(expected)
    for column in expected.columns:
        if pd.api.types.is_numeric_dtype(expected[column]):
            assert [float(v) for v in actual[column]] == pytest.approx([float(v) for v in expected[column]], abs=0.01)
        else:
            assert [str(v) for v in actual[column]] == [str(v) for v in expected[column]]


MODEL_QUERY = {"model": SALES, "dimensions": ["Products.Product line", "Customers.Country"],
               "measures": ["Orders.Revenue", "Orders.Quantity"], "filters": {"Customers.Country": ["Canada", "Japan"]},
               "sort": ["-Revenue"], "max_rows": 5}


@pytest.mark.parametrize("xml_output", [True, False], ids=["xml-output", "dataset-only"])
@pytest.mark.parametrize("asynchronous", ["receipt", "redirect"])
def test_server_without_the_execution_route_runs_reports_through_the_mashup_service(
        cognos, monkeypatch, xml_output, asynchronous):
    """Cognos Analytics 11.x and 12.0.x: reports, prompts and model queries
    return what a current server returns."""
    monkeypatch.setattr("app.data_sources.clients.cognos_client.time.sleep", lambda _s: None)
    mock = cognos["mock"]
    runs = [
        {"report": "Samples/Reports/Revenue by Product Line"},
        {"report": "Samples/Reports/Orders by Country", "parameters": {"pCountry": ["Canada", "Japan"], "pYear": 2024}},
        {"report": "Samples/Reports/Yearly Rollup"},
        MODEL_QUERY,
    ]
    current = client(cognos, "alice")
    expected = [current.execute_query(**run) for run in runs]
    assert all(len(frame) for frame in expected)

    mock.SYNC_EXECUTE_AVAILABLE = False
    mock.MASHUP_XML_OUTPUT = xml_output
    mock.MASHUP_ASYNC = asynchronous
    mock.REQUEST_LOG.clear()
    older = client(cognos, "alice")
    for run, frame in zip(runs, expected, strict=True):
        _same_data(frame, older.execute_query(**run))
    called = paths_called(mock)
    assert any("/sessionOutput/conversationID/" in p for p in called), "the run was followed to its output"
    assert sum("/execute" in p for p in called) == 1, "the missing route is asked for once, not per run"
    assert not [o for o in mock.OBJECTS.values() if str(o.get("name", "")).startswith("bow-query-")]


def test_mashup_service_that_wants_its_own_sign_in_gets_one(cognos, monkeypatch):
    monkeypatch.setattr("app.data_sources.clients.cognos_client.time.sleep", lambda _s: None)
    mock = cognos["mock"]
    expected = client(cognos, "alice").execute_query(report="Samples/Reports/Revenue by Product Line")
    mock.SYNC_EXECUTE_AVAILABLE = False
    mock.MASHUP_OWN_LOGON = True
    _same_data(expected, client(cognos, "alice").execute_query(report="Samples/Reports/Revenue by Product Line"))
    _same_data(expected, client(cognos, api_key=next(k for k, u in mock.API_KEYS.items() if u == "alice"))
               .execute_query(report="Samples/Reports/Revenue by Product Line"))


def test_mashup_run_reports_the_servers_own_failure(cognos, monkeypatch):
    monkeypatch.setattr("app.data_sources.clients.cognos_client.time.sleep", lambda _s: None)
    mock = cognos["mock"]
    mock.SYNC_EXECUTE_AVAILABLE = False
    c = client(cognos, "alice", query_timeout_sec=1)
    with pytest.raises(CognosError) as failed:
        c.execute_query(model=SALES, measures=[{"expr": "nosuchfunction([Orders].[Revenue])", "alias": "x"}])
    assert "nosuchfunction" in str(failed.value).lower()

    real = mock.Handler._mashup_working

    def stuck(self, conversation, redirect=None):
        mock.CONVERSATIONS[conversation]["polls_left"] = 10 ** 6
        return real(self, conversation, redirect)

    monkeypatch.setattr(mock.Handler, "_mashup_working", stuck)
    with pytest.raises(CognosError) as slow:
        c.execute_query(report="Samples/Reports/Revenue by Product Line")
    assert "still running" in str(slow.value)


def test_server_with_neither_way_to_run_a_report_says_so(cognos):
    cognos["mock"].SYNC_EXECUTE_AVAILABLE = False
    cognos["mock"].MASHUP_AVAILABLE = False
    with pytest.raises(CognosError) as exc:
        client(cognos, "alice").execute_query(report="Samples/Reports/Revenue by Product Line")
    assert "report execution service" in str(exc.value) and "Mashup Service" in str(exc.value)


def test_dataset_output_gets_its_column_titles_and_value_types_back():
    frame = parse_mashup_output(
        b"""<?xml version="1.0"?><dataSet><dataTable><id>Empty</id></dataTable><dataTable><id>List1</id>
        <row><Product__line>Camping</Product__line><Net___x002d___gross>-12.5</Net___x002d___gross><e2004>7</e2004>
             <Branch__code>0042</Branch__code><Order__date>2024-03-01</Order__date><Note/></row>
        <row><Product__line>Golf &amp; more</Product__line><Net___x002d___gross>3</Net___x002d___gross><e2004/>
             <Branch__code>0007</Branch__code><Order__date>2024-03-02</Order__date><Note/></row>
        </dataTable></dataSet>""")
    assert list(frame.columns) == ["Product line", "Net - gross", "2004", "Branch code", "Order date", "Note"]
    assert frame["Product line"].tolist() == ["Camping", "Golf & more"]
    assert frame["Net - gross"].tolist() == [-12.5, 3.0]
    assert frame["2004"].tolist()[0] == 7 and pd.isna(frame["2004"].tolist()[1])
    assert frame["Branch code"].tolist() == ["0042", "0007"], "codes with leading zeros stay text"
    assert str(frame["Order date"].tolist()[0]) == "2024-03-01"
    assert frame["Note"].isna().all()


def test_a_report_named_as_a_model_is_refused_with_the_way_to_run_it(cognos):
    with pytest.raises(ValueError) as exc:
        client(cognos, "alice").execute_query(model="Samples/Reports/Orders by Country", measures=["Revenue"])
    assert "report=" in str(exc.value)


def test_a_dashboard_is_not_a_query_target_and_names_its_source(cognos):
    with pytest.raises(ValueError) as exc:
        client(cognos, "alice").execute_query("Samples/Reports/Sales Dashboard")
    assert SALES in str(exc.value)


# ── The indexed catalog at query time ───────────────────────────────────────

def _catalog_rows(tables, only=None):
    return [{"name": t.name, "metadata_json": t.metadata_json} for t in tables if only is None or only(t.name)]


def test_fields_of_a_table_not_enabled_for_the_agent_are_refused(cognos):
    tables = client(cognos).get_schemas()
    def enabled(name):
        return name in (f"{SALES}/Orders", f"{SALES}/Products")

    c = client(cognos, "alice")
    c.attach_table_metadata(_catalog_rows(tables, enabled))
    c.attach_blocked_table_metadata(_catalog_rows(tables, lambda n: not enabled(n)))
    assert len(c.execute_query(model=SALES, dimensions=["Products.Product line"], measures=["Orders.Revenue"])) > 0
    for query in (
        {"dimensions": ["Customers.Country"], "measures": ["Orders.Revenue"]},
        {"measures": ["Orders.Revenue"], "filters": {"Customers.Country": "Canada"}},
        {"measures": ["Orders.Revenue"], "where": ["[Customers].[Country] = 'Canada'"]},
        {"measures": [{"expr": "count(distinct [Customers].[Customer_ID])", "alias": "n"}]},
    ):
        with pytest.raises(PermissionError):
            c.execute_query(model=SALES, **query)
    with pytest.raises(PermissionError):
        c.execute_query(model="Samples/Models/Store Targets", measures=["Targets.Target revenue"])
    with pytest.raises(PermissionError):
        c.execute_query(report="Samples/Reports/Orders by Country", parameters={"pCountry": "Canada"})


# ── Parsers ─────────────────────────────────────────────────────────────────

def test_typed_data_set_becomes_typed_columns():
    xml = (b'<?xml version="1.0" encoding="utf-8"?><dataset xmlns="http://developer.cognos.com/schemas/xmldata/1/" '
           b'xmlns:xs="http://www.w3.org/2001/XMLSchema-instance"><metadata>'
           b'<item name="Name" type="xs:string"/><item name="Units" type="xs:int"/>'
           b'<item name="Amount" type="xs:decimal"/><item name="Day" type="xs:dateTime"/>'
           b'<item name="Born" type="xs:date"/>'
           b'<item name="Name" type="xs:string"/></metadata><data>'
           b'<row><value>A &amp; B</value><value>3</value><value>1.50</value><value>2024-02-29T00:00:00</value><value>2024-02-29</value><value>x</value></row>'
           b'<row><value xs:nil="true"/><value xs:nil="true"/><value xs:nil="true"/><value xs:nil="true"/><value xs:nil="true"/><value/></row>'
           b'</data></dataset>')
    frame = parse_report_output(xml)
    assert list(frame.columns) == ["Name", "Units", "Amount", "Day", "Born", "Name (2)"]
    import datetime
    assert frame["Born"].tolist() == [datetime.date(2024, 2, 29), None]
    assert frame["Name"].tolist() == ["A & B", None] and frame["Name (2)"].tolist() == ["x", ""]
    assert frame["Units"].iloc[0] == 3 and pd.isna(frame["Units"].iloc[1])
    assert frame["Amount"].iloc[0] == 1.5 and frame["Day"].iloc[0] == pd.Timestamp("2024-02-29")
    assert len(parse_report_output(xml, max_rows=1)) == 1


def test_csv_output_in_either_encoding_is_read(cognos):
    mock = cognos["mock"]
    columns, rows = [("Country", "xs:string"), ("Revenue", "xs:decimal")], [["Canada", 10.5], ["Japan", None]]
    utf16 = parse_report_output(mock.render_csv(columns, rows), "text/csv; charset=utf-16le")
    assert list(utf16.columns) == ["Country", "Revenue"] and utf16["Revenue"].iloc[0] == 10.5
    assert pd.isna(utf16["Revenue"].iloc[1])
    plain = parse_report_output(b"Country,Revenue\nCanada,10.5\n", "text/csv")
    assert plain.to_dict("records") == [{"Country": "Canada", "Revenue": 10.5}]


def test_a_page_that_is_not_data_is_an_error_not_an_empty_result():
    with pytest.raises(CognosError):
        parse_report_output(b"<html><body>Your session has expired. Please log on.</body></html>", "text/html")
    with pytest.raises(CognosError):
        parse_report_output(b'{"status": "complete"}', "application/json")


def test_report_specification_parser_picks_the_primary_query_and_prompts(cognos):
    spec = parse_report_specification(cognos["mock"].OBJECTS["iREPTOPCUST"]["specification"])
    assert spec["primary"] == "ByCustomer" and set(spec["queries"]) == {"ByCustomer", "BySegment"}
    assert [c["type"] for c in spec["containers"]] == ["list", "crosstab"]
    prompts = parse_report_specification(cognos["mock"].OBJECTS["iREPCOUNTRY"]["specification"])
    assert prompts["parameters"] == ["pCountry", "pYear"]
    quoted = parse_report_specification(
        '<report xmlns="urn:x"><queries><query name="Q"><selection><dataItem name="A"><expression>'
        "[M].[A]</expression></dataItem></selection><detailFilters><detailFilter><filterExpression>"
        "[M].[A] = 'really?yes?' and [M].[B] = ?pReal?</filterExpression></detailFilter></detailFilters>"
        "</query></queries></report>")
    assert quoted["parameters"] == ["pReal"], "a question mark inside a string literal is not a prompt"


def test_verify_ssl_switch_coerces_form_strings():
    for off in (False, "false", "0", "off"):
        assert CognosClient(server_url="https://cognos.example.com", api_key="k", verify_ssl=off).verify_ssl is False
    for on in (True, "true", "1", None):
        assert CognosClient(server_url="https://cognos.example.com", api_key="k", verify_ssl=on).verify_ssl is True
