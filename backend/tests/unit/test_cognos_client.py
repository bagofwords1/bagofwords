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
    parse_dashboard_specification,
    parse_report_output,
    parse_report_specification,
)
from app.schemas.data_source_registry import REGISTRY, resolve_client_class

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

def test_registry_offers_password_api_key_and_gateway_sign_in():
    entry = REGISTRY["cognos"]
    assert entry.category == "bi" and resolve_client_class("cognos") is CognosClient
    auth = entry.credentials_auth
    assert auth.default == "userpass"
    assert set(auth.by_auth) == {"userpass", "api_key", "windows", "kerberos"}
    # A named identity per person wherever the person can supply one; the
    # mounted service account is one identity for everyone.
    for variant in ("userpass", "api_key", "windows"):
        assert set(auth.by_auth[variant].scopes) == {"system", "user"}
    assert auth.by_auth["kerberos"].scopes == ["system"]
    config = entry.config_schema(server_url="https://cognos.example.com")
    assert config.verify_ssl is True and config.adhoc_queries is True


# ── Sign-in ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("kwargs", [
    {"namespace": "CognosEx", "username": "alice", "password": "alice123"},
    {"api_key": "key-alice"},
])
def test_sign_in_variants_reach_the_content_store(cognos, kwargs):
    result = CognosClient(server_url=cognos["url"], **kwargs).test_connection()
    assert result["success"] is True and result["schema_access"] is True
    assert not cognos["mock"].SESSIONS, "a connection test must not leave a server session open"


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


def test_password_refused_by_a_single_sign_on_namespace_points_to_api_keys(cognos):
    cognos["mock"].PASSWORD_LOGIN_ENABLED = False
    result = client(cognos, "alice").test_connection()
    assert result["success"] is False and "API key" in result["message"]
    assert CognosClient(server_url=cognos["url"], api_key="key-alice").test_connection()["success"] is True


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


def test_writes_carry_the_anti_forgery_token(cognos):
    # The simulator rejects any write without it, so a model query (which
    # saves and deletes a temporary report) only works if the token is sent.
    c = client(cognos, "alice")
    frame = c.execute_query(model=SALES, measures=["Orders.Quantity"])
    assert int(frame.iloc[0, 0]) == sum(o["Quantity"] for o in cognos["mock"].DATA["Orders"])


def test_url_forms_resolve_to_the_same_service(cognos):
    for url in (cognos["url"], cognos["url"] + "/", cognos["url"] + "/api/v1"):
        assert CognosClient(server_url=url, api_key="key-alice").test_connection()["success"] is True
    with pytest.raises(ValueError):
        CognosClient(server_url="  ", api_key="k")


# ── Discovery ───────────────────────────────────────────────────────────────

def test_catalog_covers_models_reports_views_and_dashboards(cognos):
    tables = by_name(client(cognos).get_schemas())
    kinds = defaultdict(set)
    for table in tables.values():
        kinds[meta(table)["kind"]].add(table.name)
    assert {f"{SALES}/Orders", f"{SALES}/Customers", f"{SALES}/Products",
            "Samples/Models/Store Targets/Targets", "Samples/Models/Budget.xlsx/Budget"} <= kinds["table"]
    assert f"{SALES}/Calculations" in kinds["calculations"]
    assert "Samples/Reports/Orders by Country" in kinds["report"]
    assert "Samples/Reports/Orders by Country - Canada" in kinds["report_view"]
    assert "Samples/Reports/Sales Dashboard" in kinds["dashboard"]
    # Every model type the content store holds is represented.
    assert {meta(t)["modelType"] for t in tables.values() if meta(t)["kind"] == "table"} == \
        {"module", "package", "dataSet2", "uploadedFile"}
    assert not cognos["mock"].SESSIONS, "discovery must end its server session"


@pytest.mark.parametrize("user,sees_restricted", [("admin", True), ("alice", False), ("bob", False)])
def test_catalog_is_trimmed_to_what_the_identity_may_read(cognos, user, sees_restricted):
    names = [t.name for t in client(cognos, user).get_schemas()]
    assert any(n.startswith("Restricted/") for n in names) is sees_restricted
    assert f"{SALES}/Orders" in names


def test_model_columns_carry_role_reference_aggregate_and_description(cognos):
    tables = by_name(client(cognos).get_schemas())
    orders = {c.name: c for c in tables[f"{SALES}/Orders"].columns}
    module = cognos["mock"].SALES_MODULE
    subject = next(s for s in module["querySubject"] if s["identifier"] == "Orders")
    assert len(orders) == len(subject["item"]), "every query item is indexed, hidden ones included"
    for wrapper in subject["item"]:
        item = wrapper["queryItem"]
        column = orders[item["label"]]
        assert column.metadata["unique_name"] == f"[Orders].[{item['identifier']}]"
        assert column.metadata["role"] == ("measure" if item["usage"] == "fact" else "dimension")
        if item["usage"] == "fact":
            assert column.metadata["summarize_by"] == item["regularAggregate"]
        assert bool(column.metadata.get("hidden")) == bool(item.get("hidden"))
        if item.get("description"):
            assert item["description"] in column.description
    assert orders["Order date"].dtype == "date" and orders["Revenue"].dtype == "decimal"


def test_relationships_become_foreign_keys_on_the_many_side(cognos):
    tables = by_name(client(cognos).get_schemas())
    orders = tables[f"{SALES}/Orders"]
    targets = {(fk.column.name, fk.references_name, fk.references_column.name) for fk in orders.fks}
    assert targets == {("Customer ID", f"{SALES}/Customers", "Customer ID"),
                       ("Product ID", f"{SALES}/Products", "Product ID")}
    assert not tables[f"{SALES}/Customers"].fks
    assert "Customers" in meta(orders)["relationships"] and "Orders" in meta(tables[f"{SALES}/Customers"])["relationships"]


def test_model_calculations_and_filters_are_indexed_with_their_expressions(cognos):
    calcs = {c.name: c for c in by_name(client(cognos).get_schemas())[f"{SALES}/Calculations"].columns}
    module = cognos["mock"].SALES_MODULE
    for calc in module["calculation"]:
        column = calcs[calc["label"]]
        assert column.metadata["unique_name"] == f"[{calc['identifier']}]"
        assert calc["expression"] in column.description
    for flt in module["filter"]:
        column = calcs[flt["label"]]
        assert column.metadata["role"] == "filter" and flt["expression"] in column.description


def test_same_named_models_in_different_folders_stay_distinct(cognos):
    names = [t.name for t in client(cognos).get_schemas()]
    assert f"{SALES}/Orders" in names and "Samples/Archive/Sales Analytics/Targets" in names
    assert len(names) == len(set(names))


def test_package_without_readable_metadata_is_rebuilt_from_its_reports(cognos):
    tables = by_name(client(cognos).get_schemas())
    ns = cognos["mock"].PACKAGE_NAMESPACE
    products = {c.name: c for c in tables[f"{PACKAGE}/Products"].columns}
    sales = {c.name: c for c in tables[f"{PACKAGE}/Sales"].columns}
    assert products["Product line"].metadata == {"role": "dimension", "unique_name": f"[{ns}].[Products].[Product line]"}
    assert sales["Revenue"].metadata["role"] == "measure" and sales["Revenue"].metadata["summarize_by"] == "total"
    assert meta(tables[f"{PACKAGE}/Sales"])["recovered"] is True and meta(tables[f"{PACKAGE}/Sales"])["note"]


def test_package_with_readable_metadata_is_indexed_in_full(cognos):
    cognos["mock"].PACKAGE_METADATA = True
    tables = by_name(client(cognos).get_schemas())
    package = cognos["mock"].PACKAGE_MODEL
    for subject in package["querySubject"]:
        columns = {c.name for c in tables[f"{PACKAGE}/{subject['label']}"].columns}
        assert columns == {w["queryItem"]["label"] for w in subject["item"]}
    assert "recovered" not in meta(tables[f"{PACKAGE}/Retailers"])


def test_report_entry_lists_its_columns_prompts_filters_and_source_model(cognos):
    tables = by_name(client(cognos).get_schemas())
    report = tables["Samples/Reports/Orders by Country"]
    assert [c.name for c in report.columns] == ["Country", "Customer name", "Order date", "Revenue", "Quantity"]
    assert {c.name for c in report.columns if c.metadata["role"] == "measure"} == {"Revenue", "Quantity"}
    info = meta(report)
    assert info["sourceModel"] == SALES and info["reportId"] == "iREPCOUNTRY"
    prompts = {p["name"]: p for p in info["prompts"]}
    assert prompts["pCountry"]["required"] is True and prompts["pCountry"]["multi"] is True
    assert prompts["pYear"]["required"] is False
    assert "pCountry" in info["parameters"] and "optional" in info["parameters"]
    assert "?pCountry?" in info["filters"]
    # A report on a package names the package as its source.
    assert meta(tables["Samples/Reports/Revenue by Product Line"])["sourceModel"] == PACKAGE
    # A report with several queries says what the other ones return.
    assert "Margin %" in meta(tables["Samples/Reports/Top Customers"])["otherQueries"]


def test_report_view_inherits_columns_and_prompts_from_its_base_report(cognos):
    tables = by_name(client(cognos).get_schemas())
    view = tables["Samples/Reports/Orders by Country - Canada"]
    base = tables["Samples/Reports/Orders by Country"]
    assert [c.name for c in view.columns] == [c.name for c in base.columns]
    assert meta(view)["baseReport"] == base.name and meta(view)["sourceModel"] == SALES


def test_dashboard_entry_maps_its_fields_to_the_source_model(cognos):
    dash = by_name(client(cognos).get_schemas())["Samples/Reports/Sales Dashboard"]
    info = meta(dash)
    assert info["sourceModel"] == SALES
    columns = {c.name: c for c in dash.columns}
    assert columns["Revenue"].metadata["unique_name"] == "[Orders].[Revenue]"
    assert columns["Revenue"].metadata["role"] == "measure"
    assert columns["Gross profit"].metadata["unique_name"] == "[Gross_profit]"
    assert "Revenue by product line" in columns["Product line"].description
    assert all(title in info["widgets"] for title in ("Revenue by product line", "Gross profit over time", "Customers"))


def test_entries_are_named_by_their_content_store_path(cognos):
    """The platform finds a requested table by its name or the tail of it at a
    "/" boundary, so an entry's name must be its path and nothing more."""
    import re

    tables = client(cognos).get_schemas()
    for table in tables:
        info = meta(table)
        if info["kind"] in ("report", "report_view", "dashboard"):
            assert table.name == info["path"]
            title = table.name.rsplit("/", 1)[-1]
            assert re.search(f"(?i)(?:^|[./]){re.escape(title)}$", table.name)
        else:
            assert table.name.startswith(info["model"] + "/")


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


def test_report_and_dashboard_indexing_can_be_turned_off(cognos):
    tables = client(cognos, index_reports=False, index_dashboards="false").get_schemas()
    names = [t.name for t in tables]
    assert names and {meta(t)["kind"] for t in tables} <= {"table", "calculations"}
    # The package can no longer be rebuilt from reports, yet stays a query target.
    assert PACKAGE in names


def test_my_content_is_indexed_only_on_request(cognos):
    mock = cognos["mock"]
    mock._add("iMYREP", "report", "My draft", ".my_folders_alice", owner="alice",
              readers={"user:alice"}, writers={"user:alice"},
              specification=mock.OBJECTS["iREPREVLINE"]["specification"])
    assert "My content/My draft" not in [t.name for t in client(cognos, "alice").get_schemas()]
    assert "My content/My draft" in [t.name for t in client(cognos, "alice", include_my_content=True).get_schemas()]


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


def test_discovery_reports_progress(cognos):
    phases = []
    client(cognos).get_schemas(progress_callback=lambda phase, item, done, total: phases.append(phase))
    assert {"folders", "models", "reports", "dashboards", "catalog_ready"} <= set(phases)


# ── Model queries ───────────────────────────────────────────────────────────

def test_grouped_measures_match_the_raw_data(cognos):
    frame = client(cognos, "alice").execute_query(
        model=SALES, dimensions=["Products.Product line", "Customers.Country"],
        measures=["Orders.Revenue", "Orders.Quantity"])
    expected = defaultdict(lambda: [0.0, 0])
    for row in joined_rows(cognos["mock"]):
        expected[(row["Product_line"], row["Country"])][0] += row["Revenue"]
        expected[(row["Product_line"], row["Country"])][1] += row["Quantity"]
    assert list(frame.columns) == ["Product line", "Country", "Revenue", "Quantity"]
    assert len(frame) == len(expected)
    for _, row in frame.iterrows():
        revenue, quantity = expected[(row["Product line"], row["Country"])]
        assert row["Revenue"] == pytest.approx(revenue, abs=0.01) and row["Quantity"] == quantity


@pytest.mark.parametrize("field", [
    "Orders.Revenue", "orders.revenue", "[Orders].[Revenue]", "Revenue", "Orders.Revenue",
])
def test_a_field_can_be_named_by_label_identifier_or_reference(cognos, field):
    frame = client(cognos, "alice").execute_query(model=SALES, measures=[field])
    assert frame.iloc[0, 0] == pytest.approx(sum(o["Revenue"] for o in cognos["mock"].DATA["Orders"]), abs=0.01)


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


def test_a_filter_value_is_data_never_expression_text(cognos):
    hostile = "Canada' or '1'='1"
    frame = client(cognos, "alice").execute_query(
        model=SALES, measures=[{"field": "Orders.Order ID", "aggregate": "count", "alias": "Lines"}],
        filters={"Customers.Country": hostile})
    assert int(frame["Lines"].iloc[0]) == 0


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


def test_the_temporary_report_never_outlives_the_query(cognos):
    mock = cognos["mock"]
    before = set(mock.OBJECTS)
    c = client(cognos, "alice")
    c.execute_query(model=SALES, measures=["Orders.Revenue"])
    with pytest.raises(CognosError):
        c.execute_query(model=SALES, measures=[{"expr": "nosuchfunction([Orders].[Revenue])", "alias": "x"}])
    assert set(mock.OBJECTS) == before
    saved = [query for m, p, query in mock.REQUEST_LOG if m == "POST" and p.endswith("/items")]
    assert len(saved) == 2 and all(".my_folders" in p for m, p, _ in mock.REQUEST_LOG if m == "POST" and p.endswith("/items"))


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


def test_a_restricted_model_cannot_be_queried_by_an_identity_that_cannot_read_it(cognos):
    alice = client(cognos, "alice")
    with pytest.raises(ValueError):
        alice.execute_query(model="Restricted/Executive Compensation", measures=["Compensation.Salary"])
    # Even handed the administrator's catalog, the server refuses alice.
    admin_catalog = [{"name": t.name, "metadata_json": t.metadata_json} for t in client(cognos).get_schemas()]
    alice.attach_table_metadata(admin_catalog)
    with pytest.raises(CognosError):
        alice.execute_query(model="Restricted/Executive Compensation", measures=["Compensation.Salary"])
    with pytest.raises(CognosError):
        alice.execute_query(report="Restricted/Compensation Report")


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


def test_report_view_runs_with_its_saved_prompt_values(cognos):
    c = client(cognos, "alice")
    frame = c.execute_query(report="Samples/Reports/Orders by Country - Canada")
    assert set(frame["Country"]) == {"Canada"}
    overridden = c.execute_query(report="Samples/Reports/Orders by Country - Canada",
                                 parameters={"pCountry": "Japan"})
    assert set(overridden["Country"]) == {"Japan"}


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


def test_server_without_the_execution_service_says_so(cognos):
    cognos["mock"].SYNC_EXECUTE_AVAILABLE = False
    with pytest.raises(CognosError) as exc:
        client(cognos, "alice").execute_query(report="Samples/Reports/Revenue by Product Line")
    assert "report execution service" in str(exc.value)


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


def test_with_the_indexed_catalog_a_query_costs_no_discovery(cognos):
    tables = client(cognos).get_schemas()
    c = client(cognos, "alice")
    c.attach_table_metadata(_catalog_rows(tables))
    cognos["mock"].REQUEST_LOG.clear()
    frame = c.execute_query(model=SALES, dimensions=["Products.Product line"], measures=["Orders.Revenue"])
    assert frame["Revenue"].sum() == pytest.approx(sum(o["Revenue"] for o in cognos["mock"].DATA["Orders"]), abs=0.05)
    called = paths_called(cognos["mock"])
    assert not any("/modules" in p for p in called), "no metadata is re-read"
    assert sum(p.endswith("/items") for p in paths_called(cognos["mock"], "GET")) == 0, "no folder is re-listed"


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


def test_dashboard_specification_parser_reads_sources_and_fields(cognos):
    parsed = parse_dashboard_specification(cognos["mock"].OBJECTS["iDASHSALES"]["specification"])
    assert parsed["sources"]["model0001"]["id"] == "iMODSALES"
    assert {w["title"] for w in parsed["widgets"]} == {"Revenue by product line", "Gross profit over time", "Customers"}
    assert parse_dashboard_specification("{}") == {"sources": {}, "widgets": []}


def test_verify_ssl_switch_coerces_form_strings():
    for off in (False, "false", "0", "off"):
        assert CognosClient(server_url="https://cognos.example.com", api_key="k", verify_ssl=off).verify_ssl is False
    for on in (True, "true", "1", None):
        assert CognosClient(server_url="https://cognos.example.com", api_key="k", verify_ssl=on).verify_ssl is True
